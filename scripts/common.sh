#!/usr/bin/env bash
# Shared helpers for deploy.sh and rollback.sh (sourced, not executed).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${PAYLINK_DEPLOY_STATE:-$HOME/.paylink-deploy}"   # lives OUTSIDE the checkout (it is cleaned on every run)
ENV_FILE="${PAYLINK_ENV_FILE:-$HOME/paylink.env}"             # real secrets of this machine, never committed
[ -f "$ENV_FILE" ] || ENV_FILE="$ROOT/.env"
mkdir -p "$STATE_DIR/backups"

log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
fail() { log "ERROR: $*"; exit 1; }

compose()     { docker compose --env-file "$ENV_FILE" "$@"; }
read_state()  { [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }
write_state() { printf '%s\n' "$2" > "$STATE_DIR/$1"; }

api_url() {
  local port host
  port="$(grep -E '^PAYLINK_API_PORT=' "$ENV_FILE" 2>/dev/null | cut -d= -f2 || true)"
  host="$(grep -E '^PAYLINK_API_HOST=' "$ENV_FILE" 2>/dev/null | cut -d= -f2 || true)"
  printf 'http://%s:%s' "${host:-127.0.0.1}" "${port:-8000}"
}

# Health check: the API must answer /health within ~2 minutes.
wait_healthy() {
  local url attempts="${HEALTH_ATTEMPTS:-60}" i
  url="$(api_url)/health"
  for i in $(seq 1 "$attempts"); do
    if curl -fsS --max-time 3 "$url" >/dev/null 2>&1; then log "healthy: $url"; return 0; fi
    sleep "${HEALTH_INTERVAL:-2}"
  done
  log "not healthy after $attempts attempts: $url"; return 1
}

# Optional deep check: pay a bill through the mock billers (set PAYLINK_DEPLOY_SMOKE=false to skip).
run_smoke() {
  [ "${PAYLINK_DEPLOY_SMOKE:-true}" = "true" ] || { log "smoke test skipped"; return 0; }
  python3 "$ROOT/scripts/e2e_smoke.py" "$(api_url)"
}

# Best-effort logical backup before a release (kept: last 5).
backup_db() {
  local tag="$1" out="$STATE_DIR/backups/before-$1.sql"
  if compose ps --status running db 2>/dev/null | grep -q db; then
    if compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$out" 2>/dev/null; then
      log "database backup: $out"
      ls -1t "$STATE_DIR"/backups/before-*.sql 2>/dev/null | tail -n +6 | xargs -r rm -f
    else rm -f "$out"; log "backup skipped (pg_dump failed)"; fi
  else log "backup skipped (database not running yet: first deployment)"; fi
}
