"""Pure parts of the retraining job (no scikit-learn needed)."""

import numpy as np

from app.jobs.retrain import HoldoutScore, compare, holdout_mask, next_version, redirect_outputs


def test_next_version():
    assert next_version([]) == "v1"
    assert next_version(["v1"]) == "v2"
    assert next_version(["v1", "v10", "v3", "jobs", "v2-old", "x"]) == "v11"


def test_holdout_mask_excludes_only_identical_records():
    hold = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
    cand = np.array([[1.0, 2.0, 3.0], [1.0, 2.0, 3.0000001], [4.0, 5.0, 6.0 * (1 + 1e-15)]])
    assert holdout_mask(cand, hold).tolist() == [True, False, True]
    assert holdout_mask(np.zeros((0, 3)), hold).tolist() == []


def test_compare_rejects_only_worse_candidates():
    active = HoldoutScore(accuracy=0.73, roc_auc=0.80)
    assert compare(HoldoutScore(0.75, 0.70), active)[0]            # better accuracy wins
    assert compare(HoldoutScore(0.73, 0.80), active)[0]            # identical: not worse
    assert compare(HoldoutScore(0.73, 0.81), active)[0]
    ok, reason = compare(HoldoutScore(0.71, 0.95), active)
    assert not ok and "accuracy" in reason
    ok, reason = compare(HoldoutScore(0.73, 0.79), active)
    assert not ok and "ROC-AUC" in reason


def test_redirect_outputs_changes_every_output_path(tmp_path):
    class FakeConfig:
        RESULTS_DIR = FIGURES_DIR = MODEL_PATH = LOG_PATH = DEV_PATH = HOLDOUT_PATH = DROPPED_PATH = "orig"
        MODEL_VERSION = "v1"

    original = redirect_outputs(FakeConfig, tmp_path, "v7")
    assert original["MODEL_VERSION"] == "v1" and original["DEV_PATH"] == "orig"
    for name in ("RESULTS_DIR", "FIGURES_DIR", "MODEL_PATH", "LOG_PATH", "DEV_PATH", "HOLDOUT_PATH", "DROPPED_PATH"):
        value = getattr(FakeConfig, name)
        assert value == tmp_path or tmp_path in value.parents, name
    assert FakeConfig.MODEL_VERSION == "v7"
