"""JSON output and provenance helpers shared by the P8 analyses."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.paths import REPO_ROOT

PRECOMMIT_TAG = "precommit-v1"
"""Git tag of the pre-registration commit (PRECOMMIT.md, FR-14)."""


def jsonable(obj: Any) -> Any:
    """Recursively convert numpy scalars, dates and non-finite floats (-> None) for JSON."""
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [jsonable(v) for v in obj.tolist()]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, float | np.floating):
        x = float(obj)
        return x if math.isfinite(x) else None
    if isinstance(obj, date):
        return obj.isoformat()
    return obj


def write_json(path: Path, document: Any) -> None:
    """Write ``document`` as indented JSON (NaN becomes null), creating parent dirs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(jsonable(document), indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file's bytes."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_rev(rev: str, root: Path = REPO_ROOT) -> str:
    """Full commit hash of ``rev`` in the code checkout (raises if git cannot resolve it)."""
    out = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", rev],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def provenance() -> dict[str, str]:
    """Pipeline commit (HEAD) and the pre-registration tag's commit."""
    return {
        "pipeline_commit": git_rev("HEAD"),
        "precommit_tag": PRECOMMIT_TAG,
        "precommit_commit": git_rev(f"{PRECOMMIT_TAG}^{{}}"),
    }
