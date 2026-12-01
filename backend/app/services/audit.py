"""Audit trail in log_db: who did what, when, with which outcome, under which request id.

Never clinical data: resource ids are pseudonymous UUIDs and `details` carries outcomes / counters only.
A failed audit write does not fail the request (availability SLA): the event is written to the structured
application log instead, with a dedicated message, so that it can be recovered (see DECISIONS.md).
"""

import ipaddress
import logging
import uuid

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models_log import AuditEvent
from app.services.context import RequestContext

log = logging.getLogger("app.audit")


def _valid_ip(value: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


class AuditLog:
    def __init__(self, log_sessions: async_sessionmaker | None):
        self._sessions = log_sessions

    async def record(self, ctx: RequestContext, action: str, outcome: str, *, actor_id: uuid.UUID | None = None,
                     actor_role: str | None = None, resource_type: str | None = None,
                     resource_id: uuid.UUID | str | None = None, details: dict | None = None) -> None:
        row = {"request_id": ctx.request_id, "actor_id": actor_id, "actor_role": actor_role, "action": action,
               "resource_type": resource_type, "resource_id": str(resource_id) if resource_id else None,
               "outcome": outcome, "client_ip": _valid_ip(ctx.client_ip), "details": details}
        if self._sessions is None:
            log.info("audit event (no log_db)", extra={"audit": _printable(row)})
            return
        try:
            async with self._sessions() as session, session.begin():
                await session.execute(insert(AuditEvent).values(**row))
        except Exception:
            log.error("audit write failed", exc_info=True, extra={"audit": _printable(row)})


def _printable(row: dict) -> dict:
    return {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in row.items() if v is not None}
