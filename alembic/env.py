import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.db import models  # noqa: F401 - register every mapped table in metadata
from app.db.base import Base
from app.db.session import get_database_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Environment configuration takes precedence over the placeholder in alembic.ini.
if os.getenv("ALEMBIC_DATABASE_URL"):
    config.set_main_option("sqlalchemy.url", os.environ["ALEMBIC_DATABASE_URL"].replace("%", "%%"))
else:
    try:
        config.set_main_option("sqlalchemy.url", get_database_url().replace("%", "%%"))
    except RuntimeError:
        # Offline SQL generation can still use the URL supplied by alembic.ini.
        pass

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True,
                      dialect_opts={"paramstyle": "named"}, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(config.get_section(config.config_ini_section, {}),
                                     prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          compare_type=True, compare_server_default=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
