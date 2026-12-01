"""Create an administrator account (the first one, or a new one when there is none left).

    python scripts/create_admin.py --username admin --display-name "System administrator"

The password is asked twice on the terminal (never passed on the command line, which would end up in the
shell history). With --temporary a random temporary password is generated and printed once; the account must
then change it at the first login. Doctors are created by an administrator through the API.
"""

import argparse
import asyncio
import getpass
import secrets
import sys

import _common  # noqa: F401  (import path)

from app.config import Settings
from app.db.engine import Databases
from app.db.models_credentials import ROLE_ADMIN
from app.security.passwords import Passwords
from app.services.accounts import create_account
from app.services.audit import AuditLog
from app.services.context import RequestContext
from app.services.errors import ServiceError


async def main(args) -> int:
    settings = Settings()
    passwords = Passwords(settings)
    if args.temporary:
        password, must_change = secrets.token_urlsafe(18), True
    else:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat password: "):
            print("Passwords do not match", file=sys.stderr)
            return 1
        must_change = False

    databases = Databases.from_settings(settings)
    try:
        account = await create_account(databases.sessions["credentials"], passwords, username=args.username,
                                       display_name=args.display_name, role=ROLE_ADMIN, password=password,
                                       must_change_password=must_change)
        await AuditLog(databases.sessions["log"]).record(
            RequestContext(request_id="script:create_admin"), "admin.account.create", "success",
            resource_type="account", resource_id=account.id, details={"role": ROLE_ADMIN, "via": "script"})
    except ServiceError as exc:
        print(f"Error: {exc.detail}", file=sys.stderr)
        return 1
    finally:
        await databases.dispose()

    print(f"Administrator '{account.username}' created (id {account.id}).")
    if args.temporary:
        print(f"Temporary password (shown only now, to be changed at the first login): {password}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--username", required=True)
    parser.add_argument("--display-name", required=True)
    parser.add_argument("--temporary", action="store_true", help="generate a temporary password")
    sys.exit(asyncio.run(main(parser.parse_args())))
