import atexit
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR / "scripts"))   # scripts/migrate.py is reused by the database fixtures


TEST_JWT_SECRET = "test-only-jwt-secret-0123456789-abcdefghijklmnop"
TEST_PII_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="       # bytes 0..31, tests only
PII_SETTINGS = {"pii_encryption_keys": f"t1:{TEST_PII_KEY}", "pii_active_key_id": "t1",
                "export_hmac_key": "test-only-export-hmac-key-0123456789abcdef"}

# model store of the tests: a temporary copy of model_training/results/model.json as v1 (never the real store)
REFERENCE_DIR = BACKEND_DIR.parent / "model_training" / "results"
REFERENCE_MODEL = REFERENCE_DIR / "model.json"
TEST_MODEL_STORE = Path(tempfile.mkdtemp(prefix="sc-test-models-"))
atexit.register(shutil.rmtree, TEST_MODEL_STORE, True)
(TEST_MODEL_STORE / "v1").mkdir()
shutil.copyfile(REFERENCE_MODEL, TEST_MODEL_STORE / "v1" / "model.json")
TEST_MODEL_SHA256 = hashlib.sha256(REFERENCE_MODEL.read_bytes()).hexdigest()
MODEL_SETTINGS = {"model_store_dir": TEST_MODEL_STORE, "model_version": "v1", "model_sha256": TEST_MODEL_SHA256}
# cheap Argon2 parameters: the tests run many hashes; production values are the defaults in Settings
FAST_HASH = {"argon2_time_cost": 1, "argon2_memory_kib": 8 * 1024, "argon2_parallelism": 1}


def make_settings(**overrides) -> Settings:
    """Settings for tests of the HTTP layer: never read the developer's .env file."""
    values = {"app_env": "test", "log_level": "INFO", "instance_id": "test-instance",
              "jwt_secret": TEST_JWT_SECRET, **FAST_HASH, **MODEL_SETTINGS, **PII_SETTINGS, **overrides}
    return Settings(_env_file=None, **values)


def make_db_settings(**overrides) -> Settings:
    """Settings for database tests: credentials from backend/.env, but always the *_test databases."""
    base = Settings()
    values = {"app_env": "test", "log_level": "INFO", "instance_id": "test-instance",
              "jwt_secret": TEST_JWT_SECRET, **FAST_HASH, **MODEL_SETTINGS, **PII_SETTINGS,
              "credentials_db_name": base.credentials_db_name.removesuffix("_test") + "_test",
              "patients_db_name": base.patients_db_name.removesuffix("_test") + "_test",
              "log_db_name": base.log_db_name.removesuffix("_test") + "_test", **overrides}
    return Settings(**values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings):
    return create_app(settings, connect_databases=False)


@pytest.fixture
async def client(app):
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            yield c


# --- databases ---
@pytest.fixture(scope="session")
def db_settings() -> Settings:
    s = make_db_settings()
    missing = [n for n in ("migrator_password", "cred_app_password", "patients_app_password", "log_app_password",
                           "retrain_job_password") if getattr(s, n) is None]
    if missing:
        pytest.skip(f"database tests need backend/.env from scripts/setup_db.py (missing: {', '.join(missing)})")
    return s


@pytest.fixture(scope="session")
def migrated_db(db_settings) -> Settings:
    """Fresh schema in the *_test databases: every table dropped and recreated once per test session."""
    import migrate
    base = Settings()   # migrate.run appends '_test' to the configured names
    migrate.run("downgrade", "base", test=True, settings=base)
    migrate.run("upgrade", "head", test=True, settings=base)
    return db_settings
