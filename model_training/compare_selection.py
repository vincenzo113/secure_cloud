# GOAL:
# Choose the task-selection strategy with a repeated nested CV on the development set only.
#
# EXPLANATION:
# Same balancing, split and seed as train_svm.py, so the development set is identical and the hold-out is
# never touched. Each strategy + SVM grid search is run inside the training part of every outer fold.
# Output: results/selection_comparison.csv (summary) and results/selection_comparison_folds.csv.
#
# Usage:  python compare_selection.py [--repeats 2] [--strategies forward_auc backward_auc ...]

import argparse
import logging
import sys
import time

import pandas as pd

import config
import data
import selection_strategies as ss


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    log = logging.getLogger("compare_selection")
    data.set_seed(config.SEED)
    df = data.load_dataset(config.DATA_PATH)
    features = data.get_feature_columns(df)
    task_cols = data.build_task_map(features)
    df_bal, _ = data.balance_classes(df)
    dev_df, _ = data.split_dev_holdout(df_bal)
    X, y = data.to_xy(dev_df, features)

    start = time.time()
    summary, folds = ss.compare_strategies(X, y, task_cols, args.strategies, args.repeats)
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    summary.to_csv(config.RESULTS_DIR / "selection_comparison.csv")
    folds.to_csv(config.RESULTS_DIR / "selection_comparison_folds.csv", index=False)
    pd.set_option("display.width", 200)
    log.info("Repeated nested CV (%d x %d outer folds, development set only), %.0fs:\n%s", args.repeats,
             config.N_FOLDS, time.time() - start, summary.round(3).to_string())
    for name, g in folds.groupby("strategy"):
        log.info("%-16s tasks per fold: %s", name, g["tasks"].tolist())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--strategies", nargs="*", default=None)
    main(p.parse_args())
