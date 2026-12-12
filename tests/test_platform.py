"""Checks for the parts of Agent Town that differ between Linux and macOS, run on this computer.

    python3 -m unittest discover -s tests -v

GitHub runs these on Linux and macOS for every pull request (.github/workflows/test.yml).
On Linux the macOS process code is checked too, against Linux's `ps`, except for reading
another process's environment (`ps -E` is macOS only).
"""
from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agenttown import procs  # noqa: E402

FOCUS = "warp://session/" + "0123456789abcdef" * 2
MARKER = "shell-snapshots/snapshot-agent-town-test"


def _sleeper(seconds: float = 6, **env: str) -> subprocess.Popen:
    """A child process that just waits, with extra environment variables."""
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        env={**os.environ, **env},
    )


def _claude_like(folder: Path, seconds: float = 20) -> subprocess.Popen:
    """A stand-in for a running Claude Code: a script named `claude` that waits.

    Its command line reads `/bin/sh <folder>/bin/claude`, like `node /path/to/claude`.
    """
    (folder / "bin").mkdir(exist_ok=True)
    script = folder / "bin" / "claude"
    script.write_text(f"#!/bin/sh\nsleep {seconds}\ntrue\n")  # `true` keeps sh from exec'ing sleep
    script.chmod(0o755)
    return subprocess.Popen([str(script)])


def _ps_row(pid: int) -> str:
    """What ps says about a process, for failure messages."""
    return subprocess.run(["ps", "-ww", "-o", "pid=,stat=,lstart=,command=", "-p", str(pid)],
                          capture_output=True, text=True).stdout.strip() or f"(ps shows no process {pid})"


def _env(tmp: Path) -> dict[str, str]:
    """Environment that points Agent Town and its hook at a scratch folder."""
    return {
        **os.environ,
        "CLAUDE_CONFIG_DIR": str(tmp / "claude"),
        "XDG_STATE_HOME": str(tmp / "state"),
        "XDG_CONFIG_HOME": str(tmp / "config"),
        "XDG_DATA_HOME": str(tmp / "data"),
        "PYTHONPATH": str(ROOT),
    }


class _Backend:
    """Shared checks; subclasses pick the Linux (/proc) or macOS (ps) implementation."""

    alive = parent = environ = commands_since = None

    def setUp(self):
        procs.forget()  # don't reuse the macOS ps listing between checks
        self.kids: list[subprocess.Popen] = []
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-town-test-"))

    def tearDown(self):
        for k in self.kids:
            k.kill()
            k.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_running_claude_is_alive(self):
        k = _claude_like(self.tmp)
        self.kids.append(k)
        time.sleep(0.3)
        started_at = time.time()
        self.assertTrue(type(self).alive(k.pid, None, started_at), _ps_row(k.pid))

    def test_ended_process_is_not_alive(self):
        k = subprocess.Popen([sys.executable, "-c", "pass"])
        k.wait()
        procs.forget()
        self.assertFalse(type(self).alive(k.pid, None, time.time()))

    def test_parent(self):
        self.assertEqual(type(self).parent(os.getpid()), os.getppid())

    def test_child_commands_since(self):
        since = time.time() - 2  # ps start times are whole seconds
        k = subprocess.Popen(["sh", "-c", "sleep 4; true", MARKER])
        self.kids.append(k)
        time.sleep(0.3)
        procs.forget()
        cmds = type(self).commands_since(os.getpid(), since)
        self.assertTrue(any(MARKER in c for c in cmds), cmds)
        procs.forget()
        later = type(self).commands_since(os.getpid(), time.time() + 5)
        self.assertFalse(any(MARKER in c for c in later), later)

    def test_environ(self):
        if type(self).environ is None:
            self.skipTest("reading another process's environment needs macOS ps -E")
        k = _sleeper(WARP_FOCUS_URL=FOCUS, TERM_PROGRAM="WarpTerminal")
        self.kids.append(k)
        time.sleep(0.3)
        procs.forget()
        env = type(self).environ(k.pid)
        self.assertEqual(env.get("WARP_FOCUS_URL"), FOCUS)
        self.assertEqual(env.get("TERM_PROGRAM"), "WarpTerminal")


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
class LinuxProcs(_Backend, unittest.TestCase):
    alive = staticmethod(procs._linux_alive)
    parent = staticmethod(procs._linux_parent)
    environ = staticmethod(procs._linux_environ)
    commands_since = staticmethod(procs._linux_commands_since)

    def test_proc_start_must_match(self):
        start = procs._stat(os.getpid())[19]
        self.assertTrue(procs._linux_alive(os.getpid(), start, 0))
        self.assertFalse(procs._linux_alive(os.getpid(), str(int(start) + 1), 0))


@unittest.skipUnless(shutil.which("ps") and sys.platform != "win32", "needs ps")
class MacProcs(_Backend, unittest.TestCase):
    alive = staticmethod(procs._mac_alive)
    parent = staticmethod(procs._mac_parent)
    environ = staticmethod(procs._mac_environ) if sys.platform == "darwin" else None
    commands_since = staticmethod(procs._mac_commands_since)

    def test_a_pid_taken_by_another_program_is_not_alive(self):
        # A session from a minute ago can't be this process: it started later and isn't claude.
        k = _sleeper()
        self.kids.append(k)
        time.sleep(0.3)
        self.assertFalse(procs._mac_alive(k.pid, None, time.time() - 60), _ps_row(k.pid))
        self.assertTrue(procs._mac_alive(k.pid, None, time.time()), _ps_row(k.pid))

    def test_claude_counts_whatever_its_start_time(self):
        k = _claude_like(self.tmp)
        self.kids.append(k)
        time.sleep(0.3)
        self.assertTrue(procs._mac_alive(k.pid, None, time.time() - 60), _ps_row(k.pid))

    def test_start_time_is_parsed(self):
        t0 = time.time()
        k = subprocess.Popen(["sleep", "3"])
        self.kids.append(k)
        time.sleep(0.3)
        row = procs._table().get(k.pid)
        self.assertIsNotNone(row, _ps_row(k.pid))
        # Not a failure, but worth seeing in the log: how far ps's start times are from the clock.
        sys.stderr.write(f"[ps start time minus clock: {row[1] - int(t0):+.0f}s] ")
        self.assertLess(abs(row[1] - t0), 3600)


class FreshProgram(unittest.TestCase):
    """macOS's own Python 3.9 starts time.monotonic() near 0 in every program, so a cache that
    starts out "taken at 0" looks fresh for the first seconds. Pretend to be such a program."""

    def test_first_process_listing_is_real(self):
        from unittest import mock

        with mock.patch.object(procs.time, "monotonic", return_value=0.05):
            procs.forget()
            self.assertIn(os.getpid(), procs._table())
        procs.forget()

    def test_first_picture_scan_is_real(self):
        from unittest import mock

        from agenttown import sexymod

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "someone.png").write_bytes(b"not read here")
            with mock.patch.object(sexymod.time, "monotonic", return_value=0.05):
                pics = sexymod.Gallery(Path(d)).refresh()
            self.assertEqual([p.name for p in pics], ["someone.png"])


class ClaudeCommands(unittest.TestCase):
    def test_is_claude(self):
        yes = [
            "claude",
            "claude --resume 1234",
            "/Users/me/.local/bin/claude --model opus",
            "node /opt/homebrew/bin/claude",
            "/bin/sh /tmp/x/claude",
            "/Users/me/Library/Application Support/Claude/claude-code/2.1.341/abc/claude --output-format stream-json",
        ]
        no = [
            "/Applications/Claude.app/Contents/MacOS/Claude",
            "/Applications/Claude.app/Contents/Frameworks/Claude Helper (Renderer).app/Contents/MacOS/Claude Helper (Renderer) --type=renderer",
            "python3 -c pass",
            "vim CLAUDE.md",
            "(claude)",
            "",
        ]
        for cmd in yes:
            self.assertTrue(procs.is_claude(cmd), cmd)
        for cmd in no:
            self.assertFalse(procs.is_claude(cmd), cmd)


class HookAndScan(unittest.TestCase):
    """The hook notes the Warp tab; the session list then links the session to it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-town-test-"))
        self.env = _env(self.tmp)
        self.kids: list[subprocess.Popen] = []

    def tearDown(self):
        for k in self.kids:
            k.kill()
            k.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _hook(self, sid: str, event: str = "SessionStart", **env: str) -> dict:
        ev = {"session_id": sid, "hook_event_name": event, "cwd": str(self.tmp)}
        subprocess.run(
            [sys.executable, "-I", str(ROOT / "agenttown" / "hook.py")],
            input=json.dumps(ev), text=True, env={**self.env, **env}, check=True, timeout=20,
        )
        return json.loads((self.tmp / "state" / "agent-town" / "status" / f"{sid}.json").read_text())

    def test_hook_notes_the_warp_tab(self):
        rec = self._hook("test-session-0001", WARP_FOCUS_URL=FOCUS, TERM_PROGRAM="WarpTerminal")
        self.assertEqual(rec["focus_url"], FOCUS)
        self.assertEqual(rec["term_program"], "WarpTerminal")
        self.assertEqual(rec["status"], "idle")

    def test_hook_ignores_a_bad_focus_url(self):
        rec = self._hook("test-session-0002", WARP_FOCUS_URL="https://example.com/x", TERM_PROGRAM="")
        self.assertEqual(rec["focus_url"], "")

    def test_list_links_a_live_session_to_its_tab(self):
        # A stand-in for a running `claude`, which the hook saw in a Warp tab.
        k = _claude_like(self.tmp)
        self.kids.append(k)
        time.sleep(0.5)
        sid = "test-session-live-0003"
        reg = self.tmp / "claude" / "sessions"
        reg.mkdir(parents=True)
        started_at = time.time()
        (reg / f"{k.pid}.json").write_text(json.dumps({
            "sessionId": sid, "pid": k.pid, "cwd": str(self.tmp), "name": "live-one",
            "startedAt": int(started_at * 1000), "status": "idle",
        }))
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        (reg / f"{dead.pid}.json").write_text(json.dumps({
            "sessionId": "test-session-gone-0004", "pid": dead.pid, "cwd": str(self.tmp),
            "name": "gone-one", "startedAt": int(time.time() * 1000) - 60000,
            "updatedAt": int(time.time() * 1000) - 30000,
        }))
        self._hook(sid, WARP_FOCUS_URL=FOCUS, TERM_PROGRAM="WarpTerminal")
        out = subprocess.run(
            [sys.executable, "-m", "agenttown", "--list"], env=self.env,
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
        lines = {ln.split()[3]: ln for ln in out.splitlines() if ln[:1] != " " and len(ln.split()) > 3}
        why = f"{out}\nsession started at {time.ctime(started_at)}; ps: {_ps_row(k.pid)}"
        self.assertIn("live-one", lines, why)
        self.assertTrue(lines["live-one"].startswith("idle"), out)
        self.assertIn(" warp ", lines["live-one"], out)
        self.assertIn(f"focus:    {FOCUS}", out)
        self.assertIn("gone-one", lines, out)
        self.assertTrue(lines["gone-one"].startswith("ended"), out)


class Opening(unittest.TestCase):
    def test_resume_writes_the_tab_config_where_warp_reads_it(self):
        from agenttown import opener
        from agenttown.sessions import Session

        o = opener.Opener(dry_run=True)
        msg = o.resume(Session(session_id="abc12345", name="x", cwd=str(Path.home())))
        self.assertIn("new Warp tab", msg)
        want = Path.home() / ".warp" / "tab_configs" if sys.platform == "darwin" else Path(
            os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "warp-terminal" / "tab_configs"
        self.assertEqual(opener.TAB_CONFIG_DIR, want)
        self.assertTrue(any(str(want) in line for line in o.log), o.log)
        self.assertIn("open warp://tab_config/agent_town_resume", o.log)


class Screen(unittest.TestCase):
    """Start the monitor in a pretend terminal, let it draw, press q."""

    def test_demo_runs_and_quits(self):
        import fcntl
        import pty
        import struct
        import termios

        tmp = Path(tempfile.mkdtemp(prefix="agent-town-test-"))
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        p = subprocess.Popen(
            [sys.executable, "-m", "agenttown", "--demo"], stdin=slave, stdout=slave, stderr=slave,
            env={**_env(tmp), "TERM": "xterm-256color", "COLORTERM": "truecolor"}, close_fds=True,
        )
        os.close(slave)
        out = b""

        def read_for(seconds: float) -> None:
            nonlocal out
            end = time.time() + seconds
            while time.time() < end:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        out += os.read(master, 65536)
                    except OSError:
                        return

        try:
            read_for(2.5)
            os.write(master, b"q")
            read_for(1.5)
            code = p.wait(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
            os.close(master)
            shutil.rmtree(tmp, ignore_errors=True)
        tail = out[-1500:]
        self.assertEqual(code, 0, tail)
        self.assertTrue(b";38;2;" in out, tail)  # drew in 24-bit colour
        self.assertTrue(b"AGENT TOWN" in out, tail)  # the top bar
        self.assertTrue(b"needs you" in out, tail)  # the demo's waiting agent
        self.assertFalse(b"Traceback" in out, tail)


@unittest.skipUnless(__import__("importlib").util.find_spec("PIL"), "needs Pillow")
class Pictures(unittest.TestCase):
    def test_sexymod_renders_a_picture(self):
        from PIL import Image

        from agenttown import sexymod

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "someone.png"
            Image.new("RGB", (300, 400), (200, 120, 90)).save(path)
            pic = sexymod.render(path, *sexymod.SIZES["M"])
            self.assertEqual((pic.w, pic.h), sexymod.SIZES["M"])


if __name__ == "__main__":
    unittest.main()
