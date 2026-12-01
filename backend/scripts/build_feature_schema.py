"""Generate app/ml/feature_schema.json from the DARWIN dataset: canonical order of the 450 feature columns and
the plausible range of each one (used to validate the assessments).

    python scripts/build_feature_schema.py [--data ../dataset/data.csv]

Bounds (DECISIONS.md, D11): lower = 0 when the column is never negative in the dataset, otherwise
min - 10 * (max - min); upper = max + 10 * (max - min). Wide on purpose: they reject absurd values (unit errors,
overflows), not real subjects outside the 174 people of the sample. The file is versioned with the code.
"""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

import _common  # noqa: F401  (import path)

from _common import BACKEND_DIR

REPO_DIR = BACKEND_DIR.parent
DEFAULT_DATA = REPO_DIR / "dataset" / "data.csv"
OUTPUT = BACKEND_DIR / "app" / "ml" / "feature_schema.json"
ID_COLUMN, LABEL_COLUMN = "ID", "class"
N_TASKS, FEATURES_PER_TASK = 25, 18
MARGIN = 10.0


def build(data_path: Path) -> dict:
    raw = data_path.read_bytes()
    rows = list(csv.DictReader(raw.decode("utf-8").splitlines()))
    columns = [c for c in rows[0] if c not in (ID_COLUMN, LABEL_COLUMN)]
    if len(columns) != N_TASKS * FEATURES_PER_TASK:
        raise SystemExit(f"expected {N_TASKS * FEATURES_PER_TASK} feature columns, found {len(columns)}")
    for i, name in enumerate(columns):    # same positional task mapping as model_training/data.py
        task = i // FEATURES_PER_TASK + 1
        if not name.endswith(str(task)) or name[: -len(str(task))][-1:].isdigit():
            raise SystemExit(f"column {name!r} at position {i} does not belong to task {task}")

    out = []
    for name in columns:
        values = [float(r[name]) for r in rows]
        if not all(math.isfinite(v) for v in values):
            raise SystemExit(f"non-finite values in {name}")
        lo, hi = min(values), max(values)
        span = hi - lo if hi > lo else max(abs(hi), 1.0)
        out.append({"name": name, "min": lo, "max": hi,
                    "lower": 0.0 if lo >= 0 else lo - MARGIN * span, "upper": hi + MARGIN * span})
    return {"schema_version": 1, "n_features": len(out), "tasks": N_TASKS, "features_per_task": FEATURES_PER_TASK,
            "source": {"file": "dataset/data.csv", "sha256": hashlib.sha256(raw).hexdigest(), "subjects": len(rows)},
            "bounds_rule": f"lower = 0 if min >= 0 else min - {MARGIN:g}*(max-min); upper = max + {MARGIN:g}*(max-min)",
            "columns": out}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    schema = build(parser.parse_args().data)
    OUTPUT.write_text(json.dumps(schema, indent=1) + "\n", encoding="utf-8")
    negatives = [c["name"] for c in schema["columns"] if c["min"] < 0]
    print(f"{OUTPUT.relative_to(BACKEND_DIR)}: {schema['n_features']} columns from {schema['source']['subjects']} "
          f"subjects; columns with negative values: {len(negatives)} {negatives[:6]}")
