"""Milestone (d): model loading, parity with model_training, feature validation, inference time."""

import csv
import json
import math
import shutil
import statistics
import time

import numpy as np
import pytest

from app.main import create_app
from app.ml.features import FeatureSchema, FeatureValidationError, feature_schema
from app.ml.model import ModelLoadError, load_model
from tests.conftest import REFERENCE_DIR, REFERENCE_MODEL, TEST_MODEL_SHA256, make_settings

HOLDOUT = REFERENCE_DIR / "holdout_set.csv"
REFERENCE_PREDICTIONS = REFERENCE_DIR / "test_predictions.csv"


@pytest.fixture(scope="module")
def model():
    return load_model(REFERENCE_MODEL, TEST_MODEL_SHA256, "v1").bind_schema(list(feature_schema().columns))


@pytest.fixture(scope="module")
def holdout():
    with HOLDOUT.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    schema = feature_schema()
    return [{"id": r["ID"], "class": r["class"], "features": {c: float(r[c]) for c in schema.columns}}
            for r in rows]


def a_record(holdout) -> dict:
    return dict(holdout[0]["features"])


# --- parity with the reference inference of model_training ---
def test_parity_with_model_training_predictions(model, holdout):
    with REFERENCE_PREDICTIONS.open(encoding="utf-8") as f:
        reference = {r["ID"]: r for r in csv.DictReader(f)}
    assert len(reference) == len(holdout) == 52
    schema = feature_schema()
    correct = 0
    for rec in holdout:
        p = model.predict_full(schema.to_vector(rec["features"]))
        ref = reference[rec["id"]]
        assert p.predicted_class == ref["class"]
        assert abs(p.decision - float(ref["decision"])) < 1e-9
        assert abs(p.prob_p - float(ref["prob_P"])) < 1e-9
        assert abs(p.confidence - float(ref["confidence"])) < 1e-9
        correct += p.predicted_class == rec["class"]
    accuracy = correct / len(holdout)
    assert abs(accuracy - model.metrics["holdout_accuracy"]) < 1e-12


def test_batch_and_single_inference_agree(model, holdout):
    schema = feature_schema()
    X = np.stack([schema.to_vector(r["features"])[model.feature_index] for r in holdout])
    batch = model.predict_inputs(X)
    single = [model.predict_full(schema.to_vector(r["features"])) for r in holdout]
    assert [b.predicted_class for b in batch] == [s.predicted_class for s in single]
    assert np.allclose([b.decision for b in batch], [s.decision for s in single], atol=1e-12)


def test_model_uses_only_its_input_columns(model, holdout):
    """Changing a column that the model does not use leaves the prediction unchanged."""
    schema = feature_schema()
    record = a_record(holdout)
    unused = next(c for c in schema.columns if c not in model.input_columns)
    base = model.predict_full(schema.to_vector(record))
    record[unused] = record[unused] * 2 + 1
    assert model.predict_full(schema.to_vector(record)) == base
    assert len(model.input_columns) == 90 and model.selected_tasks == (23, 25, 17, 9, 15)


# --- inference time ---
def test_single_record_inference_under_10_ms(model, holdout):
    schema = feature_schema()
    vectors = [schema.to_vector(r["features"]) for r in holdout]
    for v in vectors[:5]:
        model.predict_full(v)                   # warm-up
    times = []
    for i in range(300):
        v = vectors[i % len(vectors)]
        start = time.perf_counter()
        model.predict_full(v)
        times.append((time.perf_counter() - start) * 1000)
    p95 = statistics.quantiles(times, n=20)[-1]
    print(f"inference: median {statistics.median(times):.3f} ms, p95 {p95:.3f} ms")
    assert p95 < 10


def test_validation_plus_inference_under_10_ms(model, holdout):
    schema = feature_schema()
    record = a_record(holdout)
    times = []
    for _ in range(200):
        start = time.perf_counter()
        model.predict_full(schema.to_vector(record))
        times.append((time.perf_counter() - start) * 1000)
    assert statistics.quantiles(times, n=20)[-1] < 10


# --- feature validation ---
def test_schema_has_the_450_darwin_columns_in_task_order():
    schema = feature_schema()
    assert len(schema.columns) == 450 and len(set(schema.columns)) == 450
    assert schema.columns[0] == "air_time1" and schema.columns[-1].endswith("25")
    assert (schema.lower <= schema.upper).all()


def test_valid_record_is_accepted(holdout):
    v = feature_schema().to_vector(a_record(holdout))
    assert v.shape == (450,) and np.isfinite(v).all()


def test_integers_are_accepted(holdout):
    record = {k: int(v) for k, v in a_record(holdout).items()}
    assert feature_schema().to_vector(record).dtype == float


@pytest.mark.parametrize("mutate, expected", [
    (lambda r: r.pop("air_time23"), "missing features: air_time23"),
    (lambda r: r.update(extra_column=1.0), "unknown features: extra_column"),
    (lambda r: r.update(air_time1=float("nan")), "NaN or infinite values: air_time1"),
    (lambda r: r.update(air_time1=float("inf")), "NaN or infinite values: air_time1"),
    (lambda r: r.update(air_time1="5160"), "non-numeric values: air_time1"),
    (lambda r: r.update(air_time1=None), "non-numeric values: air_time1"),
    (lambda r: r.update(air_time1=True), "non-numeric values: air_time1"),
    (lambda r: r.update(air_time1=[1.0]), "non-numeric values: air_time1"),
    (lambda r: r.update(air_time1=-1.0), "values outside the plausible range: air_time1"),
    (lambda r: r.update(air_time1=1e12), "values outside the plausible range: air_time1"),
])
def test_invalid_records_are_rejected_with_a_clear_message(holdout, mutate, expected):
    record = a_record(holdout)
    mutate(record)
    with pytest.raises(FeatureValidationError) as exc:
        feature_schema().to_vector(record)
    assert expected in str(exc.value)


def test_all_problems_are_reported_together_without_values(holdout):
    record = a_record(holdout)
    for name in list(record)[:8]:
        del record[name]
    record["air_time30"] = 123456.789
    record["mean_speed_on_paper9"] = float("nan")
    with pytest.raises(FeatureValidationError) as exc:
        feature_schema().to_vector(record)
    message = str(exc.value)
    assert "missing features" in message and "(8 in total)" in message
    assert "unknown features: air_time30" in message and "NaN" in message
    assert "123456" not in message


def test_not_a_dict_is_rejected():
    with pytest.raises(FeatureValidationError):
        feature_schema().to_vector([1, 2, 3])


def test_json_nan_literals_are_rejected(holdout):
    """Python's json (used by Starlette) accepts NaN / Infinity literals: the schema must reject them."""
    payload = json.dumps(a_record(holdout)).replace(str(a_record(holdout)["air_time1"]), "NaN", 1)
    with pytest.raises(FeatureValidationError):
        feature_schema().to_vector(json.loads(payload))


def test_schema_file_matches_the_dataset_columns():
    import build_feature_schema
    rebuilt = build_feature_schema.build(build_feature_schema.DEFAULT_DATA)
    saved = FeatureSchema.load()
    assert tuple(c["name"] for c in rebuilt["columns"]) == saved.columns
    assert np.allclose([c["upper"] for c in rebuilt["columns"]], saved.upper)


# --- loading: hash, structure, version ---
@pytest.fixture
def artifact(tmp_path):
    path = tmp_path / "model.json"
    shutil.copyfile(REFERENCE_MODEL, path)
    return path


def _rewrite(path, change):
    ck = json.loads(path.read_text(encoding="utf-8"))
    change(ck)
    path.write_text(json.dumps(ck), encoding="utf-8")
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_file_refused(tmp_path):
    with pytest.raises(ModelLoadError, match="not found"):
        load_model(tmp_path / "nope.json", TEST_MODEL_SHA256, "v1")


def test_corrupted_file_refused(artifact):
    data = bytearray(artifact.read_bytes())
    data[1000] ^= 0x01
    artifact.write_bytes(bytes(data))
    with pytest.raises(ModelLoadError, match="SHA-256"):
        load_model(artifact, TEST_MODEL_SHA256, "v1")


def test_missing_expected_hash_refused(artifact):
    with pytest.raises(ModelLoadError, match="SHA-256"):
        load_model(artifact, "", "v1")


def test_version_mismatch_refused(artifact):
    with pytest.raises(ModelLoadError, match="MODEL_VERSION"):
        load_model(artifact, TEST_MODEL_SHA256, "v2")


def test_invalid_json_with_matching_hash_refused(artifact):
    import hashlib
    artifact.write_text("{not json", encoding="utf-8")
    with pytest.raises(ModelLoadError, match="JSON"):
        load_model(artifact, hashlib.sha256(artifact.read_bytes()).hexdigest(), "v1")


@pytest.mark.parametrize("change, match", [
    (lambda ck: ck["model"]["support_vectors"][0].append(1.0), "invalid|match"),
    (lambda ck: ck["model"].update(dual_coef=ck["model"]["dual_coef"][:-1]), "match"),
    (lambda ck: ck["scaler"]["scale"].__setitem__(0, 0.0), "scaler"),
    (lambda ck: ck["model"].update(kernel="poly"), "kernel"),
    (lambda ck: ck["model"].update(gamma="0.01"), "gamma"),
    (lambda ck: ck["model"].update(platt_a=float("nan")), "platt_a"),
    (lambda ck: ck.update(format_version=2), "format_version"),
    (lambda ck: ck["model"].pop("intercept"), "structure"),
    (lambda ck: ck.update(input_columns=ck["input_columns"][:-1]), "scaler"),
])
def test_structurally_invalid_artifacts_refused(artifact, change, match):
    digest = _rewrite(artifact, change)
    with pytest.raises(ModelLoadError, match=match):
        load_model(artifact, digest, "v1")


def test_unknown_input_column_refused(artifact):
    digest = _rewrite(artifact, lambda ck: ck["input_columns"].__setitem__(0, "not_a_darwin_column"))
    with pytest.raises(ModelLoadError, match="feature schema"):
        load_model(artifact, digest, "v1").bind_schema(list(feature_schema().columns))


def test_linear_kernel_supported(artifact, model, holdout):
    """A linear model.json (coef instead of support vectors) is loaded and evaluated as w.x + b."""
    def to_linear(ck):
        ck["model"] = {"type": "SVC", "kernel": "linear", "C": 1.0, "intercept": 0.25, "platt_a": 1.0,
                       "platt_b": 0.0, "coef": [0.01] * len(ck["input_columns"])}
    digest = _rewrite(artifact, to_linear)
    linear = load_model(artifact, digest, "v1").bind_schema(list(feature_schema().columns))
    v = feature_schema().to_vector(a_record(holdout))
    xs = (v[linear.feature_index] - linear.mean) / linear.scale
    p = linear.predict_full(v)
    assert math.isclose(p.decision, float(xs @ linear.coef + 0.25), rel_tol=1e-12)


# --- application start-up ---
async def _start(settings):
    app = create_app(settings, connect_databases=False)
    async with app.router.lifespan_context(app):
        return app.state.model_version


async def test_app_loads_the_configured_model_and_exposes_it():
    import httpx
    app = create_app(make_settings(), connect_databases=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            assert (await c.get("/version")).json()["model_version"] == "v1"
            ready = await c.get("/readyz")
    assert ready.status_code == 200 and ready.json()["checks"] == {"model": "ok"}


async def test_app_refuses_to_start_with_corrupted_model(tmp_path):
    store = tmp_path / "store"
    (store / "v1").mkdir(parents=True)
    data = bytearray(REFERENCE_MODEL.read_bytes())
    data[-10] ^= 0x01
    (store / "v1" / "model.json").write_bytes(bytes(data))
    with pytest.raises(ModelLoadError):
        await _start(make_settings(model_store_dir=store))


async def test_app_refuses_to_start_without_model_configuration(tmp_path):
    with pytest.raises(ModelLoadError, match="MODEL_VERSION"):
        await _start(make_settings(model_sha256=None))
    with pytest.raises(ModelLoadError, match="not found"):
        await _start(make_settings(model_version="v9"))


def test_settings_reject_malformed_digest():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        make_settings(model_sha256="abc")
