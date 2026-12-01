"""credentials_db: accounts, roles, password hashes, refresh tokens, revoked access tokens, login attempts."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Identity, Index, Integer, \
    LargeBinary, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CredentialsBase, utc_now_column

ROLE_DOCTOR = "doctor"
ROLE_ADMIN = "admin"


class Account(CredentialsBase):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("role IN ('doctor', 'admin')", name="role"),
        CheckConstraint("username = lower(username) AND length(username) BETWEEN 3 AND 64", name="username"),
        CheckConstraint("failed_login_count >= 0", name="failed_login_count"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    failed_login_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime] = utc_now_column()
    created_at: Mapped[datetime] = utc_now_column()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class RefreshToken(CredentialsBase):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)       # SHA-256 of the opaque token
    family_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)            # rotation chain
    issued_at: Mapped[datetime] = utc_now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class RevokedAccessToken(CredentialsBase):
    __tablename__ = "revoked_access_tokens"

    jti: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)            # unique index used on every request
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)   # cleanup of expired rows


class LoginAttempt(CredentialsBase):
    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_client_ip_attempted_at", "client_ip", "attempted_at"),
        Index("ix_login_attempts_username_attempted_at", "username", "attempted_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    username: Mapped[str] = mapped_column(Text)
    client_ip: Mapped[str | None] = mapped_column(INET)
    attempted_at: Mapped[datetime] = utc_now_column()
    success: Mapped[bool] = mapped_column(Boolean)
