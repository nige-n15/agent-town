"""Discover Claude Code sessions and what each one is doing.

Everything here is local and read-only:

  ~/.claude/sessions/<pid>.json         registry of interactive sessions (name, status, cwd)
  ~/.claude/projects/<slug>/<id>.jsonl  transcripts (title, last prompt, current tool)
  /proc/<pid>/{stat,environ}            liveness, and the Warp pane the session runs in
  ~/.local/state/agent-town/status/     written by our Claude Code hook (agenttown/hook.py):
                                        tells us when a session is waiting on you
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
HOOK_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "agent-town" / "status"
TAIL_BYTES = 256 * 1024
HEAD_BYTES = 64 * 1024

# Warp exports WARP_FOCUS_URL=warp://session/<32-hex pane uuid> into every local pane.
FOCUS_URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*://session/[0-9a-fA-F]{32}$")
WAITING_WORDS = ("wait", "input", "permission", "approv", "block", "action", "attention")


@dataclass
class Session:
    session_id: str
    name: str = ""
    cwd: str = ""
    pid: int | None = None
    alive: bool = False
    status: str = "ended"  # busy | idle | waiting | ended
    raw_status: str = ""
    status_at: float = 0.0
    waiting_for: str = ""
    kind: str = ""
    entrypoint: str = ""
    host_session_id: str | None = None
    started_at: float = 0.0
    updated_at: float = 0.0
    activity: str = ""
    pending_tool: bool = False
    last_prompt: str = ""
    term_program: str = ""
    focus_url: str | None = None
    transcript: Path | None = None
    demo: bool = False

    @property
    def is_desktop(self) -> bool:
        return self.entrypoint.startswith("claude-desktop") or bool(self.host_session_id)

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.cwd:
            return Path(self.cwd).name or self.cwd
        return self.session_id[:8]

    @property
    def where(self) -> str:
        if self.is_desktop:
            return "app"
        tp = self.term_program.lower()
        if tp.startswith("warp") or self.focus_url:
            return "warp"
        if not self.alive:
            return "cli"
        return tp or "term"


@dataclass
class TranscriptInfo:
    title: str = ""
    first_prompt: str = ""
    last_prompt: str = ""
    activity: str = ""
    pending_tool: bool = False
    cwd: str = ""
    entrypoint: str = ""
    first_ts: float = 0.0
    mtime: float = 0.0


# --------------------------------------------------------------------------- /proc


def _proc_stat(pid: int) -> list[str] | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # Fields after "(comm)": [0]=state(3) [1]=ppid(4) ... [19]=starttime(22)
    return data[data.rindex(")") + 2 :].split()


def _alive(pid: int, proc_start) -> bool:
    st = _proc_stat(pid)
    if st is None or st[0] == "Z":
        return False
    if proc_start:
        return len(st) > 19 and st[19] == str(proc_start)
    return True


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


def _children(pid: int) -> list[int]:
    kids: list[int] = []
    for f in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            kids += [int(c) for c in f.read_text().split()]
        except (OSError, ValueError):
            pass
    return kids


def command_started_since(pid: int, since: float) -> bool:
    """Did this Claude process start a shell command (its Bash tool) after `since`?

    There is no hook for "permission approved", but an approved Bash command shows up right
    away as a child process: bash -c "source ~/.claude/shell-snapshots/snapshot-... && <cmd>".
    """
    boot, hz = _boot_time(), os.sysconf("SC_CLK_TCK")
    for kid in _children(pid):
        st = _proc_stat(kid)
        if not st or len(st) < 20 or st[0] == "Z":
            continue
        if boot + int(st[19]) / hz <= since:
            continue
        try:
            cmd = Path(f"/proc/{kid}/cmdline").read_bytes()
        except OSError:
            continue
        if b"shell-snapshots/snapshot-" in cmd:
            return True
    return False


def _proc_env(pid: int) -> dict[str, str]:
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


def focus_info(pid: int, depth: int = 6) -> tuple[str | None, str]:
    """Return (warp focus url, TERM_PROGRAM) for a process, checking its parents too."""
    term = ""
    while pid and pid > 1 and depth > 0:
        env = _proc_env(pid)
        term = term or env.get("TERM_PROGRAM", "")
        url = env.get("WARP_FOCUS_URL")
        if url and FOCUS_URL_RE.match(url):
            return url, term
        for k, v in env.items():
            if "WARP" in k and FOCUS_URL_RE.match(v):
                return v, term
        st = _proc_stat(pid)
        pid = int(st[1]) if st and len(st) > 1 else 0
        depth -= 1
    return None, term


# --------------------------------------------------------------------------- transcripts


def _iso(ts) -> float:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _read_jsonl(path: Path, tail: bool) -> list[dict]:
    try:
        with open(path, "rb") as f:
            if tail:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - TAIL_BYTES))
                data = f.read()
                partial = size > TAIL_BYTES
            else:
                data = f.read(HEAD_BYTES)
                partial = False
    except OSError:
        return []
    lines = data.split(b"\n")
    if partial:
        lines = lines[1:]
    if not tail:
        lines = lines[:-1]  # last one may be cut off
    out = []
    for ln in lines:
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    return out


def _one_line(text: str, limit: int = 80) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool(name: str | None, inp) -> str:
    name = name or "tool"
    inp = inp if isinstance(inp, dict) else {}
    short = name.split("__")[-1] if name.startswith("mcp__") else name
    detail = ""
    if name == "Bash":
        detail = inp.get("description") or inp.get("command") or ""
    elif name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        detail = Path(str(inp.get("file_path") or inp.get("notebook_path") or "")).name
    elif name in ("Grep", "Glob"):
        detail = inp.get("pattern") or ""
    elif name == "WebFetch":
        detail = urlparse(str(inp.get("url") or "")).netloc
    elif name == "WebSearch":
        detail = inp.get("query") or ""
    elif name in ("Task", "Agent"):
        detail = inp.get("description") or ""
    detail = _one_line(detail, 60)
    return f"{short}: {detail}" if detail else short


def _prompt_text(msg) -> str:
    if not isinstance(msg, dict):
        return ""
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get("type") == "text":
                return b.get("text") or ""
    return ""


def summarize(tail: list[dict]) -> TranscriptInfo:
    info = TranscriptInfo()
    resolved: set[str] = set()
    for e in reversed(tail):
        t = e.get("type")
        if not info.title:
            info.title = e.get("customTitle") or e.get("agentName") or (e.get("summary") if t == "summary" else "") or ""
        if t == "last-prompt" and not info.last_prompt:
            info.last_prompt = e.get("lastPrompt") or ""
        if not info.cwd and e.get("cwd"):
            info.cwd = e["cwd"]
        if not info.entrypoint and e.get("entrypoint"):
            info.entrypoint = e["entrypoint"]
        if e.get("isSidechain"):
            continue
        msg = e.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if t == "user" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    resolved.add(b.get("tool_use_id"))
        elif t == "assistant" and isinstance(content, list) and not info.activity:
            blocks = [b for b in content if isinstance(b, dict)]
            if blocks:
                last = blocks[-1]
                kind = last.get("type")
                if kind == "tool_use":
                    info.activity = describe_tool(last.get("name"), last.get("input"))
                    info.pending_tool = last.get("id") not in resolved
                elif kind == "thinking":
                    info.activity = "thinking"
                elif kind == "text":
                    info.activity = "writing"
    return info


def first_prompt(head: list[dict]) -> tuple[str, float]:
    ts = 0.0
    for e in head:
        if not ts and e.get("timestamp"):
            ts = _iso(e["timestamp"])
        if e.get("type") == "user" and not e.get("isSidechain"):
            text = _prompt_text(e.get("message")).strip()
            if text and not text.startswith("<"):
                return text, ts
    return "", ts


# --------------------------------------------------------------------------- store


def _hook_state(sid: str) -> dict | None:
    try:
        d = json.loads((HOOK_DIR / f"{sid}.json").read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("ts"), (int, float)) else None


def _apply_hook(s: Session) -> None:
    """Blend in what the status hook saw. The registry knows busy/idle well; only the hook
    knows a session is stuck on a permission prompt or a question."""
    h = _hook_state(s.session_id)
    if not h or h["ts"] < s.started_at - 1:
        return
    if h.get("status") == "waiting":
        # Interrupted (Esc) or otherwise moved on without a hook firing: the registry says idle
        # and changed after the prompt appeared.
        if s.raw_status and s.status == "idle" and s.status_at > h["ts"] + 1:
            return
        # You approved and the command is running: no hook fires until it finishes.
        if h.get("event") != "PreToolUse" and s.pid and command_started_since(s.pid, h["ts"]):
            s.status = "busy"
            return
        s.status = "waiting"
        s.waiting_for = str(h.get("detail") or "")
    elif not s.raw_status and h.get("status") in ("busy", "idle"):
        s.status = h["status"]


def _map_status(raw: str) -> str:
    r = (raw or "").lower()
    if r in ("busy", "running", "working", "thinking", "streaming"):
        return "busy"
    if any(w in r for w in WAITING_WORDS):
        return "waiting"
    return "idle"


class SessionStore:
    def __init__(self, history_hours: float = 12.0, max_sessions: int = 40):
        self.history_hours = history_hours
        self.max_sessions = max_sessions
        self._cache: dict[Path, tuple[tuple[int, int], TranscriptInfo]] = {}
        self._heads: dict[Path, tuple[str, float]] = {}

    def _transcript_for(self, sid: str, cwd: str) -> Path | None:
        projects = CLAUDE_DIR / "projects"
        if cwd:
            p = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{sid}.jsonl"
            if p.exists():
                return p
        return next(iter(projects.glob(f"*/{sid}.jsonl")), None)

    def _info(self, path: Path) -> TranscriptInfo | None:
        try:
            st = path.stat()
        except OSError:
            return None
        key = (st.st_mtime_ns, st.st_size)
        hit = self._cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        info = summarize(_read_jsonl(path, tail=True))
        if path not in self._heads:
            self._heads[path] = first_prompt(_read_jsonl(path, tail=False))
        info.first_prompt, info.first_ts = self._heads[path]
        info.mtime = st.st_mtime
        self._cache[path] = (key, info)
        return info

    def scan(self) -> list[Session]:
        cutoff = time.time() - self.history_hours * 3600
        found: dict[str, Session] = {}

        reg = CLAUDE_DIR / "sessions"
        for f in reg.glob("*.json") if reg.is_dir() else []:
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            sid, pid = d.get("sessionId"), d.get("pid")
            if not sid or not isinstance(pid, int):
                continue
            s = Session(
                session_id=sid,
                pid=pid,
                alive=_alive(pid, d.get("procStart")),
                cwd=d.get("cwd") or "",
                name=d.get("name") or "",
                kind=d.get("kind") or "",
                entrypoint=d.get("entrypoint") or "",
                host_session_id=d.get("hostSessionId"),
                started_at=(d.get("startedAt") or 0) / 1000,
                updated_at=max(d.get("updatedAt") or 0, d.get("statusUpdatedAt") or 0) / 1000,
                raw_status=d.get("status") or "",
                status_at=(d.get("statusUpdatedAt") or 0) / 1000,
            )
            prev = found.get(sid)
            if prev and (prev.alive, prev.started_at) >= (s.alive, s.started_at):
                continue
            found[sid] = s

        projects = CLAUDE_DIR / "projects"
        for t in projects.glob("*/*.jsonl") if projects.is_dir() else []:
            sid = t.stem
            if sid in found:
                found[sid].transcript = found[sid].transcript or t
                continue
            try:
                mtime = t.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                found[sid] = Session(session_id=sid, transcript=t, updated_at=mtime)

        out = []
        for s in found.values():
            if s.transcript is None:
                s.transcript = self._transcript_for(s.session_id, s.cwd)
            info = self._info(s.transcript) if s.transcript else None
            if info:
                s.name = s.name or info.title or _one_line(info.first_prompt, 40)
                s.cwd = s.cwd or info.cwd
                s.entrypoint = s.entrypoint or info.entrypoint
                s.last_prompt = info.last_prompt or info.first_prompt
                s.activity = info.activity
                s.pending_tool = info.pending_tool
                s.updated_at = max(s.updated_at, info.mtime)
                s.started_at = s.started_at or info.first_ts or info.mtime
            if not s.alive and s.updated_at < cutoff:
                continue
            if s.alive:
                s.status = _map_status(s.raw_status)
                _apply_hook(s)
                s.focus_url, s.term_program = focus_info(s.pid)
            else:
                s.status = "ended"
            out.append(s)

        # Live agents keep their seat (ordered by start); sleeping ones line up after, newest first.
        live = sorted((s for s in out if s.alive), key=lambda s: (s.started_at, s.session_id))
        ended = sorted((s for s in out if not s.alive), key=lambda s: -s.updated_at)
        return (live + ended)[: self.max_sessions]


def demo_sessions() -> list[Session]:
    now = time.time()
    rows = [
        ("api-server", "busy", "Bash: run the test suite", "warp"),
        ("landing-page", "waiting", "Edit: Hero.tsx", "warp"),
        ("data-pipeline", "idle", "writing", "warp"),
        ("infra", "busy", "thinking", "app"),
        ("docs-site", "ended", "", "warp"),
        ("old-spike", "ended", "", "cli"),
    ]
    out = []
    for i, (name, status, act, where) in enumerate(rows):
        out.append(
            Session(
                session_id=f"demo-{i:02d}-{name}",
                name=name,
                cwd=f"~/Projects/{name}",
                alive=status != "ended",
                status=status,
                activity=act,
                waiting_for="allow Bash: npm run build?" if status == "waiting" else "",
                last_prompt="make the tests pass and tidy up the README",
                started_at=now - 600 * (i + 1),
                updated_at=now - 90 * (i + 1),
                term_program="WarpTerminal" if where == "warp" else "",
                entrypoint="claude-desktop" if where == "app" else "cli",
                demo=True,
            )
        )
    return out
