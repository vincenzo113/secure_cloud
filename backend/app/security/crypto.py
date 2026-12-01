"""Column-level encryption of the optional identifying data of a patient (AES-256-GCM).

Stored format: b"\x01" | len(kid) | kid | nonce (12 bytes) | ciphertext + tag.
- the key id allows a rotation: new data is encrypted with the active key, old data stays readable as long as
  its key is configured (scripts can re-encrypt with the active key);
- the patient id is used as associated data, so a ciphertext copied onto another patient row does not decrypt.
Keys come from the environment (PII_ENCRYPTION_KEYS="kid:base64-32-bytes,..."), never from the database.
"""

import base64
import json
import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings

FORMAT = 1
NONCE_BYTES = 12


class CryptoError(RuntimeError):
    pass


def decode_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise CryptoError("PII encryption keys must be base64") from exc
    if len(key) != 32:
        raise CryptoError("PII encryption keys must be 32 bytes (AES-256)")
    return key


class FieldCipher:
    def __init__(self, keys: dict[str, bytes], active_kid: str):
        if active_kid not in keys:
            raise CryptoError(f"active PII key {active_kid!r} is not configured")
        if any(not 1 <= len(k.encode()) <= 32 for k in keys):
            raise CryptoError("PII key ids must be 1-32 bytes")
        self._keys = {kid: AESGCM(key) for kid, key in keys.items()}
        self.active_kid = active_kid

    @classmethod
    def from_settings(cls, settings: Settings) -> "FieldCipher":
        if not settings.pii_encryption_keys or not settings.pii_active_key_id:
            raise CryptoError("PII_ENCRYPTION_KEYS and PII_ACTIVE_KEY_ID must be configured")
        return cls({kid: decode_key(v.get_secret_value()) for kid, v in settings.pii_encryption_keys.items()},
                   settings.pii_active_key_id)

    def encrypt(self, data: dict, record_id: uuid.UUID) -> bytes:
        kid = self.active_kid.encode()
        nonce = os.urandom(NONCE_BYTES)
        plaintext = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
        ct = self._keys[self.active_kid].encrypt(nonce, plaintext, record_id.bytes)
        return bytes([FORMAT, len(kid)]) + kid + nonce + ct

    def decrypt(self, blob: bytes, record_id: uuid.UUID) -> dict:
        blob = bytes(blob)
        if len(blob) < 2 or blob[0] != FORMAT:
            raise CryptoError("unknown ciphertext format")
        kid_end = 2 + blob[1]
        kid = blob[2:kid_end].decode()
        if kid not in self._keys:
            raise CryptoError(f"PII key {kid!r} is not configured")
        nonce, ct = blob[kid_end:kid_end + NONCE_BYTES], blob[kid_end + NONCE_BYTES:]
        try:
            return json.loads(self._keys[kid].decrypt(nonce, ct, record_id.bytes))
        except InvalidTag as exc:
            raise CryptoError("ciphertext does not authenticate (tampered, wrong key or wrong record)") from exc

    def key_id_of(self, blob: bytes) -> str:
        blob = bytes(blob)
        return blob[2:2 + blob[1]].decode()
