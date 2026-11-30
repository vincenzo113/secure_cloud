# GOAL:
# Single place for every tunable parameter of the SVM + task selection pipeline.
#
# EXPLANATION:
# The values replicate the choices of WP1_model_training (seed, 70/30 split, 5-fold CV, greedy forward
# selection with MIN_GAIN / PATIENCE, SVM hyperparameter grid). Change them here, not in the code.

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

# --- 5. Task selection (unit = task) ---
# Strategy that produces the final set of tasks (see selection_strategies.py):
#   "topk_auc"    tasks ranked by single-task ROC-AUC, top-k with k chosen by repeated 5-fold CV ROC-AUC
#                 -> best in the repeated nested CV on the development set (compare_selection.py)
#   "forward_acc" greedy forward of WP1 (accuracy, MIN_GAIN, PATIENCE)
#   also: "forward_auc", "forward_auc_rep", "backward_auc", "stability"
SELECTION_STRATEGY = "topk_auc"
# The WP1 greedy forward path below is always computed as a diagnostic (plot + tables).
SEL_METRIC = "accuracy"           # "accuracy" or "roc_auc"; the other one is the tie-break
MIN_GAIN = 0.005                  # a task is accepted only if it improves the best score by >= MIN_GAIN
PATIENCE = 2                      # consecutive non-accepted steps before stopping
CHANCE = 0.5                      # score of the empty set (balanced classes)
RUN_NESTED_CV = True              # nested CV: honest estimate + stability of the selection (slowest step)
# Model used inside the greedy search. "svm" = SVC with the parameters below (coherent with the final model);
# "logreg" = LogisticRegression(C=0.1), the exact selection model of WP1.
SEL_MODEL_NAME = "svm"
SEL_SVM_PARAMS = {"kernel": "linear", "C": 0.1}   # best SVM configuration found by WP1's grid search
SEL_LOGREG_C = 0.1
REDUND_HI = 0.7                   # OOF correlation above which an excluded task is called redundant
WEAK_ALONE = 0.60                 # single-task score below which a task is "poorly informative alone"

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
