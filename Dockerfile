# Production image: pinned to the supported Python minor line; dependencies are cached separately.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# psycopg2-binary uses its bundled client libraries; no compiler toolchain is needed.
COPY requirements-prod.txt ./requirements-prod.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements-prod.txt

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini

# Stable unprivileged UID/GID; prepare the worker report directory for its named volume.
RUN addgroup --system --gid 10001 paylink \
    && adduser --system --uid 10001 --ingroup paylink --home /nonexistent --no-create-home paylink \
    && mkdir -p /app/reports /app/settlements \
    && chown -R 10001:10001 /app

USER 10001:10001
EXPOSE 8000

# Migrations are a dedicated one-shot Compose service, not an API startup side effect.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
