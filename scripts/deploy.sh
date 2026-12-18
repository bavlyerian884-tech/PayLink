#!/usr/bin/env bash
# Deploy the full PayLink stack on THIS machine; roll back automatically if it is not healthy.
#   scripts/deploy.sh [tag]        tag defaults to the short git commit
set -euo pipefail
source "$(dirname "$0")/common.sh"
cd "$ROOT"

NEW_TAG="${1:-$(git rev-parse --short=12 HEAD)}"
PREVIOUS_TAG="$(read_state current)"
[ -f "$ENV_FILE" ] || fail "no environment file: create $HOME/paylink.env from .env.example (see docs/deployment.md)"
log "deploying release $NEW_TAG (running now: ${PREVIOUS_TAG:-nothing})"

backup_db "${PREVIOUS_TAG:-initial}"
export PAYLINK_TAG="$NEW_TAG"
compose build
compose up -d --remove-orphans

if wait_healthy && run_smoke; then
  if [ -n "$PREVIOUS_TAG" ] && [ "$PREVIOUS_TAG" != "$NEW_TAG" ]; then write_state previous "$PREVIOUS_TAG"; fi
  write_state current "$NEW_TAG"
  compose ps
  log "release $NEW_TAG is live"
  exit 0
fi

log "release $NEW_TAG FAILED its health/smoke check"
compose logs --tail=60 migrate app worker || true
if [ -n "$PREVIOUS_TAG" ] && [ "$PREVIOUS_TAG" != "$NEW_TAG" ]; then
  log "rolling back to $PREVIOUS_TAG"
  bash "$ROOT/scripts/rollback.sh" "$PREVIOUS_TAG" || fail "rollback also failed: intervene manually (docs/deployment.md)"
  fail "deployment of $NEW_TAG failed; $PREVIOUS_TAG restored"
fi
fail "first deployment failed and there is no previous release to restore"
