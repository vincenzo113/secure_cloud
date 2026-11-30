# GOAL:
# Everything about the Support Vector Machine: pipeline construction, hyperparameter search (C, kernel,
# gamma) with GridSearchCV, refit of the final model, export to model.json and a NumPy-only predict().
#
# EXPLANATION:
# The SVC is always the last step of a Pipeline whose first step is StandardScaler, so the scaler is
# fitted on the training part of every fold only (no data leakage). The grid and the refit metric come
# from WP1. The exported model.json holds only numbers and strings (no pickle): the web app can load it
# with json.load and recompute the decision function and the Platt probability with NumPy.
# The class is the SVM decision (decision_function > 0, as svc.predict); the confidence shown to the
# neurologist is the Platt probability of that class, which can fall slightly below 0.5 only in the narrow
# band between the SVM boundary (d = 0) and the sigmoid midpoint (d = -b/a).

import json
import logging
import time

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import make_scorer, precision_score
from sklearn.model_selection import GridSearchCV, cross_val_predict
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

import config

log = logging.getLogger(__name__)


# --- 1. Pipelines ---
def build_svm_pipeline(**svc_params):
    """StandardScaler + SVC. predict = sign of decision_function; ROC-AUC uses decision_function.

    SVC(probability=True) is not used: it is deprecated from scikit-learn 1.9 and its internal Platt scaling
    can disagree with predict(). The confidence is calibrated explicitly by fit_platt().
    """
    return Pipeline([("scaler", StandardScaler()), ("clf", SVC(random_state=config.SEED, **svc_params))])


def make_sel_model():
    """Fast, fixed model used inside the greedy task selection (thousands of fits)."""
    if config.SEL_MODEL_NAME == "svm":
        return build_svm_pipeline(**config.SEL_SVM_PARAMS)
    if config.SEL_MODEL_NAME == "logreg":
        return Pipeline([("scaler", StandardScaler()),
                         ("clf", LogisticRegression(C=config.SEL_LOGREG_C, max_iter=5000))])
    raise ValueError(f"Unknown SEL_MODEL_NAME: {config.SEL_MODEL_NAME}")


def sel_model_label():
    if config.SEL_MODEL_NAME == "svm":
        return "SVM(" + ", ".join(f"{k}={v}" for k, v in config.SEL_SVM_PARAMS.items()) + ")"
    return f"LogReg(C={config.SEL_LOGREG_C})"


def get_scoring():
    """CV scorers; precision counts 0 (not a warning) when a fold has no positive prediction."""
    return {m: make_scorer(precision_score, zero_division=0) if m == "precision" else m for m in config.CV_SCORING}


# --- 2. Hyperparameter search ---
def tune_svm(X, y, cv):
    """GridSearchCV over C / kernel / gamma on the given columns, same folds as the selection."""
    gs = GridSearchCV(build_svm_pipeline(), config.SVM_PARAM_GRID, cv=cv, scoring=get_scoring(),
                      refit=config.REFIT_METRIC, n_jobs=config.N_JOBS)
    start_time = time.time()
    gs.fit(X, y)
    log.info("Grid search time: %.1fs (%d configurations x %d folds)", time.time() - start_time,
             len(gs.cv_results_["params"]), cv.get_n_splits())

    r, b = gs.cv_results_, gs.best_index_
    results = pd.DataFrame({"params": [{k.replace("clf__", ""): v for k, v in p.items()} for p in r["params"]],
                            **{f"cv_{m}": r[f"mean_test_{m}"] for m in config.CV_SCORING},
                            **{f"cv_{m}_std": r[f"std_test_{m}"] for m in config.CV_SCORING},
                            "rank": r[f"rank_test_{config.REFIT_METRIC}"]}).sort_values("rank")
    best = {"params": {k.replace("clf__", ""): v for k, v in gs.best_params_.items()},
            **{m: float(r[f"mean_test_{m}"][b]) for m in config.CV_SCORING},
            "std": float(r[f"std_test_{config.REFIT_METRIC}"][b]),
            "fold_scores": [float(r[f"split{i}_test_{config.REFIT_METRIC}"][b]) for i in range(cv.get_n_splits())]}
    log.info("best SVM: %s  %s=%.3f +/- %.3f  roc_auc=%.3f", best["params"], config.REFIT_METRIC,
             best[config.REFIT_METRIC], best["std"], best["roc_auc"])
    return gs, best, results


# --- 3. Final model ---
def fit_final_model(gs, X, y):
    """Refit the best configuration on the whole development set (timed, as in the reference notebook)."""
    model = clone(gs.best_estimator_)
    start_time = time.time()
    model.fit(X, y)
    train_time = time.time() - start_time
    log.info("Final model: %s", model)
    log.info("Training Time: %.4f", train_time)
    return model, train_time


def fit_platt(model, X, y, cv):
    """Platt scaling p(P) = 1 / (1 + exp(-(a * d + b))) fitted on out-of-fold decision values.

    Same idea as libsvm's probability=True (sigmoid on cross-validated decision values), but explicit:
    the scaler + SVC are refitted on the training part of every fold, so no subject is scored by a model
    that saw it. Since a > 0 is expected, P(P) >= 0.5 <=> d >= -b/a, i.e. almost exactly the SVM decision.
    """
    d = cross_val_predict(clone(model), X, y, cv=cv, method="decision_function")
    lr = LogisticRegression(C=1e4, max_iter=1000).fit(d.reshape(-1, 1), y)
    a, b = float(lr.coef_[0, 0]), float(lr.intercept_[0])
    log.info("Platt scaling on out-of-fold decision values: a=%.3f, b=%.3f", a, b)
    return {"a": a, "b": b}


def platt_proba(decision, platt):
    return 1.0 / (1.0 + np.exp(-(platt["a"] * np.asarray(decision) + platt["b"])))


# --- 4. Export to model.json and NumPy-only inference ---
def export_model(model, platt, input_columns, selected_tasks, metrics, extra, path=config.MODEL_PATH):
    """Write a JSON artifact with scaler, SVM parameters, Platt sigmoid, selected tasks/columns and metrics."""
    scaler, clf = model.named_steps["scaler"], model.named_steps["clf"]
    if clf.kernel not in ("linear", "rbf"):
        raise ValueError(f"Export implemented for linear / rbf kernels only, got {clf.kernel}")
    svm = {"type": "SVC", "kernel": clf.kernel, "C": float(clf.C), "intercept": float(clf.intercept_[0]),
           "platt_a": platt["a"], "platt_b": platt["b"]}
    if clf.kernel == "linear":
        svm["coef"] = clf.coef_[0].tolist()      # w = sum(dual_coef * sv): the support vectors are not needed
    else:
        svm.update({"gamma": float(clf._gamma), "support_vectors": clf.support_vectors_.tolist(),
                    "dual_coef": clf.dual_coef_[0].tolist()})
    artifact = {
        "format_version": 1,
        "model_version": config.MODEL_VERSION,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": svm,
        "scaler": {"type": "StandardScaler", "mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist()},
        "selected_tasks": [int(t) for t in selected_tasks],
        "input_columns": list(input_columns),
        "label_mapping": {"0": config.NEGATIVE_LABEL, "1": config.POSITIVE_LABEL},
        "positive_label": config.POSITIVE_LABEL,
        "output": "class = P if decision_function >= 0 (svc.predict), confidence = Platt probability of the predicted class",
        "metrics": metrics,
        **extra,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(artifact, f, indent=1, ensure_ascii=False)
    log.info("saved %s (%.1f KB)", path.name, path.stat().st_size / 1024)
    return artifact


def decision_from_json(X, ck):
    """SVM decision function recomputed from model.json with NumPy only (> 0 -> positive class)."""
    m = ck["model"]
    Xs = (np.asarray(X, dtype=float) - np.array(ck["scaler"]["mean"])) / np.array(ck["scaler"]["scale"])
    if m["kernel"] == "linear":
        return Xs @ np.array(m["coef"]) + m["intercept"]
    sv = np.array(m["support_vectors"])
    sq_dist = (Xs ** 2).sum(1)[:, None] + (sv ** 2).sum(1)[None, :] - 2 * Xs @ sv.T
    return np.exp(-m["gamma"] * sq_dist) @ np.array(m["dual_coef"]) + m["intercept"]


def proba_from_json(X, ck):
    """Platt probability of the positive class."""
    m = ck["model"]
    return platt_proba(decision_from_json(X, ck), {"a": m["platt_a"], "b": m["platt_b"]})


def load_model(path=config.MODEL_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def predict(df_new, model_path=config.MODEL_PATH):
    """Service-side prediction: uses only the saved columns in the saved order, returns class + confidence."""
    ck = load_model(model_path)
    cols = ck["input_columns"]
    missing = [c for c in cols if c not in df_new.columns]
    if missing:
        raise ValueError(f"{len(missing)} required columns are missing, e.g. {missing[:5]}")
    X = df_new[cols].to_numpy(dtype=float)
    if not np.isfinite(X).all():
        raise ValueError("missing or non-numeric values in the required columns")
    d = decision_from_json(X, ck)
    prob = proba_from_json(X, ck)
    is_p = d > 0
    out = pd.DataFrame({"class": np.where(is_p, ck["label_mapping"]["1"], ck["label_mapping"]["0"]),
                        "confidence": np.where(is_p, prob, 1 - prob),
                        "prob_P": prob, "decision": d, "model_version": ck["model_version"]}, index=df_new.index)
    if config.ID_COLUMN in df_new.columns:
        out.insert(0, config.ID_COLUMN, df_new[config.ID_COLUMN].values)
    return out
