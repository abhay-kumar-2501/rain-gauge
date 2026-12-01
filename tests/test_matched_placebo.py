"""Matched controls / triple difference (FR-15) and placebos (FR-16) on synthetic data."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from pipeline.analysis import matched, placebo
from pipeline.analysis.data import SLOW_SHARE, DayFrame, day_frame
from pipeline.analysis.effects import MAIN_PAIR
from pipeline.config import ProjectConfig
from pipeline.contracts import WEATHER
from pipeline.paths import Paths
from tests.synthetic import (
    DRY_DAYS,
    STORM_DAYS,
    DaySpec,
    PairSpec,
    make_config,
    make_features,
    storm_scenario,
    write_features,
)

POOL = (
    date(2024, 7, 3),
    date(2024, 7, 17),
    date(2024, 7, 23),
    date(2024, 7, 24),
    date(2024, 7, 30),
    date(2024, 8, 13),
)
FAR_DRY = date(2024, 10, 1)


def _frames(cfg: ProjectConfig, specs: list[DaySpec]) -> dict[date, DayFrame]:
    return {s.day: day_frame(cfg, make_features(cfg, s)) for s in specs}


def _storms_and_pool(
    cfg: ProjectConfig, *, spy_effect: float = 0.0, common_shift: float = 0.0
) -> tuple[list[DayFrame], list[DayFrame]]:
    specs = storm_scenario(cfg, spy_effect=spy_effect, dry=POOL, seed=4)
    for s in specs[: len(STORM_DAYS)]:
        s.spy.slow_share_base += common_shift
        s.nq.slow_share_base += common_shift
    # A far-away dry day with absurd values must never be used as a control.
    specs.append(DaySpec(day=FAR_DRY, spy=PairSpec(slow_share_base=5.0), seed=4))
    frames = _frames(cfg, specs)
    storms = [frames[d] for d in STORM_DAYS]
    pool = [frames[d] for d in (*POOL, FAR_DRY)]
    return storms, pool


def _rain(cfg: ProjectConfig, storms: list[DayFrame]) -> list[np.ndarray]:
    return [s.label_above("L50", cfg.weather.l50_km_threshold) for s in storms]


def test_matched_controls_respect_rule() -> None:
    cfg = make_config()
    storms, pool = _storms_and_pool(cfg)
    cuts = matched.rv_cuts([*storms, *pool])
    md = matched.matched_day(cfg, storms[0], pool, cuts, SLOW_SHARE)
    assert md.n_controls.max() <= cfg.matching.dry_days
    assert md.n_controls.mean() > 1.0  # ~1/3 of the in-window pool shares the tercile
    assert np.nanmax(md.control_mean[MAIN_PAIR]) < 100  # FAR_DRY (500 pp) never used


def test_triple_difference_recovers_planted_effect() -> None:
    cfg = make_config()
    storms, pool = _storms_and_pool(cfg, spy_effect=0.12)
    (res, _) = matched.matched_estimates(cfg, storms, pool, _rain(cfg, storms))
    t = res.triple
    assert t.effect == pytest.approx(12.0, abs=2.0)
    assert t.bootstrap.lo > 0
    assert t.permutation.p_value < 0.01


def test_triple_difference_is_zero_on_shuffled_labels() -> None:
    # Storm days carry a common +5 pp shift on both pairs (not a route effect) and the
    # rain labels are shuffled across minutes: the single matched difference picks up the
    # shift, the triple difference must be zero within its interval (FR-15).
    cfg = make_config()
    storms, pool = _storms_and_pool(cfg, common_shift=0.05)
    rng = np.random.default_rng(11)
    labels = [rng.permutation(r) for r in _rain(cfg, storms)]
    (res, _) = matched.matched_estimates(cfg, storms, pool, labels)
    assert res.main.effect == pytest.approx(5.0, abs=2.0)
    assert res.triple.bootstrap.lo <= 0 <= res.triple.bootstrap.hi
    assert abs(res.triple.effect) < 1.5


def test_run_matched_writes_json(tmp_path: Path) -> None:
    cfg = make_config(dry=DRY_DAYS)
    paths = Paths(root=tmp_path)
    for s in storm_scenario(cfg, spy_effect=0.12):
        write_features(paths, make_features(cfg, s))
    doc = matched.run_matched(cfg, paths)
    saved = json.loads((tmp_path / "results" / "matched.json").read_text())
    assert saved["outcomes"]["slow_share"]["triple_difference"]["effect"] == pytest.approx(
        doc["outcomes"]["slow_share"]["triple_difference"]["effect"]
    )


def test_temporal_placebo_shows_no_effect(tmp_path: Path) -> None:
    cfg = make_config()
    paths = Paths(root=tmp_path)
    for s in storm_scenario(cfg, spy_effect=0.12):
        write_features(paths, make_features(cfg, s))
    doc = placebo.run_placebos(cfg, paths)
    for key in ("shift_-60min", "shift_+60min"):
        o = doc["temporal_shift"][key]["outcomes"]["slow_share"]
        assert o["main_interval_contains_zero"] is True, key
        assert abs(o["main"]["effect"]) < 2.0
    assert doc["temporal_adjacent_day"]["next_weekday"]["status"] == "not available"
    assert doc["spatial"]["texas"]["status"] == "not available"
    assert doc["after_close"]["status"] == "not available"
    assert (tmp_path / "results" / "placebo.json").exists()


def test_spatial_placebo_interface(tmp_path: Path) -> None:
    cfg = make_config()
    paths = Paths(root=tmp_path)
    specs = storm_scenario(cfg, spy_effect=0.12)
    for s in specs:
        write_features(paths, make_features(cfg, s))
    n = cfg.session.analysis_minutes
    for day in STORM_DAYS:
        l50 = np.zeros(n)
        l50[300:340] = 20.0  # off-corridor rain at a time with no route effect
        w = pl.DataFrame(
            {
                "minute_utc": cfg.session.minutes_utc(day),
                "Rmax_path": np.where(l50 > 0, 80.0, 1.0),
                "L25": l50 + 1,
                "L50": l50,
                "precip_type": pl.Series(["none"] * n).cast(WEATHER.schema["precip_type"]),
                "hail_or_brightband": np.zeros(n, dtype=bool),
                "rain_secondary": l50 > 0,
            }
        ).with_columns(
            pl.lit(None, dtype=WEATHER.schema[c]).alias(c)
            for c in WEATHER.columns
            if c not in ("minute_utc", "Rmax_path", "L25", "L50", "precip_type")
            and c not in ("hail_or_brightband", "rain_secondary")
        )
        path = placebo.placebo_weather_path(paths, "texas", day)
        path.parent.mkdir(parents=True, exist_ok=True)
        WEATHER.validate(w).write_parquet(path)
    doc = placebo.run_placebos(cfg, paths)
    o = doc["spatial"]["texas"]["outcomes"]["slow_share"]
    assert o["main"]["n"] == 3 * 40
    assert o["main_interval_contains_zero"] is True
