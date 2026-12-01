"""AuditLog fallback: a failing log_db never fails the request, the event goes to the application log."""

import logging
import uuid

from app.services.audit import AuditLog
from app.services.context import RequestContext


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _broken_sessions():
    raise ConnectionError("log_db unreachable")


async def _capture(audit: AuditLog, **kwargs):
    handler, logger = _Collect(), logging.getLogger("app.audit")
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        await audit.record(RequestContext("req-1", "not-an-ip"), "auth.login", "denied", **kwargs)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)
    return handler.records


async def test_audit_write_failure_falls_back_to_application_log():
    actor = uuid.uuid4()
    records = await _capture(AuditLog(_broken_sessions), actor_id=actor, details={"reason": "x"})
    assert [r.getMessage() for r in records] == ["audit write failed"]
    event = records[0].audit
    assert event["actor_id"] == str(actor) and event["action"] == "auth.login" and "client_ip" not in event


async def test_audit_without_database_logs_the_event():
    records = await _capture(AuditLog(None), resource_id=uuid.uuid4())
    assert records[0].getMessage() == "audit event (no log_db)"
    assert records[0].audit["request_id"] == "req-1"
