"""Application factory: settings, logging, middlewares, routers and start-up / shutdown.

Every instance is a stateless replica: nothing kept in memory has to survive a request or be shared with
other instances (the ML model is read-only and identical on every replica).
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

from app import __version__
from app.api.v1 import api_router
from app.api.v1.ops import router as ops_router
from app.config import Settings, get_settings
from app.db.engine import Databases
from app.logging_setup import configure_logging
from app.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.ml.features import feature_schema
from app.ml.loader import load_active_model
from app.security.crypto import FieldCipher
from app.services.admin_accounts import AdminAccountService
from app.services.clinical import ClinicalService
from app.services.export import ExportService
from app.services.model_registry import ModelRegistryService
from app.services.monitoring import MonitoringService
from app.services.operations import OperationsLog
from app.services.migrations import MigrationService
from app.security.passwords import Passwords
from app.security.tokens import TokenCodec
from app.services.audit import AuditLog
from app.services.auth import AuthService
from app.services.errors import RateLimitedError, ServiceError

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, connect_databases: bool = True) -> FastAPI:
    """Build the application. connect_databases=False is only for tests of the bare HTTP layer."""
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.instance_id)
    for warning in production_warnings(settings):
        log.warning("risky production configuration", extra={"issue": warning})
    tokens = TokenCodec(settings)          # fails at start-up if JWT_SECRET is missing
    passwords = Passwords(settings)
    cipher = FieldCipher.from_settings(settings)   # fails at start-up if the PII keys are missing / invalid

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.info("startup", extra={"env": settings.app_env.value, "app_version": __version__})
        # the model is loaded once per process and kept in memory (read-only, identical on every replica);
        # a missing, corrupted or mismatching artifact stops the start-up (ModelLoadError)
        model = load_active_model(settings)
        app.state.model, app.state.model_version = model, model.version
        app.state.readiness_checks["model"] = _model_check(app)
        log.info("model loaded", extra={"model_version": model.version, "sha256": model.sha256,
                                        "kernel": model.kernel, "input_columns": len(model.input_columns)})
        databases = None
        if connect_databases:
            # a missing database password is a start-up error; engines connect lazily (pool)
            databases = Databases.from_settings(settings)
            app.state.db = databases
            app.state.readiness_checks.update(databases.readiness_checks())
            app.state.audit = AuditLog(databases.sessions["log"])
            app.state.auth_service = AuthService(settings, databases, passwords, tokens, app.state.audit)
            app.state.clinical_service = ClinicalService(databases, cipher, model, feature_schema(),
                                                         app.state.audit)
            app.state.migration_service = MigrationService(databases, app.state.audit)
            app.state.admin_account_service = AdminAccountService(databases, passwords, app.state.audit)
            app.state.monitoring_service = MonitoringService(settings, databases, model, app.state.audit)
            app.state.export_service = ExportService(settings, databases, feature_schema(), app.state.audit)
            app.state.model_registry_service = ModelRegistryService(settings, databases, model, app.state.audit)
            # model monitoring after every confirmed diagnosis (writes the state transitions to log_db)
            app.state.clinical_service.after_confirmation.append(app.state.monitoring_service.check_and_record)
            operations = OperationsLog(databases.sessions["log"], settings.instance_id)
            app.state.operations = operations
            app.state.request_observers.append(operations.request_observer)
            await operations.event("startup", details={"model_version": model.version, "app_version": __version__})
            await operations.resource_status("api_instance", "up", {"model_version": model.version})
        try:
            yield
        finally:
            if databases is not None:
                await app.state.operations.resource_status("api_instance", "down")
                await databases.dispose()
            log.info("shutdown")

    docs = settings.docs_enabled
    app = FastAPI(
        title="Alzheimer classification service (DARWIN)",
        version=__version__,
        debug=False,                      # never a debug page, in any environment
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.readiness_checks = {}       # name -> async callable raising on failure (model, databases)
    app.state.request_observers = []      # async callables receiving each completed request (metrics)
    app.state.model = None
    app.state.model_version = None
    app.state.db = None
    app.state.audit = AuditLog(None)
    app.state.auth_service = None
    app.state.passwords = passwords
    app.state.tokens = tokens
    _install_error_handlers(app)

    # Middlewares: the last added is the outermost.
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=settings.max_body_bytes)
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                           allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                           allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
                           expose_headers=[REQUEST_ID_HEADER], max_age=600)
    app.add_middleware(RequestContextMiddleware, hsts=settings.hsts_enabled)

    app.include_router(ops_router)
    app.include_router(api_router)
    return app


def production_warnings(settings: Settings) -> list[str]:
    """Settings that are acceptable in development but should not reach production."""
    if not settings.is_production:
        return []
    issues = []
    if settings.docs_enabled:
        issues.append("DOCS_ENABLED=true exposes /docs and /openapi.json")
    if not settings.hsts_enabled:
        issues.append("HSTS_ENABLED=false: enable it when the service is reached over HTTPS only")
    if settings.log_level == "DEBUG":
        issues.append("LOG_LEVEL=DEBUG")
    if settings.retrain_launcher == "subprocess":
        issues.append("RETRAIN_LAUNCHER=subprocess starts the job on the API host (use a separate job runner)")
    return issues


def _model_check(app: FastAPI):
    async def check() -> None:
        if getattr(app.state, "model", None) is None:
            raise RuntimeError("model not loaded")
    return check


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError) -> JSONResponse:
        headers = {}
        if exc.status_code == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if isinstance(exc, RateLimitedError):
            headers["Retry-After"] = str(exc.retry_after_s)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        """422 with location and message only: the submitted values (passwords, clinical features) are never
        echoed back, unlike FastAPI's default which includes the 'input' of every error."""
        errors = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
                  for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)
