"""Retraining job: a separate process, never inside the API.

    python -m app.jobs.retrain --job-id <uuid>     # run a job queued by POST /api/v1/admin/models/retrain
    python -m app.jobs.retrain --next              # run the queued job, if any (Kubernetes CronJob)
    python -m app.jobs.retrain --enqueue           # queue a new job and run it (manual / scheduled use)

Interpreter: the one with requirements-retrain.txt (backend/.venv-retrain), which adds scikit-learn and pandas.

Steps (DECISIONS.md, D4-D6):
1. claim the queued job (atomic UPDATE ... WHERE status = 'queued');
2. read model_training/results/dev_set.csv and holdout_set.csv (inputs, read-only);
3. dataset = dev_set + assessments with a confirmed diagnosis (features + label only, no identifier), minus
   those identical to a hold-out record; no new undersampling or split;
4. redirect in memory every output path of model_training.config to backend/models/<new version>/ and run the
   same pipeline: task selection -> grid search -> refit -> Platt -> export of model.json;
5. evaluate candidate and active model with the service's own NumPy inference on the fixed hold-out: the
   candidate is 'rejected' if it is worse (lower accuracy, or same accuracy and lower ROC-AUC), otherwise it is
   a 'candidate' waiting for the administrator's approval;
6. register version, SHA-256 and metrics in model_versions; mark the job succeeded / failed.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import numpy as np
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.db.engine import app_credentials, build_url, make_engine, retrain_job_engine
from app.db.models_patients import Assessment, ModelVersion, RetrainJob
from app.logging_setup import configure_logging
from app.ml.features import feature_schema
from app.ml.loader import load_active_model
from app.ml.model import artifact_path, load_model
from app.services.operations import OperationsLog

log = logging.getLogger("app.jobs.retrain")

OUTPUT_PATHS = ("RESULTS_DIR", "FIGURES_DIR", "MODEL_PATH", "LOG_PATH", "DEV_PATH", "HOLDOUT_PATH", "DROPPED_PATH")
VERSION_RE = re.compile(r"^v(\d+)$")
# a job 'running' for longer died with its container: above the activeDeadlineSeconds of the CronJob (30 minutes)
STALE_AFTER = timedelta(hours=1)


class RetrainError(RuntimeError):
    pass


# --- pure helpers (unit-tested) ---
def next_version(existing: list[str]) -> str:
    numbers = [int(m.group(1)) for v in existing if (m := VERSION_RE.match(v))]
    return f"v{max(numbers, default=0) + 1}"


def holdout_mask(candidates: np.ndarray, holdout: np.ndarray) -> np.ndarray:
    """True for every candidate row equal (to 1e-12) to some hold-out row."""
    if len(candidates) == 0:
        return np.zeros(0, dtype=bool)
    return np.array([bool(np.isclose(holdout, row, rtol=1e-12, atol=0).all(axis=1).any()) for row in candidates])


@dataclass(frozen=True)
class HoldoutScore:
    accuracy: float
    roc_auc: float


def compare(candidate: HoldoutScore, active: HoldoutScore, eps: float = 1e-12) -> tuple[bool, str]:
    """(accepted, reason). Not worse = higher accuracy, or same accuracy and ROC-AUC not lower."""
    if candidate.accuracy < active.accuracy - eps:
        return False, f"hold-out accuracy {candidate.accuracy:.4f} < active {active.accuracy:.4f}"
    if abs(candidate.accuracy - active.accuracy) <= eps and candidate.roc_auc < active.roc_auc - eps:
        return False, f"same accuracy, ROC-AUC {candidate.roc_auc:.4f} < active {active.roc_auc:.4f}"
    return True, (f"hold-out accuracy {candidate.accuracy:.4f} (active {active.accuracy:.4f}), "
                  f"ROC-AUC {candidate.roc_auc:.4f} (active {active.roc_auc:.4f})")


def holdout_score(model, X_full: np.ndarray, y: np.ndarray) -> HoldoutScore:
    """Score with the service's NumPy inference (the code path that would serve the model)."""
    from sklearn.metrics import roc_auc_score
    preds = model.predict_inputs(X_full[:, model.feature_index])
    y_pred = np.array([1 if p.predicted_class == model.positive_label else 0 for p in preds])
    decision = np.array([p.decision for p in preds])
    return HoldoutScore(accuracy=float((y_pred == y).mean()), roc_auc=float(roc_auc_score(y, decision)))


# --- model_training integration ---
def import_pipeline(model_training_dir: Path):
    """Import the model_training modules (flat imports: `import config`). Nothing there is modified on disk."""
    os.environ.setdefault("MPLBACKEND", "Agg")            # headless: evaluation.py imports matplotlib
    path = str(model_training_dir.resolve())
    if path not in sys.path:
        sys.path.insert(0, path)
    import config
    import data
    import evaluation
    import svm_model
    import task_selection
    return config, data, evaluation, svm_model, task_selection


def redirect_outputs(config, out_dir: Path, version: str) -> dict:
    """Point every output path of model_training.config to out_dir (in memory only); returns the originals."""
    original = {name: getattr(config, name) for name in (*OUTPUT_PATHS, "MODEL_VERSION")}
    config.RESULTS_DIR = out_dir
    config.FIGURES_DIR = out_dir / "figures"
    config.MODEL_PATH = out_dir / "model.json"
    config.LOG_PATH = out_dir / "train.log"
    config.DEV_PATH = out_dir / "dev_set.csv"
    config.HOLDOUT_PATH = out_dir / "holdout_set.csv"
    config.DROPPED_PATH = out_dir / "undersampled_ids.csv"
    config.MODEL_VERSION = version
    return original


def train_candidate(pipeline, train_df, hold_df, out_dir: Path, version: str) -> dict:
    """Same steps as model_training/train_svm.py from section 5 on (no balancing, no split)."""
    import pandas as pd
    config, data, evaluation, svm_model, task_selection = pipeline
    features = data.get_feature_columns(train_df)
    task_cols = data.build_task_map(features)
    X_dev, y_dev = data.to_xy(train_df, features)
    X_hold, y_hold = data.to_xy(hold_df, features)
    cv = data.make_cv()

    selected, single, k_curve = task_selection.select_tasks(X_dev, y_dev, task_cols)
    selected_cols = data.cols_of(selected, task_cols)
    Xd_sel = X_dev[selected_cols]
    gs, best, grid_results = svm_model.tune_svm(Xd_sel, y_dev, cv)
    final_model, train_time = svm_model.fit_final_model(gs, Xd_sel, y_dev)
    platt = svm_model.fit_platt(gs.best_estimator_, Xd_sel, y_dev, cv)
    _, hold = evaluation.evaluate_model(final_model, X_hold[selected_cols], y_hold)

    grid_results.to_csv(config.RESULTS_DIR / "grid_search_results.csv", index=False)
    single.assign(selected=single.index.isin(selected)).to_csv(config.RESULTS_DIR / "single_task_metrics.csv")
    metrics = {"cv_" + m: best[m] for m in config.CV_SCORING}
    metrics["cv_accuracy_std"] = best["std"]
    metrics.update({f"holdout_{k}": float(v) for k, v in hold.items()})
    extra = {"hyperparameters": best["params"],
             "task_selection": {"method": "top-k by single-task ROC-AUC", "k": len(selected),
                                "k_curve_roc_auc": {str(k): v for k, v in k_curve.items()}},
             "training_data": {"set": "development + confirmed diagnoses", "n_subjects": int(len(y_dev)),
                               "file": "dev_set.csv", "seed": config.SEED},
             "evaluation_data": {"set": "hold-out (fixed)", "n_subjects": int(len(y_hold)),
                                 "file": "holdout_set.csv"},
             "versions": {"python": sys.version.split()[0], "pandas": pd.__version__}}
    svm_model.export_model(final_model, platt, selected_cols, selected, metrics, extra,
                           path=out_dir / "model.json")    # explicit: the default is bound at import time

    # the exported JSON must reproduce the sklearn decision function (same check as train_svm.py)
    ck = svm_model.load_model(out_dir / "model.json")
    diff = np.abs(svm_model.decision_from_json(Xd_sel, ck) - final_model.decision_function(Xd_sel)).max()
    if diff > 1e-8:
        raise RetrainError(f"exported model does not reproduce sklearn (max diff {diff:.1e})")
    return {"selected_tasks": [int(t) for t in selected], "hyperparameters": best["params"],
            "train_time_s": round(train_time, 3), "cv_accuracy": best["accuracy"], "cv_roc_auc": best["roc_auc"]}


# --- job ---
class RetrainJobRunner:
    def __init__(self, settings: Settings):
        self.s = settings
        self.engine = retrain_job_engine(settings)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        # operational events go to log_db with the (insert-only) log user; no access to credentials_db
        self.log_engine = None
        self.ops = None
        if settings.log_app_password is not None:
            user, password = app_credentials(settings, "log")
            self.log_engine = make_engine(settings, build_url(settings, settings.log_db_name, user, password),
                                          f"{settings.app_name}:retrain")
            self.ops = OperationsLog(async_sessionmaker(self.log_engine, expire_on_commit=False), "retrain-job")

    async def close(self) -> None:
        await self.engine.dispose()
        if self.log_engine is not None:
            await self.log_engine.dispose()

    async def enqueue(self, requested_by: uuid.UUID) -> uuid.UUID:
        job_id = uuid.uuid4()
        async with self.sessions() as session, session.begin():
            await session.execute(insert(RetrainJob).values(id=job_id, requested_by=requested_by))
        return job_id

    async def next_queued(self) -> uuid.UUID | None:
        """Id of the queued job, or None. First closes a job left 'running' by a killed container: only one job
        at a time can be active, so it would block every later request."""
        async with self.sessions() as session, session.begin():
            stale = await session.execute(update(RetrainJob)
                                          .where(RetrainJob.status == "running",
                                                 RetrainJob.started_at < _now() - STALE_AFTER)
                                          .values(status="failed", finished_at=_now(),
                                                  error="interrupted: the job container was terminated"))
            if stale.rowcount:
                log.warning("stale retraining job closed")
            return (await session.execute(select(RetrainJob.id).where(RetrainJob.status == "queued")
                                          .order_by(RetrainJob.requested_at).limit(1))).scalar_one_or_none()

    async def _claim(self, job_id: uuid.UUID) -> bool:
        async with self.sessions() as session, session.begin():
            claimed = await session.execute(update(RetrainJob)
                                            .where(RetrainJob.id == job_id, RetrainJob.status == "queued")
                                            .values(status="running", started_at=_now()))
            return claimed.rowcount == 1

    async def _finish(self, job_id: uuid.UUID, status: str, version: str | None, error: str | None) -> None:
        async with self.sessions() as session, session.begin():
            await session.execute(update(RetrainJob).where(RetrainJob.id == job_id).values(
                status=status, finished_at=_now(), result_version=version, error=error))

    async def _event(self, event_type: str, level: str = "INFO", **details) -> None:
        if self.ops:
            await self.ops.event(event_type, level, details)

    async def run(self, job_id: uuid.UUID) -> dict:
        if not await self._claim(job_id):
            raise RetrainError(f"job {job_id} is not queued")
        await self._event("retrain_started", job_id=str(job_id))
        started = time.perf_counter()
        try:
            result = await self._run(job_id)
        except Exception as exc:
            message = f"{type(exc).__name__}: {str(exc)[:300]}"
            log.error("retraining failed", extra={"job_id": str(job_id), "error": message,
                                                  "trace": traceback.format_exc(limit=5)})
            await self._finish(job_id, "failed", None, message)
            await self._event("retrain_finished", "ERROR", job_id=str(job_id), status="failed", error=message)
            raise
        await self._finish(job_id, "succeeded", result["version"], None)
        await self._event("retrain_finished", job_id=str(job_id), status="succeeded",
                          duration_s=round(time.perf_counter() - started, 1),
                          **{k: result[k] for k in ("version", "registry_status", "reason")})
        return result

    async def _run(self, job_id: uuid.UUID) -> dict:
        import pandas as pd
        schema = feature_schema()
        active = load_active_model(self.s)                          # verified by hash, as in the service
        pipeline = import_pipeline(self.s.model_training_dir)
        config = pipeline[0]

        # inputs first, from the original (read-only) paths
        dev_df = pd.read_csv(config.DEV_PATH, index_col="index", float_precision="round_trip")
        hold_df = pd.read_csv(config.HOLDOUT_PATH, index_col="index", float_precision="round_trip")
        if list(dev_df.columns[1:-1]) != list(schema.columns):
            raise RetrainError("dev_set.csv columns differ from the feature schema")

        async with self.sessions() as session:
            rows = (await session.execute(
                select(Assessment.features, Assessment.confirmed_class)
                .where(Assessment.confirmed_class.is_not(None),
                       Assessment.feature_schema_version == schema.version))).all()
            existing = list((await session.execute(select(ModelVersion.version))).scalars())
        confirmed = np.array([r[0] for r in rows], dtype=float).reshape(-1, len(schema.columns))
        labels = [r[1] for r in rows]
        in_holdout = holdout_mask(confirmed, hold_df[list(schema.columns)].to_numpy(dtype=float))
        used = confirmed[~in_holdout]
        used_labels = [lab for lab, skip in zip(labels, in_holdout) if not skip]

        store = Path(self.s.model_store_dir)
        on_disk = [p.name for p in store.iterdir() if p.is_dir()] if store.exists() else []
        version = next_version(existing + on_disk + [active.version])   # never reuse a folder of a failed run
        out_dir = store / version
        if out_dir.exists():
            raise RetrainError(f"{out_dir} already exists")
        out_dir.mkdir(parents=True)
        redirect_outputs(config, out_dir, version)

        extra_df = pd.DataFrame(used, columns=list(schema.columns))
        extra_df.insert(0, "ID", [f"confirmed-{i + 1}" for i in range(len(used))])   # no patient identifier
        extra_df["class"] = used_labels
        train_df = pd.concat([dev_df, extra_df], ignore_index=True)
        train_df.to_csv(out_dir / "dev_set.csv", index_label="index")
        log.info("training set", extra={"dev": len(dev_df), "confirmed_used": len(used),
                                        "confirmed_excluded_holdout": int(in_holdout.sum()), "version": version})

        training = train_candidate(pipeline, train_df, hold_df, out_dir, version)

        path = artifact_path(self.s.model_store_dir, version)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        candidate = load_model(path, digest, version).bind_schema(list(schema.columns))   # as the service would
        X_hold = hold_df[list(schema.columns)].to_numpy(dtype=float)
        y_hold = (hold_df[config.LABEL_COLUMN] == config.POSITIVE_LABEL).astype(int).to_numpy()
        cand_score, active_score = holdout_score(candidate, X_hold, y_hold), holdout_score(active, X_hold, y_hold)
        accepted, reason = compare(cand_score, active_score)
        status = "candidate" if accepted else "rejected"

        metrics = {**candidate.metrics,
                   "comparison": {"candidate": cand_score.__dict__, "active": active_score.__dict__,
                                  "active_version": active.version, "accepted": accepted, "reason": reason},
                   "training": {"dev_subjects": len(dev_df), "confirmed_used": len(used),
                                "confirmed_excluded_holdout": int(in_holdout.sum()), **training}}
        (out_dir / "retrain_report.json").write_text(json.dumps(metrics, indent=1, default=str), encoding="utf-8")
        async with self.sessions() as session, session.begin():
            await session.execute(insert(ModelVersion).values(
                version=version, artifact_path=f"{version}/model.json", sha256=digest, status=status,
                metrics=json.loads(json.dumps(metrics, default=str)), parent_version=active.version,
                retrain_job_id=job_id))
        log.info("retraining finished", extra={"version": version, "status": status, "reason": reason})
        return {"version": version, "sha256": digest, "registry_status": status, "reason": reason,
                "artifact": str(path)}


def _now():
    from datetime import UTC, datetime
    return datetime.now(UTC)


async def _main(args) -> int:
    settings = Settings()
    configure_logging(settings.log_level, "retrain-job")
    runner = RetrainJobRunner(settings)
    try:
        if args.next:
            job_id = await runner.next_queued()
            if job_id is None:
                log.info("no queued retraining job")
                return 0
        else:
            job_id = uuid.UUID(args.job_id) if args.job_id else await runner.enqueue(uuid.UUID(int=0))
        result = await runner.run(job_id)
    except Exception as exc:
        print(f"retraining failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        await runner.close()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--job-id", help="id of a queued job")
    group.add_argument("--next", action="store_true", help="run the queued job; exit 0 if there is none")
    group.add_argument("--enqueue", action="store_true", help="queue a new job and run it now")
    sys.exit(asyncio.run(_main(parser.parse_args())))
