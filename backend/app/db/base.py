"""Declarative bases: one per database, so that each Alembic chain sees only its own tables."""

from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# deterministic constraint names: migrations and models stay comparable
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class CredentialsBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class PatientsBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class LogBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def utc_now_column(nullable: bool = False) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=nullable, server_default=func.now())
