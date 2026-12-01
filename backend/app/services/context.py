"""Per-request context passed to the services (for the audit trail): request id and client address."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    request_id: str | None = None
    client_ip: str | None = None
    started_at: float | None = None     # time.perf_counter() when the request entered the service
