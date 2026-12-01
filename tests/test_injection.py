"""Signal-injection sensitivity analysis (post hoc): injection mechanics on synthetic counts."""

from __future__ import annotations

import numpy as np
import pytest

from pipeline.analysis.data import DayFrame, DayPair
from pipeline.analysis.effects import MAIN_PAIR, analyse_subset
from pipeline.analysis.injection import (
    OUTCOMES,
    DayCounts,
    Sample,
    evaluate,
    first_crossing,
    inject,
    injected_features,
    kill_test_shifts,
    shift_bins,
)
from pipeline.config import ProjectConfig, load_config
from pipeline.features import Windows, apply_fallback, features_from_counts


@pytest.fixture(scope="module")
def cfg() -> ProjectConfig:
    return load_config()


@pytest.fixture(scope="module")
def w(cfg: ProjectConfig) -> Windows:
    return Windows.from_config(cfg)


def _synthetic(cfg: ProjectConfig, n_min: int = 20, seed: int = 1) -> np.ndarray:
    """Integer counts: flat background, a sharp fast mode near 4 ms, a small slow tail."""
    h = cfg.histogram
    rng = np.random.default_rng(seed)
    counts = rng.poisson(0.3, size=(n_min, h.n_bins)).astype(np.float64)
    for lag, lam in ((3.95, 120.0), (4.2, 80.0), (4.3, 30.0), (6.0, 4.0)):
        counts[:, h.bin_index(lag)] += rng.poisson(lam, size=n_min)
    return counts


def test_shift_bins(cfg: ProjectConfig) -> None:
    assert shift_bins(cfg, 2.5) == 50
    with pytest.raises(ValueError):
        shift_bins(cfg, 2.51)


@pytest.mark.parametrize("binomial", [False, True])
def test_mass_conserved(cfg: ProjectConfig, w: Windows, binomial: bool) -> None:
    counts = _synthetic(cfg)
    rows = np.zeros(counts.shape[0], dtype=bool)
    rows[::3] = True
    rng = np.random.default_rng(0) if binomial else None
    out = inject(counts, rows, 0.3, w.fast, 50, rng)
    np.testing.assert_allclose(out.sum(axis=1), counts.sum(axis=1))
    np.testing.assert_array_equal(out[~rows], counts[~rows])
    # baseline windows untouched
    np.testing.assert_array_equal(out[:, w.baseline], counts[:, w.baseline])
    np.testing.assert_array_equal(out[:, w.alt_baseline], counts[:, w.alt_baseline])
    if binomial:
        np.testing.assert_array_equal(out, np.round(out))


def test_f0_identity(cfg: ProjectConfig, w: Windows) -> None:
    counts = _synthetic(cfg)
    rows = np.ones(counts.shape[0], dtype=bool)
    np.testing.assert_array_equal(inject(counts, rows, 0.0, w.fast, 50), counts)
    np.testing.assert_array_equal(
        inject(counts, rows, 0.0, w.fast, 50, np.random.default_rng(0)), counts
    )
    n = counts.shape[0]
    dc = DayCounts(
        day=cfg.dates.killtest_storm[0],
        counts=counts,
        use_fallback=np.arange(n) % 7 == 0,
        keep_idx=np.arange(2, n - 2, dtype=np.int64),
        excluded=np.zeros(n - 4, dtype=bool),
    )
    label = np.ones(n - 4, dtype=bool)
    got = injected_features(cfg, w, dc, label, 0.0, 50, None)
    eff = apply_fallback(counts[:, None, :], dc.use_fallback, cfg.features.fallback_window_min)
    ref = features_from_counts(eff[dc.keep_idx, 0, :], w)
    for col in ("slow_share", "slow_share_altbase", "t50"):
        np.testing.assert_array_equal(got[col], ref[col])


def test_shifted_mass_lands_at_delta(cfg: ProjectConfig, w: Windows) -> None:
    h = cfg.histogram
    counts = np.zeros((2, h.n_bins))
    src = h.bin_index(4.0)
    counts[:, src] = 100.0
    rows = np.array([True, False])
    out = inject(counts, rows, 0.25, w.fast, 50)
    assert out[0, src] == 75.0
    assert out[0, h.bin_index(6.5)] == 25.0
    assert out[0].sum() == 100.0
    assert out[1, src] == 100.0
    full = inject(counts, rows, 1.0, w.fast, 50)
    assert full[0, src] == 0.0 and full[0, src + 50] == 100.0
    # mass outside the fast window is never moved
    counts[:, h.bin_index(2.0)] = 10.0
    out = inject(counts, rows, 0.5, w.fast, 50)
    assert out[0, h.bin_index(2.0)] == 10.0


def test_binomial_moves_at_most_count(cfg: ProjectConfig, w: Windows) -> None:
    h = cfg.histogram
    counts = np.zeros((1, h.n_bins))
    counts[0, h.bin_index(4.0)] = 50.0
    counts[0, h.bin_index(4.5)] = -20.0
    rows = np.array([True])
    out = inject(counts, rows, 0.4, w.fast, 50, np.random.default_rng(3))
    moved_pos = out[0, h.bin_index(6.5)]
    moved_neg = out[0, h.bin_index(7.0)]
    assert 0 <= moved_pos <= 50 and -20 <= moved_neg <= 0
    assert out[0, h.bin_index(4.0)] == 50 - moved_pos
    with pytest.raises(ValueError):
        inject(counts + 0.5, rows, 0.4, w.fast, 50, np.random.default_rng(3))


def test_rejects_bad_arguments(cfg: ProjectConfig, w: Windows) -> None:
    counts = _synthetic(cfg)
    rows = np.ones(counts.shape[0], dtype=bool)
    with pytest.raises(ValueError):
        inject(counts, rows, 1.5, w.fast, 50)
    with pytest.raises(ValueError):
        inject(counts, rows, 0.1, w.fast, 0)
    with pytest.raises(ValueError):
        inject(counts, rows, 0.1, w.fast, cfg.histogram.n_bins)


def test_slow_share_monotone_in_f(cfg: ProjectConfig, w: Windows) -> None:
    counts = _synthetic(cfg, n_min=10)
    rows = np.ones(counts.shape[0], dtype=bool)
    fs = np.linspace(0.0, 1.0, 21)
    feats = [features_from_counts(inject(counts, rows, float(f), w.fast, 50), w) for f in fs]
    for col in ("slow_share", "slow_share_altbase", "t50"):
        series = np.stack([f[col] for f in feats])  # (f, minute)
        assert np.all(np.isfinite(series))
        assert np.all(np.diff(series, axis=0) >= -1e-12), col
        assert np.all(series[-1] > series[0]), col
    # f = 1 moves every fast count into the slow window: share = 1 on the alt baseline
    # up to the (tiny) baseline subtraction
    assert np.all(feats[-1]["slow_share_altbase"] > 0.95)


def test_first_crossing() -> None:
    x = [0.0, 0.1, 0.2, 0.3]
    assert first_crossing(x, [0.0, 0.4, 0.9, 1.0], 0.8) == pytest.approx(0.18)
    assert first_crossing(x, [0.0, 0.1, 0.2, 0.3], 0.8) is None
    assert first_crossing(x, [0.9, 1.0, 1.0, 1.0], 0.8) == 0.0
    assert first_crossing(x, [float("nan"), 0.5, 0.85, 1.0], 0.8) == pytest.approx(
        0.1 + 0.1 * 0.3 / 0.35
    )


def test_actual_labels_f0_reproduces_kill_test(cfg: ProjectConfig) -> None:
    """With the kill-test permutation draws, the f = 0 actual-labels row equals the kill test."""
    rng = np.random.default_rng(5)
    n = 90

    def frame(day_offset: int, shift: float) -> DayFrame:
        vals = {
            (MAIN_PAIR, "slow_share"): rng.normal(0.2 + shift, 0.05, n),
            (MAIN_PAIR, "slow_share_altbase"): rng.normal(0.1 + shift, 0.05, n),
            (MAIN_PAIR, "t50"): rng.normal(4.0 + shift, 0.1, n),
        }
        return DayFrame(
            day=cfg.dates.killtest_storm[0].replace(day=1 + day_offset),
            n=n,
            values=vals,
            labels={},
        )

    pairs = [DayPair(storm=frame(i, 0.01), dry=frame(i + 10, 0.0)) for i in range(3)]
    rain = []
    for _ in range(3):
        lab = np.zeros(n, dtype=bool)
        lab[rng.integers(0, n - 20) :][:20] = True
        rain.append(lab)
    sample = Sample(name="K3", pairs=pairs, counts=[], rain=rain)
    shifts = kill_test_shifts(cfg, sample)
    storm_values = [{o.column: p.storm.value(MAIN_PAIR, o.column) for o in OUTCOMES} for p in pairs]
    got = evaluate(cfg, sample, storm_values, rain, shifts)
    kt = analyse_subset(cfg, "kt", "", pairs, rain, OUTCOMES, key="rain")
    for o in OUTCOMES:
        assert got[o.name]["effect"] == pytest.approx(kt.main[o.name].effect)
        assert got[o.name]["p"] == kt.main[o.name].permutation.p_value
