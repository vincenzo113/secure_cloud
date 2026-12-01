"""Copy a model.json into the model store, record it in the model registry and (optionally) make it active.

    python scripts/register_model.py --activate          # v1 from model_training/results/model.json

Steps: the artifact is validated with the same loader used by the service (structure, columns vs feature
schema); it is copied to MODEL_STORE_DIR/<version>/model.json (an existing different file is never
overwritten); a row with its SHA-256 and metrics is inserted in patients_db.model_versions; with --activate,
MODEL_VERSION and MODEL_SHA256 are written to backend/.env (the service picks them up at the next start).
model_training/ is only read.
"""

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
from pathlib import Path

import _common  # noqa: F401  (import path)
from sqlalchemy.dialects.postgresql import insert as pg_insert

from _common import BACKEND_DIR, update_env_file
from app.config import Settings
from app.db.engine import Databases
from app.db.models_patients import ModelVersion
from app.ml.features import feature_schema
from app.ml.model import ModelLoadError, artifact_path, load_model

DEFAULT_SOURCE = BACKEND_DIR.parent / "model_training" / "results" / "model.json"


async def register(settings: Settings, source: Path, status: str = "approved", activate: bool = False,
                   databases: Databases | None = None) -> tuple[str, str]:
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    version = json.loads(raw)["model_version"]
    load_model(source, digest, version).bind_schema(list(feature_schema().columns))   # validate first

    target = artifact_path(settings.model_store_dir, version)
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        raise ModelLoadError(f"{target} already exists with a different content: refusing to overwrite")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(source, target)

    own = databases is None
    databases = databases or Databases.from_settings(settings)
    try:
        async with databases.sessions["patients"]() as session, session.begin():
            existing = await session.get(ModelVersion, version)
            if existing is not None and existing.sha256 != digest:
                raise ModelLoadError(f"version {version} is already registered with another SHA-256")
            await session.execute(pg_insert(ModelVersion).values(
                version=version, artifact_path=str(target.relative_to(settings.model_store_dir).as_posix()),
                sha256=digest, status=status, metrics=json.loads(raw).get("metrics", {}))
                .on_conflict_do_nothing(index_elements=["version"]))
    finally:
        if own:
            await databases.dispose()

    if activate:
        update_env_file({"MODEL_VERSION": version, "MODEL_SHA256": digest})
    return version, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="model.json (default: %(default)s)")
    parser.add_argument("--activate", action="store_true", help="write MODEL_VERSION / MODEL_SHA256 to .env")
    a = parser.parse_args()
    try:
        v, h = asyncio.run(register(Settings(), a.source, activate=a.activate))
    except ModelLoadError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"model {v} registered, sha256 {h}" + (" - active in backend/.env (restart the service)" if a.activate
                                                    else ""))
