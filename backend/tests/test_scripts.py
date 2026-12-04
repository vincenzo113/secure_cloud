"""Maintenance scripts: OpenAPI export and PII re-encryption after a key rotation."""

import base64
import os
import uuid

import pytest

import export_openapi
import reencrypt_pii
from app.security.crypto import FieldCipher
from tests.conftest import TEST_PII_KEY, make_db_settings
from tests.test_auth import sql

pytestmark = pytest.mark.usefixtures("migrated_db")


def test_openapi_spec_lists_every_endpoint():
    spec = export_openapi.build()
    paths = spec["paths"]
    for path in ("/api/v1/auth/login", "/api/v1/patients/{patient_id}/assessments",
                 "/api/v1/assessments/{assessment_id}/confirmed-diagnosis", "/api/v1/admin/metrics",
                 "/api/v1/admin/models/{version}/approve", "/readyz"):
        assert path in paths, path
    assert "/api/v1/admin/training-data/export" not in paths
    assert "bearer" in str(spec["components"]["securitySchemes"]).lower()


async def test_reencrypt_after_key_rotation(migrated_db):
    old = make_db_settings()
    patient_id = uuid.uuid4()
    blob = FieldCipher.from_settings(old).encrypt({"name": "Rotazione Test"}, patient_id)
    from tests.test_auth import _api
    api, ctx = await _api()
    try:
        await sql(api.app, "patients", "INSERT INTO patients (id, owner_doctor_id, identity_enc) VALUES ($1, $2, $3)",
                  patient_id, uuid.uuid4(), blob, role="owner")
        new_key = base64.b64encode(os.urandom(32)).decode()
        rotated = make_db_settings(pii_encryption_keys=f"t1:{TEST_PII_KEY},t2:{new_key}", pii_active_key_id="t2")
        report = await reencrypt_pii.run(rotated, apply=False)
        assert report["t1"] >= 1 and "re-encrypted" not in report
        applied = await reencrypt_pii.run(rotated, apply=True)
        assert applied["re-encrypted"] >= 1
        row = (await sql(api.app, "patients", "SELECT identity_enc FROM patients WHERE id = $1", patient_id,
                         role="owner"))[0]
        only_new = FieldCipher.from_settings(make_db_settings(pii_encryption_keys=f"t2:{new_key}",
                                                              pii_active_key_id="t2"))
        assert only_new.key_id_of(row["identity_enc"]) == "t2"
        assert only_new.decrypt(row["identity_enc"], patient_id) == {"name": "Rotazione Test"}
        assert (await reencrypt_pii.run(rotated, apply=False))["t1"] == 0
    finally:
        await api.client.aclose()
        await ctx.__aexit__(None, None, None)
