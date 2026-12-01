"""Milestone (b): schema, least-privilege users, append-only log_db, database readiness.

Runs against the *_test databases created by scripts/setup_db.py (schema recreated once per session).
"""

import uuid

import asyncpg
import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.base import CredentialsBase, LogBase, PatientsBase
from app.db.engine import DatabaseConfigError, Databases, build_url, db_name
from app.db.models_log import APPEND_ONLY_TABLES
from app.main import create_app

pytestmark = pytest.mark.usefixtures("migrated_db")

FEATURES = [0.5] * 450


async def connect(s, key: str, role: str) -> asyncpg.Connection:
    user = getattr(s, f"{role}_user")
    password = getattr(s, f"{role}_password").get_secret_value()
    return await asyncpg.connect(host=s.db_host, port=s.db_port, user=user, password=password,
                                 database=db_name(s, key), timeout=5)


async def assert_denied(conn, sql: str, *args, by_trigger: bool = False) -> None:
    """SQLSTATE 42501. Server messages may be localized, so only our own trigger text is matched: a denial by
    privileges must not come from the trigger (the GRANTs alone have to stop it)."""
    with pytest.raises(asyncpg.InsufficientPrivilegeError) as exc:
        await conn.execute(sql, *args)
    assert ("append-only" in str(exc.value)) == by_trigger, str(exc.value)


# --- schema ---
@pytest.mark.parametrize("key, metadata", [("credentials", CredentialsBase.metadata),
                                           ("patients", PatientsBase.metadata), ("log", LogBase.metadata)])
async def test_migrations_match_orm_models(db_settings, key, metadata):
    s = db_settings
    url = build_url(s, db_name(s, key), s.migrator_user, s.migrator_password.get_secret_value())
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            diff = await conn.run_sync(lambda c: compare_metadata(
                MigrationContext.configure(c, opts={"compare_type": True}), metadata))
    finally:
        await engine.dispose()
    assert diff == []


# --- log_db: append-only ---
async def test_log_app_can_insert_and_select(db_settings):
    conn = await connect(db_settings, "log", "log_app")
    try:
        await conn.execute("INSERT INTO audit_events (action, outcome, request_id) VALUES ('test.insert', 'success', $1)",
                           "req-db-test")
        assert await conn.fetchval("SELECT count(*) FROM audit_events WHERE request_id = 'req-db-test'") >= 1
    finally:
        await conn.close()


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
async def test_log_app_cannot_update_delete_or_truncate(db_settings, table):
    conn = await connect(db_settings, "log", "log_app")
    try:
        await assert_denied(conn, f"UPDATE {table} SET ts = now()")
        await assert_denied(conn, f"DELETE FROM {table}")
        await assert_denied(conn, f"TRUNCATE {table}")
    finally:
        await conn.close()


async def test_append_only_trigger_blocks_even_the_owner(db_settings):
    conn = await connect(db_settings, "log", "migrator")
    try:
        await conn.execute("INSERT INTO operational_events (level, event_type) VALUES ('INFO', 'test')")
        for sql in ("UPDATE operational_events SET level = 'X'", "DELETE FROM operational_events",
                    "TRUNCATE operational_events"):
            await assert_denied(conn, sql, by_trigger=True)
    finally:
        await conn.close()


# --- credentials_db ---
async def test_cred_app_privileges(db_settings):
    conn = await connect(db_settings, "credentials", "cred_app")
    account_id = uuid.uuid4()
    try:
        await conn.execute("INSERT INTO accounts (id, username, display_name, role, password_hash) "
                           "VALUES ($1, $2, 'Dr Test', 'doctor', 'x')", account_id, f"doc-{account_id.hex[:8]}")
        await conn.execute("UPDATE accounts SET is_active = false WHERE id = $1", account_id)
        await assert_denied(conn, "DELETE FROM accounts WHERE id = $1", account_id)
        await conn.execute("INSERT INTO login_attempts (username, success) VALUES ('x', false)")
        await conn.execute("DELETE FROM login_attempts WHERE attempted_at < now() - interval '1 day'")
        await conn.execute("INSERT INTO revoked_access_tokens (jti, account_id, expires_at) "
                           "VALUES ($1, $2, now() - interval '1 minute')", uuid.uuid4(), account_id)
        await conn.execute("DELETE FROM revoked_access_tokens WHERE expires_at < now()")
        await assert_denied(conn, "CREATE TABLE evil (id int)")
    finally:
        await conn.close()


async def test_accounts_constraints(db_settings):
    conn = await connect(db_settings, "credentials", "cred_app")
    try:
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("INSERT INTO accounts (id, username, display_name, role, password_hash) "
                               "VALUES ($1, 'root-user', 'R', 'superuser', 'x')", uuid.uuid4())
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("INSERT INTO accounts (id, username, display_name, role, password_hash) "
                               "VALUES ($1, 'MixedCase', 'R', 'doctor', 'x')", uuid.uuid4())
    finally:
        await conn.close()


# --- patients_db ---
async def _insert_patient_and_assessment(conn) -> tuple[uuid.UUID, uuid.UUID]:
    patient_id, assessment_id, doctor = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await conn.execute("INSERT INTO patients (id, owner_doctor_id) VALUES ($1, $2)", patient_id, doctor)
    await conn.execute(
        "INSERT INTO assessments (id, patient_id, created_by, features, predicted_class, prob_p, decision, "
        "confidence, model_version, inference_ms) VALUES ($1, $2, $3, $4, 'P', 0.7, 0.4, 0.7, 'v1', 1.0)",
        assessment_id, patient_id, doctor, FEATURES)
    return patient_id, assessment_id


async def test_patients_app_privileges_and_constraints(db_settings):
    conn = await connect(db_settings, "patients", "patients_app")
    try:
        patient_id, assessment_id = await _insert_patient_and_assessment(conn)
        await conn.execute("UPDATE assessments SET confirmed_class = 'H', confirmed_at = now() WHERE id = $1",
                           assessment_id)
        await assert_denied(conn, "DELETE FROM assessments WHERE id = $1", assessment_id)
        await assert_denied(conn, "DELETE FROM patients WHERE id = $1", patient_id)
        with pytest.raises(asyncpg.CheckViolationError):    # 449 features
            await conn.execute(
                "INSERT INTO assessments (id, patient_id, created_by, features, predicted_class, prob_p, decision, "
                "confidence, model_version, inference_ms) VALUES ($1, $2, $3, $4, 'P', 0.7, 0.4, 0.7, 'v1', 1.0)",
                uuid.uuid4(), patient_id, uuid.uuid4(), FEATURES[:-1])
        # a single pending migration request per patient
        insert = ("INSERT INTO migration_requests (id, patient_id, from_doctor_id, to_doctor_id) "
                  "VALUES ($1, $2, $3, $4)")
        await conn.execute(insert, uuid.uuid4(), patient_id, uuid.uuid4(), uuid.uuid4())
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(insert, uuid.uuid4(), patient_id, uuid.uuid4(), uuid.uuid4())
    finally:
        await conn.close()


async def test_single_active_retrain_job(db_settings):
    conn = await connect(db_settings, "patients", "patients_app")
    try:
        await conn.execute("UPDATE retrain_jobs SET status = 'failed' WHERE status IN ('queued', 'running')")
        await conn.execute("INSERT INTO retrain_jobs (id, requested_by) VALUES ($1, $2)", uuid.uuid4(), uuid.uuid4())
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute("INSERT INTO retrain_jobs (id, requested_by) VALUES ($1, $2)", uuid.uuid4(), uuid.uuid4())
        await conn.execute("UPDATE retrain_jobs SET status = 'failed' WHERE status = 'queued'")
    finally:
        await conn.close()


async def test_retrain_job_reads_few_columns_and_writes_only_registry(db_settings):
    api = await connect(db_settings, "patients", "patients_app")
    try:
        patient_id, assessment_id = await _insert_patient_and_assessment(api)
    finally:
        await api.close()

    job = await connect(db_settings, "patients", "retrain_job")
    try:
        rows = await job.fetch("SELECT id, features, feature_schema_version, confirmed_class FROM assessments")
        assert rows
        await assert_denied(job, "SELECT created_by FROM assessments")
        await assert_denied(job, "SELECT * FROM assessments")
        await assert_denied(job, "SELECT * FROM patients")
        await assert_denied(job, "SELECT * FROM migration_requests")
        await assert_denied(job, "UPDATE assessments SET confirmed_class = 'P' WHERE id = $1", assessment_id)
        await assert_denied(job, "INSERT INTO patients (id, owner_doctor_id) VALUES ($1, $1)", uuid.uuid4())
        version = f"vtest-{uuid.uuid4().hex[:6]}"
        await job.execute("INSERT INTO model_versions (version, artifact_path, sha256, status) "
                          "VALUES ($1, 'x/model.json', $2, 'candidate')", version, "a" * 64)
        await job.execute("UPDATE model_versions SET status = 'rejected' WHERE version = $1", version)
        await assert_denied(job, "DELETE FROM model_versions WHERE version = $1", version)
    finally:
        await job.close()


# --- database isolation: each API user reaches only its own database ---
@pytest.mark.parametrize("role, foreign", [("cred_app", "patients"), ("cred_app", "log"),
                                           ("patients_app", "credentials"), ("log_app", "patients"),
                                           ("retrain_job", "credentials"), ("retrain_job", "log")])
async def test_users_cannot_connect_to_other_databases(db_settings, role, foreign):
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await connect(db_settings, foreign, role)


# --- application wiring ---
async def _get(app, path):
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return await c.get(path)


async def test_readyz_checks_the_three_databases(db_settings):
    r = await _get(create_app(db_settings), "/readyz")
    assert r.status_code == 200
    assert r.json()["checks"] == {"model": "ok", "credentials_db": "ok", "patients_db": "ok", "log_db": "ok"}


async def test_readyz_fails_when_a_database_rejects_the_credentials(db_settings):
    bad = db_settings.model_copy(update={"log_app_password": SecretStr("wrong-password")})
    r = await _get(create_app(bad), "/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["log_db"] == "fail" and r.json()["checks"]["credentials_db"] == "ok"
    assert "password" not in r.text


async def test_startup_fails_without_database_password(db_settings):
    app = create_app(db_settings.model_copy(update={"cred_app_password": None}))
    with pytest.raises(DatabaseConfigError):
        async with app.router.lifespan_context(app):
            pass


def test_engines_use_app_users_never_the_owner(db_settings):
    dbs = Databases.from_settings(db_settings)
    users = {k: e.url.username for k, e in dbs.engines.items()}
    assert users == {"credentials": db_settings.cred_app_user, "patients": db_settings.patients_app_user,
                     "log": db_settings.log_app_user}
