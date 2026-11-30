"""Append-only repository for the Log DB (exposes strictly INSERT and SELECT)."""

from datetime import datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.db.models_log import EventLog, ResourceSample


class LogRepository:
    """Append-only data access layer for Log DB; never exposes UPDATE or DELETE."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def insert_event(
        self,
        *,
        level: str,
        event_type: str,
        instance_id: str,
        actor_id: str | None = None,
        actor_role: str | None = None,
        request_id: str | None = None,
        route: str | None = None,
        status_code: int | None = None,
        latency_ms: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> EventLog:
        """Append a single event row to `events`."""
        row = EventLog(
            level=level,
            event_type=event_type,
            actor_id=actor_id,
            actor_role=actor_role,
            request_id=request_id,
            route=route,
            status_code=status_code,
            latency_ms=latency_ms,
            instance_id=instance_id,
            details=details,
        )
        self._session.add(row)
        self._session.commit()
        self._session.refresh(row)
        return row

    def insert_resource_sample(
        self,
        *,
        instance_id: str,
        in_flight_requests: int,
        status: str,
        cpu: float | None = None,
        mem: float | None = None,
        model_version: str | None = None,
    ) -> ResourceSample:
        """Append a resource telemetry sample to `resource_samples`."""
        row = ResourceSample(
            instance_id=instance_id,
            cpu=cpu,
            mem=mem,
            in_flight_requests=in_flight_requests,
            model_version=model_version,
            status=status,
        )
        self._session.add(row)
        self._session.commit()
        self._session.refresh(row)
        return row

    def query_events(
        self,
        *,
        level: str | None = None,
        event_type: str | None = None,
        actor_id: str | None = None,
        request_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EventLog], int]:
        """Select paginated events with optional filters."""
        stmt = select(EventLog)
        count_stmt = select(func.count()).select_from(EventLog)

        filters = []
        if level is not None:
            filters.append(EventLog.level == level)
        if event_type is not None:
            filters.append(EventLog.event_type == event_type)
        if actor_id is not None:
            filters.append(EventLog.actor_id == actor_id)
        if request_id is not None:
            filters.append(EventLog.request_id == request_id)
        if since is not None:
            filters.append(EventLog.timestamp >= since)
        if until is not None:
            filters.append(EventLog.timestamp <= until)

        for f in filters:
            stmt = stmt.where(f)
            count_stmt = count_stmt.where(f)

        total = int(self._session.scalar(count_stmt) or 0)
        rows = list(
            self._session.scalars(
                stmt.order_by(desc(EventLog.timestamp), desc(EventLog.id))
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return rows, total

    def query_resource_samples(
        self,
        *,
        instance_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ResourceSample]:
        """Select recent resource samples."""
        stmt = select(ResourceSample)
        if instance_id is not None:
            stmt = stmt.where(ResourceSample.instance_id == instance_id)
        return list(
            self._session.scalars(
                stmt.order_by(desc(ResourceSample.timestamp), desc(ResourceSample.id))
                .limit(limit)
                .offset(offset)
            ).all()
        )
