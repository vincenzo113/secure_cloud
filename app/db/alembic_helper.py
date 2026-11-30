"""Shared Alembic migration runner for the three separated logical databases."""

from logging.config import fileConfig

from sqlalchemy import MetaData, pool

from alembic import context
from app.core.config import get_settings
from app.db.engines import build_engine


def run_migrations_for_db(
    *,
    settings_url_attr: str,
    target_metadata: MetaData,
) -> None:
    """Configure and execute offline or online Alembic migrations for one DB store."""
    config = context.config
    if config.config_file_name is not None:
        fileConfig(config.config_file_name)

    settings = get_settings()
    db_url = config.get_section_option(config.config_ini_section, "sqlalchemy.url")
    if not db_url:
        db_url = getattr(settings, settings_url_attr)

    is_sqlite = db_url.startswith("sqlite")

    if context.is_offline_mode():
        context.configure(
            url=db_url,
            target_metadata=target_metadata,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    connectable = build_engine(db_url) if is_sqlite else None
    if connectable is None:
        from sqlalchemy import create_engine

        connectable = create_engine(db_url, poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()
