"""What happens when you click a character.

Live session in Warp      open its pane's WARP_FOCUS_URL (warp://session/<pane uuid>), which
                          raises the window, selects the tab and focuses the pane.
                          Fallbacks: find the pane in Warp's state DB by folder, then
                          raise the window and press the tab's Ctrl+N shortcut (Cmd+N on a
                          Mac, which needs Accessibility permission for your terminal).
Session in the desktop app  claude://code/continue?session=<local id>
Ended session             a new Warp tab running `claude --resume <id>`, via a Tab Config.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .sessions import Session

IS_MAC = sys.platform == "darwin"
STATE_HOME = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
RESUME_CONFIG = "agent_town_resume"

if IS_MAC:
    _GROUP = Path.home() / "Library/Group Containers/2BBY89MBSN.dev.warp/Library/Application Support"
    _OLD = Path.home() / "Library/Application Support"
    # (state DB, link scheme, app name) per Warp channel; older Warp kept the DB outside the group
    WARP_DBS = [
        (base / f"dev.warp.Warp-{chan}" / "warp.sqlite", scheme, app)
        for chan, scheme, app in (("Stable", "warp", "Warp"), ("Preview", "warppreview", "WarpPreview"))
        for base in (_GROUP, _OLD)
    ]
    TAB_CONFIG_DIR = Path.home() / ".warp" / "tab_configs"
else:
    WARP_DBS = [
        (STATE_HOME / "warp-terminal" / "warp.sqlite", "warp", "warp"),
        (STATE_HOME / "warp-terminal-preview" / "warp.sqlite", "warppreview", "warppreview"),
    ]
    TAB_CONFIG_DIR = DATA_HOME / "warp-terminal" / "tab_configs"


def _spawn(argv: list[str]) -> None:
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # JSON strings are valid TOML basic strings


def _same_dir(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.realpath(os.path.expanduser(a)) == os.path.realpath(os.path.expanduser(b))
    except OSError:
        return a == b


# --------------------------------------------------------------------------- Warp state DB


def warp_panes() -> list[dict]:
    """Terminal panes from Warp's session-restore DB, with their tab position."""
    panes = []
    seen: set[str] = set()
    for db, scheme, app in WARP_DBS:
        if scheme in seen or not db.exists():
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
            rows = con.execute(
                """
                SELECT t.window_id, t.id, tp.cwd, lower(hex(tp.uuid))
                FROM tabs t
                JOIN pane_nodes n ON n.tab_id = t.id
                JOIN terminal_panes tp ON tp.id = n.id
                ORDER BY t.window_id, t.id, n.id
                """
            ).fetchall()
            con.close()
        except sqlite3.Error:
            continue
        seen.add(scheme)
        tab_pos: dict[tuple[int, int], int] = {}
        for window_id, tab_id, cwd, uuid in rows:
            per_window = [k for k in tab_pos if k[0] == window_id]
            key = (window_id, tab_id)
            if key not in tab_pos:
                tab_pos[key] = len(per_window)
            panes.append(
                {"scheme": scheme, "app": app, "window": window_id, "tab_index": tab_pos[key],
                 "cwd": cwd or "", "uuid": uuid}
            )
    return panes


# --------------------------------------------------------------------------- X11 helpers (fallback only)


def _warp_window_id() -> str | None:
    if not shutil.which("wmctrl"):
        return None
    try:
        out = subprocess.run(["wmctrl", "-lx"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 3 and "warp" in parts[2].lower():
            return parts[0]
    return None


def _send_ctrl_key(key: str) -> bool:
    if shutil.which("xdotool"):
        return subprocess.run(["xdotool", "key", "--clearmodifiers", f"ctrl+{key}"]).returncode == 0
    try:
        import ctypes
        import ctypes.util

        x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        xtst = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
    except OSError:
        return False
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XStringToKeysym.restype = ctypes.c_ulong
    x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
    x11.XKeysymToKeycode.restype = ctypes.c_ubyte
    x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        ctrl = x11.XKeysymToKeycode(dpy, x11.XStringToKeysym(b"Control_L"))
        code = x11.XKeysymToKeycode(dpy, x11.XStringToKeysym(key.encode()))
        if not ctrl or not code:
            return False
        for kc, down in ((ctrl, 1), (code, 1), (code, 0), (ctrl, 0)):
            xtst.XTestFakeKeyEvent(dpy, kc, down, 0)
        x11.XFlush(dpy)
        return True
    finally:
        x11.XCloseDisplay(dpy)


# --------------------------------------------------------------------------- macOS helper (fallback only)


def _mac_switch_tab(app: str, idx: int) -> bool:
    """Bring Warp to the front and press Cmd+N for tab idx+1 (Cmd+1, then Ctrl+Tab, past 9).

    Pressing keys goes through System Events, which macOS only allows once you've given your
    terminal app Accessibility permission (System Settings > Privacy & Security); without it
    this fails and returns False.
    """
    if idx < 9:
        keys = f'keystroke "{idx + 1}" using command down'
    else:
        keys = 'keystroke "1" using command down\n' + "\n".join(
            ["delay 0.05", "key code 48 using control down"] * idx
        )
    script = f'tell application "{app}" to activate\ndelay 0.25\ntell application "System Events"\n{keys}\nend tell'
    try:
        return subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- opener


class Opener:
    def __init__(self, dry_run: bool = False, resume_in: str = "warp", focus: str = "auto"):
        self.dry_run = dry_run
        self.resume_in = resume_in  # warp | gnome-terminal (Linux only)
        self.focus = focus  # auto | url | keys
        self.log: list[str] = []

    # -- plumbing
    def _open_url(self, url: str) -> None:
        self.log.append(f"open {url}")
        if self.dry_run:
            return
        for argv in (["open", url],) if IS_MAC else (["xdg-open", url], ["gio", "open", url]):
            if shutil.which(argv[0]):
                _spawn(argv)
                return
        raise RuntimeError("no open / xdg-open / gio to open links with")

    # -- actions
    def primary(self, s: Session) -> str:
        if s.demo:
            return f"(demo) would open '{s.label}'"
        if s.host_session_id and s.is_desktop:
            return self.open_in_desktop(s)
        if s.alive:
            return self.focus_terminal(s)
        return self.resume(s)

    def secondary(self, s: Session) -> str:
        if s.demo:
            return f"(demo) would resume '{s.label}' in a new tab"
        if s.alive:
            return f"'{s.label}' is still running; click to jump to it instead"
        return self.resume(s)

    def open_in_desktop(self, s: Session) -> str:
        self._open_url(f"claude://code/continue?session={s.host_session_id}")
        return f"Opened '{s.label}' in the Claude app"

    def focus_terminal(self, s: Session) -> str:
        in_warp = s.term_program.lower().startswith("warp") or bool(s.focus_url)
        if self.focus in ("auto", "url"):
            if s.focus_url:
                self._open_url(s.focus_url)
                return f"Jumped to '{s.label}' in Warp"
            if in_warp:
                pane, note = self._pane_for(s)
                if pane:
                    self._open_url(f"{pane['scheme']}://session/{pane['uuid']}")
                    return f"Jumped to '{s.label}' in Warp{note}"
        if in_warp and self.focus in ("auto", "keys"):
            msg = self._focus_by_keys(s)
            if msg:
                return msg
        if not in_warp:
            return f"'{s.label}' runs in {s.term_program or 'an unknown terminal'} (pid {s.pid}), not Warp"
        return f"Couldn't find the Warp tab for '{s.label}' (pid {s.pid})"

    def _pane_for(self, s: Session) -> tuple[dict | None, str]:
        matches = [p for p in warp_panes() if _same_dir(p["cwd"], s.cwd)]
        if not matches:
            return None, ""
        note = f" (guessed: {len(matches)} tabs in that folder)" if len(matches) > 1 else ""
        return matches[0], note

    def _focus_by_keys(self, s: Session) -> str | None:
        pane, note = self._pane_for(s)
        if not pane:
            return None
        idx = pane["tab_index"]
        self.log.append(f"keys tab {idx + 1}")
        if self.dry_run:
            return f"(dry run) would switch to Warp tab {idx + 1}"
        if IS_MAC:
            if _mac_switch_tab(pane["app"], idx):
                return f"Switched to Warp tab {idx + 1} for '{s.label}'{note}"
            return None
        win = _warp_window_id()
        if win:
            subprocess.run(["wmctrl", "-ia", win], timeout=2)
            time.sleep(0.25)
        if idx < 8:
            ok = _send_ctrl_key(str(idx + 1))
        else:
            ok = _send_ctrl_key("1") and all(_send_ctrl_key("Next") for _ in range(idx))
        return f"Switched to Warp tab {idx + 1} for '{s.label}'{note}" if ok else None

    def resume(self, s: Session) -> str:
        claude = shutil.which("claude") or next(
            (str(p) for p in (Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude") if p.exists()),
            "claude",
        )
        cmd = f"{shlex.quote(claude)} --resume {shlex.quote(s.session_id)}"
        cwd = s.cwd if s.cwd and os.path.isdir(s.cwd) else str(Path.home())
        if self.resume_in == "gnome-terminal" and not IS_MAC:
            self.log.append(f"gnome-terminal {cwd}: {cmd}")
            if not self.dry_run:
                _spawn(["gnome-terminal", f"--working-directory={cwd}", "--", "bash", "-lc", f"{cmd}; exec bash"])
            return f"Resuming '{s.label}' in a new terminal"
        title = s.label.replace("{", "(").replace("}", ")")[:40]
        config = "\n".join(
            [
                "# Written by Agent Town each time you reopen an ended Claude Code session.",
                'name = "Agent Town: resume session"',
                f"title = {_toml_str(title)}",
                "",
                "[[panes]]",
                'id = "main"',
                'type = "terminal"',
                f"directory = {_toml_str(cwd)}",
                f"commands = [{_toml_str(cmd)}]",
                "",
            ]
        )
        cfg_dir = TAB_CONFIG_DIR
        self.log.append(f"tab config {cfg_dir / (RESUME_CONFIG + '.toml')}: {cmd}")
        if not self.dry_run:
            cfg_dir.mkdir(parents=True, exist_ok=True)
            (cfg_dir / f"{RESUME_CONFIG}.toml").write_text(config)
        self._open_url(f"warp://tab_config/{RESUME_CONFIG}")
        note = "" if claude != "claude" else " (heads-up: no `claude` CLI found on PATH; install Claude Code if it fails)"
        return f"Resuming '{s.label}' in a new Warp tab{note}"
