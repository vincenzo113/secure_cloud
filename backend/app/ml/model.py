"""Loading of model.json (once, at start-up) and NumPy-only inference.

Same computation as model_training/svm_model.decision_from_json / proba_from_json, with the constant parts
precomputed once: scaler arrays, support vectors and their squared norms, dual coefficients. The service
refuses to start if the artifact is missing, its SHA-256 differs from the configured one, it is not a valid
model or its version differs from the configured one.

Rule (as svm_model.predict): class = P if decision > 0, else H; confidence = Platt probability of the
predicted class; prob_P = Platt probability of P.
"""

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SUPPORTED_FORMAT = 1


class ModelLoadError(RuntimeError):
    """The model artifact cannot be used: the service must not start."""


@dataclass(frozen=True)
class Prediction:
    predicted_class: str
    confidence: float
    prob_p: float
    decision: float


@dataclass(frozen=True, eq=False)
class LoadedModel:
    version: str
    sha256: str
    path: Path
    kernel: str
    input_columns: tuple[str, ...]
    positive_label: str
    negative_label: str
    mean: np.ndarray
    scale: np.ndarray
    intercept: float
    platt_a: float
    platt_b: float
    gamma: float = 0.0
    support_vectors: np.ndarray | None = None
    sv_sq_norm: np.ndarray | None = None
    dual_coef: np.ndarray | None = None
    coef: np.ndarray | None = None
    selected_tasks: tuple[int, ...] = ()
    metrics: dict = field(default_factory=dict)
    feature_index: np.ndarray | None = None      # positions of input_columns in the canonical 450-column order

    def bind_schema(self, canonical_columns: list[str]) -> "LoadedModel":
        """Return a copy that selects its input columns from a full 450-feature vector."""
        position = {c: i for i, c in enumerate(canonical_columns)}
        missing = [c for c in self.input_columns if c not in position]
        if missing:
            raise ModelLoadError(f"model input columns not in the feature schema: {missing[:5]}")
        index = np.array([position[c] for c in self.input_columns], dtype=np.intp)
        return LoadedModel(**{**self.__dict__, "feature_index": index})

    # --- inference ---
    def decision_function(self, X: np.ndarray) -> np.ndarray:
        """X: (n, len(input_columns)) in input_columns order."""
        Xs = (np.asarray(X, dtype=float) - self.mean) / self.scale
        if self.kernel == "linear":
            return Xs @ self.coef + self.intercept
        sq_dist = (Xs ** 2).sum(1)[:, None] + self.sv_sq_norm[None, :] - 2 * Xs @ self.support_vectors.T
        return np.exp(-self.gamma * sq_dist) @ self.dual_coef + self.intercept

    def predict_inputs(self, X: np.ndarray) -> list[Prediction]:
        X = np.atleast_2d(np.asarray(X, dtype=float))
        d = self.decision_function(X)
        prob = 1.0 / (1.0 + np.exp(-(self.platt_a * d + self.platt_b)))
        out = []
        for di, pi in zip(d.tolist(), prob.tolist()):
            is_p = di > 0
            out.append(Prediction(predicted_class=self.positive_label if is_p else self.negative_label,
                                  confidence=pi if is_p else 1.0 - pi, prob_p=pi, decision=di))
        return out

    def predict_full(self, features: np.ndarray) -> Prediction:
        """One record given as the full 450-feature vector in canonical order."""
        if self.feature_index is None:
            raise RuntimeError("model not bound to the feature schema")
        return self.predict_inputs(np.asarray(features, dtype=float)[self.feature_index])[0]


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def artifact_path(store_dir: Path, version: str) -> Path:
    return Path(store_dir) / version / "model.json"


def load_model(path: Path, expected_sha256: str, expected_version: str) -> LoadedModel:
    path = Path(path)
    if not path.is_file():
        raise ModelLoadError(f"model artifact not found: {path}")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if not expected_sha256 or digest != expected_sha256.strip().lower():
        raise ModelLoadError(f"SHA-256 of {path.name} does not match MODEL_SHA256 (file corrupted or replaced)")
    try:
        ck = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelLoadError(f"model artifact is not valid JSON: {exc}") from exc
    try:
        return _build(ck, path, digest, expected_version)
    except ModelLoadError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise ModelLoadError(f"model artifact has an invalid structure: {type(exc).__name__}: {exc}") from exc


def _array(values, name: str, ndim: int) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    if arr.ndim != ndim or arr.size == 0 or not np.isfinite(arr).all():
        raise ModelLoadError(f"invalid '{name}' in the model artifact")
    return arr


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ModelLoadError(f"invalid '{name}' in the model artifact")
    return float(value)


def _build(ck: dict, path: Path, digest: str, expected_version: str) -> LoadedModel:
    if ck.get("format_version") != SUPPORTED_FORMAT:
        raise ModelLoadError(f"unsupported model format_version {ck.get('format_version')!r}")
    if ck.get("model_version") != expected_version:
        raise ModelLoadError(f"artifact contains model {ck.get('model_version')!r}, MODEL_VERSION is "
                             f"{expected_version!r}")
    m, sc = ck["model"], ck["scaler"]
    columns = tuple(ck["input_columns"])
    if not columns or len(set(columns)) != len(columns) or not all(isinstance(c, str) for c in columns):
        raise ModelLoadError("invalid 'input_columns' in the model artifact")
    n = len(columns)
    mean, scale = _array(sc["mean"], "scaler.mean", 1), _array(sc["scale"], "scaler.scale", 1)
    if mean.shape != (n,) or scale.shape != (n,) or (scale <= 0).any():
        raise ModelLoadError("scaler does not match the input columns")
    labels = ck["label_mapping"]
    common = dict(version=ck["model_version"], sha256=digest, path=path, kernel=m["kernel"], input_columns=columns,
                  positive_label=labels["1"], negative_label=labels["0"], mean=mean, scale=scale,
                  intercept=_number(m["intercept"], "intercept"), platt_a=_number(m["platt_a"], "platt_a"),
                  platt_b=_number(m["platt_b"], "platt_b"), selected_tasks=tuple(ck.get("selected_tasks", ())),
                  metrics=dict(ck.get("metrics", {})))
    if m.get("type") != "SVC":
        raise ModelLoadError(f"unsupported model type {m.get('type')!r}")
    if m["kernel"] == "linear":
        coef = _array(m["coef"], "coef", 1)
        if coef.shape != (n,):
            raise ModelLoadError("coef does not match the input columns")
        return LoadedModel(**common, coef=coef)
    if m["kernel"] == "rbf":
        sv = _array(m["support_vectors"], "support_vectors", 2)
        dual = _array(m["dual_coef"], "dual_coef", 1)
        if sv.shape[1] != n or dual.shape != (sv.shape[0],):
            raise ModelLoadError("support vectors / dual coefficients do not match the input columns")
        return LoadedModel(**common, gamma=_number(m["gamma"], "gamma"), support_vectors=sv,
                           sv_sq_norm=(sv ** 2).sum(1), dual_coef=dual)
    raise ModelLoadError(f"unsupported kernel {m['kernel']!r}")
