#!/usr/bin/env bash
# update.sh — Download fresh Monitor API documentation and detect changes.
#
# Usage:
#   ./update.sh           # Download, compare, convert, write changes.json
#   ./update.sh --dry-run # Report what would change, no modifications
#
# After running: follow UPDATE-WORKFLOW.md for next steps.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SITE_DIR="$SCRIPT_DIR/api.monitor.se"
CHANGES_FILE="$SCRIPT_DIR/changes.json"
DRY_RUN=false

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=true ;;
    *) echo "Unknown argument: $arg" >&2; exit 1 ;;
  esac
done

log() { echo "[$(date +%H:%M:%S)] $*"; }

# Create temp directory; clean up on exit
TMPDIR="$(mktemp -d -t monitor-api-update.XXXXXX)"
trap 'rm -rf "$TMPDIR"' EXIT

log "Temp dir: $TMPDIR"

# ── Download API schemas ────────────────────────────────────────────────────
log "Downloading API schema HTML..."
wget \
  --quiet \
  --mirror \
  --adjust-extension \
  --no-convert-links \
  --no-parent \
  --domains api.monitor.se \
  -P "$TMPDIR" \
  https://api.monitor.se/api/toc.html

# ── Download developer guide articles ──────────────────────────────────────
log "Downloading developer guide HTML..."
wget \
  --quiet \
  --mirror \
  --adjust-extension \
  --no-convert-links \
  --no-parent \
  --domains api.monitor.se \
  -P "$TMPDIR" \
  https://api.monitor.se/articles/toc.html

log "Download complete."

# ── Compare and convert ─────────────────────────────────────────────────────
DRY_RUN_FLAG=""
if $DRY_RUN; then
  DRY_RUN_FLAG="--dry-run"
fi

python3 "$SCRIPT_DIR/compare_update.py" \
  --old "$SITE_DIR" \
  --new "$TMPDIR/api.monitor.se" \
  --out "$CHANGES_FILE" \
  $DRY_RUN_FLAG
