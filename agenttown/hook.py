#!/usr/bin/env python3
"""Claude Code hook for Agent Town: records what each session is doing.

Claude Code runs this on the events listed in setup_hooks.SPEC, passing the event as JSON on
stdin. It keeps one small file per session in ~/.local/state/agent-town/status/<session>.json,
which the monitor reads so a session waiting on a permission prompt or a question shows up as
"needs you".

It is standalone (stdlib only, no package imports), prints nothing and always exits 0, so it
can never block or change what Claude does.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "agent-town" / "status"
SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
KEEP_DAYS = 3
WAITING_TOOLS = {"AskUserQuestion": "has a question for you", "ExitPlanMode": "plan ready for review"}
FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit")
# Warp exports WARP_FOCUS_URL=warp://session/<32-hex pane uuid> into every local pane, and the
# hook inherits it from Claude Code: noting it here tells the monitor which tab to jump to
# without reading another process's environment (which macOS makes hard).
FOCUS_URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*://session/[0-9a-fA-F]{32}$")


def _describe(tool: str, inp: object) -> str:
    inp = inp if isinstance(inp, dict) else {}
    if tool == "Bash":
        what = inp.get("description") or inp.get("command") or ""
        return f"Bash: {what}" if what else "Bash"
    if tool in FILE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or ""
        return f"{tool} {os.path.basename(str(path))}" if path else tool
    if tool == "WebFetch" and inp.get("url"):
        return f"fetch {inp['url']}"
    if tool.startswith("mcp__"):
        return tool.split("__")[-1].replace("_", " ")
    return tool or "a tool"


def classify(ev: dict) -> tuple[str, str, str] | None:
    """Map a hook event to (status, detail, tool_use_id), or None to leave the status alone."""
    name = ev.get("hook_event_name") or ""
    tool = ev.get("tool_name") or ""
    tid = ev.get("tool_use_id") or ""
    if name == "PermissionRequest":
        return "waiting", f"allow {_describe(tool, ev.get('tool_input'))}?", tid
    if name == "PreToolUse":
        return ("waiting", WAITING_TOOLS[tool], tid) if tool in WAITING_TOOLS else None
    if name == "Notification":
        kind = ev.get("notification_type") or ""
        if kind in ("permission_prompt", "elicitation_dialog"):
            return "waiting", ev.get("message") or "needs your input", ""
        return ("idle", "", "") if kind == "idle_prompt" else None
    if name in ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure"):
        return "busy", "", tid
    if name in ("Stop", "SessionStart"):
        return "idle", "", ""
    if name == "SessionEnd":
        return "ended", "", ""
    return None


def _terminal() -> tuple[str, str]:
    """(Warp focus url or "", TERM_PROGRAM) of the terminal this session runs in."""
    url = os.environ.get("WARP_FOCUS_URL") or ""
    if not FOCUS_URL_RE.match(url):
        url = next((v for k, v in os.environ.items() if "WARP" in k and FOCUS_URL_RE.match(v)), "")
    return url, os.environ.get("TERM_PROGRAM") or ""


def _read(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def record(ev: dict, status: str, detail: str, tid: str, now: float) -> None:
    sid = ev["session_id"]
    event = ev.get("hook_event_name") or ""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{sid}.json"
    with open(STATE_DIR / ".lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        cur = _read(path)
        if cur:
            if cur.get("ts", 0) > now:
                return  # a later event already landed (async hooks can finish out of order)
            if cur.get("status") == "waiting":
                # The terminal's own "needs permission" notice follows PermissionRequest; keep
                # the more specific detail that one recorded.
                if status == "waiting" and event == "Notification":
                    return
                # Another tool finishing (parallel calls) doesn't answer the prompt that's open.
                if (status == "busy" and event.startswith("PostToolUse") and tid
                        and cur.get("tool_use_id") and tid != cur["tool_use_id"]):
                    return
        rec = {
            "session_id": sid,
            "status": status,
            "detail": detail[:200],
            "event": event,
            "tool_use_id": tid,
            "cwd": ev.get("cwd") or "",
            "ts": now,
        }
        rec["focus_url"], rec["term_program"] = _terminal()
        tmp = path.with_name(f".{sid}.tmp")
        tmp.write_text(json.dumps(rec))
        os.replace(tmp, path)


def prune(now: float) -> None:
    for f in STATE_DIR.glob("*.json"):
        try:
            if now - f.stat().st_mtime > KEEP_DAYS * 86400:
                f.unlink()
        except OSError:
            pass


def main() -> None:
    now = time.time()
    try:
        ev = json.load(sys.stdin)
        if not isinstance(ev, dict) or not SID_RE.match(str(ev.get("session_id") or "")):
            return
        hit = classify(ev)
        if hit:
            record(ev, *hit, now)
        if ev.get("hook_event_name") == "SessionStart":
            prune(now)
    except BaseException:  # never disturb Claude Code, whatever happens
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)
