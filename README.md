# PayLink

Bill-payment and wallet backend for the PayLink year-work project: customers pay electricity, water and mobile bills from a wallet through mock biller services, with a ledger-based wallet, idempotent payments, a payment state machine, event-driven workers and a CI/CD pipeline that deploys the stack locally.

## Run it (two commands)

Prerequisites: Docker Engine or Docker Desktop with Compose v2.

```bash
cp .env.example .env
docker compose up --build -d
```

That starts PostgreSQL, runs the migrations and seed, then starts the API, the worker and **three separate mock biller containers** (ElectroCo, AquaCo, TopUpNet). The `.env.example` values are development-only defaults; replace every secret before any shared deployment (see the comments in the file).

- API docs (Swagger UI): http://localhost:8000/docs - health: http://localhost:8000/health
- Demo accounts (created by the seed step, password `PAYLINK_DEMO_PASSWORD` from `.env`): admin `01000000001`, support `01000000002`, agent `01000000003` (agent code `AG-DEMO`). Register your own customer with `POST /api/v1/auth/register`.
- Verify the whole flow: `python scripts/e2e_smoke.py` (pays a bill through the ElectroCo container, repeats it with the same Idempotency-Key, makes AquaCo refuse an over-bill payment and checks the refund, and waits for the TopUpNet callback).

Stop with `docker compose down` (keeps data). `docker compose down -v` deletes the database.

## Mock billers (separate containers)

| Biller | Container / host port | Protocol | Demo data |
|---|---|---|---|
| ElectroCo (API v2) | `mock-electroco` / 9001 | REST JSON, integer piasters, HMAC-signed | meter `METER-123` = 350.00 EGP |
| AquaCo | `mock-aquaco` / 9002 | SOAP-style XML, 3 s latency, refuses amounts above the bill | account `WATER-123` = 125.50 EGP |
| TopUpNet | `mock-topupnet` / 9003 | async REST; answers `accepted`, then calls back (signed) | any phone number |
| NetCo | not built (optional) | daily batch CSV | catalog entry is disabled |

Each mock exposes `/health` and `/_admin/*` endpoints (published on 127.0.0.1 only) to make it fail on purpose:

```bash
# ElectroCo answers in 12 s -> payment becomes UNKNOWN, money stays held (hard case 2)
curl -X POST localhost:9001/_admin/behaviour -H 'content-type: application/json' -d '{"latency_seconds": 12}'
# ElectroCo declines every payment -> FAILED, hold released, REFUNDED
curl -X POST localhost:9001/_admin/behaviour -H 'content-type: application/json' -d '{"refuse_with": "Account suspended"}'
# TopUpNet sends the same callback twice -> completes once, duplicate ignored (hard case 6)
curl -X POST localhost:9003/_admin/callbacks -H 'content-type: application/json' -d '{"reference": "TN-...", "repeat": 2}'
# biller outage: payments to the other billers keep working
docker compose stop mock-aquaco
```

The API talks to the mocks through the same adapter classes used in unit tests; only the transport differs (`app/billers/transports.py`). Unit tests keep the fast in-process mocks (`PAYLINK_BILLER_MODE=inprocess`, the default outside compose).

## Services

- `db`: PostgreSQL 16 with a persistent named volume.
- `migrate`: one-shot `alembic upgrade head` followed by `python -m app.seed` (billers, configuration rows, demo staff accounts when `PAYLINK_SEED_DEMO_USERS=true`); idempotent.
- `app`: FastAPI API (2 uvicorn workers, load shedding with HTTP 503 above `PAYLINK_LIMIT_CONCURRENCY`), non-root, read-only filesystem, health-checked at `/health`.
- `worker`: outbox, notification, payment re-query and nightly reconciliation process (single instance).
- `mock-electroco`, `mock-aquaco`, `mock-topupnet`: the mock biller services above.

Useful commands:

```bash
docker compose ps
docker compose logs -f app worker
docker compose run --rm migrate      # re-run migrations and seed
```

Place daily biller settlement CSV files in `./settlements` (mounted read-only into the worker).

## CI/CD, local deployment and rollback

`.github/workflows/ci.yml`: every push builds, lints (ruff), runs all tests with coverage (overall and `app/domain` >= 70 %), builds the images, starts the full compose stack and runs `scripts/e2e_smoke.py`. On `main` the `deploy-local` job runs `scripts/deploy.sh` on a self-hosted runner (the team laptop): it backs up the database, builds an image tagged with the commit, starts the stack, health-checks it, smoke-tests it and **rolls back automatically** if that fails. Manual rollback: `scripts/rollback.sh` or *Actions -> PayLink CI -> Run workflow -> rollback*. Runner setup and rollback details: [docs/deployment.md](docs/deployment.md).

## API and development

### Run locally without Docker

Set `DATABASE_URL` to a PostgreSQL connection string and `PAYLINK_JWT_SECRET` to a random secret of at least 32 characters, then:

```bash
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
```

### Authentication

Register with `POST /api/v1/auth/register`, then log in with `POST /api/v1/auth/login`. Send the returned access token as `Authorization: Bearer <token>`. Access tokens expire after one hour. Registration always creates a basic customer; privileged roles are provisioned by the seed step (demo accounts, development only) or by a trusted bootstrap process, never by public registration. An admin upgrades a customer with `POST /api/v1/admin/users/{user_id}/verification` (FR-2).

### API endpoint groups

- Authentication and profile: `/auth/register`, `/auth/login`, `/users/me`
- Wallet: `/wallet`, `/wallet/transactions`, `/wallet/top-ups`
- Catalog and inquiry: `/billers`, `/inquiries`
- Payments: `/payments`, `/payments/{payment_id}`, `/payments/reference/{reference}`, `/callbacks/topupnet`
- Agent: `/agent/profile`, `/agent/commissions`, `/agent/payments`
- Support: account and wallet block/unblock, payment reference search, refund review, audit logs
- Admin: biller and service management, runtime configuration, daily report

All money is represented using `Decimal`/SQL `NUMERIC`; wallet balances are calculated from append-only ledger entries. Payment and top-up requests accept an `Idempotency-Key` header. Sensitive configuration is read from environment variables.

## Database

The existing SQLAlchemy schema and Alembic migration are retained. It contains the original relational schema plus the `outbox_events` table (23 tables total). PostgreSQL is the runtime database; SQLite is used for isolated automated tests. The request-scoped SQLAlchemy dependency rolls back on unhandled exceptions and closes sessions.

## Tests

```bash
python -m pip install -r requirements.txt
python -m pip install pytest-cov
python -m pytest -q
python -m pytest --cov=app.domain --cov-report=term --cov-fail-under=70 -q
```

Everything runs with `ruff check .` clean and the test suite green (91 tests; about 84 % line coverage overall and 93 % on `app/domain`, measured with Python 3.12). The compose stack, migrations, seed, payment flow, duplicate-key race, simultaneous-spend case and biller-outage isolation were additionally exercised against a real PostgreSQL 16 and the real mock biller services; results are in [docs/testing/load-and-resilience.md](docs/testing/load-and-resilience.md). Docker image builds were not run in the authoring environment: CI is the authoritative check.

## Existing business modules

The project retains the existing biller adapters, payment state machine, wallet domain service, fee strategies, fraud chain, notifications, retries and reconciliation modules. The HTTP layer persists API operations through the SQLAlchemy models and uses the existing biller router for outbound payment requests.

## Known implementation boundaries

- NetCo (batch CSV) is optional in the brief and is not integrated; its catalog entry is disabled.
- The domain services under `app/domain` are in-memory and fully unit-tested; the HTTP layer persists through SQLAlchemy and calls the same biller adapters. Moving the domain services behind shared repositories is future work (see the final report).
- Bill inquiry is implemented for ElectroCo v2 and AquaCo; TopUpNet is prepaid, so the customer enters the amount.
- TopUpNet callbacks require `X-TopUpNet-Signature: sha256=<hex>` (HMAC-SHA256 over the raw body, `TOPUPNET_CALLBACK_SECRET`); missing or invalid signatures get 401.
- SMS/push use a logging transport behind an adapter interface; no real provider credentials are included.
- Agent delegated payments and commission crediting work for successful synchronous biller responses; the agent wallet must exist (the seed creates one for `AG-DEMO`).
- Throughput: see the measured numbers and the 100 payments/s caveat in [docs/testing/load-and-resilience.md](docs/testing/load-and-resilience.md).

## ElectroCo API v2 integration

ElectroCo is wired to the v2 adapter by the biller factory. The legacy `ElectroCoAdapter` class remains available for v1 compatibility and is not used by the ElectroCo factory registration. AquaCo and TopUpNet contracts are unchanged.

### Contract decisions (the student brief leaves these protocol details open)

- **Encoding:** UTF-8 JSON. Requests use deterministic compact JSON (`sort_keys`, compact separators).
- **Version:** `apiVersion` is the string `"2"`.
- **Payment request fields:** `meterNumber` (string), `productCode` (string), `amountPiasters` (positive integer), and `clientReference` (idempotency reference).
- **Money:** `amountPiasters` is an integer; 100 piasters = 1 EGP. Fractional piasters are rejected; no floating-point conversion is used.
- **Payment response fields:** `paymentStatus` (`SUCCESS`, `FAILED`, or `PENDING`), `billerTransactionId`, `acceptedAmountPiasters`, `failureCode`, and `failureMessage` as applicable. A successful response maps to canonical `success`; failed maps to `refused`; pending remains `pending`.
- **Status request:** signed JSON with `apiVersion` and `billerTransactionId`; the status response uses the same response fields/status mapping.
- **Authentication:** HMAC-SHA256 over the exact UTF-8 request body bytes. Headers are `X-ElectroCo-Key-Id: paylink-primary` and `X-ElectroCo-Signature: sha256=<lowercase-hex-digest>`. The mock uses constant-time comparison and rejects missing, malformed, or incorrect signatures before processing the request. Both payment and status requests are signed.
- **Secret:** `ELECTROCO_V2_HMAC_SECRET`, loaded from the process environment. It must contain at least 32 UTF-8 bytes. `.env.example` contains a placeholder only. Set a unique cryptographically random secret in every real deployment and keep it out of source control. A clearly labelled local development fallback keeps the in-memory test composition runnable; it must never be used as a production secret.
- **Mock validation:** the mock rejects missing/invalid signatures, non-v2 payloads, missing required fields, non-integer/boolean/non-positive `amountPiasters`, and malformed JSON. A configured biller refusal is returned as `FAILED`.

These field names, status strings, key identifier, header names, and HMAC canonicalization are implementation conventions selected because the official brief specifies only changed field names, piasters, and signed requests. They are not represented as an externally confirmed ElectroCo production specification. The v1 mock path exists only for compatibility tests of the legacy adapter; all factory-created ElectroCo transactions use signed v2 requests.

## Events & Background Workers

The Events & Background Workers stage adds durable asynchronous processing without changing the ElectroCo v2 wire contract or introducing a broker dependency. The existing in-process `EventBus` remains available to the isolated domain layer and its tests. Persisted API payment transitions use the SQLAlchemy **transactional outbox**: the payment state/ledger updates and `outbox_events` row are written in the same database transaction. A rolled-back payment cannot leave an event behind, and a committed payment cannot lose its event if the API process exits immediately after commit.

### Event flow

1. `POST /api/v1/payments` (and the TopUpNet callback) updates the payment, ledger and `payment_events`.
2. In the same transaction, the API adds a unique outbox event (`payment:<payment-id>:COMPLETED|FAILED|UNKNOWN`). The unique `event_key` prevents duplicate publication.
3. `OutboxWorker` claims due rows using row-level locking (`FOR UPDATE SKIP LOCKED` on PostgreSQL), writes SMS and Push notification rows idempotently, and marks the outbox row processed in the same transaction. Expired processing leases are recoverable after a worker crash.
4. `NotificationWorker` delivers persistent notification rows. Every attempt is recorded in `notification_attempts`; temporary failures are retried three times after the initial attempt, then marked `UNDELIVERED`.
5. `PaymentRetryWorker` only re-queries the biller status for `UNKNOWN` payments. It never re-sends the payment instruction. The three due times are 1, 5 and 15 minutes from `unknown_since`; after the third inconclusive response, the payment remains `UNKNOWN` with its hold intact for settlement reconciliation.
6. `ReconciliationWorker` processes daily settlement CSV files, persists a run and line-level differences, safely resolves `UNKNOWN` only when the settlement explicitly confirms paid/refused (and paid amount matches), and writes a JSON report.

### Database migration

Run the existing schema and the new outbox/worker migration before starting workers:

```bash
alembic upgrade head
```

The migration adds `outbox_events`, durable re-query scheduling fields to `payments`, notification idempotency/scheduling fields, and a unique biller/file key for reconciliation runs. Existing records receive zero retry counts; no existing payment or notification data is deleted.

### Start workers

Configure `DATABASE_URL` (or the existing `POSTGRES_*` variables), then start the long-running worker process in a separate terminal/container:

```bash
python -m app.workers.runner
```

One batch for a health check or controlled run:

```bash
python -m app.workers.runner --once
```

The default polling interval is five seconds. Override it with `--poll-seconds 10`. Multiple worker processes can run against PostgreSQL; row locks and unique keys coordinate concurrent work. Work is not discarded on exceptions: the cycle logs the failure and the database rows remain pending or become eligible again when their lease expires.

### Settlement input and report output

Place the daily settlement CSV files in `PAYLINK_SETTLEMENT_DIR` (default `./settlements`). Name files `<BILLER_CODE>_YYYY-MM-DD.csv`, for example `ELECTROCO_2026-12-17.csv`. Required header and values:

```csv
biller_reference,paylink_reference,amount,status,timestamp
ECO-12345,8c08f0b7-31ca-4f3d-9e64-9d4475d8aef0,350.00,paid,2026-12-17T00:10:00Z
ECO-12346,6a59f08a-8e17-4caa-91a1-99850f5b47aa,80.00,refused,2026-12-17T00:12:00Z
```

The worker runs the daily batch once after `PAYLINK_RECONCILIATION_UTC_HOUR` (default `1`, UTC). File processing is idempotent by `(biller_id, file_name)`. Reports are written to `PAYLINK_RECONCILIATION_REPORT_DIR` (default `./reports/reconciliation`) as `<file-stem>.report.json`; detailed rows remain in `reconciliation_runs` and `reconciliation_items`.

### Notification provider integration

The database-backed worker supports `SMS`, `PUSH`, and `EMAIL` channel identifiers; payment outcome events enqueue SMS and Push, while Email is available for account notices. This repository has no real provider credentials or provider SDKs; the default `LogProvider` is a local development transport that logs delivery rather than claiming to reach a carrier/device. Production SMS, Push, and Email adapters are injected through the `NotificationProvider` interface. A production provider should accept/use the notification idempotency key at its own boundary because a process can crash after the provider accepts a message but before the database records success (the unavoidable at-least-once delivery window).

### Retry and reliability conventions

- Outbox delivery is at-least-once; consumers are idempotent using event keys and per-channel notification keys.
- Outbox processing and notification creation are transactional; notification delivery is separately persisted.
- Notification retry policy is one initial attempt plus three retries. The status and all attempts remain queryable in the database.
- Unknown-payment retries are status-only, bounded to three attempts. Timeout, missing reference, provider error, or pending response never releases held funds.
- A settlement absence is recorded as a mismatch; it does not automatically release an `UNKNOWN` payment.
- Reconciliation is repeat-safe: completed file runs are returned as already processed, and the unique biller/file constraint prevents duplicate reports.
- PostgreSQL is the intended multi-worker database because it enforces row-level `SKIP LOCKED`; SQLite is used by the automated test suite and does not provide equivalent multi-process locking semantics.

See [ADR-004](docs/adr/ADR-004-event-driven-workers.md) for the architecture decision and trade-offs.


## Final review status

The source-level final review checklist, security findings, fixes, and execution limitations are recorded in [`docs/reviews/final-review-checklist.md`](docs/reviews/final-review-checklist.md). This review does not claim full brief compliance: the checklist distinguishes implemented, incomplete, and missing items.
