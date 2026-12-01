"""Shared Alembic environment for the three migration chains (credentials, patients, log).

Migrations always run as the owner user (MIGRATOR_USER), never as an application user. The URL is passed by
scripts/migrate.py through the Alembic config; when Alembic is called directly it is built from the settings
(the database name can be overridden with `-x db=<name>`, e.g. for the *_test databases).
"""

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.db.base import CredentialsBase, LogBase, PatientsBase
from app.db.engine import build_url, db_name

METADATA = {"credentials": CredentialsBase.metadata, "patients": PatientsBase.metadata, "log": LogBase.metadata}


def _import_models() -> None:
    import app.db.models_credentials  # noqa: F401
    import app.db.models_log  # noqa: F401
    import app.db.models_patients  # noqa: F401


def _url(key: str):
    configured = context.config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    settings = Settings()
    if settings.migrator_password is None:
        raise RuntimeError("MIGRATOR_PASSWORD is not configured")
    database = context.get_x_argument(as_dictionary=True).get("db", db_name(settings, key))
    return build_url(settings, database, settings.migrator_user, settings.migrator_password.get_secret_value())


def _do_run(connection, metadata) -> None:
    context.configure(connection=connection, target_metadata=metadata, compare_type=True,
                      compare_server_default=True, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online(key: str) -> None:
    engine = create_async_engine(_url(key), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_do_run, METADATA[key])
    await engine.dispose()


def run(key: str) -> None:
    _import_models()
    if context.is_offline_mode():
        context.configure(url=str(_url(key)), target_metadata=METADATA[key], literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
    else:
        asyncio.run(_run_online(key))
