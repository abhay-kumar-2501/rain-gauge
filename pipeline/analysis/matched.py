"""Matched-control estimator and triple difference (FR-15).

For each storm-day minute ``m`` (PRECOMMIT.md, "Matched controls"): the controls are the
same minute of day on up to ``matching.dry_days`` dry days within ``matching.within_weeks``
weeks of the storm day whose minute ``m`` falls in the same realized-volatility tercile
as the storm minute (when ``matching.vol_terciles``), nearest dates first (ties: earlier
date). Terciles are cut on ES->SPY ``realized_vol`` over all analysis minutes (after
exclusions) of every day in the sample. A control minute must have the outcome on both
pairs, so ES->SPY and ES->NQ use the same controls.

* matched difference, per pair: storm value minus the mean over its controls;
* triple difference: (rain - matched)_{ES->SPY} - (rain - matched)_{ES->NQ}
  (build spec, "Identification design"): the zero-distance pair absorbs volatility
  effects that are not about the route.

The per-minute series is computed for every storm-day minute, so the effect over rain
minutes gets the same circular-shift permutation and moving-block bootstrap as the kill
test. Days in the sample: kill-test and extended storm days with features; dry pool:
kill-test and extended dry days with features. Output: ``results/matched.json``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np

from pipeline.analysis.data import PRIMARY_OUTCOMES, DayFrame, OutcomeSpec, load_day
from pipeline.analysis.effects import (
    CONTROL_PAIR,
    MAIN_PAIR,
    EffectResult,
    estimate_series,
    resampling_for,
)
from pipeline.analysis.report_io import write_json
from pipeline.analysis.stats import BoolArray, DaySeries, FloatArray
from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.contracts import Pair
from pipeline.paths import Paths


def rv_cuts(frames: Sequence[DayFrame]) -> FloatArray:
    """Tercile cut points of ES->SPY ``realized_vol`` pooled over ``frames``."""
    rv = np.concatenate([f.value(MAIN_PAIR, "realized_vol") for f in frames])
    rv = rv[np.isfinite(rv)]
    if rv.size == 0:
        return np.array([math.nan, math.nan])
    out: FloatArray = np.quantile(rv, [1 / 3, 2 / 3])
    return out


def terciles(frame: DayFrame, cuts: FloatArray) -> np.ndarray:
    """0/1/2 tercile per minute, -1 where ``realized_vol`` is missing."""
    rv = frame.value(MAIN_PAIR, "realized_vol")
    t = np.searchsorted(cuts, rv, side="right").astype(np.int64)
    t[~np.isfinite(rv)] = -1
    return t


@dataclass(frozen=True)
class MatchedDay:
    """Per-minute matched differences for one storm day and outcome (reported units)."""

    storm: DayFrame
    diff: dict[Pair, FloatArray]
    control_mean: dict[Pair, FloatArray]
    n_controls: np.ndarray

    @property
    def triple(self) -> FloatArray:
        """(storm - matched) on ES->SPY minus the same on ES->NQ."""
        out: FloatArray = self.diff[MAIN_PAIR] - self.diff[CONTROL_PAIR]
        return out


def matched_day(
    cfg: ProjectConfig,
    storm: DayFrame,
    dry_pool: Sequence[DayFrame],
    cuts: FloatArray,
    outcome: OutcomeSpec,
) -> MatchedDay:
    """Matched differences at every minute of ``storm``."""
    m_cfg = cfg.matching
    window = timedelta(weeks=m_cfg.within_weeks)
    pool = sorted(
        (d for d in dry_pool if d.day != storm.day and abs(d.day - storm.day) <= window),
        key=lambda d: (abs(d.day - storm.day), d.day),
    )
    pairs = (MAIN_PAIR, CONTROL_PAIR)
    n = storm.n
    s_t = terciles(storm, cuts)
    if pool:
        vals = {p: np.stack([d.value(p, outcome.column) for d in pool]) for p in pairs}
        ok = np.isfinite(vals[MAIN_PAIR]) & np.isfinite(vals[CONTROL_PAIR])
        if m_cfg.vol_terciles:
            d_t = np.stack([terciles(d, cuts) for d in pool])
            ok &= (d_t == s_t[None, :]) & (s_t[None, :] >= 0)
        # keep the nearest `dry_days` eligible controls per minute (pool is sorted by distance)
        ok &= np.cumsum(ok, axis=0) <= m_cfg.dry_days
        n_ctrl = ok.sum(axis=0)
    else:
        vals = {p: np.full((1, n), np.nan) for p in pairs}
        ok = np.zeros((1, n), dtype=bool)
        n_ctrl = np.zeros(n, dtype=np.int64)
    diff: dict[Pair, FloatArray] = {}
    means: dict[Pair, FloatArray] = {}
    for p in pairs:
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.where(ok, vals[p], 0.0).sum(axis=0) / n_ctrl
        mean[n_ctrl == 0] = np.nan
        means[p] = mean * outcome.scale
        diff[p] = (storm.value(p, outcome.column) - mean) * outcome.scale
    return MatchedDay(storm=storm, diff=diff, control_mean=means, n_controls=n_ctrl)


@dataclass(frozen=True)
class MatchedResult:
    """Matched estimates for one outcome."""

    outcome: str
    main: EffectResult
    control: EffectResult
    triple: EffectResult
    mean_controls: float

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        return {
            "outcome": self.outcome,
            "es_spy_matched": self.main.to_dict(),
            "es_nq_matched": self.control.to_dict(),
            "triple_difference": self.triple.to_dict(),
            "mean_controls_per_rain_minute": self.mean_controls,
        }


def matched_estimates(
    cfg: ProjectConfig,
    storms: Sequence[DayFrame],
    dry_pool: Sequence[DayFrame],
    labels: Sequence[BoolArray],
    outcomes: Sequence[OutcomeSpec] = PRIMARY_OUTCOMES,
    *,
    key: str = "matched",
) -> list[MatchedResult]:
    """Matched-control effects and the triple difference over labelled storm minutes."""
    cuts = rv_cuts([*storms, *dry_pool])
    res = resampling_for(cfg, key, [s.n for s in storms])
    out = []
    for outcome in outcomes:
        days = [matched_day(cfg, s, dry_pool, cuts, outcome) for s in storms]
        series: dict[str, tuple[Pair, list[FloatArray], list[FloatArray], list[FloatArray]]] = {
            "main": (
                MAIN_PAIR,
                [d.diff[MAIN_PAIR] for d in days],
                [d.storm.value(MAIN_PAIR, outcome.column) * outcome.scale for d in days],
                [d.control_mean[MAIN_PAIR] for d in days],
            ),
            "control": (
                CONTROL_PAIR,
                [d.diff[CONTROL_PAIR] for d in days],
                [d.storm.value(CONTROL_PAIR, outcome.column) * outcome.scale for d in days],
                [d.control_mean[CONTROL_PAIR] for d in days],
            ),
            "triple": (
                MAIN_PAIR,
                [d.triple for d in days],
                [d.diff[MAIN_PAIR] for d in days],
                [d.diff[CONTROL_PAIR] for d in days],
            ),
        }
        results: dict[str, EffectResult] = {}
        for name, (pair, diffs, left, right) in series.items():
            ds = [DaySeries(x, lab) for x, lab in zip(diffs, labels, strict=True)]
            meta = [(d.storm.day, None, a, b) for d, a, b in zip(days, left, right, strict=True)]
            results[name] = estimate_series(
                ds, meta, pair=pair, outcome=outcome.name, unit=outcome.unit, resampling=res
            )
        n_ctrl = np.concatenate([d.n_controls[lab] for d, lab in zip(days, labels, strict=True)])
        out.append(
            MatchedResult(
                outcome=outcome.name,
                main=results["main"],
                control=results["control"],
                triple=results["triple"],
                mean_controls=float(n_ctrl.mean()) if n_ctrl.size else math.nan,
            )
        )
    return out


def sample_days(cfg: ProjectConfig, paths: Paths) -> tuple[list[date], list[date]]:
    """Storm and dry days in the sample that have P7 features."""
    storms = [
        d
        for d in (*cfg.dates.killtest_storm, *cfg.dates.extended_storm)
        if paths.features(d).exists()
    ]
    dry = [
        d for d in (*cfg.dates.killtest_dry, *cfg.dates.extended_dry) if paths.features(d).exists()
    ]
    return storms, dry


def run_matched(cfg: ProjectConfig, paths: Paths) -> dict[str, Any]:
    """Compute and write ``results/matched.json``."""
    s_days, d_days = sample_days(cfg, paths)
    if not s_days or not d_days:
        raise FileNotFoundError("matched controls need features for storm and dry days")
    storms = [load_day(cfg, paths, d) for d in s_days]
    dry = [load_day(cfg, paths, d) for d in d_days]
    labels = [s.label_above("L50", cfg.weather.l50_km_threshold) for s in storms]
    results = matched_estimates(cfg, storms, dry, labels)
    doc = {
        "title": "Matched-control estimator and triple difference (FR-15)",
        "matching": cfg.matching.model_dump(mode="json"),
        "storm_days": s_days,
        "dry_pool": d_days,
        "rv_tercile_cuts": rv_cuts([*storms, *dry]),
        "outcomes": {r.outcome: r.to_dict() for r in results},
    }
    write_json(paths.results_dir / "matched.json", doc)
    return doc


def run(ctx: StageContext) -> None:
    """Stage entry point (whole sample: use --all)."""
    if not ctx.all_dates:
        raise ValueError("matched controls use the whole configured sample; use --all")
    doc = run_matched(ctx.config, ctx.paths)
    for name, o in doc["outcomes"].items():
        t = o["triple_difference"]
        ctx.log.info(
            "%s triple difference %.4g %s, interval %s", name, t["effect"], t["unit"], t["interval"]
        )


if __name__ == "__main__":
    raise SystemExit(run_stage("analysis.matched", run, description=__doc__))
