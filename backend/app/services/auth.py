"""Authentication: login, refresh-token rotation, logout, password change, access-token validation.

Every piece of state lives in credentials_db (attempt counters, locks, refresh tokens, revoked access tokens),
so any replica can serve any request and a revocation is effective on all replicas at once.
"""

import ipaddress
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import Settings
from app.db.engine import Databases
from app.db.models_credentials import Account, LoginAttempt, RefreshToken, RevokedAccessToken
from app.security.passwords import PasswordPolicyError, Passwords
from app.security.tokens import TokenCodec, TokenError, hash_refresh_token
from app.services.accounts import normalize_username
from app.services.audit import AuditLog
from app.services.context import RequestContext
from app.services.errors import AuthenticationError, InvalidInputError, InvalidTokenError, PermissionDeniedError, \
    RateLimitedError

REVOCATION_CLEANUP_BATCH = 100


@dataclass(frozen=True)
class Principal:
    """The authenticated caller, as verified against credentials_db for this request."""
    account_id: uuid.UUID
    role: str
    username: str
    display_name: str
    must_change_password: bool
    jti: uuid.UUID
    token_expires_at: int


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    access_expires_in: int
    refresh_token: str
    refresh_expires_in: int
    must_change_password: bool


def _now() -> datetime:
    return datetime.now(UTC)


def _ip_or_none(value: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


class AuthService:
    def __init__(self, settings: Settings, databases: Databases, passwords: Passwords, tokens: TokenCodec,
                 audit: AuditLog):
        self.s = settings
        self.sessions = databases.sessions["credentials"]
        self.passwords = passwords
        self.tokens = tokens
        self.audit = audit

    # --- login ---
    async def login(self, ctx: RequestContext, username: str, password: str) -> TokenPair:
        normalized = normalize_username(username)
        attempt_name = (normalized or username.strip().lower())[:64]
        client_ip = _ip_or_none(ctx.client_ip)

        if await self._rate_limited(client_ip, attempt_name):
            await self._record_attempt(client_ip, attempt_name, success=False)
            await self.audit.record(ctx, "auth.login", "rate_limited")
            raise RateLimitedError(retry_after_s=self.s.login_rate_window_s)

        account, locked = None, False
        if normalized is not None:
            async with self.sessions() as session:
                row = (await session.execute(
                    select(Account, func.coalesce(Account.locked_until > func.now(), False))
                    .where(Account.username == normalized))).one_or_none()
            if row is not None:
                account, locked = row

        # the password is always verified (dummy hash for unknown users): same cost for every failure cause
        valid = await self.passwords.verify(account.password_hash if account else None, password)

        if account is None or locked or not account.is_active or not valid:
            if account is not None and not locked and not valid:
                await self._register_failure(account.id)
            await self._record_attempt(client_ip, attempt_name, success=False)
            reason = ("unknown_user" if account is None else "locked" if locked
                      else "inactive" if not account.is_active else "wrong_password")
            await self.audit.record(ctx, "auth.login", "denied", actor_id=account.id if account else None,
                                    details={"reason": reason})
            raise AuthenticationError()

        async with self.sessions() as session, session.begin():
            values = {"failed_login_count": 0, "locked_until": None}
            if self.passwords.needs_rehash(account.password_hash):
                values["password_hash"] = await self.passwords.hash(password)
            await session.execute(update(Account).where(Account.id == account.id).values(**values))
            pair, _ = self._issue_pair(session, account, family_id=uuid.uuid4())
        await self._record_attempt(client_ip, attempt_name, success=True)
        await self.audit.record(ctx, "auth.login", "success", actor_id=account.id, actor_role=account.role)
        return pair

    async def _rate_limited(self, client_ip: str | None, username: str) -> bool:
        """Sliding window over login_attempts, per client IP and per username (shared by all replicas)."""
        window_start = _now() - timedelta(seconds=self.s.login_rate_window_s)
        by_user = func.count().filter(LoginAttempt.username == username)
        scope = [LoginAttempt.username == username]
        columns = [by_user]
        if client_ip:
            scope.append(LoginAttempt.client_ip == client_ip)
            columns.append(func.count().filter(LoginAttempt.client_ip == client_ip))
        async with self.sessions() as session:
            counts = (await session.execute(
                select(*columns).where(LoginAttempt.attempted_at > window_start, or_(*scope)))).one()
        if counts[0] >= self.s.login_rate_limit_per_username:
            return True
        return len(counts) > 1 and counts[1] >= self.s.login_rate_limit_per_ip

    async def _record_attempt(self, client_ip: str | None, username: str, success: bool) -> None:
        async with self.sessions() as session, session.begin():
            session.add(LoginAttempt(username=username, client_ip=client_ip, success=success))

    async def _register_failure(self, account_id: uuid.UUID) -> None:
        """Atomic increment (concurrent failures on several replicas are all counted). When the threshold is
        reached the account is locked and the counter restarts, so the next lock needs a full new series."""
        reached = Account.failed_login_count + 1 >= self.s.login_max_failures
        async with self.sessions() as session, session.begin():
            await session.execute(update(Account).where(Account.id == account_id).values(
                failed_login_count=case((reached, 0), else_=Account.failed_login_count + 1),
                locked_until=case((reached, _now() + timedelta(seconds=self.s.login_lockout_s)),
                                  else_=Account.locked_until)))

    # --- tokens ---
    def _issue_pair(self, session, account: Account, family_id: uuid.UUID) -> tuple[TokenPair, uuid.UUID]:
        access, _ = self.tokens.issue_access(account.id, account.role)
        refresh, digest = self.tokens.new_refresh_token()
        refresh_id = uuid.uuid4()
        session.add(RefreshToken(id=refresh_id, account_id=account.id, token_hash=digest, family_id=family_id,
                                 expires_at=_now() + timedelta(seconds=self.tokens.refresh_ttl)))
        pair = TokenPair(access_token=access, access_expires_in=self.tokens.access_ttl, refresh_token=refresh,
                         refresh_expires_in=self.tokens.refresh_ttl,
                         must_change_password=account.must_change_password)
        return pair, refresh_id

    async def refresh(self, ctx: RequestContext, refresh_token: str) -> TokenPair:
        """Rotation: the presented token is revoked and replaced. Presenting an already rotated token again
        (theft / replay) revokes the whole family, i.e. every token descending from the same login."""
        digest = hash_refresh_token(refresh_token)
        reason, pair, account_id = "unknown_token", None, None
        async with self.sessions() as session, session.begin():
            current = (await session.execute(
                select(RefreshToken).where(RefreshToken.token_hash == digest).with_for_update())).scalar_one_or_none()
            if current is not None:
                account_id = current.account_id
                account = await session.get(Account, current.account_id)
                if current.revoked_at is not None:
                    reason = "revoked"
                    if current.replaced_by is not None:
                        await self._revoke_family(session, current.family_id)
                        reason = "reuse_detected"
                elif current.expires_at <= _now():
                    reason = "expired"
                elif account is None or not account.is_active:
                    await self._revoke_family(session, current.family_id)
                    reason = "inactive"
                else:
                    pair, new_id = self._issue_pair(session, account, family_id=current.family_id)
                    current.revoked_at, current.replaced_by = _now(), new_id
        await self.audit.record(ctx, "auth.refresh", "success" if pair else "denied", actor_id=account_id,
                                details=None if pair else {"reason": reason})
        if pair is None:
            raise InvalidTokenError()
        return pair

    @staticmethod
    async def _revoke_family(session, family_id: uuid.UUID) -> None:
        await session.execute(update(RefreshToken)
                              .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
                              .values(revoked_at=func.now()))

    # --- access token validation (every authenticated request) ---
    async def authenticate(self, token: str) -> Principal:
        try:
            claims = self.tokens.decode_access(token)
        except TokenError as exc:
            raise InvalidTokenError() from exc
        revoked = select(RevokedAccessToken.jti).where(RevokedAccessToken.jti == claims.jti).exists()
        async with self.sessions() as session:
            row = (await session.execute(
                select(Account.role, Account.username, Account.display_name, Account.is_active,
                       Account.must_change_password, Account.password_changed_at, revoked)
                .where(Account.id == claims.account_id))).one_or_none()
        if row is None:
            raise InvalidTokenError()
        role, username, display_name, active, must_change, changed_at, is_revoked = row
        if (not active or is_revoked or role != claims.role
                or claims.issued_at < round(changed_at.timestamp(), 3)):   # issued before the last password change
            raise InvalidTokenError()
        return Principal(account_id=claims.account_id, role=role, username=username, display_name=display_name,
                         must_change_password=must_change, jti=claims.jti, token_expires_at=claims.expires_at)

    # --- logout ---
    async def logout(self, ctx: RequestContext, principal: Principal, refresh_token: str | None) -> None:
        async with self.sessions() as session, session.begin():
            await self._revoke_access(session, principal)
            if refresh_token:
                family = (await session.execute(
                    select(RefreshToken.family_id).where(RefreshToken.token_hash == hash_refresh_token(refresh_token),
                                                         RefreshToken.account_id == principal.account_id))
                ).scalar_one_or_none()
                if family is not None:
                    await self._revoke_family(session, family)
            # opportunistic cleanup of revocations that expired (those tokens are invalid anyway)
            expired = (select(RevokedAccessToken.jti).where(RevokedAccessToken.expires_at < func.now())
                       .limit(REVOCATION_CLEANUP_BATCH).scalar_subquery())
            await session.execute(delete(RevokedAccessToken).where(RevokedAccessToken.jti.in_(expired)))
        await self.audit.record(ctx, "auth.logout", "success", actor_id=principal.account_id,
                                actor_role=principal.role)

    @staticmethod
    async def _revoke_access(session, principal: Principal) -> None:
        await session.execute(
            pg_insert(RevokedAccessToken)
            .values(jti=principal.jti, account_id=principal.account_id,
                    expires_at=datetime.fromtimestamp(principal.token_expires_at, UTC))
            .on_conflict_do_nothing(index_elements=["jti"]))

    # --- password change ---
    async def change_password(self, ctx: RequestContext, principal: Principal, current: str, new: str) -> TokenPair:
        async with self.sessions() as session:
            account, locked = (await session.execute(
                select(Account, func.coalesce(Account.locked_until > func.now(), False))
                .where(Account.id == principal.account_id))).one()
        if locked or not await self.passwords.verify(account.password_hash, current):
            if not locked:
                await self._register_failure(account.id)   # a stolen token must not allow guessing the password
            await self.audit.record(ctx, "auth.change_password", "denied", actor_id=account.id,
                                    actor_role=account.role,
                                    details={"reason": "locked" if locked else "wrong_password"})
            raise PermissionDeniedError("Current password is incorrect")
        if new == current:
            raise InvalidInputError("The new password must be different from the current one")
        try:
            self.passwords.check_policy(new, account.username)
        except PasswordPolicyError as exc:
            raise InvalidInputError(str(exc)) from exc

        new_hash = await self.passwords.hash(new)
        async with self.sessions() as session, session.begin():
            # every token issued before this instant (all the other sessions) is rejected from now on
            await session.execute(update(Account).where(Account.id == account.id).values(
                password_hash=new_hash, password_changed_at=_now(), must_change_password=False,
                failed_login_count=0, locked_until=None))
            await session.execute(update(RefreshToken)
                                  .where(RefreshToken.account_id == account.id, RefreshToken.revoked_at.is_(None))
                                  .values(revoked_at=func.now()))
            await self._revoke_access(session, principal)
            account.must_change_password = False
            pair, _ = self._issue_pair(session, account, family_id=uuid.uuid4())
        await self.audit.record(ctx, "auth.change_password", "success", actor_id=account.id,
                                actor_role=account.role)
        return pair
