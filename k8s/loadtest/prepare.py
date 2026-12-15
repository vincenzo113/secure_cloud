"""Prepares (or cleans up) the stress test: a temporary doctor with one patient, and the files read by predict.lua.

Run by scripts/k8s-loadtest.ps1 in the retrain image, which contains the hold-out records. The admin password comes
from ADMIN_PASSWORD. "cleanup" deactivates the doctor; its simulated assessments stay in patients_db (never confirmed,
so they enter neither the monitoring of the model nor the retraining).
"""

import csv
import json
import os
import secrets
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE, WORK = os.environ["BASE_URL"], Path("/work")
HOLDOUT = Path("/app/model_training/results/holdout_set.csv")
CONTEXT = ssl.create_default_context(cafile="/tls.crt")


def call(method: str, path: str, token: str | None = None, body: dict | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(BASE + path, method=method, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(request, context=CONTEXT, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        sys.exit(f"{method} {path}: HTTP {exc.code}")


def login(username: str, password: str) -> dict:
    return call("POST", "/api/v1/auth/login", body={"username": username, "password": password})


def main() -> None:
    admin = login(os.environ["ADMIN_USER"], os.environ["ADMIN_PASSWORD"])
    if admin["must_change_password"]:
        sys.exit("the administrator has a temporary password: change it first")
    if sys.argv[1] == "cleanup":
        call("POST", f"/api/v1/admin/doctors/{(WORK / 'doctor').read_text()}/deactivate", admin["access_token"])
        for name in ("token", "requests", "doctor"):
            (WORK / name).unlink()
        return

    username, password = f"loadtest-{secrets.token_hex(4)}", secrets.token_urlsafe(24)
    created = call("POST", "/api/v1/admin/doctors", admin["access_token"],
                   {"username": username, "display_name": "Load test"})
    (WORK / "doctor").write_text(created["account"]["id"])
    first = login(username, created["temporary_password"])
    doctor = call("POST", "/api/v1/auth/change-password", first["access_token"],
                  {"current_password": created["temporary_password"], "new_password": password})
    patient = call("POST", "/api/v1/patients", doctor["access_token"], {})

    with HOLDOUT.open(encoding="utf-8") as f:
        records = [{k: float(v) for k, v in row.items() if k not in ("index", "ID", "class")}
                   for row in csv.DictReader(f)]
    path = f"/api/v1/patients/{patient['id']}/assessments"
    (WORK / "requests").write_text("".join(f"{path}\t{json.dumps({'features': r})}\n" for r in records))
    (WORK / "token").write_text(doctor["access_token"] + "\n")
    print(f"doctor {username}, {len(records)} different records")


main()
