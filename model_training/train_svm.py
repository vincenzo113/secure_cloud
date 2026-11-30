# GOAL:
# Train and evaluate an SVM classifier (Alzheimer patients P vs healthy H, DARWIN dataset) with task
# selection, replicating the offline workflow of WP1_model_training with an SVM as final model.
#
# EXPLANATION (sections follow WP1):
#   1. setup (seed, logging, versions)          6. SVM hyperparameter search (C, kernel, gamma)
#   2. load data + task -> column mapping        7. final model: refit on the development set
#   3. class balancing (undersampling)           8. hold-out evaluation (once) + comparison table
#   4. development / hold-out split + CV folds   9. uncertainty of the estimates
#   5. task selection (greedy forward, nested)  10. export model.json + NumPy check, predict() demo
#
# Usage:  python train_svm.py [--data path/to/data.csv] [--no-nested]

import argparse
import logging
import platform
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn
from sklearn.base import clone

import config
import data
import evaluation
import svm_model
import task_selection

log = logging.getLogger("train_svm")


def setup_logging():
    """Console + log file, plain messages (the reference notebook only prints)."""
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout), logging.FileHandler(config.LOG_PATH, mode="w", encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=handlers, force=True)


def section(title):
    log.info("\n%s\n%s", title, "=" * len(title))


def main(args):
    # --- 1. Setup ---
    setup_logging()
    data.set_seed(config.SEED)
    versions = {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
                "scikit-learn": sklearn.__version__}
    log.info("versions: %s | seed: %d", versions, config.SEED)
    if args.no_nested:
        config.RUN_NESTED_CV = False

    # --- 2. Load data and group columns by task ---
    section("2. Load dataset")
    df = data.load_dataset(args.data)
    features = data.get_feature_columns(df)                 # raises if != 450 columns
    task_cols = data.build_task_map(features)
    log.info("%d tasks x %d features = %d features", len(task_cols), config.FEATURES_PER_TASK, len(features))

    # --- 3. Balancing ---
    section("3. Class balancing (undersampling before the split)")
    df_bal, dropped = data.balance_classes(df)
    dropped[[c for c in (config.ID_COLUMN, config.LABEL_COLUMN) if c in dropped]].to_csv(config.DROPPED_PATH, index=False)
    if config.ID_COLUMN in dropped:
        log.info("dropped IDs: %s -> %s", dropped[config.ID_COLUMN].tolist(), config.DROPPED_PATH.name)

    # --- 4. Split and CV folds ---
    section("4. Development / hold-out split")
    dev_df, hold_df = data.split_dev_holdout(df_bal)
    dev_df.to_csv(config.DEV_PATH, index_label="index")
    hold_df.to_csv(config.HOLDOUT_PATH, index_label="index")
    X_dev, y_dev = data.to_xy(dev_df, features)
    X_hold, y_hold = data.to_xy(hold_df, features)
    cv = data.make_cv()
    log.info("CV folds:\n%s", data.fold_table(cv, X_dev, y_dev).to_string())

    # --- 5. Task selection (development set only) ---
    section(f"5. Task selection - strategy {config.SELECTION_STRATEGY}, selection model {svm_model.sel_model_label()}")
    ts = task_selection.run_task_selection(X_dev, y_dev, cv, task_cols)
    selected = ts["selected"]
    selected_cols = data.cols_of(selected, task_cols)
    k_sel = len(selected)

    ts["single"].to_csv(config.RESULTS_DIR / "single_task_metrics.csv")       # metrics per task
    ts["history"].to_csv(config.RESULTS_DIR / "greedy_path.csv")
    ts["candidates"].to_csv(config.RESULTS_DIR / "greedy_candidates.csv", index=False)
    ts["redund"].to_csv(config.RESULTS_DIR / "task_redundancy.csv")
    ts["explain"].to_csv(config.RESULTS_DIR / "task_selection_explain.csv")
    pd.DataFrame({"order": range(1, k_sel + 1), "task": selected,
                  "columns": [", ".join(task_cols[t]) for t in selected]}).to_csv(
        config.RESULTS_DIR / "selected_tasks.csv", index=False)
    if ts["nested"] is not None:
        ts["nested"].to_csv(config.RESULTS_DIR / "nested_cv.csv")
        ts["stability"].to_csv(config.RESULTS_DIR / "task_stability.csv", header=True)
    if ts["k_curve"] is not None:
        pd.Series(ts["k_curve"], name="repeated_cv_roc_auc").rename_axis("k").to_csv(config.RESULTS_DIR / "topk_curve.csv")
        evaluation.plot_topk_curve(ts["k_curve"], k_sel)
    log.info("Single-task metrics (5-fold CV):\n%s", ts["single"].round(3).to_string())
    log.info("Why each task was selected or not:\n%s",
             ts["explain"].drop(columns=["most_similar_selected"]).round(3).to_string())

    evaluation.plot_single_tasks(ts["single"])
    evaluation.plot_greedy_path(ts["history"], len(ts["greedy_selected"]))
    evaluation.plot_redundancy(ts["redund"], selected)
    if ts["stability"] is not None:
        evaluation.plot_stability(ts["stability"], selected)

    # 5.6 all 25 tasks vs selected tasks, same selection model and folds
    cv_all = task_selection.cv_eval(list(task_cols), X_dev, y_dev, cv, task_cols)
    cv_sel = task_selection.cv_eval(selected, X_dev, y_dev, cv, task_cols)
    cmp_cv = {f"selection model - all 25 tasks": {"n_features": len(features), **cv_all},
              f"selection model - {k_sel} selected tasks (non-nested)": {"n_features": len(selected_cols), **cv_sel}}
    if ts["nested"] is not None:
        n = ts["nested"]
        cmp_cv[f"{config.SELECTION_STRATEGY} selection + SVM grid search (nested)"] = {
            "n_features": np.nan, "accuracy": n.acc_selected.mean(), "std": n.acc_selected.std(),
            "precision": n.precision_selected.mean(), "recall": n.recall_selected.mean(),
            "f1": n.f1_selected.mean(), "roc_auc": n.auc_selected.mean()}
    cmp_cv = pd.DataFrame(cmp_cv).T
    cmp_cv.to_csv(config.RESULTS_DIR / "cv_all_vs_selected.csv")
    log.info("CV: all 25 tasks vs selected tasks:\n%s", cmp_cv.round(3).to_string())

    # --- 6. SVM hyperparameter search on the selected tasks ---
    section("6. Support Vector Machine - GridSearchCV (C, kernel, gamma)")
    Xd_sel = X_dev[selected_cols]
    gs, best, grid_results = svm_model.tune_svm(Xd_sel, y_dev, cv)
    grid_results.to_csv(config.RESULTS_DIR / "grid_search_results.csv", index=False)
    log.info("Grid search results:\n%s", grid_results.round(3).to_string(index=False))

    # --- 7. Final model: refit on the whole development set ---
    section("7. Final SVM model v1 - refit on the development set")
    final_model, train_time = svm_model.fit_final_model(gs, Xd_sel, y_dev)
    clf = final_model.named_steps["clf"]
    log.info("support vectors: %d / %d subjects", clf.support_vectors_.shape[0], len(y_dev))
    platt = svm_model.fit_platt(gs.best_estimator_, Xd_sel, y_dev, cv)

    # comparison models (no choice depends on them): same SVM hyperparameters on all 450 features and,
    # when different, the selection model on all 450 features (WP1 compares its selection model on 25 tasks)
    svm_all = clone(gs.best_estimator_)
    start_time = time.time()
    svm_all.fit(X_dev[features], y_dev)
    svm_all_time = time.time() - start_time
    sel_model = svm_model.make_sel_model()
    same_as_final = (config.SEL_MODEL_NAME == "svm" and sel_model.named_steps["clf"].get_params()
                     == gs.best_estimator_.named_steps["clf"].get_params())
    sel_all = None if same_as_final else sel_model.fit(X_dev[features], y_dev)

    # --- 8. Hold-out evaluation (the only place where hold-out labels are used) ---
    section("8. Hold-out evaluation (once)")
    Xh_sel = X_hold[selected_cols]
    pred_hold, hold = evaluation.evaluate_model(final_model, Xh_sel, y_hold)
    evaluation.report_model(f"SVM v1 ({k_sel} selected tasks)", y_hold, pred_hold, train_time, "confusion_matrix_svm.png")
    log.info("TP %d, FN %d, TN %d, FP %d -> %d/%d correct; sensitivity %.3f, specificity %.3f",
             hold["tp"], hold["fn"], hold["tn"], hold["fp"], hold["tp"] + hold["tn"], len(y_hold),
             hold["recall"], hold["specificity"])

    pred_all, hold_all = evaluation.evaluate_model(svm_all, X_hold[features], y_hold)
    evaluation.report_model("SVM (all 25 tasks)", y_hold, pred_all, svm_all_time, "confusion_matrix_svm_all25.png")
    rows = {f"SVM v1 - {k_sel} selected tasks": hold, "SVM - all 25 tasks": hold_all}
    if sel_all is not None:
        rows[f"selection model {svm_model.sel_model_label()} - all 25 tasks"] = \
            evaluation.evaluate_model(sel_all, X_hold[features], y_hold)[1]
    hold_table = pd.DataFrame(rows).T
    hold_table.to_csv(config.RESULTS_DIR / "holdout_metrics.csv")
    log.info("Hold-out metrics:\n%s", hold_table.round(3).to_string())
    evaluation.performance_table([{"Model": name, "F1-Score": r["f1"], "Accuracy": r["accuracy"]}
                                  for name, r in hold_table.iterrows()]).to_csv(
        config.RESULTS_DIR / "performance_comparison.csv")

    # --- 9. Uncertainty (small dataset) ---
    section("9. Variance of the estimates")
    k_ok = hold["tp"] + hold["tn"]
    lo, hi = evaluation.wilson(k_ok, len(y_hold))
    log.info("SVM v1 - CV development: %.3f +/- %.3f (std across %d folds)", best["accuracy"], best["std"], config.N_FOLDS)
    if ts["nested"] is not None:
        log.info("%s selection + SVM grid search - nested CV: %.3f +/- %.3f", config.SELECTION_STRATEGY,
                 ts["nested"].acc_selected.mean(),
                 ts["nested"].acc_selected.std())
    log.info("SVM v1 - hold-out: %.3f, Wilson 95%% CI [%.3f, %.3f]; one error = %.3f", hold["accuracy"], lo, hi,
             1 / len(y_hold))

    # --- 10. Export model.json, NumPy check, predict() demo ---
    section("10. Export model.json")
    metrics = {"cv_" + m: best[m] for m in config.CV_SCORING}
    metrics["cv_accuracy_std"] = best["std"]
    if ts["nested"] is not None:
        metrics["nested_cv_accuracy"] = float(ts["nested"].acc_selected.mean())
    metrics.update({f"holdout_{k}": float(v) for k, v in hold.items()})
    metrics["holdout_accuracy_ci95"] = [float(lo), float(hi)]
    extra = {"hyperparameters": best["params"],
             "task_selection": {"strategy": config.SELECTION_STRATEGY, "model": svm_model.sel_model_label(),
                                **({"k_curve_roc_auc": {str(k): float(v) for k, v in ts["k_curve"].items()}}
                                   if ts["k_curve"] is not None else
                                   {"metric": config.SEL_METRIC, "min_gain": config.MIN_GAIN,
                                    "patience": config.PATIENCE})},
             "training_data": {"set": "development", "n_subjects": int(len(y_dev)), "file": config.DEV_PATH.name,
                               "seed": config.SEED},
             "evaluation_data": {"set": "hold-out", "n_subjects": int(len(y_hold)), "file": config.HOLDOUT_PATH.name},
             "versions": versions}
    svm_model.export_model(final_model, platt, selected_cols, selected, metrics, extra)

    # the decision function recomputed from the JSON with NumPy must match sklearn (development set)
    ck = svm_model.load_model()
    d_file, d_mem = svm_model.decision_from_json(Xd_sel, ck), final_model.decision_function(Xd_sel)
    assert ck["input_columns"] == selected_cols and ck["model_version"] == config.MODEL_VERSION
    assert np.allclose(d_file, d_mem, atol=1e-8), np.abs(d_file - d_mem).max()
    assert ((d_file > 0) == (final_model.predict(Xd_sel) == 1)).all()
    log.info("OK: decision function from model.json matches sklearn (max |diff| = %.1e) on %d subjects",
             np.abs(d_file - d_mem).max(), len(y_dev))

    res = svm_model.predict(pd.read_csv(config.HOLDOUT_PATH, index_col="index"))
    assert ((res["class"] == config.POSITIVE_LABEL).astype(int).values == pred_hold).all()
    log.info("hold-out subjects with confidence < 0.5 (between d=0 and the Platt midpoint): %d",
             int((res["confidence"] < 0.5).sum()))
    res.to_csv(config.RESULTS_DIR / "holdout_predictions.csv")
    log.info("predict() consistent with section 8:\n%s", res.head(10).round(3).to_string())

    section("Summary")
    log.info("selected tasks (%d): %s", k_sel, selected)
    log.info("best hyperparameters: %s", best["params"])
    log.info("hold-out: %s", {k: round(float(v), 3) for k, v in hold.items()})
    log.info("outputs written to %s", config.RESULTS_DIR)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SVM with task selection (WP1 logic)")
    parser.add_argument("--data", type=Path, default=config.DATA_PATH,
                        help="path of the DARWIN csv (default: %(default)s)")
    parser.add_argument("--no-nested", action="store_true", help="skip the nested CV (faster)")
    main(parser.parse_args())
