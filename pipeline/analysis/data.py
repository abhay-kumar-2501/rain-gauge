"""Load P7 features onto the session-minute grid for the P8 analyses.

A :class:`DayFrame` holds one session date: per instrument pair, each feature as a float
array over the trimmed session grid (``cfg.session.minutes_utc``), NaN where the minute is
excluded (:func:`pipeline.contracts.drop_excluded`) or the feature is null; and the
weather labels on the same grid.

Weather labels are read from *all* rows, including excluded minutes: labels come from
radar and geometry alone (PRECOMMIT.md, "Rain minutes"), and rain-episode boundaries must
not move because a release minute was excluded from the market side. Outcomes are read
only from rows that survive :func:`drop_excluded`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import polars as pl

from pipeline.analysis.stats import BoolArray, FloatArray
from pipeline.config import ProjectConfig
from pipeline.contracts import FEATURES, INTERVAL_FEATURES, Pair, drop_excluded
from pipeline.paths import Paths

LABEL_COLUMNS: tuple[str, ...] = ("L50", "L50_wide", "L25", "A_worst", "hail_or_brightband")
"""Weather columns the analyses use, kept on the grid as floats (booleans as 0/1)."""

_NS_PER_S = 1_000_000_000
_NS_PER_MIN = 60 * _NS_PER_S

FAST_PER_TRIGGER = "fast_per_trigger"
"""Derived column: ``fast_count / n`` (secondary d, composition)."""


@dataclass(frozen=True)
class OutcomeSpec:
    """An outcome column and how its effect is reported."""

    name: str
    column: str
    unit: str
    scale: float
    """Multiplier from the P7 unit to the reported unit (fraction -> pp is 100)."""


SLOW_SHARE = OutcomeSpec("slow_share", "slow_share", "pp", 100.0)
T50 = OutcomeSpec("t50", "t50", "ms", 1.0)
PRIMARY_OUTCOMES: tuple[OutcomeSpec, ...] = (SLOW_SHARE, T50)
"""The verdict outcomes, in PRECOMMIT order (primary ``slow_share``, secondary ``t50``)."""


@dataclass(frozen=True)
class DayFrame:
    """One session date on the analysis-minute grid."""

    day: date
    n: int
    values: dict[tuple[Pair, str], FloatArray] = field(repr=False)
    labels: dict[str, FloatArray] = field(repr=False)

    def value(self, pair: Pair, column: str) -> FloatArray:
        """Feature ``column`` for ``pair``; all-NaN if the pair is absent."""
        return self.values.get((pair, column), np.full(self.n, np.nan))

    def has_pair(self, pair: Pair) -> bool:
        """True if any row for ``pair`` was present."""
        return any(p == pair for p, _ in self.values)

    def label_above(self, column: str, threshold: float) -> BoolArray:
        """``column > threshold`` on the grid (missing labels are False)."""
        col = self.labels[column]
        with np.errstate(invalid="ignore"):
            out: BoolArray = np.isfinite(col) & (col > threshold)
        return out

    def label_known(self, column: str) -> BoolArray:
        """True where ``column`` is not missing."""
        out: BoolArray = np.isfinite(self.labels[column])
        return out


def _grid_index(cfg: ProjectConfig, day: date, minutes: pl.Series) -> np.ndarray:
    start, _ = cfg.session.bounds_utc(day)
    start_ns = int(start.timestamp()) * _NS_PER_S
    ns = np.asarray(minutes.dt.epoch("ns").to_numpy(), dtype=np.int64)
    out: np.ndarray = (ns - start_ns) // _NS_PER_MIN
    return out


def _to_float(s: pl.Series) -> np.ndarray:
    if s.dtype == pl.Boolean:
        s = s.cast(pl.Float64)
    return np.asarray(s.cast(pl.Float64).fill_null(np.nan).to_numpy(), dtype=np.float64)


def day_frame(cfg: ProjectConfig, features: pl.DataFrame) -> DayFrame:
    """Validate a P7 frame for one session date and put it on the grid."""
    raw = FEATURES.validate(features)
    days = raw.get_column("session_date").unique().to_list()
    if len(days) != 1:
        raise ValueError(f"features frame must hold exactly one session date, got {days}")
    day: date = days[0]
    n = cfg.session.analysis_minutes

    labels: dict[str, FloatArray] = {c: np.full(n, np.nan) for c in LABEL_COLUMNS}
    per_minute = (
        raw.group_by("minute_utc")
        .agg(pl.col(c).drop_nulls().first() for c in LABEL_COLUMNS)
        .sort("minute_utc")
    )
    idx = _grid_index(cfg, day, per_minute.get_column("minute_utc"))
    ok = (idx >= 0) & (idx < n)
    for c in LABEL_COLUMNS:
        labels[c][idx[ok]] = _to_float(per_minute.get_column(c))[ok]

    kept = drop_excluded(raw).with_columns(
        (pl.col("fast_count") / pl.col("n").cast(pl.Float64)).fill_nan(None).alias(FAST_PER_TRIGGER)
    )
    columns = (*INTERVAL_FEATURES, FAST_PER_TRIGGER, "realized_vol")
    values: dict[tuple[Pair, str], FloatArray] = {}
    for pair_name in raw.get_column("pair").unique().to_list():
        pair = Pair(pair_name)
        rows = kept.filter(pl.col("pair") == pair.value)
        ridx = _grid_index(cfg, day, rows.get_column("minute_utc"))
        rok = (ridx >= 0) & (ridx < n)
        for c in columns:
            arr = np.full(n, np.nan)
            arr[ridx[rok]] = _to_float(rows.get_column(c))[rok]
            arr[~np.isfinite(arr)] = np.nan
            values[(pair, c)] = arr
    return DayFrame(day=day, n=n, values=values, labels=labels)


def load_day(cfg: ProjectConfig, paths: Paths, day: date) -> DayFrame:
    """Read ``data/features/<day>.parquet`` and put it on the grid."""
    path = paths.features(day)
    if not path.exists():
        raise FileNotFoundError(f"P7 features missing for {day}: {path}")
    frame = day_frame(cfg, pl.read_parquet(path))
    if frame.day != day:
        raise ValueError(f"{path} holds session date {frame.day}, expected {day}")
    return frame


@dataclass(frozen=True)
class DayPair:
    """A storm day and its matched dry day."""

    storm: DayFrame
    dry: DayFrame

    def __post_init__(self) -> None:
        if self.storm.n != self.dry.n:
            raise ValueError(f"grid length differs: {self.storm.day} vs {self.dry.day}")

    def diff(self, pair: Pair, outcome: OutcomeSpec) -> FloatArray:
        """Storm minus same-minute dry value, in reported units (NaN if either missing)."""
        out: FloatArray = (
            self.storm.value(pair, outcome.column) - self.dry.value(pair, outcome.column)
        ) * outcome.scale
        return out
