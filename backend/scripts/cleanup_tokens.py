"""Purge expired authentication data from credentials_db (meant to be scheduled, e.g. once a night).

    python scripts/cleanup_tokens.py [--test]

Deletes: access-token revocations past their expiry (the tokens are invalid anyway), refresh tokens expired
for more than a day, login attempts older than the retention. Runs as the owner user (MIGRATOR_USER): the API
user has no DELETE on refresh_tokens. Nothing is deleted from log_db (append-only).
"""

import argparse
import asyncio

import _common  # noqa: F401  (import path)
from sqlalchemy import text

from app.config import Settings
from app.db.engine import build_url, db_name, make_engine

STATEMENTS = {
    "revoked_access_tokens": "DELETE FROM revoked_access_tokens WHERE expires_at < now()",
    "refresh_tokens": "DELETE FROM refresh_tokens WHERE expires_at < now() - interval '1 day'",
    "login_attempts": "DELETE FROM login_attempts WHERE attempted_at < now() - make_interval(days => :days)",
}


async def cleanup(settings: Settings, test: bool = False, retention_days: int = 30) -> dict[str, int]:
    if settings.migrator_password is None:
        raise SystemExit("MIGRATOR_PASSWORD is not configured")
    database = db_name(settings, "credentials") + ("_test" if test else "")
    url = build_url(settings, database, settings.migrator_user, settings.migrator_password.get_secret_value())
    engine = make_engine(settings, url, "cleanup_tokens")
    deleted = {}
    try:
        async with engine.begin() as conn:
            for table, sql in STATEMENTS.items():
                result = await conn.execute(text(sql), {"days": retention_days} if ":days" in sql else {})
                deleted[table] = result.rowcount
    finally:
        await engine.dispose()
    return deleted


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="operate on the *_test database")
    parser.add_argument("--retention-days", type=int, default=30, help="login attempts kept (default: 30)")
    a = parser.parse_args()
    for table, n in asyncio.run(cleanup(Settings(), a.test, a.retention_days)).items():
        print(f"{table}: {n} rows deleted")
