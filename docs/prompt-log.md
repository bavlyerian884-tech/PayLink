# PayLink - AI Prompt Log

Format required by the brief (section 5). Rows marked **TODO** must be completed by the team
with the real date, author, tool and model before submission. Be honest in the verdict column.

| # | Date | Author | Stage | Tool and model | Prompt (structured: role, context, constraints, output) | Summary of answer | Verdict (accepted / fixed / rejected) and why |
|---|---|---|---|---|---|---|---|
| 1 | TODO | TODO | Requirements | TODO | Role: business analyst. Context: PayLink brief. Task: separate Phase 1 deliverables from Phase 2, list FR/NFR and constraints. Output: table. | Phase 1 task list and requirement breakdown. | **Fixed**: TODO (write what you changed, for example added the ambiguities table). |
| 2 | TODO | TODO | Design | TODO | Role: software architect. Generate PlantUML for the PayLink use case diagram with all actors and use cases from the requirements. | A use case diagram. | **Fixed**: Admin was missing from "approve verification", and there was no reconciliation, fraud-check, audit or agent cash top-up use case. Added them. |
| 3 | TODO | TODO | Design | TODO | Review the existing PayLink UML against the requirements, fix inconsistencies, return the full PlantUML source. | Revised diagram. | **Fixed**: TODO. |
| 4 | TODO | TODO | DevOps | TODO | Create a Dockerfile and docker compose for a minimal FastAPI app (Python 3.12) with PostgreSQL and a DB health check. | Dockerfile and compose file. | **Fixed**: passwords moved to `.env` variables with defaults, container runs as non-root user, app health check added. |
| 5 | TODO | TODO | CI | TODO | Write pytest tests and a GitHub Actions workflow: install, ruff, pytest, docker build on every push. | Tests and workflow. | **Fixed**: the folder was `github/` (must be `.github/`), plain `pytest` could not import `app` (added `pytest.ini` with `pythonpath = .`), added a docker compose smoke test. |
| 6 | TODO | TODO | Design (wrong first answer) | TODO | Generate the payment state diagram from brief section 2.5. | Diagram without the `Rejected` state; `Initiated -> Failed` on validation; extra transitions `FundsHeld -> Failed` and `Unknown -> Unknown`. | **Fixed (first answer wrong)**: the brief says Initiated -> Rejected, and allows no other transitions. Improved prompt: "Use ONLY the 9 transitions in the table below, add all 8 states, mark Completed, Rejected and Refunded as final" and pasted the table. |
| 7 | TODO | TODO | Design (wrong first answer) | TODO | Generate the sequence diagram "refund a failed payment". | Diagram of refunding a Completed payment (FR-27), which rejects non-Completed payments and sets a Completed payment to Refunded. | **Fixed (first answer wrong)**: the brief means Failed -> Refunded (hold release). Improved prompt: "The payment is Failed. Show hold release, the ledger entry HOLD_RELEASE, the transition to Refunded, audit and notification. Unknown payments are never refunded automatically." The FR-27 diagram was kept as an extra. |
| 8 | TODO | TODO | Design (wrong first answer) | TODO | Generate the pay-bill sequence diagram. | Missing fraud checks, Rejected path and Refunded step; fee recalculated; idempotency key saved after the balance check. | **Fixed**: added the fraud chain and Rejected path, Failed -> Refunded, FEE_INCOME ledger entry, fee fixed at inquiry time, and idempotency key inserted first (unique constraint) to avoid a race. |

## AI usage notes

AI was used for requirements analysis, diagrams, Docker and CI files. Every output was reviewed
against the brief; the verdict column records what was wrong and what was changed.
