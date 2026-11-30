# GOAL:
# Train and evaluate the SVM classifier (Alzheimer patients P vs healthy H, DARWIN dataset) with task
# selection, and export it to model.json for the web app.
#
# EXPLANATION (sections follow WP1):
#   1. setup (seed, logging, versions)          6. SVM hyperparameter search (C, kernel, gamma)
#   2. load data + task -> column mapping        7. final model: refit on the development set
#   3. class balancing (undersampling)           8. hold-out evaluation (once)
#   4. development / hold-out split + CV folds   9. export model.json + NumPy check
#   5. task selection (top-k by ROC-AUC) + nested CV
#
# Usage:  python train_svm.py [--data path/to/data.csv] [--no-nested]

import argparse
import logging
import platform
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn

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
    section(f"5. Task selection - top-k by single-task ROC-AUC, scored with {svm_model.sel_model_label()}")
    selected, single, k_curve = task_selection.select_tasks(X_dev, y_dev, task_cols)
    selected_cols = data.cols_of(selected, task_cols)
    k_sel = len(selected)
    log.info("Single-task metrics (5-fold CV):\n%s", single.round(3).to_string())
    log.info("choice of k - repeated %dx%d-fold CV ROC-AUC: %s", config.TOPK_REPEATS, config.N_FOLDS,
             {k: round(v, 3) for k, v in k_curve.items()})
    log.info("%d tasks selected: %s -> %d features", k_sel, selected, len(selected_cols))

    single.assign(selected=single.index.isin(selected)).to_csv(config.RESULTS_DIR / "single_task_metrics.csv")
    pd.DataFrame({"rank": range(1, k_sel + 1), "task": selected,
                  "roc_auc_alone": [single.loc[t, "roc_auc"] for t in selected],
                  "columns": [", ".join(task_cols[t]) for t in selected]}).to_csv(
        config.RESULTS_DIR / "selected_tasks.csv", index=False)
    evaluation.plot_single_tasks(single, selected)
    evaluation.plot_topk_curve(k_curve, k_sel)

    nested = None
    if config.RUN_NESTED_CV and not args.no_nested:
        log.info("Nested CV (task selection + SVM tuning inside every outer fold):")
        nested = task_selection.nested_cv(X_dev, y_dev, cv, task_cols)
        nested.to_csv(config.RESULTS_DIR / "nested_cv.csv")
        log.info("nested CV accuracy %.3f +/- %.3f, ROC-AUC %.3f", nested.accuracy.mean(), nested.accuracy.std(),
                 nested.roc_auc.mean())

    # --- 6. SVM hyperparameter search on the selected tasks ---
    section("6. Support Vector Machine - GridSearchCV (C, kernel, gamma)")
    Xd_sel = X_dev[selected_cols]
    gs, best, grid_results = svm_model.tune_svm(Xd_sel, y_dev, cv)
    grid_results.to_csv(config.RESULTS_DIR / "grid_search_results.csv", index=False)
    log.info("Grid search results:\n%s", grid_results.round(3).to_string(index=False))

    # --- 7. Final model: refit on the whole development set ---
    section("7. Final SVM model - refit on the development set")
    final_model, train_time = svm_model.fit_final_model(gs, Xd_sel, y_dev)
    log.info("support vectors: %d / %d subjects", final_model.named_steps["clf"].support_vectors_.shape[0], len(y_dev))
    platt = svm_model.fit_platt(gs.best_estimator_, Xd_sel, y_dev, cv)

    # --- 8. Hold-out evaluation (the only place where hold-out labels are used) ---
    section("8. Hold-out evaluation (once)")
    pred_hold, hold = evaluation.evaluate_model(final_model, X_hold[selected_cols], y_hold)
    evaluation.report_model(f"SVM {config.MODEL_VERSION}", y_hold, pred_hold, train_time, "confusion_matrix_svm.png")
    lo, hi = evaluation.wilson(hold["tp"] + hold["tn"], len(y_hold))
    pd.Series({**hold, "accuracy_ci95_low": lo, "accuracy_ci95_high": hi}, name="holdout").to_csv(
        config.RESULTS_DIR / "holdout_metrics.csv", header=True)
    log.info("Hold-out metrics:\n%s", pd.Series(hold).round(3).to_string())
    log.info("%d/%d correct, accuracy Wilson 95%% CI [%.3f, %.3f]", hold["tp"] + hold["tn"], len(y_hold), lo, hi)

    # --- 9. Export model.json ---
    section("9. Export model.json")
    metrics = {"cv_" + m: best[m] for m in config.CV_SCORING}
    metrics["cv_accuracy_std"] = best["std"]
    if nested is not None:
        metrics["nested_cv_accuracy"] = float(nested.accuracy.mean())
        metrics["nested_cv_roc_auc"] = float(nested.roc_auc.mean())
    metrics.update({f"holdout_{k}": float(v) for k, v in hold.items()})
    metrics["holdout_accuracy_ci95"] = [float(lo), float(hi)]
    extra = {"hyperparameters": best["params"],
             "task_selection": {"method": "top-k by single-task ROC-AUC", "k": k_sel,
                                "k_curve_roc_auc": {str(k): v for k, v in k_curve.items()}},
             "training_data": {"set": "development", "n_subjects": int(len(y_dev)), "file": config.DEV_PATH.name,
                               "seed": config.SEED},
             "evaluation_data": {"set": "hold-out", "n_subjects": int(len(y_hold)), "file": config.HOLDOUT_PATH.name},
             "versions": versions}
    svm_model.export_model(final_model, platt, selected_cols, selected, metrics, extra)

    # the decision function recomputed from the JSON with NumPy must match sklearn
    ck = svm_model.load_model()
    d_file, d_mem = svm_model.decision_from_json(Xd_sel, ck), final_model.decision_function(Xd_sel)
    assert ck["input_columns"] == selected_cols and np.allclose(d_file, d_mem, atol=1e-8), np.abs(d_file - d_mem).max()
    log.info("OK: model.json reproduces the sklearn decision function (max |diff| = %.1e)", np.abs(d_file - d_mem).max())

    section("Summary")
    log.info("selected tasks (%d): %s", k_sel, selected)
    log.info("best hyperparameters: %s", best["params"])
    log.info("hold-out: accuracy %.3f, ROC-AUC %.3f, F1 %.3f", hold["accuracy"], hold["roc_auc"], hold["f1"])
    log.info("outputs written to %s  (test the saved model with: python predict.py)", config.RESULTS_DIR)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train the SVM with task selection")
    parser.add_argument("--data", type=Path, default=config.DATA_PATH, help="path of the DARWIN csv (default: %(default)s)")
    parser.add_argument("--no-nested", action="store_true", help="skip the nested CV (faster)")
    main(parser.parse_args())
