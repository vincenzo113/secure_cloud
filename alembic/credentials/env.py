"""Alembic environment for Credentials DB."""

from app.db.alembic_helper import run_migrations_for_db
from app.db.engines import CredentialsBase
import app.db.models_credentials  # noqa: F401

run_migrations_for_db(
    settings_url_attr="credentials_db_url",
    target_metadata=CredentialsBase.metadata,
)
