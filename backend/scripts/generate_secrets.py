"""Generate the application secrets missing from backend/.env (existing values are never overwritten).

    python scripts/generate_secrets.py

Values are random, written only to backend/.env (not versioned) and never printed. For a key rotation see
docs/RUNBOOK.md: the old value is moved to the *_PREVIOUS_* variable before generating a new one.
"""

import base64
import secrets

import _common  # noqa: F401  (import path)

from _common import read_env_file, update_env_file

GENERATORS = {
    "JWT_SECRET": lambda: secrets.token_urlsafe(48),
    "PII_ENCRYPTION_KEYS": lambda: "p1:" + base64.b64encode(secrets.token_bytes(32)).decode(),
    "PII_ACTIVE_KEY_ID": lambda: "p1",
    "EXPORT_HMAC_KEY": lambda: secrets.token_urlsafe(48),
}


def main() -> None:
    env = read_env_file()
    missing = {key: gen() for key, gen in GENERATORS.items() if not env.get(key)}
    if missing:
        update_env_file(missing)
    for key in GENERATORS:
        print(f"{key}: {'generated' if key in missing else 'already present, kept'}")


if __name__ == "__main__":
    main()
