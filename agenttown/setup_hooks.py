"""Add or remove Agent Town's status hook in Claude Code's user settings (~/.claude/settings.json).

Only entries whose command runs agenttown/hook.py are touched; everything else in the file is
kept as it is. The first time the file is changed, a copy is saved next to it as
settings.json.before-agent-town.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

HOOK_SCRIPT = Path(__file__).resolve().with_name("hook.py")
MARKER = "agenttown/hook.py"

# (event, matcher or None for every occurrence, run in the background)
SPEC = [
    ("UserPromptSubmit", None, False),
    ("PreToolUse", "AskUserQuestion|ExitPlanMode", False),
    ("PermissionRequest", None, False),
    ("Notification", "permission_prompt|elicitation_dialog|idle_prompt", False),
    ("PostToolUse", None, True),
    ("PostToolUseFailure", None, True),
    ("Stop", None, False),
    ("SessionStart", None, False),
    ("SessionEnd", None, False),
]


def settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(base) / "settings.json"


def hook_command() -> str:
    python = sys.executable or "python3"
    return f"{shlex.quote(python)} -I {shlex.quote(str(HOOK_SCRIPT))}"


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text()
    if not text.strip():
        return {}
    data = json.loads(text)  # let a broken file stop us rather than overwrite it
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".before-agent-town")
    if path.exists() and not backup.exists():
        backup.write_bytes(path.read_bytes())
    tmp = path.with_name(f".{path.name}.agent-town.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def _strip(data: dict) -> int:
    """Remove our hook entries in place; return how many were removed."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    removed = 0
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                inner = [h for h in g["hooks"] if not (isinstance(h, dict) and MARKER in str(h.get("command", "")))]
                removed += len(g["hooks"]) - len(inner)
                if not inner:
                    continue
                g = {**g, "hooks": inner}
            kept_groups.append(g)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if not hooks:
        del data["hooks"]
    return removed


def install(path: Path | None = None) -> str:
    path = path or settings_path()
    data = _load(path)
    _strip(data)
    hooks = data.setdefault("hooks", {})
    cmd = hook_command()
    for event, matcher, background in SPEC:
        entry: dict = {"type": "command", "command": cmd, "timeout": 10}
        if background:
            entry["async"] = True
        group: dict = {"hooks": [entry]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks.setdefault(event, []).append(group)
    _save(path, data)
    return f"Agent Town status hook added to {path} ({len(SPEC)} events). New Claude Code sessions pick it up."


def uninstall(path: Path | None = None) -> str:
    path = path or settings_path()
    if not path.exists():
        return f"No {path}; nothing to remove."
    data = _load(path)
    n = _strip(data)
    if not n:
        return f"No Agent Town hooks in {path}."
    _save(path, data)
    return f"Removed {n} Agent Town hook entries from {path}."


def installed(path: Path | None = None) -> bool:
    try:
        data = _load(path or settings_path())
    except (OSError, ValueError):
        return False
    return MARKER in json.dumps(data.get("hooks", {}))
