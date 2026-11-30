"""SQLAlchemy 2.x engines, DeclarativeBases, and session factories for the 3 separated DBs."""

from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings


class CredentialsBase(DeclarativeBase):
    """Metadata base for Credentials DB (users, model_registry, retraining_jobs)."""


class PatientsBase(DeclarativeBase):
    """Metadata base for Patients DB (patients, predictions, migration_requests)."""


class LogBase(DeclarativeBase):
    """Metadata base for Log DB (append-only events and resource_samples)."""


def _ensure_sqlite_parent_dir(url: str) -> None:
    """Create parent directory for file-based SQLite URLs if needed."""
    if not url.startswith("sqlite:///") or url == "sqlite:///:memory:":
        return
    raw_path = url.removeprefix("sqlite:///").split("?", 1)[0]
    if raw_path and raw_path != ":memory:":
        Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def build_engine(url: str, settings: Settings | None = None) -> Engine:
    """Build a SQLAlchemy Engine tuned for PostgreSQL or SQLite."""
    kwargs: dict[str, Any] = {"future": True}

    if url.startswith("sqlite"):
        _ensure_sqlite_parent_dir(url)
        kwargs["connect_args"] = {"check_same_thread": False}
        if url.endswith(":memory:") or "mode=memory" in url:
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_conn: Any, _conn_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine

    if settings is not None:
        kwargs["pool_size"] = settings.db_pool_size
        kwargs["max_overflow"] = settings.db_max_overflow
        kwargs["pool_timeout"] = settings.db_pool_timeout
    kwargs["pool_pre_ping"] = True
    return create_engine(url, **kwargs)


@dataclass
class DatabaseRegistry:
    """Holds the three strictly isolated SQLAlchemy engines and session factories."""

    credentials_engine: Engine
    patients_engine: Engine
    log_engine: Engine
    credentials_session_factory: sessionmaker[Session]
    patients_session_factory: sessionmaker[Session]
    log_session_factory: sessionmaker[Session]

    def create_all_tables(self) -> None:
        """Create schema tables on each respective isolated engine (for tests/dev bootstrap)."""
        CredentialsBase.metadata.create_all(bind=self.credentials_engine)
        PatientsBase.metadata.create_all(bind=self.patients_engine)
        LogBase.metadata.create_all(bind=self.log_engine)

    def check_health(self) -> dict[str, bool]:
        """Ping all three databases independently and return per-store status."""
        results: dict[str, bool] = {}
        for name, engine in (
            ("credentials_db", self.credentials_engine),
            ("patients_db", self.patients_engine),
            ("log_db", self.log_engine),
        ):
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                results[name] = True
            except Exception:
                results[name] = False
        return results

    def dispose(self) -> None:
        """Cleanly dispose connection pools on shutdown."""
        self.credentials_engine.dispose()
        self.patients_engine.dispose()
        self.log_engine.dispose()


def create_db_registry(settings: Settings) -> DatabaseRegistry:
    """Instantiate the three independent engines and sessionmakers from settings."""
    cred_engine = build_engine(settings.credentials_db_url, settings)
    pat_engine = build_engine(settings.patients_db_url, settings)
    log_engine = build_engine(settings.log_db_url, settings)

    return DatabaseRegistry(
        credentials_engine=cred_engine,
        patients_engine=pat_engine,
        log_engine=log_engine,
        credentials_session_factory=sessionmaker(
            bind=cred_engine, autoflush=False, autocommit=False, expire_on_commit=False
        ),
        patients_session_factory=sessionmaker(
            bind=pat_engine, autoflush=False, autocommit=False, expire_on_commit=False
        ),
        log_session_factory=sessionmaker(
            bind=log_engine, autoflush=False, autocommit=False, expire_on_commit=False
        ),
    )


def session_scope(factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a database session and ensure closure."""
    session = factory()
    try:
        yield session
    finally:
        session.close()
