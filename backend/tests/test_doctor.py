"""Milestone (e): doctor area. Ownership (BOLA), validation, prediction flow, confirmed diagnosis, migrations,
encryption at rest, audit trail, latency."""

import csv
import json
import statistics
import time
import uuid

import pytest

from app.ml.features import feature_schema
from tests.conftest import REFERENCE_DIR
from tests.test_auth import _api, bearer, sql

pytestmark = pytest.mark.usefixtures("migrated_db")

with (REFERENCE_DIR / "holdout_set.csv").open(encoding="utf-8") as _f:
    HOLDOUT = [{"id": r["ID"], "class": r["class"],
                "features": {c: float(r[c]) for c in feature_schema().columns}} for r in csv.DictReader(_f)]
with (REFERENCE_DIR / "test_predictions.csv").open(encoding="utf-8") as _f:
    REFERENCE = {r["ID"]: r for r in csv.DictReader(_f)}


@pytest.fixture
async def api():
    a, ctx = await _api()
    yield a
    await a.client.aclose()
    await ctx.__aexit__(None, None, None)


async def login_as(api, role="doctor", **kwargs):
    acc = await api.account(role, **kwargs)
    t = await api.tokens(acc.username)
    return acc, bearer(t["access_token"])


async def new_patient(api, h, identity=None):
    r = await api.client.post("/api/v1/patients", headers=h, json={"identity": identity} if identity else {})
    assert r.status_code == 201, r.text
    return r.json()


async def new_assessment(api, h, patient_id, record=HOLDOUT[0]):
    r = await api.client.post(f"/api/v1/patients/{patient_id}/assessments", headers=h,
                              json={"features": record["features"]})
    assert r.status_code == 201, r.text
    return r.json()


async def count_assessments(api, patient_id) -> int:
    rows = await sql(api.app, "patients", "SELECT count(*) AS n FROM assessments WHERE patient_id = $1",
                     uuid.UUID(patient_id), role="owner")
    return rows[0]["n"]


# --- patients ---
async def test_create_and_read_patient_with_encrypted_identity(api):
    acc, h = await login_as(api)
    p = await new_patient(api, h, {"name": "Mario Rossi", "birth_date": "1948-05-17"})
    assert set(p) == {"id", "created_at", "updated_at", "assessments", "identity"}
    assert p["identity"] == {"name": "Mario Rossi", "birth_date": "1948-05-17"} and p["assessments"] == 0
    got = (await api.client.get(f"/api/v1/patients/{p['id']}", headers=h)).json()
    assert got["identity"]["name"] == "Mario Rossi"

    row = (await sql(api.app, "patients", "SELECT owner_doctor_id, identity_enc FROM patients WHERE id = $1",
                     uuid.UUID(p["id"]), role="owner"))[0]
    assert row["owner_doctor_id"] == acc.id
    assert b"Mario" not in bytes(row["identity_enc"]) and b"1948" not in bytes(row["identity_enc"])


async def test_patient_without_identity(api):
    _, h = await login_as(api)
    p = await new_patient(api, h)
    assert p["identity"] is None


async def test_patient_input_is_strict(api):
    acc, h = await login_as(api)
    other = await api.account()
    for body in ({"owner_doctor_id": str(other.id)}, {"id": str(uuid.uuid4())},
                 {"identity": {"name": "X", "ssn": "123"}}, {"identity": {"birth_date": "2999-01-01"}}):
        r = await api.client.post("/api/v1/patients", headers=h, json=body)
        assert r.status_code == 422, body


async def test_list_contains_only_own_patients(api):
    _, ha = await login_as(api)
    _, hb = await login_as(api)
    mine = {(await new_patient(api, ha))["id"] for _ in range(3)}
    theirs = (await new_patient(api, hb))["id"]
    listed = {p["id"] for p in (await api.client.get("/api/v1/patients?limit=100", headers=ha)).json()}
    assert listed == mine and theirs not in listed
    page = (await api.client.get("/api/v1/patients?limit=2&offset=0", headers=ha)).json()
    assert len(page) == 2
    assert (await api.client.get("/api/v1/patients?limit=1000", headers=ha)).status_code == 422


# --- BOLA: doctor B on the objects of doctor A ---
async def test_other_doctors_objects_are_not_found(api):
    _, ha = await login_as(api)
    doctor_c, _ = await login_as(api)
    _, hb = await login_as(api)
    pid = (await new_patient(api, ha))["id"]
    aid = (await new_assessment(api, ha, pid))["id"]
    mid = (await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                                 json={"to_doctor_id": str(doctor_c.id)})).json()["id"]
    missing = str(uuid.uuid4())

    calls = [
        ("GET", f"/api/v1/patients/{{}}", None, pid),
        ("GET", f"/api/v1/patients/{{}}/assessments", None, pid),
        ("POST", f"/api/v1/patients/{{}}/assessments", {"features": HOLDOUT[1]["features"]}, pid),
        ("POST", f"/api/v1/patients/{{}}/migration-requests", {"to_doctor_id": str(doctor_c.id)}, pid),
        ("GET", f"/api/v1/assessments/{{}}", None, aid),
        ("PUT", f"/api/v1/assessments/{{}}/confirmed-diagnosis", {"label": "P"}, aid),
        ("POST", f"/api/v1/migration-requests/{{}}/cancel", None, mid),
    ]
    for method, template, body, own_id in calls:
        theirs = await api.client.request(method, template.format(own_id), headers=hb, json=body)
        nowhere = await api.client.request(method, template.format(missing), headers=hb, json=body)
        assert theirs.status_code == 404, (method, template)
        assert theirs.json() == nowhere.json(), "a foreign object must look exactly like a missing one"

    # nothing was changed by doctor B
    assert await count_assessments(api, pid) == 1
    a = (await api.client.get(f"/api/v1/assessments/{aid}", headers=ha)).json()
    assert a["confirmed_diagnosis"] is None
    reqs = (await api.client.get("/api/v1/migration-requests", headers=ha)).json()
    assert [r["status"] for r in reqs if r["id"] == mid] == ["pending"]
    assert [p["id"] for p in (await api.client.get("/api/v1/patients", headers=hb)).json()] == []


async def test_admin_and_pending_accounts_cannot_use_the_doctor_area(api):
    _, ha = await login_as(api, "admin")
    _, hd = await login_as(api)
    pid = (await new_patient(api, hd))["id"]
    for method, path in (("GET", "/api/v1/patients"), ("POST", "/api/v1/patients"),
                         ("GET", f"/api/v1/patients/{pid}"), ("GET", f"/api/v1/patients/{pid}/assessments"),
                         ("GET", "/api/v1/doctors"), ("GET", "/api/v1/migration-requests")):
        assert (await api.client.request(method, path, headers=ha, json={})).status_code == 403, path
    _, hp = await login_as(api, must_change=True)
    assert (await api.client.get("/api/v1/patients", headers=hp)).status_code == 403
    assert (await api.client.get("/api/v1/patients")).status_code == 401


# --- assessments and prediction ---
async def test_prediction_matches_the_reference_model(api):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    for rec in HOLDOUT[:6]:
        out = await new_assessment(api, h, pid, rec)
        ref = REFERENCE[rec["id"]]
        assert out["class"] == ref["class"] and out["model_version"] == "v1"
        assert abs(out["decision"] - float(ref["decision"])) < 1e-9
        assert abs(out["prob_P"] - float(ref["prob_P"])) < 1e-9
        assert abs(out["confidence"] - float(ref["confidence"])) < 1e-9
        assert set(out) == {"id", "patient_id", "class", "confidence", "prob_P", "decision", "model_version",
                            "created_at", "confirmed_diagnosis"}


async def test_assessment_is_stored_with_all_features_and_latency(api):
    acc, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    out = await new_assessment(api, h, pid, HOLDOUT[2])
    row = (await sql(api.app, "patients", "SELECT * FROM assessments WHERE id = $1", uuid.UUID(out["id"]),
                     role="owner"))[0]
    assert len(row["features"]) == 450 and row["created_by"] == acc.id
    assert row["latency_ms"] > 0 and 0 < row["inference_ms"] < 10
    detail = (await api.client.get(f"/api/v1/assessments/{out['id']}", headers=h)).json()
    assert detail["features"] == HOLDOUT[2]["features"]
    listed = (await api.client.get(f"/api/v1/patients/{pid}/assessments", headers=h)).json()
    assert [a["id"] for a in listed] == [out["id"]] and "features" not in listed[0]
    assert (await api.client.get(f"/api/v1/patients/{pid}", headers=h)).json()["assessments"] == 1


def _without(name):
    f = dict(HOLDOUT[0]["features"])
    f.pop(name)
    return f


@pytest.mark.parametrize("payload, fragment", [
    ({"features": _without("air_time23")}, "missing features: air_time23"),
    ({"features": {**HOLDOUT[0]["features"], "bogus": 1}}, "unknown features: bogus"),
    ({"features": {**HOLDOUT[0]["features"], "air_time1": "12"}}, "non-numeric values: air_time1"),
    ({"features": {**HOLDOUT[0]["features"], "air_time1": None}}, "non-numeric values: air_time1"),
    ({"features": {**HOLDOUT[0]["features"], "air_time1": -5}}, "outside the plausible range: air_time1"),
    ({"features": {**HOLDOUT[0]["features"], "air_time1": 1e15}}, "outside the plausible range: air_time1"),
    ({"features": HOLDOUT[0]["features"], "class": "P"}, "Extra inputs are not permitted"),
    ({}, "Field required"),
    ({"features": [1, 2, 3]}, "valid dictionary"),
])
async def test_invalid_records_are_rejected_and_not_stored(api, payload, fragment):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    r = await api.client.post(f"/api/v1/patients/{pid}/assessments", headers=h, json=payload)
    assert r.status_code == 422
    assert fragment in r.text
    assert await count_assessments(api, pid) == 0


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
async def test_nan_and_infinite_json_literals_are_rejected(api, literal):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    body = json.dumps({"features": HOLDOUT[0]["features"]})
    body = body.replace(f'"air_time1": {HOLDOUT[0]["features"]["air_time1"]}', f'"air_time1": {literal}')
    assert literal in body
    r = await api.client.post(f"/api/v1/patients/{pid}/assessments", headers={**h, "content-type": "application/json"},
                              content=body)
    assert r.status_code == 422 and "NaN or infinite values: air_time1" in r.text
    assert await count_assessments(api, pid) == 0


async def test_422_does_not_echo_the_clinical_values(api):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    features = {**HOLDOUT[0]["features"], "air_time1": 987654321.123}
    r = await api.client.post(f"/api/v1/patients/{pid}/assessments", headers=h, json={"features": features})
    assert r.status_code == 422 and "987654321" not in r.text
    assert str(HOLDOUT[0]["features"]["air_time2"]) not in r.text


async def test_oversized_body_rejected(api):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    huge = {"features": {f"col{i}": 1.0 for i in range(10_000)}}
    r = await api.client.post(f"/api/v1/patients/{pid}/assessments", headers=h, json=huge)
    assert r.status_code == 413


# --- confirmed diagnosis ---
async def test_confirmed_diagnosis_and_correction(api):
    acc, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    aid = (await new_assessment(api, h, pid))["id"]
    r = await api.client.put(f"/api/v1/assessments/{aid}/confirmed-diagnosis", headers=h, json={"label": "H"})
    assert r.status_code == 200 and r.json()["confirmed_diagnosis"]["label"] == "H"
    r = await api.client.put(f"/api/v1/assessments/{aid}/confirmed-diagnosis", headers=h, json={"label": "P"})
    assert r.json()["confirmed_diagnosis"]["label"] == "P"
    row = (await sql(api.app, "patients", "SELECT confirmed_class, confirmed_by FROM assessments WHERE id = $1",
                     uuid.UUID(aid), role="owner"))[0]
    assert row["confirmed_class"] == "P" and row["confirmed_by"] == acc.id
    for bad in ({"label": "X"}, {"label": "p"}, {}, {"label": "P", "confirmed_by": str(uuid.uuid4())}):
        r = await api.client.put(f"/api/v1/assessments/{aid}/confirmed-diagnosis", headers=h, json=bad)
        assert r.status_code == 422, bad


async def test_confirmation_hooks_run_and_cannot_break_the_request(api):
    seen = []

    async def ok_hook(ctx, a):
        seen.append(a.id)

    async def broken_hook(ctx, a):
        raise RuntimeError("monitoring down")

    api.app.state.clinical_service.after_confirmation[:] = [broken_hook, ok_hook]
    try:
        _, h = await login_as(api)
        pid = (await new_patient(api, h))["id"]
        aid = (await new_assessment(api, h, pid))["id"]
        r = await api.client.put(f"/api/v1/assessments/{aid}/confirmed-diagnosis", headers=h, json={"label": "H"})
        assert r.status_code == 200 and [str(x) for x in seen] == [aid]
    finally:
        api.app.state.clinical_service.after_confirmation.clear()


# --- migrations (doctor side) ---
async def test_migration_requests(api):
    acc_a, ha = await login_as(api)
    acc_b, _ = await login_as(api)
    inactive = await api.account(active=False)
    admin = await api.account("admin")
    pid = (await new_patient(api, ha))["id"]

    doctors = {d["id"] for d in (await api.client.get("/api/v1/doctors", headers=ha)).json()}
    assert str(acc_b.id) in doctors
    assert not doctors & {str(acc_a.id), str(inactive.id), str(admin.id)}

    for target in (acc_a.id, inactive.id, admin.id, uuid.uuid4()):
        r = await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                                  json={"to_doctor_id": str(target)})
        assert r.status_code == 422, target

    r = await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                              json={"to_doctor_id": str(acc_b.id)})
    assert r.status_code == 201
    req = r.json()
    assert req["status"] == "pending" and req["to_doctor"]["display_name"] == "Test doctor"
    assert set(req["from_doctor"]) == {"id", "display_name"}
    dup = await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                                json={"to_doctor_id": str(acc_b.id)})
    assert dup.status_code == 409

    cancelled = await api.client.post(f"/api/v1/migration-requests/{req['id']}/cancel", headers=ha)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["decided_at"] is not None
    assert (await api.client.post(f"/api/v1/migration-requests/{req['id']}/cancel", headers=ha)).status_code == 409
    again = await api.client.post(f"/api/v1/patients/{pid}/migration-requests", headers=ha,
                                  json={"to_doctor_id": str(acc_b.id)})
    assert again.status_code == 201          # a new request is possible once the previous one is closed
    # ownership did not change: only an administrator can approve
    assert (await api.client.get(f"/api/v1/patients/{pid}", headers=ha)).status_code == 200


# --- audit trail ---
async def test_clinical_reads_and_writes_are_audited_without_clinical_data(api):
    acc, h = await login_as(api)
    rid = f"audit-clin-{uuid.uuid4().hex[:8]}"
    pid = (await api.client.post("/api/v1/patients", headers={**h, "X-Request-ID": rid + "-1"},
                                 json={"identity": {"name": "Anna Bianchi"}})).json()["id"]
    aid = (await api.client.post(f"/api/v1/patients/{pid}/assessments", headers={**h, "X-Request-ID": rid + "-2"},
                                 json={"features": HOLDOUT[0]["features"]})).json()["id"]
    await api.client.get(f"/api/v1/assessments/{aid}", headers={**h, "X-Request-ID": rid + "-3"})
    await api.client.put(f"/api/v1/assessments/{aid}/confirmed-diagnosis", headers={**h, "X-Request-ID": rid + "-4"},
                         json={"label": "P"})
    rows = await sql(api.app, "log", "SELECT request_id, actor_id, action, outcome, resource_id, details::text AS d "
                                     "FROM audit_events WHERE request_id LIKE $1 ORDER BY id", rid + "%")
    assert [(r["action"], r["outcome"]) for r in rows] == [
        ("patient.create", "success"), ("assessment.create", "success"),
        ("assessment.read", "success"), ("assessment.confirm", "success")]
    assert all(r["actor_id"] == acc.id for r in rows)
    assert rows[1]["resource_id"] == aid and rows[0]["resource_id"] == pid
    dump = " ".join(str(dict(r)) for r in rows)
    assert "Anna" not in dump and "air_time" not in dump and str(HOLDOUT[0]["features"]["air_time1"]) not in dump


async def test_denied_access_is_audited(api):
    _, ha = await login_as(api)
    acc_b, hb = await login_as(api)
    pid = (await new_patient(api, ha))["id"]
    rid = f"audit-bola-{uuid.uuid4().hex[:8]}"
    await api.client.get(f"/api/v1/patients/{pid}", headers={**hb, "X-Request-ID": rid})
    rows = await sql(api.app, "log", "SELECT actor_id, action, outcome, resource_id FROM audit_events "
                                     "WHERE request_id = $1", rid)
    assert [(r["actor_id"], r["action"], r["outcome"], r["resource_id"]) for r in rows] == [
        (acc_b.id, "patient.read", "not_found", pid)]


# --- latency ---
async def test_post_assessment_p95_under_300_ms(api):
    _, h = await login_as(api)
    pid = (await new_patient(api, h))["id"]
    for rec in HOLDOUT[:3]:
        await new_assessment(api, h, pid, rec)           # warm-up (connections in the pools)
    times = []
    for i in range(100):
        rec = HOLDOUT[i % len(HOLDOUT)]
        start = time.perf_counter()
        r = await api.client.post(f"/api/v1/patients/{pid}/assessments", headers=h, json={"features": rec["features"]})
        times.append((time.perf_counter() - start) * 1000)
        assert r.status_code == 201
    p95 = statistics.quantiles(times, n=20)[-1]
    print(f"POST /assessments: median {statistics.median(times):.1f} ms, p95 {p95:.1f} ms")
    assert p95 < 300
