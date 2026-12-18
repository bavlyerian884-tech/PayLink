#!/usr/bin/env bash
# Return to a previous release image. Data is untouched; see docs/deployment.md for schema notes.
#   scripts/rollback.sh [tag]      tag defaults to the previous successful release
set -euo pipefail
source "$(dirname "$0")/common.sh"
cd "$ROOT"

TARGET="${1:-$(read_state previous)}"
[ -n "$TARGET" ] || fail "no previous release recorded in $STATE_DIR"
docker image inspect "paylink:$TARGET" >/dev/null 2>&1 || fail "image paylink:$TARGET is not on this machine"
CURRENT="$(read_state current)"
log "rolling back ${CURRENT:-?} -> $TARGET"

export PAYLINK_TAG="$TARGET"
# --no-deps: do not re-run the migration step of an OLDER image against a NEWER schema.
# Migrations must therefore be backward compatible (add first, remove in a later release).
compose up -d --no-build --no-deps app worker mock-electroco mock-aquaco mock-topupnet
wait_healthy || fail "release $TARGET did not become healthy after rollback"

if [ -n "$CURRENT" ] && [ "$CURRENT" != "$TARGET" ]; then write_state previous "$CURRENT"; fi
write_state current "$TARGET"
log "rollback complete: $TARGET is live"
