"""Async engines and session factories for the three databases.

Each database is reached with its own least-privilege user; the API never connects as the owner or as a
superuser. Every connection has explicit connect / pool / statement timeouts.
"""

from dataclasses import dataclass

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings

DB_KEYS = ("credentials", "patients", "log")


class DatabaseConfigError(RuntimeError):
    """A database user or password is missing from the configuration."""


def db_name(settings: Settings, key: str) -> str:
    return {"credentials": settings.credentials_db_name, "patients": settings.patients_db_name,
            "log": settings.log_db_name}[key]


def app_credentials(settings: Settings, key: str) -> tuple[str, str]:
    """(user, password) of the application user of database `key`."""
    user, secret = {
        "credentials": (settings.cred_app_user, settings.cred_app_password),
        "patients": (settings.patients_app_user, settings.patients_app_password),
        "log": (settings.log_app_user, settings.log_app_password),
    }[key]
    if secret is None:
        raise DatabaseConfigError(f"password of database user {user!r} is not configured")
    return user, secret.get_secret_value()


def retrain_job_engine(settings: Settings) -> AsyncEngine:
    """patients_db as the retraining-job user (reads features + confirmed labels, writes the registry only)."""
    if settings.retrain_job_password is None:
        raise DatabaseConfigError(f"password of database user {settings.retrain_job_user!r} is not configured")
    url = build_url(settings, settings.patients_db_name, settings.retrain_job_user,
                    settings.retrain_job_password.get_secret_value())
    return make_engine(settings, url, f"{settings.app_name}:retrain")


def build_url(settings: Settings, database: str, user: str, password: str) -> URL:
    return URL.create("postgresql+asyncpg", username=user, password=password, host=settings.db_host,
                      port=settings.db_port, database=database)


def make_engine(settings: Settings, url: URL, application_name: str) -> AsyncEngine:
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_s,
        pool_recycle=1800,
        connect_args={
            "timeout": settings.db_connect_timeout_s,
            "command_timeout": settings.db_statement_timeout_ms / 1000 + 1,
            "server_settings": {"application_name": application_name,
                                "statement_timeout": str(settings.db_statement_timeout_ms),
                                "idle_in_transaction_session_timeout": "10000"},
        },
    )


@dataclass
class Databases:
    """The three engines of one worker process, with their session factories."""

    engines: dict[str, AsyncEngine]

    def __post_init__(self):
        self.sessions = {k: async_sessionmaker(e, expire_on_commit=False, class_=AsyncSession)
                         for k, e in self.engines.items()}

    @classmethod
    def from_settings(cls, settings: Settings) -> "Databases":
        engines = {}
        for key in DB_KEYS:
            user, password = app_credentials(settings, key)
            url = build_url(settings, db_name(settings, key), user, password)
            engines[key] = make_engine(settings, url, f"{settings.app_name}:{settings.instance_id}")
        return cls(engines)

    def readiness_checks(self) -> dict:
        """One check per database: a trivial query with the application user."""
        def make_check(engine: AsyncEngine):
            async def check() -> None:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            return check
        return {f"{key}_db": make_check(engine) for key, engine in self.engines.items()}

    async def dispose(self) -> None:
        for engine in self.engines.values():
            await engine.dispose()
