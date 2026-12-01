"""log_db (append-only): audit trail, operational events, request metrics, resource status.

The application user has INSERT and SELECT only; a trigger also rejects UPDATE, DELETE and TRUNCATE for
every user. No clinical data is ever written here: ids are pseudonymous, `details` holds outcomes only.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Float, Identity, Index, SmallInteger, Text, Uuid
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import LogBase, utc_now_column

APPEND_ONLY_TABLES = ("audit_events", "operational_events", "request_metrics", "resource_status")


class AuditEvent(LogBase):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_actor_id_ts", "actor_id", "ts"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ts: Mapped[datetime] = utc_now_column()
    request_id: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    actor_role: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    resource_type: Mapped[str | None] = mapped_column(Text)
    resource_id: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    client_ip: Mapped[str | None] = mapped_column(INET)
    details: Mapped[dict | None] = mapped_column(JSONB)


Index("ix_audit_events_ts", AuditEvent.ts)


class OperationalEvent(LogBase):
    __tablename__ = "operational_events"
    __table_args__ = (Index("ix_operational_events_event_type_ts", "event_type", "ts"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ts: Mapped[datetime] = utc_now_column()
    instance_id: Mapped[str | None] = mapped_column(Text)
    level: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSONB)


class RequestMetric(LogBase):
    __tablename__ = "request_metrics"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ts: Mapped[datetime] = utc_now_column()
    request_id: Mapped[str | None] = mapped_column(Text)
    instance_id: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(Text)                 # route template, never the raw URL
    status_code: Mapped[int] = mapped_column(SmallInteger)
    latency_ms: Mapped[float] = mapped_column(Float)


Index("ix_request_metrics_ts", RequestMetric.ts)


class ResourceStatus(LogBase):
    __tablename__ = "resource_status"
    __table_args__ = (Index("ix_resource_status_component_ts", "component", "ts"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ts: Mapped[datetime] = utc_now_column()
    instance_id: Mapped[str | None] = mapped_column(Text)
    component: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSONB)
