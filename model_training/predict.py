# GOAL:
# Run inference of the saved SVM model (results/model.json) on the test set (hold-out) without retraining,
# and report the metrics in the same format used by train_svm.py.
#
# EXPLANATION:
# The model is loaded from model.json and applied with NumPy only (svm_model.predict): the same code path a
# web service would use. Only the selected columns are read, in the saved order. If the CSV has the label
# column, predictions are compared with the true labels (Accuracy x100, classification report, confusion
# matrix, WP1 metric set with Wilson 95% interval); otherwise only the predictions are saved.
#
# Usage:  python predict.py [--data path/to/test.csv] [--model path/to/model.json] [--out predictions.csv]
#         (default: results/holdout_set.csv, i.e. the 52 subjects never used for training)

import argparse
import logging
import sys
import time
from pathlib import Path

import pandas as pd

import config
import evaluation
import svm_model

log = logging.getLogger("predict")


def run_inference_on_testset(data_path=config.HOLDOUT_PATH, model_path=config.MODEL_PATH,
                             out_path=config.RESULTS_DIR / "test_predictions.csv"):
    """Predict the test set with model.json; returns (predictions DataFrame, metrics dict or None)."""
    if not Path(model_path).exists():
        raise FileNotFoundError(f"{model_path} not found: run train_svm.py first")
    if not Path(data_path).exists():
        raise FileNotFoundError(f"{data_path} not found")

    ck = svm_model.load_model(model_path)
    log.info("model %s (%s, %s) - selected tasks %s, %d input columns", ck["model_version"], ck["model"]["type"],
             ck["model"]["kernel"], ck["selected_tasks"], len(ck["input_columns"]))

    df = pd.read_csv(data_path, index_col="index" if "index" in pd.read_csv(data_path, nrows=0).columns else None)
    log.info("test set: %s, %d subjects", Path(data_path).name, len(df))

    # --- Inference ---
    start_time = time.time()
    res = svm_model.predict(df, model_path)
    inference_time = time.time() - start_time

    # --- Evaluation (only if true labels are available) ---
    metrics = None
    if config.LABEL_COLUMN in df.columns:
        y_true = (df[config.LABEL_COLUMN] == config.POSITIVE_LABEL).astype(int).values
        y_pred = (res["class"] == config.POSITIVE_LABEL).astype(int).values
        pos = res.columns.get_loc("class") + 1
        res.insert(pos, "true_class", df[config.LABEL_COLUMN].values)
        res.insert(pos + 1, "correct", res["class"] == res["true_class"])

        evaluation.report_model(f"SVM {ck['model_version']} on test set", y_true, y_pred, inference_time,
                                "confusion_matrix_test.png", time_label="Inference Time")
        metrics = evaluation.compute_metrics(y_true, y_pred, res["decision"].values)
        lo, hi = evaluation.wilson(metrics["tp"] + metrics["tn"], len(y_true))
        metrics["accuracy_ci95"] = (round(lo, 3), round(hi, 3))
        log.info("Test metrics:\n%s", pd.Series(metrics).to_string())
        log.info("TP %d, FN %d, TN %d, FP %d -> %d/%d correct", metrics["tp"], metrics["fn"], metrics["tn"],
                 metrics["fp"], metrics["tp"] + metrics["tn"], len(y_true))

        # metrics saved at training time for the same file: they must coincide
        saved = ck.get("metrics", {}).get("holdout_accuracy")
        if saved is not None and Path(data_path).resolve() == config.HOLDOUT_PATH.resolve():
            log.info("accuracy saved in model.json: %.3f -> %s", saved,
                     "match" if abs(saved - metrics["accuracy"]) < 1e-9 else "MISMATCH")
    else:
        log.info("no '%s' column: predictions only, no metrics", config.LABEL_COLUMN)

    res.to_csv(out_path)
    log.info("Inference Time: %.4f s | predictions saved to %s", inference_time, out_path)
    log.info("first predictions:\n%s", res.head(10).round(3).to_string())
    return res, metrics


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    parser = argparse.ArgumentParser(description="Inference of the saved SVM model on a test set")
    parser.add_argument("--data", type=Path, default=config.HOLDOUT_PATH, help="test CSV (default: %(default)s)")
    parser.add_argument("--model", type=Path, default=config.MODEL_PATH, help="model.json (default: %(default)s)")
    parser.add_argument("--out", type=Path, default=config.RESULTS_DIR / "test_predictions.csv",
                        help="output CSV (default: %(default)s)")
    args = parser.parse_args()
    run_inference_on_testset(args.data, args.model, args.out)
