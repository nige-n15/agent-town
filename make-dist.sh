#!/usr/bin/env bash
# Build dist/agent-town-<version>.tar.gz: copy it to another computer, then
#   tar xzf agent-town-<version>.tar.gz && ./agent-town-<version>/install.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

version="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' agenttown/__init__.py)"
name="agent-town-$version"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

mkdir -p "$stage/$name/agenttown" dist
cp agenttown/*.py "$stage/$name/agenttown/"
cp agent-town install.sh uninstall.sh README.md "$stage/$name/"
chmod 755 "$stage/$name/agent-town" "$stage/$name/install.sh" "$stage/$name/uninstall.sh"
chmod 644 "$stage/$name/README.md" "$stage/$name/agenttown/"*.py

tar --owner=0 --group=0 --numeric-owner -C "$stage" -czf "dist/$name.tar.gz" "$name"
echo "dist/$name.tar.gz"
tar -tzf "dist/$name.tar.gz"
