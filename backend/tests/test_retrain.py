"""Milestone (g): retraining job (real separate process, real model_training pipeline) and model registry.

The job runs with backend/.venv-retrain (requirements-retrain.txt) against the *_test databases and a
temporary model store. Skipped if that interpreter is not installed.
"""

import asyncio
import csv
import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.conftest import BACKEND_DIR, REFERENCE_DIR, REFERENCE_MODEL, TEST_MODEL_SHA256, make_db_settings
from tests.test_auth import _api, sql
from tests.test_doctor import login_as

RETRAIN_PYTHON = BACKEND_DIR / ".venv-retrain" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
pytestmark = [pytest.mark.usefixtures("migrated_db"),
              pytest.mark.skipif(not RETRAIN_PYTHON.exists(), reason="backend/.venv-retrain not installed")]


def tree_hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    path = tmp_path_factory.mktemp("model-store")
    (path / "v1").mkdir()
    shutil.copyfile(REFERENCE_MODEL, path / "v1" / "model.json")
    return path


@pytest.fixture(scope="module")
def results_before():
    """model_training/results/ must be byte-identical after every retraining of this module."""
    before = tree_hashes(REFERENCE_DIR)
    yield before
    assert tree_hashes(REFERENCE_DIR) == before, "the retraining job modified model_training/results/"


def job_env(store: Path, **extra) -> dict:
    s = make_db_settings()
    env = {**os.environ, "CREDENTIALS_DB_NAME": s.credentials_db_name, "PATIENTS_DB_NAME": s.patients_db_name,
           "LOG_DB_NAME": s.log_db_name, "MODEL_STORE_DIR": str(store), "MODEL_VERSION": "v1",
           "MODEL_SHA256": TEST_MODEL_SHA256, "LOG_LEVEL": "WARNING", **extra}
    return env


def run_job(store: Path, job_id: str, **extra) -> subprocess.CompletedProcess:
    return subprocess.run([str(RETRAIN_PYTHON), "-m", "app.jobs.retrain", "--job-id", job_id], cwd=BACKEND_DIR,
                          env=job_env(store, **extra), capture_output=True, text=True, timeout=600)


@pytest.fixture
async def admin_api(store):
    api, ctx = await _api(model_store_dir=store, retrain_launcher="none")
    _, headers = await login_as(api, "admin")
    # training set = dev_set only: the confirmed cases left by other tests are cleared (owner user)
    await sql(api.app, "patients", "UPDATE assessments SET confirmed_class = NULL, confirmed_at = NULL, "
                                   "confirmed_by = NULL WHERE confirmed_class IS NOT NULL", role="owner")
    await sql(api.app, "patients", "UPDATE retrain_jobs SET status = 'failed' WHERE status IN ('queued', 'running')",
              role="owner")
    yield api, headers
    await api.client.aclose()
    await ctx.__aexit__(None, None, None)


async def queue_job(api, headers) -> str:
    r = await api.client.post("/api/v1/admin/models/retrain", headers=headers)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "queued"
    return r.json()["id"]


async def test_valid_candidate_is_registered_with_correct_hash(admin_api, store, results_before):
    api, h = admin_api
    job_id = await queue_job(api, h)
    assert (await api.client.post("/api/v1/admin/models/retrain", headers=h)).status_code == 409   # one at a time

    proc = run_job(store, job_id)
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["registry_status"] == "candidate"

    job = (await api.client.get(f"/api/v1/admin/retrain-jobs/{job_id}", headers=h)).json()
    assert job["status"] == "succeeded" and job["result_version"] == result["version"]
    version = result["version"]
    models = {m["version"]: m for m in (await api.client.get("/api/v1/admin/models", headers=h)).json()}
    m = models[version]
    artifact = store / version / "model.json"
    assert m["status"] == "candidate" and m["parent_version"] == "v1" and m["retrain_job_id"] == job_id
    assert m["sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest() == result["sha256"]
    assert m["comparison"]["accepted"] is True and m["active"] is False

    # outputs of the pipeline are in the new version's folder; the training set has no patient identifier
    produced = {p.name for p in (store / version).iterdir()}
    assert {"model.json", "dev_set.csv", "grid_search_results.csv", "retrain_report.json"} <= produced
    ck = json.loads(artifact.read_text(encoding="utf-8"))
    assert ck["model_version"] == version and len(ck["input_columns"]) > 0

    # with only the development set, the candidate equals v1 (DECISIONS.md, D6)
    v1 = json.loads(REFERENCE_MODEL.read_text(encoding="utf-8"))
    assert ck["selected_tasks"] == v1["selected_tasks"]
    assert ck["metrics"]["holdout_accuracy"] == pytest.approx(v1["metrics"]["holdout_accuracy"])

    # approval, then the service can start with the new version
    r = await api.client.post(f"/api/v1/admin/models/{version}/approve", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["approved_at"]
    assert (await api.client.post(f"/api/v1/admin/models/{version}/approve", headers=h)).status_code == 409
    from app.ml.loader import load_active_model
    model = load_active_model(make_db_settings(model_store_dir=store, model_version=version,
                                               model_sha256=result["sha256"]))
    assert model.version == version


async def test_worse_candidate_is_rejected(admin_api, store, results_before):
    api, h = admin_api
    # confirmed cases that contradict the development set: the same records with the opposite label
    from app.ml.features import feature_schema
    with (REFERENCE_DIR / "dev_set.csv").open(encoding="utf-8") as f:
        dev = list(csv.DictReader(f))
    columns = feature_schema().columns
    patient, doctor = uuid.uuid4(), uuid.uuid4()
    await sql(api.app, "patients", "INSERT INTO patients (id, owner_doctor_id) VALUES ($1, $2)", patient, doctor,
              role="owner")
    for _ in range(2):
        for rec in dev:
            await sql(api.app, "patients",
                      "INSERT INTO assessments (id, patient_id, created_by, features, predicted_class, prob_p, "
                      "decision, confidence, model_version, inference_ms, confirmed_class, confirmed_at) "
                      "VALUES ($1, $2, $3, $4, 'H', 0.5, 0.0, 0.5, 'v1', 0.1, $5, now())",
                      uuid.uuid4(), patient, doctor, [float(rec[c]) for c in columns],
                      "H" if rec["class"] == "P" else "P", role="owner")

    job_id = await queue_job(api, h)
    proc = run_job(store, job_id)
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["registry_status"] == "rejected"
    models = {m["version"]: m for m in (await api.client.get("/api/v1/admin/models", headers=h)).json()}
    rejected = models[result["version"]]
    assert rejected["status"] == "rejected" and rejected["comparison"]["accepted"] is False
    assert rejected["comparison"]["candidate"]["accuracy"] < rejected["comparison"]["active"]["accuracy"]
    report = json.loads((store / result["version"] / "retrain_report.json").read_text(encoding="utf-8"))
    assert report["training"]["confirmed_used"] == 2 * len(dev)
    r = await api.client.post(f"/api/v1/admin/models/{result['version']}/approve", headers=h)
    assert r.status_code == 409


async def test_job_with_corrupted_active_model_fails_cleanly(admin_api, store, results_before):
    api, h = admin_api
    job_id = await queue_job(api, h)
    proc = run_job(store, job_id, MODEL_SHA256="0" * 64)
    assert proc.returncode == 1 and "ModelLoadError" in proc.stderr
    job = (await api.client.get(f"/api/v1/admin/retrain-jobs/{job_id}", headers=h)).json()
    assert job["status"] == "failed" and "SHA-256" in job["error"] and job["result_version"] is None
    assert run_job(store, job_id).returncode == 1          # a finished job cannot be run again


async def test_approval_refused_if_artifact_modified(admin_api, store):
    api, h = admin_api
    version = f"v{900 + uuid.uuid4().int % 99}"
    (store / version).mkdir()
    shutil.copyfile(REFERENCE_MODEL, store / version / "model.json")
    await sql(api.app, "patients", "INSERT INTO model_versions (version, artifact_path, sha256, status) "
                                   "VALUES ($1, $2, $3, 'candidate')", version, f"{version}/model.json",
              TEST_MODEL_SHA256, role="owner")
    with (store / version / "model.json").open("a", encoding="utf-8") as f:
        f.write(" ")
    r = await api.client.post(f"/api/v1/admin/models/{version}/approve", headers=h)
    assert r.status_code == 409 and "modified" in r.json()["detail"]
    assert (await api.client.post("/api/v1/admin/models/v999999/approve", headers=h)).status_code == 404
    assert (await api.client.post("/api/v1/admin/models/..%2Fetc/approve", headers=h)).status_code in (404, 422)


async def test_api_launches_the_job_as_a_separate_process(store, results_before, monkeypatch):
    """RETRAIN_LAUNCHER=subprocess: the API returns 202 at once and the job runs in another process."""
    for key, value in job_env(store).items():
        if key not in os.environ or os.environ[key] != value:
            monkeypatch.setenv(key, value)
    api, ctx = await _api(model_store_dir=store, retrain_launcher="subprocess", retrain_python=RETRAIN_PYTHON)
    try:
        _, h = await login_as(api, "admin")
        await sql(api.app, "patients", "UPDATE assessments SET confirmed_class = NULL, confirmed_at = NULL "
                                       "WHERE confirmed_class IS NOT NULL", role="owner")
        job_id = await queue_job(api, h)
        status = None
        for _ in range(240):
            status = (await api.client.get(f"/api/v1/admin/retrain-jobs/{job_id}", headers=h)).json()
            if status["status"] in ("succeeded", "failed"):
                break
            await asyncio.sleep(0.5)
        log_file = store / "jobs" / f"{job_id}.log"
        assert status["status"] == "succeeded", log_file.read_text(encoding="utf-8", errors="replace")[-2000:]
        assert log_file.exists()
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)
