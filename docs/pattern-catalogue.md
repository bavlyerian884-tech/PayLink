# PayLink Phase 2 — Design Pattern Catalogue

This catalogue maps the patterns visible in the submitted implementation to the problem they solve. The short “before” examples are deliberately simplified descriptions of the original coupling, not a claim that they are verbatim historical commits. The team must replace the illustrative prompts/critique with its actual prompt history and commit evidence before submission.

## Pattern map

| Pattern | Purpose in PayLink | Implementation |
|---|---|---|
| State | Restrict payment lifecycle transitions | `app/domain/state.py` |
| Strategy | Change fee rules without changing the payment flow | `app/domain/fees.py` |
| Factory | Construct the correct biller adapter from a biller code | `app/billers/adapters.py` (`BillerAdapterFactory`) |
| Adapter | Hide REST/JSON, signed ElectroCo v2 and SOAP/XML details behind one gateway; HTTP transports let the same adapters talk to the mock biller containers | `app/billers/adapters.py`, `app/billers/transports.py`, `app/billers/mock_service.py` |
| Observer | Notify subscribers of payment outcome events without coupling payment logic to notification delivery | `app/core/events.py`, `app/notifications/service.py` |

Additional patterns: Chain of Responsibility in `app/domain/fraud.py`; Command in `app/retries/commands.py`; Repository/Unit of Work concepts in `app/db/` and API database sessions.

## 1. State — payment lifecycle

- **Problem:** scattered `if status == ...` checks can accidentally permit illegal transitions, such as refunding an Unknown payment or changing a final state.
- **Before (simplified):** `payment.status = requested_status` at multiple call sites.
- **Refactoring prompt (example):** “Act as a Python domain-model reviewer. Model the eight PayLink payment states as explicit state objects. Permit only the transitions in section 2.5 of the brief; final states must reject all transitions. Return focused code and tests.”
- **AI answer to critique (example):** a single enum plus an unrestricted setter is shorter, but it centralizes no transition policy and allows illegal moves. A separate state class per state may be more code than necessary; here it makes the lifecycle rules explicit and testable.
- **Final code:** `STATES` maps each `Status` to a `PaymentState`; `move(current, target)` checks `allowed` and raises `InvalidTransition` otherwise.
- **Evidence:** `tests/test_rules.py`, `tests/test_hard_cases.py`.

## 2. Strategy — fee calculation

- **Problem:** fixed, percentage/minimum and tiered fee rules should vary independently of payment orchestration.
- **Before (simplified):** a single method with biller-specific `if/elif` branches and embedded fee constants.
- **Refactoring prompt (example):** “Separate fee algorithms behind a small protocol. Implement fixed, percentage-with-minimum and tiered rules using Decimal, plus a promotion override. Keep payment orchestration unaware of the concrete rule.”
- **AI answer to critique (example):** floating-point arithmetic or a large inheritance tree would add risk and complexity. The final implementation uses a small `FeeRule` protocol and immutable dataclasses; `money()` performs exact decimal rounding.
- **Final code:** `Fixed`, `PercentWithMinimum`, `Tiered`, `Promotion`, and `FeeTable` in `app/domain/fees.py`.
- **Evidence:** `tests/test_rules.py`.

## 3. Factory — adapter creation

- **Problem:** callers should not know which concrete adapter class or transport is needed for each biller.
- **Before (simplified):** each payment call constructs an adapter with a biller-specific conditional.
- **Refactoring prompt (example):** “Create one factory that maps supported biller codes to adapter implementations. Reject unknown codes explicitly and keep the payment service dependent on the common gateway.”
- **AI answer to critique (example):** a generic dynamic import/plugin loader would be unnecessary and harder to secure for three known integrations. An explicit registry/factory is easier to inspect and test.
- **Final code:** `BillerAdapterFactory.create(...)` chooses ElectroCo v2, AquaCo or TopUpNet; `BillerRouter` registers and resolves them.
- **Evidence:** `tests/test_electroco_v2.py`, `tests/test_rules.py`.

## 4. Adapter — biller protocol isolation

- **Problem:** ElectroCo REST/JSON v2, AquaCo SOAP-style XML and TopUpNet asynchronous callbacks have different request/response formats and must not leak into payment processing.
- **Before (simplified):** payment orchestration builds provider-specific payloads and parses provider-specific error codes.
- **Refactoring prompt (example):** “Define a canonical biller gateway result and implement one adapter per provider. Keep transport, protocol conversion, timeout and provider errors inside the adapter. Implement ElectroCo v2 field names, piasters and HMAC signing without changing other biller adapters.”
- **AI answer to critique (example):** a shared adapter with many provider conditionals would still couple protocols. The final design uses concrete adapters and a router. ElectroCo v1 compatibility code remains, while the factory selects v2.
- **Final code:** `ElectroCoV2Adapter`, `AquaCoAdapter`, `TopUpNetAdapter`, `BillerRouter`; live inquiry methods are implemented for ElectroCo and AquaCo. TopUpNet is prepaid and takes a customer-selected amount.
- **Evidence:** `tests/test_electroco_v2.py`, `tests/test_api.py`.

## 5. Observer — payment events

- **Problem:** payment completion must not fail merely because an SMS/push subscriber fails; payment processing should not directly call every consumer.
- **Before (simplified):** payment service directly invokes notification methods after changing status.
- **Refactoring prompt (example):** “Add a typed event bus with subscribe/publish. Payment services publish outcome events; notification subscribers handle them. Isolate subscriber exceptions so they cannot reverse a completed payment.”
- **AI answer to critique (example):** a synchronous observer alone is not durable across process crashes. The implementation retains the Observer for domain events and uses a transactional database outbox plus workers for persisted API flows.
- **Final code:** typed events and `EventBus` in `app/core/events.py`; durable outbox/worker evolution in `app/core/outbox.py` and `app/workers/`.
- **Evidence:** `tests/test_background_workers.py`, `tests/test_hard_cases.py`.

## Additional patterns in the code

- **Chain of Responsibility:** `FraudChain` runs account-active, daily-limit and velocity rules in sequence; first rejection stops processing (`app/domain/fraud.py`).
- **Command:** `RequeryCommand.execute()` encapsulates an Unknown-payment re-query; `RetryScheduler` schedules it at the configured 1/5/15-minute delays (`app/retries/commands.py`).

## Team completion checklist

- [ ] Replace example prompts and critiques with the actual prompts/AI answers used by the team.
- [ ] Add commit hashes showing failing test → implementation → cleanup for at least three features (the archive alone cannot prove commit order).
- [ ] Ensure each teammate can explain the selected patterns and the trade-offs in the live discussion.
