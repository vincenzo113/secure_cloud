"""Service settings, read only from environment variables (or a local .env file in development).

No secret has a default value: a missing secret is a start-up error, never a silent fallback.
"""

import socket
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Environment(str, Enum):
    development = "development"
    test = "test"
    production = "production"


class Settings(BaseSettings):
    # backend/.env, wherever the process is started from; real environment variables take precedence
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore",
                                      case_sensitive=False)

    # --- general ---
    app_env: Environment = Environment.production
    app_name: str = "secure-cloud-alzheimer"
    instance_id: str = Field(default_factory=socket.gethostname)
    log_level: str = "INFO"

    # --- HTTP surface ---
    docs_enabled: bool = False                    # /docs, /redoc and /openapi.json
    cors_origins: Annotated[list[str], NoDecode] = []   # comma-separated list of allowed origins
    max_body_bytes: int = Field(default=64 * 1024, gt=0)
    hsts_enabled: bool = False                    # enable when the service is reached over HTTPS only

    # --- databases: one PostgreSQL instance, three databases, one least-privilege user each ---
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    credentials_db_name: str = "credentials_db"
    patients_db_name: str = "patients_db"
    log_db_name: str = "log_db"
    cred_app_user: str = "cred_app"
    cred_app_password: SecretStr | None = None
    patients_app_user: str = "patients_app"
    patients_app_password: SecretStr | None = None
    log_app_user: str = "log_app"
    log_app_password: SecretStr | None = None
    retrain_job_user: str = "retrain_job"          # used only by the retraining job
    retrain_job_password: SecretStr | None = None
    migrator_user: str = "sc_migrator"             # used only by Alembic / maintenance scripts, never by the API
    migrator_password: SecretStr | None = None
    db_pool_size: int = Field(default=5, ge=1)     # per database, per worker process
    db_max_overflow: int = Field(default=5, ge=0)
    db_pool_timeout_s: float = Field(default=3.0, gt=0)      # wait for a free connection
    db_connect_timeout_s: float = Field(default=3.0, gt=0)
    db_statement_timeout_ms: int = Field(default=5000, gt=0)

    # --- ML model: active version = MODEL_VERSION, artifact MODEL_STORE_DIR/<version>/model.json ---
    model_store_dir: Path = BACKEND_DIR / "models"
    model_version: str | None = None               # required
    model_sha256: str | None = None                # required: expected SHA-256 of the artifact

    @field_validator("model_sha256")
    @classmethod
    def _hex_digest(cls, value):
        if value is not None and not (len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower())):
            raise ValueError("MODEL_SHA256 must be a 64-character hex SHA-256 digest")
        return value.lower() if value else value

    # --- column encryption of the patients' identifying data (AES-256-GCM) ---
    pii_encryption_keys: Annotated[dict[str, SecretStr], NoDecode] = {}   # "kid:base64-32-bytes,kid:..."
    pii_active_key_id: str | None = None

    @field_validator("pii_encryption_keys", mode="before")
    @classmethod
    def _parse_pii_keys(cls, value):
        if isinstance(value, str):
            pairs = [p.strip() for p in value.split(",") if p.strip()]
            if any(":" not in p for p in pairs):
                raise ValueError("PII_ENCRYPTION_KEYS must be a comma-separated list of kid:base64key")
            return dict(p.split(":", 1) for p in pairs)
        return value

    # --- retraining job (separate process: python -m app.jobs.retrain) ---
    model_training_dir: Path = BACKEND_DIR.parent / "model_training"   # pipeline reused, only read
    retrain_launcher: str = "subprocess"           # "subprocess": the API starts the job; "none": stays queued
    retrain_python: Path | None = None             # interpreter with requirements-retrain.txt (.venv-retrain)

    @field_validator("retrain_launcher")
    @classmethod
    def _launcher(cls, value):
        if value not in {"subprocess", "none"}:
            raise ValueError("RETRAIN_LAUNCHER must be 'subprocess' or 'none'")
        return value

    # --- model monitoring (confirmed diagnoses of the active model) ---
    monitor_window: int = Field(default=50, ge=5)              # last N confirmed cases ("rolling window")
    monitor_max_errors: int = Field(default=20, ge=1)          # errors in the window -> retraining recommended
    monitor_min_accuracy: float = Field(default=0.65, ge=0, le=1)   # window accuracy below -> recommended
    monitor_min_samples: int = Field(default=20, ge=1)         # no accuracy alarm with fewer confirmed cases
    metrics_default_hours: int = Field(default=24, ge=1, le=24 * 90)   # latency / error-rate period

    # --- pseudonymized export of the training data ---
    export_hmac_key: SecretStr | None = None       # >= 32 bytes; replaces the patient id with HMAC-SHA256

    @field_validator("export_hmac_key")
    @classmethod
    def _strong_hmac_key(cls, value):
        if value is not None and len(value.get_secret_value().encode()) < 32:
            raise ValueError("EXPORT_HMAC_KEY must be at least 32 bytes")
        return value

    # --- authentication ---
    jwt_secret: SecretStr | None = None            # HMAC key of the access tokens (>= 32 bytes), required
    jwt_key_id: str = "k1"                         # 'kid' header of the tokens signed with jwt_secret
    # previous keys still accepted for verification during a rotation: "kid:secret,kid:secret"
    jwt_previous_secrets: Annotated[dict[str, SecretStr], NoDecode] = {}
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "secure-cloud-alzheimer"
    jwt_audience: str = "secure-cloud-api"
    access_token_ttl_s: int = Field(default=15 * 60, ge=60, le=3600)
    refresh_token_ttl_s: int = Field(default=12 * 3600, ge=300)   # one working day
    login_max_failures: int = Field(default=5, ge=1)               # consecutive failures before the lock
    login_lockout_s: int = Field(default=15 * 60, ge=1)
    login_rate_limit_per_ip: int = Field(default=10, ge=1)         # attempts per window and per client IP
    login_rate_limit_per_username: int = Field(default=10, ge=1)   # attempts per window and per username
    login_rate_window_s: int = Field(default=60, ge=1)
    password_min_length: int = Field(default=12, ge=8)
    argon2_time_cost: int = Field(default=3, ge=1)                 # RFC 9106, second recommended option
    argon2_memory_kib: int = Field(default=64 * 1024, ge=8 * 1024)
    argon2_parallelism: int = Field(default=4, ge=1)

    @field_validator("jwt_previous_secrets", mode="before")
    @classmethod
    def _parse_previous_secrets(cls, value):
        if isinstance(value, str):
            pairs = [p.strip() for p in value.split(",") if p.strip()]
            if any(":" not in p for p in pairs):
                raise ValueError("JWT_PREVIOUS_SECRETS must be a comma-separated list of kid:secret")
            return dict(p.split(":", 1) for p in pairs)
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def _hmac_only(cls, value):
        if value not in {"HS256", "HS384", "HS512"}:
            raise ValueError("JWT_ALGORITHM must be HS256, HS384 or HS512")
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _strong_secret(cls, value):
        if value is not None and len(value.get_secret_value().encode()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 bytes")
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value):
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard(cls, value):
        if "*" in value:
            raise ValueError("CORS_ORIGINS must list explicit origins, '*' is not allowed")
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_level(cls, value):
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid LOG_LEVEL {value!r}")
        return value

    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.production


@lru_cache
def get_settings() -> Settings:
    return Settings()
