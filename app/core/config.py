"""12-Factor application settings loaded from environment variables."""

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration driven by environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Environment & instance identity
    app_name: str = "Secure Cloud Alzheimer Classifier API"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    instance_id: str = "api-local-1"
    host: str = "0.0.0.0"  # noqa: S104
    port: int = 8000

    # Three separated logical database URLs
    credentials_db_url: str = "sqlite:///./.data/credentials.db"
    patients_db_url: str = "sqlite:///./.data/patients.db"
    log_db_url: str = "sqlite:///./.data/log.db"

    # Connection pool settings (applied to non-SQLite engines)
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)
    db_pool_timeout: int = Field(default=30, ge=1)

    # JWT & HMAC secrets (must be provided via env in production)
    jwt_secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(32))
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=1)
    refresh_token_expire_minutes: int = Field(default=1440, ge=1)
    export_hmac_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(32))

    # Brute-force lockout policy
    lockout_max_attempts: int = Field(default=5, ge=1)
    lockout_minutes: int = Field(default=15, ge=1)

    # Initial admin seed credentials (from env)
    initial_admin_username: str | None = None
    initial_admin_display_name: str = "System Administrator"
    initial_admin_password: str | None = None

    # HTTP security
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    max_body_bytes: int = Field(default=1_048_576, ge=1024)

    # ML model, artifact storage & retraining
    model_storage_dir: Path = Path("./model")
    initial_model_path: Path = Path("./model/svm_alzheimer_v1.joblib")
    dataset_path: Path = Path("./dataset/data.csv")
    model_poll_seconds: int = Field(default=15, ge=1)
    mistake_threshold: float = Field(default=0.15, ge=0.0, le=1.0)
    mistake_window: int = Field(default=50, ge=1)

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        if self.app_env == "production":
            provided_fields = self.model_fields_set
            insecure_markers = ("dev-only", "replace-with", "changeme")
            for field_name in ("jwt_secret_key", "export_hmac_secret"):
                val = getattr(self, field_name)
                if (
                    field_name not in provided_fields
                    or len(val) < 32
                    or any(m in val.lower() for m in insecure_markers)
                ):
                    raise ValueError(
                        f"{field_name} must be explicitly set to a >=32-char secret in production"
                    )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
