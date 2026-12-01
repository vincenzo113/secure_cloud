"""Model registry and retraining jobs (administrator).

The API never trains: POST /admin/models/retrain only queues a job and, with RETRAIN_LAUNCHER=subprocess,
starts `python -m app.jobs.retrain --job-id ...` as a separate process (in WP3: a Kubernetes Job).
Approval changes the registry status only: the active version is the one configured (MODEL_VERSION +
MODEL_SHA256) and changes with a restart, which is also how a rollback is done (docs/RUNBOOK.md).
"""

import hashlib
import logging
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import BACKEND_DIR, Settings
from app.db.engine import Databases
from app.db.models_patients import ModelVersion, RetrainJob
from app.ml.model import LoadedModel
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext
from app.services.errors import ConflictError, NotFoundError

log = logging.getLogger(__name__)
SUMMARY_METRICS = ("holdout_accuracy", "holdout_roc_auc", "holdout_recall", "holdout_specificity", "cv_accuracy")


@dataclass(frozen=True)
class ModelVersionView:
    version: str
    status: str
    active: bool
    sha256: str
    created_at: datetime
    approved_at: datetime | None
    parent_version: str | None
    retrain_job_id: uuid.UUID | None
    metrics: dict
    comparison: dict | None


@dataclass(frozen=True)
class RetrainJobView:
    id: uuid.UUID
    status: str
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    result_version: str | None
    error: str | None


class ModelRegistryService:
    def __init__(self, settings: Settings, databases: Databases, model: LoadedModel, audit: AuditLog):
        self.s = settings
        self.sessions = databases.sessions["patients"]
        self.model = model
        self.audit = audit

    def _view(self, m: ModelVersion) -> ModelVersionView:
        metrics = m.metrics or {}
        return ModelVersionView(version=m.version, status=m.status, active=m.version == self.model.version,
                                sha256=m.sha256, created_at=m.created_at, approved_at=m.approved_at,
                                parent_version=m.parent_version, retrain_job_id=m.retrain_job_id,
                                metrics={k: metrics[k] for k in SUMMARY_METRICS if k in metrics},
                                comparison=metrics.get("comparison"))

    async def list_versions(self, ctx: RequestContext, p: Principal) -> list[ModelVersionView]:
        async with self.sessions() as session:
            rows = (await session.execute(select(ModelVersion).order_by(ModelVersion.created_at))).scalars().all()
        await self.audit.record(ctx, "admin.model.list", "success", actor_id=p.account_id, actor_role=p.role)
        return [self._view(m) for m in rows]

    async def approve(self, ctx: RequestContext, p: Principal, version: str) -> ModelVersionView:
        """candidate -> approved, only if the artifact on disk still has the registered SHA-256."""
        outcome, reason = "success", None
        async with self.sessions() as session, session.begin():
            m = (await session.execute(select(ModelVersion).where(ModelVersion.version == version)
                                       .with_for_update())).scalar_one_or_none()
            if m is None:
                outcome = "not_found"
            elif m.status != "candidate":
                outcome, reason = "conflict", f"version is '{m.status}', only a candidate can be approved"
            else:
                path = Path(self.s.model_store_dir) / m.artifact_path
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != m.sha256:
                    outcome, reason = "conflict", "artifact missing or modified since registration"
                else:
                    m.status, m.approved_at, m.approved_by = "approved", func.now(), p.account_id
                    await session.flush()
                    await session.refresh(m)
        await self.audit.record(ctx, "admin.model.approve", outcome, actor_id=p.account_id, actor_role=p.role,
                                resource_type="model_version", resource_id=version,
                                details={"reason": reason} if reason else None)
        if outcome == "not_found":
            raise NotFoundError("Model version not found")
        if outcome == "conflict":
            raise ConflictError(reason)
        return self._view(m)

    # --- retraining jobs ---
    async def request_retraining(self, ctx: RequestContext, p: Principal) -> RetrainJobView:
        job = RetrainJob(id=uuid.uuid4(), requested_by=p.account_id, status="queued")
        try:
            async with self.sessions() as session, session.begin():
                session.add(job)
                await session.flush()
                await session.refresh(job)
        except IntegrityError as exc:      # partial unique index: one queued / running job at a time
            await self.audit.record(ctx, "admin.model.retrain", "conflict", actor_id=p.account_id,
                                    actor_role=p.role)
            raise ConflictError("A retraining job is already queued or running") from exc
        launched = self._launch(job.id) if self.s.retrain_launcher == "subprocess" else None
        if launched is False:
            async with self.sessions() as session, session.begin():
                await session.execute(update(RetrainJob).where(RetrainJob.id == job.id).values(
                    status="failed", finished_at=func.now(), error="the job process could not be started"))
            job = await self._job(job.id)
        await self.audit.record(ctx, "admin.model.retrain", "success" if launched is not False else "error",
                                actor_id=p.account_id, actor_role=p.role, resource_type="retrain_job",
                                resource_id=job.id, details={"launcher": self.s.retrain_launcher})
        return self._job_view(job)

    def _launch(self, job_id: uuid.UUID) -> bool:
        """Start the job as a detached process (it outlives the request and the API worker)."""
        python = str(self.s.retrain_python or sys.executable)
        logs = Path(self.s.model_store_dir) / "jobs"
        try:
            logs.mkdir(parents=True, exist_ok=True)
            out = open(logs / f"{job_id}.log", "ab")
            kwargs = {"cwd": str(BACKEND_DIR), "stdout": out, "stderr": subprocess.STDOUT,
                      "stdin": subprocess.DEVNULL, "env": dict(os.environ)}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen([python, "-m", "app.jobs.retrain", "--job-id", str(job_id)], **kwargs)  # noqa: S603
            out.close()
            return True
        except OSError:
            log.error("retraining job not started", exc_info=True, extra={"job_id": str(job_id)})
            return False

    async def _job(self, job_id: uuid.UUID) -> RetrainJob | None:
        async with self.sessions() as session:
            return await session.get(RetrainJob, job_id)

    @staticmethod
    def _job_view(j: RetrainJob) -> RetrainJobView:
        return RetrainJobView(id=j.id, status=j.status, requested_at=j.requested_at, started_at=j.started_at,
                              finished_at=j.finished_at, result_version=j.result_version, error=j.error)

    async def get_job(self, job_id: uuid.UUID) -> RetrainJobView:
        job = await self._job(job_id)
        if job is None:
            raise NotFoundError("Retraining job not found")
        return self._job_view(job)

    async def list_jobs(self, limit: int = 20) -> list[RetrainJobView]:
        async with self.sessions() as session:
            rows = (await session.execute(select(RetrainJob).order_by(RetrainJob.requested_at.desc())
                                          .limit(limit))).scalars().all()
        return [self._job_view(j) for j in rows]
