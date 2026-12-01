"""Patient simulator and end-to-end smoke test (the patient's data transfer is simulated, as in the report).

    python scripts/simulate_patients.py --doctor dr.rossi --patients 10 --confirm --admin admin

Flow: login as a doctor -> create patients -> send assessments with the records of
model_training/results/holdout_set.csv (never the development set) -> optionally confirm the diagnosis with
the `class` column -> optionally read the administrator's metrics before and after, to check they changed.
Passwords are read from SIM_DOCTOR_PASSWORD / SIM_ADMIN_PASSWORD or asked on the terminal (never passed on the
command line). The account must have a definitive password (not a pending temporary one).

Exit code 0 only if every step succeeded and the metrics were updated.
"""

import argparse
import asyncio
import csv
import getpass
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
HOLDOUT = BACKEND_DIR.parent / "model_training" / "results" / "holdout_set.csv"
NOT_FEATURES = {"index", "ID", "class"}


class SimulationError(RuntimeError):
    pass


def load_holdout(path: Path = HOLDOUT) -> list[dict]:
    """Hold-out records only: the development set was used for training and must never be replayed."""
    if path.name != "holdout_set.csv":
        raise SimulationError("the simulator only replays holdout_set.csv")
    with path.open(encoding="utf-8") as f:
        return [{"label": r["class"], "features": {k: float(v) for k, v in r.items() if k not in NOT_FEATURES}}
                for r in csv.DictReader(f)]


async def _login(client: httpx.AsyncClient, username: str, password: str, role: str) -> dict:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    if r.status_code != 200:
        raise SimulationError(f"login of {username} failed: HTTP {r.status_code}")
    tokens = r.json()
    if tokens["must_change_password"]:
        raise SimulationError(f"{username} has a temporary password: change it first (POST /auth/change-password)")
    me = await client.get("/api/v1/auth/me", headers=_auth(tokens))
    if me.json()["role"] != role:
        raise SimulationError(f"{username} is not a {role}")
    return tokens


def _auth(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _metrics(client, admin_tokens) -> dict | None:
    if admin_tokens is None:
        return None
    r = await client.get("/api/v1/admin/metrics?hours=1", headers=_auth(admin_tokens))
    if r.status_code != 200:
        raise SimulationError(f"admin metrics: HTTP {r.status_code}")
    return r.json()


async def simulate(client: httpx.AsyncClient, doctor: tuple[str, str], *, patients: int = 5,
                   records: int | None = None, confirm: bool = False, admin: tuple[str, str] | None = None,
                   concurrency: int = 1, holdout: list[dict] | None = None, out=print) -> dict:
    data = (holdout or load_holdout())[:records]
    doc = await _login(client, *doctor, role="doctor")
    adm = await _login(client, *admin, role="admin") if admin else None
    before = await _metrics(client, adm)

    patient_ids = []
    for _ in range(patients):
        r = await client.post("/api/v1/patients", headers=_auth(doc), json={})
        if r.status_code != 201:
            raise SimulationError(f"patient creation: HTTP {r.status_code}")
        patient_ids.append(r.json()["id"])
    out(f"{len(patient_ids)} patients created")

    latencies, correct, errors = [], 0, []
    semaphore = asyncio.Semaphore(concurrency)

    async def one(i: int, rec: dict) -> None:
        nonlocal correct
        pid = patient_ids[i % len(patient_ids)]
        async with semaphore:
            start = time.perf_counter()
            r = await client.post(f"/api/v1/patients/{pid}/assessments", headers=_auth(doc),
                                  json={"features": rec["features"]})
            latencies.append((time.perf_counter() - start) * 1000)
            if r.status_code != 201:
                errors.append(f"assessment {i}: HTTP {r.status_code}")
                return
            pred = r.json()
            correct += pred["class"] == rec["label"]
            if confirm:
                c = await client.put(f"/api/v1/assessments/{pred['id']}/confirmed-diagnosis", headers=_auth(doc),
                                     json={"label": rec["label"]})
                if c.status_code != 200:
                    errors.append(f"confirmation {i}: HTTP {c.status_code}")

    started = time.perf_counter()
    await asyncio.gather(*(one(i, rec) for i, rec in enumerate(data)))
    elapsed = time.perf_counter() - started
    if errors:
        raise SimulationError("; ".join(errors[:5]))

    summary = {"assessments": len(data), "patients": len(patient_ids), "confirmed": len(data) if confirm else 0,
               "accuracy_vs_labels": correct / len(data) if data else None,
               "latency_ms_p50": statistics.median(latencies) if latencies else None,
               "latency_ms_p95": (statistics.quantiles(latencies, n=20)[-1] if len(latencies) >= 2
                                  else (latencies[0] if latencies else None)),
               "throughput_rps": len(data) / elapsed if elapsed else None}
    out(f"{summary['assessments']} assessments sent ({'with' if confirm else 'without'} confirmed diagnosis), "
        f"accuracy vs hold-out labels {summary['accuracy_vs_labels']:.3f}, client latency p50 "
        f"{summary['latency_ms_p50']:.1f} ms / p95 {summary['latency_ms_p95']:.1f} ms, "
        f"{summary['throughput_rps']:.1f} req/s")

    after = await _metrics(client, adm)
    if adm is not None:
        delta_pred = after["predictions_total"] - before["predictions_total"]
        delta_conf = after["confirmed_total"] - before["confirmed_total"]
        summary.update({"metrics_predictions_delta": delta_pred, "metrics_confirmed_delta": delta_conf,
                        "active_model": after["active_model"]["model_version"],
                        "model_accuracy_overall": after["active_model"]["overall"]["accuracy"]})
        out(f"admin metrics: predictions +{delta_pred}, confirmed +{delta_conf}, active model "
            f"{summary['active_model']} accuracy on confirmed cases {summary['model_accuracy_overall']}")
        if delta_pred < len(data) or (confirm and delta_conf < len(data)):
            raise SimulationError("admin metrics were not updated by the simulation")
        status = await client.get("/api/v1/admin/model/status", headers=_auth(adm))
        summary["model_state"] = status.json()["state"]
        out(f"model status: {summary['model_state']}")
    return summary


def _password(env: str, username: str) -> str:
    return os.environ.get(env) or getpass.getpass(f"Password of {username}: ")


async def _main(args) -> int:
    doctor = (args.doctor, _password("SIM_DOCTOR_PASSWORD", args.doctor))
    admin = (args.admin, _password("SIM_ADMIN_PASSWORD", args.admin)) if args.admin else None
    async with httpx.AsyncClient(base_url=args.base_url, timeout=10) as client:
        try:
            await simulate(client, doctor, patients=args.patients, records=args.records, confirm=args.confirm,
                           admin=admin, concurrency=args.concurrency)
        except (SimulationError, httpx.HTTPError) as exc:
            print(f"simulation failed: {exc}", file=sys.stderr)
            return 1
    print("end-to-end flow completed")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--doctor", required=True, help="username of a doctor")
    parser.add_argument("--admin", help="username of an administrator (to check the metrics)")
    parser.add_argument("--patients", type=int, default=5)
    parser.add_argument("--records", type=int, help="hold-out records to send (default: all 52)")
    parser.add_argument("--confirm", action="store_true", help="also send the confirmed diagnosis (class column)")
    parser.add_argument("--concurrency", type=int, default=1, help="parallel requests")
    sys.exit(asyncio.run(_main(parser.parse_args())))
