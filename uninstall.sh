#!/usr/bin/env bash
# Remove Agent Town: its status hook in ~/.claude/settings.json, the agent-town command,
# the app folder, its status files and the Warp tab config it writes for resuming.
# Your other Claude Code settings are left as they are.
set -euo pipefail

dest="${AGENT_TOWN_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/agent-town}"
bindir="${AGENT_TOWN_BIN:-$HOME/.local/bin}"
here="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

app="$dest"
[ -f "$app/agenttown/__main__.py" ] || app="$here"
if [ -f "$app/agenttown/__main__.py" ]; then
  PYTHONPATH="$app" python3 -m agenttown --uninstall-hooks || true
fi

link="$bindir/agent-town"
if [ -L "$link" ] && [ "$(readlink "$link")" = "$dest/agent-town" ]; then
  rm -f "$link" && echo "Removed $link"
fi

if [ -f "$dest/agenttown/__main__.py" ]; then
  rm -rf "$dest/agenttown"
  rm -f "$dest/agent-town" "$dest/install.sh" "$dest/uninstall.sh" "$dest/README.md"
  rmdir "$dest" 2>/dev/null || true
  echo "Removed $dest"
fi

rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/agent-town"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/warp-terminal/tab_configs/agent_town_resume.toml"
cfg="${XDG_CONFIG_HOME:-$HOME/.config}/agent-town"
[ -d "$cfg" ] && echo "Left your settings and sexymod pictures in $cfg (delete it yourself if you want them gone)."
echo "Agent Town is uninstalled."
