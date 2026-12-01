"""Doctor area: patients, assessments with synchronous prediction, confirmed diagnoses.

Object-level authorization: every query is filtered by the owner (the authenticated doctor). A patient or
assessment of another doctor is indistinguishable from a missing one (NotFoundError -> 404). Every read and
write of clinical data is written to the audit trail (ids and outcomes only, never clinical values).
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

import numpy as np
from sqlalchemy import func, select, update

from app.db.engine import Databases
from app.db.models_patients import Assessment, Patient
from app.ml.features import FeatureSchema
from app.ml.model import LoadedModel
from app.security.crypto import FieldCipher
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext
from app.services.errors import NotFoundError

LABELS = ("H", "P")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Identity:
    name: str | None = None
    birth_date: date | None = None

    def to_json(self) -> dict:
        return {"name": self.name, "birth_date": self.birth_date.isoformat() if self.birth_date else None}

    @classmethod
    def from_json(cls, data: dict) -> "Identity":
        bd = data.get("birth_date")
        return cls(name=data.get("name"), birth_date=date.fromisoformat(bd) if bd else None)


@dataclass(frozen=True)
class PatientView:
    id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    identity: Identity | None
    assessments: int


@dataclass(frozen=True)
class AssessmentView:
    id: uuid.UUID
    patient_id: uuid.UUID
    predicted_class: str
    confidence: float
    prob_p: float
    decision: float
    model_version: str
    created_at: datetime
    confirmed_class: str | None
    confirmed_at: datetime | None
    features: dict[str, float] | None = None


ConfirmationHook = Callable[[RequestContext, Assessment], Awaitable[None]]


class ClinicalService:
    def __init__(self, databases: Databases, cipher: FieldCipher, model: LoadedModel, schema: FeatureSchema,
                 audit: AuditLog):
        self.sessions = databases.sessions["patients"]
        self.cipher = cipher
        self.model = model
        self.schema = schema
        self.audit = audit
        self.after_confirmation: list[ConfirmationHook] = []   # e.g. model monitoring (admin area)

    async def _audit(self, ctx, p: Principal, action, outcome, rtype, rid, details=None):
        await self.audit.record(ctx, action, outcome, actor_id=p.account_id, actor_role=p.role,
                                resource_type=rtype, resource_id=rid, details=details)

    # --- patients ---
    def _identity(self, patient: Patient) -> Identity | None:
        if patient.identity_enc is None:
            return None
        return Identity.from_json(self.cipher.decrypt(patient.identity_enc, patient.id))

    def _patient_view(self, patient: Patient, n_assessments: int) -> PatientView:
        return PatientView(id=patient.id, created_at=patient.created_at, updated_at=patient.updated_at,
                           identity=self._identity(patient), assessments=n_assessments)

    async def create_patient(self, ctx: RequestContext, p: Principal, identity: Identity | None) -> PatientView:
        patient_id = uuid.uuid4()
        enc = None
        if identity is not None and (identity.name or identity.birth_date):
            enc = self.cipher.encrypt(identity.to_json(), patient_id)
        async with self.sessions() as session, session.begin():
            patient = Patient(id=patient_id, owner_doctor_id=p.account_id, identity_enc=enc)
            session.add(patient)
            await session.flush()
            await session.refresh(patient)
        await self._audit(ctx, p, "patient.create", "success", "patient", patient_id,
                          {"identity": enc is not None})
        return self._patient_view(patient, 0)

    def _owned(self, p: Principal):
        return select(Patient).where(Patient.owner_doctor_id == p.account_id)

    async def list_patients(self, ctx: RequestContext, p: Principal, limit: int, offset: int) -> list[PatientView]:
        counts = (select(Assessment.patient_id, func.count().label("n")).group_by(Assessment.patient_id)
                  .subquery())
        stmt = (select(Patient, func.coalesce(counts.c.n, 0))
                .outerjoin(counts, counts.c.patient_id == Patient.id)
                .where(Patient.owner_doctor_id == p.account_id)
                .order_by(Patient.created_at.desc(), Patient.id).limit(limit).offset(offset))
        async with self.sessions() as session:
            rows = (await session.execute(stmt)).all()
        await self._audit(ctx, p, "patient.list", "success", "patient", None, {"returned": len(rows)})
        return [self._patient_view(patient, n) for patient, n in rows]

    async def get_patient(self, ctx: RequestContext, p: Principal, patient_id: uuid.UUID) -> PatientView:
        async with self.sessions() as session:
            patient = (await session.execute(self._owned(p).where(Patient.id == patient_id))).scalar_one_or_none()
            n = 0 if patient is None else await session.scalar(
                select(func.count()).select_from(Assessment).where(Assessment.patient_id == patient_id))
        if patient is None:
            await self._audit(ctx, p, "patient.read", "not_found", "patient", patient_id)
            raise NotFoundError("Patient not found")
        await self._audit(ctx, p, "patient.read", "success", "patient", patient_id)
        return self._patient_view(patient, n)

    # --- assessments ---
    def _assessment_view(self, a: Assessment, with_features: bool = False) -> AssessmentView:
        features = dict(zip(self.schema.columns, a.features)) if with_features else None
        return AssessmentView(id=a.id, patient_id=a.patient_id, predicted_class=a.predicted_class,
                              confidence=a.confidence, prob_p=a.prob_p, decision=a.decision,
                              model_version=a.model_version, created_at=a.created_at,
                              confirmed_class=a.confirmed_class, confirmed_at=a.confirmed_at, features=features)

    async def create_assessment(self, ctx: RequestContext, p: Principal, patient_id: uuid.UUID,
                                features: np.ndarray) -> AssessmentView:
        """`features`: the validated 450-feature vector (FeatureSchema.to_vector). Prediction is synchronous;
        the record, the prediction and its latency are stored together."""
        async with self.sessions() as session, session.begin():
            owned = await session.scalar(select(Patient.id).where(Patient.id == patient_id,
                                                                  Patient.owner_doctor_id == p.account_id)
                                         .with_for_update())
            if owned is None:
                outcome = "not_found"
            else:
                start = time.perf_counter()
                pred = self.model.predict_full(features)
                inference_ms = (time.perf_counter() - start) * 1000
                latency_ms = (time.perf_counter() - ctx.started_at) * 1000 if ctx.started_at else None
                assessment = Assessment(
                    id=uuid.uuid4(), patient_id=patient_id, created_by=p.account_id,
                    features=[float(v) for v in features], feature_schema_version=self.schema.version,
                    predicted_class=pred.predicted_class, prob_p=pred.prob_p, decision=pred.decision,
                    confidence=pred.confidence, model_version=self.model.version, inference_ms=inference_ms,
                    latency_ms=latency_ms)
                session.add(assessment)
                await session.flush()
                await session.refresh(assessment)
                await session.execute(update(Patient).where(Patient.id == patient_id)
                                      .values(updated_at=func.now()))
                outcome = "success"
        if outcome == "not_found":
            await self._audit(ctx, p, "assessment.create", "not_found", "patient", patient_id)
            raise NotFoundError("Patient not found")
        await self._audit(ctx, p, "assessment.create", "success", "assessment", assessment.id,
                          {"patient_id": str(patient_id), "model_version": self.model.version})
        return self._assessment_view(assessment)

    async def list_assessments(self, ctx: RequestContext, p: Principal, patient_id: uuid.UUID, limit: int,
                               offset: int) -> list[AssessmentView]:
        async with self.sessions() as session:
            owned = await session.scalar(select(Patient.id).where(Patient.id == patient_id,
                                                                  Patient.owner_doctor_id == p.account_id))
            rows = [] if owned is None else (await session.execute(
                select(Assessment).where(Assessment.patient_id == patient_id)
                .order_by(Assessment.created_at.desc(), Assessment.id).limit(limit).offset(offset))).scalars().all()
        if owned is None:
            await self._audit(ctx, p, "assessment.list", "not_found", "patient", patient_id)
            raise NotFoundError("Patient not found")
        await self._audit(ctx, p, "assessment.list", "success", "patient", patient_id, {"returned": len(rows)})
        return [self._assessment_view(a) for a in rows]

    def _owned_assessment(self, p: Principal, assessment_id: uuid.UUID):
        return (select(Assessment).join(Patient, Patient.id == Assessment.patient_id)
                .where(Assessment.id == assessment_id, Patient.owner_doctor_id == p.account_id))

    async def get_assessment(self, ctx: RequestContext, p: Principal, assessment_id: uuid.UUID) -> AssessmentView:
        async with self.sessions() as session:
            a = (await session.execute(self._owned_assessment(p, assessment_id))).scalar_one_or_none()
        if a is None:
            await self._audit(ctx, p, "assessment.read", "not_found", "assessment", assessment_id)
            raise NotFoundError("Assessment not found")
        await self._audit(ctx, p, "assessment.read", "success", "assessment", assessment_id)
        return self._assessment_view(a, with_features=True)

    async def confirm_diagnosis(self, ctx: RequestContext, p: Principal, assessment_id: uuid.UUID,
                                label: str) -> AssessmentView:
        """Diagnosis confirmed after the physical examination; setting it again corrects it (idempotent PUT)."""
        async with self.sessions() as session, session.begin():
            a = (await session.execute(self._owned_assessment(p, assessment_id).with_for_update(of=Assessment))
                 ).scalar_one_or_none()
            if a is not None:
                previous = a.confirmed_class
                a.confirmed_class, a.confirmed_at, a.confirmed_by = label, datetime.now(UTC), p.account_id
        if a is None:
            await self._audit(ctx, p, "assessment.confirm", "not_found", "assessment", assessment_id)
            raise NotFoundError("Assessment not found")
        await self._audit(ctx, p, "assessment.confirm", "success", "assessment", assessment_id,
                          {"corrected": previous is not None})
        for hook in self.after_confirmation:
            try:
                await hook(ctx, a)
            except Exception:   # monitoring must never undo or fail a confirmed diagnosis
                log.warning("confirmation hook failed", exc_info=True)
        return self._assessment_view(a)
