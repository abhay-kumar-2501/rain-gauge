"""Small helpers shared by the market stages: idempotence by input hash, atomic writes.

Build spec, "Idempotent stages": each stage skips dates whose output exists with a
matching input hash. A stage records the sha256 of every input next to its output in
``<output>.inputs.json`` and treats the output as up to date only while those hashes
still match.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl

_BLOCK = 1 << 20


def sha256_file(path: Path) -> str:
    """Hex sha256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def _sidecar(output: Path) -> Path:
    return output.with_name(output.name + ".inputs.json")


def _hashes(inputs: Iterable[Path]) -> dict[str, str]:
    # keyed by the last path components: unique per input (pair/<date>.parquet, ...)
    # and stable when the checkout moves; missing optional inputs are left out, so their
    # later appearance makes the output stale
    return {"/".join(p.parts[-3:]): sha256_file(p) for p in sorted(inputs) if p.exists()}


def up_to_date(output: Path, inputs: Iterable[Path]) -> bool:
    """True if ``output`` exists and was built from exactly these input files."""
    sidecar = _sidecar(output)
    if not output.exists() or not sidecar.exists():
        return False
    try:
        recorded = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool(recorded == _hashes(inputs))


def record_inputs(output: Path, inputs: Iterable[Path]) -> None:
    """Record the input hashes for ``output`` (call after the output is written)."""
    _sidecar(output).write_text(json.dumps(_hashes(inputs), indent=2) + "\n", encoding="utf-8")


def write_parquet_atomic(df: pl.DataFrame, output: Path) -> None:
    """Write ``df`` to a temporary file next to ``output`` and move it into place."""
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")
    df.write_parquet(tmp, compression="zstd", statistics=True)
    tmp.replace(output)


def dbn_chunks(
    path: Path, count: int = 1_000_000, schema: str | None = None
) -> Iterator[npt.NDArray[Any]]:
    """Yield the records of a DBN file as numpy structured arrays of up to ``count`` rows.

    The file handle is closed when the iteration ends. With ``schema``, raise
    ``ValueError`` if the file holds another schema.
    """
    import databento as db  # lazy: only the stages that decode DBN pay for the import

    with path.open("rb") as fh:
        store = db.DBNStore.from_bytes(fh)
        if schema is not None and str(store.schema) != schema:
            raise ValueError(f"{path}: expected schema {schema}, got {store.schema}")
        for chunk in store.to_ndarray(count=count):
            if len(chunk):
                yield np.asarray(chunk)
