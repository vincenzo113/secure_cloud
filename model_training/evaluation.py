# GOAL:
# Metrics, reports and figures. The console report of a model follows the reference notebook
# (Accuracy x100, Training Time, classification_report, confusion-matrix heatmap); the metric set and
# the uncertainty estimates follow WP1 (accuracy, balanced accuracy, precision, recall, F1, ROC-AUC,
# Wilson 95% interval on the hold-out).
#
# EXPLANATION:
# Predictions come from svc.predict (decision_function > 0) and ROC-AUC from decision_function, the same
# quantities GridSearchCV uses in CV. Figures are written to results/figures (non-interactive backend).

import logging

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.metrics import (accuracy_score, balanced_accuracy_score, classification_report, confusion_matrix,
                             f1_score, precision_score, recall_score, roc_auc_score)

import config

log = logging.getLogger(__name__)
sns.set_style("whitegrid")


# --- 1. Metrics ---
def compute_metrics(y_true, y_pred, score):
    """WP1 metric set; `score` is any continuous score increasing with the positive class."""
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel()
    return {"accuracy": accuracy_score(y_true, y_pred), "balanced_accuracy": balanced_accuracy_score(y_true, y_pred),
            "precision": precision_score(y_true, y_pred, zero_division=0), "recall": recall_score(y_true, y_pred),
            "specificity": tn / (tn + fp) if tn + fp else np.nan, "f1": f1_score(y_true, y_pred),
            "roc_auc": roc_auc_score(y_true, score), "tp": int(tp), "fn": int(fn), "tn": int(tn), "fp": int(fp)}


def evaluate_model(model, X, y):
    """Predictions + metrics of a fitted pipeline."""
    y_pred = model.predict(X)
    return y_pred, compute_metrics(y, y_pred, model.decision_function(X))


def wilson(k, n, z=1.96):
    """Wilson 95% confidence interval for a proportion k/n."""
    p = k / n
    den = 1 + z ** 2 / n
    c = (p + z ** 2 / (2 * n)) / den
    h = z * np.sqrt(p * (1 - p) / n + z ** 2 / (4 * n ** 2)) / den
    return c - h, c + h


# --- 2. Console report (style of the reference notebook) ---
def report_model(name, y_true, y_pred, elapsed, fig_name, time_label="Training Time"):
    """Print Accuracy / Training Time / Classification Report and save the confusion-matrix heatmap."""
    log.info("--- %s ---", name)
    log.info("Accuracy: %s", accuracy_score(y_true, y_pred) * 100)
    log.info("%s: %s", time_label, elapsed)
    log.info("Classification Report:\n%s", classification_report(y_true, y_pred, target_names=config.CLASS_NAMES))
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    plt.figure()
    sns.heatmap(cm, annot=True, fmt="d", cmap="Blues", xticklabels=config.CLASS_NAMES, yticklabels=config.CLASS_NAMES)
    plt.xlabel("Predicted")
    plt.ylabel("Actual")
    plt.title(f"Confusion Matrix of {name}")
    plt.tight_layout()
    _save(fig_name)
    return cm


def performance_table(rows):
    """Final comparison table, sorted by F1 as in the reference notebook (values x100 when printed)."""
    df = pd.DataFrame(rows).set_index("Model").sort_values(by="F1-Score", ascending=False)
    log.info("--- Final Model Performance Comparison ---\n%s", (df * 100).round(2).to_string())
    plt.figure(figsize=(10, 4))
    sns.barplot(x=df["F1-Score"] * 100, y=df.index, palette="viridis", hue=df.index, legend=False)
    plt.title("Final Model F1-Score Comparison (hold-out)", fontsize=14)
    plt.xlabel("F1-Score (%)")
    plt.ylabel("Model")
    plt.tight_layout()
    _save("f1_comparison.png")
    return df


# --- 3. Task-selection figures (as in WP1) ---
def plot_single_tasks(single):
    m = config.SEL_METRIC
    fig, ax = plt.subplots(figsize=(11, 3.4))
    pos = np.arange(len(single))
    ax.bar(pos, single[m], yerr=single["std"], capsize=2, color="C0")
    ax.set_xticks(pos, [str(t) for t in single.index])
    ax.axhline(config.CHANCE, ls="--", c="grey", lw=1)
    ax.set_ylim(0.3, 1.0)
    ax.set_xlabel("task (sorted by score)")
    ax.set_ylabel(f"CV {m} (task alone)")
    ax.set_title("Score of every task alone - development set, 5-fold CV")
    plt.tight_layout()
    _save("single_task_scores.png")


def plot_greedy_path(history, k_sel):
    m = config.SEL_METRIC
    fig, ax = plt.subplots(figsize=(11, 3.8))
    h = history
    ax.plot(h.index, h[m], "-", c="grey", lw=1, zorder=1)
    ax.fill_between(h.index, h[m] - h["std"], h[m] + h["std"], color="grey", alpha=0.12, label="+/- 1 std across folds")
    ax.scatter(h.index[:k_sel], h[m].iloc[:k_sel], c="C3", s=40, zorder=3, label="selected tasks")
    ax.scatter(h.index[k_sel:], h[m].iloc[k_sel:], c="lightgrey", edgecolors="grey", s=30, zorder=2,
               label="later steps (discarded)")
    for k, row in h.iterrows():
        ax.annotate(str(int(row["task"])), (k, row[m]), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=7)
    ax.axvline(k_sel, ls="--", c="C3", lw=1)
    ax.axhline(config.CHANCE, ls="--", c="grey", lw=0.8)
    ax.set_xticks(h.index)
    ax.set_xlabel("number of tasks")
    ax.set_ylabel(f"cumulative CV {m}")
    ax.set_title(f"Greedy forward: cumulative score (label = task added); {k_sel} tasks selected")
    ax.legend(fontsize=8, loc="lower right")
    plt.tight_layout()
    _save("greedy_path.png")


def plot_topk_curve(k_curve, k_sel):
    fig, ax = plt.subplots(figsize=(7, 3.4))
    ks, vals = list(k_curve), list(k_curve.values())
    ax.plot(ks, vals, "o-", c="C0")
    ax.axvline(k_sel, ls="--", c="C3", lw=1, label=f"chosen k = {k_sel}")
    ax.set_xticks(ks)
    ax.set_xlabel("k (top tasks by single-task ROC-AUC)")
    ax.set_ylabel("repeated CV ROC-AUC")
    ax.set_title("Top-k task selection: choice of k")
    ax.legend(fontsize=8)
    plt.tight_layout()
    _save("topk_curve.png")


def plot_redundancy(redund, selected):
    fig, ax = plt.subplots(figsize=(10, 8.5))
    sns.heatmap(redund, cmap="RdBu_r", vmin=-1, vmax=1, annot=True, fmt=".1f", annot_kws={"size": 6},
                square=True, cbar_kws={"shrink": 0.7}, ax=ax)
    for lab in ax.get_xticklabels() + ax.get_yticklabels():
        lab.set_fontweight("bold" if int(lab.get_text()) in selected else "normal")
    ax.set_title("Correlation between out-of-fold scores of the per-task classifiers (bold = selected)")
    plt.tight_layout()
    _save("task_redundancy.png")


def plot_stability(stability, selected):
    fig, ax = plt.subplots(figsize=(11, 3))
    pos = np.arange(len(stability))
    ax.bar(pos, stability.values, color="C0",
           edgecolor=["black" if t in selected else "none" for t in stability.index], linewidth=1.5)
    ax.set_xticks(pos, [str(t) for t in stability.index])
    ax.set_ylim(0, 1.05)
    ax.set_xlabel("task")
    ax.set_ylabel("selection frequency")
    ax.set_title("Stability: fraction of outer folds where the task is chosen (black border = selected)")
    plt.tight_layout()
    _save("task_stability.png")


def _save(name):
    config.FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    plt.savefig(config.FIGURES_DIR / name, dpi=110)
    plt.close("all")
