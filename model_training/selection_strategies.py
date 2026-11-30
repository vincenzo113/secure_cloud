# GOAL:
# Alternative task-selection strategies (unit = whole task, 18 features) that can replace the plain greedy
# forward search of WP1, and a nested-CV procedure to compare them honestly on the development set.
#
# EXPLANATION:
# Every strategy is a function (X, y, task_cols, seed) -> list of tasks that looks ONLY at the data it is
# given. In the comparison it is run inside the training part of every outer fold, followed by the SVM grid
# search on the chosen tasks, and scored on the outer validation fold: the estimate covers the whole
# procedure "select tasks + tune SVM + fit". The hold-out set is never used here.
#
# Strategies:
#   forward_acc     WP1 greedy forward, accuracy, 5-fold CV, MIN_GAIN / PATIENCE (baseline)
#   forward_auc     same, ROC-AUC as criterion (smoother than accuracy on ~94 subjects)
#   forward_auc_rep same as forward_auc with repeated 5-fold CV (3 repeats): less noisy scores
#   backward_auc    backward elimination from all 25 tasks with repeated-CV ROC-AUC; keeps the smallest set
#                   whose score is within SE_TOL of the best set on the path
#   topk_auc        filter: rank tasks by their single-task ROC-AUC, choose k by repeated-CV ROC-AUC
#   stability       greedy forward_auc on N_SUBSAMPLES random 80% subsamples, keep tasks chosen in >= 50%

import logging
import time

import numpy as np
import pandas as pd
from joblib import Parallel, delayed
from sklearn.model_selection import RepeatedStratifiedKFold, StratifiedKFold, StratifiedShuffleSplit, cross_val_score

import config
from data import cols_of
from svm_model import make_sel_model, tune_svm
from evaluation import compute_metrics

log = logging.getLogger(__name__)

N_REPEATS = 3          # repeats of the inner 5-fold CV for the *_rep / backward / topk strategies
TOPK_GRID = [3, 5, 8, 10, 12, 15, 20]
SE_TOL = 0.005         # backward: smallest set with score >= best - SE_TOL
N_SUBSAMPLES = 10      # stability selection
STAB_THRESHOLD = 0.5


# --- 1. Building blocks ---
def _cv(seed, repeats=1):
    if repeats == 1:
        return StratifiedKFold(n_splits=config.N_FOLDS, shuffle=True, random_state=seed)
    return RepeatedStratifiedKFold(n_splits=config.N_FOLDS, n_repeats=repeats, random_state=seed)


def _score(tasks, X, y, task_cols, cv, metric):
    return cross_val_score(make_sel_model(), X[cols_of(tasks, task_cols)], y, cv=cv, scoring=metric).mean()


def forward(X, y, task_cols, cv, metric, min_gain=config.MIN_GAIN, patience=config.PATIENCE):
    """WP1 greedy forward with early stop; returns the accepted tasks."""
    path, remaining, accepted = [], list(task_cols), []
    best, bad = config.CHANCE, 0
    while remaining:
        scores = {t: _score(path + [t], X, y, task_cols, cv, metric) for t in remaining}
        t_best = max(remaining, key=lambda t: (round(scores[t], 6), -t))
        path.append(t_best)
        remaining.remove(t_best)
        if scores[t_best] - best >= min_gain:
            best, bad, accepted = scores[t_best], 0, list(path)
        else:
            bad += 1
            if bad >= patience:
                break
    return accepted


# --- 2. Strategies ---
def forward_acc(X, y, task_cols, seed):
    return forward(X, y, task_cols, _cv(seed), "accuracy")


def forward_auc(X, y, task_cols, seed):
    return forward(X, y, task_cols, _cv(seed), "roc_auc")


def forward_auc_rep(X, y, task_cols, seed):
    return forward(X, y, task_cols, _cv(seed, N_REPEATS), "roc_auc")


def backward_auc(X, y, task_cols, seed):
    """Remove, one at a time, the task whose removal gives the best score; full path 25 -> 1."""
    cv = _cv(seed, N_REPEATS)
    current = list(task_cols)
    path = [(list(current), _score(current, X, y, task_cols, cv, "roc_auc"))]
    while len(current) > 1:
        scores = {t: _score([u for u in current if u != t], X, y, task_cols, cv, "roc_auc") for t in current}
        t_out = max(current, key=lambda t: (round(scores[t], 6), t))
        current.remove(t_out)
        path.append((list(current), scores[t_out]))
    best = max(s for _, s in path)
    return min((tasks for tasks, s in path if s >= best - SE_TOL), key=len)


def topk_path(X, y, task_cols, seed):
    """Ranking of the tasks by single-task ROC-AUC and repeated-CV ROC-AUC of every top-k set in TOPK_GRID."""
    cv = _cv(seed, N_REPEATS)
    single = {t: _score([t], X, y, task_cols, _cv(seed), "roc_auc") for t in task_cols}
    ranked = sorted(task_cols, key=lambda t: (-single[t], t))
    scores = {k: _score(ranked[:k], X, y, task_cols, cv, "roc_auc") for k in TOPK_GRID}
    k_best = max(TOPK_GRID, key=lambda k: (round(scores[k], 6), -k))   # ties -> fewer tasks
    return ranked, single, scores, k_best


def topk_auc(X, y, task_cols, seed):
    ranked, _, _, k_best = topk_path(X, y, task_cols, seed)
    return ranked[:k_best]


def stability(X, y, task_cols, seed):
    splitter = StratifiedShuffleSplit(n_splits=N_SUBSAMPLES, train_size=0.8, random_state=seed)
    counts = pd.Series(0, index=list(task_cols))
    for i, (idx, _) in enumerate(splitter.split(X, y)):
        sel = forward(X.iloc[idx], y.iloc[idx], task_cols, _cv(seed + i), "roc_auc")
        counts[sel] += 1
    freq = counts / N_SUBSAMPLES
    chosen = freq[freq >= STAB_THRESHOLD].sort_values(ascending=False).index.tolist()
    return chosen or [int(freq.idxmax())]


def all_tasks(X, y, task_cols, seed):
    """Reference only (no selection): not eligible as final strategy, the project requires task selection."""
    return list(task_cols)


STRATEGIES = {"all25_reference": all_tasks, "forward_acc": forward_acc, "forward_auc": forward_auc, "forward_auc_rep": forward_auc_rep,
              "backward_auc": backward_auc, "topk_auc": topk_auc, "stability": stability}


# --- 3. Honest comparison: repeated nested CV on the development set ---
def _outer_fold(name, X, y, task_cols, tr, va, seed):
    Xtr, ytr, Xva, yva = X.iloc[tr], y.iloc[tr], X.iloc[va], y.iloc[va]
    start = time.time()
    tasks = STRATEGIES[name](Xtr, ytr, task_cols, seed)
    cols = cols_of(tasks, task_cols)
    logging.disable(logging.INFO)                       # silence tune_svm inside the loop
    gs, best, _ = tune_svm(Xtr[cols], ytr, _cv(seed))   # SVM grid search inside the outer training part
    logging.disable(logging.NOTSET)
    m = compute_metrics(yva, gs.predict(Xva[cols]), gs.decision_function(Xva[cols]))
    return {"strategy": name, "seed": seed, "n_tasks": len(tasks), "tasks": tasks, "params": best["params"],
            "time_s": time.time() - start, **m}


def compare_strategies(X, y, task_cols, names=None, outer_repeats=2, n_jobs=-1):
    """Repeated nested CV: outer_repeats x 5 outer folds, every strategy on the same outer folds."""
    names = names or list(STRATEGIES)
    jobs = []
    for r in range(outer_repeats):
        outer = StratifiedKFold(n_splits=config.N_FOLDS, shuffle=True, random_state=config.SEED + 100 * r)
        for i, (tr, va) in enumerate(outer.split(X, y)):
            jobs += [(n, tr, va, config.SEED + 100 * r + i + 1) for n in names]
    rows = Parallel(n_jobs=n_jobs)(delayed(_outer_fold)(n, X, y, task_cols, tr, va, s) for n, tr, va, s in jobs)
    folds = pd.DataFrame(rows)
    summary = folds.groupby("strategy").agg(
        accuracy=("accuracy", "mean"), accuracy_std=("accuracy", "std"), roc_auc=("roc_auc", "mean"),
        f1=("f1", "mean"), precision=("precision", "mean"), recall=("recall", "mean"),
        n_tasks=("n_tasks", "mean"), time_s=("time_s", "mean")).sort_values(["accuracy", "roc_auc"], ascending=False)
    return summary, folds
