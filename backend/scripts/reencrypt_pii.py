"""Re-encrypt the patients' identifying data with the active PII key (second step of a key rotation).

    python scripts/reencrypt_pii.py            # report how many records use each key
    python scripts/reencrypt_pii.py --apply    # re-encrypt the records not using PII_ACTIVE_KEY_ID

Rotation (docs/RUNBOOK.md): add the new key to PII_ENCRYPTION_KEYS, set PII_ACTIVE_KEY_ID to it, restart the
service (new data uses it, old data stays readable), run this script with --apply, then remove the old key.
Runs with the API user of patients_db; decrypted values are never printed.
"""

import argparse
import asyncio
from collections import Counter

import _common  # noqa: F401  (import path)
from sqlalchemy import select, update

from app.config import Settings
from app.db.engine import Databases
from app.db.models_patients import Patient
from app.security.crypto import FieldCipher

BATCH = 500


async def run(settings: Settings, apply: bool) -> Counter:
    cipher = FieldCipher.from_settings(settings)
    databases = Databases.from_settings(settings)
    counts: Counter = Counter()
    try:
        async with databases.sessions["patients"]() as session:
            rows = (await session.execute(select(Patient.id, Patient.identity_enc)
                                          .where(Patient.identity_enc.is_not(None)))).all()
        stale = []
        for pid, blob in rows:
            kid = cipher.key_id_of(blob)
            counts[kid] += 1
            if kid != cipher.active_kid:
                stale.append((pid, blob))
        if apply:
            for i in range(0, len(stale), BATCH):
                async with databases.sessions["patients"]() as session, session.begin():
                    for pid, blob in stale[i:i + BATCH]:
                        data = cipher.decrypt(blob, pid)
                        await session.execute(update(Patient).where(Patient.id == pid, Patient.identity_enc == blob)
                                              .values(identity_enc=cipher.encrypt(data, pid)))
            counts["re-encrypted"] = len(stale)
    finally:
        await databases.dispose()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true")
    result = asyncio.run(run(Settings(), parser.parse_args().apply))
    for key, n in sorted(result.items()):
        print(f"{key}: {n}")
