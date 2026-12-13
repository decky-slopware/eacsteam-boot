#!/bin/bash
# Build the Decky plugin zip: eacsteam/{plugin.json,package.json,main.py,dist/,eacsteam/<tool>}
# Usage: scripts/package-decky.sh [outdir]
# Rebuilds the frontend when pnpm is available; otherwise uses the committed decky/dist/index.js
# (so it also works on the Deck/Ally itself).
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-$repo/build}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
if command -v pnpm >/dev/null; then
    (cd "$repo/decky" && pnpm install --frozen-lockfile >/dev/null && pnpm run build >/dev/null)
else
    echo "pnpm not found: using the committed decky/dist/index.js" >&2
fi
p="$work/eacsteam"
mkdir -p "$p/dist" "$p/eacsteam"
cp "$repo/decky/plugin.json" "$repo/decky/package.json" "$repo/decky/main.py" "$p/"
cp "$repo/decky/dist/index.js" "$p/dist/"
for d in bin lib config units scripts; do cp -r "$repo/$d" "$p/eacsteam/"; done
cp "$repo/README.md" "$p/"
find "$p" -name __pycache__ -prune -exec rm -rf {} +
mkdir -p "$out"
ver=$(python3 -c "import json;print(json.load(open('$repo/decky/package.json'))['version'])")
(cd "$work" && rm -f "$out/eacsteam-$ver-decky.zip" && python3 -m zipfile -c "$out/eacsteam-$ver-decky.zip" eacsteam)
echo "$out/eacsteam-$ver-decky.zip"
