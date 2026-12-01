"""P7 tests (FR-07, FR-09, FR-10): planted mixture, fallback, exclusions, joins, offset."""

from __future__ import annotations

from datetime import date, time

import numpy as np
import polars as pl
import pytest

from pipeline.config import EXCLUSIONS_SCHEMA, ProjectConfig, load_config
from pipeline.contracts import UTC_NS, WEATHER, Pair, PrecipType
from pipeline.features import (
    Windows,
    apply_fallback,
    clock_offset_ms,
    ewma_weights,
    exclusion_flags,
    features_from_counts,
    interval_bounds,
    pair_features,
    weather_labels,
)
from pipeline.histograms import Grid, compute_histograms, to_frame
from pipeline.paths import Paths
from tests.market_fixtures import planted_events

DAY = date(2024, 7, 10)


@pytest.fixture(scope="module")
def cfg() -> ProjectConfig:
    return load_config()


def _hist(
    cfg: ProjectConfig, modes: dict[float, float], per_minute: int, replicates: int, seed: int
) -> pl.DataFrame:
    minutes = cfg.session.minutes_utc(DAY, trimmed=False)
    start = int(minutes.cast(pl.Int64)[0])
    planted = planted_events(start, len(minutes), per_minute, modes, seed=seed)
    grid = Grid.from_config(cfg)
    h = compute_histograms(planted.events, minutes, grid, replicates, np.random.default_rng(seed))
    return to_frame(Pair.ES_SPY, minutes, h.n_triggers, h.coarse)


@pytest.fixture(scope="module")
def mixture(cfg: ProjectConfig) -> pl.DataFrame:
    """4.0 ms and 6.5 ms modes with a planted slow share of 0.24 / (0.56 + 0.24) = 0.3."""
    hist = _hist(cfg, {4.025: 0.56, 6.525: 0.24}, per_minute=200, replicates=100, seed=5)
    return pair_features(hist, cfg, DAY, Pair.ES_SPY)


def test_mixture_slow_share_within_interval(mixture: pl.DataFrame) -> None:
    truth = 0.3
    assert mixture.height == 380  # trimmed session
    assert not mixture["fallback"].any()
    lo, hi = mixture["slow_share_lo"].to_numpy(), mixture["slow_share_hi"].to_numpy()
    covered = (lo <= truth) & (truth <= hi)
    assert covered.mean() >= 0.85  # nominal 95% per-minute coverage
    assert abs(float(mixture["slow_share"].median()) - truth) < 0.02  # type: ignore[arg-type]
    # the first minute (one well-sampled minute) contains the truth
    assert lo[0] <= truth <= hi[0]


def test_mixture_timing_features(mixture: pl.DataFrame) -> None:
    med = mixture.select(pl.col(["t05", "t50", "t95", "peak_loc", "fwhm"]).median()).row(
        0, named=True
    )
    assert 3.95 <= med["t05"] <= 4.1
    assert 3.95 <= med["t50"] <= 4.1  # 0.4 of 0.8 total mass sits in the 4 ms mode
    assert 6.45 <= med["t95"] <= 6.6
    assert med["peak_loc"] == pytest.approx(4.025)
    assert 0 < med["fwhm"] < 0.15
    ok = mixture.drop_nulls(["t05", "t50", "t95"])
    assert (ok["t05"] <= ok["t50"]).all()
    assert (ok["t50"] <= ok["t95"]).all()
    fast = float(mixture["fast_count"].median())  # type: ignore[arg-type]
    assert fast > 0
    assert float(mixture["early_mass"].abs().median()) < 0.05 * fast  # type: ignore[arg-type]


def test_alt_baseline_differs_when_reverse_mode_present(cfg: ProjectConfig) -> None:
    """A reverse mode at -4 ms inflates the primary baseline but not the alternative one."""
    w = Windows.from_config(cfg)
    counts = np.zeros((1, cfg.histogram.n_bins))
    counts[0, cfg.histogram.bin_index(4.0)] = 70
    counts[0, cfg.histogram.bin_index(6.5)] = 30
    counts[0, cfg.histogram.bin_index(-4.0)] = 50
    f = features_from_counts(counts, w)
    assert f["slow_share_altbase"][0] == pytest.approx(0.3)
    assert f["slow_share"][0] < 0.3  # over-subtracted baseline hits the wide slow window


def test_features_handle_empty_histogram(cfg: ProjectConfig) -> None:
    f = features_from_counts(np.zeros((2, cfg.histogram.n_bins)), Windows.from_config(cfg))
    for name in ("slow_share", "t05", "t50", "t95", "peak_loc", "peak_height", "fwhm"):
        assert np.isnan(f[name]).all(), name
    assert (f["fast_count"] == 0).all()


def test_fallback_for_sparse_minutes(cfg: ProjectConfig) -> None:
    hist = _hist(cfg, {4.025: 0.6}, per_minute=20, replicates=5, seed=9)
    df = pair_features(hist, cfg, DAY, Pair.ES_SPY)
    assert df["fallback"].all()  # about 20 < min_triggers_per_min
    assert int(df["n"].max()) < cfg.features.min_triggers_per_min  # type: ignore[arg-type]  # n stays the minute's own count
    assert float(df["peak_loc"].median()) == pytest.approx(4.025)  # type: ignore[arg-type]


def test_apply_fallback_weights() -> None:
    counts = np.arange(4, dtype=np.float64).reshape(4, 1, 1)  # minute m has count m
    out = apply_fallback(counts, np.array([False, True, False, True]), window=3)
    w = ewma_weights(3)
    assert w.tolist() == pytest.approx([1.0, 0.5, 0.25])
    assert out[0, 0, 0] == 0 and out[2, 0, 0] == 2  # untouched
    assert out[1, 0, 0] == pytest.approx((1 * 1 + 0.5 * 0) / 1.5)  # truncated at the open
    assert out[3, 0, 0] == pytest.approx((3 + 0.5 * 2 + 0.25 * 1) / 1.75)


def test_interval_bounds() -> None:
    values = np.array([[np.nan, np.nan], [1.0, 3.0]])
    lo, hi = interval_bounds(values)
    assert np.isnan(lo[0]) and np.isnan(hi[0])
    assert lo[1] < hi[1]
    lo0, hi0 = interval_bounds(np.empty((3, 0)))
    assert np.isnan(lo0).all() and np.isnan(hi0).all()


# --- exclusions and time zones (FR-09, FR-10) -------------------------------------------


def _exclusions(rows: list[tuple[date, time | None, time | None, str]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": [r[0] for r in rows],
            "start_et": [r[1] for r in rows],
            "end_et": [r[2] for r in rows],
            "kind": [r[3] for r in rows],
            "note": ["" for _ in rows],
        },
        schema=EXCLUSIONS_SCHEMA,
    )


@pytest.mark.parametrize(
    ("day", "utc_hour"),
    [
        (date(2024, 3, 8), 15),  # EST: 10:00 ET = 15:00 UTC
        (date(2024, 3, 11), 14),  # EDT: 10:00 ET = 14:00 UTC
        (date(2024, 11, 1), 14),
        (date(2024, 11, 4), 15),
    ],
)
def test_release_window_either_side_of_dst(cfg: ProjectConfig, day: date, utc_hour: int) -> None:
    minutes = cfg.session.minutes_utc(day, trimmed=True)
    excl = _exclusions([(day, time(9, 58), time(10, 2), "release")])
    flags = exclusion_flags(minutes, day, excl, cfg.session.tz)
    hit = flags.filter(pl.col("excluded"))["minute_utc"]
    assert [(t.hour, t.minute) for t in hit.to_list()] == [
        (utc_hour - 1, 58),
        (utc_hour - 1, 59),
        (utc_hour, 0),
        (utc_hour, 1),
    ]
    assert flags.filter(pl.col("excluded"))["exclusion_kind"].cast(
        pl.String
    ).unique().to_list() == ["release"]


def test_trimmed_session_either_side_of_dst(cfg: ProjectConfig) -> None:
    before = cfg.session.minutes_utc(date(2024, 3, 8), trimmed=True)
    after = cfg.session.minutes_utc(date(2024, 3, 11), trimmed=True)
    assert (before[0].hour, before[0].minute) == (14, 35)
    assert (after[0].hour, after[0].minute) == (13, 35)
    assert len(before) == len(after) == 380


def test_whole_day_and_priority(cfg: ProjectConfig) -> None:
    minutes = cfg.session.minutes_utc(DAY, trimmed=True)
    excl = _exclusions(
        [
            (DAY, time(13, 58), time(14, 2), "release"),
            (DAY, None, None, "fomc"),
            (date(2024, 7, 11), None, None, "other"),
        ]
    )
    flags = exclusion_flags(minutes, DAY, excl, cfg.session.tz)
    assert flags["excluded"].all()
    assert flags["exclusion_kind"].cast(pl.String).unique().to_list() == ["fomc"]
    none = exclusion_flags(minutes, date(2024, 7, 12), excl, cfg.session.tz)
    assert not none["excluded"].any()
    assert none["exclusion_kind"].null_count() == none.height


def test_repo_exclusions_cover_fomc_and_releases(cfg: ProjectConfig) -> None:
    from pipeline.config import load_exclusions

    excl = load_exclusions()
    fomc = excl.filter(pl.col("kind") == "fomc")["date"].to_list()
    assert date(2024, 9, 18) in fomc and date(2025, 12, 10) in fomc
    assert len(fomc) == 24
    flags = exclusion_flags(cfg.session.minutes_utc(DAY, trimmed=True), DAY, excl, cfg.session.tz)
    assert flags.filter(pl.col("excluded")).height == 8  # 09:58-10:02 and 13:58-14:02


# --- joins and clock offset -------------------------------------------------------------


def test_weather_join(tmp_path: object, cfg: ProjectConfig) -> None:
    from pathlib import Path

    paths = Paths(root=Path(str(tmp_path)))
    minutes = cfg.session.minutes_utc(DAY, trimmed=True)
    absent = weather_labels(paths, DAY, minutes)
    assert absent["L50"].null_count() == absent.height
    assert absent.schema["precip_type"] == WEATHER.schema["precip_type"]

    all_minutes = cfg.session.minutes_utc(DAY, trimmed=False)
    n = len(all_minutes)
    weather = pl.DataFrame(
        {
            "minute_utc": all_minutes.cast(UTC_NS),
            "Rmax_path": np.full(n, 60.0),
            "L25": np.full(n, 20.0),
            "L50": np.full(n, 12.0),
            "precip_type": pl.Series([PrecipType.CONVECTIVE.value] * n).cast(
                WEATHER.schema["precip_type"]
            ),
            "hail_or_brightband": [False] * n,
            "rain_secondary": [True] * n,
        }
    ).with_columns(
        pl.lit(None, dtype=WEATHER.schema[c]).alias(c)
        for c in WEATHER.columns
        if c not in {"minute_utc", "Rmax_path", "L25", "L50", "precip_type"}
        and c not in {"hail_or_brightband", "rain_secondary"}
    )
    out = paths.weather(DAY)
    out.parent.mkdir(parents=True)
    WEATHER.validate(weather).write_parquet(out)
    joined = weather_labels(paths, DAY, minutes)
    assert joined.height == 380
    assert joined["L50"].to_list() == [12.0] * 380


def test_clock_offset(cfg: ProjectConfig) -> None:
    h = cfg.histogram
    counts = np.full(h.n_bins, 5.0)
    counts[h.bin_index(4.1)] = 500  # forward mode, bin centre 4.125 ms
    counts[h.bin_index(-3.9)] = 300  # reverse mode, bin centre -3.875 ms
    counts[h.bin_index(6.5)] = 200  # slower fiber mode must not win
    fwd, rev, delta = clock_offset_ms(counts, h)
    assert fwd == pytest.approx(4.125)
    assert rev == pytest.approx(-3.875)
    assert delta == pytest.approx(0.125)
    assert clock_offset_ms(np.zeros(h.n_bins), h) == (None, None, None)
