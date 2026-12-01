"""Unit tests for the kill-test numerical core (pipeline.analysis.stats)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from pipeline.analysis.stats import (
    DaySeries,
    block_bootstrap,
    bootstrap_effects,
    draw_blocks,
    draw_shifts,
    episodes,
    onset_mask,
    permutation_test,
    pooled,
    rng_for,
    rotated_effects,
    rotation_sums,
    shift_labels,
)


def _day(seed: int, n: int = 40, frac: float = 0.3, nan_frac: float = 0.1) -> DaySeries:
    rng = np.random.default_rng(seed)
    diff = rng.normal(size=n)
    diff[rng.random(n) < nan_frac] = np.nan
    return DaySeries(diff, rng.random(n) < frac)


def test_rotation_sums_match_brute_force() -> None:
    day = _day(1)
    sums, counts = rotation_sums(day)
    for k in range(day.n):
        lab = np.roll(day.label, k)
        v = lab & np.isfinite(day.diff)
        assert sums[k] == pytest.approx(day.diff[v].sum())
        assert counts[k] == v.sum()
    assert sums[0] / counts[0] == pytest.approx(day.effect())


def test_pooled_is_minute_weighted() -> None:
    a = DaySeries(np.array([1.0, 1.0, 1.0, 0.0]), np.array([True, True, True, False]))
    b = DaySeries(np.array([5.0, 0.0]), np.array([True, False]))
    effect, n = pooled([a, b])
    assert n == 4
    assert effect == pytest.approx((3 + 5) / 4)


def test_permutation_counts_observed_and_is_bounded() -> None:
    days = [_day(s) for s in range(3)]
    shifts = draw_shifts([d.n for d in days], 999, rng_for(0, "t"))
    res = permutation_test(days, shifts)
    assert 1 / 1000 <= res.p_value <= 1
    assert res.p_value == (1 + res.n_extreme) / 1000
    null = rotated_effects(days, shifts)
    assert res.n_extreme == int((np.abs(null) >= abs(res.observed) * (1 - 1e-12)).sum())


def test_permutation_identity_shifts_are_all_extreme() -> None:
    days = [_day(s) for s in range(2)]
    shifts = [np.zeros(50, dtype=np.int64) for _ in days]
    assert permutation_test(days, shifts).p_value == 1.0


def test_permutation_detects_planted_effect() -> None:
    rng = np.random.default_rng(3)
    days = []
    for _ in range(3):
        lab = np.zeros(380, dtype=bool)
        lab[100:160] = True
        days.append(DaySeries(rng.normal(size=380) + 2.0 * lab, lab))
    shifts = draw_shifts([380] * 3, 2000, rng_for(0, "x"))
    res = permutation_test(days, shifts)
    assert res.p_value == pytest.approx(1 / 2001)


def test_rng_for_is_deterministic_and_keyed() -> None:
    a = rng_for(0, "perm:rain").integers(0, 10**9, 5)
    b = rng_for(0, "perm:rain").integers(0, 10**9, 5)
    c = rng_for(0, "perm:onset").integers(0, 10**9, 5)
    assert (a == b).all()
    assert not (a == c).all()


def test_block_draws_cover_exactly_n_minutes() -> None:
    draws = draw_blocks([380, 7], 100, 15, rng_for(0, "b"))
    for draw, n in zip(draws, [380, 7], strict=True):
        assert ((draw.ends - draw.starts).sum(axis=1) == n).all()
        assert int(np.min(draw.starts)) >= 0
        assert int(np.max(draw.ends)) <= n


def test_bootstrap_matches_explicit_resample() -> None:
    days = [_day(5, n=50), _day(6, n=50)]
    draws = draw_blocks([50, 50], 20, 15, rng_for(0, "e"))
    fast = bootstrap_effects(days, draws)
    for b in range(20):
        num = den = 0.0
        for day, draw in zip(days, draws, strict=True):
            idx = np.concatenate(
                [np.arange(s, e) for s, e in zip(draw.starts[b], draw.ends[b], strict=True)]
            )
            v = day.valid[idx]
            num += day.diff[idx][v].sum()
            den += v.sum()
        assert fast[b] == pytest.approx(num / den)


def test_bootstrap_interval_covers_effect() -> None:
    rng = np.random.default_rng(9)
    lab = np.ones(380, dtype=bool)
    days = [DaySeries(rng.normal(1.0, 1.0, 380), lab) for _ in range(3)]
    draws = draw_blocks([380] * 3, 2000, 15, rng_for(0, "c"))
    res = block_bootstrap(days, draws, 0.95)
    assert res.lo < pooled(days)[0] < res.hi
    assert res.hi - res.lo == pytest.approx(2 * 1.96 / math.sqrt(1140), rel=0.25)


def test_episodes_merge_short_gaps() -> None:
    rain = np.zeros(60, dtype=bool)
    rain[[3, 4, 5, 11, 12, 30, 31]] = True  # gap 5 between 5 and 11 merges; 12->30 splits
    assert episodes(rain, 5) == [(3, 12), (30, 31)]
    assert episodes(rain, 4) == [(3, 5), (11, 12), (30, 31)]
    assert episodes(np.zeros(5, dtype=bool), 5) == []


def test_onset_mask_keeps_first_minutes_of_each_episode() -> None:
    rain = np.zeros(100, dtype=bool)
    rain[10:40] = True
    rain[60:65] = True
    m = onset_mask(rain, 5, 15)
    assert np.flatnonzero(m).tolist() == [*range(10, 25), *range(60, 65)]


def test_onset_window_counts_only_rain_minutes() -> None:
    rain = np.zeros(50, dtype=bool)
    rain[[10, 11, 14, 15]] = True  # one episode with a 2-minute gap
    assert np.flatnonzero(onset_mask(rain, 5, 15)).tolist() == [10, 11, 14, 15]


def test_shift_labels() -> None:
    lab = np.zeros(10, dtype=bool)
    lab[[0, 5, 9]] = True
    assert np.flatnonzero(shift_labels(lab, 2)).tolist() == [2, 7]
    assert np.flatnonzero(shift_labels(lab, -5)).tolist() == [0, 4]
    assert not shift_labels(lab, 10).any()
    assert not shift_labels(lab, -12).any()
