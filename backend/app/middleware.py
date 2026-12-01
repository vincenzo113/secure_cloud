"""Request context middleware: request id, access log, security headers and a safe 500.

Written as raw ASGI (not BaseHTTPMiddleware) so that it adds no buffering to the request path and sees every
response, including the 413 of the body-size limit (Starlette's RequestBodyLimitMiddleware, installed inside
this one) and the ones produced by unhandled exceptions.
"""

import json
import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging_setup import request_id_var

log = logging.getLogger("app.access")

REQUEST_ID_HEADER = "x-request-id"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

_STRICT_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
# Swagger UI / ReDoc load their assets from a CDN: a relaxed policy only on those pages (and only if enabled)
_DOCS_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https:; "
             "worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'")
_DOCS_PATHS = ("/docs", "/redoc")


def _security_headers(path: str, hsts: bool) -> list[tuple[bytes, bytes]]:
    headers = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "no-referrer",
        "cache-control": "no-store",
        "cross-origin-opener-policy": "same-origin",
        "cross-origin-resource-policy": "same-origin",
        "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "content-security-policy": _DOCS_CSP if path.startswith(_DOCS_PATHS) else _STRICT_CSP,
    }
    if hsts:
        headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
    return [(k.encode(), v.encode()) for k, v in headers.items()]


def _route_template(scope: Scope) -> str:
    """Full route template of the matched endpoint (no ids, no query string); 'unmatched' otherwise.

    Routers included in other routers are mounted lazily: `route.path` holds only the innermost part
    (e.g. '/patients/{patient_id}'). The router prefixes are recovered from the real path, by removing the
    concrete suffix that the route matched (its template filled with the path parameters).
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    if not template:
        return "unmatched"
    path = scope.get("path", "")
    try:
        suffix = getattr(route, "path_format", template).format(
            **{k: str(v) for k, v in (scope.get("path_params") or {}).items()})
    except (KeyError, IndexError, ValueError):
        return template
    if suffix and path.endswith(suffix):
        return path[: len(path) - len(suffix)] + template
    return template


class RequestContextMiddleware:
    """Outermost middleware.

    - assigns the request id (a well-formed incoming X-Request-ID is propagated, otherwise a new UUID) and
      returns it in the response;
    - adds the security headers to every response;
    - turns unhandled exceptions into a generic JSON 500 (no stack trace, no debug page);
    - writes one access-log line per request: method, route template, status, latency.
    Completed-request callbacks (app.state.request_observers) receive the same data, e.g. to store metrics.
    """

    def __init__(self, app: ASGIApp, hsts: bool = False):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope.get("headers") or []).get(REQUEST_ID_HEADER.encode(), b"").decode("latin-1")
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else str(uuid.uuid4())
        token = request_id_var.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id

        extra_headers = _security_headers(scope.get("path", ""), self.hsts)
        extra_headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
        status = {"code": 500, "started": False}
        start = time.perf_counter()
        scope["state"]["request_start"] = start      # used to record the latency of each prediction

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"], status["started"] = message["status"], True
                names = {k for k, _ in extra_headers}
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names]
                message = {**message, "headers": headers + extra_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            log.exception("unhandled error", extra={"method": scope.get("method"), "route": _route_template(scope)})
            if status["started"]:
                raise   # headers already sent: nothing safe left to do, let the server close the connection
            body = json.dumps({"detail": "Internal server error", "request_id": request_id}).encode()
            await send_wrapper({"type": "http.response.start", "status": 500,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"content-length", str(len(body)).encode())]})
            await send_wrapper({"type": "http.response.body", "body": body})
        finally:
            latency_ms = (time.perf_counter() - start) * 1000
            record = {"method": scope.get("method"), "route": _route_template(scope), "status": status["code"],
                      "latency_ms": round(latency_ms, 2)}
            log.info("request", extra=record)
            app = scope.get("app")
            for observer in getattr(getattr(app, "state", None), "request_observers", []):
                try:
                    await observer(request_id=request_id, **record)
                except Exception:   # metrics must never break a request
                    log.warning("request observer failed", exc_info=True)
            request_id_var.reset(token)
