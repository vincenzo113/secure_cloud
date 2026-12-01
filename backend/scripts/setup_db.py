"""Create the databases, the users and the database-level privileges on a local PostgreSQL instance.

Run once (it is idempotent: running it again keeps the databases and re-applies users and privileges):

    python scripts/setup_db.py            # asks for the password of the 'postgres' superuser

The superuser password is used only for this run and is never stored. The passwords of the five users are
generated randomly (or reused, if already present in backend/.env) and written to backend/.env, which is
excluded from version control. Table-level privileges are granted by the migrations (scripts/migrate.py).

Users (none of them is superuser, none can create databases or roles):
  sc_migrator   owner of the three databases, used only by migrations and maintenance scripts
  cred_app      API user of credentials_db
  patients_app  API user of patients_db
  log_app       API user of log_db
  retrain_job   retraining job: reads few columns of patients_db, writes only the model registry
"""

import argparse
import asyncio
import getpass
import os
import secrets

import _common  # noqa: F401  (import path)
import asyncpg

from _common import read_env_file, update_env_file
from app.config import Settings
from app.db.roles import quote_ident, quote_literal, role_names

APP_CONNECTION_LIMIT = 100


def _password_keys(roles) -> dict[str, str]:
    return {roles.migrator: "MIGRATOR_PASSWORD", roles.cred_app: "CRED_APP_PASSWORD",
            roles.patients_app: "PATIENTS_APP_PASSWORD", roles.log_app: "LOG_APP_PASSWORD",
            roles.retrain_job: "RETRAIN_JOB_PASSWORD"}


async def _ensure_role(conn, name: str, password: str, connection_limit: int) -> None:
    options = (f"LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "
               f"CONNECTION LIMIT {connection_limit} PASSWORD {quote_literal(password)}")
    exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", name)
    await conn.execute(f"{'ALTER' if exists else 'CREATE'} ROLE {quote_ident(name)} WITH {options}")
    print(f"  role {name}: {'updated' if exists else 'created'}")


async def _ensure_database(conn, name: str, owner: str, connect_roles: list[str]) -> None:
    exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
    if not exists:
        await conn.execute(f"CREATE DATABASE {quote_ident(name)} OWNER {quote_ident(owner)} "
                           f"ENCODING 'UTF8' TEMPLATE template0")
    else:
        await conn.execute(f"ALTER DATABASE {quote_ident(name)} OWNER TO {quote_ident(owner)}")
    await conn.execute(f"REVOKE ALL ON DATABASE {quote_ident(name)} FROM PUBLIC")
    for role in [owner, *connect_roles]:
        await conn.execute(f"GRANT CONNECT ON DATABASE {quote_ident(name)} TO {quote_ident(role)}")
    print(f"  database {name}: {'kept' if exists else 'created'} (connect: {', '.join([owner, *connect_roles])})")


async def _restrict_public_schema(dsn_kwargs: dict, database: str, owner: str, usage_roles: list[str]) -> None:
    conn = await asyncpg.connect(database=database, **dsn_kwargs)
    try:
        await conn.execute(f"ALTER SCHEMA public OWNER TO {quote_ident(owner)}")
        await conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        for role in usage_roles:
            await conn.execute(f"GRANT USAGE ON SCHEMA public TO {quote_ident(role)}")
    finally:
        await conn.close()


async def main(args) -> None:
    settings = Settings()
    roles = role_names(settings)
    env = read_env_file()
    keys = _password_keys(roles)
    passwords = {role: env.get(key) or secrets.token_urlsafe(32) for role, key in keys.items()}

    su_password = os.environ.get("PGPASSWORD") or getpass.getpass(
        f"Password of the PostgreSQL superuser '{args.superuser}' on {settings.db_host}:{settings.db_port}: ")
    dsn = {"host": settings.db_host, "port": settings.db_port, "user": args.superuser, "password": su_password,
           "timeout": 5}

    databases = {  # database -> roles allowed to connect (besides the owner)
        settings.credentials_db_name: [roles.cred_app],
        settings.patients_db_name: [roles.patients_app, roles.retrain_job],
        settings.log_db_name: [roles.log_app],
    }
    if not args.no_test:
        databases.update({f"{name}_test": r for name, r in list(databases.items())})

    conn = await asyncpg.connect(database="postgres", **dsn)
    try:
        print("Roles:")
        await _ensure_role(conn, roles.migrator, passwords[roles.migrator], 10)
        for role in (roles.cred_app, roles.patients_app, roles.log_app, roles.retrain_job):
            await _ensure_role(conn, role, passwords[role], APP_CONNECTION_LIMIT)
        print("Databases:")
        for name, connect_roles in databases.items():
            await _ensure_database(conn, name, roles.migrator, connect_roles)
    finally:
        await conn.close()

    for name, connect_roles in databases.items():
        await _restrict_public_schema(dsn, name, roles.migrator, connect_roles)

    update_env_file({keys[role]: pwd for role, pwd in passwords.items()})
    print("Passwords of the five users written to backend/.env (not versioned).")
    print("Next step: python scripts/migrate.py upgrade && python scripts/migrate.py --test upgrade")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--superuser", default="postgres", help="PostgreSQL superuser (default: %(default)s)")
    parser.add_argument("--no-test", action="store_true", help="do not create the *_test databases")
    asyncio.run(main(parser.parse_args()))
