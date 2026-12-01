"""Administrator area: doctor accounts, migration decisions, aggregated metrics, model status, pseudonymized
training-data export. No endpoint here returns individual clinical records.
"""

import uuid
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.schemas import MigrationOut
from app.security.dependencies import request_context, require_role
from app.services.admin_accounts import AccountView, AdminAccountService
from app.services.auth import Principal
from app.services.context import RequestContext
from app.services.export import ExportService
from app.services.migrations import MigrationService
from app.services.model_registry import ModelRegistryService
from app.services.monitoring import MonitoringService

admin = require_role("admin")
router = APIRouter(prefix="/admin", tags=["admin"],
                   responses={401: {"description": "Not authenticated"}, 403: {"description": "Not an administrator"}})


def _svc(name: str):
    def get(request: Request):
        return getattr(request.app.state, name)
    return get


accounts_svc = _svc("admin_account_service")
migrations_svc = _svc("migration_service")
monitoring_svc = _svc("monitoring_service")
export_svc = _svc("export_service")


# --- schemas ---
class DoctorCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)


class AccountOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role: str
    is_active: bool
    must_change_password: bool
    locked: bool
    created_at: datetime

    @classmethod
    def of(cls, v: AccountView) -> "AccountOut":
        return cls(**asdict(v))


class AccountWithPasswordOut(BaseModel):
    account: AccountOut
    temporary_password: str = Field(description="Shown only once; must be changed at the first login")


class PerformanceOut(BaseModel):
    n: int
    tp: int
    tn: int
    fp: int
    fn: int
    accuracy: float | None
    sensitivity: float | None
    specificity: float | None
    errors: int


class ModelStatusOut(BaseModel):
    model_version: str
    sha256: str
    state: Literal["ok", "retraining_recommended"]
    reasons: list[str]
    overall: PerformanceOut
    window: PerformanceOut
    thresholds: dict
    registry_status: str | None
    last_transition_at: datetime | None


class MetricsOut(BaseModel):
    period_hours: int
    generated_at: datetime
    predictions_total: int
    confirmed_total: int
    predictions_by_version: dict[str, int]
    predicted_class_distribution: dict[str, int]
    active_model: dict
    latency_ms: dict
    requests: dict


# --- doctor accounts ---
@router.get("/doctors", response_model=list[AccountOut])
async def list_doctors(ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                       svc: AdminAccountService = Depends(accounts_svc)):
    return [AccountOut.of(v) for v in await svc.list_doctors(ctx, p)]


@router.post("/doctors", response_model=AccountWithPasswordOut, status_code=201,
             responses={409: {"description": "Username already in use"}})
async def create_doctor(body: DoctorCreateIn, ctx: RequestContext = Depends(request_context),
                        p: Principal = Depends(admin), svc: AdminAccountService = Depends(accounts_svc)):
    """Creates a doctor account with a temporary password (returned once)."""
    r = await svc.create_doctor(ctx, p, body.username, body.display_name)
    return AccountWithPasswordOut(account=AccountOut.of(r.account), temporary_password=r.temporary_password)


@router.post("/doctors/{account_id}/deactivate", response_model=AccountOut, responses={404: {}})
async def deactivate_doctor(account_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                            p: Principal = Depends(admin), svc: AdminAccountService = Depends(accounts_svc)):
    """No physical deletion: the account is disabled and all its sessions are closed."""
    return AccountOut.of(await svc.set_active(ctx, p, account_id, False))


@router.post("/doctors/{account_id}/reactivate", response_model=AccountOut, responses={404: {}})
async def reactivate_doctor(account_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                            p: Principal = Depends(admin), svc: AdminAccountService = Depends(accounts_svc)):
    return AccountOut.of(await svc.set_active(ctx, p, account_id, True))


@router.post("/doctors/{account_id}/reset-password", response_model=AccountWithPasswordOut, responses={404: {}})
async def reset_password(account_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                         p: Principal = Depends(admin), svc: AdminAccountService = Depends(accounts_svc)):
    """New temporary password (returned once), change required at the next login; all sessions closed."""
    r = await svc.reset_password(ctx, p, account_id)
    return AccountWithPasswordOut(account=AccountOut.of(r.account), temporary_password=r.temporary_password)


# --- migrations ---
@router.get("/migration-requests", response_model=list[MigrationOut])
async def list_migrations(status: Literal["pending", "approved", "rejected", "cancelled"] | None = "pending",
                          ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                          svc: MigrationService = Depends(migrations_svc)):
    """Patient pseudonym and the two doctors' names only."""
    return [MigrationOut.of(v) for v in await svc.list_for_admin(ctx, p, status)]


@router.post("/migration-requests/{request_id}/approve", response_model=MigrationOut,
             responses={404: {}, 409: {"description": "Not pending / owner changed"}})
async def approve_migration(request_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                            p: Principal = Depends(admin), svc: MigrationService = Depends(migrations_svc)):
    return MigrationOut.of(await svc.decide(ctx, p, request_id, approve=True))


@router.post("/migration-requests/{request_id}/reject", response_model=MigrationOut,
             responses={404: {}, 409: {"description": "Not pending"}})
async def reject_migration(request_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                           p: Principal = Depends(admin), svc: MigrationService = Depends(migrations_svc)):
    return MigrationOut.of(await svc.decide(ctx, p, request_id, approve=False))


# --- metrics and model ---
@router.get("/metrics", response_model=MetricsOut)
async def metrics(hours: int | None = Query(default=None, ge=1, le=24 * 90),
                  ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                  svc: MonitoringService = Depends(monitoring_svc)):
    """Aggregated metrics: predictions, confirmed cases, performance of the active model (overall and rolling
    window), class distribution, prediction latency p50/p95 and request error rate in the period."""
    return MetricsOut(**asdict(await svc.metrics(ctx, p, hours)))


@router.get("/model/status", response_model=ModelStatusOut)
async def model_status(ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                       svc: MonitoringService = Depends(monitoring_svc)):
    """Active model and monitoring state ('retraining_recommended' with the reasons)."""
    return ModelStatusOut(**asdict(await svc.model_status(ctx, p)))


class ModelVersionOut(BaseModel):
    version: str
    status: Literal["candidate", "rejected", "approved"]
    active: bool = Field(description="Version served by this instance (MODEL_VERSION)")
    sha256: str
    created_at: datetime
    approved_at: datetime | None
    parent_version: str | None
    retrain_job_id: uuid.UUID | None
    metrics: dict
    comparison: dict | None


class RetrainJobOut(BaseModel):
    id: uuid.UUID
    status: Literal["queued", "running", "succeeded", "failed"]
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    result_version: str | None
    error: str | None


registry_svc = _svc("model_registry_service")


@router.get("/models", response_model=list[ModelVersionOut])
async def list_models(ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                      svc: ModelRegistryService = Depends(registry_svc)):
    """Registered versions with status, SHA-256, hold-out metrics and the comparison with the parent version."""
    return [ModelVersionOut(**asdict(v)) for v in await svc.list_versions(ctx, p)]


@router.post("/models/{version}/approve", response_model=ModelVersionOut,
             responses={404: {}, 409: {"description": "Not a candidate, or artifact modified"}})
async def approve_model(version: str = Path(pattern=r"^v\d{1,6}$"), ctx: RequestContext = Depends(request_context),
                        p: Principal = Depends(admin), svc: ModelRegistryService = Depends(registry_svc)):
    """Marks a validated candidate as approved. It becomes active when the service is restarted with
    MODEL_VERSION / MODEL_SHA256 of this version (rolling update in WP3)."""
    return ModelVersionOut(**asdict(await svc.approve(ctx, p, version)))


@router.post("/models/retrain", response_model=RetrainJobOut, status_code=202,
             responses={409: {"description": "A job is already queued or running"}})
async def retrain(ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                  svc: ModelRegistryService = Depends(registry_svc)):
    """Queues a retraining job, run by a separate process (never inside the API)."""
    return RetrainJobOut(**asdict(await svc.request_retraining(ctx, p)))


@router.get("/retrain-jobs", response_model=list[RetrainJobOut])
async def list_retrain_jobs(p: Principal = Depends(admin), svc: ModelRegistryService = Depends(registry_svc)):
    return [RetrainJobOut(**asdict(j)) for j in await svc.list_jobs()]


@router.get("/retrain-jobs/{job_id}", response_model=RetrainJobOut, responses={404: {}})
async def get_retrain_job(job_id: uuid.UUID, p: Principal = Depends(admin),
                          svc: ModelRegistryService = Depends(registry_svc)):
    return RetrainJobOut(**asdict(await svc.get_job(job_id)))


@router.get("/training-data/export", response_class=Response,
            responses={200: {"content": {"text/csv": {}}, "description": "ID (HMAC), 450 features, class"}})
async def export_training_data(ctx: RequestContext = Depends(request_context), p: Principal = Depends(admin),
                               svc: ExportService = Depends(export_svc)) -> Response:
    """Confirmed cases, pseudonymized: the patient id is replaced by an HMAC, no identifying data or dates."""
    body, n = await svc.training_data_csv(ctx, p)
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="training_data.csv"',
                             "X-Record-Count": str(n)})
