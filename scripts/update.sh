#!/usr/bin/env bash
# Pull the latest code and re-run the installer (keeps photos and bot/.env).
#   scripts/update.sh [--dry-run]
set -euo pipefail
FRAME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$FRAME_DIR"
if [ "${1:-}" = "--dry-run" ]; then
    echo "[dry-run] git -C $FRAME_DIR pull --ff-only"
else
    git pull --ff-only
fi
exec "$FRAME_DIR/scripts/install.sh" "$@"
