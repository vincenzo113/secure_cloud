"""Operational data in log_db: per-request metrics (error rate) and operational events.

Both are best effort: a failure is logged and never affects the request or the start-up.
"""

import logging

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models_log import OperationalEvent, RequestMetric, ResourceStatus

log = logging.getLogger(__name__)

# status endpoints are polled continuously (load balancer, polling agent): they would flood the table
SKIPPED_ROUTES = {"/healthz", "/readyz", "/version"}


class OperationsLog:
    def __init__(self, log_sessions: async_sessionmaker, instance_id: str):
        self.sessions = log_sessions
        self.instance_id = instance_id

    async def request_observer(self, *, request_id: str, method: str, route: str, status: int,
                               latency_ms: float) -> None:
        """Registered in app.state.request_observers: one row per completed API request."""
        if route in SKIPPED_ROUTES or method == "OPTIONS":
            return
        async with self.sessions() as session, session.begin():
            await session.execute(insert(RequestMetric).values(
                request_id=request_id, instance_id=self.instance_id, method=method, route=route,
                status_code=status, latency_ms=latency_ms))

    async def event(self, event_type: str, level: str = "INFO", details: dict | None = None) -> None:
        try:
            async with self.sessions() as session, session.begin():
                await session.execute(insert(OperationalEvent).values(
                    instance_id=self.instance_id, level=level, event_type=event_type, details=details))
        except Exception:
            log.warning("operational event not written", exc_info=True, extra={"event_type": event_type})

    async def resource_status(self, component: str, status: str, details: dict | None = None) -> None:
        try:
            async with self.sessions() as session, session.begin():
                await session.execute(insert(ResourceStatus).values(
                    instance_id=self.instance_id, component=component, status=status, details=details))
        except Exception:
            log.warning("resource status not written", exc_info=True, extra={"component": component})
