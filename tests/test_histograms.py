"""P6 tests (FR-06): planted-lag recovery, negative-lag flooring, bootstrap, contract."""

from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl
import pytest

from pipeline.config import ProjectConfig, load_config
from pipeline.contracts import UTC_NS, EventKind, Pair, histogram_contract
from pipeline.histograms import Grid, compute_histograms, pooled_counts, seed_sequence, to_frame
from tests.market_fixtures import events_frame, planted_events

DAY = date(2024, 7, 10)


@pytest.fixture(scope="module")
def cfg() -> ProjectConfig:
    return load_config()


@pytest.fixture(scope="module")
def grid(cfg: ProjectConfig) -> Grid:
    return Grid.from_config(cfg)


def _minutes(cfg: ProjectConfig, n: int) -> pl.Series:
    return cfg.session.minutes_utc(DAY, trimmed=False)[:n]


def _start_ns(minutes: pl.Series) -> int:
    return int(minutes.cast(pl.Int64)[0])


def _bin_center_ms(grid: Grid, i: int) -> float:
    return (grid.lag_min_ns + (i + 0.5) * grid.bin_ns) / 1e6


def _window(grid: Grid, lo_ms: float, hi_ms: float) -> slice:
    lo = (round(lo_ms * 1e6) - grid.lag_min_ns) // grid.bin_ns
    hi = (round(hi_ms * 1e6) - grid.lag_min_ns) // grid.bin_ns
    return slice(lo, hi)


def test_planted_modes_recovered_within_one_bin(cfg: ProjectConfig, grid: Grid) -> None:
    """+4.0 ms forward, -4.0 ms reverse and 6.5 ms slow modes, from shuffled input."""
    minutes = _minutes(cfg, 10)
    planted = planted_events(_start_ns(minutes), 10, 400, {4.0: 0.6, -4.0: 0.4, 6.5: 0.3}, seed=7)
    shuffled = planted.events.sample(fraction=1.0, shuffle=True, seed=3)
    assert not shuffled["ts_event"].is_sorted()
    h = compute_histograms(shuffled, minutes, grid, 0, np.random.default_rng(0))
    pooled = h.coarse[:, 0, :].sum(axis=0)
    assert int(h.n_triggers[:, 0].sum()) == planted.n_triggers

    def mode(lo: float, hi: float) -> float:
        w = _window(grid, lo, hi)
        assert w.start is not None
        return _bin_center_ms(grid, int(np.argmax(pooled[w])) + w.start)

    bin_ms = grid.bin_ns / 1e6
    assert abs(mode(3.0, 5.5) - 4.0) <= bin_ms
    assert abs(mode(-5.0, -2.0) - (-4.0)) <= bin_ms
    assert abs(mode(5.5, 9.0) - 6.5) <= bin_ms
    # the fine 5 us histogram aggregates exactly to the coarse one
    fine = h.fine.reshape(len(minutes), grid.n_bins, grid.ratio).sum(axis=2)
    np.testing.assert_array_equal(fine, h.coarse[:, 0, :])


def test_sign_weighting(cfg: ProjectConfig, grid: Grid) -> None:
    minutes = _minutes(cfg, 1)
    t0 = _start_ns(minutes) + 1_000_000_000
    lag = 4_000_000
    events = pl.concat(
        [
            events_frame([t0, t0 + 100_000_000], [1, -1], EventKind.TRIGGER_MID),
            events_frame([t0 + lag, t0 + 100_000_000 + lag], [-1, -1], EventKind.RESPONSE_BBO),
        ]
    )
    h = compute_histograms(events, minutes, grid, 0, np.random.default_rng(0))
    b = (lag - grid.lag_min_ns) // grid.bin_ns
    # trigger +1 x response -1 = -1; trigger -1 x response -1 = +1: they cancel
    assert h.coarse[0, 0, b] == 0
    assert np.count_nonzero(h.coarse) == 0


@pytest.mark.parametrize(
    ("lag_ns", "expected_lo_ms"),
    [
        (-1, -0.05),  # just before the trigger: bin [-50 us, 0), never [0, 50 us)
        (0, 0.0),
        (-50_000, -0.05),
        (-50_001, -0.10),
        (49_999, 0.0),
        (-5_000_000, -5.0),  # lower edge is inclusive
        (14_999_999, 14.95),
    ],
)
def test_negative_lags_floor(
    cfg: ProjectConfig, grid: Grid, lag_ns: int, expected_lo_ms: float
) -> None:
    minutes = _minutes(cfg, 1)
    t0 = _start_ns(minutes) + 30_000_000_000
    events = pl.concat(
        [
            events_frame([t0], [1], EventKind.TRIGGER_TRADE),
            events_frame([t0 + lag_ns], [1], EventKind.RESPONSE_TRADE),
        ]
    )
    h = compute_histograms(events, minutes, grid, 0, np.random.default_rng(0))
    (nz,) = np.nonzero(h.coarse[0, 0])
    assert len(nz) == 1
    assert (grid.lag_min_ns + nz[0] * grid.bin_ns) / 1e6 == pytest.approx(expected_lo_ms)
    (fz,) = np.nonzero(h.fine[0])
    assert fz[0] // grid.ratio == nz[0]


@pytest.mark.parametrize("lag_ns", [-5_000_001, 15_000_000])
def test_lags_outside_range_ignored(cfg: ProjectConfig, grid: Grid, lag_ns: int) -> None:
    minutes = _minutes(cfg, 1)
    t0 = _start_ns(minutes) + 30_000_000_000
    events = pl.concat(
        [
            events_frame([t0], [1], EventKind.TRIGGER_MID),
            events_frame([t0 + lag_ns], [1], EventKind.RESPONSE_BBO),
        ]
    )
    h = compute_histograms(events, minutes, grid, 0, np.random.default_rng(0))
    assert not h.coarse.any()
    assert h.n_triggers[0, 0] == 1


def test_minutes_assigned_by_trigger_time(cfg: ProjectConfig, grid: Grid) -> None:
    minutes = _minutes(cfg, 3)
    start = _start_ns(minutes)
    t = start + 60_000_000_000 - 1_000_000  # 1 ms before minute 1 starts
    events = pl.concat(
        [
            events_frame(
                [t, start - 10, start + 180_000_000_000], [1, 1, 1], EventKind.TRIGGER_MID
            ),
            events_frame([t + 4_000_000], [1], EventKind.RESPONSE_BBO),
        ]
    )
    h = compute_histograms(events, minutes, grid, 0, np.random.default_rng(0))
    assert h.n_triggers[:, 0].tolist() == [1, 0, 0]  # outside-session triggers dropped
    assert h.coarse[0, 0].sum() == 1  # response counted in the trigger's minute


def test_bootstrap_reproducible_and_poisson(cfg: ProjectConfig, grid: Grid) -> None:
    minutes = _minutes(cfg, 4)
    planted = planted_events(_start_ns(minutes), 4, 300, {4.0: 0.5}, seed=11)

    def run() -> np.ndarray:
        rng = np.random.default_rng(seed_sequence(cfg.seeds.bootstrap, Pair.ES_SPY, DAY))
        return compute_histograms(planted.events, minutes, grid, 50, rng).n_triggers

    a, b = run(), run()
    np.testing.assert_array_equal(a, b)
    ratio = a[:, 1:].mean() / a[:, 0].mean()
    assert ratio == pytest.approx(1.0, abs=0.05)  # Poisson(1) weights have mean 1
    assert seed_sequence(0, Pair.ES_SPY, DAY) != seed_sequence(0, Pair.ES_NQ, DAY)


def test_frame_matches_contract(cfg: ProjectConfig, grid: Grid) -> None:
    minutes = _minutes(cfg, 5)
    planted = planted_events(_start_ns(minutes), 5, 100, {4.0: 0.5}, seed=2)
    h = compute_histograms(planted.events, minutes, grid, 3, np.random.default_rng(1))
    df = to_frame(Pair.ES_SPY, minutes, h.n_triggers, h.coarse)
    assert df.height == 5 * 4
    histogram_contract(cfg.histogram.n_bins).validate(df)
    fine = to_frame(Pair.ES_SPY, minutes, h.n_triggers[:, :1], h.fine[:, None, :])
    histogram_contract(grid.n_fine).validate(fine)
    assert grid.n_fine == 4000

    counts, n = pooled_counts(df, minutes[1:3])
    np.testing.assert_array_equal(counts, h.coarse[1:3, 0].sum(axis=0))
    assert n == int(h.n_triggers[1:3, 0].sum())
    assert pooled_counts(df, minutes[:0])[1] == 0
    assert df["minute_utc"].dtype == UTC_NS
