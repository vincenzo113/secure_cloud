"""Structured JSON logging on stdout, with the request id of the current request.

Log records must never contain clinical features, tokens or passwords: callers log identifiers and outcomes
only. The access log records the route template (e.g. /api/v1/patients/{patient_id}), never the raw URL or
the query string.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# attributes of every LogRecord: anything else passed with extra={...} is emitted as a JSON field
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message", "asctime", "taskName", "color_message"}   # color_message: uvicorn's ANSI-colored duplicate


class JsonFormatter(logging.Formatter):
    def __init__(self, instance_id: str):
        super().__init__()
        self.instance_id = instance_id

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "instance": self.instance_id,
        }
        request_id = request_id_var.get()
        if request_id:
            entry["request_id"] = request_id
        entry.update({k: v for k, v in record.__dict__.items() if k not in _RESERVED and not k.startswith("_")})
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(level: str, instance_id: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(instance_id))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # uvicorn: same JSON format; its access log is replaced by ours (it would print raw paths and query strings)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # HTTP client libraries log full URLs (ids, query strings) at INFO: keep only warnings
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
