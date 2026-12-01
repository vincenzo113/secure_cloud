"""Milestone (a): status endpoints."""

import asyncio
import uuid

from app import __version__
from app.api.v1 import ops


async def test_healthz(client):
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_readyz_all_checks_pass(app, client):
    async def ok():
        return None

    app.state.readiness_checks.update({"model": ok, "credentials_db": ok})
    r = await client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"model": "ok", "credentials_db": "ok"}}


async def test_readyz_failing_check_returns_503_without_details(app, client):
    async def ok():
        return None

    async def broken():
        raise ConnectionError("password authentication failed for user cred_app")

    app.state.readiness_checks.update({"model": ok, "patients_db": broken})
    r = await client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "checks": {"model": "ok", "patients_db": "fail"}}
    assert "password" not in r.text


async def test_readyz_slow_check_times_out(app, client, monkeypatch):
    monkeypatch.setattr(ops, "READINESS_TIMEOUT_S", 0.05)

    async def slow():
        await asyncio.sleep(5)

    app.state.readiness_checks["log_db"] = slow
    r = await client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {"model": "ok", "log_db": "fail"}


async def test_version(app, client):
    r = await client.get("/version")
    assert r.status_code == 200
    assert r.json() == {"app_version": __version__, "api_version": "v1", "model_version": "v1"}


async def test_status_endpoints_carry_request_id(client):
    r = await client.get("/healthz")
    uuid.UUID(r.headers["x-request-id"])
