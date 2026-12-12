"""The few facts Agent Town needs about running processes, on Linux and macOS.

  alive(pid, ...)              is this Claude Code process still the one that wrote the registry?
  parent(pid)                  its parent process
  environ(pid)                 its environment (used to find the Warp pane it runs in)
  commands_since(pid, since)   command lines of child processes started after `since`

Linux reads /proc. macOS has no /proc, so it asks `ps`: one listing of every process,
reused for a second, plus `ps -E` for an environment (remembered per process, since a
process's environment doesn't change). Everything is read-only and fails quietly: a
process we can't read is treated as gone or as having nothing to say.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

IS_MAC = sys.platform == "darwin"


# --------------------------------------------------------------------------- Linux: /proc


def _stat(pid: int) -> list[str] | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # Fields after "(comm)": [0]=state(3) [1]=ppid(4) ... [19]=starttime(22)
    return data[data.rindex(")") + 2 :].split()


_BOOT_TIME: float | None = None


def _boot_time() -> float:
    global _BOOT_TIME
    if _BOOT_TIME is None:
        _BOOT_TIME = 0.0
        try:
            for line in Path("/proc/stat").read_text().splitlines():
                if line.startswith("btime "):
                    _BOOT_TIME = float(line.split()[1])
                    break
        except (OSError, ValueError):
            pass
    return _BOOT_TIME


def _linux_alive(pid: int, proc_start, started_at: float) -> bool:
    st = _stat(pid)
    if st is None or st[0] == "Z":
        return False
    if proc_start:
        return len(st) > 19 and st[19] == str(proc_start)
    return True


def _linux_parent(pid: int) -> int:
    st = _stat(pid)
    try:
        return int(st[1]) if st and len(st) > 1 else 0
    except ValueError:
        return 0


def _linux_environ(pid: int) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    env = {}
    for item in raw.split(b"\0"):
        k, sep, v = item.partition(b"=")
        if sep:
            env[k.decode(errors="replace")] = v.decode(errors="replace")
    return env


def _linux_commands_since(pid: int, since: float) -> list[str]:
    boot, hz = _boot_time(), os.sysconf("SC_CLK_TCK")
    kids: list[int] = []
    for f in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            kids += [int(c) for c in f.read_text().split()]
        except (OSError, ValueError):
            pass
    out = []
    for kid in kids:
        st = _stat(kid)
        if not st or len(st) < 20 or st[0] == "Z":
            continue
        if boot + int(st[19]) / hz <= since:
            continue
        try:
            out.append(Path(f"/proc/{kid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"))
        except OSError:
            continue
    return out


# --------------------------------------------------------------------------- macOS: ps

_PS_ENV = {**os.environ, "LC_ALL": "C"}  # fixed date format and plain ASCII
# (when it was taken, listing). time.monotonic() can be near 0 when a program starts (it is on
# macOS's own Python 3.9), so "never" must be -inf, not 0.
_TABLE: tuple[float, dict[int, tuple[int, float, str, str]]] = (float("-inf"), {})
_ENVS: dict[tuple[int, float], dict[str, str]] = {}
_ENV_TOKEN = re.compile(r"(?:^|\s)([A-Za-z_][A-Za-z0-9_]*)=(\S*)")


def _ps(*args: str) -> str:
    try:
        return subprocess.run(
            ["ps", *args], capture_output=True, text=True, errors="replace", env=_PS_ENV, timeout=3
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _lstart(fields: list[str]) -> float:
    """Parse ps's lstart, e.g. ['Sat', 'Dec', '12', '13:52:53', '2026'], as a local time."""
    try:
        return time.mktime(time.strptime(" ".join(fields), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return 0.0


def _table() -> dict[int, tuple[int, float, str, str]]:
    """pid -> (ppid, start time, state, command), from one `ps` call, reused for a second."""
    global _TABLE
    now = time.monotonic()
    if now - _TABLE[0] < 1.0:
        return _TABLE[1]
    rows: dict[int, tuple[int, float, str, str]] = {}
    for line in _ps("-Aww", "-o", "pid=,ppid=,stat=,lstart=,command=").splitlines():
        parts = line.split(None, 8)
        if len(parts) < 8:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        rows[pid] = (ppid, _lstart(parts[3:8]), parts[2], parts[8] if len(parts) > 8 else "")
    _TABLE = (now, rows)
    # forget environments of processes that are gone
    for key in [k for k in _ENVS if rows.get(k[0], (0, -1.0))[1] != k[1]]:
        del _ENVS[key]
    return rows


def is_claude(command: str) -> bool:
    """Does this command line run Claude Code? `claude ...`, a path ending in /claude (as the
    desktop app starts it), or node running one. The Claude app itself ("Claude") is not."""
    return any(tok.rsplit("/", 1)[-1] == "claude" for tok in command.split()[:4])


def _mac_alive(pid: int, proc_start, started_at: float) -> bool:
    row = _table().get(pid)
    if row is None or row[2].startswith("Z"):
        return False
    # Is the pid still the session's process, not a newer one that reuses the number? A session
    # starts after its process does (ps gives whole seconds, hence the slack). And the registry
    # file is named after the pid, so a new Claude Code that reuses it replaces the file: a
    # process still running `claude` counts too, whatever its start time says.
    return not started_at or 0 < row[1] <= started_at + 2 or is_claude(row[3])


def _mac_parent(pid: int) -> int:
    row = _table().get(pid)
    return row[0] if row else 0


def _mac_environ(pid: int) -> dict[str, str]:
    row = _table().get(pid)
    if row is None:
        return {}
    key = (pid, row[1])
    if key not in _ENVS:
        # `ps -E` prints the command line followed by NAME=value pairs, space-separated; a value
        # that contains spaces is cut at the first one, which is fine for what we look for.
        text = _ps("-Eww", "-o", "command=", "-p", str(pid)).strip()
        env: dict[str, str] = {}
        for name, value in _ENV_TOKEN.findall(text):
            env[name] = value  # later wins: the environment comes after the arguments
        _ENVS[key] = env
    return _ENVS[key]


def forget() -> None:
    """Drop the cached macOS process listing and environments (for tests)."""
    global _TABLE
    _TABLE = (float("-inf"), {})
    _ENVS.clear()


def _mac_commands_since(pid: int, since: float) -> list[str]:
    return [
        cmd
        for ppid, start, state, cmd in _table().values()
        if ppid == pid and start > since and not state.startswith("Z")
    ]


# --------------------------------------------------------------------------- public


def alive(pid: int, proc_start=None, started_at: float = 0.0) -> bool:
    """Is `pid` still the process that registered a session started at `started_at`?

    On Linux `proc_start` (the registry's procStart: /proc start time in clock ticks) settles it;
    on macOS the process must have started no later than the session, or still run `claude`.
    """
    return _mac_alive(pid, proc_start, started_at) if IS_MAC else _linux_alive(pid, proc_start, started_at)


def parent(pid: int) -> int:
    return _mac_parent(pid) if IS_MAC else _linux_parent(pid)


def environ(pid: int) -> dict[str, str]:
    return _mac_environ(pid) if IS_MAC else _linux_environ(pid)


def commands_since(pid: int, since: float) -> list[str]:
    """Command lines of `pid`'s live child processes that started after `since` (epoch seconds)."""
    return _mac_commands_since(pid, since) if IS_MAC else _linux_commands_since(pid, since)
