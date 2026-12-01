"""Milestone (f): administrator area. Accounts, migration decisions, metrics, model monitoring, export, and the
rule that an administrator never obtains individual clinical data."""

import csv
import io
import json
import re
import uuid

import pytest

from tests.test_auth import _api, sql
from tests.test_doctor import HOLDOUT, login_as, new_assessment, new_patient

pytestmark = pytest.mark.usefixtures("migrated_db")


@pytest.fixture
async def api():
    a, ctx = await _api()
    yield a
    await a.client.aclose()
    await ctx.__aexit__(None, None, None)


def admin_routes(app) -> list[tuple[str, str]]:
    out = []
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in getattr(route, "methods", ()) or ():
            if path.startswith("/api/v1/admin") and method in {"GET", "POST", "PUT"}:
                out.append((method, path))
    return out


# --- access control ---
async def test_doctor_cannot_use_any_admin_endpoint(api):
    _, hd = await login_as(api)
    routes = [(m, p) for m, p in _all_routes(api.app) if p.startswith("/api/v1/admin")]
    assert len(routes) >= 11
    for method, path in routes:
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        r = await api.client.request(method, url, headers=hd, json={})
        assert r.status_code == 403, (method, path, r.status_code)
        assert (await api.client.request(method, url, json={})).status_code == 401


def _all_routes(app):
    """Full paths of every route (routers are mounted lazily: read them from the OpenAPI schema)."""
    schema = app.openapi()
    return [(m.upper(), p) for p, ops in schema["paths"].items() for m in ops]


# --- doctor accounts ---
async def test_create_doctor_with_temporary_password(api):
    _, ha = await login_as(api, "admin")
    username = f"dr-{uuid.uuid4().hex[:8]}"
    r = await api.client.post("/api/v1/admin/doctors", headers=ha, json={"username": username,
                                                                         "display_name": "Dr. Verdi"})
    assert r.status_code == 201
    body = r.json()
    assert body["account"]["must_change_password"] is True and body["account"]["role"] == "doctor"
    assert "password_hash" not in r.text
    t = await api.tokens(username, body["temporary_password"])
    assert t["must_change_password"] is True
    assert (await api.client.post("/api/v1/admin/doctors", headers=ha,
                                  json={"username": username, "display_name": "X"})).status_code == 409
    for bad in ({"username": "ab", "display_name": "X"}, {"username": "ok-name", "display_name": "X", "role": "admin"}):
        assert (await api.client.post("/api/v1/admin/doctors", headers=ha, json=bad)).status_code == 422
    listed = {a["username"] for a in (await api.client.get("/api/v1/admin/doctors", headers=ha)).json()}
    assert username in listed


async def test_deactivate_reactivate_and_reset_password(api):
    _, ha = await login_as(api, "admin")
    doc, hd = await login_as(api)
    r = await api.client.post(f"/api/v1/admin/doctors/{doc.id}/deactivate", headers=ha)
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert (await api.client.get("/api/v1/patients", headers=hd)).status_code == 401      # session closed
    assert (await api.login(doc.username)).status_code == 401
    assert (await api.client.post(f"/api/v1/admin/doctors/{doc.id}/reactivate", headers=ha)).json()["is_active"]
    hd2 = {"Authorization": "Bearer " + (await api.tokens(doc.username))["access_token"]}

    r = await api.client.post(f"/api/v1/admin/doctors/{doc.id}/reset-password", headers=ha)
    assert r.status_code == 200
    temporary = r.json()["temporary_password"]
    assert (await api.client.get("/api/v1/patients", headers=hd2)).status_code == 401     # sessions closed
    from tests.test_auth import PASSWORD
    assert (await api.login(doc.username, PASSWORD)).status_code == 401
    assert (await api.tokens(doc.username, temporary))["must_change_password"] is True


async def test_admin_api_cannot_touch_admin_accounts(api):
    other_admin = await api.account("admin")
    _, ha = await login_as(api, "admin")
    for action in ("deactivate", "reset-password"):
        r = await api.client.post(f"/api/v1/admin/doctors/{other_admin.id}/{action}", headers=ha)
        assert r.status_code == 404
    assert (await api.login(other_admin.username)).status_code == 200


# --- migrations ---
async def _pending_request(api):
    acc_a, ha = await login_as(api)
    acc_b, hb = await login_as(api)
    pid = (await new_patient(api, ha, {"name": "Giulia Neri"}))["id"]
    await new_assessment(api, ha, pid)
    req = (await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                                 json={"to_doctor_id": str(acc_b.id)})).json()
    return acc_a, ha, acc_b, hb, pid, req


async def test_admin_sees_only_pseudonym_and_names(api):
    _, ha_admin = await login_as(api, "admin")
    acc_a, _, acc_b, _, pid, req = await _pending_request(api)
    pending = (await api.client.get("/api/v1/admin/migration-requests", headers=ha_admin)).json()
    item = next(r for r in pending if r["id"] == req["id"])
    assert item["patient_id"] == pid and item["status"] == "pending"
    assert item["from_doctor"] == {"id": str(acc_a.id), "display_name": "Test doctor"}
    assert set(item) == {"id", "patient_id", "from_doctor", "to_doctor", "status", "requested_at", "decided_at"}
    assert "Giulia" not in json.dumps(pending)


async def test_approval_moves_the_patient(api):
    _, ha_admin = await login_as(api, "admin")
    _, ha, _, hb, pid, req = await _pending_request(api)
    r = await api.client.post(f"/api/v1/admin/migration-requests/{req['id']}/approve", headers=ha_admin)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert (await api.client.get(f"/api/v1/patients/{pid}", headers=ha)).status_code == 404
    moved = await api.client.get(f"/api/v1/patients/{pid}", headers=hb)
    assert moved.status_code == 200 and moved.json()["identity"]["name"] == "Giulia Neri"
    assert len((await api.client.get(f"/api/v1/patients/{pid}/assessments", headers=hb)).json()) == 1
    assert (await api.client.post(f"/api/v1/admin/migration-requests/{req['id']}/approve",
                                  headers=ha_admin)).status_code == 409
    assert (await api.client.post(f"/api/v1/admin/migration-requests/{uuid.uuid4()}/approve",
                                  headers=ha_admin)).status_code == 404


async def test_rejection_keeps_the_owner(api):
    _, ha_admin = await login_as(api, "admin")
    _, ha, _, hb, pid, req = await _pending_request(api)
    r = await api.client.post(f"/api/v1/admin/migration-requests/{req['id']}/reject", headers=ha_admin)
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert (await api.client.get(f"/api/v1/patients/{pid}", headers=ha)).status_code == 200
    assert (await api.client.get(f"/api/v1/patients/{pid}", headers=hb)).status_code == 404


async def test_approval_refused_if_destination_deactivated_or_owner_changed(api):
    _, ha_admin = await login_as(api, "admin")
    _, _, acc_b, _, pid, req = await _pending_request(api)
    await api.client.post(f"/api/v1/admin/doctors/{acc_b.id}/deactivate", headers=ha_admin)
    assert (await api.client.post(f"/api/v1/admin/migration-requests/{req['id']}/approve",
                                  headers=ha_admin)).status_code == 422
    await api.client.post(f"/api/v1/admin/doctors/{acc_b.id}/reactivate", headers=ha_admin)
    await sql(api.app, "patients", "UPDATE patients SET owner_doctor_id = $1 WHERE id = $2", uuid.uuid4(),
              uuid.UUID(pid), role="owner")
    assert (await api.client.post(f"/api/v1/admin/migration-requests/{req['id']}/approve",
                                  headers=ha_admin)).status_code == 409


# --- metrics ---
async def test_metrics_are_aggregated_and_update(api):
    _, ha_admin = await login_as(api, "admin")
    before = (await api.client.get("/api/v1/admin/metrics", headers=ha_admin)).json()
    _, hd = await login_as(api)
    pid = (await new_patient(api, hd))["id"]
    for rec in HOLDOUT[:4]:
        a = await new_assessment(api, hd, pid, rec)
        await api.client.put(f"/api/v1/assessments/{a['id']}/confirmed-diagnosis", headers=hd,
                             json={"label": rec["class"]})
    await api.client.get(f"/api/v1/patients/{uuid.uuid4()}", headers=hd)          # a 404 (client error)
    r = await api.client.get("/api/v1/admin/metrics?hours=1", headers=ha_admin)
    assert r.status_code == 200
    after = r.json()
    assert after["predictions_total"] == before["predictions_total"] + 4
    assert after["confirmed_total"] == before["confirmed_total"] + 4
    assert after["period_hours"] == 1
    assert sum(after["predicted_class_distribution"].values()) == after["predictions_total"]
    overall = after["active_model"]["overall"]
    assert overall["n"] == overall["tp"] + overall["tn"] + overall["fp"] + overall["fn"]
    assert set(overall) == {"n", "tp", "tn", "fp", "fn", "accuracy", "sensitivity", "specificity", "errors"}
    assert after["latency_ms"]["request_p95"] is not None and after["latency_ms"]["inference_p50"] < 10
    assert after["requests"]["total"] > 0 and after["requests"]["client_errors"] >= 1
    assert 0 <= after["requests"]["client_error_rate"] <= 1
    assert pid not in r.text


async def test_request_metrics_use_route_templates(api):
    _, hd = await login_as(api)
    rid = f"rm-{uuid.uuid4().hex[:10]}"
    missing = uuid.uuid4()
    await api.client.get(f"/api/v1/patients/{missing}", headers={**hd, "X-Request-ID": rid})
    await api.client.get("/healthz", headers={"X-Request-ID": rid + "-h"})
    rows = await sql(api.app, "log", "SELECT request_id, route, status_code FROM request_metrics "
                                     "WHERE request_id LIKE $1", rid + "%")
    assert [(r["route"], r["status_code"]) for r in rows] == [("/api/v1/patients/{patient_id}", 404)]


async def test_startup_writes_operational_event(api):
    rows = await sql(api.app, "log", "SELECT details FROM operational_events WHERE event_type = 'startup' "
                                     "AND instance_id = 'test-instance' ORDER BY id DESC LIMIT 1")
    assert json.loads(rows[0]["details"])["model_version"] == "v1"


# --- model monitoring ---
async def test_retraining_recommended_and_cleared():
    api, ctx = await _api(monitor_window=5, monitor_max_errors=3, monitor_min_samples=3, monitor_min_accuracy=0.5)
    try:
        _, ha_admin = await login_as(api, "admin")
        _, hd = await login_as(api)
        pid = (await new_patient(api, hd))["id"]
        tag = uuid.uuid4().hex[:8]

        async def confirm(rec, wrong: bool, i: int):
            a = await new_assessment(api, hd, pid, rec)
            label = ("H" if a["class"] == "P" else "P") if wrong else a["class"]
            await api.client.put(f"/api/v1/assessments/{a['id']}/confirmed-diagnosis",
                                 headers={**hd, "X-Request-ID": f"mon-{tag}-{i:03d}"}, json={"label": label})

        # the window (last 5 confirmed, shared with other tests) first becomes clean: state "ok"
        for i in range(5):
            await confirm(HOLDOUT[i], wrong=False, i=i)
        assert (await api.client.get("/api/v1/admin/model/status", headers=ha_admin)).json()["state"] == "ok"
        # 5 wrong predictions: the third error in the window reaches the threshold
        for i in range(5, 10):
            await confirm(HOLDOUT[i], wrong=True, i=i)
        status = (await api.client.get("/api/v1/admin/model/status", headers=ha_admin)).json()
        assert status["state"] == "retraining_recommended" and status["window"]["errors"] == 5
        assert status["model_version"] == "v1" and status["registry_status"] in (None, "approved")
        assert any("errors" in r for r in status["reasons"]) and any("accuracy" in r for r in status["reasons"])
        # correct predictions again: errors in the window drop to 2 at the third one, accuracy 0.6 >= 0.5
        for i in range(10, 15):
            await confirm(HOLDOUT[i], wrong=False, i=i)
        status = (await api.client.get("/api/v1/admin/model/status", headers=ha_admin)).json()
        assert status["state"] == "ok" and status["window"]["errors"] == 0

        rows = await sql(api.app, "log", "SELECT event_type, details->>'request_id' AS rid FROM operational_events "
                                         "WHERE details->>'request_id' >= $1 AND details->>'request_id' LIKE $2 "
                                         "ORDER BY id", f"mon-{tag}-005", f"mon-{tag}-%")
        assert [(r["event_type"], r["rid"]) for r in rows] == [
            ("model_retraining_recommended", f"mon-{tag}-007"),      # written once, at the threshold
            ("model_retraining_cleared", f"mon-{tag}-012")]
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)


# --- export ---
async def test_export_is_pseudonymized(api):
    _, ha_admin = await login_as(api, "admin")
    _, hd = await login_as(api)
    pid = (await new_patient(api, hd, {"name": "Carla Gialli", "birth_date": "1940-01-02"}))["id"]
    for rec in HOLDOUT[:2]:
        a = await new_assessment(api, hd, pid, rec)
        await api.client.put(f"/api/v1/assessments/{a['id']}/confirmed-diagnosis", headers=hd,
                             json={"label": rec["class"]})
    unconfirmed = await new_assessment(api, hd, pid, HOLDOUT[3])

    r = await api.client.get("/api/v1/admin/training-data/export", headers=ha_admin)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    header, data = rows[0], rows[1:]
    assert header[0] == "ID" and header[-1] == "class" and len(header) == 452
    assert len(data) == int(r.headers["x-record-count"])
    hmac_id = api.app.state.export_service.pseudonym(uuid.UUID(pid))
    mine = [row for row in data if row[0] == hmac_id]
    assert len(mine) == 2 and {row[-1] for row in mine} <= {"H", "P"}
    assert [float(v) for v in mine[0][1:-1]] == list(HOLDOUT[0]["features"].values())
    assert all(re.fullmatch(r"[0-9a-f]{64}", row[0]) for row in data)
    for secret in (pid, "Carla", "1940-01-02", unconfirmed["id"]):
        assert secret not in r.text


# --- the administrator never sees individual clinical data ---
async def test_no_admin_endpoint_returns_individual_clinical_data(api):
    _, ha_admin = await login_as(api, "admin")
    _, hd = await login_as(api)
    pid = (await new_patient(api, hd, {"name": "Franca Viola"}))["id"]
    a = await new_assessment(api, hd, pid, HOLDOUT[5])
    await api.client.put(f"/api/v1/assessments/{a['id']}/confirmed-diagnosis", headers=hd, json={"label": "P"})
    decision = f"{a['decision']:.6f}"[:8]

    responses = {}
    for method, path in _all_routes(api.app):
        if method != "GET" or "{" in path or path.endswith("/export"):
            continue
        r = await api.client.get(path, headers=ha_admin)
        if r.status_code == 200:
            responses[path] = r.text
    assert {"/api/v1/admin/metrics", "/api/v1/admin/model/status", "/api/v1/admin/doctors",
            "/api/v1/admin/migration-requests", "/api/v1/auth/me"} <= set(responses)
    for path, text in responses.items():
        for secret in (pid, a["id"], "Franca", decision, str(HOLDOUT[5]["features"]["air_time1"])):
            assert secret not in text, (path, secret)
    # and every clinical endpoint is closed to the administrator
    for path in (f"/api/v1/patients/{pid}", f"/api/v1/patients/{pid}/assessments", f"/api/v1/assessments/{a['id']}"):
        assert (await api.client.get(path, headers=ha_admin)).status_code == 403


async def test_admin_actions_are_audited(api):
    admin_acc, ha_admin = await login_as(api, "admin")
    rid = f"adm-{uuid.uuid4().hex[:8]}"
    await api.client.get("/api/v1/admin/metrics", headers={**ha_admin, "X-Request-ID": rid + "-1"})
    await api.client.post("/api/v1/admin/doctors", headers={**ha_admin, "X-Request-ID": rid + "-2"},
                          json={"username": f"dr-{uuid.uuid4().hex[:8]}", "display_name": "Dr. A"})
    await api.client.get("/api/v1/admin/training-data/export", headers={**ha_admin, "X-Request-ID": rid + "-3"})
    rows = await sql(api.app, "log", "SELECT actor_id, action, outcome FROM audit_events WHERE request_id LIKE $1 "
                                     "ORDER BY id", rid + "%")
    assert [(r["action"], r["outcome"]) for r in rows] == [
        ("admin.metrics.read", "success"), ("admin.account.create", "success"),
        ("admin.training_data.export", "success")]
    assert all(r["actor_id"] == admin_acc.id for r in rows)
