#!/bin/bash
# Fetch ugreen-fan at the pinned commit into tests/.cache/ugreen-fan, apply our zones patch and
# run its unit tests. The panel test imports ugreen-fan from there.
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# shellcheck source=/dev/null
. "$ROOT/ugreen-fan/UPSTREAM"
DEST="$ROOT/tests/.cache/ugreen-fan"
if [ ! -d "$DEST/.git" ]; then
    mkdir -p "$(dirname "$DEST")"
    git clone --quiet "$UPSTREAM_REPO" "$DEST"
fi
git -C "$DEST" checkout --quiet --force "$UPSTREAM_COMMIT"
git -C "$DEST" clean -fdq
git -C "$DEST" apply "$ROOT/ugreen-fan/zones.patch"
(cd "$DEST" && python3 -m unittest -q 2>&1 | tail -3)
echo "ugreen-fan $UPSTREAM_COMMIT + zones.patch ready in $DEST"
