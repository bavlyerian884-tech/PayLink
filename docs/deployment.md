# Local deployment, health check and rollback

This is the brief's "pipeline and local deployment" item: on every push to `main`, after the tests pass, the pipeline deploys the full stack on a team machine, checks that it is healthy and can return to the previous release.

## One-time setup of the deploy machine (team laptop)

1. Install Docker Engine/Desktop with Compose v2, `git`, `curl` and Python 3.
2. Create the machine's real environment file **outside the repository** (the checkout is wiped on each run):

   ```bash
   cp .env.example ~/paylink.env      # then replace every secret with an independent random value
   chmod 600 ~/paylink.env
   ```

   For a shared machine set `PAYLINK_SEED_DEMO_USERS=false` or choose a strong `PAYLINK_DEMO_PASSWORD`.
3. Register a self-hosted GitHub Actions runner (repository -> Settings -> Actions -> Runners -> New self-hosted runner), give it the label `paylink-local`, and start it as a service.
4. Optional: create a GitHub *environment* named `local` and require a reviewer if deployments should be approved.

Overrides: `PAYLINK_ENV_FILE` (default `~/paylink.env`), `PAYLINK_DEPLOY_STATE` (default `~/.paylink-deploy`, holds the `current` and `previous` release tags and database backups), `PAYLINK_DEPLOY_SMOKE=false` to skip the post-deploy end-to-end check.

## What a deployment does (`scripts/deploy.sh`)

1. Tag = short commit hash. Record which release is running now.
2. Back up the database (`pg_dump` into `~/.paylink-deploy/backups`, last 5 kept).
3. `docker compose build` (one image `paylink:<tag>` for API, worker, migrations and the mock billers) and `docker compose up -d`; migrations and seed run first.
4. **Health check**: `GET /health` must answer within about two minutes, then `scripts/e2e_smoke.py` pays a bill through the mock biller containers (idempotency, refund and async callback included).
5. Success: remember the new tag as `current` and the old one as `previous`. Failure: print the logs and **roll back automatically** to the previous release; the job fails so the team sees it.

## Rollback (`scripts/rollback.sh`)

Automatic after a failed deployment; manual either on the machine (`scripts/rollback.sh [tag]`) or from GitHub (*Actions -> PayLink CI -> Run workflow -> action = rollback*).

It restarts the API, worker and mock billers from the previous image (`paylink:<previous tag>` is still on the machine) without rebuilding, waits for `/health` and records the new `current`.

Schema rule: rollback restores **code**, not data. The rollback starts the services with `--no-deps` so the old image does not run its migration step against a newer schema. Therefore migrations must be backward compatible (add columns/tables in one release, remove them in a later one). If a bad migration ever has to be undone, restore the backup taken before that release: `docker compose exec -T db psql -U $POSTGRES_USER $POSTGRES_DB < ~/.paylink-deploy/backups/before-<tag>.sql` on an emptied database, or run `alembic downgrade` for a reversible revision.

## Checks used by the pipeline

| Where | Check |
|---|---|
| every push (GitHub runner) | `ruff check`, all tests, coverage >= 70 % (overall and `app/domain`), image build, full compose stack + `e2e_smoke.py` |
| `main` (local runner) | `deploy.sh`: build, up, `/health`, `e2e_smoke.py`, automatic rollback |
| manual | `rollback.sh` |

The deploy and rollback control flow (success, automatic rollback after an unhealthy release, manual rollback, state bookkeeping) was exercised with stubbed `docker`/`curl` commands; the first real run happens on your runner, so run one deployment and one deliberate rollback before the demo.
