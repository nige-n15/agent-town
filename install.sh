#!/usr/bin/env bash
# Install Agent Town for the current user.
#
#   app      ~/.local/share/agent-town      (AGENT_TOWN_HOME to change)
#   command  ~/.local/bin/agent-town        (AGENT_TOWN_BIN to change the folder)
#   hook     ~/.claude/settings.json        (status hook, so "needs you" works; --no-hooks to skip)
#
# Run it again to upgrade; it replaces the app and refreshes the hook. ./uninstall.sh undoes it.
set -euo pipefail

# The folder this script is in, following symlinks (macOS before 12.3 has no `readlink -f`).
script_dir() {
  local src="$1" dir
  while [ -L "$src" ]; do
    dir="$(cd -P "$(dirname "$src")" && pwd)"; src="$(readlink "$src")"
    case "$src" in /*) ;; *) src="$dir/$src" ;; esac
  done
  cd -P "$(dirname "$src")" && pwd
}

src="$(script_dir "${BASH_SOURCE[0]}")"
os="$(uname -s)"
dest="${AGENT_TOWN_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/agent-town}"
bindir="${AGENT_TOWN_BIN:-$HOME/.local/bin}"
hooks=1

for arg in ${1+"$@"}; do   # (bash 3.2 on macOS: safe with set -u)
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
  if [ "$os" = Darwin ]; then
    echo "python3 is required (3.9 or newer). Run: xcode-select --install   (or: brew install python)" >&2
  else
    echo "python3 is required (3.9 or newer) and was not found." >&2
  fi
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "python3 3.9 or newer is required; found $(python3 -V 2>&1)." >&2; exit 1
fi
case "$os" in
  Linux|Darwin) ;;
  *) warn "Agent Town is made for Linux and macOS; on $os it may not work." ;;
esac
[ -f "$src/agenttown/__main__.py" ] || { echo "run this from the unpacked Agent Town folder" >&2; exit 1; }

# ---- app files ----------------------------------------------------------------------------
if [ "$src" != "$(cd -P "$dest" 2>/dev/null && pwd || echo "$dest")" ]; then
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
case "$(basename "${SHELL:-bash}")" in zsh) rc="~/.zshrc" ;; *) rc="~/.bashrc" ;; esac
case ":$PATH:" in
  *":$bindir:"*) ;;
  *) if [ "$os" = Darwin ]; then
       warn "$bindir is not on your PATH. Add this line to $rc, then open a new tab:"
     else
       warn "$bindir is not on your PATH yet. Log out and in again, or add this to $rc:"
     fi
     say  "  export PATH=\"$bindir:\$PATH\"" ;;
esac
if [ "$os" = Darwin ]; then
  have_warp=0
  for app in /Applications/Warp.app "$HOME/Applications/Warp.app" /Applications/WarpPreview.app; do
    [ -d "$app" ] && have_warp=1
  done
else
  have_warp=0
  { command -v warp-terminal || command -v warp; } >/dev/null 2>&1 && have_warp=1
fi
[ "$have_warp" = 1 ] || warn "Warp was not found. Clicking still works for desktop-app sessions."
if ! command -v claude >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/claude" ] && [ ! -x "$HOME/.claude/local/claude" ]; then
  warn "The claude CLI was not found. It's only needed to resume ended sessions in a Warp tab."
fi
if ! python3 -c 'import PIL' >/dev/null 2>&1; then
  if [ "$os" = Darwin ]; then
    case "$(command -v python3)" in
      /opt/homebrew/*|/usr/local/*) pil="brew install pillow" ;;
      *) pil="python3 -m pip install --user pillow" ;;
    esac
  else
    pil="sudo apt install python3-pil"
  fi
  say "(optional) $pil   needed for sexymod (pictures instead of kids)"
fi
if [ "$os" = Linux ] && ! command -v wmctrl >/dev/null 2>&1; then
  say "(optional) sudo apt install wmctrl   lets the keyboard fallback raise the Warp window"
fi
echo "Done. Run: agent-town   (or agent-town --demo to see every mood)"
