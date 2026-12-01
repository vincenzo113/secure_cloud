"""Names of the PostgreSQL users, read from the settings, for setup_db.py and for the GRANTs in the migrations."""

from dataclasses import dataclass

from app.config import Settings


@dataclass(frozen=True)
class RoleNames:
    migrator: str
    cred_app: str
    patients_app: str
    log_app: str
    retrain_job: str


def role_names(settings: Settings | None = None) -> RoleNames:
    s = settings or Settings()
    return RoleNames(migrator=s.migrator_user, cred_app=s.cred_app_user, patients_app=s.patients_app_user,
                     log_app=s.log_app_user, retrain_job=s.retrain_job_user)


def quote_ident(name: str) -> str:
    """Quote a PostgreSQL identifier (role, database) for DDL statements, which cannot use bind parameters."""
    return '"' + name.replace('"', '""') + '"'


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
