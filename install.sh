#!/usr/bin/env bash
# Install Agent Town for the current user.
#
#   app      ~/.local/share/agent-town      (AGENT_TOWN_HOME to change)
#   command  ~/.local/bin/agent-town        (AGENT_TOWN_BIN to change the folder)
#   hook     ~/.claude/settings.json        (status hook, so "needs you" works; --no-hooks to skip)
#
# Run it again to upgrade; it replaces the app and refreshes the hook. ./uninstall.sh undoes it.
set -euo pipefail

src="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
dest="${AGENT_TOWN_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/agent-town}"
bindir="${AGENT_TOWN_BIN:-$HOME/.local/bin}"
hooks=1

for arg in "$@"; do
  case "$arg" in
    --no-hooks) hooks=0 ;;
    -h|--help) sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

say()  { printf '  %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*"; }

echo "Installing Agent Town"

# ---- requirements -----------------------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required (3.10 or newer) and was not found." >&2; exit 1
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "python3 3.10 or newer is required; found $(python3 -V 2>&1)." >&2; exit 1
fi
[ "$(uname -s)" = Linux ] || warn "Agent Town is built for Linux (it reads /proc); other systems may not work."
[ -f "$src/agenttown/__main__.py" ] || { echo "run this from the unpacked Agent Town folder" >&2; exit 1; }

# ---- app files ----------------------------------------------------------------------------
if [ "$(readlink -f "$src")" != "$(readlink -f "$dest" 2>/dev/null || echo "$dest")" ]; then
  mkdir -p "$dest"
  rm -rf "$dest/agenttown"                       # only our own files are replaced
  cp -R "$src/agenttown" "$dest/agenttown"
  for f in agent-town install.sh uninstall.sh README.md; do
    [ -e "$src/$f" ] && cp "$src/$f" "$dest/$f"
  done
fi
find "$dest/agenttown" -name __pycache__ -type d -prune -exec rm -rf {} +
chmod +x "$dest/agent-town" "$dest/install.sh" "$dest/uninstall.sh" 2>/dev/null || true
say "app       $dest"

mkdir -p "$bindir"
if [ -e "$bindir/agent-town" ] && [ ! -L "$bindir/agent-town" ]; then
  warn "$bindir/agent-town exists and is not our link; left it alone."
else
  ln -sfn "$dest/agent-town" "$bindir/agent-town"
  say "command   $bindir/agent-town"
fi

# ---- Claude Code status hook ------------------------------------------------------------
if [ "$hooks" = 1 ]; then
  if out="$("$dest/agent-town" --install-hooks 2>&1)"; then
    say "hook      $out"
  else
    warn "$out"
    warn "The monitor still works without the hook; it just can't tell when a session needs you."
  fi
else
  say "hook      skipped (--no-hooks)"
fi

# ---- helpful checks ---------------------------------------------------------------------
echo
case ":$PATH:" in
  *":$bindir:"*) ;;
  *) warn "$bindir is not on your PATH yet. Log out and in again, or add this to ~/.bashrc:"
     say  "  export PATH=\"$bindir:\$PATH\"" ;;
esac
if ! command -v warp-terminal >/dev/null 2>&1 && ! command -v warp >/dev/null 2>&1; then
  warn "Warp was not found. Clicking still works for desktop-app sessions."
fi
if ! command -v claude >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/claude" ] && [ ! -x "$HOME/.claude/local/claude" ]; then
  warn "The claude CLI was not found. It's only needed to resume ended sessions in a Warp tab."
fi
if ! python3 -c 'import PIL' >/dev/null 2>&1; then
  say "(optional) sudo apt install python3-pil   needed for sexymod (pictures instead of kids)"
fi
if ! command -v wmctrl >/dev/null 2>&1; then
  say "(optional) sudo apt install wmctrl   lets the keyboard fallback raise the Warp window"
fi
echo "Done. Run: agent-town   (or agent-town --demo to see every mood)"
