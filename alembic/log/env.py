"""Alembic environment for Log DB."""

from app.db.alembic_helper import run_migrations_for_db
from app.db.engines import LogBase
import app.db.models_log  # noqa: F401

run_migrations_for_db(
    settings_url_attr="log_db_url",
    target_metadata=LogBase.metadata,
)
