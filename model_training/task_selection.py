# GOAL:
# Task selection (unit = whole task, 18 features): single-task scores, the WP1 greedy forward search,
# the final selection with config.SELECTION_STRATEGY (default top-k by ROC-AUC, chosen with the repeated
# nested CV of compare_selection.py), redundancy between tasks, nested CV (honest estimate and stability)
# and a table explaining why each task was selected or excluded.
#
# EXPLANATION:
# Every score is a StratifiedKFold CV score of make_sel_model() (scaler + classifier inside a Pipeline),
# so the scaler is fitted on the training part of each fold only. The greedy search starts from the empty
# set (score = CHANCE), adds at every step the task with the best CV score (tie-break: other metric, then
# lowest task id) and accepts the step when the gain over the best accepted set is >= MIN_GAIN. After
# PATIENCE consecutive non-accepted steps the search stops and keeps the last accepted set. The full path
# is computed anyway (for the plots): greedy choices do not depend on the stop point, so applying
# stopping_point() to the full path gives exactly the same selection as the early-stopped search.

import logging
import time

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score, roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict, cross_validate

import config
from data import cols_of
import selection_strategies as ss
from svm_model import get_scoring, make_sel_model, tune_svm

log = logging.getLogger(__name__)

OTHER = "roc_auc" if config.SEL_METRIC == "accuracy" else "accuracy"


# --- 1. CV score of a set of tasks ---
def cv_eval(tasks, X, y, cv, task_cols, model_fn=make_sel_model):
    """Mean (and std of SEL_METRIC) of every CV_SCORING metric for the columns of `tasks`."""
    r = cross_validate(model_fn(), X[cols_of(tasks, task_cols)], y, cv=cv, scoring=get_scoring())
    out = {m: r[f"test_{m}"].mean() for m in config.CV_SCORING}
    out["std"] = r[f"test_{config.SEL_METRIC}"].std()
    return out


def oof_scores(tasks, X, y, cv, task_cols):
    """Out-of-fold continuous scores (decision_function for SVM, probability for LogReg)."""
    model = make_sel_model()
    method = "decision_function" if hasattr(model, "decision_function") else "predict_proba"
    s = cross_val_predict(model, X[cols_of(tasks, task_cols)], y, cv=cv, method=method)
    return s if s.ndim == 1 else s[:, 1]


# --- 2. Single-task scores (metrics per task) ---
def single_task_scores(X, y, cv, task_cols):
    """Every task alone (18 features): all CV metrics + OOF scores used for the redundancy matrix."""
    rows, oof = [], {}
    for t in task_cols:
        s = cv_eval([t], X, y, cv, task_cols)
        oof[t] = oof_scores([t], X, y, cv, task_cols)
        rows.append({"task": t, **{m: s[m] for m in config.CV_SCORING}, "std": s["std"]})
    single = pd.DataFrame(rows).set_index("task").sort_values([config.SEL_METRIC, OTHER], ascending=False)
    single["rank"] = np.arange(1, len(single) + 1)
    return single, pd.DataFrame(oof, index=X.index)


# --- 3. Greedy forward selection ---
def stopping_point(scores, min_gain=config.MIN_GAIN, patience=config.PATIENCE, base=config.CHANCE):
    """Number of accepted tasks given the greedy path of scores."""
    best, best_k, bad = base, 0, 0
    for k, s in enumerate(scores, 1):
        if s - best >= min_gain:
            best, best_k, bad = s, k, 0
        else:
            bad += 1
            if bad >= patience:
                break
    return best_k


def greedy_forward(X, y, cv, task_cols, early_stop=True, verbose=False):
    """Returns (history, candidates): one row per step and one row per evaluated candidate."""
    metric = config.SEL_METRIC
    path, remaining, hist, cand = [], list(task_cols), [], []
    best, prev, bad = config.CHANCE, config.CHANCE, 0
    while remaining:
        scores = {t: cv_eval(path + [t], X, y, cv, task_cols) for t in remaining}
        t_best = max(remaining, key=lambda t: (round(scores[t][metric], 6), round(scores[t][OTHER], 6), -t))
        cand += [{"step": len(path) + 1, "task": t, "score": s[metric], "gain_vs_best": s[metric] - best}
                 for t, s in scores.items()]
        s = scores[t_best]
        gain = s[metric] - best
        accepted = gain >= config.MIN_GAIN
        path.append(t_best)
        remaining.remove(t_best)
        hist.append({"step": len(path), "task": t_best, **{m: s[m] for m in config.CV_SCORING}, "std": s["std"],
                     "marginal_gain": s[metric] - prev, "gain_vs_best": gain, "accepted": accepted})
        if verbose:
            log.info("step %2d  +task %2d  %s=%.3f  gain=%+.3f  %s", len(path), t_best, metric, s[metric], gain,
                     "OK" if accepted else "-")
        prev = s[metric]
        if accepted:
            best, bad = s[metric], 0
        else:
            bad += 1
            if early_stop and bad >= config.PATIENCE:
                break
    return pd.DataFrame(hist).set_index("step"), pd.DataFrame(cand)


def select_tasks(history):
    """Selected tasks (in order of entry) from a greedy history."""
    k = stopping_point(history[config.SEL_METRIC].tolist())
    return history["task"].iloc[:k].tolist()


# --- 4. Selection with the configured strategy ---
def select_with_strategy(X, y, task_cols, seed):
    """Final task set from config.SELECTION_STRATEGY, using only (X, y)."""
    if config.SELECTION_STRATEGY == "forward_acc":          # exact WP1 greedy (tie-break on ROC-AUC)
        cv = StratifiedKFold(n_splits=config.N_FOLDS, shuffle=True, random_state=seed)
        return select_tasks(greedy_forward(X, y, cv, task_cols, early_stop=True)[0])
    return ss.STRATEGIES[config.SELECTION_STRATEGY](X, y, task_cols, seed)


# --- 5. Nested CV: honest estimate and stability ---
def nested_cv(X, y, cv, task_cols):
    """Selection strategy + SVM grid search repeated from scratch inside the training part of every outer fold.

    The estimate therefore covers the whole procedure used for the final model (select tasks, tune C /
    kernel / gamma, fit). The same is done with all 25 tasks as reference.
    """
    rows, sets = [], []
    all_tasks = list(task_cols)
    for i, (tr, va) in enumerate(cv.split(X, y)):
        Xtr, ytr, Xva, yva = X.iloc[tr], y.iloc[tr], X.iloc[va], y.iloc[va]
        seed_i = config.SEED + i + 1
        tasks_i = select_with_strategy(Xtr, ytr, task_cols, seed_i)
        sets.append(tasks_i)
        row = {"fold": i + 1, "n_task": len(tasks_i), "tasks": tasks_i}
        for name, tasks in (("selected", tasks_i), ("all25", all_tasks)):
            cols = cols_of(tasks, task_cols)
            logging.disable(logging.INFO)
            m, best, _ = tune_svm(Xtr[cols], ytr, StratifiedKFold(config.N_FOLDS, shuffle=True, random_state=seed_i))
            logging.disable(logging.NOTSET)
            pred = m.predict(Xva[cols])
            score = m.decision_function(Xva[cols])
            row[f"params_{name}"] = best["params"]
            row[f"acc_{name}"] = accuracy_score(yva, pred)
            row[f"precision_{name}"] = precision_score(yva, pred, zero_division=0)
            row[f"recall_{name}"] = recall_score(yva, pred)
            row[f"f1_{name}"] = f1_score(yva, pred)
            row[f"auc_{name}"] = roc_auc_score(yva, score)
        rows.append(row)
        log.info("fold %d: %d task %s  acc=%.3f (all 25: %.3f)", i + 1, len(tasks_i), tasks_i,
                 row["acc_selected"], row["acc_all25"])
    nested = pd.DataFrame(rows).set_index("fold")
    stability = pd.Series({t: sum(t in s for s in sets) / len(sets) for t in task_cols}, name="freq")
    return nested, stability


# --- 6. Why a task was selected or not ---
def explain_topk(selected, single, k_curve, redund, stability):
    """Per-task table for the top-k strategy: single-task ROC-AUC rank, cut-off k, redundancy, stability."""
    ranked = single.sort_values(["roc_auc", "accuracy"], ascending=False).index.tolist()
    k = len(selected)
    rows = []
    for t in single.index:
        sel = t in selected
        r = ranked.index(t) + 1
        others = [s for s in selected if s != t]
        j = max(others, key=lambda s: redund.loc[t, s]) if others else None
        rho = redund.loc[t, j] if j is not None else np.nan
        stab = stability[t] if stability is not None else np.nan
        reasons = [f"single-task ROC-AUC rank {r} ({single.loc[t, 'roc_auc']:.3f})",
                   f"inside the top-{k}" if sel else f"outside the top-{k}"]
        if r == k + 1 and k_curve:      # first excluded task: show why the cut-off is at k
            reasons.append("k chosen by repeated CV ROC-AUC: " + ", ".join(f"k={kk}: {v:.3f}" for kk, v in k_curve.items()))
        if not sel and rho >= config.REDUND_HI:
            reasons.append(f"also redundant with task {j} (rho={rho:.2f})")
        if stability is not None and stab <= 0.2 and sel:
            reasons.append("unstable across outer folds")
        if stability is not None and stab >= 0.6 and not sel:
            reasons.append("often chosen in outer folds: narrowly excluded")
        rows.append({"task": t, "selected": sel, "single_auc": single.loc[t, "roc_auc"], "auc_rank": r,
                     "single_accuracy": single.loc[t, "accuracy"], "most_similar_selected": j, "corr": rho,
                     "stability": stab, "reason": "; ".join(reasons)})
    return pd.DataFrame(rows).set_index("task").sort_values("auc_rank")


def explain_selection(selected, single, history, candidates, redund, stability, n_dev):
    """Per-task table: single score, conditional gain, most similar selected task, stability, reason."""
    k_sel = len(selected)
    one_subject = 1 / n_dev
    cond = (candidates[candidates["step"] == k_sel + 1].set_index("task")["gain_vs_best"]
            if k_sel < len(single) else pd.Series(dtype=float))
    rows = []
    for t in single.index:
        sel = t in selected
        others = [s for s in selected if s != t]
        j = max(others, key=lambda s: redund.loc[t, s]) if others else None
        rho = redund.loc[t, j] if j is not None else np.nan
        gain = history.set_index("task").loc[t, "gain_vs_best"] if sel else cond.get(t, np.nan)
        stab = stability[t] if stability is not None else np.nan
        reasons = []
        if sel:
            reasons.append(f"enters at step {selected.index(t) + 1} with gain {gain:+.3f}")
            if gain <= 2 * one_subject + 1e-9:
                reasons.append("gain of 1-2 subjects: fragile choice")
        else:
            if gain <= 0:
                reasons.append("null/negative conditional gain")
            elif gain < config.MIN_GAIN:
                reasons.append(f"gain below threshold ({gain:+.3f} < {config.MIN_GAIN})")
            if rho >= config.REDUND_HI:
                reasons.append(f"redundant with task {j} (rho={rho:.2f})")
            if single.loc[t, config.SEL_METRIC] < config.WEAK_ALONE:
                reasons.append("poorly informative alone")
            elif not any("redundant" in r for r in reasons):
                reasons.append("informative alone but not complementary")
        if stability is not None and stab <= 0.2 and sel:
            reasons.append("unstable across outer folds")
        if stability is not None and stab >= 0.6 and not sel:
            reasons.append("often chosen in outer folds: narrowly excluded")
        rows.append({"task": t, "selected": sel, "single_score": single.loc[t, config.SEL_METRIC],
                     "single_rank": int(single.loc[t, "rank"]), "gain": gain, "most_similar_selected": j,
                     "corr": rho, "stability": stab, "reason": "; ".join(reasons)})
    return pd.DataFrame(rows).set_index("task").sort_values(["selected", "single_rank"], ascending=[False, True])


def run_task_selection(X, y, cv, task_cols):
    """Full section 5 of WP1. Returns a dict with every table produced."""
    start_time = time.time()
    single, oof = single_task_scores(X, y, cv, task_cols)
    log.info("single-task scores: %.0fs", time.time() - start_time)

    # WP1 greedy forward: always computed (diagnostic plot / tables; final set when strategy = forward_acc)
    start_time = time.time()
    log.info("WP1 greedy forward path (diagnostic):")
    history, candidates = greedy_forward(X, y, cv, task_cols, early_stop=False, verbose=True)
    greedy_selected = select_tasks(history)
    log.info("greedy (full path): %.0fs -> greedy would select %s", time.time() - start_time, greedy_selected)

    k_curve = None
    log.info("selection strategy: %s", config.SELECTION_STRATEGY)
    if config.SELECTION_STRATEGY == "forward_acc":
        selected = greedy_selected
    elif config.SELECTION_STRATEGY == "topk_auc":
        ranked, _, k_curve, k_best = ss.topk_path(X, y, task_cols, config.SEED)
        selected = ranked[:k_best]
        log.info("top-k: repeated %dx5-fold CV ROC-AUC per k: %s -> k = %d", ss.N_REPEATS,
                 {k: round(float(v), 3) for k, v in k_curve.items()}, k_best)
    else:
        selected = select_with_strategy(X, y, task_cols, config.SEED)
    if not selected:
        raise RuntimeError("no task selected: check the selection parameters in config.py")
    k_sel = len(selected)
    cv_sel = cv_eval(selected, X, y, cv, task_cols)
    log.info("%d tasks selected: %s -> %d features", k_sel, selected, k_sel * config.FEATURES_PER_TASK)
    log.info("CV score with the selected tasks (selection model): accuracy %.3f +/- %.3f, ROC-AUC %.3f",
             cv_sel["accuracy"], cv_sel["std"], cv_sel["roc_auc"])

    redund = oof.corr()
    nested, stability = (None, None)
    if config.RUN_NESTED_CV:
        start_time = time.time()
        nested, stability = nested_cv(X, y, cv, task_cols)
        log.info("nested CV: %.0fs", time.time() - start_time)
        log.info("nested accuracy (%s selection + SVM grid search): %.3f +/- %.3f | all 25 tasks: %.3f +/- %.3f",
                 config.SELECTION_STRATEGY, nested["acc_selected"].mean(), nested["acc_selected"].std(),
                 nested["acc_all25"].mean(), nested["acc_all25"].std())

    if k_curve is not None:
        explain = explain_topk(selected, single, k_curve, redund, stability)
    elif config.SELECTION_STRATEGY == "forward_acc":
        explain = explain_selection(selected, single, history, candidates, redund, stability, len(y))
    else:
        explain = explain_topk(selected, single, {}, redund, stability)
    return {"single": single, "oof": oof, "redund": redund, "history": history, "candidates": candidates,
            "selected": selected, "greedy_selected": greedy_selected, "k_curve": k_curve, "nested": nested,
            "stability": stability, "explain": explain}
