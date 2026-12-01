"""Password hashing with Argon2id and the password policy.

Hashing is CPU-bound (tens of milliseconds by design): callers run it in a worker thread so that the event
loop keeps serving other requests.
"""

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from starlette.concurrency import run_in_threadpool

from app.config import Settings

MAX_PASSWORD_LENGTH = 128


class PasswordPolicyError(ValueError):
    pass


class Passwords:
    def __init__(self, settings: Settings):
        self.min_length = settings.password_min_length
        self._hasher = PasswordHasher(time_cost=settings.argon2_time_cost, memory_cost=settings.argon2_memory_kib,
                                      parallelism=settings.argon2_parallelism, type=Type.ID)
        # verified when the username does not exist, so that both cases cost the same time
        self._dummy_hash = self._hasher.hash("dummy-password-for-timing-equalization")

    def hash_sync(self, password: str) -> str:
        return self._hasher.hash(password)

    async def hash(self, password: str) -> str:
        return await run_in_threadpool(self._hasher.hash, password)

    def _verify(self, password_hash: str | None, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash or self._dummy_hash, password) and password_hash is not None
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    async def verify(self, password_hash: str | None, password: str) -> bool:
        """True if the password matches. With password_hash=None a dummy hash is checked and False returned."""
        return await run_in_threadpool(self._verify, password_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)

    def check_policy(self, password: str, username: str | None = None) -> None:
        if len(password) < self.min_length:
            raise PasswordPolicyError(f"Password must be at least {self.min_length} characters long")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise PasswordPolicyError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters long")
        if username and username.lower() in password.lower():
            raise PasswordPolicyError("Password must not contain the username")
        if len(set(password)) < 5:
            raise PasswordPolicyError("Password is too repetitive")
