"""Migration of a patient to another doctor (DECISIONS.md, D1).

Doctor side: the owner asks to move a patient to another active doctor, can list and cancel the requests.
Administrator side (admin area): approves or rejects seeing only the patient pseudonym and the two doctors'
names, never clinical data; with the approval the ownership changes.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.db.engine import Databases
from app.db.models_credentials import ROLE_DOCTOR, Account
from app.db.models_patients import MigrationRequest, Patient
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext
from app.services.errors import ConflictError, InvalidInputError, NotFoundError


@dataclass(frozen=True)
class DoctorView:
    id: uuid.UUID
    display_name: str


@dataclass(frozen=True)
class MigrationView:
    id: uuid.UUID
    patient_id: uuid.UUID
    from_doctor: DoctorView
    to_doctor: DoctorView
    status: str
    requested_at: datetime
    decided_at: datetime | None


class MigrationService:
    def __init__(self, databases: Databases, audit: AuditLog):
        self.patients = databases.sessions["patients"]
        self.credentials = databases.sessions["credentials"]
        self.audit = audit

    async def _names(self, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not ids:
            return {}
        async with self.credentials() as session:
            rows = (await session.execute(select(Account.id, Account.display_name).where(Account.id.in_(ids)))).all()
        return {i: n for i, n in rows}

    async def _views(self, requests: list[MigrationRequest]) -> list[MigrationView]:
        names = await self._names({r.from_doctor_id for r in requests} | {r.to_doctor_id for r in requests})
        unknown = "(unknown)"
        return [MigrationView(id=r.id, patient_id=r.patient_id,
                              from_doctor=DoctorView(r.from_doctor_id, names.get(r.from_doctor_id, unknown)),
                              to_doctor=DoctorView(r.to_doctor_id, names.get(r.to_doctor_id, unknown)),
                              status=r.status, requested_at=r.requested_at, decided_at=r.decided_at)
                for r in requests]

    # --- doctor side ---
    async def list_doctors(self, p: Principal) -> list[DoctorView]:
        """Active doctors that can receive a patient (id and name only)."""
        async with self.credentials() as session:
            rows = (await session.execute(
                select(Account.id, Account.display_name)
                .where(Account.role == ROLE_DOCTOR, Account.is_active.is_(True), Account.id != p.account_id)
                .order_by(Account.display_name))).all()
        return [DoctorView(i, n) for i, n in rows]

    async def request(self, ctx: RequestContext, p: Principal, patient_id: uuid.UUID,
                      to_doctor_id: uuid.UUID) -> MigrationView:
        async with self.patients() as session:
            owned = await session.scalar(select(Patient.id).where(Patient.id == patient_id,
                                                                  Patient.owner_doctor_id == p.account_id))
        if owned is None:
            await self.audit.record(ctx, "migration.request", "not_found", actor_id=p.account_id,
                                    actor_role=p.role, resource_type="patient", resource_id=patient_id)
            raise NotFoundError("Patient not found")
        async with self.credentials() as session:
            target = await session.scalar(select(Account.id).where(
                Account.id == to_doctor_id, Account.role == ROLE_DOCTOR, Account.is_active.is_(True)))
        if target is None or to_doctor_id == p.account_id:
            await self.audit.record(ctx, "migration.request", "invalid", actor_id=p.account_id, actor_role=p.role,
                                    resource_type="patient", resource_id=patient_id)
            raise InvalidInputError("The destination must be another active doctor")
        req = MigrationRequest(id=uuid.uuid4(), patient_id=patient_id, from_doctor_id=p.account_id,
                               to_doctor_id=to_doctor_id, status="pending")
        try:
            async with self.patients() as session, session.begin():
                session.add(req)
                await session.flush()
                await session.refresh(req)
        except IntegrityError as exc:     # partial unique index: one pending request per patient
            await self.audit.record(ctx, "migration.request", "conflict", actor_id=p.account_id,
                                    actor_role=p.role, resource_type="patient", resource_id=patient_id)
            raise ConflictError("A migration request for this patient is already pending") from exc
        await self.audit.record(ctx, "migration.request", "success", actor_id=p.account_id, actor_role=p.role,
                                resource_type="migration_request", resource_id=req.id,
                                details={"patient_id": str(patient_id), "to_doctor_id": str(to_doctor_id)})
        return (await self._views([req]))[0]

    async def list_mine(self, p: Principal) -> list[MigrationView]:
        async with self.patients() as session:
            rows = (await session.execute(select(MigrationRequest)
                                          .where(MigrationRequest.from_doctor_id == p.account_id)
                                          .order_by(MigrationRequest.requested_at.desc()))).scalars().all()
        return await self._views(list(rows))

    # --- administrator side: only pseudonym and doctors' names, never clinical data ---
    async def list_for_admin(self, ctx: RequestContext, p: Principal, status: str | None) -> list[MigrationView]:
        stmt = select(MigrationRequest).order_by(MigrationRequest.requested_at)
        if status:
            stmt = stmt.where(MigrationRequest.status == status)
        async with self.patients() as session:
            rows = (await session.execute(stmt)).scalars().all()
        await self.audit.record(ctx, "admin.migration.list", "success", actor_id=p.account_id, actor_role=p.role,
                                details={"returned": len(rows), "status": status})
        return await self._views(list(rows))

    async def decide(self, ctx: RequestContext, p: Principal, request_id: uuid.UUID, approve: bool) -> MigrationView:
        """Approve (ownership moves to the destination doctor) or reject a pending request, atomically."""
        valid_target = True
        if approve:     # the destination must still be an active doctor at decision time
            pending_target = await self._pending_target(request_id)
            if pending_target is not None:
                async with self.credentials() as session:
                    valid_target = await session.scalar(select(Account.id).where(
                        Account.id == pending_target, Account.role == ROLE_DOCTOR,
                        Account.is_active.is_(True))) is not None
        outcome = "success"
        async with self.patients() as session, session.begin():
            req = (await session.execute(select(MigrationRequest).where(MigrationRequest.id == request_id)
                                         .with_for_update())).scalar_one_or_none()
            if req is None:
                outcome = "not_found"
            elif req.status != "pending":
                outcome = "conflict"
            elif approve and not valid_target:
                outcome = "invalid"
            else:
                if approve:
                    moved = await session.execute(
                        update(Patient).where(Patient.id == req.patient_id,
                                              Patient.owner_doctor_id == req.from_doctor_id)
                        .values(owner_doctor_id=req.to_doctor_id, updated_at=func.now()))
                    if moved.rowcount != 1:       # the patient changed owner in the meantime
                        outcome = "conflict"
                if outcome == "success":
                    req.status = "approved" if approve else "rejected"
                    req.decided_at, req.decided_by = func.now(), p.account_id
                    await session.flush()
                    await session.refresh(req)
        action = "admin.migration.approve" if approve else "admin.migration.reject"
        await self.audit.record(ctx, action, outcome, actor_id=p.account_id, actor_role=p.role,
                                resource_type="migration_request", resource_id=request_id,
                                details={"patient_id": str(req.patient_id)} if req is not None else None)
        if outcome == "not_found":
            raise NotFoundError("Migration request not found")
        if outcome == "conflict":
            raise ConflictError("The request is no longer pending or the patient changed owner")
        if outcome == "invalid":
            raise InvalidInputError("The destination doctor is no longer active")
        return (await self._views([req]))[0]

    async def _pending_target(self, request_id: uuid.UUID) -> uuid.UUID | None:
        async with self.patients() as session:
            return await session.scalar(select(MigrationRequest.to_doctor_id).where(
                MigrationRequest.id == request_id, MigrationRequest.status == "pending"))

    async def cancel(self, ctx: RequestContext, p: Principal, request_id: uuid.UUID) -> MigrationView:
        async with self.patients() as session, session.begin():
            req = (await session.execute(select(MigrationRequest).where(
                MigrationRequest.id == request_id, MigrationRequest.from_doctor_id == p.account_id)
                .with_for_update())).scalar_one_or_none()
            if req is not None and req.status == "pending":
                req.status = "cancelled"
                req.decided_at = func.now()
                await session.flush()
                await session.refresh(req)
                outcome = "success"
            else:
                outcome = "not_found" if req is None else "conflict"
        await self.audit.record(ctx, "migration.cancel", outcome, actor_id=p.account_id, actor_role=p.role,
                                resource_type="migration_request", resource_id=request_id)
        if outcome == "not_found":
            raise NotFoundError("Migration request not found")
        if outcome == "conflict":
            raise ConflictError("Only a pending request can be cancelled")
        return (await self._views([req]))[0]
