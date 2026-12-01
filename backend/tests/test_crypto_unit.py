"""Column encryption of the patients' identifying data."""

import base64
import os
import uuid

import pytest

from app.security.crypto import CryptoError, FieldCipher, decode_key
from tests.conftest import make_settings

K1, K2 = os.urandom(32), os.urandom(32)


def test_roundtrip_and_ciphertext_hides_plaintext():
    c = FieldCipher({"a": K1}, "a")
    rid = uuid.uuid4()
    blob = c.encrypt({"name": "Mario Rossi", "birth_date": "1950-03-01"}, rid)
    assert b"Mario" not in blob and b"1950" not in blob
    assert c.decrypt(blob, rid) == {"name": "Mario Rossi", "birth_date": "1950-03-01"}
    assert c.encrypt({"name": "x"}, rid) != c.encrypt({"name": "x"}, rid)       # random nonce


def test_ciphertext_bound_to_its_record():
    c = FieldCipher({"a": K1}, "a")
    blob = c.encrypt({"name": "x"}, uuid.uuid4())
    with pytest.raises(CryptoError):
        c.decrypt(blob, uuid.uuid4())


def test_tampered_ciphertext_rejected():
    c = FieldCipher({"a": K1}, "a")
    rid = uuid.uuid4()
    blob = bytearray(c.encrypt({"name": "x"}, rid))
    blob[-1] ^= 1
    with pytest.raises(CryptoError):
        c.decrypt(bytes(blob), rid)
    with pytest.raises(CryptoError):
        c.decrypt(b"\x09garbage", rid)


def test_key_rotation():
    rid = uuid.uuid4()
    old = FieldCipher({"a": K1}, "a").encrypt({"name": "x"}, rid)
    rotated = FieldCipher({"a": K1, "b": K2}, "b")
    assert rotated.decrypt(old, rid) == {"name": "x"}
    new = rotated.encrypt({"name": "x"}, rid)
    assert rotated.key_id_of(new) == "b" and rotated.key_id_of(old) == "a"
    with pytest.raises(CryptoError, match="not configured"):
        FieldCipher({"b": K2}, "b").decrypt(old, rid)


def test_key_configuration_errors():
    with pytest.raises(CryptoError):
        decode_key(base64.b64encode(b"short").decode())
    with pytest.raises(CryptoError):
        decode_key("not base64 !!")
    with pytest.raises(CryptoError):
        FieldCipher({"a": K1}, "b")
    with pytest.raises(CryptoError):
        FieldCipher.from_settings(make_settings(pii_encryption_keys={}, pii_active_key_id=None))
    assert FieldCipher.from_settings(make_settings()).active_kid == "t1"
