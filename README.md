# PayLink - Phase 1

Bill-payment and wallet backend (university year-work project). Phase 1 contains the
requirements pack, the design pack, and the Docker + CI foundation.
The application is only a skeleton: `GET /` and `GET /health`.

## Stack
Python 3.12, FastAPI, PostgreSQL 16, SQLAlchemy, Alembic, pytest, Ruff, Docker, GitHub Actions, PlantUML.

## Run (two commands)
```bash
cp .env.example .env      # optional, defaults work without it
docker compose up --build
```
- API: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- Health: http://localhost:8000/health

## Run tests and lint locally
```bash
pip install -r requirements.txt ruff
ruff check .
pytest
```

## CI
`.github/workflows/ci.yml` runs on every push and pull request: checkout, install, `ruff`,
`pytest`, `docker build`, and a `docker compose up` smoke test against `/health`.

## Repository layout
```
.github/workflows/ci.yml
app/main.py
tests/test_main.py
docs/
  requirements.md, requirements.pdf, prompt-log.md
  design/
    use_case_diagram/      PayLink_Use_Case_Diagram.puml
    class_diagram/         PayLink_Domain_Class_Diagram.puml
    sequence_diagrams/     Pay_Bill, Refund_Failed_Payment, Refund_Completed_Payment (extra)
    state_diagram/         PayLink_Payment_State_Diagram.puml
    ER_diagram/            PayLink_Database_ER_Diagram.puml
Dockerfile, docker-compose.yml, .dockerignore, .env.example
requirements.txt, pytest.ini, ruff.toml
```

## Diagrams
Sources are PlantUML (`.puml`). Render them with the PlantUML VS Code extension or
https://www.plantuml.com/plantuml and save the images next to each source file.

## Team and roles
| Name | Role in Phase 1 |
|---|---|
| TODO | Requirements and product lead |
| TODO | Quality and DevOps lead |
| TODO | Architecture lead |
