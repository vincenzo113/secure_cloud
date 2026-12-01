"""Aggregated metrics and model monitoring for the administrator. Aggregates only: never a single patient.

Model performance is measured on the assessments with a confirmed diagnosis, for the active model version:
overall and on a rolling window of the last MONITOR_WINDOW confirmed cases. "Retraining recommended" when the
errors in the window reach MONITOR_MAX_ERRORS or the window accuracy falls below MONITOR_MIN_ACCURACY (with
at least MONITOR_MIN_SAMPLES cases). Every transition of this state is written once to log_db.
"""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, desc, func, insert, select, text

from app.config import Settings
from app.db.engine import Databases
from app.db.models_log import OperationalEvent, RequestMetric
from app.db.models_patients import Assessment, ModelVersion
from app.ml.model import LoadedModel
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext

EVENT_RECOMMENDED = "model_retraining_recommended"
EVENT_CLEARED = "model_retraining_cleared"
MONITOR_LOCK_ID = 7_340_001          # pg advisory lock: one transition writer at a time across replicas


@dataclass(frozen=True)
class Performance:
    n: int
    tp: int
    tn: int
    fp: int
    fn: int
    accuracy: float | None
    sensitivity: float | None      # recall of P
    specificity: float | None      # recall of H
    errors: int

    @classmethod
    def of(cls, pairs: list[tuple[str, str]]) -> "Performance":
        """pairs: (predicted, confirmed)."""
        tp = sum(1 for p, c in pairs if p == "P" and c == "P")
        tn = sum(1 for p, c in pairs if p == "H" and c == "H")
        fp = sum(1 for p, c in pairs if p == "P" and c == "H")
        fn = sum(1 for p, c in pairs if p == "H" and c == "P")
        n = len(pairs)
        div = lambda a, b: a / b if b else None  # noqa: E731
        return cls(n=n, tp=tp, tn=tn, fp=fp, fn=fn, accuracy=div(tp + tn, n), sensitivity=div(tp, tp + fn),
                   specificity=div(tn, tn + fp), errors=fp + fn)


@dataclass(frozen=True)
class ModelStatus:
    model_version: str
    sha256: str
    state: str                              # "ok" | "retraining_recommended"
    reasons: list[str]
    overall: Performance
    window: Performance
    thresholds: dict
    registry_status: str | None
    last_transition_at: datetime | None


@dataclass(frozen=True)
class Metrics:
    period_hours: int
    generated_at: datetime
    predictions_total: int
    confirmed_total: int
    predictions_by_version: dict[str, int]
    predicted_class_distribution: dict[str, int]
    active_model: dict
    latency_ms: dict
    requests: dict = field(default_factory=dict)


class MonitoringService:
    def __init__(self, settings: Settings, databases: Databases, model: LoadedModel, audit: AuditLog):
        self.s = settings
        self.patients = databases.sessions["patients"]
        self.log = databases.sessions["log"]
        self.model = model
        self.audit = audit

    # --- model performance on confirmed cases ---
    async def _pairs(self, window: int | None) -> list[tuple[str, str]]:
        stmt = (select(Assessment.predicted_class, Assessment.confirmed_class)
                .where(Assessment.model_version == self.model.version, Assessment.confirmed_class.is_not(None)))
        if window:
            stmt = stmt.order_by(desc(Assessment.confirmed_at), desc(Assessment.id)).limit(window)
        async with self.patients() as session:
            return [tuple(r) for r in (await session.execute(stmt)).all()]

    def _evaluate(self, window: Performance) -> list[str]:
        reasons = []
        if window.errors >= self.s.monitor_max_errors:
            reasons.append(f"{window.errors} errors in the last {window.n} confirmed cases "
                           f"(threshold {self.s.monitor_max_errors})")
        if (window.n >= self.s.monitor_min_samples and window.accuracy is not None
                and window.accuracy < self.s.monitor_min_accuracy):
            reasons.append(f"rolling accuracy {window.accuracy:.3f} below {self.s.monitor_min_accuracy:.3f}")
        return reasons

    async def model_status(self, ctx: RequestContext | None = None, p: Principal | None = None) -> ModelStatus:
        overall = Performance.of(await self._pairs(None))
        window = Performance.of(await self._pairs(self.s.monitor_window))
        reasons = self._evaluate(window)
        async with self.patients() as session:
            registry = await session.scalar(select(ModelVersion.status).where(ModelVersion.version == self.model.version))
        async with self.log() as session:
            last = (await session.execute(self._last_transition())).first()
        status = ModelStatus(
            model_version=self.model.version, sha256=self.model.sha256,
            state="retraining_recommended" if reasons else "ok", reasons=reasons, overall=overall, window=window,
            thresholds={"window": self.s.monitor_window, "max_errors": self.s.monitor_max_errors,
                        "min_accuracy": self.s.monitor_min_accuracy, "min_samples": self.s.monitor_min_samples},
            registry_status=registry, last_transition_at=last[1] if last else None)
        if ctx is not None and p is not None:
            await self.audit.record(ctx, "admin.model.status", "success", actor_id=p.account_id, actor_role=p.role)
        return status

    def _last_transition(self):
        return (select(OperationalEvent.event_type, OperationalEvent.ts)
                .where(OperationalEvent.event_type.in_([EVENT_RECOMMENDED, EVENT_CLEARED]),
                       OperationalEvent.details["model_version"].astext == self.model.version)
                .order_by(desc(OperationalEvent.id)).limit(1))

    async def check_and_record(self, ctx: RequestContext | None = None, _assessment=None) -> str:
        """Called after every confirmed diagnosis: writes an event in log_db when the state changes.
        Serialized with an advisory lock, so concurrent replicas write each transition only once."""
        status = await self.model_status()
        recommended = status.state == "retraining_recommended"
        async with self.log() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MONITOR_LOCK_ID})
            last = (await session.execute(self._last_transition())).first()
            last_type = last[0] if last else None
            if recommended and last_type != EVENT_RECOMMENDED:
                event = EVENT_RECOMMENDED
            elif not recommended and last_type == EVENT_RECOMMENDED:
                event = EVENT_CLEARED
            else:
                return status.state
            await session.execute(insert(OperationalEvent).values(
                instance_id=self.s.instance_id, level="WARNING" if recommended else "INFO", event_type=event,
                details={"model_version": self.model.version, "reasons": status.reasons,
                         "window": asdict(status.window), "request_id": ctx.request_id if ctx else None}))
        return status.state

    # --- aggregated metrics ---
    async def metrics(self, ctx: RequestContext, p: Principal, hours: int | None = None) -> Metrics:
        hours = hours or self.s.metrics_default_hours
        since = datetime.now(UTC) - timedelta(hours=hours)
        async with self.patients() as session:
            by_version = (await session.execute(
                select(Assessment.model_version, func.count(), func.count(Assessment.confirmed_class))
                .group_by(Assessment.model_version))).all()
            distribution = dict((await session.execute(
                select(Assessment.predicted_class, func.count()).group_by(Assessment.predicted_class))).all())
            lat = (await session.execute(select(
                func.count(),
                func.percentile_cont(0.5).within_group(Assessment.latency_ms),
                func.percentile_cont(0.95).within_group(Assessment.latency_ms),
                func.percentile_cont(0.5).within_group(Assessment.inference_ms),
                func.percentile_cont(0.95).within_group(Assessment.inference_ms),
            ).where(Assessment.created_at >= since))).one()
        async with self.log() as session:
            req = (await session.execute(select(
                func.count(),
                func.count().filter(RequestMetric.status_code >= 500),
                func.count().filter(and_(RequestMetric.status_code >= 400, RequestMetric.status_code < 500)),
            ).where(RequestMetric.ts >= since, RequestMetric.route.like("/api/%")))).one()

        overall = Performance.of(await self._pairs(None))
        window = Performance.of(await self._pairs(self.s.monitor_window))
        rnd = lambda v: round(float(v), 3) if v is not None else None  # noqa: E731
        total = sum(n for _, n, _ in by_version)
        metrics = Metrics(
            period_hours=hours, generated_at=datetime.now(UTC),
            predictions_total=total, confirmed_total=sum(c for _, _, c in by_version),
            predictions_by_version={v: n for v, n, _ in by_version},
            predicted_class_distribution={"H": distribution.get("H", 0), "P": distribution.get("P", 0)},
            active_model={"model_version": self.model.version, "overall": asdict(overall),
                          "window": asdict(window), "window_size": self.s.monitor_window},
            latency_ms={"predictions_in_period": lat[0], "request_p50": rnd(lat[1]), "request_p95": rnd(lat[2]),
                        "inference_p50": rnd(lat[3]), "inference_p95": rnd(lat[4])},
            requests={"total": req[0], "server_errors": req[1], "client_errors": req[2],
                      "server_error_rate": req[1] / req[0] if req[0] else None,
                      "client_error_rate": req[2] / req[0] if req[0] else None})
        await self.audit.record(ctx, "admin.metrics.read", "success", actor_id=p.account_id, actor_role=p.role,
                                details={"period_hours": hours})
        return metrics
