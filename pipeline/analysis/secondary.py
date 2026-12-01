"""Pre-registered secondary and robustness analyses (PRECOMMIT a-g).

Everything here is reported beside the kill test and **never** feeds the verdict: the
functions only read the kill-test result and the data, and return a JSON-ready dict.

a. ``alt_baseline``: the kill-test statistic on ``slow_share_altbase``.
b. ``did``: within-day difference-in-differences, permutation on the differenced series.
c. ``extended``: pooled effect over up to ``secondary.K_extended`` storm/dry pairs.
d. ``leading_edge``: ``t05``, ``peak_loc`` and ``fast_count`` per trigger, ES->SPY vs ES->NQ.
e. ``clock_offset``: daily delta from the P6 histograms (logged, never applied).
f. ``wide_buffer``: rain labels from ``L50_wide`` (the ``corridor.sensitivity_buffer_km`` swath).
Plus ``hail_brightband``: rain minutes with and without hail / bright-band flags
(PRECOMMIT, "Rain minutes").
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from pipeline.analysis import gate0 as gate0_mod
from pipeline.analysis.data import (
    FAST_PER_TRIGGER,
    PRIMARY_OUTCOMES,
    DayPair,
    OutcomeSpec,
)
from pipeline.analysis.effects import CONTROL_PAIR, MAIN_PAIR, analyse_subset, resampling_for
from pipeline.analysis.stats import (
    BoolArray,
    DaySeries,
    bootstrap_effects,
    pooled,
    rotated_effects,
)
from pipeline.config import ProjectConfig
from pipeline.contracts import Pair
from pipeline.paths import Paths

if TYPE_CHECKING:
    from pipeline.analysis.killtest import KilltestResult

SLOW_SHARE_ALTBASE = OutcomeSpec("slow_share_altbase", "slow_share_altbase", "pp", 100.0)
T05 = OutcomeSpec("t05", "t05", "ms", 1.0)
PEAK_LOC = OutcomeSpec("peak_loc", "peak_loc", "ms", 1.0)
FAST_PER_TRIG = OutcomeSpec("fast_per_trigger", FAST_PER_TRIGGER, "per trigger", 1.0)

NOT_AVAILABLE = "not available"


def _na(reason: str) -> dict[str, Any]:
    return {"status": NOT_AVAILABLE, "reason": reason}


# --- b. within-day difference-in-differences --------------------------------------------


def difference_test(
    cfg: ProjectConfig,
    key: str,
    days_a: Sequence[DaySeries],
    days_b: Sequence[DaySeries],
) -> dict[str, Any]:
    """Pooled effect on ``days_a`` minus pooled effect on ``days_b``, with the labels of
    both rotated by the same per-day shift (one three-state label rotated as a whole) and
    the same bootstrap blocks."""
    res = resampling_for(cfg, key, [d.n for d in days_a])
    ea, na = pooled(days_a)
    eb, nb = pooled(days_b)
    obs = ea - eb
    per_day = [a.effect() - b.effect() for a, b in zip(days_a, days_b, strict=True)]
    if not math.isfinite(obs):
        return {"effect": obs, "n_a": na, "n_b": nb, "per_day": per_day, "p_value": math.nan}
    null = rotated_effects(days_a, res.shifts) - rotated_effects(days_b, res.shifts)
    extreme = int((~(np.abs(null) < abs(obs) * (1 - 1e-12))).sum())
    boot = bootstrap_effects(days_a, res.blocks) - bootstrap_effects(days_b, res.blocks)
    ok = boot[np.isfinite(boot)]
    alpha = 1 - res.level
    lo, hi = np.quantile(ok, [alpha / 2, 1 - alpha / 2]) if ok.size else (math.nan, math.nan)
    return {
        "effect": obs,
        "n_rain": na,
        "n_non_rain": nb,
        "per_day": per_day,
        "p_value": (1 + extreme) / (len(null) + 1),
        "rotations": len(null),
        "interval": [float(lo), float(hi)],
        "level": res.level,
    }


def within_day_did(
    cfg: ProjectConfig, pairs: Sequence[DayPair], rain: Sequence[BoolArray]
) -> dict[str, Any]:
    """(storm rain - storm non-rain) - (same minutes on the dry day), per pair and outcome.

    With ``D[m]`` = storm minus dry at minute ``m``, this is mean D over rain minutes minus
    mean D over non-rain minutes (minutes with a known ``L50`` at or below threshold).
    """
    out: dict[str, Any] = {
        "definition": (
            "mean over rain minutes of (storm - dry) minus mean over same-day non-rain "
            "minutes of (storm - dry); circular-shift permutation on the differenced series"
        )
    }
    for pair in (MAIN_PAIR, CONTROL_PAIR):
        for outcome in PRIMARY_OUTCOMES:
            a, b = [], []
            for p, r in zip(pairs, rain, strict=True):
                d = p.diff(pair, outcome)
                known = p.storm.label_known("L50")
                a.append(DaySeries(d, r))
                b.append(DaySeries(d, known & ~r))
            out[f"{pair.value}.{outcome.name}"] = {
                "unit": outcome.unit,
                **difference_test(cfg, "did", a, b),
            }
    return out


# --- e. clock offset ----------------------------------------------------------------------


def clock_offsets(cfg: ProjectConfig, paths: Paths, days: Sequence[Any]) -> dict[str, Any]:
    """Daily forward/reverse mode and delta from the P6 ES->SPY histograms that exist."""
    import polars as pl

    rows: list[dict[str, Any]] = []
    for day in days:
        path = paths.histograms(Pair.ES_SPY.value, day)
        if not path.exists():
            rows.append({"date": day.isoformat(), "status": NOT_AVAILABLE})
            continue
        counts, n_min, _ = gate0_mod.pooled_counts(
            cfg, pl.read_parquet(path), day, Pair.ES_SPY, gate0_mod.excluded_minutes(paths, day)
        )
        if n_min == 0:
            rows.append({"date": day.isoformat(), "status": NOT_AVAILABLE})
            continue
        shape = gate0_mod.histogram_shape(cfg, counts)
        rows.append(
            {
                "date": day.isoformat(),
                "forward_mode_ms": shape.mode_loc,
                "reverse_mode_ms": shape.reverse_loc,
                "clock_offset_ms": shape.clock_offset,
            }
        )
    modes = [r["forward_mode_ms"] for r in rows if "forward_mode_ms" in r]
    bin_ms = cfg.histogram.bin_us / 1000
    spread = (max(modes) - min(modes)) if modes else math.nan
    return {
        "note": "delta = midpoint of forward and reverse modes; logged, never applied",
        "days": rows,
        "forward_mode_range_ms": spread,
        "stable_within_one_bin": (spread <= bin_ms + 1e-9) if modes else None,
    }


# --- driver -------------------------------------------------------------------------------


def _extended_pairs(
    cfg: ProjectConfig, paths: Paths, base: Sequence[DayPair]
) -> tuple[list[DayPair], list[str]]:
    from pipeline.analysis.data import load_day

    pairs, missing = list(base), []
    for s, d in zip(cfg.dates.extended_storm, cfg.dates.extended_dry, strict=False):
        if len(pairs) >= cfg.secondary.K_extended:
            break
        try:
            pairs.append(DayPair(storm=load_day(cfg, paths, s), dry=load_day(cfg, paths, d)))
        except FileNotFoundError as exc:
            missing.append(str(exc))
    return pairs, missing


def run_secondaries(cfg: ProjectConfig, paths: Paths, result: KilltestResult) -> dict[str, Any]:
    """All pre-registered secondaries; each either a result or an explicit 'not available'."""
    from pipeline.analysis.killtest import rain_labels

    pairs = result.pairs
    rain = rain_labels(cfg, pairs)
    out: dict[str, Any] = {
        "note": "Reported alongside the kill test; none of these change the verdict.",
    }

    # a. alternative baseline
    out["a_alt_baseline"] = {
        "baseline_ms": list(cfg.secondary.alt_baseline_ms),
        **analyse_subset(
            cfg,
            "alt_baseline",
            "rain minutes, slow_share_altbase",
            pairs,
            rain,
            (SLOW_SHARE_ALTBASE,),
            key="rain",
        ).to_dict(),
        "t50_altbase": _na("P7 carries only slow_share_altbase; no alt-baseline t50 column"),
    }

    # b. within-day DiD
    out["b_within_day_did"] = within_day_did(cfg, pairs, rain)

    # c. extended sample
    ext, missing = _extended_pairs(cfg, paths, pairs)
    if not cfg.dates.extended_storm:
        out["c_extended"] = _na("dates.extended_storm is empty (no ranks beyond the top 3)")
    elif len(ext) == len(pairs) or len(ext) < cfg.secondary.K_min:
        out["c_extended"] = _na(
            f"{len(ext)} storm/dry pairs loaded (need extended pairs and K >= "
            f"{cfg.secondary.K_min})"
        ) | {"missing": missing}
    else:
        out["c_extended"] = {
            "K": len(ext),
            "missing": missing,
            **analyse_subset(
                cfg, "extended", f"rain minutes over K={len(ext)} pairs", ext, rain_labels(cfg, ext)
            ).to_dict(),
        }

    # d. fine timing and composition
    out["d_leading_edge"] = {
        **analyse_subset(
            cfg,
            "leading_edge",
            "rain minutes: t05, peak_loc, fast_count per trigger",
            pairs,
            rain,
            (T05, PEAK_LOC, FAST_PER_TRIG),
            key="rain",
        ).to_dict(),
        "resolution_note": (
            f"{NOT_AVAILABLE} at {cfg.secondary.leading_edge_bin_us} us bins: P7 computes t05 "
            f"and peak_loc on the {cfg.histogram.bin_us} us P6 grid; the 5 us re-binning needs "
            "a P6/P7 extension (Lane A)"
        ),
        "large_trigger_subset": _na(
            "P7 carries no trigger size; large-trigger subset needs Lane A"
        ),
    }

    # e. clock offset
    days = [p.storm.day for p in pairs] + [p.dry.day for p in pairs]
    out["e_clock_offset"] = clock_offsets(cfg, paths, sorted(days))

    # f. wide buffer
    if not any(p.storm.label_known("L50_wide").any() for p in pairs):
        out["f_wide_buffer"] = _na("L50_wide is null on every storm day (P5 has not filled it)")
    else:
        wide = rain_labels(cfg, pairs, "L50_wide")
        out["f_wide_buffer"] = {
            "buffer_km": cfg.corridor.sensitivity_buffer_km,
            **analyse_subset(
                cfg, "wide_buffer", "rain minutes: L50_wide > threshold", pairs, wide
            ).to_dict(),
        }

    # hail / bright band: with (primary) and without
    no_hail = [
        r & ~(p.storm.labels["hail_or_brightband"] == 1.0) for p, r in zip(pairs, rain, strict=True)
    ]
    out["hail_brightband_excluded"] = {
        "flagged_rain_minutes_per_day": [
            int(a.sum() - b.sum()) for a, b in zip(rain, no_hail, strict=True)
        ],
        **analyse_subset(
            cfg, "rain_no_hail", "rain minutes without hail/bright-band flags", pairs, no_hail
        ).to_dict(),
    }
    return out
