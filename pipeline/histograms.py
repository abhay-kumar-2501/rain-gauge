"""P6 response histograms: two-pointer merge of signed triggers and responses (FR-06).

For each pair and session date, reads ``data/events/<pair>/<date>.parquet`` and writes:

* ``data/hist/<pair>/<date>.parquet`` (``histogram_contract(cfg.histogram.n_bins)``): one
  row per untrimmed session minute (by trigger time) and replicate. Replicate 0 is the
  full sample; replicates 1..R weight each trigger by an independent Poisson(1) draw
  (bootstrap over triggers), seeded from ``seeds.bootstrap``, the pair and the date.
* ``data/hist_fine/<pair>/<date>.parquet``: the same contract on the pre-registered
  ``secondary.leading_edge_bin_us`` grid (5 us), replicate 0 only (secondary analysis d).

Lags are ``response ts_event - trigger ts_event`` in integer nanoseconds. Bin ``i``
covers ``[lag_min + i*bin, lag_min + (i+1)*bin)``; the kernel bins the non-negative
offset ``lag - lag_min``, so negative lags floor correctly (a response 1 ns before its
trigger lands in the bin ending at 0, never in the bin starting at 0). Each response
adds ``trigger side x response side`` to its bin.

All session minutes are written, including the first and last ``trim_minutes``, so
that P7's trailing fallback window has history at the start of the trimmed session.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date

import numba
import numpy as np
import numpy.typing as npt
import polars as pl

from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.contracts import TRIGGER_KINDS as _TRIGGER_KINDS
from pipeline.contracts import UTC_NS, Pair, histogram_contract
from pipeline.paths import Paths
from pipeline.stage_io import record_inputs, up_to_date, write_parquet_atomic

DEFAULT_REPLICATES = 200
"""Bootstrap replicates per minute (contract: R may be 0); override with --replicates."""

TRIGGER_CHUNK = 65_536
"""Triggers per kernel call; bounds the memory of the Poisson weight matrix."""

NS_PER_MIN = 60_000_000_000

I32 = npt.NDArray[np.int32]
I64 = npt.NDArray[np.int64]

TRIGGER_KIND_VALUES = frozenset(k.value for k in _TRIGGER_KINDS)


@numba.njit(cache=True, nogil=True)
def _accumulate(
    trig_ts: I64,
    trig_side: npt.NDArray[np.int8],
    trig_minute: I64,
    weights: I32,
    resp_ts: I64,
    resp_side: npt.NDArray[np.int8],
    lag_min_ns: int,
    fine_ns: int,
    n_fine: int,
    ratio: int,
    coarse: I32,
    fine: I32,
    j_start: int,
) -> int:
    """Add the signed responses of each trigger to ``coarse`` (minute, replicate, bin) and
    ``fine`` (minute, bin). Triggers and responses must be sorted by time. Returns the
    response pointer so the caller can continue with the next chunk of triggers."""
    n_resp = resp_ts.shape[0]
    n_rep = weights.shape[1]
    span = n_fine * fine_ns
    j0 = j_start
    for i in range(trig_ts.shape[0]):
        lo = trig_ts[i] + lag_min_ns
        while j0 < n_resp and resp_ts[j0] < lo:
            j0 += 1
        m = trig_minute[i]
        if m < 0:
            continue
        hi = lo + span
        s = trig_side[i]
        j = j0
        while j < n_resp and resp_ts[j] < hi:
            fb = (resp_ts[j] - lo) // fine_ns  # offset >= 0: floor == truncation here
            w = s * resp_side[j]
            fine[m, fb] += w
            cb = fb // ratio
            coarse[m, 0, cb] += w
            for r in range(n_rep):
                coarse[m, r + 1, cb] += weights[i, r] * w
            j += 1
    return j0


@dataclass(frozen=True)
class Grid:
    """Lag grid in integer nanoseconds: coarse (primary) and fine (leading edge)."""

    lag_min_ns: int
    bin_ns: int
    n_bins: int
    fine_ns: int

    @classmethod
    def from_config(cls, config: ProjectConfig) -> Grid:
        h = config.histogram
        return cls(h.lag_min_ns, h.bin_ns, h.n_bins, config.secondary.leading_edge_bin_us * 1000)

    @property
    def ratio(self) -> int:
        """Fine bins per coarse bin."""
        return self.bin_ns // self.fine_ns

    @property
    def n_fine(self) -> int:
        """Number of fine bins."""
        return self.n_bins * self.ratio


@dataclass(frozen=True)
class DayHistograms:
    """Kernel output for one pair and date."""

    minutes: pl.Series
    """Untrimmed session minute starts (``minute_utc``)."""
    n_triggers: I64
    """(minute, replicate) weighted trigger counts."""
    coarse: I32
    """(minute, replicate, bin) signed counts."""
    fine: I32
    """(minute, fine bin) signed counts, replicate 0."""


def seed_sequence(seed: int, pair: Pair, day: date) -> list[int]:
    """Entropy for the Poisson weights: config seed, pair index, date ordinal."""
    return [seed, list(Pair).index(pair), day.toordinal()]


def compute_histograms(
    events: pl.DataFrame,
    minutes: pl.Series,
    grid: Grid,
    replicates: int,
    rng: np.random.Generator,
) -> DayHistograms:
    """Histograms per minute in ``minutes`` (1-minute starts) from one pair's events.

    Rows need not arrive sorted: triggers and responses are each sorted by ``ts_event``.
    """
    if replicates < 0:
        raise ValueError("replicates must be >= 0")
    is_trig = pl.col("kind").cast(pl.String).is_in(list(TRIGGER_KIND_VALUES))
    trig = events.filter(is_trig).sort("ts_event", maintain_order=True)
    resp = events.filter(~is_trig).sort("ts_event", maintain_order=True)
    trig_ts = trig["ts_event"].to_numpy().astype(np.int64)
    trig_side = trig["side"].to_numpy().astype(np.int8)
    resp_ts = resp["ts_event"].to_numpy().astype(np.int64)
    resp_side = resp["side"].to_numpy().astype(np.int8)

    minute_ns = minutes.cast(pl.Int64).to_numpy()
    n_min = len(minute_ns)
    if n_min and np.any(np.diff(minute_ns) != NS_PER_MIN):
        raise ValueError("minutes must be consecutive 1-minute starts")
    first = int(minute_ns[0]) if n_min else 0
    rel = trig_ts - first
    trig_minute = np.where((rel >= 0) & (rel < n_min * NS_PER_MIN), rel // NS_PER_MIN, -1)

    coarse = np.zeros((n_min, replicates + 1, grid.n_bins), np.int32)
    fine = np.zeros((n_min, grid.n_fine), np.int32)
    n_trig = np.zeros((n_min, replicates + 1), np.int64)
    j = 0
    for c0 in range(0, len(trig_ts), TRIGGER_CHUNK):
        c1 = min(c0 + TRIGGER_CHUNK, len(trig_ts))
        weights = rng.poisson(1.0, size=(c1 - c0, replicates)).astype(np.int32)
        mins = trig_minute[c0:c1]
        inside = mins >= 0
        np.add.at(n_trig[:, 0], mins[inside], 1)
        np.add.at(n_trig[:, 1:], mins[inside], weights[inside])
        j = _accumulate(
            trig_ts[c0:c1],
            trig_side[c0:c1],
            mins,
            weights,
            resp_ts,
            resp_side,
            grid.lag_min_ns,
            grid.fine_ns,
            grid.n_fine,
            grid.ratio,
            coarse,
            fine,
            j,
        )
    return DayHistograms(minutes, n_trig, coarse, fine)


def to_frame(pair: Pair, minutes: pl.Series, n_triggers: I64, counts: I32) -> pl.DataFrame:
    """Long contract layout: one row per (minute, replicate)."""
    n_min, n_rep, n_bins = counts.shape
    if n_triggers.size and int(np.max(n_triggers)) > np.iinfo(np.int32).max:
        raise OverflowError("n_triggers exceeds int32")
    df = pl.DataFrame(
        {
            "pair": pl.Series([pair.value] * (n_min * n_rep)).cast(
                histogram_contract(n_bins).schema["pair"]
            ),
            "minute_utc": minutes.cast(UTC_NS).gather(np.repeat(np.arange(n_min), n_rep)),
            "replicate": np.tile(np.arange(n_rep, dtype=np.int16), n_min),
            "n_triggers": n_triggers.reshape(-1).astype(np.int32),
            "counts": pl.Series(counts.reshape(n_min * n_rep, n_bins)).cast(
                pl.Array(pl.Int32(), n_bins)
            ),
        }
    )
    return histogram_contract(n_bins).validate(df)


def pooled_counts(
    hist: pl.DataFrame, minutes: pl.Series | None = None, replicate: int = 0
) -> tuple[I64, int]:
    """Sum ``counts`` (and ``n_triggers``) of one replicate over ``minutes`` (default: all).

    This is the pooled per-day histogram, e.g. for Gate 0 and the clock offset; pass the
    trimmed, non-excluded minutes to pool only analysis minutes.
    """
    sub = hist.filter(pl.col("replicate") == replicate)
    if minutes is not None:
        sub = sub.filter(pl.col("minute_utc").is_in(minutes.cast(UTC_NS).implode()))
    if not sub.height:
        width = hist.schema["counts"].shape[0] if isinstance(hist.schema["counts"], pl.Array) else 0
        return np.zeros(width, np.int64), 0
    counts = np.asarray(sub["counts"].to_numpy(), dtype=np.int64).sum(axis=0)
    return counts, int(sub["n_triggers"].sum())


# --- stage ------------------------------------------------------------------------------


def available(paths: Paths) -> dict[Pair, list[date]]:
    """Event files on disk, per pair."""
    out: dict[Pair, list[date]] = {}
    for pair in Pair:
        folder = paths.data_dir / "events" / pair.value
        if folder.exists():
            out[pair] = sorted(date.fromisoformat(p.stem) for p in folder.glob("*.parquet"))
    return out


def process(ctx: StageContext, pair: Pair, day: date, replicates: int) -> None:
    """Compute and write both histogram files for one pair and date."""
    src = ctx.paths.events(pair.value, day)
    out, out_fine = (
        ctx.paths.histograms(pair.value, day),
        ctx.paths.histograms_fine(pair.value, day),
    )
    if not ctx.force and up_to_date(out, [src]) and up_to_date(out_fine, [src]):
        ctx.log.info("%s %s: histograms up to date", day, pair.value)
        return
    events = pl.read_parquet(src)
    grid = Grid.from_config(ctx.config)
    minutes = ctx.config.session.minutes_utc(day, trimmed=False)
    rng = np.random.default_rng(seed_sequence(ctx.config.seeds.bootstrap, pair, day))
    h = compute_histograms(events, minutes, grid, replicates, rng)
    write_parquet_atomic(to_frame(pair, minutes, h.n_triggers, h.coarse), out)
    write_parquet_atomic(to_frame(pair, minutes, h.n_triggers[:, :1], h.fine[:, None, :]), out_fine)
    record_inputs(out, [src])
    record_inputs(out_fine, [src])
    n_trig = int(h.n_triggers[:, 0].sum())
    ctx.log.info(
        "%s %s: %d triggers in session, %d minutes, R=%d",
        day,
        pair.value,
        n_trig,
        len(minutes),
        replicates,
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Stage-specific options."""
    parser.add_argument(
        "--replicates",
        type=int,
        default=DEFAULT_REPLICATES,
        help=f"bootstrap replicates per minute (default {DEFAULT_REPLICATES})",
    )


def run(ctx: StageContext) -> None:
    """Histograms for every pair with event files on the selected dates."""
    replicates: int = getattr(ctx.args, "replicates", DEFAULT_REPLICATES)
    found = available(ctx.paths)
    if not found:
        ctx.log.warning("no event files on disk")
    for pair, days in found.items():
        for day in ctx.select_dates(days):
            if ctx.paths.events(pair.value, day).exists():
                process(ctx, pair, day, replicates)


if __name__ == "__main__":
    raise SystemExit(run_stage("histograms", run, description=__doc__, add_arguments=add_arguments))
