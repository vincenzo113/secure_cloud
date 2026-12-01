"""Accounts: creation and username rules. Used by the admin area and by scripts/create_admin.py."""

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models_credentials import ROLE_ADMIN, ROLE_DOCTOR, Account
from app.security.passwords import PasswordPolicyError, Passwords
from app.services.errors import ConflictError, InvalidInputError

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
ROLES = (ROLE_DOCTOR, ROLE_ADMIN)


def normalize_username(username: str) -> str | None:
    """Lower-case, trimmed username, or None if it cannot be a valid username."""
    candidate = username.strip().lower()
    return candidate if USERNAME_RE.match(candidate) else None


async def create_account(sessions: async_sessionmaker, passwords: Passwords, *, username: str, display_name: str,
                         role: str, password: str, must_change_password: bool = True,
                         created_by: uuid.UUID | None = None) -> Account:
    normalized = normalize_username(username)
    if normalized is None:
        raise InvalidInputError("Username must be 3-64 characters: lowercase letters, digits, '.', '_', '-'")
    if role not in ROLES:
        raise InvalidInputError(f"Role must be one of {', '.join(ROLES)}")
    display_name = display_name.strip()
    if not 1 <= len(display_name) <= 128:
        raise InvalidInputError("Display name must be 1-128 characters")
    try:
        passwords.check_policy(password, normalized)
    except PasswordPolicyError as exc:
        raise InvalidInputError(str(exc)) from exc

    account = Account(id=uuid.uuid4(), username=normalized, display_name=display_name, role=role,
                      password_hash=await passwords.hash(password), must_change_password=must_change_password,
                      password_changed_at=datetime.now(UTC), created_by=created_by)
    try:
        async with sessions() as session, session.begin():
            session.add(account)
    except IntegrityError as exc:
        raise ConflictError("Username already in use") from exc
    return account
