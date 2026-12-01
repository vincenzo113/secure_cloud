"""patients_db: pseudonymized patients, assessments with prediction and confirmed diagnosis, migration
requests, model registry and retraining jobs.

Doctor ids are logical references to credentials_db.accounts (no cross-database foreign keys): ownership is
checked by the service layer on every access.
"""

import uuid
from datetime import datetime

from sqlalchemy import ARRAY, CheckConstraint, DateTime, Double, Float, ForeignKey, Index, LargeBinary, SmallInteger, \
    String, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import PatientsBase, utc_now_column

N_FEATURES = 450


class Patient(PatientsBase):
    __tablename__ = "patients"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)             # the pseudonym exposed by the API
    owner_doctor_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    identity_enc: Mapped[bytes | None] = mapped_column(LargeBinary)           # AES-256-GCM, optional
    created_at: Mapped[datetime] = utc_now_column()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class Assessment(PatientsBase):
    __tablename__ = "assessments"
    __table_args__ = (
        CheckConstraint(f"cardinality(features) = {N_FEATURES}", name="features_length"),
        CheckConstraint("predicted_class IN ('H', 'P')", name="predicted_class"),
        CheckConstraint("confirmed_class IS NULL OR confirmed_class IN ('H', 'P')", name="confirmed_class"),
        CheckConstraint("(confirmed_class IS NULL) = (confirmed_at IS NULL)", name="confirmed_consistency"),
        CheckConstraint("prob_p BETWEEN 0 AND 1 AND confidence BETWEEN 0 AND 1", name="probabilities"),
        Index("ix_assessments_patient_id_created_at", "patient_id", "created_at"),
        Index("ix_assessments_model_version_confirmed_at", "model_version", "confirmed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid)
    features: Mapped[list[float]] = mapped_column(ARRAY(Double))             # canonical DARWIN column order
    feature_schema_version: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    predicted_class: Mapped[str] = mapped_column(String(1))
    prob_p: Mapped[float] = mapped_column(Double)
    decision: Mapped[float] = mapped_column(Double)
    confidence: Mapped[float] = mapped_column(Double)
    model_version: Mapped[str] = mapped_column(Text)
    inference_ms: Mapped[float] = mapped_column(Float)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = utc_now_column()
    confirmed_class: Mapped[str | None] = mapped_column(String(1))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)


Index("ix_assessments_created_at", Assessment.created_at)


class MigrationRequest(PatientsBase):
    __tablename__ = "migration_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'cancelled')", name="status"),
        CheckConstraint("from_doctor_id <> to_doctor_id", name="different_doctors"),
        # at most one pending request per patient
        Index("uq_migration_requests_pending_patient", "patient_id", unique=True,
              postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    from_doctor_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    to_doctor_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    requested_at: Mapped[datetime] = utc_now_column()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class ModelVersion(PatientsBase):
    __tablename__ = "model_versions"
    __table_args__ = (
        CheckConstraint("status IN ('candidate', 'rejected', 'approved')", name="status"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    )

    version: Mapped[str] = mapped_column(Text, primary_key=True)
    artifact_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(Text)
    metrics: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    parent_version: Mapped[str | None] = mapped_column(Text)
    retrain_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = utc_now_column()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class RetrainJob(PatientsBase):
    __tablename__ = "retrain_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="status"),
        # one retraining at a time: a second request while one is queued or running is refused
        Index("uq_retrain_jobs_single_active", text("(true)"), unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    requested_by: Mapped[uuid.UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))
    requested_at: Mapped[datetime] = utc_now_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_version: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
