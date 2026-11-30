"""Phase 1 tests: config, 3 isolated DBs, Alembic, append-only Log DB, and joblib parity."""

from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from alembic.config import Config
from sqlalchemy import inspect

from alembic import command
from app.core.config import Settings
from app.db.engines import create_db_registry
from app.db.log_repository import LogRepository
from app.db.models_credentials import ModelRegistry, RetrainingJob, User
from app.db.models_patients import MigrationRequest, Patient, Prediction


def test_settings_load_from_env(monkeypatch) -> None:
    monkeypatch.setenv("CREDENTIALS_DB_URL", "sqlite:///./.data/test_c.db")
    monkeypatch.setenv("PATIENTS_DB_URL", "sqlite:///./.data/test_p.db")
    monkeypatch.setenv("LOG_DB_URL", "sqlite:///./.data/test_l.db")
    monkeypatch.setenv("INSTANCE_ID", "test-pod-01")
    monkeypatch.setenv("MISTAKE_THRESHOLD", "0.2")

    s = Settings(_env_file=None)
    assert s.credentials_db_url.endswith("test_c.db")
    assert s.patients_db_url.endswith("test_p.db")
    assert s.log_db_url.endswith("test_l.db")
    assert s.instance_id == "test-pod-01"
    assert s.mistake_threshold == 0.2


def test_three_databases_are_strictly_separated(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        credentials_db_url=f"sqlite:///{tmp_path / 'cred.db'}",
        patients_db_url=f"sqlite:///{tmp_path / 'pat.db'}",
        log_db_url=f"sqlite:///{tmp_path / 'log.db'}",
    )
    registry = create_db_registry(settings)
    try:
        registry.create_all_tables()
        health = registry.check_health()
        assert health == {"credentials_db": True, "patients_db": True, "log_db": True}

        cred_tables = set(inspect(registry.credentials_engine).get_table_names())
        pat_tables = set(inspect(registry.patients_engine).get_table_names())
        log_tables = set(inspect(registry.log_engine).get_table_names())

        assert cred_tables == {"users", "model_registry", "retraining_jobs"}
        assert pat_tables == {"patients", "predictions", "migration_requests"}
        assert log_tables == {"events", "resource_samples"}
        assert cred_tables.isdisjoint(pat_tables)
        assert cred_tables.isdisjoint(log_tables)
        assert pat_tables.isdisjoint(log_tables)

        with registry.credentials_session_factory() as s_cred:
            s_cred.add(
                User(
                    username="doc1@example.com",
                    display_name="Dr. Rossi",
                    password_hash="argon2-placeholder",
                    role="doctor",
                )
            )
            s_cred.add(
                ModelRegistry(
                    version="v1",
                    path="model/svm_alzheimer_v1.joblib",
                    status="active",
                    metrics={"accuracy": 0.77},
                )
            )
            s_cred.add(RetrainingJob(status="succeeded", triggered_by="admin-1"))
            s_cred.commit()

        with registry.patients_session_factory() as s_pat:
            p = Patient(pseudonym_code="SUBJ-001", doctor_id="doc-1")
            s_pat.add(p)
            s_pat.flush()
            s_pat.add(
                Prediction(
                    patient_id=p.id,
                    doctor_id="doc-1",
                    features={"air_time23": 100.0},
                    prob_p=0.81,
                    predicted_label="P",
                    confidence=0.81,
                    model_version="v1",
                    latency_ms=3.2,
                )
            )
            s_pat.add(MigrationRequest(patient_id=p.id, from_doctor="doc-1", to_doctor="doc-2"))
            s_pat.commit()
    finally:
        registry.dispose()


def test_alembic_migrations_upgrade_head_on_sqlite(tmp_path: Path, monkeypatch) -> None:
    cred_url = f"sqlite:///{tmp_path / 'alembic_cred.db'}"
    pat_url = f"sqlite:///{tmp_path / 'alembic_pat.db'}"
    log_url = f"sqlite:///{tmp_path / 'alembic_log.db'}"

    monkeypatch.setenv("CREDENTIALS_DB_URL", cred_url)
    monkeypatch.setenv("PATIENTS_DB_URL", pat_url)
    monkeypatch.setenv("LOG_DB_URL", log_url)

    for section, url in (("credentials", cred_url), ("patients", pat_url), ("log", log_url)):
        cfg = Config("alembic.ini", ini_section=section)
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")

    settings = Settings(
        _env_file=None,
        app_env="test",
        credentials_db_url=cred_url,
        patients_db_url=pat_url,
        log_db_url=log_url,
    )
    reg = create_db_registry(settings)
    try:
        assert {"users", "model_registry", "retraining_jobs"}.issubset(
            set(inspect(reg.credentials_engine).get_table_names())
        )
        assert {"patients", "predictions", "migration_requests"}.issubset(
            set(inspect(reg.patients_engine).get_table_names())
        )
        assert {"events", "resource_samples"}.issubset(
            set(inspect(reg.log_engine).get_table_names())
        )
    finally:
        reg.dispose()


def test_log_repository_is_append_only(tmp_path: Path) -> None:
    public_methods = [m for m in dir(LogRepository) if not m.startswith("_")]
    assert not any("update" in m or "delete" in m for m in public_methods)

    settings = Settings(
        _env_file=None,
        app_env="test",
        credentials_db_url=f"sqlite:///{tmp_path / 'c.db'}",
        patients_db_url=f"sqlite:///{tmp_path / 'p.db'}",
        log_db_url=f"sqlite:///{tmp_path / 'l.db'}",
    )
    reg = create_db_registry(settings)
    try:
        reg.create_all_tables()
        with reg.log_session_factory() as session:
            repo = LogRepository(session)
            ev = repo.insert_event(
                level="INFO",
                event_type="startup",
                instance_id="test-1",
                details={"ok": True},
            )
            sample = repo.insert_resource_sample(
                instance_id="test-1",
                in_flight_requests=0,
                status="ready",
                model_version="v1",
            )
            rows, total = repo.query_events()
            samples = repo.query_resource_samples()
            assert total == 1
            assert rows[0].id == ev.id
            assert len(samples) == 1
            assert samples[0].id == sample.id
    finally:
        reg.dispose()


def test_model_bundle_loads_and_matches_notebook_prob_p() -> None:
    """Verify joblib bundle loads cleanly in Python 3.12 and matches notebook test split prob_P."""
    from sklearn.model_selection import train_test_split

    bundle_path = Path("model/svm_alzheimer_v1.joblib")
    dataset_path = Path("dataset/data.csv")
    assert bundle_path.exists()
    assert dataset_path.exists()

    bundle = joblib.load(bundle_path)
    required_keys = {
        "model_version",
        "created_at",
        "pipeline",
        "selected_tasks",
        "input_columns",
        "label_mapping",
        "positive_label",
        "threshold",
        "best_params",
        "cv_metrics",
        "nested_cv_metrics",
        "test_metrics",
        "versions",
    }
    assert required_keys.issubset(bundle.keys())

    # Replicate notebook 70/30 stratified subject split (SEED=42) and check test_metrics parity
    df = pd.read_csv(dataset_path)
    subject_df = df.groupby("ID", as_index=False)["class"].first()
    _, test_ids = train_test_split(
        subject_df["ID"],
        test_size=0.30,
        stratify=subject_df["class"],
        random_state=42,
    )
    test_df = df[df["ID"].isin(set(test_ids))].sort_index()
    expected_cols = bundle["input_columns"]

    # Notebook predict_from_bundle logic on row 0 vs batch evaluation on full test set
    batch_probs = bundle["pipeline"].predict_proba(test_df[expected_cols].astype(float))[:, 1]
    single_x = pd.DataFrame([test_df.iloc[0][expected_cols].to_dict()])[expected_cols].astype(float)
    single_prob = float(bundle["pipeline"].predict_proba(single_x)[:, 1][0])

    assert abs(single_prob - float(batch_probs[0])) < 1e-9

    # Verify accuracy against saved bundle test_metrics within 1e-9
    y_true = (test_df["class"] == "P").astype(int).to_numpy()
    y_pred = (batch_probs >= bundle["threshold"]).astype(int)
    accuracy = float(np.mean(y_pred == y_true))
    assert abs(accuracy - float(bundle["test_metrics"]["accuracy"])) < 1e-9
