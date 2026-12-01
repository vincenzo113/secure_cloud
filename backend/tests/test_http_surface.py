"""Milestone (a): middlewares, security headers, CORS, body limit, docs switch, safe errors, settings, logging."""

import json
import uuid

import httpx
import pytest
from fastapi import Body
from pydantic import ValidationError

from app.main import create_app as _create_app
from tests.conftest import make_settings


def create_app(settings):
    return _create_app(settings, connect_databases=False)


def _client(app):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def _app_with_test_routes(**overrides):
    app = create_app(make_settings(**overrides))

    @app.post("/test/echo")
    async def echo(payload: dict = Body(...)):
        return {"keys": len(payload)}

    @app.get("/test/items/{item_id}")
    async def item(item_id: str):
        return {"ok": True}

    from fastapi import APIRouter
    inner, outer = APIRouter(prefix="/patients"), APIRouter(prefix="/test/v9")

    @inner.get("/{patient_id}/assessments/{n}")
    async def nested(patient_id: str, n: int):
        return {"ok": True}

    outer.include_router(inner)
    app.include_router(outer)

    @app.get("/test/boom")
    async def boom():
        raise RuntimeError("secret internal detail")

    return app


# --- request id ---
async def test_valid_incoming_request_id_is_propagated(client):
    r = await client.get("/healthz", headers={"X-Request-ID": "abc-123_XYZ.987"})
    assert r.headers["x-request-id"] == "abc-123_XYZ.987"


@pytest.mark.parametrize("bad", ["short", "x" * 65, "has space inside", "inj\"ect{}<script>"])
async def test_malformed_incoming_request_id_is_replaced(client, bad):
    r = await client.get("/healthz", headers={"X-Request-ID": bad})
    assert r.headers["x-request-id"] != bad
    uuid.UUID(r.headers["x-request-id"])


# --- security headers ---
async def test_security_headers_on_every_response(client):
    for path in ("/healthz", "/does-not-exist"):
        r = await client.get(path)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["content-security-policy"].startswith("default-src 'none'")
        assert "strict-transport-security" not in r.headers


async def test_hsts_when_enabled():
    app = create_app(make_settings(hsts_enabled=True))
    async with _client(app) as c:
        r = await c.get("/healthz")
    assert r.headers["strict-transport-security"].startswith("max-age=")


# --- OpenAPI docs switch ---
async def test_docs_disabled_by_default(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404


async def test_docs_enabled_from_configuration():
    app = create_app(make_settings(docs_enabled=True))
    async with _client(app) as c:
        assert (await c.get("/openapi.json")).status_code == 200
        r = await c.get("/docs")
    assert r.status_code == 200
    assert "cdn.jsdelivr.net" in r.headers["content-security-policy"]


# --- errors ---
async def test_unhandled_exception_returns_generic_500():
    app = _app_with_test_routes()
    async with _client(app) as c:
        r = await c.get("/test/boom", headers={"X-Request-ID": "req-boom-0001"})
    assert r.status_code == 500
    assert r.json() == {"detail": "Internal server error", "request_id": "req-boom-0001"}
    assert "secret internal detail" not in r.text and "Traceback" not in r.text
    assert r.headers["x-content-type-options"] == "nosniff"


# --- body limit ---
async def test_body_within_limit_is_accepted():
    app = _app_with_test_routes(max_body_bytes=1024)
    async with _client(app) as c:
        r = await c.post("/test/echo", json={"a": 1})
    assert r.status_code == 200


async def test_body_over_declared_limit_is_rejected():
    app = _app_with_test_routes(max_body_bytes=1024)
    async with _client(app) as c:
        r = await c.post("/test/echo", json={f"k{i}": i for i in range(500)})
    assert r.status_code == 413
    assert "x-request-id" in r.headers


async def test_chunked_body_over_limit_is_rejected():
    app = _app_with_test_routes(max_body_bytes=1024)

    async def chunks():
        yield b'{"a": "'
        for _ in range(10):
            yield b"x" * 200
        yield b'"}'

    async with _client(app) as c:
        r = await c.post("/test/echo", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413


# --- CORS ---
async def test_cors_allows_only_configured_origins():
    app = create_app(make_settings(cors_origins="http://localhost:5173"))
    async with _client(app) as c:
        ok = await c.options("/healthz", headers={"Origin": "http://localhost:5173",
                                                  "Access-Control-Request-Method": "GET"})
        bad = await c.options("/healthz", headers={"Origin": "https://evil.example",
                                                   "Access-Control-Request-Method": "GET"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in bad.headers


async def test_no_cors_headers_without_configuration(client):
    r = await client.get("/healthz", headers={"Origin": "http://localhost:5173"})
    assert "access-control-allow-origin" not in r.headers


# --- settings ---
def test_settings_parse_origins_and_reject_wildcard():
    assert make_settings(cors_origins="http://a.test, http://b.test").cors_origins == ["http://a.test", "http://b.test"]
    with pytest.raises(ValidationError):
        make_settings(cors_origins="*")


def test_settings_reject_invalid_log_level():
    with pytest.raises(ValidationError):
        make_settings(log_level="verbose")


def test_production_warnings():
    from app.main import production_warnings
    assert production_warnings(make_settings(app_env="development", docs_enabled=True)) == []
    risky = production_warnings(make_settings(app_env="production", docs_enabled=True, log_level="DEBUG"))
    assert len(risky) == 4
    safe = make_settings(app_env="production", hsts_enabled=True, retrain_launcher="none")
    assert production_warnings(safe) == []


def test_settings_default_to_production_without_docs(monkeypatch):
    for var in ("APP_ENV", "DOCS_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    s = make_settings(app_env="production")
    assert s.is_production and not s.docs_enabled


# --- logging ---
async def test_access_log_is_json_with_route_template_only(capsys):
    app = _app_with_test_routes()
    async with _client(app) as c:
        await c.get("/test/items/patient-secret-id?token=abc", headers={"X-Request-ID": "req-log-00001"})
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    access = [e for e in lines if e["msg"] == "request"]
    assert access, lines
    entry = access[-1]
    assert entry["route"] == "/test/items/{item_id}"
    assert entry["status"] == 200 and entry["method"] == "GET"
    assert entry["request_id"] == "req-log-00001" and entry["instance"] == "test-instance"
    assert "patient-secret-id" not in json.dumps(lines) and "token=abc" not in json.dumps(lines)


async def test_access_log_template_of_nested_routers(capsys):
    app = _app_with_test_routes()
    async with _client(app) as c:
        r = await c.get("/test/v9/patients/abc-123/assessments/7")
    assert r.status_code == 200
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    routes = [e["route"] for e in lines if e["msg"] == "request"]
    assert routes == ["/test/v9/patients/{patient_id}/assessments/{n}"]


async def test_request_observers_receive_completed_requests():
    app = create_app(make_settings())
    seen = []

    async def observer(**record):
        seen.append(record)

    async def broken_observer(**record):
        raise RuntimeError("metrics store down")

    app.state.request_observers.extend([broken_observer, observer])
    async with _client(app) as c:
        r = await c.get("/healthz")
    assert r.status_code == 200
    assert seen and seen[0]["route"] == "/healthz" and seen[0]["status"] == 200
    assert set(seen[0]) == {"request_id", "method", "route", "status", "latency_ms"}
