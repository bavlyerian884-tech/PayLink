#!/usr/bin/env bash
# Run only against a disposable test Compose project/database.
set -euo pipefail
: "${PAYLINK_TEST_CONFIRMATION:?Set PAYLINK_TEST_CONFIRMATION=I-UNDERSTAND-THIS-IS-TEST-DATA}"
[[ "$PAYLINK_TEST_CONFIRMATION" == "I-UNDERSTAND-THIS-IS-TEST-DATA" ]] || { echo 'Refusing to run without explicit test confirmation' >&2; exit 2; }

echo '1/5 Baseline health'
curl --fail --silent http://127.0.0.1:8000/health
echo
echo '2/5 Restart worker; durable pending work should be processed after restart'
docker compose restart worker
sleep 6
docker compose ps worker
echo '3/5 Restart API; database and worker should remain available'
docker compose restart app
sleep 5
curl --fail --silent http://127.0.0.1:8000/health
echo
echo '4/5 PostgreSQL outage drill (brief interruption)'
docker compose stop db
sleep 5
docker compose start db
for attempt in {1..30}; do
  if docker compose exec -T db pg_isready -U "${POSTGRES_USER:?Set POSTGRES_USER}" -d "${POSTGRES_DB:?Set POSTGRES_DB}" >/dev/null 2>&1; then break; fi
  sleep 2
done
docker compose ps db
echo '5/5 Restart app and worker after database recovery'
docker compose restart app worker
sleep 8
curl --fail --silent http://127.0.0.1:8000/health
echo
echo 'Infrastructure drill commands completed. Verify pending outbox/notification/payment rows and ledger invariants with the SQL checklist in docs/testing/load-and-resilience.md.'
