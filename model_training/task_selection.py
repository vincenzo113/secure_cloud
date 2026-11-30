# GOAL:
# Task selection (unit = whole task, 18 features): rank the 25 tasks by their single-task ROC-AUC and keep
# the top k, with k chosen by repeated cross-validation. A nested CV gives an honest estimate of the whole
# procedure (task selection + SVM tuning).
#
# EXPLANATION:
# Every score is a CV score of make_sel_model() (StandardScaler + linear SVM inside a Pipeline), so the
# scaler is fitted on the training part of each fold only. select_tasks() looks only at the data it is
# given: in the nested CV it runs inside the training part of every outer fold.

import logging

import numpy as np
import pandas as pd
from sklearn.model_selection import RepeatedStratifiedKFold, StratifiedKFold, cross_val_score, cross_validate

import config
from data import cols_of
from evaluation import compute_metrics
from svm_model import get_scoring, make_sel_model, tune_svm

log = logging.getLogger(__name__)


def _cv(seed):
    return StratifiedKFold(n_splits=config.N_FOLDS, shuffle=True, random_state=seed)


# --- 1. Metrics of every task alone ---
def single_task_scores(X, y, task_cols, seed=config.SEED):
    """All CV metrics of every task alone, sorted by ROC-AUC (rank 1 = best)."""
    rows = []
    for t in task_cols:
        r = cross_validate(make_sel_model(), X[cols_of([t], task_cols)], y, cv=_cv(seed), scoring=get_scoring())
        rows.append({"task": t, **{m: r[f"test_{m}"].mean() for m in config.CV_SCORING},
                     "roc_auc_std": r["test_roc_auc"].std()})
    single = pd.DataFrame(rows).set_index("task")
    single = single.loc[sorted(single.index, key=lambda t: (-single.loc[t, "roc_auc"], t))]
    single["rank"] = np.arange(1, len(single) + 1)
    return single


# --- 2. Top-k selection ---
def select_tasks(X, y, task_cols, seed=config.SEED, single=None):
    """Returns (selected tasks, single-task table, {k: repeated-CV ROC-AUC})."""
    if single is None:
        single = single_task_scores(X, y, task_cols, seed)
    ranked = single.index.tolist()
    cv = RepeatedStratifiedKFold(n_splits=config.N_FOLDS, n_repeats=config.TOPK_REPEATS, random_state=seed)
    curve = {k: float(cross_val_score(make_sel_model(), X[cols_of(ranked[:k], task_cols)], y, cv=cv,
                                      scoring="roc_auc").mean()) for k in config.TOPK_GRID}
    k_best = max(config.TOPK_GRID, key=lambda k: (round(curve[k], 6), -k))   # ties -> fewer tasks
    return ranked[:k_best], single, curve


# --- 3. Nested CV: honest estimate of selection + tuning ---
def nested_cv(X, y, cv, task_cols):
    """Task selection and SVM grid search repeated from scratch inside every outer training fold."""
    rows = []
    for i, (tr, va) in enumerate(cv.split(X, y)):
        Xtr, ytr, Xva, yva = X.iloc[tr], y.iloc[tr], X.iloc[va], y.iloc[va]
        seed_i = config.SEED + i + 1
        tasks, _, _ = select_tasks(Xtr, ytr, task_cols, seed_i)
        cols = cols_of(tasks, task_cols)
        logging.disable(logging.INFO)                      # silence tune_svm inside the loop
        gs, best, _ = tune_svm(Xtr[cols], ytr, _cv(seed_i))
        logging.disable(logging.NOTSET)
        m = compute_metrics(yva, gs.predict(Xva[cols]), gs.decision_function(Xva[cols]))
        rows.append({"fold": i + 1, "n_tasks": len(tasks), "tasks": tasks, "params": best["params"], **m})
        log.info("fold %d: %2d tasks %s  acc=%.3f  auc=%.3f", i + 1, len(tasks), tasks, m["accuracy"], m["roc_auc"])
    return pd.DataFrame(rows).set_index("fold")
