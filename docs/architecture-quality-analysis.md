# Architecture quality analysis

## Chosen architecture

PayLink uses a hexagonal modular monolith for the core money movement path, with a relational database as the source of truth. Provider protocols are isolated behind biller adapters. Notifications, payment re-queries and reconciliation run as separate worker responsibilities. The persisted API path uses a transactional outbox so the event record is committed with the payment/ledger changes; workers claim durable work using database locking/leases.

## Performance

A modular monolith avoids network hops between wallet, fraud, fee and payment modules, which is useful for a latency-sensitive payment transaction. PostgreSQL indexes, row locks and unique idempotency keys protect concurrent wallet operations. The outbox allows notifications and reconciliation to run outside the request path. The 100 payments/second for 60 seconds target has **not** been measured in this archive; the Locust profile exists under `loadtests/`, but a target-environment run and its results must be attached before claiming the target is met.

## Availability and resilience

A biller adapter converts a timeout or unreadable response into an Unknown outcome rather than releasing held funds on a guess. Other adapters are isolated in code, and notification delivery is retried by workers. The database-backed outbox makes queued work recoverable after worker restarts. However, the supplied Compose stack does not yet run each mock biller as an independent container, and live provider outage isolation across separate processes has not been demonstrated. The database remains a critical dependency; production deployment would require backups, monitoring and a high-availability PostgreSQL plan.

## Modifiability

The factory/router and adapter interface localize biller-specific formats. The ElectroCo v2 change is implemented in the ElectroCo v2 adapter/mock contract; AquaCo and TopUpNet formats remain separate. Fee Strategy objects allow new fee algorithms without changing payment orchestration. State and fraud rules are independently testable. The API layer and in-memory domain composition are not yet fully unified behind shared repository interfaces, so future work should reduce duplicate orchestration paths.

## Trade-offs and next steps

The selected design is simpler to develop and reason about than a microservice-per-module system, and it keeps wallet/payment consistency inside one database transaction. It sacrifices independent scaling of every domain module. If traffic grows, scale stateless API replicas and workers first; split services only when ownership boundaries and distributed consistency requirements are well understood. Before production, add independent mock/provider containers, real provider transports, PostgreSQL concurrency/load evidence, centralized secrets, metrics, tracing, backup/restore drills and a tested deployment rollback.
