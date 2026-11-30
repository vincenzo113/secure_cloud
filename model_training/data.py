# GOAL:
# Dataset handling: loading, validation of the 25 x 18 structure, task -> column mapping,
# class balancing and the development / hold-out split.
#
# EXPLANATION:
# Feature columns are every column except ID and label, in file order. Task t owns the consecutive
# columns (t-1)*18 ... t*18-1, computed by get_task_columns() and never written by hand.
# Balancing and splitting follow WP1: undersampling of the majority class with a fixed seed BEFORE the
# split, then a stratified development / hold-out split. No scaling happens here: the scaler always
# lives inside a Pipeline and is fitted on training folds only.

import logging
import math
import re

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold, train_test_split

import config

log = logging.getLogger(__name__)


# --- 1. Load dataset ---
def load_dataset(path=config.DATA_PATH):
    """Read the CSV file and run the basic quality checks of the reference notebook."""
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path} (set DATA_PATH in config.py or use --data)")
    df = pd.read_csv(path)
    log.info("Dataset Shape: %s", df.shape)

    # Missing values check
    missing = df.isnull().sum()
    if missing.sum() == 0:
        log.info("MISSING VALUES CHECK: No missing values")
    else:
        raise ValueError(f"Missing values found:\n{missing[missing > 0]}")

    # Duplicate rows check (on the features only: two subjects with identical recordings are suspicious)
    duplicated = df.drop(columns=[config.ID_COLUMN], errors="ignore").duplicated().sum()
    if duplicated == 0:
        log.info("DUPLICATE ROWS CHECK: No duplicated values")
    else:
        log.warning("DUPLICATE ROWS CHECK: %d duplicated rows (kept, check the source file)", duplicated)
    return df


# --- 2. Feature columns and task structure ---
def get_feature_columns(df):
    """Feature columns = every column except ID and label, in file order. Must be exactly 450."""
    if config.LABEL_COLUMN not in df.columns:
        raise ValueError(f"Label column '{config.LABEL_COLUMN}' not found. Columns: {list(df.columns[:5])} ...")
    features = [c for c in df.columns if c not in (config.ID_COLUMN, config.LABEL_COLUMN)]
    if len(features) != config.N_FEATURES:
        raise ValueError(
            f"Expected exactly {config.N_FEATURES} feature columns ({config.N_TASKS} tasks x "
            f"{config.FEATURES_PER_TASK} features), found {len(features)}. Check ID_COLUMN / LABEL_COLUMN "
            f"in config.py and the dataset file.")
    non_numeric = [c for c in features if not pd.api.types.is_numeric_dtype(df[c])]
    if non_numeric:
        raise ValueError(f"Non-numeric feature columns: {non_numeric[:5]}")
    return features


def get_task_columns(task_id, feature_columns):
    """Columns of task `task_id` (1-based): the block of FEATURES_PER_TASK consecutive feature columns."""
    if not 1 <= task_id <= config.N_TASKS:
        raise ValueError(f"task_id must be in 1..{config.N_TASKS}, got {task_id}")
    start = (task_id - 1) * config.FEATURES_PER_TASK
    return list(feature_columns[start:start + config.FEATURES_PER_TASK])


def build_task_map(feature_columns):
    """{task_id: [columns]} for every task, plus a consistency check on the column names.

    DARWIN names its columns <feature><task> (e.g. air_time12 -> task 12). When every column name ends with
    a number, that number must match the positional task: otherwise the file is not ordered by task and
    the positional mapping would silently mix tasks.
    """
    task_cols = {t: get_task_columns(t, feature_columns) for t in range(1, config.N_TASKS + 1)}
    suffixes = [re.search(r"(\d+)$", c) for c in feature_columns]
    if all(suffixes):
        wrong = [(c, t) for t, cols in task_cols.items() for c in cols
                 if int(re.search(r"(\d+)$", c).group(1)) != t]
        if wrong:
            raise ValueError(f"Columns are not ordered by task: e.g. {wrong[:3]} (column, positional task)")
        log.info("Task mapping checked against column-name suffixes: OK")
    return task_cols


def cols_of(tasks, task_cols):
    """Concatenated columns of a list of tasks, in the given order (= model input order)."""
    return [c for t in tasks for c in task_cols[t]]


# --- 3. Class balancing (undersampling, before the split) ---
def balance_classes(df, seed=config.SEED):
    """Randomly drop subjects of the majority class so that both classes have the same size."""
    counts = df[config.LABEL_COLUMN].value_counts()
    log.info("classes before balancing: %s", counts.to_dict())
    if not config.BALANCE_CLASSES or counts.nunique() == 1:
        return df, df.iloc[0:0]
    majority, n_min = counts.idxmax(), counts.min()
    dropped = df[df[config.LABEL_COLUMN] == majority].sample(n=counts.max() - n_min, random_state=seed)
    df_bal = df.drop(index=dropped.index)
    log.info("dropped %d '%s' subjects -> %s", len(dropped), majority, df_bal[config.LABEL_COLUMN].value_counts().to_dict())
    return df_bal, dropped


# --- 4. Development / hold-out split ---
def split_dev_holdout(df_bal, seed=config.SEED):
    """Stratified split: hold-out = ceil(HOLDOUT_FRACTION * n_per_class) subjects per class."""
    n_per_class = df_bal[config.LABEL_COLUMN].value_counts().min()
    n_hold = 2 * math.ceil(config.HOLDOUT_FRACTION * n_per_class)
    dev_df, hold_df = train_test_split(df_bal, test_size=n_hold, stratify=df_bal[config.LABEL_COLUMN],
                                       random_state=seed)
    dev_df, hold_df = dev_df.sort_index(), hold_df.sort_index()
    if config.ID_COLUMN in df_bal.columns:
        assert not set(dev_df[config.ID_COLUMN]) & set(hold_df[config.ID_COLUMN]), "ID overlap dev / hold-out"
    for name, d in (("development", dev_df), ("hold-out", hold_df)):
        vc = d[config.LABEL_COLUMN].value_counts().to_dict()
        log.info("%-12s n=%3d  %s", name, len(d), vc)
    return dev_df, hold_df


def to_xy(d, feature_columns):
    """X as float DataFrame, y as 0/1 Series (1 = POSITIVE_LABEL)."""
    labels = set(d[config.LABEL_COLUMN].unique())
    unknown = labels - {config.POSITIVE_LABEL, config.NEGATIVE_LABEL}
    if unknown:
        raise ValueError(f"Unexpected labels {unknown}; expected {config.POSITIVE_LABEL}/{config.NEGATIVE_LABEL}")
    X = d[feature_columns].astype(float)
    y = (d[config.LABEL_COLUMN] == config.POSITIVE_LABEL).astype(int)
    return X, y


def make_cv(seed=config.SEED):
    """The single CV object shared by selection, tuning and comparison (as in WP1)."""
    return StratifiedKFold(n_splits=config.N_FOLDS, shuffle=True, random_state=seed)


def fold_table(cv, X, y):
    """Class counts of every fold (sanity check, logged)."""
    rows = [{"fold": i + 1, "train": len(tr), "train P": int(y.iloc[tr].sum()), "train H": int((1 - y.iloc[tr]).sum()),
             "val": len(va), "val P": int(y.iloc[va].sum()), "val H": int((1 - y.iloc[va]).sum())}
            for i, (tr, va) in enumerate(cv.split(X, y))]
    return pd.DataFrame(rows).set_index("fold")


def set_seed(seed=config.SEED):
    """Fix the global seeds (random, numpy); sklearn objects receive random_state explicitly."""
    import random
    random.seed(seed)
    np.random.seed(seed)
