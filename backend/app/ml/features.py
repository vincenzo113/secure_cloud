"""The DARWIN feature schema: canonical order of the 450 columns and validation of an incoming record.

A record is accepted only if it has exactly the 450 columns, every value is a finite number (booleans and
numeric strings are rejected) and inside the plausible range of app/ml/feature_schema.json. All problems are
reported together, with the column names but never the submitted values.
"""

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

SCHEMA_PATH = Path(__file__).with_name("feature_schema.json")
MAX_LISTED = 5


class FeatureValidationError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _listed(names: list[str]) -> str:
    shown = ", ".join(names[:MAX_LISTED])
    return f"{shown}, ... ({len(names)} in total)" if len(names) > MAX_LISTED else shown


@dataclass(frozen=True)
class FeatureSchema:
    version: int
    columns: tuple[str, ...]
    lower: np.ndarray
    upper: np.ndarray

    @classmethod
    def load(cls, path: Path = SCHEMA_PATH) -> "FeatureSchema":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        cols = data["columns"]
        return cls(version=int(data["schema_version"]), columns=tuple(c["name"] for c in cols),
                   lower=np.array([c["lower"] for c in cols], dtype=float),
                   upper=np.array([c["upper"] for c in cols], dtype=float))

    def to_vector(self, features: dict) -> np.ndarray:
        """Validate a {column: value} record and return it as a float vector in canonical order."""
        if not isinstance(features, dict):
            raise FeatureValidationError(["features must be an object of column: number"])
        problems = []
        expected = set(self.columns)
        missing = [c for c in self.columns if c not in features]
        extra = sorted(k for k in features if k not in expected)
        if missing:
            problems.append(f"missing features: {_listed(missing)}")
        if extra:
            problems.append(f"unknown features: {_listed([str(k)[:64] for k in extra])}")

        non_numeric, non_finite = [], []
        values = np.zeros(len(self.columns))
        for i, name in enumerate(self.columns):
            if name not in features:
                continue
            v = features[name]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                non_numeric.append(name)
            elif not math.isfinite(v):
                non_finite.append(name)
            else:
                values[i] = float(v)
        if non_numeric:
            problems.append(f"non-numeric values: {_listed(non_numeric)}")
        if non_finite:
            problems.append(f"NaN or infinite values: {_listed(non_finite)}")
        if problems:
            raise FeatureValidationError(problems)

        out_of_range = [self.columns[i] for i in np.flatnonzero((values < self.lower) | (values > self.upper))]
        if out_of_range:
            raise FeatureValidationError([f"values outside the plausible range: {_listed(out_of_range)}"])
        return values


@lru_cache
def feature_schema() -> FeatureSchema:
    return FeatureSchema.load()
