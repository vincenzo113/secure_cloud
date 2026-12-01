"""Administrator area: doctor accounts.

The API manages doctor accounts only (administrators are created with scripts/create_admin.py). No physical
deletion: an account is deactivated, which also closes all its sessions. A password reset generates a
temporary password, returned once, that must be changed at the first login; all sessions are closed.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from app.db.engine import Databases
from app.db.models_credentials import ROLE_DOCTOR, Account, RefreshToken
from app.security.passwords import PasswordPolicyError, Passwords
from app.services.accounts import create_account
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext
from app.services.errors import NotFoundError


@dataclass(frozen=True)
class AccountView:
    id: uuid.UUID
    username: str
    display_name: str
    role: str
    is_active: bool
    must_change_password: bool
    locked: bool
    created_at: datetime


@dataclass(frozen=True)
class AccountWithPassword:
    account: AccountView
    temporary_password: str


class AdminAccountService:
    def __init__(self, databases: Databases, passwords: Passwords, audit: AuditLog):
        self.sessions = databases.sessions["credentials"]
        self.passwords = passwords
        self.audit = audit

    def _temporary_password(self, username: str) -> str:
        while True:
            candidate = secrets.token_urlsafe(15)       # 20 characters, ~120 bits
            try:
                self.passwords.check_policy(candidate, username)
                return candidate
            except PasswordPolicyError:
                continue

    @staticmethod
    def _view(a: Account, locked: bool) -> AccountView:
        return AccountView(id=a.id, username=a.username, display_name=a.display_name, role=a.role,
                           is_active=a.is_active, must_change_password=a.must_change_password, locked=bool(locked),
                           created_at=a.created_at)

    def _doctors(self):
        return select(Account, func.coalesce(Account.locked_until > func.now(), False)).where(
            Account.role == ROLE_DOCTOR)

    async def list_doctors(self, ctx: RequestContext, p: Principal) -> list[AccountView]:
        async with self.sessions() as session:
            rows = (await session.execute(self._doctors().order_by(Account.created_at))).all()
        await self.audit.record(ctx, "admin.account.list", "success", actor_id=p.account_id, actor_role=p.role,
                                details={"returned": len(rows)})
        return [self._view(a, locked) for a, locked in rows]

    async def _get(self, account_id: uuid.UUID) -> AccountView:
        async with self.sessions() as session:
            row = (await session.execute(self._doctors().where(Account.id == account_id))).one_or_none()
        if row is None:
            raise NotFoundError("Doctor account not found")
        return self._view(*row)

    async def create_doctor(self, ctx: RequestContext, p: Principal, username: str,
                            display_name: str) -> AccountWithPassword:
        password = self._temporary_password(username)
        account = await create_account(self.sessions, self.passwords, username=username, display_name=display_name,
                                       role=ROLE_DOCTOR, password=password, must_change_password=True,
                                       created_by=p.account_id)
        await self.audit.record(ctx, "admin.account.create", "success", actor_id=p.account_id, actor_role=p.role,
                                resource_type="account", resource_id=account.id, details={"role": ROLE_DOCTOR})
        return AccountWithPassword(await self._get(account.id), password)

    async def _revoke_sessions(self, session, account_id: uuid.UUID) -> None:
        await session.execute(update(RefreshToken)
                              .where(RefreshToken.account_id == account_id, RefreshToken.revoked_at.is_(None))
                              .values(revoked_at=func.now()))

    async def set_active(self, ctx: RequestContext, p: Principal, account_id: uuid.UUID,
                         active: bool) -> AccountView:
        async with self.sessions() as session, session.begin():
            result = await session.execute(update(Account).where(Account.id == account_id,
                                                                 Account.role == ROLE_DOCTOR)
                                           .values(is_active=active))
            if result.rowcount and not active:
                await self._revoke_sessions(session, account_id)   # access tokens fail on the is_active check
        action = "admin.account.reactivate" if active else "admin.account.deactivate"
        outcome = "success" if result.rowcount else "not_found"
        await self.audit.record(ctx, action, outcome, actor_id=p.account_id, actor_role=p.role,
                                resource_type="account", resource_id=account_id)
        if not result.rowcount:
            raise NotFoundError("Doctor account not found")
        return await self._get(account_id)

    async def reset_password(self, ctx: RequestContext, p: Principal, account_id: uuid.UUID) -> AccountWithPassword:
        current = await self._get(account_id)
        password = self._temporary_password(current.username)
        new_hash = await self.passwords.hash(password)
        async with self.sessions() as session, session.begin():
            await session.execute(update(Account).where(Account.id == account_id, Account.role == ROLE_DOCTOR)
                                  .values(password_hash=new_hash, must_change_password=True,
                                          password_changed_at=datetime.now(UTC), failed_login_count=0,
                                          locked_until=None))
            await self._revoke_sessions(session, account_id)
        await self.audit.record(ctx, "admin.account.reset_password", "success", actor_id=p.account_id,
                                actor_role=p.role, resource_type="account", resource_id=account_id)
        return AccountWithPassword(await self._get(account_id), password)
