"""Status endpoints: liveness, readiness and versions. Outside /api/v1, unauthenticated, no sensitive data."""

import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import __version__

log = logging.getLogger(__name__)
router = APIRouter(tags=["ops"])

READINESS_TIMEOUT_S = 2.0


class HealthOut(BaseModel):
    status: str


class ReadinessOut(BaseModel):
    status: str
    checks: dict[str, str]


class VersionOut(BaseModel):
    app_version: str
    api_version: str
    model_version: str | None


@router.get("/healthz", response_model=HealthOut)
async def healthz() -> HealthOut:
    """The process is alive and answers: no dependency is checked here."""
    return HealthOut(status="ok")


async def _run_check(name: str, check) -> tuple[str, bool]:
    try:
        await asyncio.wait_for(check(), timeout=READINESS_TIMEOUT_S)
        return name, True
    except Exception as exc:   # the reason is logged, never returned to the caller
        log.warning("readiness check failed", extra={"check": name, "error": type(exc).__name__})
        return name, False


@router.get("/readyz", response_model=ReadinessOut, responses={503: {"model": ReadinessOut}})
async def readyz(request: Request):
    """Ready to serve traffic: every registered check (model loaded, databases reachable) passes."""
    checks: dict = request.app.state.readiness_checks
    results = await asyncio.gather(*(_run_check(n, c) for n, c in checks.items()))
    ready = all(ok for _, ok in results)
    body = ReadinessOut(status="ready" if ready else "not_ready",
                        checks={n: "ok" if ok else "fail" for n, ok in results})
    return JSONResponse(body.model_dump(), status_code=200 if ready else 503)


@router.get("/version", response_model=VersionOut)
async def version(request: Request) -> VersionOut:
    return VersionOut(app_version=__version__, api_version="v1",
                      model_version=getattr(request.app.state, "model_version", None))
