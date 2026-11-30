"""Alembic environment for Patients DB."""

from app.db.alembic_helper import run_migrations_for_db
from app.db.engines import PatientsBase
import app.db.models_patients  # noqa: F401

run_migrations_for_db(
    settings_url_attr="patients_db_url",
    target_metadata=PatientsBase.metadata,
)
