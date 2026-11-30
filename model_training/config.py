# GOAL:
# Single place for every tunable parameter of the SVM + task selection pipeline.
#
# EXPLANATION:
# Seed, 70/30 split, 5-fold CV and SVM hyperparameter grid replicate WP1_model_training. Task selection is
# top-k by single-task ROC-AUC (k chosen by repeated CV). Change values here, not in the code.

from pathlib import Path

# --- 1. Paths ---
BASE_DIR = Path(__file__).resolve().parent
DATA_PATH = BASE_DIR.parent / "dataset" / "data.csv"   # DARWIN dataset (ID, 450 features, class); overridable with --data
RESULTS_DIR = BASE_DIR / "results"                # every output file is written here
FIGURES_DIR = RESULTS_DIR / "figures"

# --- 2. Dataset structure ---
ID_COLUMN = "ID"                  # subject identifier (dropped before training)
LABEL_COLUMN = "class"            # target column
POSITIVE_LABEL = "P"              # Alzheimer patient -> 1
NEGATIVE_LABEL = "H"              # healthy subject   -> 0
CLASS_NAMES = ["Healthy (H)", "Patient (P)"]      # tick labels of the confusion matrix (0, 1)
N_TASKS = 25                      # number of handwriting tasks
FEATURES_PER_TASK = 18            # consecutive feature columns per task
N_FEATURES = N_TASKS * FEATURES_PER_TASK          # 450, checked at start-up

# --- 3. Reproducibility ---
SEED = 42

# --- 4. Balancing, split and cross-validation (as in WP1) ---
BALANCE_CLASSES = True            # random undersampling of the majority class before the split
HOLDOUT_FRACTION = 0.30           # hold-out = ceil(0.30 * n_per_class) subjects per class (26 + 26 on DARWIN)
N_FOLDS = 5                       # StratifiedKFold(shuffle=True) on the development set

# --- 5. Task selection (unit = task): top-k by single-task ROC-AUC ---
SEL_SVM_PARAMS = {"kernel": "linear", "C": 0.1}   # fixed SVM used to score the tasks
TOPK_GRID = [3, 5, 8, 10, 12, 15, 20]             # candidate numbers of tasks
TOPK_REPEATS = 3                                  # repeats of the 5-fold CV used to choose k
RUN_NESTED_CV = True              # honest estimate of selection + tuning (can be skipped with --no-nested)

# --- 6. SVM hyperparameter grid (same grid as WP1) ---
SVM_PARAM_GRID = [
    {"clf__kernel": ["linear"], "clf__C": [0.01, 0.1, 1]},
    {"clf__kernel": ["rbf"], "clf__C": [0.1, 1, 10], "clf__gamma": ["scale", 0.01]},
]
REFIT_METRIC = "accuracy"         # metric used by GridSearchCV to pick the best configuration
N_JOBS = -1

# --- 7. Metrics and model export ---
CV_SCORING = ["accuracy", "precision", "recall", "f1", "roc_auc"]
MODEL_VERSION = "v1"
MODEL_PATH = RESULTS_DIR / "model.json"
DROPPED_PATH = RESULTS_DIR / "undersampled_ids.csv"
DEV_PATH = RESULTS_DIR / "dev_set.csv"
HOLDOUT_PATH = RESULTS_DIR / "holdout_set.csv"
LOG_PATH = RESULTS_DIR / "train_svm.log"
