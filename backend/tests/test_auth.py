"""Milestone (c): authentication and authorization against the *_test databases."""

import asyncio
import time
import uuid

import asyncpg
import httpx
import jwt
import pytest
from fastapi import Depends

from app.db.engine import db_name
from app.main import create_app
from app.security.dependencies import current_principal, require_role
from app.services.accounts import create_account
from app.services.errors import ConflictError, InvalidInputError
from tests.conftest import TEST_JWT_SECRET, make_db_settings

pytestmark = pytest.mark.usefixtures("migrated_db")

PASSWORD = "Una password lunga 2026"
NEW_PASSWORD = "Un'altra password 2027!"
NO_LIMITS = {"login_rate_limit_per_ip": 10_000, "login_rate_limit_per_username": 10_000}


class Api:
    """Test client bound to an app instance (lifespan running) with helpers to create accounts."""

    def __init__(self, app, client):
        self.app, self.client = app, client

    async def account(self, role="doctor", password=PASSWORD, must_change=False, active=True):
        username = f"{role}-{uuid.uuid4().hex[:10]}"
        acc = await create_account(self.app.state.db.sessions["credentials"], self.app.state.passwords,
                                   username=username, display_name=f"Test {role}", role=role, password=password,
                                   must_change_password=must_change)
        if not active:
            await sql(self.app, "credentials", "UPDATE accounts SET is_active = false WHERE id = $1", acc.id)
        return acc

    async def login(self, username, password=PASSWORD):
        return await self.client.post("/api/v1/auth/login", json={"username": username, "password": password})

    async def tokens(self, username, password=PASSWORD):
        r = await self.login(username, password)
        assert r.status_code == 200, r.text
        return r.json()


async def sql(app, key, statement, *args, role="app"):
    """Run a statement in a test database as the application user (or the owner)."""
    s = app.state.settings
    user, secret = {("credentials", "app"): (s.cred_app_user, s.cred_app_password),
                    ("log", "app"): (s.log_app_user, s.log_app_password)}.get(
        (key, role), (s.migrator_user, s.migrator_password))
    conn = await asyncpg.connect(host=s.db_host, port=s.db_port, user=user, password=secret.get_secret_value(),
                                 database=db_name(s, key))
    try:
        return await conn.fetch(statement, *args)
    finally:
        await conn.close()


def _build_app(**overrides):
    app = create_app(make_db_settings(**{**NO_LIMITS, **overrides}))

    @app.get("/test/any-user")
    async def any_user(p=Depends(current_principal)):
        return {"id": str(p.account_id)}

    @app.get("/test/doctor-only")
    async def doctor_only(p=Depends(require_role("doctor"))):
        return {"ok": True}

    @app.get("/test/admin-only")
    async def admin_only(p=Depends(require_role("admin"))):
        return {"ok": True}

    return app


async def _api(client_ip="127.0.0.1", **overrides):
    app = _build_app(**overrides)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(client_ip, 50000))
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    return Api(app, client), ctx


@pytest.fixture
async def api():
    a, ctx = await _api()
    yield a
    await a.client.aclose()
    await ctx.__aexit__(None, None, None)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# --- login ---
async def test_login_returns_tokens_and_me(api):
    acc = await api.account()
    t = await api.tokens(acc.username)
    assert t["token_type"] == "bearer" and t["expires_in"] == 900 and t["must_change_password"] is False
    me = await api.client.get("/api/v1/auth/me", headers=bearer(t["access_token"]))
    assert me.status_code == 200
    assert me.json() == {"id": str(acc.id), "username": acc.username, "display_name": "Test doctor",
                         "role": "doctor", "must_change_password": False}
    assert "password_hash" not in me.text and "$argon2" not in me.text


async def test_access_log_uses_full_route_template(api):
    import logging

    class Collect(logging.Handler):
        def __init__(self):
            super().__init__()
            self.routes = []

        def emit(self, record):
            self.routes.append(getattr(record, "route", None))

    handler = Collect()
    logging.getLogger("app.access").addHandler(handler)
    try:
        acc = await api.account()
        t = await api.tokens(acc.username)
        await api.client.get("/api/v1/auth/me", headers=bearer(t["access_token"]))
    finally:
        logging.getLogger("app.access").removeHandler(handler)
    assert handler.routes == ["/api/v1/auth/login", "/api/v1/auth/me"]


async def test_username_is_case_insensitive(api):
    acc = await api.account()
    assert (await api.login(acc.username.upper())).status_code == 200


async def test_same_error_for_unknown_user_wrong_password_and_inactive(api):
    acc = await api.account()
    inactive = await api.account(active=False)
    responses = [await api.login(acc.username, "wrong password 123"),
                 await api.login("nobody-" + uuid.uuid4().hex[:8], PASSWORD),
                 await api.login(inactive.username, PASSWORD),
                 await api.login("Invalid Name With Spaces", PASSWORD)]
    assert {r.status_code for r in responses} == {401}
    assert {r.text for r in responses} == {'{"detail":"Invalid credentials"}'}
    assert all(r.headers["www-authenticate"] == "Bearer" for r in responses)


async def test_validation_errors_do_not_echo_the_password(api):
    r = await api.client.post("/api/v1/auth/login",
                              json={"username": "x", "password": "p" * 200, "is_admin": True})
    assert r.status_code == 422
    assert "ppppp" not in r.text
    assert {tuple(e["loc"]) for e in r.json()["detail"]} == {("body", "password"), ("body", "is_admin")}


# --- lockout and rate limiting ---
async def test_account_locked_after_consecutive_failures_counter_in_db():
    api, ctx = await _api(login_max_failures=3, login_lockout_s=2)
    try:
        acc = await api.account()
        for _ in range(3):
            assert (await api.login(acc.username, "wrong password 123")).status_code == 401
        rows = await sql(api.app, "credentials", "SELECT locked_until IS NOT NULL AS locked FROM accounts WHERE id=$1",
                         acc.id)
        assert rows[0]["locked"]
        locked = await api.login(acc.username)          # right password, but locked: same generic error
        assert locked.status_code == 401 and locked.json() == {"detail": "Invalid credentials"}
        await asyncio.sleep(2.2)
        assert (await api.login(acc.username)).status_code == 200
        rows = await sql(api.app, "credentials", "SELECT failed_login_count, locked_until FROM accounts WHERE id=$1",
                         acc.id)
        assert rows[0]["failed_login_count"] == 0 and rows[0]["locked_until"] is None
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)


async def test_lock_is_shared_between_replicas():
    """Two app instances (two replicas) count the failures in the same database."""
    a, ctx_a = await _api(login_max_failures=2, login_lockout_s=60)
    b, ctx_b = await _api(login_max_failures=2, login_lockout_s=60)
    try:
        acc = await a.account()
        assert (await a.login(acc.username, "wrong password 123")).status_code == 401
        assert (await b.login(acc.username, "wrong password 123")).status_code == 401
        assert (await a.login(acc.username)).status_code == 401      # locked by the failures on both replicas
    finally:
        for api, ctx in ((a, ctx_a), (b, ctx_b)):
            await api.client.aclose()
            await ctx.__aexit__(None, None, None)


async def test_login_rate_limit_per_ip():
    ip = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.7"
    api, ctx = await _api(client_ip=ip, login_rate_limit_per_ip=3, login_rate_limit_per_username=1000)
    try:
        for i in range(3):
            assert (await api.login(f"someone{i}", "whatever password")).status_code == 401
        r = await api.login("someone-else", "whatever password")
        assert r.status_code == 429 and r.headers["retry-after"] == "60"
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)


async def test_login_rate_limit_per_username():
    api, ctx = await _api(login_rate_limit_per_ip=1000, login_rate_limit_per_username=2, login_max_failures=100)
    try:
        acc = await api.account()
        for _ in range(2):
            await api.login(acc.username, "wrong password 123")
        assert (await api.login(acc.username)).status_code == 429
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)


# --- access tokens ---
async def test_missing_malformed_expired_tampered_tokens_rejected(api):
    acc = await api.account()
    t = await api.tokens(acc.username)
    codec = api.app.state.tokens
    expired, _ = codec.issue_access(acc.id, "doctor", now=time.time() - 3600)
    payload = jwt.decode(t["access_token"], options={"verify_signature": False})
    forged = jwt.encode({**payload, "role": "admin"}, "attacker-secret-attacker-secret-0123", algorithm="HS256",
                        headers={"kid": "k1"})
    for headers in ({}, {"Authorization": "Basic abc"}, bearer("garbage"), bearer(expired), bearer(forged)):
        r = await api.client.get("/test/any-user", headers=headers)
        assert r.status_code == 401, headers
        assert r.headers["www-authenticate"] == "Bearer"


async def test_token_with_role_not_matching_the_account_is_rejected(api):
    acc = await api.account(role="doctor")
    forged, _ = api.app.state.tokens.issue_access(acc.id, "admin")    # valid signature, wrong role claim
    assert (await api.client.get("/test/admin-only", headers=bearer(forged))).status_code == 401


async def test_token_of_deactivated_account_is_rejected(api):
    acc = await api.account()
    t = await api.tokens(acc.username)
    assert (await api.client.get("/test/any-user", headers=bearer(t["access_token"]))).status_code == 200
    await sql(api.app, "credentials", "UPDATE accounts SET is_active = false WHERE id = $1", acc.id)
    assert (await api.client.get("/test/any-user", headers=bearer(t["access_token"]))).status_code == 401
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": t["refresh_token"]})).status_code == 401


# --- roles ---
async def test_roles_are_enforced(api):
    doctor, admin = await api.account("doctor"), await api.account("admin")
    d = (await api.tokens(doctor.username))["access_token"]
    a = (await api.tokens(admin.username))["access_token"]
    assert (await api.client.get("/test/doctor-only", headers=bearer(d))).status_code == 200
    assert (await api.client.get("/test/admin-only", headers=bearer(d))).status_code == 403
    assert (await api.client.get("/test/admin-only", headers=bearer(a))).status_code == 200
    assert (await api.client.get("/test/doctor-only", headers=bearer(a))).status_code == 403


# --- refresh rotation ---
async def test_refresh_rotates_and_reuse_revokes_the_family(api):
    acc = await api.account()
    t1 = await api.tokens(acc.username)
    r2 = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": t1["refresh_token"]})
    assert r2.status_code == 200
    t2 = r2.json()
    assert t2["refresh_token"] != t1["refresh_token"]
    assert (await api.client.get("/test/any-user", headers=bearer(t2["access_token"]))).status_code == 200

    # the rotated token is replayed (e.g. stolen): denied, and the legitimate descendant is revoked too
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": t1["refresh_token"]})).status_code == 401
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": t2["refresh_token"]})).status_code == 401

    rows = await sql(api.app, "credentials", "SELECT token_hash FROM refresh_tokens WHERE account_id = $1", acc.id)
    stored = {bytes(r["token_hash"]) for r in rows}
    assert t1["refresh_token"].encode() not in stored and len(stored) == 2   # only SHA-256 digests


async def test_unknown_and_expired_refresh_tokens_rejected(api):
    acc = await api.account()
    t = await api.tokens(acc.username)
    assert (await api.client.post("/api/v1/auth/refresh", json={"refresh_token": "x" * 43})).status_code == 401
    await sql(api.app, "credentials", "UPDATE refresh_tokens SET expires_at = now() - interval '1 second' "
                                      "WHERE account_id = $1", acc.id, role="owner")
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": t["refresh_token"]})).status_code == 401


# --- logout ---
async def test_logout_revokes_access_and_refresh_tokens(api):
    acc = await api.account()
    t = await api.tokens(acc.username)
    other_session = await api.tokens(acc.username)
    r = await api.client.post("/api/v1/auth/logout", headers=bearer(t["access_token"]),
                              json={"refresh_token": t["refresh_token"]})
    assert r.status_code == 204
    assert (await api.client.get("/test/any-user", headers=bearer(t["access_token"]))).status_code == 401
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": t["refresh_token"]})).status_code == 401
    # logout closes only this session
    assert (await api.client.get("/test/any-user",
                                 headers=bearer(other_session["access_token"]))).status_code == 200


async def test_logout_cleans_expired_revocations(api):
    acc = await api.account()
    stale = uuid.uuid4()
    await sql(api.app, "credentials", "INSERT INTO revoked_access_tokens (jti, account_id, expires_at) "
                                      "VALUES ($1, $2, now() - interval '1 hour')", stale, acc.id)
    t = await api.tokens(acc.username)
    await api.client.post("/api/v1/auth/logout", headers=bearer(t["access_token"]))
    rows = await sql(api.app, "credentials", "SELECT 1 FROM revoked_access_tokens WHERE jti = $1", stale)
    assert rows == []


# --- password change ---
async def test_pending_password_change_restricts_the_account(api):
    acc = await api.account(must_change=True)
    t = await api.tokens(acc.username)
    assert t["must_change_password"] is True
    h = bearer(t["access_token"])
    r = await api.client.get("/test/doctor-only", headers=h)
    assert r.status_code == 403 and r.json() == {"detail": "Password change required"}
    assert (await api.client.get("/api/v1/auth/me", headers=h)).json()["must_change_password"] is True

    r = await api.client.post("/api/v1/auth/change-password", headers=h,
                              json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    new = r.json()
    assert (await api.client.get("/test/doctor-only", headers=bearer(new["access_token"]))).status_code == 200
    assert (await api.client.get("/api/v1/auth/me", headers=h)).status_code == 401     # old token revoked
    assert (await api.login(acc.username, PASSWORD)).status_code == 401
    assert (await api.login(acc.username, NEW_PASSWORD)).status_code == 200


async def test_password_change_closes_every_other_session(api):
    acc = await api.account()
    s1, s2 = await api.tokens(acc.username), await api.tokens(acc.username)
    r = await api.client.post("/api/v1/auth/change-password", headers=bearer(s1["access_token"]),
                              json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert r.status_code == 200
    assert (await api.client.get("/test/any-user", headers=bearer(s2["access_token"]))).status_code == 401
    assert (await api.client.post("/api/v1/auth/refresh",
                                  json={"refresh_token": s2["refresh_token"]})).status_code == 401


async def test_password_change_rejections(api):
    acc = await api.account()
    h = bearer((await api.tokens(acc.username))["access_token"])
    wrong = await api.client.post("/api/v1/auth/change-password", headers=h,
                                  json={"current_password": "not my password", "new_password": NEW_PASSWORD})
    assert wrong.status_code == 403
    weak = await api.client.post("/api/v1/auth/change-password", headers=h,
                                 json={"current_password": PASSWORD, "new_password": "short"})
    assert weak.status_code == 422
    same = await api.client.post("/api/v1/auth/change-password", headers=h,
                                 json={"current_password": PASSWORD, "new_password": PASSWORD})
    assert same.status_code == 422


# --- accounts ---
async def test_create_account_rules(api):
    acc = await api.account()
    sessions, pw = api.app.state.db.sessions["credentials"], api.app.state.passwords
    with pytest.raises(ConflictError):
        await create_account(sessions, pw, username=acc.username.upper(), display_name="X", role="doctor",
                             password=PASSWORD)
    for kwargs in ({"username": "a"}, {"role": "root"}, {"password": "short"}, {"display_name": " "}):
        args = {"username": f"u-{uuid.uuid4().hex[:8]}", "display_name": "X", "role": "doctor",
                "password": PASSWORD, **kwargs}
        with pytest.raises(InvalidInputError):
            await create_account(sessions, pw, **args)


# --- audit trail ---
async def test_authentication_events_are_audited_without_secrets(api):
    acc = await api.account()
    await api.client.post("/api/v1/auth/login", json={"username": acc.username, "password": "wrong password 1"},
                          headers={"X-Request-ID": "audit-fail-0001"})
    await api.client.post("/api/v1/auth/login", json={"username": acc.username, "password": PASSWORD},
                          headers={"X-Request-ID": "audit-ok-00001"})
    rows = await sql(api.app, "log", "SELECT request_id, actor_id, action, outcome, details::text AS details, "
                                     "client_ip::text AS ip FROM audit_events WHERE request_id = ANY($1) "
                                     "ORDER BY id", ["audit-fail-0001", "audit-ok-00001"])
    assert [(r["request_id"], r["action"], r["outcome"]) for r in rows] == [
        ("audit-fail-0001", "auth.login", "denied"), ("audit-ok-00001", "auth.login", "success")]
    assert all(r["actor_id"] == acc.id for r in rows) and rows[0]["ip"].startswith("127.0.0.1")
    text = " ".join(str(dict(r)) for r in rows)
    assert PASSWORD not in text and "wrong password" not in text


# --- maintenance ---
async def test_cleanup_tokens_script(api):
    import cleanup_tokens
    acc = await api.account()
    stale = uuid.uuid4()
    await sql(api.app, "credentials", "INSERT INTO revoked_access_tokens (jti, account_id, expires_at) "
                                      "VALUES ($1, $2, now() - interval '1 hour')", stale, acc.id)
    from app.config import Settings
    deleted = await cleanup_tokens.cleanup(Settings(), test=True)
    assert deleted["revoked_access_tokens"] >= 1
    assert set(deleted) == {"revoked_access_tokens", "refresh_tokens", "login_attempts"}


def test_jwt_secret_from_tests_is_not_the_configured_one():
    """Guard: tests never sign with the developer's real secret."""
    from app.config import Settings
    real = Settings().jwt_secret
    assert real is None or real.get_secret_value() != TEST_JWT_SECRET
