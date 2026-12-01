"""Milestone (c): unit tests of password hashing and access / refresh tokens (no database)."""

import time
import uuid

import jwt
import pytest
from pydantic import ValidationError

from app.security.passwords import PasswordPolicyError, Passwords
from app.security.tokens import TokenCodec, TokenError, hash_refresh_token
from tests.conftest import TEST_JWT_SECRET, make_settings


@pytest.fixture(scope="module")
def passwords():
    return Passwords(make_settings())


@pytest.fixture(scope="module")
def codec():
    return TokenCodec(make_settings())


# --- passwords ---
async def test_argon2id_hash_and_verify(passwords):
    h = await passwords.hash("correct horse battery")
    assert h.startswith("$argon2id$")
    assert await passwords.verify(h, "correct horse battery")
    assert not await passwords.verify(h, "correct horse battery!")


async def test_verify_without_hash_is_false(passwords):
    assert not await passwords.verify(None, "anything")
    assert not await passwords.verify("not-a-hash", "anything")


def test_needs_rehash_when_parameters_change(passwords):
    stronger = Passwords(make_settings(argon2_time_cost=2))
    assert stronger.needs_rehash(passwords.hash_sync("some password 123"))


@pytest.mark.parametrize("pwd, username", [("short", None), ("x" * 129, None), ("dr.rossi-2026-secret", "dr.rossi"),
                                           ("aaaaaaaaaaaaaaaa", None)])
def test_password_policy(passwords, pwd, username):
    with pytest.raises(PasswordPolicyError):
        passwords.check_policy(pwd, username)


def test_password_policy_accepts_reasonable_password(passwords):
    passwords.check_policy("Tre gatti sul tetto 42", "dr.rossi")


# --- access tokens ---
def test_access_token_roundtrip(codec):
    account = uuid.uuid4()
    token, claims = codec.issue_access(account, "doctor")
    decoded = codec.decode_access(token)
    assert decoded == claims
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == {"sub", "role", "iat", "exp", "jti", "iss", "aud"}
    assert payload["exp"] - int(payload["iat"]) == 15 * 60 and isinstance(payload["exp"], int)
    assert jwt.get_unverified_header(token)["kid"] == "k1"


def test_expired_token_rejected(codec):
    token, _ = codec.issue_access(uuid.uuid4(), "doctor", now=time.time() - 3600)
    with pytest.raises(TokenError):
        codec.decode_access(token)


def test_tampered_token_rejected(codec):
    token, _ = codec.issue_access(uuid.uuid4(), "doctor")
    header, payload, signature = token.split(".")
    forged = jwt.encode({**jwt.decode(token, options={"verify_signature": False}), "role": "admin"}, "x" * 32,
                        algorithm="HS256", headers={"kid": "k1"}).split(".")[1]
    for bad in (f"{header}.{forged}.{signature}", f"{header}.{payload}.{signature[:-2]}AA", "garbage", ""):
        with pytest.raises(TokenError):
            codec.decode_access(bad)


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")   # the HS512 token is forged on purpose
def test_alg_none_and_foreign_algorithms_rejected(codec):
    claims = {"sub": str(uuid.uuid4()), "role": "admin", "iat": int(time.time()), "exp": int(time.time()) + 60,
              "jti": str(uuid.uuid4()), "iss": codec.issuer, "aud": codec.audience}
    unsigned = jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})
    hs512 = jwt.encode(claims, TEST_JWT_SECRET, algorithm="HS512", headers={"kid": "k1"})
    for token in (unsigned, hs512):
        with pytest.raises(TokenError):
            codec.decode_access(token)


def test_unknown_kid_wrong_audience_and_missing_claims_rejected(codec):
    base = {"sub": str(uuid.uuid4()), "role": "doctor", "iat": int(time.time()), "exp": int(time.time()) + 60,
            "jti": str(uuid.uuid4()), "iss": codec.issuer, "aud": codec.audience}
    cases = [
        jwt.encode(base, TEST_JWT_SECRET, algorithm="HS256", headers={"kid": "other"}),
        jwt.encode(base, TEST_JWT_SECRET, algorithm="HS256"),                                   # no kid
        jwt.encode({**base, "aud": "someone-else"}, TEST_JWT_SECRET, algorithm="HS256", headers={"kid": "k1"}),
        jwt.encode({k: v for k, v in base.items() if k != "jti"}, TEST_JWT_SECRET, algorithm="HS256",
                   headers={"kid": "k1"}),
        jwt.encode({**base, "sub": "not-a-uuid"}, TEST_JWT_SECRET, algorithm="HS256", headers={"kid": "k1"}),
    ]
    for token in cases:
        with pytest.raises(TokenError):
            codec.decode_access(token)


def test_key_rotation_previous_key_still_verifies():
    old = TokenCodec(make_settings())
    token, _ = old.issue_access(uuid.uuid4(), "doctor")
    rotated = TokenCodec(make_settings(jwt_secret="new-secret-new-secret-new-secret-0123", jwt_key_id="k2",
                                       jwt_previous_secrets=f"k1:{TEST_JWT_SECRET}"))
    assert rotated.decode_access(token).role == "doctor"
    new_token, _ = rotated.issue_access(uuid.uuid4(), "admin")
    assert jwt.get_unverified_header(new_token)["kid"] == "k2"
    with pytest.raises(TokenError):          # the old key alone does not know k2
        old.decode_access(new_token)
    retired = TokenCodec(make_settings(jwt_secret="new-secret-new-secret-new-secret-0123", jwt_key_id="k2"))
    with pytest.raises(TokenError):          # once the old key is removed, its tokens stop working
        retired.decode_access(token)


# --- refresh tokens ---
def test_refresh_tokens_are_random_and_stored_hashed(codec):
    t1, h1 = codec.new_refresh_token()
    t2, _ = codec.new_refresh_token()
    assert t1 != t2 and len(t1) >= 43
    assert h1 == hash_refresh_token(t1) and len(h1) == 32 and t1.encode() not in h1


# --- settings ---
def test_settings_validate_jwt_configuration():
    with pytest.raises(ValidationError):
        make_settings(jwt_secret="too-short")
    with pytest.raises(ValidationError):
        make_settings(jwt_algorithm="RS256")
    with pytest.raises(ValidationError):
        make_settings(jwt_previous_secrets="no-colon-here")
    s = make_settings(jwt_previous_secrets="k0:abc, k-1:def:ghi")
    assert {k: v.get_secret_value() for k, v in s.jwt_previous_secrets.items()} == {"k0": "abc", "k-1": "def:ghi"}


def test_codec_requires_secret():
    with pytest.raises(RuntimeError):
        TokenCodec(make_settings(jwt_secret=None))
