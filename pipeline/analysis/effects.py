"""The kill-test estimator applied to a labelled subset of minutes.

:func:`analyse_subset` runs, for one set of storm-day labels, the effect (rain minus
matched dry), its circular-shift permutation p-value and its moving-block bootstrap
interval for every outcome on the main pair (ES->SPY) and on the zero-distance control
(ES->NQ), plus the control ratio |control| / |main|. The kill test, the weak-go subsets,
the secondary analyses and the placebos all go through it, so they share one
implementation of the PRECOMMIT statistic.

Within one subset, the same rotation draws and the same bootstrap blocks are used for
every outcome and both pairs (the bootstrap resamples minutes jointly across them).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from pipeline.analysis.data import PRIMARY_OUTCOMES, DayPair, OutcomeSpec
from pipeline.analysis.stats import (
    BlockDraw,
    BoolArray,
    BootstrapResult,
    DaySeries,
    FloatArray,
    IntArray,
    PermutationResult,
    block_bootstrap,
    draw_blocks,
    draw_shifts,
    permutation_test,
    pooled,
    rng_for,
)
from pipeline.config import ProjectConfig
from pipeline.contracts import Pair

MAIN_PAIR = Pair.ES_SPY
CONTROL_PAIR = Pair.ES_NQ


@dataclass(frozen=True)
class Resampling:
    """Rotation draws and bootstrap blocks for one subset (one draw per day)."""

    shifts: list[IntArray]
    blocks: list[BlockDraw]
    level: float


def resampling_for(cfg: ProjectConfig, key: str, lengths: Sequence[int]) -> Resampling:
    """Draws for subset ``key``: ``killtest.permutations`` rotations seeded by
    ``seeds.permutation`` and ``killtest.nogo_interval`` block-bootstrap resamples seeded by
    ``seeds.bootstrap``."""
    kt = cfg.killtest
    shifts = draw_shifts(lengths, kt.permutations, rng_for(cfg.seeds.permutation, f"perm:{key}"))
    blocks = draw_blocks(
        lengths,
        kt.nogo_interval.resamples,
        kt.nogo_interval.block_minutes,
        rng_for(cfg.seeds.bootstrap, f"boot:{key}"),
    )
    return Resampling(shifts=shifts, blocks=blocks, level=kt.nogo_interval.level)


@dataclass(frozen=True)
class DayEffect:
    """Effect on one storm/dry day pair."""

    storm: date
    dry: date | None
    """Matched dry day (None when controls are pooled over several dry days)."""
    n_label: int
    """Labelled storm-day minutes."""
    n: int
    """Labelled minutes with data on both days (the minutes behind ``effect``)."""
    effect: float
    mean_storm: float
    mean_dry: float

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        return {
            "storm_day": self.storm.isoformat(),
            "dry_day": self.dry.isoformat() if self.dry is not None else None,
            "n_label_minutes": self.n_label,
            "n": self.n,
            "effect": self.effect,
            "mean_storm": self.mean_storm,
            "mean_dry": self.mean_dry,
        }


@dataclass(frozen=True)
class EffectResult:
    """Pooled effect with per-day breakdown, permutation p and bootstrap interval."""

    pair: Pair
    outcome: str
    unit: str
    per_day: list[DayEffect]
    effect: float
    """Pooled, minute-weighted (sum over all valid minutes / their count)."""
    n: int
    day_weighted: float
    """Mean of the per-day effects (informational; the verdict uses ``effect``)."""
    permutation: PermutationResult
    bootstrap: BootstrapResult

    @property
    def days_positive(self) -> int:
        """Storm days with a per-day effect > 0."""
        return sum(1 for d in self.per_day if d.effect > 0)

    @property
    def days_negative(self) -> int:
        """Storm days with a per-day effect < 0."""
        return sum(1 for d in self.per_day if d.effect < 0)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        return {
            "pair": self.pair.value,
            "outcome": self.outcome,
            "unit": self.unit,
            "effect": self.effect,
            "n": self.n,
            "n_days": len(self.per_day),
            "day_weighted_effect": self.day_weighted,
            "days_positive": self.days_positive,
            "days_negative": self.days_negative,
            "p_value": self.permutation.p_value,
            "permutation": self.permutation.to_dict(),
            "interval": [self.bootstrap.lo, self.bootstrap.hi],
            "bootstrap": self.bootstrap.to_dict(),
            "per_day": [d.to_dict() for d in self.per_day],
        }


def estimate_series(
    days: Sequence[DaySeries],
    meta: Sequence[tuple[date, date | None, FloatArray, FloatArray]],
    *,
    pair: Pair,
    outcome: str,
    unit: str,
    resampling: Resampling,
) -> EffectResult:
    """Run the estimator on prepared day series.

    ``meta`` gives, per day, the storm and dry dates and the storm- and dry-side series
    (reported units) used only for the per-day means.
    """
    per_day: list[DayEffect] = []
    for series, (storm, dry, s_val, d_val) in zip(days, meta, strict=True):
        v = series.valid
        per_day.append(
            DayEffect(
                storm=storm,
                dry=dry,
                n_label=int(series.label.sum()),
                n=int(v.sum()),
                effect=series.effect(),
                mean_storm=float(s_val[v].mean()) if v.any() else math.nan,
                mean_dry=float(d_val[v].mean()) if v.any() else math.nan,
            )
        )
    effect, n = pooled(days)
    finite = [d.effect for d in per_day if math.isfinite(d.effect)]
    return EffectResult(
        pair=pair,
        outcome=outcome,
        unit=unit,
        per_day=per_day,
        effect=effect,
        n=n,
        day_weighted=float(np.mean(finite)) if finite else math.nan,
        permutation=permutation_test(days, resampling.shifts),
        bootstrap=block_bootstrap(days, resampling.blocks, resampling.level),
    )


def estimate(
    pairs: Sequence[DayPair],
    labels: Sequence[BoolArray],
    pair: Pair,
    outcome: OutcomeSpec,
    resampling: Resampling,
) -> EffectResult:
    """Rain-minus-matched-dry effect of ``outcome`` on ``pair`` for the given labels."""
    days = [DaySeries(p.diff(pair, outcome), lab) for p, lab in zip(pairs, labels, strict=True)]
    meta = [
        (
            p.storm.day,
            p.dry.day,
            p.storm.value(pair, outcome.column) * outcome.scale,
            p.dry.value(pair, outcome.column) * outcome.scale,
        )
        for p in pairs
    ]
    return estimate_series(
        days, meta, pair=pair, outcome=outcome.name, unit=outcome.unit, resampling=resampling
    )


def control_ratio(main: EffectResult, control: EffectResult | None) -> float | None:
    """|control effect| / |main effect|; None if undefined (no control, zero or NaN)."""
    if control is None or not math.isfinite(control.effect) or not math.isfinite(main.effect):
        return None
    if main.effect == 0:
        return None
    return abs(control.effect) / abs(main.effect)


@dataclass(frozen=True)
class SubsetResult:
    """Main and control effects for every outcome on one labelled subset."""

    name: str
    description: str
    label_minutes: list[int]
    main: dict[str, EffectResult]
    control: dict[str, EffectResult | None]

    def ratio(self, outcome: str) -> float | None:
        """Control ratio for ``outcome``."""
        return control_ratio(self.main[outcome], self.control.get(outcome))

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        out: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "label_minutes_per_day": self.label_minutes,
            "outcomes": {},
        }
        for name, main in self.main.items():
            ctrl = self.control.get(name)
            out["outcomes"][name] = {
                "main": main.to_dict(),
                "control": ctrl.to_dict() if ctrl is not None else None,
                "control_ratio": self.ratio(name),
            }
        return out


def analyse_subset(
    cfg: ProjectConfig,
    name: str,
    description: str,
    pairs: Sequence[DayPair],
    labels: Sequence[BoolArray],
    outcomes: Sequence[OutcomeSpec] = PRIMARY_OUTCOMES,
    *,
    key: str | None = None,
) -> SubsetResult:
    """Effects on ES->SPY and the ES->NQ control for every outcome on one subset.

    ``key`` names the random draws (default ``name``); the same key gives the same draws.
    """
    if len(pairs) != len(labels):
        raise ValueError("one label vector per day pair is required")
    resampling = resampling_for(cfg, key or name, [p.storm.n for p in pairs])
    has_control = any(p.storm.has_pair(CONTROL_PAIR) for p in pairs) and any(
        p.dry.has_pair(CONTROL_PAIR) for p in pairs
    )
    main: dict[str, EffectResult] = {}
    control: dict[str, EffectResult | None] = {}
    for outcome in outcomes:
        main[outcome.name] = estimate(pairs, labels, MAIN_PAIR, outcome, resampling)
        control[outcome.name] = (
            estimate(pairs, labels, CONTROL_PAIR, outcome, resampling) if has_control else None
        )
    return SubsetResult(
        name=name,
        description=description,
        label_minutes=[int(lab.sum()) for lab in labels],
        main=main,
        control=control,
    )
