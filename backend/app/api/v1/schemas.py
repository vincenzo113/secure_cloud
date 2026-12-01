"""Request and response schemas of the doctor area.

Input and output models are separate: inputs reject unknown fields (no mass assignment: an owner, a
prediction or a timestamp can never be set by the client); outputs contain no internal field (owner id,
ciphertexts, hashes, feature schema version, latency).
"""

import uuid
from datetime import date, datetime
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from app.ml.features import FeatureValidationError, feature_schema
from app.services.clinical import AssessmentView, Identity, PatientView
from app.services.migrations import DoctorView, MigrationView

Label = Literal["H", "P"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- patients ---
class IdentityIn(_In):
    """Optional identifying data, kept to a minimum and stored encrypted."""
    name: str | None = Field(default=None, min_length=1, max_length=200)
    birth_date: date | None = None

    @field_validator("birth_date")
    @classmethod
    def _plausible(cls, value):
        if value is not None and not date(1900, 1, 1) <= value <= date.today():
            raise ValueError("birth_date must be between 1900-01-01 and today")
        return value


class PatientIn(_In):
    identity: IdentityIn | None = None


class IdentityOut(BaseModel):
    name: str | None
    birth_date: date | None


class PatientOut(BaseModel):
    id: uuid.UUID = Field(description="Pseudonym of the patient")
    created_at: datetime
    updated_at: datetime
    assessments: int
    identity: IdentityOut | None

    @classmethod
    def of(cls, v: PatientView) -> "PatientOut":
        identity = IdentityOut(name=v.identity.name, birth_date=v.identity.birth_date) if v.identity else None
        return cls(id=v.id, created_at=v.created_at, updated_at=v.updated_at, assessments=v.assessments,
                   identity=identity)


def identity_of(body: PatientIn) -> Identity | None:
    if body.identity is None:
        return None
    return Identity(name=body.identity.name, birth_date=body.identity.birth_date)


# --- assessments ---
class AssessmentIn(_In):
    """The complete DARWIN record: the 450 feature columns with the dataset's names."""
    features: dict[str, Any] = Field(description="450 entries column -> number, e.g. {'air_time1': 5160, ...}")
    _vector: np.ndarray = PrivateAttr()

    @model_validator(mode="after")
    def _validate_features(self):
        try:
            self._vector = feature_schema().to_vector(self.features)
        except FeatureValidationError as exc:
            raise ValueError("; ".join(exc.problems)) from None
        return self

    @property
    def vector(self) -> np.ndarray:
        return self._vector


class ConfirmedDiagnosisIn(_In):
    label: Label = Field(description="H = healthy, P = Alzheimer patient (after the physical examination)")


class ConfirmedDiagnosisOut(BaseModel):
    label: Label
    confirmed_at: datetime


class AssessmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: uuid.UUID
    patient_id: uuid.UUID
    predicted_class: Label = Field(serialization_alias="class", description="H or P")
    confidence: float = Field(description="Probability of the predicted class")
    prob_p: float = Field(serialization_alias="prob_P", description="Probability of class P")
    decision: float = Field(description="SVM decision function (> 0 means P)")
    model_version: str
    created_at: datetime
    confirmed_diagnosis: ConfirmedDiagnosisOut | None

    @classmethod
    def of(cls, v: AssessmentView) -> "AssessmentOut":
        confirmed = (ConfirmedDiagnosisOut(label=v.confirmed_class, confirmed_at=v.confirmed_at)
                     if v.confirmed_class else None)
        return cls(id=v.id, patient_id=v.patient_id, predicted_class=v.predicted_class, confidence=v.confidence,
                   prob_p=v.prob_p, decision=v.decision, model_version=v.model_version, created_at=v.created_at,
                   confirmed_diagnosis=confirmed)


class AssessmentDetailOut(AssessmentOut):
    features: dict[str, float]

    @classmethod
    def of(cls, v: AssessmentView) -> "AssessmentDetailOut":
        return cls(**AssessmentOut.of(v).model_dump(), features=v.features)


# --- migrations ---
class DoctorOut(BaseModel):
    id: uuid.UUID
    display_name: str

    @classmethod
    def of(cls, v: DoctorView) -> "DoctorOut":
        return cls(id=v.id, display_name=v.display_name)


class MigrationRequestIn(_In):
    to_doctor_id: uuid.UUID


class MigrationOut(BaseModel):
    id: uuid.UUID
    patient_id: uuid.UUID
    from_doctor: DoctorOut
    to_doctor: DoctorOut
    status: Literal["pending", "approved", "rejected", "cancelled"]
    requested_at: datetime
    decided_at: datetime | None

    @classmethod
    def of(cls, v: MigrationView) -> "MigrationOut":
        return cls(id=v.id, patient_id=v.patient_id, from_doctor=DoctorOut.of(v.from_doctor),
                   to_doctor=DoctorOut.of(v.to_doctor), status=v.status, requested_at=v.requested_at,
                   decided_at=v.decided_at)
