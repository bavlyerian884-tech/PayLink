# PayLink Performance & Resilience Report

**Stage:** Load Testing & Resilience<br>
**Source baseline:** `PayLink_Docker_Deployment_Integrated.zip`<br>
**Execution date:** 2026-12-17<br>
**Environment:** Provided sandbox; Docker CLI unavailable; no PostgreSQL server/driver; Locust not installed.

## Executive result

The test harness and isolated recovery test were added. The official 100 payments/second for 60 seconds target was **not measured** in this environment. No performance numbers are claimed. Docker/PostgreSQL outage and live worker/API restart drills were **not executed**.

## Official targets

| Measure | Required target | Result |
|---|---:|---|
| Sustained payment throughput | 100 requests/second for 60 seconds | Not run |
| Duration / expected request volume | 60 seconds / 6,000 requests at target | Not run |
| Double charges | 0 | Not certified by this stage execution |
| Negative wallet balances | 0 | Not certified under PostgreSQL concurrency |
| Biller isolation | Outage of one biller must not stop others | Not run end-to-end |

## Test environment and configuration

- Source code inspected from the supplied integrated ZIP.
- Existing automated suite uses SQLite in-memory fixtures.
- Docker and Docker Compose commands unavailable (`docker: command not found`).
- Locust import unavailable; PostgreSQL driver/service unavailable in this sandbox.
- Load harness: Locust, 1,200 users, 1/12 request/second/user, 60 seconds (100 aggregate RPS target); 1,200 synthetic accounts are prepared to avoid the per-account velocity threshold.
- Target biller: local ElectroCo mock through `POST /api/v1/payments`.

## Results actually observed

| Test | Outcome | Evidence |
|---|---|---|
| Existing project tests | PASS: 68 passed in 3.02s | `python -m pytest -q` |
| New expired-outbox-lease recovery test | PASS | `tests/resilience/test_worker_recovery.py` (included in 69-pass suite) |
| Locust load run | NOT RUN | Locust unavailable; no running Docker stack |
| PostgreSQL DB performance | NOT RUN | No PostgreSQL service/driver |
| Docker DB outage drill | NOT RUN | Docker unavailable |
| Live API/worker restart | NOT RUN | Docker unavailable |
| Live biller outage isolation | NOT RUN | No isolated fault-injection deployment |

## Latency and throughput

Average, median, p95, p99, achieved RPS, success/failure counts, error rate, and database timings: **not measured**. Locust CSV output path is `reports/load-testing/locust_*.csv` when run in the documented environment.

## Payment consistency and recovery

The existing test suite includes coverage for outbox idempotent dispatch, rollback atomicity, notification retries, Unknown-payment re-query success/refusal/timeout, stale SentToBiller recovery, and repeat-safe reconciliation. This report does not upgrade those SQLite unit/integration tests into proof of concurrent PostgreSQL financial consistency. The new test simulates an expired outbox lease and verifies reclaim plus idempotent notification creation.

## Failure scenarios

| Scenario | Status | Limitation |
|---|---|---|
| Temporary PostgreSQL unavailability | Not run | Requires disposable Compose/PostgreSQL |
| Biller timeout/unavailable | Partially covered by existing adapter/Unknown tests | No API-level runtime fault toggle |
| Worker interruption / restart | Deterministic lease recovery test added; live restart not run | Docker unavailable |
| Application restart with pending work | Not run live | Docker unavailable |
| Outbox event recovery | Existing tests + new expired-lease test | SQLite only |
| Notification delivery failure | Existing injected-provider retry test | No real provider credentials; logging adapter by default |
| Unknown payment recovery/reconciliation | Existing worker tests | Not PostgreSQL/live biller |

## Bottlenecks and limitations

1. The 100 RPS target remains unverified; no benchmark should be reported as passing.
2. API payments invoke the in-process mock adapter synchronously; the mock composition is recreated per request, so mock state/fault settings are not shared across requests or processes.
3. Compose currently contains database, migration, API, and worker, but no independent mock biller services or fault injection controls.
4. SQLite does not implement PostgreSQL row-level `SKIP LOCKED` semantics.
5. Notification transport is a local logging provider, not carrier/device delivery.
6. A database-backed concurrency benchmark is still required to assess connection-pool saturation, query latency, lock contention, and wallet ledger correctness.

## Files added

See the delivery summary in the chat and the stage documentation. No application business logic was changed.
