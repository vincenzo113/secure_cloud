"""SQLAlchemy 2.x models for the Patients DB (minimized clinical data)."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.engines import PatientsBase


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _uuid_str() -> str:
    return str(uuid4())


class Patient(PatientsBase):
    """Pseudonymized patient record owned by a single doctor."""

    __tablename__ = "patients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    pseudonym_code: Mapped[str] = mapped_column(
        String(128), unique=True, index=True, nullable=False
    )
    doctor_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )

    predictions: Mapped[list["Prediction"]] = relationship(back_populates="patient")
    migration_requests: Mapped[list["MigrationRequest"]] = relationship(back_populates="patient")


class Prediction(PatientsBase):
    """Inference record and optional physical diagnosis confirmation."""

    __tablename__ = "predictions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    patient_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("patients.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    doctor_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    features: Mapped[dict[str, float]] = mapped_column(JSON, nullable=False)
    prob_p: Mapped[float] = mapped_column(Float, nullable=False)
    predicted_label: Mapped[str] = mapped_column(String(8), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True, nullable=False
    )
    confirmed_label: Mapped[str | None] = mapped_column(String(8), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )
    is_error: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    patient: Mapped[Patient] = relationship(back_populates="predictions")


class MigrationRequest(PatientsBase):
    """Doctor-to-doctor patient ownership transfer workflow."""

    __tablename__ = "migration_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    patient_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("patients.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    from_doctor: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    to_doctor: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), index=True, default="pending", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now, nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    patient: Mapped[Patient] = relationship(back_populates="migration_requests")
