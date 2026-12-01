"""Access tokens (JWT, short-lived) and refresh tokens (opaque, stored hashed, rotated at every use).

Access token claims: sub (account id), role, iat, exp, jti, plus iss / aud. Signed with an HMAC key from the
environment; the 'kid' header selects the key, so a previous key can still be accepted during a rotation.
Only the configured algorithm is accepted ('none' and asymmetric algorithms are rejected).
"""

import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt

from app.config import Settings

REFRESH_TOKEN_BYTES = 32


class TokenError(Exception):
    """The access token is missing, malformed, expired, tampered with or signed with an unknown key."""


@dataclass(frozen=True)
class AccessClaims:
    account_id: uuid.UUID
    role: str
    jti: uuid.UUID
    issued_at: float      # millisecond precision: compared with the last password change / reset
    expires_at: int


class TokenCodec:
    def __init__(self, settings: Settings):
        if settings.jwt_secret is None:
            raise RuntimeError("JWT_SECRET is not configured")
        self.algorithm = settings.jwt_algorithm
        self.kid = settings.jwt_key_id
        self.issuer = settings.jwt_issuer
        self.audience = settings.jwt_audience
        self.access_ttl = settings.access_token_ttl_s
        self.refresh_ttl = settings.refresh_token_ttl_s
        self._keys = {kid: s.get_secret_value() for kid, s in settings.jwt_previous_secrets.items()}
        self._keys[self.kid] = settings.jwt_secret.get_secret_value()

    # --- access tokens ---
    def issue_access(self, account_id: uuid.UUID, role: str, now: float | None = None) -> tuple[str, AccessClaims]:
        # NumericDate may be non-integer (RFC 7519): milliseconds, so that a token issued in the same second
        # but before a password reset is still recognized as older than the reset
        iat = round(now if now is not None else time.time(), 3)
        claims = AccessClaims(account_id=account_id, role=role, jti=uuid.uuid4(), issued_at=iat,
                              expires_at=int(iat) + self.access_ttl)
        payload = {"sub": str(account_id), "role": role, "iat": iat, "exp": claims.expires_at,
                   "jti": str(claims.jti), "iss": self.issuer, "aud": self.audience}
        token = jwt.encode(payload, self._keys[self.kid], algorithm=self.algorithm, headers={"kid": self.kid})
        return token, claims

    def decode_access(self, token: str) -> AccessClaims:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key = self._keys.get(kid) if isinstance(kid, str) else None
            if key is None:
                raise TokenError("unknown key id")
            payload = jwt.decode(token, key, algorithms=[self.algorithm], audience=self.audience,
                                 issuer=self.issuer, leeway=5,
                                 options={"require": ["sub", "role", "iat", "exp", "jti", "iss", "aud"]})
            return AccessClaims(account_id=uuid.UUID(payload["sub"]), role=str(payload["role"]),
                                jti=uuid.UUID(payload["jti"]), issued_at=float(payload["iat"]),
                                expires_at=int(payload["exp"]))
        except TokenError:
            raise
        except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as exc:
            raise TokenError(type(exc).__name__) from exc

    # --- refresh tokens ---
    @staticmethod
    def new_refresh_token() -> tuple[str, bytes]:
        """(token for the client, SHA-256 digest for the database). The token itself is never stored."""
        token = secrets.token_urlsafe(REFRESH_TOKEN_BYTES)
        return token, hash_refresh_token(token)


def hash_refresh_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
