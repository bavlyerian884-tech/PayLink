---
title: "PayLink - Phase 2 Final Report"
---

**Project:** PayLink bill-payment and wallet backend. **Stack:** Python 3.12, FastAPI, SQLAlchemy, PostgreSQL 16, Docker Compose, GitHub Actions.
**Team and roles (complete before submitting):** requirements and product lead: TODO; quality and DevOps lead: TODO; architecture lead: TODO. Roles rotated between phases as the brief requires.

# 1. Summary

PayLink lets a customer pay electricity, water and mobile bills from a wallet. The system is built so that money is never created or lost: balances are sums of an append-only ledger, a payment reserves funds before the biller is called, and every uncertain outcome (timeout, unreadable answer, duplicate request) ends in a state that keeps the money held until the truth is known.

Delivered: a layered modular monolith with six modules plus fraud checks and reconciliation; 34 REST operations documented with OpenAPI; 23 relational tables with Alembic migrations; three mock billers running as separate containers (ElectroCo v2, AquaCo, TopUpNet); an outbox-based worker for notifications, payment re-queries and nightly reconciliation; 91 automated tests (about 84 % line coverage, 93 % on domain logic); and a pipeline that lints, tests, builds, smoke-tests the full stack and deploys it locally with a health check and rollback.

Not claimed: the 100 payments/s x 60 s target was not reached on the machine used (section 8), and the first run on a real self-hosted runner is still to be done by the team.

# 2. Architecture overview

The style is a **hexagonal modular monolith** (ADR-001). The API layer validates requests, authenticates, and coordinates database transactions. The domain modules hold the rules; the outer ring holds adapters to databases, billers and notification channels. One deployable unit was chosen over microservices because the modules share one transactional ledger and one team; the asynchronous parts that benefit from independence (notifications, re-queries, reconciliation) run as a separate worker process (ADR-004).

| Module | Responsibility | Where |
|---|---|---|
| Accounts and Wallet | customers, agents, verification level, wallet, ledger, holds, top-ups, refunds | `app/domain/wallet.py`, `app/api`, `app/db` |
| Biller Catalog | billers, services, required fields, limits, active/disabled | `app/domain/catalog.py`, `app/seed.py` |
| Payment Processing | life cycle, idempotency, orchestration of the nine steps | `app/domain/payments.py`, `app/domain/state.py`, `app/api/router.py` |
| Biller Integration | one adapter per biller, timeout, retry, callbacks | `app/billers/` |
| Fees and Commissions | fixed, percentage, tiered, promotion; 40 % agent commission | `app/domain/fees.py` |
| Notifications | SMS, email, push with retry | `app/notifications/`, `app/workers/notifications.py` |
| Fraud Checks (extra) | daily limit, velocity, blocked account chain | `app/domain/fraud.py` |
| Reconciliation (extra) | settlement-file comparison and report | `app/reconciliation/`, `app/workers/` |

**One payment, as implemented.** The API authenticates the customer, finds the service, replays an earlier result if the `Idempotency-Key` was seen, locks the wallet row, checks the single-payment range, velocity (more than 5 in 60 s blocks for 10 minutes) and daily limit (5,000 EGP basic, 30,000 verified), computes the fee, then inserts the payment, a HOLD ledger entry and the idempotency record in one transaction. Only after that commit is the biller called through its adapter. The answer moves the payment to Completed (hold captured, fee income and agent commission recorded), Failed then Refunded (hold released), Sent-to-biller (TopUpNet, waiting for its callback) or Unknown (timeout or unreadable answer; hold kept). Completion, failure and unknown events are written to the outbox in the same transaction as the state change.

**Data ownership (ADR-003).** The ledger is owned by Accounts and Wallet: nobody else writes balances. Payment Processing owns payments and their events; Biller Integration owns callbacks and biller references; Notifications owns messages and attempts; Reconciliation owns runs and items. Modules communicate through interfaces and domain events (ADR-002), not by reaching into each other's tables.

# 3. Payment life cycle

Only the transitions of brief section 2.5 exist, enforced by the State pattern (`app/domain/state.py`): Initiated -> FundsHeld or Rejected; FundsHeld -> SentToBiller; SentToBiller -> Completed, Failed or Unknown; Unknown -> Completed or Failed; Failed -> Refunded. Completed, Rejected and Refunded are final, and an Unknown payment is never refunded automatically. Unknown payments are re-queried after 1, 5 and 15 minutes by the worker (Command pattern), after which they wait for the settlement file.

# 4. Biller integration

Each adapter translates one protocol to a canonical answer (`success`, `refused`, `pending`, `timeout`). Anything that cannot be interpreted, and every transport error, becomes `timeout`: **we never release money on a guess.**

| Biller | Protocol | Notes |
|---|---|---|
| ElectroCo v2 | REST/JSON, integer piasters, HMAC-SHA256 signature in headers | inquiry by meter number; `METER-123` = 350.00 EGP |
| AquaCo | SOAP-style XML, 3 s latency | refuses an amount above the bill (error code E202) |
| TopUpNet | asynchronous REST, signed callback | replies "accepted", calls back later; duplicate callbacks ignored and logged |
| NetCo | batch CSV (optional) | not built; catalog entry disabled |

**Mock billers as services (ADR-005).** Each mock is its own container wrapping the contract-following class behind HTTP, really sleeping for its latency, with `/_admin` endpoints to fail on purpose (slow, refusing, duplicate callback). The adapters are unchanged: they call a transport, and `app/billers/transports.py` provides HTTP transports with the same shape as the in-process mocks that unit tests keep using. Timeouts, refused connections and HTTP 5xx all become Unknown. This also made the resilience requirement demonstrable: stopping `mock-aquaco` leaves ElectroCo payments completing.

# 5. Design patterns (five required, others present)

| Pattern | Real problem it solves | Folders |
|---|---|---|
| State | forbid illegal payment transitions (for example refunding an Unknown payment) | `app/domain/state.py` |
| Strategy | fee rules vary independently of the payment flow; promotion overrides one biller | `app/domain/fees.py` |
| Factory | create the right adapter from a biller code; adding a biller registers one class | `app/billers/adapters.py` (`BillerAdapterFactory`) |
| Adapter | hide three wire protocols and error-code sets from payment processing | `app/billers/adapters.py`, `transports.py` |
| Observer | notify on payment outcome without payment code knowing about SMS or push | `app/core/events.py`, `app/notifications/` |
| Chain of Responsibility | fraud rules as an ordered, extensible chain | `app/domain/fraud.py` |
| Command | scheduled re-queries of Unknown payments | `app/retries/commands.py`, `app/workers/payment_retries.py` |

The per-pattern notes (problem, code before, AI refactoring prompt and answer, critique, final code) are in `docs/pattern-catalogue.md`. The AI's usual failure mode here was over-engineering, for example a plugin loader for three known billers and a class per state with no transition table; both were rejected for the smaller design above.

# 6. Event-driven evolution (ADR-004)

Notifications and reconciliation were moved out of the request path. When a payment changes state, an `outbox_events` row is written in the same transaction (so a crash cannot lose or invent an event). A separate `worker` container claims rows with leases and unique keys, sends SMS and push with 3 retries then marks them undelivered, re-queries Unknown payments, and runs the nightly reconciliation against settlement files, flagging for example a payment the biller received but PayLink holds as Failed. Delivery is at-least-once; consumers are idempotent. We chose a database outbox over a message broker because it keeps the atomicity guarantee without a new moving part; the cost is polling latency and a ceiling on throughput, and moving to a broker later only changes the publisher and consumer ends (alternatives and trade-offs are in the ADR).

# 7. ElectroCo API v2 change

The change request (new field names, piasters instead of pounds, signed requests) was absorbed in the integration layer: `ElectroCoV2Adapter` builds `apiVersion`, `meterNumber`, `productCode`, `amountPiasters`, `clientReference`, signs the exact request body with HMAC-SHA256, and converts piasters back to EGP with `Decimal`; the mock verifies the signature. Payment Processing, Wallet, Fees, Notifications and Reconciliation did not change. The only code outside `app/billers/` that was touched is the inquiry wiring and its schema in the API, plus tests. **Evidence to attach:** the output of `git diff --stat <commit-before-v2>..<commit-after-v2>` (not reproducible from a ZIP).

# 8. Quality attributes and measured results

| Attribute | Target | Result |
|---|---|---|
| Correctness | zero double charges, zero negative balances | 10 simultaneous payments, balance covering one: 1 completed, 9 rejected, final balance 7.50, never negative. 10 parallel requests with one idempotency key: one payment, charged once (PostgreSQL 16) |
| Resilience | a biller outage must not stop other billers | AquaCo container stopped: ElectroCo payment completed; AquaCo payment Unknown with 52.50 EGP held |
| Modifiability | a new biller touches only integration and configuration | hard case 8 test; ElectroCo v2 change confined to `app/billers/` |
| Auditability | every money movement audited | audit rows for top-ups, holds, completion, refunds, admin actions, verification changes |
| Testability | at least 70 % domain coverage | 93 % domain, 84 % total; CI enforces both |
| Performance | 100 payments/s for 1 minute | **not met on the test machine**; see below |

**Performance.** The load was generated on a single-vCPU machine that also ran PostgreSQL, three mock billers, the API and the worker. Results: 30 payments/s for 8 s, 240 of 240 completed, p50 0.26 s, p95 0.32 s, no errors. At 60 payments/s offered the first configuration collapsed: requests waiting for a worker thread already held database connections, every thread then waited for a connection, and the clean-up that releases connections also needed a thread, so requests hung for up to 60 s and some returned 500. Bounding concurrency (`--limit-concurrency` 40 per worker, with a connection pool of at least that size) changed this to a clean 503 for the excess (247 served, 233 rejected, no 500s) and the next 30/s run was clean again. Capacity estimate: a request costs about 0.23 s (0.2 s is the mock biller), so one process with 40 requests in flight can handle roughly 150-170/s if CPU allows; compose runs two API workers. The honest status is that 100/s is plausible on a multi-core laptop but unmeasured; the Locust profile in `loadtests/` must be run there and the result recorded.

**Availability and risk.** One database and one worker are single points of failure in the local deployment; the worker can be restarted without losing work because state lives in the outbox and payment rows. Unknown payments keep money held, which is safe for customers but means support must watch the Unknown list until reconciliation closes it.

# 9. Tests and TDD

91 tests (pytest). They cover the domain rules (fees, state, fraud), ElectroCo v2 signing and conversion, the API and its persistence, the worker, migrations, the mock billers as real HTTP services, and one test per hard case.

| # | Hard case | Test |
|---|---|---|
| 1 | same payment sent twice | `test_case1_duplicate_request_charges_once` and the API duplicate/race tests |
| 2 | ElectroCo takes 12 s | `test_case2_slow_biller_makes_payment_unknown_and_keeps_money_held` |
| 3 | AquaCo refuses | `test_case3_refusal_fails_releases_hold_and_sends_reason` |
| 4 | simultaneous spend | `test_case4_racing_payments_one_succeeds_balance_never_negative` |
| 5 | SMS provider down | `test_case5_sms_outage_does_not_stop_payment_and_message_marked_undelivered` |
| 6 | duplicate callback | `test_case6_duplicate_callback_completes_once_and_is_logged` |
| 7 | settlement difference | `test_case7_settlement_difference_is_flagged` |
| 8 | new biller | `test_case8_new_biller_needs_only_an_adapter_and_configuration` |

**TDD evidence (team to attach):** three features with commit hashes showing the failing test first, then the code, then the cleanup. A ZIP cannot show this; list the hashes here: feature 1 TODO, feature 2 TODO, feature 3 TODO.

**Defects found late, by running the real stack rather than unit tests.** (1) Parallel requests with the same idempotency key returned HTTP 500 for the losers; money was safe, but the brief says the second request returns the first result. Fixed by replaying the winner's result after the unique-constraint conflict, with a regression test. (2) The overload collapse described above. (3) A fresh clone had no billers or staff accounts, so the demo could not start; fixed with an idempotent seed step. These are the reason the end-to-end smoke test (`scripts/e2e_smoke.py`) now runs in CI and after every deployment.

# 10. Pipeline, deployment and rollback

On every push the workflow installs dependencies, runs `ruff check`, runs all tests with coverage (overall and `app/domain`, minimum 70 %), uploads the coverage report, builds the image, starts the entire compose stack (database, migrations and seed, API, worker, three mock billers) and runs the end-to-end smoke test. On `main`, a second job on a self-hosted runner runs `scripts/deploy.sh`: database backup, build of an image tagged with the commit, `docker compose up`, a `/health` check, the smoke test, and **automatic rollback** to the previous image if either check fails. A manual rollback is `scripts/rollback.sh` or the workflow's `rollback` input. Rollback restores code, not data; it starts services with `--no-deps` so an older image never runs its migrations against a newer schema, so migrations must be backward compatible. Details and runner setup: `docs/deployment.md`. The deploy and rollback control flow was tested with stubbed commands; **the first real run on the team's runner (one deploy, one deliberate rollback) is still to be done and recorded.**

# 11. Deployment comparison

| | Local Compose (used) | Cloud VM + Compose | Managed containers + managed DB |
|---|---|---|---|
| Cost per month (estimate) | about 0 USD extra | about 15-40 USD | about 60-200 USD |
| Scaling | one machine (2 API workers) | vertical, or load balancer + shared DB | replicas and autoscaling; the DB stays the shared limit |
| Risk | single point of failure, no off-site backup | patching, public exposure | lock-in, cost drift, IAM mistakes |

Ranges are order-of-magnitude estimates for one small environment; verify with provider calculators on the submission date. Recommendation: local Compose for the assessed demo, a VM for a small pilot, managed services once replicas and a highly available database are needed. Whatever the platform, size the connection pool and concurrency limit per replica.

# 12. Lessons about AI (numbers from `docs/prompt-log.md`)

The log has 14 entries. In 12 of them the first AI answer was fixed, rejected, or exposed a defect (rows 1 and 3 still need verdicts written by the team). The recurring failures were of four kinds. **Diagrams:** the AI invented or dropped transitions (it omitted Rejected, allowed Initiated -> Failed, drew refund for Completed payments); only checking against brief section 2.5 caught this. **Config and file syntax:** invalid YAML (an alias used before its definition, an unquoted colon) and a wrongly named `github/` folder; parsing the files caught them. **Blanket fixes:** a project-wide lint ignore and a bigger database pool were proposed as fixes; neither addressed the cause. **Over-engineering:** plugin loaders and class-per-state designs.

Where it helped most: scaffolding tests, Docker and workflow files, the mock services and stubs, and, importantly, writing stress scripts that exposed the idempotency race and the overload collapse. The rule that worked was: run the AI's output against the real system and the brief, and record what was wrong. Verification mistakes happen too: one "fix" for the overload looked like it failed because the test was started with a stale environment; the identical result is what made us suspect the test, not the fix.

# 13. Known limitations and remaining team tasks

- Run the Locust profile on the team laptop and record the 100 payments/s result (or the highest clean rate) in `docs/testing/load-and-resilience.md`.
- Register the self-hosted runner; run one real deployment and one deliberate rollback; save the logs for the demo.
- Add TDD commit hashes, the ElectroCo v2 `git diff --stat`, real authors/dates for prompt-log rows 1-3 and 9-14, and the real prompts and critiques in the pattern catalogue.
- NetCo batch integration is optional and not built. SMS and push use a logging transport behind an interface. The domain services are in-memory; the HTTP layer persists through SQLAlchemy and calls the same adapters, and unifying them behind repositories is future work.
- Record the 8-minute demo: pay a bill through a mock biller, show a failed payment refunded, show the pipeline deploying.
