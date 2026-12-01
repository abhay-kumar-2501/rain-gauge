"""Signal-injection sensitivity analysis of the null kill test (post hoc, exploratory).

**This is a post-hoc sensitivity analysis, not a hypothesis test.** It was written after
the kill test returned ``null`` (inconclusive) and changes nothing pre-registered: not the
verdict, not the thresholds, not PRECOMMIT.md, not the config. It answers one question:
*how large a rain-driven delay of fast ES->SPY response mass (a stylised stand-in for a
fiber fallback) could the kill test have missed?*

Interpretation limit: the histogram measures *market response mass*, not *traffic*. If one
firm drops to fiber, competitors on surviving microwave paths still respond at ~4 ms, so
this analysis bounds *delayed responses*, not how much traffic travels over fiber. The
result is an upper bound on the share of fast ES->SPY response mass delayed by ~2.5 ms.

Injection model (fiber reroute):

* In every labelled storm-day minute, a fraction ``f`` of the ES->SPY response mass in the
  fast (microwave) window ``features.fast_window_ms`` is moved :data:`SHIFT_MS` later
  (fiber is ~6.5 ms one way, ~2.5 ms behind microwave). The fast window 3.8-5.5 ms lands
  at 6.3-8.0 ms, inside the slow window, so mass is conserved bin by bin and the baseline
  windows (negative lags) are untouched.
* The injection acts on the raw per-minute P6 counts (replicate 0). The features are then
  recomputed exactly as P7 does (:func:`pipeline.features.apply_fallback`, trimming,
  :func:`pipeline.features.features_from_counts`); at ``f = 0`` this reproduces the P7
  files bit for bit (checked at run time and reported).
* Count noise. ``binomial`` mode (the default, used for power) moves
  ``sign(c) * Binomial(|c|, f)`` of each fast-window bin's signed count ``c``. It treats the
  net signed count as the number of responses and assumes independent per-response
  reroutes. Real reroutes are firm-level and intensity-dependent (overdispersed), so the
  power curves are likely optimistic. Median fast-window counts in rain minutes are about
  70-230 per minute (the exact range is computed from the data and reported), so the
  sampling noise is not negligible. ``expected`` mode moves exactly ``f * c`` and gives the
  expected effect of a given ``f``; it is used for the data-excluded bound. Both use the
  raw signed counts: the background level in the fast window is ~0.02 counts per bin on
  the clean (alternative) baseline, i.e. well under 1 count per minute.

Power: the pre-registered estimator (:mod:`pipeline.analysis.effects` primitives: pooled
minute-weighted rain-minus-matched-dry effect, circular-shift permutation p with
``killtest.permutations`` rotations) is rerun after injection, for ``slow_share``,
``slow_share_altbase`` and ``t50`` on ES->SPY, on the kill-test sample (K = 3) and on the
extended sample (K = 6). Replicates use *placebo labels*: each storm day's real rain-label
vector rotated by an independent uniform circular shift, so label run lengths and counts
are the real ones. Rotated labels are placebo labels that can partly overlap real rain
minutes. The same rotations are used for
every ``f`` (common random numbers). Detection criteria per replicate:

* ``p05``: two-sided permutation p < :data:`ALPHA` and a positive effect.
* ``go_no_control``: the pre-registered Go magnitude, same-sign and p conditions
  (``killtest.go``); for K = 6 the same-sign count is scaled to 2/3 of the days.
* ``go``: the full pre-registered Go rule, including the ES->NQ control ratio. The control
  has almost no usable ``slow_share`` minutes, so this is reported for transparency.

``f = 0`` gives the false-positive rate (a validity check: it should be near nominal).
The single realisation with the *actual* rain labels is reported too.

Bounds:

* **Data-excluded f:** the smallest ``f`` whose expected effect (``expected`` mode, actual
  labels; effect after injection minus effect without) exceeds the upper end of the
  observed 95% block-bootstrap interval. It is a one-sided ~97.5% bound (upper end of the
  95% interval), from a block bootstrap over 3 (or 6) day pairs, with no multiplicity
  correction, under this injection model. Linear interpolation on :data:`FINE_F`.
  The pooled effect includes a storm-day-minus-dry-day offset (~+1.44 pp on the alt
  baseline at K = 3, the placebo mean at f = 0); the bootstrap bound counts it as possible
  rain effect, so it is conservative. ``data_excluded_f_permutation`` instead inverts the
  permutation null (smallest f whose expected increment exceeds the observed effect minus
  the 2.5% quantile of the rotation null; one-sided ~97.5%, same caveats), which is
  tighter.
* The pre-registered test uses the uncentered ``|T|``, so ``p < 0.05`` behaves like a
  one-sided 5% test, which is why f = 0 false-positive rates sit near 0.05.
* **80%-power f:** the smallest ``f`` at which the detection rate reaches :data:`POWER`,
  linearly interpolated on the ``f`` grid; ``None`` if never reached.

Limitations: the injection does not move the reverse SPY->ES peak (this affects the primary
baseline and t50, not the alt baseline); ``f`` is averaged over all L50 > 10 km minutes, so
a severe-fade-only effect could be larger per affected minute.

Outputs: ``results/injection_report.json``, ``results/injection_report.md`` and
``results/figures/injection_power.png``.
"""

from __future__ import annotations

import argparse
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from pipeline.analysis.data import SLOW_SHARE, T50, DayPair, OutcomeSpec, load_day
from pipeline.analysis.effects import CONTROL_PAIR, MAIN_PAIR, analyse_subset, resampling_for
from pipeline.analysis.report_io import jsonable, provenance, write_json
from pipeline.analysis.secondary import SLOW_SHARE_ALTBASE
from pipeline.analysis.stats import (
    BoolArray,
    DaySeries,
    FloatArray,
    IntArray,
    draw_shifts,
    permutation_test,
    pooled,
    rng_for,
    rotated_effects,
)
from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.features import Windows, _hist_cube, apply_fallback, features_from_counts
from pipeline.paths import Paths

SHIFT_MS = 2.5
"""Extra one-way delay of the fiber route relative to microwave (~6.5 vs ~4.0 ms)."""

F_GRID: tuple[float, ...] = (
    0.0,
    0.01,
    0.02,
    0.03,
    0.04,
    0.05,
    0.075,
    0.10,
    0.15,
    0.20,
    0.30,
    0.40,
    0.50,
)
"""Injected fractions for the power curves."""

FINE_F: FloatArray = np.round(np.arange(0.0, 1.0 + 1e-9, 0.0025), 6)
"""Fractions for the expected-effect curve (data-excluded bound)."""

DEFAULT_REPLICATES = 1000
POWER = 0.8
ALPHA = 0.05

BINOMIAL = "binomial"
EXPECTED = "expected"
MODES = (BINOMIAL, EXPECTED)

OUTCOMES: tuple[OutcomeSpec, ...] = (SLOW_SHARE, SLOW_SHARE_ALTBASE, T50)
CRITERIA: tuple[str, ...] = ("p05", "go_no_control", "go")


# --- injection on counts ------------------------------------------------------------------


def shift_bins(cfg: ProjectConfig, shift_ms: float = SHIFT_MS) -> int:
    """``shift_ms`` in whole histogram bins (raises if it is not a whole number of bins)."""
    exact = shift_ms * 1e6 / cfg.histogram.bin_ns
    n = round(exact)
    if abs(exact - n) > 1e-9:
        raise ValueError(f"shift {shift_ms} ms is not a whole number of bins")
    return n


def inject(
    counts: FloatArray,
    rows: BoolArray,
    f: float,
    source: slice,
    shift: int,
    rng: np.random.Generator | None = None,
) -> FloatArray:
    """Move a fraction ``f`` of the counts in ``source`` bins ``shift`` bins later.

    ``counts`` is (minutes x bins); only ``rows`` are touched. With ``rng`` the moved count
    per bin is ``sign(c) * Binomial(|c|, f)`` (counts must be whole numbers); without it the
    expected amount ``f * c`` is moved. Mass is conserved per row.
    """
    if not 0.0 <= f <= 1.0:
        raise ValueError("f must lie in [0, 1]")
    lo, hi = source.start, source.stop
    if lo is None or hi is None or shift <= 0 or hi + shift > counts.shape[1]:
        raise ValueError("shift must be positive and keep the source window on the grid")
    out = np.array(counts, dtype=np.float64, copy=True)
    if f == 0.0 or not rows.any():
        return out
    src = out[rows, lo:hi]
    if rng is None:
        moved = f * src
    else:
        mag = np.abs(src)
        if not np.allclose(mag, np.round(mag)):
            raise ValueError("binomial injection needs whole-number counts")
        moved = np.sign(src) * rng.binomial(np.round(mag).astype(np.int64), f)
    out[rows, lo:hi] = src - moved
    out[rows, lo + shift : hi + shift] += moved
    return out


# --- per-day counts -----------------------------------------------------------------------


@dataclass(frozen=True)
class DayCounts:
    """Raw replicate-0 P6 counts of one storm day on ES->SPY, ready for re-featuring."""

    day: date
    counts: FloatArray
    """(untrimmed session minutes x bins)."""
    use_fallback: BoolArray
    """Untrimmed minutes that P7 replaces by their trailing EWMA."""
    keep_idx: IntArray
    """Untrimmed row of each analysis-grid minute."""
    excluded: BoolArray
    """Analysis-grid minutes removed by the exclusion calendar."""


def load_day_counts(cfg: ProjectConfig, paths: Paths, day: date) -> DayCounts:
    """Read ``hist/es_spy/<day>`` (replicate 0) and the P7 exclusion flags for ``day``."""
    hist = pl.read_parquet(paths.histograms(MAIN_PAIR.value, day)).filter(pl.col("replicate") == 0)
    all_minutes = cfg.session.minutes_utc(day, trimmed=False)
    counts, n_trig = _hist_cube(hist, all_minutes)
    trimmed = cfg.session.minutes_utc(day, trimmed=True)
    keep = all_minutes.is_in(trimmed.implode()).to_numpy()
    feats = (
        pl.read_parquet(paths.features(day))
        .filter(pl.col("pair") == MAIN_PAIR.value)
        .sort("minute_utc")
    )
    if not feats.get_column("minute_utc").equals(trimmed.alias("minute_utc")):
        raise ValueError(f"{day}: P7 minutes do not match the trimmed session grid")
    return DayCounts(
        day=day,
        counts=counts[:, 0, :],
        use_fallback=n_trig[:, 0] < cfg.features.min_triggers_per_min,
        keep_idx=np.flatnonzero(keep).astype(np.int64),
        excluded=feats.get_column("excluded").to_numpy().astype(bool),
    )


def injected_features(
    cfg: ProjectConfig,
    w: Windows,
    dc: DayCounts,
    label: BoolArray,
    f: float,
    shift: int,
    rng: np.random.Generator | None,
) -> dict[str, FloatArray]:
    """Outcome columns on the analysis grid after injecting into the ``label`` minutes.

    Same steps as :func:`pipeline.features.pair_features` (fallback on the untrimmed day,
    then trim, then :func:`features_from_counts`); excluded minutes are NaN as in
    :class:`pipeline.analysis.data.DayFrame`.
    """
    rows = np.zeros(dc.counts.shape[0], dtype=bool)
    rows[dc.keep_idx[label]] = True
    counts = inject(dc.counts, rows, f, w.fast, shift, rng)
    eff = apply_fallback(counts[:, None, :], dc.use_fallback, cfg.features.fallback_window_min)
    feats = features_from_counts(eff[dc.keep_idx, 0, :], w)
    out: dict[str, FloatArray] = {}
    for o in OUTCOMES:
        v = np.asarray(feats[o.column], dtype=np.float64)
        out[o.column] = np.where(dc.excluded | ~np.isfinite(v), np.nan, v)
    return out


# --- the estimator on injected values -----------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """A storm/dry sample (K pairs) with its raw storm-day counts and rain labels."""

    name: str
    pairs: list[DayPair]
    counts: list[DayCounts]
    rain: list[BoolArray]

    @property
    def k(self) -> int:
        """Number of storm/dry pairs."""
        return len(self.pairs)

    @property
    def min_days_same_sign(self) -> int:
        """Go same-sign count: the configured count for K = 3, scaled to 2/3 of K beyond."""
        return math.ceil(2 * self.k / 3)


def _go_threshold(cfg: ProjectConfig, outcome: OutcomeSpec) -> float:
    return cfg.killtest.go.t50_ms if outcome is T50 else cfg.killtest.go.slow_share_pp


def evaluate(
    cfg: ProjectConfig,
    sample: Sample,
    storm_values: Sequence[dict[str, FloatArray]],
    labels: Sequence[BoolArray],
    shifts: Sequence[IntArray] | None,
) -> dict[str, dict[str, Any]]:
    """Pooled effect, permutation p and detection flags per outcome.

    ``storm_values`` replaces the storm-day ES->SPY outcome columns; dry days and the ES->NQ
    control are the P7 values. ``shifts=None`` skips the permutation test (effect only).
    """
    go = cfg.killtest.go
    min_same = go.min_days_same_sign if sample.k == 3 else sample.min_days_same_sign
    out: dict[str, dict[str, Any]] = {}
    for o in OUTCOMES:
        days = [
            DaySeries((sv[o.column] - p.dry.value(MAIN_PAIR, o.column)) * o.scale, lab)
            for sv, p, lab in zip(storm_values, sample.pairs, labels, strict=True)
        ]
        effect, n = pooled(days)
        res: dict[str, Any] = {"effect": effect, "n": n}
        if shifts is None:
            out[o.name] = res
            continue
        p = permutation_test(days, shifts).p_value
        days_pos = sum(1 for d in days if d.effect() > 0)
        ctrl_days = [
            DaySeries(p_.diff(CONTROL_PAIR, o), lab)
            for p_, lab in zip(sample.pairs, labels, strict=True)
        ]
        ctrl, _ = pooled(ctrl_days)
        ratio = (
            abs(ctrl) / abs(effect)
            if math.isfinite(ctrl) and math.isfinite(effect) and effect != 0
            else math.nan
        )
        go_nc = bool(effect >= _go_threshold(cfg, o) and days_pos >= min_same and p < go.p)
        res |= {
            "p": p,
            "days_positive": days_pos,
            "control_ratio": ratio,
            "p05": bool(p < ALPHA and effect > 0),
            "go_no_control": go_nc,
            "go": bool(go_nc and ratio < go.control_ratio_max),
        }
        out[o.name] = res
    return out


def _thin_rng(cfg: ProjectConfig, key: str) -> np.random.Generator:
    return rng_for(cfg.seeds.permutation, f"injection:thin:{key}")


def values_for(
    cfg: ProjectConfig,
    w: Windows,
    sample: Sample,
    labels: Sequence[BoolArray],
    f: float,
    shift: int,
    mode: str,
    key: str,
) -> list[dict[str, FloatArray]]:
    """Injected storm-day outcome columns for every day of ``sample``."""
    out = []
    for i, (dc, lab) in enumerate(zip(sample.counts, labels, strict=True)):
        rng = _thin_rng(cfg, f"{key}:{i}:{f:.6f}") if mode == BINOMIAL else None
        out.append(injected_features(cfg, w, dc, lab, f, shift, rng))
    return out


def identity_check(cfg: ProjectConfig, w: Windows, sample: Sample, shift: int) -> dict[str, Any]:
    """Max |recomputed - P7| per outcome at f = 0 (must be 0) and NaN-pattern agreement."""
    vals = values_for(cfg, w, sample, sample.rain, 0.0, shift, EXPECTED, "identity")
    out: dict[str, Any] = {}
    for o in OUTCOMES:
        diffs, same_nan = [], True
        for v, p in zip(vals, sample.pairs, strict=True):
            ref = p.storm.value(MAIN_PAIR, o.column)
            same_nan &= bool(np.array_equal(np.isnan(v[o.column]), np.isnan(ref)))
            d = np.abs(v[o.column] - ref)
            diffs.append(float(np.nanmax(d)) if np.isfinite(d).any() else 0.0)
        out[o.name] = {"max_abs_diff": max(diffs), "nan_pattern_equal": same_nan}
    return out


# --- curves -------------------------------------------------------------------------------


def expected_curve(
    cfg: ProjectConfig, w: Windows, sample: Sample, shift: int, f_values: FloatArray
) -> dict[str, list[float]]:
    """Expected effect increment (effect(f) - effect(0)) with the actual rain labels."""
    base = evaluate(
        cfg,
        sample,
        values_for(cfg, w, sample, sample.rain, 0.0, shift, EXPECTED, "x"),
        sample.rain,
        None,
    )
    out: dict[str, list[float]] = {o.name: [] for o in OUTCOMES}
    for f in f_values:
        vals = values_for(cfg, w, sample, sample.rain, float(f), shift, EXPECTED, "x")
        res = evaluate(cfg, sample, vals, sample.rain, None)
        for o in OUTCOMES:
            out[o.name].append(res[o.name]["effect"] - base[o.name]["effect"])
    return out


def first_crossing(x: Sequence[float], y: Sequence[float], level: float) -> float | None:
    """Smallest x where y first reaches ``level`` (linear interpolation); None if never."""
    for i, yi in enumerate(y):
        if math.isfinite(yi) and yi >= level:
            if i == 0:
                return float(x[0])
            y0 = y[i - 1]
            if not math.isfinite(y0) or yi == y0:
                return float(x[i])
            return float(x[i - 1] + (level - y0) * (x[i] - x[i - 1]) / (yi - y0))
    return None


def actual_label_curve(
    cfg: ProjectConfig,
    w: Windows,
    sample: Sample,
    shift: int,
    f_grid: Sequence[float],
    shifts: Sequence[IntArray],
) -> dict[str, list[dict[str, Any]]]:
    """One realisation per f with the real rain labels, both injection modes."""
    out: dict[str, list[dict[str, Any]]] = {}
    for mode in MODES:
        rows = []
        for f in f_grid:
            vals = values_for(cfg, w, sample, sample.rain, f, shift, mode, f"{sample.name}:actual")
            rows.append({"f": f, **evaluate(cfg, sample, vals, sample.rain, shifts)})
        out[mode] = rows
    return out


def power_curve(
    cfg: ProjectConfig,
    w: Windows,
    sample: Sample,
    shift: int,
    f_grid: Sequence[float],
    n_rep: int,
    mode: str,
    shifts: Sequence[IntArray],
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Detection rates over ``n_rep`` placebo-label replicates for every f."""
    lengths = [p.storm.n for p in sample.pairs]
    rng = rng_for(cfg.seeds.permutation, f"injection:labels:{sample.name}")
    rotations = np.stack([rng.integers(0, n, size=n_rep) for n in lengths], axis=1)
    hits = {
        o.name: {c: np.zeros((len(f_grid), n_rep), dtype=bool) for c in CRITERIA} for o in OUTCOMES
    }
    effects = {o.name: np.full((len(f_grid), n_rep), np.nan) for o in OUTCOMES}
    t0 = time.monotonic()
    for r in range(n_rep):
        labels = [np.roll(lab, int(k)) for lab, k in zip(sample.rain, rotations[r], strict=True)]
        for j, f in enumerate(f_grid):
            vals = values_for(cfg, w, sample, labels, f, shift, mode, f"{sample.name}:{mode}:{r}")
            res = evaluate(cfg, sample, vals, labels, shifts)
            for o in OUTCOMES:
                effects[o.name][j, r] = res[o.name]["effect"]
                for c in CRITERIA:
                    hits[o.name][c][j, r] = res[o.name][c]
        if progress is not None and (r + 1) % 50 == 0:
            progress(
                f"{sample.name} {mode}: {r + 1}/{n_rep} replicates ({time.monotonic() - t0:.0f} s)"
            )
    rates: dict[str, Any] = {}
    for o in OUTCOMES:
        rates[o.name] = {
            "mean_effect": np.nanmean(effects[o.name], axis=1).tolist(),
            **{c: hits[o.name][c].mean(axis=1).tolist() for c in CRITERIA},
            "power80_f": {
                c: first_crossing(f_grid, hits[o.name][c].mean(axis=1).tolist(), POWER)
                for c in CRITERIA
            },
        }
    return {
        "mode": mode,
        "replicates": n_rep,
        "f": list(f_grid),
        "outcomes": rates,
        "false_positive_rate_f0": {
            o.name: {c: float(hits[o.name][c][f_grid.index(0.0), :].mean()) for c in CRITERIA}
            for o in OUTCOMES
        }
        if 0.0 in f_grid
        else None,
    }


# --- driver -------------------------------------------------------------------------------


def load_sample(
    cfg: ProjectConfig, paths: Paths, name: str, storm: Sequence[date], dry: Sequence[date]
) -> Sample:
    """Storm/dry pairs, raw storm counts and rain labels (``L50 > threshold``)."""
    pairs = [
        DayPair(storm=load_day(cfg, paths, s), dry=load_day(cfg, paths, d))
        for s, d in zip(storm, dry, strict=True)
    ]
    counts = [load_day_counts(cfg, paths, s) for s in storm]
    rain = [p.storm.label_above("L50", cfg.weather.l50_km_threshold) for p in pairs]
    return Sample(name=name, pairs=pairs, counts=counts, rain=rain)


def _draw_key(sample: Sample) -> str:
    """Kill-test draw key: "rain" for K = 3, "extended" for K = 6."""
    return "rain" if sample.k == 3 else "extended"


def kill_test_shifts(cfg: ProjectConfig, sample: Sample) -> list[IntArray]:
    """The kill test's own rotation draws for ``sample`` (key ``perm:rain`` / ``perm:extended``)."""
    return resampling_for(cfg, _draw_key(sample), [p.storm.n for p in sample.pairs]).shifts


def observed(cfg: ProjectConfig, sample: Sample) -> dict[str, dict[str, float]]:
    """Observed effects and 95% intervals with the pre-registered estimator.

    Draw keys match :mod:`pipeline.analysis.killtest` / ``secondary`` ("rain" for K = 3,
    "extended" for K = 6), so K = 3 reproduces the kill-test report.
    """
    key = _draw_key(sample)
    sub = analyse_subset(
        cfg, f"injection_obs_{sample.name}", "", sample.pairs, sample.rain, OUTCOMES, key=key
    )
    return {
        name: {
            "effect": e.effect,
            "lo": e.bootstrap.lo,
            "hi": e.bootstrap.hi,
            "p": e.permutation.p_value,
            "n": e.n,
        }
        for name, e in sub.main.items()
    }


def fast_count_medians(w: Windows, sample: Sample) -> list[float]:
    """Per storm day: median fast-window signed count per rain minute (raw P6 counts)."""
    out = []
    for dc, lab in zip(sample.counts, sample.rain, strict=True):
        rows = dc.keep_idx[lab]
        fast = dc.counts[rows][:, w.fast].sum(axis=1)
        out.append(float(np.median(fast)) if rows.size else math.nan)
    return out


def permutation_excluded(
    cfg: ProjectConfig,
    w: Windows,
    sample: Sample,
    shift: int,
    curve: dict[str, list[float]],
    shifts: Sequence[IntArray],
) -> dict[str, float | None]:
    """Data-excluded f from inverting the permutation null (one-sided ~97.5%).

    Under injected increment ``d`` the observed effect is ``null + d``; ``d`` is rejected when
    ``effect - d`` falls below the 2.5% quantile of the rotation null (which carries the
    storm-minus-dry offset), i.e. for ``d > effect - q_0.025``.
    """
    vals = values_for(cfg, w, sample, sample.rain, 0.0, shift, EXPECTED, "x")
    out: dict[str, float | None] = {}
    for o in OUTCOMES:
        days = [
            DaySeries((sv[o.column] - p.dry.value(MAIN_PAIR, o.column)) * o.scale, lab)
            for sv, p, lab in zip(vals, sample.pairs, sample.rain, strict=True)
        ]
        effect, _ = pooled(days)
        null = rotated_effects(days, shifts)
        q = float(np.quantile(null[np.isfinite(null)], 0.025))
        out[o.name] = first_crossing(FINE_F.tolist(), curve[o.name], effect - q)
    return out


def analyse_sample(
    cfg: ProjectConfig,
    sample: Sample,
    *,
    f_grid: Sequence[float],
    n_rep: int,
    modes: Sequence[str],
    shift_ms: float,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Everything for one sample: identity check, observed CI, bounds and power curves."""
    w = Windows.from_config(cfg)
    shift = shift_bins(cfg, shift_ms)
    shifts = draw_shifts(
        [p.storm.n for p in sample.pairs],
        cfg.killtest.permutations,
        rng_for(cfg.seeds.permutation, f"injection:perm:{sample.name}"),
    )
    obs = observed(cfg, sample)
    # actual-labels table: exactly the kill-test permutation draws (same key path)
    actual_shifts = kill_test_shifts(cfg, sample)
    curve = expected_curve(cfg, w, sample, shift, FINE_F)
    excluded = {
        o.name: first_crossing(FINE_F.tolist(), curve[o.name], obs[o.name]["hi"]) for o in OUTCOMES
    }
    excluded_perm = permutation_excluded(cfg, w, sample, shift, curve, actual_shifts)
    fast_med = fast_count_medians(w, sample)
    # f needed for the expected effect to reach the Go magnitude
    go_mag = {
        o.name: first_crossing(FINE_F.tolist(), curve[o.name], _go_threshold(cfg, o))
        for o in OUTCOMES
    }
    per_unit = {
        o.name: {
            f"{f:g}": float(np.interp(f, FINE_F, curve[o.name])) for f in (0.01, 0.05, 0.1, 0.3)
        }
        for o in OUTCOMES
    }
    power = {
        mode: power_curve(cfg, w, sample, shift, f_grid, n_rep, mode, shifts, progress)
        for mode in modes
    }
    return {
        "name": sample.name,
        "K": sample.k,
        "storm_days": [p.storm.day for p in sample.pairs],
        "dry_days": [p.dry.day for p in sample.pairs],
        "rain_minutes_per_day": [int(r.sum()) for r in sample.rain],
        "go_min_days_same_sign": cfg.killtest.go.min_days_same_sign
        if sample.k == 3
        else sample.min_days_same_sign,
        "identity_check_f0": identity_check(cfg, w, sample, shift),
        "observed": obs,
        "expected_effect_curve": {"f": FINE_F.tolist(), **curve},
        "expected_effect_at": per_unit,
        "data_excluded_f": excluded,
        "data_excluded_f_permutation": excluded_perm,
        "median_fast_count_per_rain_minute": fast_med,
        "f_for_go_magnitude": go_mag,
        "actual_labels": actual_label_curve(cfg, w, sample, shift, f_grid, actual_shifts),
        "power": power,
    }


def run_injection(
    cfg: ProjectConfig,
    paths: Paths,
    *,
    n_rep: int = DEFAULT_REPLICATES,
    f_grid: Sequence[float] = F_GRID,
    modes: Sequence[str] = MODES,
    shift_ms: float = SHIFT_MS,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run K = 3 and (if configured) K = ``secondary.K_extended``; return the report dict."""
    d = cfg.dates
    samples = [load_sample(cfg, paths, "K3", d.killtest_storm, d.killtest_dry)]
    k_ext = cfg.secondary.K_extended
    ext_storm = (*d.killtest_storm, *d.extended_storm)[:k_ext]
    ext_dry = (*d.killtest_dry, *d.extended_dry)[:k_ext]
    if len(ext_storm) > len(d.killtest_storm):
        samples.append(load_sample(cfg, paths, f"K{len(ext_storm)}", ext_storm, ext_dry))
    results = {
        s.name: analyse_sample(
            cfg, s, f_grid=f_grid, n_rep=n_rep, modes=modes, shift_ms=shift_ms, progress=progress
        )
        for s in samples
    }
    return {
        "title": "Signal-injection sensitivity analysis (post hoc; does not change the verdict)",
        "status": "post-hoc sensitivity analysis, exploratory; the pre-registered verdict, "
        "thresholds and config are unchanged",
        "provenance": provenance(),
        "settings": {
            "shift_ms": shift_ms,
            "shift_bins": shift_bins(cfg, shift_ms),
            "source_window_ms": list(cfg.features.fast_window_ms),
            "slow_window_ms": list(cfg.features.slow_window_ms),
            "f_grid": list(f_grid),
            "replicates": n_rep,
            "modes": list(modes),
            "permutations": cfg.killtest.permutations,
            "alpha": ALPHA,
            "power_target": POWER,
            "seed_permutation": cfg.seeds.permutation,
            "placebo_labels": "real rain-label vector of each storm day rotated by an "
            "independent uniform circular shift; same rotations for every f",
            "go": cfg.killtest.go.model_dump(mode="json"),
        },
        "samples": results,
    }


# --- report -------------------------------------------------------------------------------


def _fmt_f(x: float | None, cap: float) -> str:
    if x is None:
        return f"> {cap * 100:g}%"
    return f"{x * 100:.1f}%"


def _fmt(x: float | None, nd: int = 3) -> str:
    return "n/a" if x is None or not math.isfinite(x) else f"{x:.{nd}f}"


_LABEL = {
    "slow_share": "slow_share (primary baseline)",
    "slow_share_altbase": "slow_share_altbase (alt. baseline)",
    "t50": "t50",
}
_UNIT = {"slow_share": "pp", "slow_share_altbase": "pp", "t50": "ms"}


_BOUND_QUAL = (
    "one-sided ~97.5% (upper end of the 95% block-bootstrap interval), block bootstrap over "
    "{k} day pairs, no multiplicity correction, under this injection model"
)


def _pct(x: float | None, cap: float = 1.0) -> str:
    return _fmt_f(x, cap)


def headline(doc: dict[str, Any]) -> str:
    """Top-of-report headline sentence(s) with the final numbers."""
    fmax = max(doc["settings"]["f_grid"])
    parts = []
    for r in doc["samples"].values():
        pw = r["power"][BINOMIAL] if BINOMIAL in r["power"] else next(iter(r["power"].values()))
        x = r["data_excluded_f"]["slow_share_altbase"]
        y = r["data_excluded_f"]["slow_share"]
        z = pw["outcomes"]["slow_share_altbase"]["power80_f"]["p05"]
        parts.append((r["K"], _pct(x), _pct(y), _fmt_f(z, fmax)))
    k0, x0, y0, z0 = parts[0]
    text = (
        "Post hoc, under a stylised model where rain delays a uniform fraction of fast ES->SPY "
        f"response mass by 2.5 ms, the clean-baseline data rule out delays above about {x0} of "
        f"that mass (one-sided 97.5%; {y0} on the noisier pre-registered primary baseline), "
        f"and the {k0}-day test had 80% power from about {z0}. "
        "This limits delayed market responses, not how much traffic travels over fiber."
    )
    for k, x, y, z in parts[1:]:
        text += (
            f" With {k} day pairs: about {x} (clean baseline), {y} (primary), "
            f"80% power from about {z}."
        )
    return text


def render_markdown(doc: dict[str, Any]) -> str:
    """Human-readable report from the JSON document."""
    s = doc["settings"]
    fmax = max(s["f_grid"])
    fast_all = [
        v
        for r in doc["samples"].values()
        for v in r["median_fast_count_per_rain_minute"]
        if v is not None and math.isfinite(v)
    ]
    fast_lo, fast_hi = min(fast_all), max(fast_all)
    lines = [
        "# Signal-injection sensitivity analysis",
        "",
        f"> **{headline(doc)}**",
        "",
        "> **Post-hoc sensitivity analysis, not a hypothesis test.** Written after the kill "
        "test returned `null` (inconclusive). It changes nothing pre-registered: the verdict, "
        "the thresholds, PRECOMMIT.md and `config/project.yaml` are untouched. "
        "Generated by `pipeline.analysis.injection`; nothing here is typed by hand.",
        "",
        f"Pipeline commit `{doc['provenance']['pipeline_commit']}`.",
        "",
        "## Question",
        "",
        "If rain had delayed a fraction *f* of fast (microwave) ES->SPY response mass by "
        f"{s['shift_ms']} ms (the extra delay of a fiber route), how large would *f* have to "
        "be for the kill test to see it, and which *f* do the data already exclude? The "
        "result is an upper bound on the share of fast ES->SPY response mass delayed by "
        f"~{s['shift_ms']} ms. The histogram measures market response mass, not traffic: if "
        "one firm drops to fiber, competitors on surviving microwave paths still respond at "
        "~4 ms, so this bounds delayed responses, not how much traffic travels over fiber.",
        "",
        "## Method",
        "",
        f"- **Injection.** In each labelled storm-day minute, a fraction *f* of the signed "
        f"counts in the fast window {s['source_window_ms']} ms is moved {s['shift_bins']} bins "
        f"(+{s['shift_ms']} ms) later, landing inside the slow window {s['slow_window_ms']} ms. "
        "Mass is conserved; baseline windows are untouched. Features are recomputed with the "
        "P7 functions (`apply_fallback`, `features_from_counts`); at f = 0 this reproduces the "
        "P7 files exactly (identity check below).",
        "- **Count noise.** Power uses *binomial* injection: a bin with signed count c moves "
        "sign(c) x Binomial(|c|, f). This treats the net signed count as the number of "
        "responses and assumes independent per-response reroutes; real reroutes are "
        "firm-level and intensity-dependent (overdispersed), so the power curves are likely "
        "optimistic. Median fast-window counts in rain minutes are about "
        f"{fast_lo:.0f}-{fast_hi:.0f} per minute (per storm day, all samples), so the "
        "sampling noise is real. The *expected* mode (moves exactly f x c) gives the expected "
        "effect of f and is used for the data-excluded bound; its power is shown for comparison.",
        f"- **Test.** The pre-registered estimator: pooled minute-weighted rain-minus-matched-dry "
        f"effect, circular-shift permutation p with the full {s['permutations']} rotations "
        f"(seed `seeds.permutation`). Detection = two-sided p < {s['alpha']} with a positive "
        "effect (`p05`), or the Go rule (magnitude, same sign on >= 2 of 3 days [4 of 6 for "
        "K = 6], p < 0.01) without (`go_no_control`) and with (`go`) the ES->NQ control ratio.",
        f"- **Replicates.** {s['replicates']} placebo-label replicates per f: "
        f"{s['placebo_labels']}.",
        "- **Data-excluded f.** Smallest f whose expected effect (actual labels) exceeds the "
        "upper end of the observed 95% block-bootstrap interval: a one-sided ~97.5% bound, "
        "block bootstrap over 3 (K = 3) or 6 (K = 6) day pairs, no multiplicity correction, "
        "under this injection model. A second bound inverts the permutation null instead "
        "(same one-sided ~97.5% level, same caveats). **80%-power f**: smallest f "
        "with detection rate >= 80% (linear interpolation on the f grid).",
        "",
    ]
    for name, r in doc["samples"].items():
        pw = r["power"][BINOMIAL] if BINOMIAL in r["power"] else next(iter(r["power"].values()))
        lines += [
            f"## {name}: storm days {', '.join(map(str, r['storm_days']))}",
            "",
            f"Rain minutes per storm day: {r['rain_minutes_per_day']}. Go same-sign requirement: "
            f">= {r['go_min_days_same_sign']} of {r['K']} days.",
            "",
            "### Bounds",
            "",
            "| Outcome | Observed effect [95% CI] | Effect per 10% f | Data-excluded f | "
            "Data-excluded f (permutation-inverted) | f for Go magnitude | 80% power, p<0.05 | "
            "80% power, Go w/o control | "
            "80% power, full Go |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for o in OUTCOMES:
            ob = r["observed"][o.name]
            p80 = pw["outcomes"][o.name]["power80_f"]
            lines.append(
                f"| {_LABEL[o.name]} | {_fmt(ob['effect'])} [{_fmt(ob['lo'])}, {_fmt(ob['hi'])}] "
                f"{_UNIT[o.name]} (p = {_fmt(ob['p'], 4)}) "
                f"| {_fmt(r['expected_effect_at'][o.name]['0.1'])} {_UNIT[o.name]} "
                f"| {_fmt_f(r['data_excluded_f'][o.name], 1.0)} "
                f"| {_fmt_f(r['data_excluded_f_permutation'][o.name], 1.0)} "
                f"| {_fmt_f(r['f_for_go_magnitude'][o.name], 1.0)} "
                f"| {_fmt_f(p80['p05'], fmax)} | {_fmt_f(p80['go_no_control'], fmax)} "
                f"| {_fmt_f(p80['go'], fmax)} |"
            )
        fp = pw["false_positive_rate_f0"] or {}
        off = {o.name: pw["outcomes"][o.name]["mean_effect"][pw["f"].index(0.0)] for o in OUTCOMES}
        qual = _BOUND_QUAL.format(k=r["K"])
        lines += [
            "",
            f"Every data-excluded f above is {qual}. Median fast-window count per rain minute, "
            "per storm day: "
            + ", ".join(f"{v:.0f}" for v in r["median_fast_count_per_rain_minute"])
            + ".",
            "",
            "Offset note: the pooled effect includes a storm-day-minus-dry-day offset (placebo "
            "mean effect at f = 0: "
            + "; ".join(f"{o.name} {off[o.name]:+.2f} {_UNIT[o.name]}" for o in OUTCOMES)
            + "). The bootstrap bound counts that offset as possible rain effect, so it is "
            "conservative; inverting the permutation null instead gives "
            + "; ".join(
                f"{o.name} {_fmt_f(r['data_excluded_f_permutation'][o.name], 1.0)}"
                for o in OUTCOMES
            )
            + f" (K = {r['K']}). The pre-registered test uses the uncentered |T|, so p < 0.05 "
            "behaves like a one-sided 5% test, which is why f = 0 false-positive rates sit "
            "near 0.05.",
            "",
            f"False-positive rate at f = 0 ({pw['replicates']} replicates, binomial "
            f"95% half-width ~ {1.96 * math.sqrt(0.05 * 0.95 / pw['replicates']):.3f}): "
            + "; ".join(
                f"{o.name}: p05 {fp[o.name]['p05']:.3f}, Go w/o control "
                f"{fp[o.name]['go_no_control']:.3f}"
                for o in OUTCOMES
                if o.name in fp
            ),
            "",
            "### Detection rate by f (binomial injection, placebo labels)",
            "",
            "| f | " + " | ".join(f"{o.name} p05 | {o.name} Go w/o ctrl" for o in OUTCOMES) + " |",
            "|---|" + "---|---|" * len(OUTCOMES),
        ]
        for j, f in enumerate(pw["f"]):
            cells = []
            for o in OUTCOMES:
                rr = pw["outcomes"][o.name]
                cells += [f"{rr['p05'][j]:.3f}", f"{rr['go_no_control'][j]:.3f}"]
            lines.append(f"| {f * 100:g}% | " + " | ".join(cells) + " |")
        if EXPECTED in r["power"] and BINOMIAL in r["power"]:
            ex = r["power"][EXPECTED]["outcomes"]
            lines += [
                "",
                "Expected-mass injection (no rerouting noise), 80%-power f for p05: "
                + "; ".join(
                    f"{o.name} {_fmt_f(ex[o.name]['power80_f']['p05'], fmax)}" for o in OUTCOMES
                )
                + ".",
            ]
        lines += [
            "",
            "### Actual rain labels (one realisation, binomial injection)",
            "",
            "Permutation draws are exactly the kill-test draws, so the f = 0 row reproduces the "
            "kill-test effect and p.",
            "",
            "| f | " + " | ".join(f"{o.name} effect | p" for o in OUTCOMES) + " |",
            "|---|" + "---|---|" * len(OUTCOMES),
        ]
        for row in r["actual_labels"][BINOMIAL]:
            cells = []
            for o in OUTCOMES:
                cells += [_fmt(row[o.name]["effect"]), _fmt(row[o.name]["p"], 4)]
            lines.append(f"| {row['f'] * 100:g}% | " + " | ".join(cells) + " |")
        idc = r["identity_check_f0"]
        lines += [
            "",
            "Identity check (f = 0 recomputation vs P7 files): "
            + "; ".join(
                f"{k} max |diff| {v['max_abs_diff']:.2g}, NaN pattern "
                f"{'equal' if v['nan_pattern_equal'] else 'DIFFERS'}"
                for k, v in idc.items()
            )
            + ".",
            "",
        ]
    lines += [
        "## Caveats",
        "",
        "- Post hoc and exploratory. The injection model (a uniform fraction of the whole fast "
        "mode moved by exactly +2.5 ms) is one stylised delay; partial reroutes onto slower "
        "wireless routes (microseconds, not milliseconds) are invisible to this design.",
        "- Placebo labels are rotations of the real labels, so injected minutes are typical "
        "storm-day minutes; the real rain minutes were quieter (fewer triggers) than average, "
        "so per-minute noise there is somewhat higher than in the replicates.",
        "- The f = 0 false-positive rate of a rotated label under a rotation test is close to "
        "nominal by construction; it checks the machinery (injection, recomputation, p), not "
        "the exchangeability assumption itself.",
        "- The full Go rule needs an ES->NQ control ratio < 0.25; the control has almost no "
        "usable slow_share minutes, so the full rule essentially cannot fire for slow_share "
        "at any f. Power is therefore quoted for the Go rule without the control condition.",
        "- The primary-baseline slow_share is contaminated by the reverse SPY->ES peak "
        "(pre-unblinding note); its per-minute denominator is smaller and noisier, so its "
        "bootstrap interval is wide. The alternative baseline is the cleaner measure and "
        "the review judged it more valid. Its per-minute values are heavy-tailed (e.g. one "
        "2025-06-12 dry minute at -26.4, i.e. -2643 pp): when a placebo label lands on such a "
        "minute the pooled effect and its rotation null are dominated by it, which is why the "
        "primary power curve plateaus near 0.3 between f = 7.5% and 10% before rising.",
        "- The data-excluded f assumes the observed interval shifts with the injected effect "
        "(a location-shift inversion of the bootstrap interval) and is one-sided ~97.5% (upper "
        "end of the 95% interval), from a block bootstrap over 3 (or 6) day pairs, with no "
        "multiplicity correction, under this injection model.",
        "- The histogram measures *market response mass*, not *traffic*. If one firm drops to "
        "fiber, competitors on surviving microwave paths still respond at ~4 ms, so this "
        "bounds delayed responses, not how much traffic travels over fiber.",
        "- The injection does not move the reverse SPY->ES peak; this affects the primary "
        "baseline and t50, not the alt baseline.",
        "- f is averaged over all L50 > 10 km minutes, so a severe-fade-only effect could be "
        "larger per affected minute.",
        "- Binomial thinning treats the net signed count as the number of responses and assumes "
        "independent per-response reroutes; real reroutes are firm-level and intensity-dependent "
        "(overdispersed), so the power curves are likely optimistic.",
        "- Rotated labels are placebo labels that can partly overlap real rain minutes.",
        "",
    ]
    return "\n".join(lines)


PLOT_F_MAX = 0.30
"""Right edge of the figure's f axis (every curve has reached 1 by then)."""
_SHORT = {"slow_share": "primary", "slow_share_altbase": "alt", "t50": "t50"}
_EXCL_Y = {"slow_share_altbase": 0.62, "t50": 0.52, "slow_share": 0.42}


def plot_power(doc: dict[str, Any], out: Path) -> None:
    """Detection rate vs f, one panel per sample, with the data-excluded f marked."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"slow_share": "#2a78d6", "slow_share_altbase": "#eb6834", "t50": "#1baf7a"}
    ink, muted, grid = "#0b0b0b", "#52514e", "#e4e3df"
    samples = list(doc["samples"].values())
    fig, axes = plt.subplots(
        1, len(samples), figsize=(6.2 * len(samples), 4.9), sharey=True, squeeze=False
    )
    for ax, r in zip(axes[0], samples, strict=True):
        pw = r["power"][BINOMIAL] if BINOMIAL in r["power"] else next(iter(r["power"].values()))
        f = np.asarray(pw["f"]) * 100
        xmax = min(float(f.max()), PLOT_F_MAX * 100)
        keep = f <= xmax + 1e-9
        f = f[keep]
        for o in OUTCOMES:
            rr = pw["outcomes"][o.name]
            c = colors[o.name]
            ax.plot(
                f,
                np.asarray(rr["p05"])[keep],
                color=c,
                lw=2,
                marker="o",
                ms=4,
                label=f"{_LABEL[o.name]}: p<0.05",
            )
            ax.plot(
                f,
                np.asarray(rr["go_no_control"])[keep],
                color=c,
                lw=1.5,
                ls="--",
                label=f"{_LABEL[o.name]}: Go rule (no control)",
            )
            x = r["data_excluded_f"][o.name]
            if x is not None and x * 100 <= xmax:
                ax.axvline(x * 100, color=c, lw=1.2, ls=":", alpha=0.95)
                right = x * 100 > 0.6 * xmax
                ax.text(
                    x * 100 + (-0.3 if right else 0.3),
                    _EXCL_Y[o.name],
                    f"{_SHORT[o.name]}: data exclude f > {x * 100:.1f}%",
                    color=ink,
                    fontsize=7.5,
                    ha="right" if right else "left",
                    va="center",
                    bbox={"boxstyle": "round,pad=0.2", "fc": "#fcfcfb", "ec": c, "lw": 0.8},
                )
        ax.axhline(POWER, color=muted, lw=1, ls="-", alpha=0.6)
        ax.axhline(ALPHA, color=muted, lw=1, ls="-", alpha=0.6)
        ax.text(
            0.99,
            POWER + 0.015,
            "80% power",
            transform=ax.get_yaxis_transform(),
            ha="right",
            va="bottom",
            color=muted,
            fontsize=8,
        )
        ax.text(
            0.99,
            ALPHA + 0.015,
            "nominal 5%",
            transform=ax.get_yaxis_transform(),
            ha="right",
            va="bottom",
            color=muted,
            fontsize=8,
        )
        ax.set_xlim(0, xmax)
        ax.set_ylim(-0.02, 1.02)
        ax.set_xlabel("injected fraction f of fast-mode mass moved +2.5 ms (%)", color=ink)
        ax.set_title(
            f"K = {r['K']} storm/dry pairs  ({pw['replicates']} placebo-label replicates)",
            color=ink,
            fontsize=11,
            pad=16,
        )
        ax.grid(True, color=grid, lw=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(muted)
        ax.tick_params(colors=muted)
    axes[0][0].set_ylabel("detection rate", color=ink)
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=3, frameon=False, fontsize=8.5)
    fig.suptitle(
        "Signal injection (post hoc): power to detect rain-delayed fast response mass\n"
        "dotted verticals: smallest f whose expected effect exceeds the upper end of the "
        "observed 95% CI (one-sided ~97.5%)",
        fontsize=11.5,
        color=ink,
    )
    fig.tight_layout(rect=(0, 0.12, 1, 0.98))
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150, facecolor="#fcfcfb")
    plt.close(fig)


def report_paths(paths: Paths) -> tuple[Path, Path, Path]:
    """JSON, Markdown and figure paths."""
    r = paths.results_dir
    return (
        r / "injection_report.json",
        r / "injection_report.md",
        r / "figures" / "injection_power.png",
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--replicates",
        type=int,
        default=DEFAULT_REPLICATES,
        help=f"placebo-label replicates per f (default {DEFAULT_REPLICATES})",
    )
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=MODES,
        default=list(MODES),
        help="injection modes for the power curves (default: both)",
    )


def run(ctx: StageContext) -> None:
    """Stage entry point (configured sample only: use --all)."""
    if not ctx.all_dates:
        raise ValueError("the injection analysis uses the configured storm/dry sample; use --all")
    doc = run_injection(
        ctx.config,
        ctx.paths,
        n_rep=ctx.args.replicates,
        modes=ctx.args.modes,
        progress=ctx.log.info,
    )
    json_path, md_path, png_path = report_paths(ctx.paths)
    write_json(json_path, doc)
    md_path.write_text(render_markdown(jsonable(doc)), encoding="utf-8")
    plot_power(jsonable(doc), png_path)
    ctx.log.info("wrote %s, %s, %s", json_path, md_path, png_path)


if __name__ == "__main__":
    raise SystemExit(
        run_stage("analysis.injection", run, description=__doc__, add_arguments=add_arguments)
    )
