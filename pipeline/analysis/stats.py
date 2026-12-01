"""Numerical core of the kill test (PRECOMMIT.md, "Kill-test statistic and significance").

Every estimator here works on *day series*: for one storm/dry day pair, one pair of
instruments and one outcome, ``diff[m]`` is the storm-day value minus the matched dry-day
value at analysis minute ``m`` of the session grid (NaN where either side is missing or
excluded), and ``label[m]`` marks the storm-day minutes in the subset being tested (rain
minutes, onset windows, top dose bin, ...).

* The effect is the mean of ``diff`` over labelled minutes with data; pooled over days it
  is the sum over all days divided by the count over all days (minute-weighted), which is
  "mean over rain minutes minus mean over matched dry minutes" on the pooled minutes.
* Significance: circular shifts of the labels within each day (:func:`draw_shifts`,
  :func:`permutation_test`). The shift group includes the identity; the p-value counts
  the observed labelling, ``p = (1 + #{|T_b| >= |T_obs|}) / (B + 1)``.
* Interval: a moving-block bootstrap of minutes within each day pair
  (:func:`draw_blocks`, :func:`block_bootstrap`); a resampled block carries the storm and
  the matched dry minute together (they are one ``diff`` value) and its label.

Random draws come from :func:`rng_for`, keyed by a stable string, so results do not depend
on the order in which analyses run.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]
IntArray = NDArray[np.int64]

_TIE_RTOL = 1e-12


def rng_for(seed: int, key: str) -> np.random.Generator:
    """A generator seeded by ``seed`` (from config) and a stable ``key`` naming the use."""
    return np.random.default_rng([seed, zlib.crc32(key.encode("utf-8"))])


@dataclass(frozen=True)
class DaySeries:
    """One day pair for one instrument pair and outcome (see module docstring)."""

    diff: FloatArray
    label: BoolArray

    def __post_init__(self) -> None:
        if self.diff.shape != self.label.shape or self.diff.ndim != 1:
            raise ValueError("diff and label must be 1-d arrays of equal length")

    @property
    def n(self) -> int:
        """Length of the session grid."""
        return int(self.diff.shape[0])

    @property
    def valid(self) -> BoolArray:
        """Labelled minutes that have data on both days."""
        return self.label & np.isfinite(self.diff)

    def effect(self) -> float:
        """Mean ``diff`` over valid labelled minutes (NaN if there are none)."""
        v = self.valid
        return float(self.diff[v].mean()) if v.any() else math.nan


def pooled(days: Sequence[DaySeries]) -> tuple[float, int]:
    """Minute-weighted pooled effect and the number of minutes behind it."""
    total = sum(float(d.diff[d.valid].sum()) for d in days)
    count = sum(int(d.valid.sum()) for d in days)
    return (total / count if count else math.nan), count


# --- circular-shift permutation -------------------------------------------------------


def rotation_sums(day: DaySeries) -> tuple[FloatArray, FloatArray]:
    """Sum and count of ``diff`` over the labels rotated by every shift ``k`` (0..n-1).

    Row ``k`` uses ``label`` rotated right by ``k`` (``np.roll(label, k)``). Index 0 is the
    observed labelling.
    """
    n = day.n
    finite = np.isfinite(day.diff)
    d0 = np.where(finite, day.diff, 0.0)
    idx = (np.arange(n)[None, :] - np.arange(n)[:, None]) % n
    rotated = day.label[idx]
    sums = np.where(rotated, d0[None, :], 0.0).sum(axis=1)
    counts = (rotated & finite[None, :]).sum(axis=1).astype(np.float64)
    return sums, counts


def draw_shifts(
    lengths: Sequence[int], n_rotations: int, rng: np.random.Generator
) -> list[IntArray]:
    """Independent uniform shifts in ``0..n_d-1`` for each day, ``n_rotations`` each."""
    return [rng.integers(0, n, size=n_rotations, dtype=np.int64) for n in lengths]


@dataclass(frozen=True)
class PermutationResult:
    """Two-sided circular-shift permutation test of the pooled effect."""

    observed: float
    p_value: float
    rotations: int
    n_extreme: int
    """Rotations with ``|T_b| >= |T_obs|`` (rotations with no data count as extreme)."""

    def to_dict(self) -> dict[str, float | int]:
        """JSON-ready form."""
        return {
            "observed": self.observed,
            "p_value": self.p_value,
            "rotations": self.rotations,
            "n_extreme": self.n_extreme,
        }


def rotated_effects(days: Sequence[DaySeries], shifts: Sequence[IntArray]) -> FloatArray:
    """Pooled effect under each joint draw of per-day shifts."""
    if len(days) != len(shifts):
        raise ValueError("one shift vector per day is required")
    num = np.zeros(len(shifts[0]) if shifts else 0)
    den = np.zeros_like(num)
    for day, k in zip(days, shifts, strict=True):
        if len(k) != len(num):
            raise ValueError("every day needs the same number of rotations")
        s, c = rotation_sums(day)
        num += s[k]
        den += c[k]
    with np.errstate(invalid="ignore", divide="ignore"):
        out: FloatArray = num / den
    return out


def permutation_test(days: Sequence[DaySeries], shifts: Sequence[IntArray]) -> PermutationResult:
    """p = (1 + #extreme) / (B + 1), two-sided on the pooled effect."""
    observed, _ = pooled(days)
    b = len(shifts[0]) if shifts else 0
    if math.isnan(observed) or b == 0:
        return PermutationResult(observed, math.nan, b, 0)
    null = rotated_effects(days, shifts)
    threshold = abs(observed) * (1 - _TIE_RTOL)
    extreme = ~(np.abs(null) < threshold)  # NaN (no data after rotation) counts as extreme
    n_extreme = int(extreme.sum())
    return PermutationResult(observed, (1 + n_extreme) / (b + 1), b, n_extreme)


# --- moving-block bootstrap -----------------------------------------------------------


@dataclass(frozen=True)
class BlockDraw:
    """Block starts and ends (exclusive) for one day, shape ``(resamples, n_blocks)``."""

    starts: IntArray
    ends: IntArray


def draw_blocks(
    lengths: Sequence[int], resamples: int, block: int, rng: np.random.Generator
) -> list[BlockDraw]:
    """Moving-block bootstrap draws per day.

    A day of ``n`` minutes is rebuilt from ``ceil(n / block)`` blocks of consecutive
    minutes whose starts are uniform over ``0..n-block`` (non-circular); the last block is
    truncated so the resample has exactly ``n`` minutes.
    """
    if block <= 0:
        raise ValueError("block must be positive")
    draws: list[BlockDraw] = []
    for n in lengths:
        size = min(block, n)
        n_blocks = math.ceil(n / size)
        lens = np.full(n_blocks, size, dtype=np.int64)
        lens[-1] = n - size * (n_blocks - 1)
        starts = rng.integers(0, n - size + 1, size=(resamples, n_blocks), dtype=np.int64)
        draws.append(BlockDraw(starts=starts, ends=starts + lens[None, :]))
    return draws


@dataclass(frozen=True)
class BootstrapResult:
    """Percentile interval of the pooled effect."""

    lo: float
    hi: float
    level: float
    resamples: int
    n_undefined: int
    """Resamples with no labelled minute that has data (dropped from the quantiles)."""
    se: float

    def to_dict(self) -> dict[str, float | int]:
        """JSON-ready form."""
        return {
            "lo": self.lo,
            "hi": self.hi,
            "level": self.level,
            "resamples": self.resamples,
            "n_undefined": self.n_undefined,
            "se": self.se,
        }


def bootstrap_effects(days: Sequence[DaySeries], draws: Sequence[BlockDraw]) -> FloatArray:
    """Pooled effect in each bootstrap resample."""
    if len(days) != len(draws):
        raise ValueError("one block draw per day is required")
    if not days:
        return np.zeros(0)
    num = np.zeros(draws[0].starts.shape[0])
    den = np.zeros_like(num)
    for day, draw in zip(days, draws, strict=True):
        v = day.valid
        csum = np.concatenate([[0.0], np.cumsum(np.where(v, day.diff, 0.0))])
        ccnt = np.concatenate([[0], np.cumsum(v)]).astype(np.float64)
        num += (csum[draw.ends] - csum[draw.starts]).sum(axis=1)
        den += (ccnt[draw.ends] - ccnt[draw.starts]).sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        out: FloatArray = num / den
    return out


def block_bootstrap(
    days: Sequence[DaySeries], draws: Sequence[BlockDraw], level: float
) -> BootstrapResult:
    """Percentile interval at ``level`` from the block draws."""
    effects = bootstrap_effects(days, draws)
    ok = effects[np.isfinite(effects)]
    n_undef = int(effects.size - ok.size)
    if ok.size == 0:
        return BootstrapResult(math.nan, math.nan, level, int(effects.size), n_undef, math.nan)
    alpha = 1.0 - level
    lo, hi = np.quantile(ok, [alpha / 2, 1 - alpha / 2])
    se = float(ok.std(ddof=1)) if ok.size > 1 else math.nan
    return BootstrapResult(float(lo), float(hi), level, int(effects.size), n_undef, se)


# --- label subsets --------------------------------------------------------------------


def episodes(rain: BoolArray, max_gap: int) -> list[tuple[int, int]]:
    """Rain episodes as ``(first, last)`` grid indices (inclusive).

    Consecutive rain minutes separated by at most ``max_gap`` non-rain minutes belong to
    the same episode.
    """
    idx = np.flatnonzero(rain)
    if idx.size == 0:
        return []
    out: list[tuple[int, int]] = []
    first = prev = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - prev - 1 > max_gap:
            out.append((first, prev))
            first = i
        prev = i
    out.append((first, prev))
    return out


def onset_mask(rain: BoolArray, max_gap: int, onset_minutes: int) -> BoolArray:
    """Rain minutes within the first ``onset_minutes`` of each episode's start."""
    window = np.zeros_like(rain, dtype=bool)
    for first, _ in episodes(rain, max_gap):
        window[first : first + onset_minutes] = True
    out: BoolArray = window & rain
    return out


def shift_labels(label: BoolArray, minutes: int) -> BoolArray:
    """Labels moved ``minutes`` later (negative: earlier), not wrapped; vacated minutes False."""
    out = np.zeros_like(label, dtype=bool)
    n = label.shape[0]
    if abs(minutes) >= n:
        return out
    if minutes >= 0:
        out[minutes:] = label[: max(n - minutes, 0)]
    else:
        out[: n + minutes] = label[-minutes:]
    return out
