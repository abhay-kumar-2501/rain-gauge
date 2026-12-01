"""P7 per-minute timing features with bootstrap intervals, joined with exclusions,
realized volatility and weather labels (FR-07, FR-09, FR-10).

Reads ``data/hist/<pair>/<date>.parquet`` (P6), ``data/rv/<date>.parquet`` (P2),
``config/exclusions.csv`` and, if present, ``data/weather/<date>.parquet`` (P5); writes
``data/features/<date>.parquet`` (contract ``FEATURES``), one row per pair and trimmed
session minute.

Definitions (PRECOMMIT.md; windows from config, half-open ``[lo, hi)`` on the bin grid):

* Baseline: mean count per bin over ``histogram.baseline_ms``; subtracted from every bin.
  ``slow_share_altbase`` uses ``secondary.alt_baseline_ms`` instead (secondary a).
* ``fast_count`` / ``slow_count``: baseline-subtracted mass in the fast / slow window.
* ``slow_share`` = slow / (fast + slow); null when fast + slow <= 0.
* ``t05``/``t50``/``t95``: first lag at which the cumulative baseline-subtracted mass from
  0 ms to ``lag_max`` reaches 5/50/95% of its total, linearly interpolated within the
  bin; null when the total is <= 0.
* ``peak_loc`` (bin centre, ms), ``peak_height``: the largest baseline-subtracted bin in
  the fast window (null if <= 0). ``fwhm`` (ms): width between the half-height
  crossings around the peak, interpolated, searched over lags >= 0; null without both.
* ``early_mass``: baseline-subtracted mass from 0 ms to the start of the fast window.
* Fallback: a minute with ``n`` < ``features.min_triggers_per_min`` uses the trailing
  ``features.fallback_window_min``-minute exponentially weighted histogram (weights
  ``(1 - a)^k`` for k = 0..N-1 minutes back, ``a = 2 / (N + 1)``), for the full sample
  and each replicate alike. ``n`` stays the minute's own trigger count.
* Intervals: 2.5th and 97.5th percentiles of each feature over the bootstrap replicates
  (null without replicates).

The stage also logs the daily clock offset (secondary e): the midpoint of the forward
and reverse ES->SPY modes of the pooled day histogram. It is never used to correct a
timestamp.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time
from typing import Any

import numba
import numpy as np
import numpy.typing as npt
import polars as pl

from pipeline.cli import StageContext, run_stage
from pipeline.config import ExclusionKind, HistogramConfig, ProjectConfig, load_exclusions
from pipeline.contracts import (
    EXCLUSION_KIND_DTYPE,
    FEATURES,
    FEATURES_WEATHER_COLUMNS,
    INTERVAL_FEATURES,
    PAIR_DTYPE,
    UTC_NS,
    WEATHER,
    Pair,
)
from pipeline.histograms import pooled_counts
from pipeline.paths import Paths
from pipeline.stage_io import record_inputs, up_to_date, write_parquet_atomic

INTERVAL_LEVEL = 0.95
"""Coverage of the per-minute bootstrap percentile intervals."""

FORWARD_MODE_SEARCH_MS = (2.0, 7.0)
REVERSE_MODE_SEARCH_MS = (-5.0, -2.0)
"""Search windows for the clock-offset modes in the pooled ES->SPY histogram."""

F64 = npt.NDArray[np.float64]
I64 = npt.NDArray[np.int64]


@dataclass(frozen=True)
class Windows:
    """Bin slices and bin geometry for the feature definitions."""

    baseline: slice
    alt_baseline: slice
    fast: slice
    slow: slice
    positive: slice
    early: slice
    edges_ms: F64
    """Lower edge of every bin, ms."""
    bin_ms: float

    @classmethod
    def from_config(cls, config: ProjectConfig) -> Windows:
        h: HistogramConfig = config.histogram
        f = config.features
        zero = h.bin_index(0.0)
        fast = h.bin_slice(f.fast_window_ms)
        edges = (h.lag_min_ns + np.arange(h.n_bins, dtype=np.int64) * h.bin_ns) / 1e6
        return cls(
            baseline=h.bin_slice(h.baseline_ms),
            alt_baseline=h.bin_slice(config.secondary.alt_baseline_ms),
            fast=fast,
            slow=h.bin_slice(f.slow_window_ms),
            positive=slice(zero, h.n_bins),
            early=slice(zero, fast.start),
            edges_ms=edges.astype(np.float64),
            bin_ms=h.bin_ns / 1e6,
        )

    @property
    def centers_ms(self) -> F64:
        """Bin centres, ms."""
        return self.edges_ms + self.bin_ms / 2


@numba.njit(cache=True)
def _fwhm(hb: F64, peak: I64, height: F64, lo: int, hi: int, bin_ms: float) -> F64:
    """Full width at half maximum around ``peak`` per row, searching bins ``[lo, hi)``."""
    out = np.full(hb.shape[0], np.nan)
    for i in range(hb.shape[0]):
        h = height[i]
        if not h > 0:
            continue
        half = h / 2.0
        p = peak[i]
        left = p
        while left > lo and hb[i, left - 1] >= half:
            left -= 1
        if left == lo:
            continue
        right = p
        while right < hi - 1 and hb[i, right + 1] >= half:
            right += 1
        if right == hi - 1:
            continue
        xl = (left - 1) + (half - hb[i, left - 1]) / (hb[i, left] - hb[i, left - 1])
        xr = right + (hb[i, right] - half) / (hb[i, right] - hb[i, right + 1])
        out[i] = (xr - xl) * bin_ms
    return out


def _quantile_times(pos: F64, edges_ms: F64, bin_ms: float, q: float) -> F64:
    """First interpolated lag where the cumulative mass reaches ``q`` of the total."""
    cum = np.cumsum(pos, axis=1)
    total = cum[:, -1]
    thr = q * total
    ok = total > 0
    reached = cum >= thr[:, None]
    idx = np.argmax(reached, axis=1)
    rows = np.arange(len(idx))
    prev = np.where(idx > 0, cum[rows, np.maximum(idx - 1, 0)], 0.0)
    step = cum[rows, idx] - prev
    with np.errstate(divide="ignore", invalid="ignore"):
        frac = np.where(step > 0, (thr - prev) / step, 0.0)
    t = edges_ms[idx] + np.clip(frac, 0.0, 1.0) * bin_ms
    return np.where(ok, t, np.nan)


def features_from_counts(counts: F64, w: Windows) -> dict[str, F64]:
    """All interval features for each row of ``counts`` (rows x bins)."""
    counts = np.asarray(counts, dtype=np.float64)
    hb = counts - counts[:, w.baseline].mean(axis=1, keepdims=True)
    alt = counts - counts[:, w.alt_baseline].mean(axis=1, keepdims=True)
    fast = hb[:, w.fast].sum(axis=1)
    slow = hb[:, w.slow].sum(axis=1)
    alt_fast = alt[:, w.fast].sum(axis=1)
    alt_slow = alt[:, w.slow].sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        share = np.where(fast + slow > 0, slow / (fast + slow), np.nan)
        share_alt = np.where(alt_fast + alt_slow > 0, alt_slow / (alt_fast + alt_slow), np.nan)
    pos = hb[:, w.positive]
    edges = w.edges_ms[w.positive]
    rel_peak = np.argmax(hb[:, w.fast], axis=1)
    peak = (rel_peak + w.fast.start).astype(np.int64)
    height = hb[np.arange(len(peak)), peak]
    good = height > 0
    stop = w.positive.stop if w.positive.stop is not None else hb.shape[1]
    fwhm = _fwhm(np.ascontiguousarray(hb), peak, height, int(w.positive.start), stop, w.bin_ms)
    return {
        "slow_share": share,
        "slow_share_altbase": share_alt,
        "t05": _quantile_times(pos, edges, w.bin_ms, 0.05),
        "t50": _quantile_times(pos, edges, w.bin_ms, 0.50),
        "t95": _quantile_times(pos, edges, w.bin_ms, 0.95),
        "peak_loc": np.where(good, w.centers_ms[peak], np.nan),
        "peak_height": np.where(good, height, np.nan),
        "fwhm": fwhm,
        "fast_count": fast,
        "slow_count": slow,
        "early_mass": hb[:, w.early].sum(axis=1),
    }


def ewma_weights(window: int) -> F64:
    """Weights for 0..window-1 minutes back: ``(1 - a)^k`` with ``a = 2 / (window + 1)``."""
    alpha = 2.0 / (window + 1)
    return (1.0 - alpha) ** np.arange(window, dtype=np.float64)


def apply_fallback(counts: F64, use: npt.NDArray[np.bool_], window: int) -> F64:
    """Replace minutes flagged in ``use`` by their trailing EWMA (axis 0 = minute).

    ``counts`` is (minute, replicate, bin). The window is truncated at the first minute
    of the day; weights are normalised to sum to 1, so the result stays on the scale of
    one minute. Every replicate is smoothed with the same weights.
    """
    out = counts.astype(np.float64, copy=True)
    w = ewma_weights(window)
    for m in np.flatnonzero(use):
        k = np.arange(min(window, m + 1))
        weights = w[k][:, None, None]
        out[m] = (weights * counts[m - k]).sum(axis=0) / weights.sum()
    return out


def interval_bounds(values: F64, level: float = INTERVAL_LEVEL) -> tuple[F64, F64]:
    """Percentile interval over axis 1 (replicates), ignoring NaN; NaN if all are NaN."""
    if values.shape[1] == 0:
        nan = np.full(values.shape[0], np.nan)
        return nan, nan
    tail = (1 - level) / 2 * 100
    lo = np.full(values.shape[0], np.nan)
    hi = np.full(values.shape[0], np.nan)
    has = ~np.all(np.isnan(values), axis=1)
    if has.any():
        lo[has] = np.nanpercentile(values[has], tail, axis=1)
        hi[has] = np.nanpercentile(values[has], 100 - tail, axis=1)
    return lo, hi


def _hist_cube(hist: pl.DataFrame, minutes: pl.Series) -> tuple[F64, I64]:
    """(minute, replicate, bin) counts and (minute, replicate) trigger counts."""
    hist = hist.sort(["minute_utc", "replicate"])
    got = hist["minute_utc"].unique(maintain_order=True)
    if not got.equals(minutes.cast(UTC_NS).alias("minute_utc")):
        raise ValueError("histogram minutes do not match the session minutes")
    n_min = len(minutes)
    n_rep = hist.height // n_min
    if n_rep * n_min != hist.height:
        raise ValueError("histogram is not a full minute x replicate grid")
    counts = np.asarray(hist["counts"].to_numpy(), dtype=np.float64)
    counts = counts.reshape(n_min, n_rep, -1)
    n_trig = hist["n_triggers"].to_numpy().astype(np.int64).reshape(n_min, n_rep)
    return counts, n_trig


def pair_features(hist: pl.DataFrame, config: ProjectConfig, day: date, pair: Pair) -> pl.DataFrame:
    """Feature columns (plus ``pair``, ``minute_utc``, ``n``, ``fallback``) for one pair."""
    session = config.session
    all_minutes = session.minutes_utc(day, trimmed=False)
    counts, n_trig = _hist_cube(hist, all_minutes)
    n = n_trig[:, 0]
    use_fallback = n < config.features.min_triggers_per_min
    eff = apply_fallback(counts, use_fallback, config.features.fallback_window_min)

    trimmed = session.minutes_utc(day, trimmed=True)
    keep = all_minutes.cast(UTC_NS).is_in(trimmed.cast(UTC_NS).implode()).to_numpy()
    eff, n, use_fallback = eff[keep], n[keep], use_fallback[keep]
    n_min, n_rep, n_bins = eff.shape
    w = Windows.from_config(config)
    point = features_from_counts(eff[:, 0, :], w)
    reps = features_from_counts(eff[:, 1:, :].reshape(-1, n_bins), w) if n_rep > 1 else None

    cols: dict[str, Any] = {
        "pair": pl.Series([pair.value] * n_min, dtype=PAIR_DTYPE),
        "minute_utc": trimmed.cast(UTC_NS),
        "session_date": pl.Series([day] * n_min, dtype=pl.Date()),
        "n": n.astype(np.int32),
        "fallback": use_fallback,
    }
    for name in INTERVAL_FEATURES:
        cols[name] = point[name]
        if reps is None:
            lo = hi = np.full(n_min, np.nan)
        else:
            lo, hi = interval_bounds(reps[name].reshape(n_min, n_rep - 1))
        cols[f"{name}_lo"], cols[f"{name}_hi"] = lo, hi
    df = pl.DataFrame(cols)
    return df.with_columns(
        pl.col(c).fill_nan(None) for c in df.columns if df.schema[c] == pl.Float64()
    )


# --- joins ------------------------------------------------------------------------------

_KIND_PRIORITY = {
    ExclusionKind.FOMC: 0,
    ExclusionKind.HALT: 1,
    ExclusionKind.INCIDENT: 2,
    ExclusionKind.RELEASE: 3,
    ExclusionKind.OTHER: 4,
}


def exclusion_flags(
    minutes: pl.Series, day: date, exclusions: pl.DataFrame, tz: str
) -> pl.DataFrame:
    """``excluded`` / ``exclusion_kind`` per minute from the exclusion calendar.

    A minute is excluded when its ET start lies in ``[start_et, end_et)`` of a row on its
    session date, or the row has no times (whole day). With several matches the kind is
    chosen by priority fomc > halt > incident > release > other.
    """
    local = minutes.cast(UTC_NS).dt.convert_time_zone(tz).dt.time().to_list()
    rows = exclusions.filter(pl.col("date") == day).to_dicts()
    rows.sort(key=lambda r: _KIND_PRIORITY[ExclusionKind(r["kind"])])
    kinds: list[str | None] = []
    for t in local:
        kind = None
        for r in rows:
            start, end = r["start_et"], r["end_et"]
            if start is None or (isinstance(t, time) and start <= t < end):
                kind = r["kind"]
                break
        kinds.append(kind)
    kind_series = pl.Series("exclusion_kind", kinds, dtype=pl.String).cast(EXCLUSION_KIND_DTYPE)
    return pl.DataFrame(
        {
            "minute_utc": minutes.cast(UTC_NS),
            "excluded": kind_series.is_not_null(),
            "exclusion_kind": kind_series,
        }
    )


def weather_labels(paths: Paths, day: date, minutes: pl.Series) -> pl.DataFrame:
    """P5 labels by ``minute_utc`` if the weather file exists, else typed nulls."""
    path = paths.weather(day)
    base = pl.DataFrame({"minute_utc": minutes.cast(UTC_NS)})
    if path.exists():
        weather = WEATHER.validate(pl.read_parquet(path))
        return base.join(weather, on="minute_utc", how="left")
    return base.with_columns(
        pl.lit(None, dtype=WEATHER.schema[c]).alias(c) for c in FEATURES_WEATHER_COLUMNS
    )


def realized_vol_column(paths: Paths, day: date, minutes: pl.Series) -> pl.DataFrame:
    """Per-minute realized volatility from P2, or nulls if it is missing."""
    base = pl.DataFrame({"minute_utc": minutes.cast(UTC_NS)})
    path = paths.realized_vol(day)
    if not path.exists():
        return base.with_columns(pl.lit(None, dtype=pl.Float64()).alias("realized_vol"))
    rv = pl.read_parquet(path).select(pl.col("minute_utc").cast(UTC_NS), "realized_vol")
    return base.join(rv, on="minute_utc", how="left")


# --- clock offset (secondary e) ---------------------------------------------------------


def _parabolic_peak(counts: F64, lo: int, hi: int, centers_ms: F64, bin_ms: float) -> float | None:
    seg = counts[lo:hi]
    if not len(seg) or float(np.max(seg)) <= 0:
        return None
    i = int(np.argmax(seg)) + lo
    if lo < i < hi - 1:
        a, b, c = counts[i - 1], counts[i], counts[i + 1]
        denom = a - 2 * b + c
        offset = 0.5 * (a - c) / denom if denom < 0 else 0.0
        return float(centers_ms[i] + offset * bin_ms)
    return float(centers_ms[i])


def clock_offset_ms(
    counts: F64, h: HistogramConfig
) -> tuple[float | None, float | None, float | None]:
    """(forward mode, reverse mode, offset delta) in ms from a pooled ES->SPY histogram.

    Modes are the largest bins (refined by a parabola through the neighbours) in
    ``FORWARD_MODE_SEARCH_MS`` and ``REVERSE_MODE_SEARCH_MS``; delta is their midpoint.
    """
    counts = np.asarray(counts, dtype=np.float64)
    edges = (h.lag_min_ns + np.arange(h.n_bins) * h.bin_ns) / 1e6
    bin_ms = h.bin_ns / 1e6
    centers = edges + bin_ms / 2
    fwd_s, rev_s = h.bin_slice(FORWARD_MODE_SEARCH_MS), h.bin_slice(REVERSE_MODE_SEARCH_MS)
    fwd = _parabolic_peak(counts, fwd_s.start, fwd_s.stop, centers, bin_ms)
    rev = _parabolic_peak(counts, rev_s.start, rev_s.stop, centers, bin_ms)
    delta = None if fwd is None or rev is None else (fwd + rev) / 2
    return fwd, rev, delta


# --- stage ------------------------------------------------------------------------------


def build_features(ctx: StageContext, day: date, hists: dict[Pair, pl.DataFrame]) -> pl.DataFrame:
    """The full ``FEATURES`` table for one date."""
    config = ctx.config
    minutes = config.session.minutes_utc(day, trimmed=True)
    excl = exclusion_flags(
        minutes, day, load_exclusions(ctx.paths.exclusions_file), config.session.tz
    )
    rv = realized_vol_column(ctx.paths, day, minutes)
    weather = weather_labels(ctx.paths, day, minutes)
    extra = excl.join(rv, on="minute_utc").join(weather, on="minute_utc")
    parts = [pair_features(h, config, day, pair) for pair, h in hists.items()]
    df = pl.concat(parts).join(extra, on="minute_utc", how="left").sort(["pair", "minute_utc"])
    return FEATURES.validate(df)


def _fmt_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f} ms"


def log_clock_offset(
    ctx: StageContext, day: date, hist: pl.DataFrame, features: pl.DataFrame
) -> None:
    """Log the forward/reverse modes and the offset delta on analysis minutes (secondary e)."""
    keep = features.filter((pl.col("pair") == Pair.ES_SPY.value) & ~pl.col("excluded"))[
        "minute_utc"
    ]
    counts, n = pooled_counts(hist, keep)
    fwd, rev, delta = clock_offset_ms(counts.astype(np.float64), ctx.config.histogram)
    ctx.log.info(
        "%s clock offset: forward mode %s, reverse mode %s, delta %s (%d triggers pooled)",
        day,
        _fmt_ms(fwd),
        _fmt_ms(rev),
        "n/a" if delta is None else f"{delta * 1000:.1f} us",
        n,
    )


def _dates_with_hist(paths: Paths) -> list[date]:
    folder = paths.data_dir / "hist" / Pair.ES_SPY.value
    return (
        sorted(date.fromisoformat(p.stem) for p in folder.glob("*.parquet"))
        if folder.exists()
        else []
    )


def run(ctx: StageContext) -> None:
    """Features for the selected dates."""
    days = ctx.select_dates(_dates_with_hist(ctx.paths))
    if not days:
        ctx.log.warning("no histogram files on disk")
    for day in days:
        sources = {p: ctx.paths.histograms(p.value, day) for p in Pair}
        sources = {p: s for p, s in sources.items() if s.exists()}
        if Pair.ES_SPY not in sources:
            ctx.log.error("%s: no es_spy histograms; skipped", day)
            continue
        inputs = [
            *sources.values(),
            ctx.paths.exclusions_file,
            ctx.paths.realized_vol(day),
            ctx.paths.weather(day),
            ctx.paths.config_file,
        ]
        out = ctx.paths.features(day)
        if not ctx.force and up_to_date(out, inputs):
            ctx.log.info("%s: features up to date", day)
            continue
        hists = {p: pl.read_parquet(s) for p, s in sources.items()}
        features = build_features(ctx, day, hists)
        write_parquet_atomic(features, out)
        record_inputs(out, inputs)
        n_fb = features.filter(pl.col("fallback")).height
        ctx.log.info(
            "%s: %d rows (%s), %d fallback, %d excluded, weather %s",
            day,
            features.height,
            ",".join(p.value for p in hists),
            n_fb,
            features.filter(pl.col("excluded")).height,
            "joined" if ctx.paths.weather(day).exists() else "absent",
        )
        log_clock_offset(ctx, day, hists[Pair.ES_SPY], features)


if __name__ == "__main__":
    raise SystemExit(run_stage("features", run, description=__doc__))
