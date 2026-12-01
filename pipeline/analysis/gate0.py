"""Gate 0 (FR-12): does the clear-day ES->SPY histogram show a sharp mode at 3.9-4.6 ms?

For one clear (dry) day, the replicate-0 P6 counts of every analysis minute are summed
into one pooled histogram, its baseline (mean over ``histogram.baseline_ms``) is
subtracted, and the report states:

* the forward mode: the largest baseline-subtracted bin at a lag >= 0, located at the bin
  centre, its height, full width at half maximum (linear interpolation between bin
  centres) and height / baseline SD;
* the reverse mode near -4 ms (largest bin in the mirror image of ``features.fast_window_ms``
  that lies on the grid) and the clock offset delta = midpoint of the two modes
  (PRECOMMIT secondary e; logged, never used to correct timestamps);
* pass / fail against ``gate0.mode_window_ms``, and the PRECOMMIT (g) review flag: a miss
  within ``gate0.review_margin_us`` of the window whose offset-corrected location
  (mode - delta) falls inside the window is ``review`` instead of ``fail``;
* the clear-day sanity targets of the kill-test premortem (strategy/03, section 2) as
  informational checks. They never change pass / fail.

Excluded minutes are dropped using the ``excluded`` flags of the day's P7 file when it
exists; otherwise the report says that no exclusions were applied.

Outputs: ``results/gate0_<date>.json`` and ``results/figures/gate0_<date>.png``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from pipeline.analysis.report_io import write_json
from pipeline.analysis.stats import FloatArray
from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.contracts import Pair, histogram_contract
from pipeline.paths import Paths

GateStatus = str  # "pass" | "fail" | "review"
PASS, FAIL, REVIEW = "pass", "fail", "review"


@dataclass(frozen=True)
class SanityTargets:
    """Clear-day expectations from the kill-test premortem (informational only)."""

    forward_mode_ms: tuple[float, float] = (3.95, 4.25)
    rise_10_90_max_ms: float = 0.150
    fwhm_max_ms: float = 0.3
    peak_to_baseline_sd_min: float = 10.0
    early_mass_window_ms: tuple[float, float] = (0.5, 3.9)
    early_mass_max_sds: float = 2.0
    reverse_mode_ms: float = -4.0
    reverse_mode_tol_ms: float = 0.2
    clock_offset_max_ms: float = 0.1
    control_mode_max_ms: float = 0.1
    slow_share_range: tuple[float, float] = (0.2, 0.5)


SANITY = SanityTargets()


def _r(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


# --- pooled histogram -------------------------------------------------------------------


def excluded_minutes(paths: Paths, day: date) -> set[datetime] | None:
    """Minutes flagged excluded in the day's P7 file, or None if there is no P7 file."""
    path = paths.features(day)
    if not path.exists():
        return None
    df = pl.read_parquet(path, columns=["minute_utc", "excluded"])
    return set(df.filter(pl.col("excluded")).get_column("minute_utc").to_list())


def pooled_counts(
    cfg: ProjectConfig,
    hist: pl.DataFrame,
    day: date,
    pair: Pair,
    excluded: set[datetime] | None,
) -> tuple[FloatArray, int, int]:
    """Sum of replicate-0 counts over the day's analysis minutes for ``pair``.

    Returns ``(counts, n_minutes, n_triggers)``. Minutes outside the trimmed session and
    minutes in ``excluded`` are dropped.
    """
    hist = histogram_contract(cfg.histogram.n_bins).validate(hist)
    start, end = cfg.session.bounds_utc(day)
    rows = hist.filter(
        (pl.col("pair") == pair.value)
        & (pl.col("replicate") == 0)
        & (pl.col("minute_utc") >= start)
        & (pl.col("minute_utc") < end)
    )
    if excluded:
        rows = rows.filter(~pl.col("minute_utc").is_in(sorted(excluded)))
    if rows.height == 0:
        return np.zeros(cfg.histogram.n_bins), 0, 0
    counts = np.asarray(rows.get_column("counts").to_numpy(), dtype=np.float64).sum(axis=0)
    n_trig = int(rows.get_column("n_triggers").sum())
    return counts, rows.height, n_trig


# --- histogram shape ----------------------------------------------------------------------


def _crossing(signal: FloatArray, centers: FloatArray, peak: int, level: float, step: int) -> float:
    """Lag where ``signal`` first drops below ``level`` walking from ``peak`` by ``step``."""
    i = peak
    while 0 <= i + step < signal.size and signal[i + step] >= level:
        i += step
    j = i + step
    if not 0 <= j < signal.size:
        return math.nan
    s_in, s_out = signal[i], signal[j]
    frac = (s_in - level) / (s_in - s_out) if s_in != s_out else 0.0
    return float(centers[i] + frac * (centers[j] - centers[i]))


@dataclass(frozen=True)
class HistogramShape:
    """Baseline-subtracted pooled histogram and its Gate 0 quantities (ms)."""

    centers: FloatArray
    signal: FloatArray
    baseline_level: float
    baseline_sd: float
    alt_baseline_sd: float
    mode_loc: float
    mode_height: float
    fwhm: float
    rise_10_90: float
    peak_to_sd: float
    peak_to_alt_sd: float
    window_max_loc: float
    reverse_loc: float
    reverse_height: float
    clock_offset: float
    early_mass: float
    early_mass_sd: float
    slow_share: float
    zero_lag_bump: float

    def to_dict(self) -> dict[str, float | None]:
        """JSON-ready scalars (the arrays go to the figure)."""
        return {
            "mode_loc_ms": _r(self.mode_loc),
            "mode_height": _r(self.mode_height),
            "fwhm_ms": _r(self.fwhm),
            "rise_10_90_ms": _r(self.rise_10_90),
            "baseline_level": _r(self.baseline_level),
            "baseline_sd": _r(self.baseline_sd),
            "alt_baseline_sd": _r(self.alt_baseline_sd),
            "peak_to_baseline_sd": _r(self.peak_to_sd),
            "peak_to_alt_baseline_sd": _r(self.peak_to_alt_sd),
            "mode_window_local_max_ms": _r(self.window_max_loc),
            "reverse_mode_loc_ms": _r(self.reverse_loc),
            "reverse_mode_height": _r(self.reverse_height),
            "clock_offset_ms": _r(self.clock_offset),
            "early_mass": _r(self.early_mass),
            "early_mass_sd": _r(self.early_mass_sd),
            "pooled_slow_share": _r(self.slow_share),
            "zero_lag_signal": _r(self.zero_lag_bump),
        }


def _mean_sd(counts: FloatArray, sl: slice) -> tuple[float, float]:
    seg = counts[sl]
    return float(seg.mean()), float(seg.std(ddof=1)) if seg.size > 1 else math.nan


def _bins_within(centers: FloatArray, lo: float, hi: float) -> np.ndarray:
    return np.flatnonzero((centers >= lo) & (centers <= hi))


def histogram_shape(cfg: ProjectConfig, counts: FloatArray) -> HistogramShape:
    """Compute every Gate 0 quantity from pooled raw counts on the config grid."""
    h = cfg.histogram
    bin_ms = h.bin_us / 1000
    centers: FloatArray = np.asarray(
        h.lag_min_ms + (np.arange(h.n_bins) + 0.5) * bin_ms, dtype=np.float64
    )
    base, base_sd = _mean_sd(counts, h.bin_slice(h.baseline_ms))
    _, alt_sd = _mean_sd(counts, h.bin_slice(cfg.secondary.alt_baseline_ms))
    signal = counts - base

    fwd = np.arange(h.bin_index(0.0), h.n_bins)
    mode = int(fwd[np.argmax(signal[fwd])])
    height = float(signal[mode])
    left = _crossing(signal, centers, mode, height / 2, -1)
    right = _crossing(signal, centers, mode, height / 2, +1)
    rise = _crossing(signal, centers, mode, 0.9 * height, -1) - _crossing(
        signal, centers, mode, 0.1 * height, -1
    )

    g_lo, g_hi = cfg.gate0.mode_window_ms
    win = _bins_within(centers, g_lo, g_hi)
    window_max = float(centers[win[np.argmax(signal[win])]]) if win.size else math.nan

    f_lo, f_hi = cfg.features.fast_window_ms
    rev_bins = _bins_within(centers, -f_hi, -f_lo)
    if rev_bins.size:
        rev = int(rev_bins[np.argmax(signal[rev_bins])])
        rev_loc, rev_h = float(centers[rev]), float(signal[rev])
    else:
        rev_loc, rev_h = math.nan, math.nan

    e_lo, e_hi = SANITY.early_mass_window_ms
    early = h.bin_slice((e_lo, e_hi))
    early_mass = float(signal[early].sum())
    early_sd = base_sd * math.sqrt(early.stop - early.start)

    fast = h.bin_slice(cfg.features.fast_window_ms)
    slow = h.bin_slice(cfg.features.slow_window_ms)
    share_den = float(signal[fast].sum() + signal[slow].sum())
    slow_share = float(signal[slow].sum()) / share_den if share_den != 0 else math.nan
    zero = h.bin_index(0.0)

    return HistogramShape(
        centers=centers,
        signal=signal,
        baseline_level=base,
        baseline_sd=base_sd,
        alt_baseline_sd=alt_sd,
        mode_loc=float(centers[mode]),
        mode_height=height,
        fwhm=right - left,
        rise_10_90=rise,
        peak_to_sd=height / base_sd if base_sd > 0 else math.nan,
        peak_to_alt_sd=height / alt_sd if alt_sd > 0 else math.nan,
        window_max_loc=window_max,
        reverse_loc=rev_loc,
        reverse_height=rev_h,
        clock_offset=(float(centers[mode]) + rev_loc) / 2,
        early_mass=early_mass,
        early_mass_sd=early_sd,
        slow_share=slow_share,
        zero_lag_bump=float(signal[zero - 1] + signal[zero]),
    )


# --- decision ---------------------------------------------------------------------------


def gate0_status(cfg: ProjectConfig, shape: HistogramShape) -> tuple[GateStatus, str]:
    """``pass`` / ``review`` / ``fail`` and the reason (PRECOMMIT Gate 0 and item g)."""
    lo, hi = cfg.gate0.mode_window_ms
    loc = shape.mode_loc
    if not shape.mode_height > 0:
        return FAIL, "no positive forward mode: the histogram has no response peak"
    if lo <= loc <= hi:
        return PASS, f"forward mode at {loc:.3f} ms lies in [{lo}, {hi}] ms"
    margin = cfg.gate0.review_margin_us / 1000
    dist = lo - loc if loc < lo else loc - hi
    corrected = loc - shape.clock_offset
    if dist <= margin and math.isfinite(corrected) and lo <= corrected <= hi:
        return REVIEW, (
            f"forward mode at {loc:.3f} ms misses [{lo}, {hi}] ms by {dist * 1000:.0f} us "
            f"(<= {cfg.gate0.review_margin_us} us) and the clock offset "
            f"{shape.clock_offset * 1000:.0f} us accounts for it (corrected {corrected:.3f} ms): "
            "flagged for review (PRECOMMIT g)"
        )
    return FAIL, f"forward mode at {loc:.3f} ms lies outside [{lo}, {hi}] ms"


def _check(name: str, expect: str, value: float | None, ok: bool | None) -> dict[str, Any]:
    return {"check": name, "expect": expect, "value": value, "ok": ok}


def _within(x: float, lo: float, hi: float) -> bool | None:
    return None if not math.isfinite(x) else bool(lo <= x <= hi)


def sanity_checks(
    shape: HistogramShape, control: HistogramShape | None, cfg: ProjectConfig
) -> list[dict[str, Any]]:
    """Premortem clear-day targets (informational; ``ok`` is None when not computable)."""
    s = SANITY
    fm_lo, fm_hi = s.forward_mode_ms
    out = [
        _check(
            "forward_mode",
            f"{fm_lo}-{fm_hi} ms, positive",
            _r(shape.mode_loc),
            bool(shape.mode_height > 0 and fm_lo <= shape.mode_loc <= fm_hi),
        ),
        _check(
            "leading_edge_rise_10_90",
            f"<= {s.rise_10_90_max_ms * 1000:.0f} us",
            _r(shape.rise_10_90),
            _within(shape.rise_10_90, 0, s.rise_10_90_max_ms),
        ),
        _check(
            "fwhm", f"< {s.fwhm_max_ms} ms", _r(shape.fwhm), _within(shape.fwhm, 0, s.fwhm_max_ms)
        ),
        _check(
            "peak_to_baseline_sd",
            f"> {s.peak_to_baseline_sd_min}",
            _r(shape.peak_to_sd),
            None
            if not math.isfinite(shape.peak_to_sd)
            else shape.peak_to_sd > s.peak_to_baseline_sd_min,
        ),
        _check(
            "early_mass_0.5_3.9ms",
            f"|mass| <= {s.early_mass_max_sds} SD",
            _r(shape.early_mass / shape.early_mass_sd if shape.early_mass_sd > 0 else math.nan),
            None
            if not shape.early_mass_sd > 0
            else abs(shape.early_mass) <= s.early_mass_max_sds * shape.early_mass_sd,
        ),
        _check(
            "reverse_mode",
            f"{s.reverse_mode_ms} +/- {s.reverse_mode_tol_ms} ms",
            _r(shape.reverse_loc),
            _within(
                shape.reverse_loc,
                s.reverse_mode_ms - s.reverse_mode_tol_ms,
                s.reverse_mode_ms + s.reverse_mode_tol_ms,
            ),
        ),
        _check(
            "clock_offset",
            f"|delta| < {s.clock_offset_max_ms * 1000:.0f} us",
            _r(shape.clock_offset),
            None
            if not math.isfinite(shape.clock_offset)
            else abs(shape.clock_offset) < s.clock_offset_max_ms,
        ),
        _check(
            "clear_day_slow_share",
            f"{s.slow_share_range[0]}-{s.slow_share_range[1]}",
            _r(shape.slow_share),
            _within(shape.slow_share, *s.slow_share_range),
        ),
    ]
    if control is None:
        out.append(_check("control_es_nq", "ES->NQ histogram available", None, None))
    else:
        h = cfg.histogram
        mode = int(np.argmax(control.signal))
        loc = float(control.centers[mode])
        fast = h.bin_slice(cfg.features.fast_window_ms)
        mass = float(control.signal[fast].sum())
        sd = control.baseline_sd * math.sqrt(fast.stop - fast.start)
        out.append(
            _check(
                "control_es_nq_mode",
                f"|mode| < {s.control_mode_max_ms} ms",
                loc,
                abs(loc) < s.control_mode_max_ms,
            )
        )
        out.append(
            _check(
                "control_es_nq_fast_window_mass",
                "within 2 SD of zero (nothing at 4 ms)",
                _r(mass / sd if sd > 0 else math.nan),
                None if not sd > 0 else abs(mass) <= s.early_mass_max_sds * sd,
            )
        )
    return out


# --- report -------------------------------------------------------------------------------


def gate0_report(
    cfg: ProjectConfig,
    day: date,
    hist_main: pl.DataFrame,
    hist_control: pl.DataFrame | None,
    excluded: set[datetime] | None,
) -> tuple[dict[str, Any], HistogramShape]:
    """Gate 0 report for ``day`` (see the module docstring)."""
    counts, n_min, n_trig = pooled_counts(cfg, hist_main, day, Pair.ES_SPY, excluded)
    if n_min == 0:
        raise ValueError(f"no ES->SPY replicate-0 minutes in the session on {day}")
    shape = histogram_shape(cfg, counts)
    control = None
    if hist_control is not None:
        c_counts, c_min, _ = pooled_counts(cfg, hist_control, day, Pair.ES_NQ, excluded)
        control = histogram_shape(cfg, c_counts) if c_min else None
    status, reason = gate0_status(cfg, shape)
    report: dict[str, Any] = {
        "date": day.isoformat(),
        "pair": Pair.ES_SPY.value,
        "status": status,
        "passed": status == PASS,
        "review": status == REVIEW,
        "reason": reason,
        "criterion_ms": list(cfg.gate0.mode_window_ms),
        "review_margin_us": cfg.gate0.review_margin_us,
        "n_minutes": n_min,
        "n_triggers": n_trig,
        "exclusions_applied": excluded is not None,
        "n_excluded_minutes": len(excluded) if excluded is not None else None,
        **shape.to_dict(),
        "sanity_checks": sanity_checks(shape, control, cfg),
        "sanity_note": (
            "Premortem clear-day targets (strategy/03, section 2); informational, they do "
            "not change pass/fail."
        ),
    }
    return report, shape


def save_figure(
    shape: HistogramShape, report: dict[str, Any], cfg: ProjectConfig, path: Path
) -> None:
    """Plot the pooled baseline-subtracted histogram with the Gate 0 window."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(9, 4), dpi=120)
    bin_ms = cfg.histogram.bin_us / 1000
    ax.step(shape.centers, shape.signal, where="mid", color="#2b5d8a", linewidth=1)
    lo, hi = cfg.gate0.mode_window_ms
    ax.axvspan(lo, hi, color="#7fb27f", alpha=0.25, label=f"Gate 0 window {lo}-{hi} ms")
    ax.axhline(0, color="#888888", linewidth=0.6)
    ax.axvline(shape.mode_loc, color="#c0392b", linestyle="--", linewidth=0.8, label="forward mode")
    if math.isfinite(shape.reverse_loc):
        ax.axvline(
            shape.reverse_loc, color="#8e44ad", linestyle=":", linewidth=0.8, label="reverse mode"
        )
    ax.set_xlabel(f"lag, ms (SPY response - ES trigger, {bin_ms * 1000:.0f} us bins)")
    ax.set_ylabel("signed responses minus baseline")
    fwhm = report["fwhm_ms"]
    ax.set_title(
        f"Gate 0, {report['date']}: {report['status'].upper()} - mode {shape.mode_loc:.3f} ms, "
        f"FWHM {fwhm:.3f} ms"
        if fwhm is not None
        else f"Gate 0, {report['date']}: {report['status']}"
    )
    ax.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, metadata={"Software": None})
    plt.close(fig)


def report_path(paths: Paths, day: date) -> Path:
    """``results/gate0_<date>.json``."""
    return paths.results_dir / f"gate0_{day.isoformat()}.json"


def figure_path(paths: Paths, day: date) -> Path:
    """``results/figures/gate0_<date>.png``."""
    return paths.figures_dir / f"gate0_{day.isoformat()}.png"


def run_day(cfg: ProjectConfig, paths: Paths, day: date, *, figure: bool = True) -> dict[str, Any]:
    """Compute, write and return the Gate 0 report for ``day``."""
    main_path = paths.histograms(Pair.ES_SPY.value, day)
    if not main_path.exists():
        raise FileNotFoundError(f"P6 ES->SPY histograms missing for {day}: {main_path}")
    ctrl_path = paths.histograms(Pair.ES_NQ.value, day)
    hist_control = pl.read_parquet(ctrl_path) if ctrl_path.exists() else None
    report, shape = gate0_report(
        cfg, day, pl.read_parquet(main_path), hist_control, excluded_minutes(paths, day)
    )
    if figure:
        fig = figure_path(paths, day)
        save_figure(shape, report, cfg, fig)
        report["figure"] = fig.relative_to(paths.root).as_posix()
    write_json(report_path(paths, day), report)
    return report


def load_report(paths: Paths, day: date) -> dict[str, Any]:
    """Read a written Gate 0 report."""
    path = report_path(paths, day)
    if not path.exists():
        raise FileNotFoundError(f"Gate 0 report missing for {day}: {path} (run `make gate0`)")
    out: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return out


def candidate_days(cfg: ProjectConfig, paths: Paths) -> list[date]:
    """Clear days for ``--all``: configured dry days that have ES->SPY histograms."""
    days = (*cfg.dates.killtest_dry, *cfg.dates.extended_dry)
    return [d for d in days if paths.histograms(Pair.ES_SPY.value, d).exists()]


def run(ctx: StageContext) -> None:
    """Stage entry point: one report per selected clear day."""
    days = ctx.select_dates(candidate_days(ctx.config, ctx.paths))
    if not days:
        ctx.log.warning("no clear day with ES->SPY histograms; nothing to do")
        return
    for day in days:
        report = run_day(ctx.config, ctx.paths, day)
        ctx.log.info("Gate 0 %s: %s (%s)", day, report["status"], report["reason"])


if __name__ == "__main__":
    raise SystemExit(run_stage("analysis.gate0", run, description=__doc__))
