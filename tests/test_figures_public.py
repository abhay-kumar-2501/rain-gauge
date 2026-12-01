"""Public hero figure: normalisation and a plotting smoke test on synthetic counts."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from pipeline.analysis.figures_public import (
    X_RANGE_MS,
    PairMinutes,
    PooledCurves,
    normalise,
    plot_hero,
    plot_og,
    site_curves,
    site_paths,
    summarise,
    write_compact_json,
)
from pipeline.analysis.injection import inject
from pipeline.config import ProjectConfig, load_config
from pipeline.features import Windows, features_from_counts
from pipeline.paths import Paths


@pytest.fixture(scope="module")
def cfg() -> ProjectConfig:
    return load_config()


@pytest.fixture(scope="module")
def w(cfg: ProjectConfig) -> Windows:
    return Windows.from_config(cfg)


def _counts(w: Windows, fiber: float, scale: float, seed: int) -> np.ndarray:
    """Flat background plus a fast mode near 3.95 ms and an optional bump near 6.5 ms."""
    rng = np.random.default_rng(seed)
    x = w.centers_ms
    lam = 20.0 + 400.0 * np.exp(-0.5 * ((x - 3.97) / 0.05) ** 2)
    lam += 300.0 * np.exp(-0.5 * ((x - 4.3) / 0.25) ** 2)
    lam += fiber * np.exp(-0.5 * ((x - 6.5) / 0.25) ** 2)
    out: np.ndarray = rng.poisson(lam * scale).astype(np.float64)
    return out


def test_normalise_matches_slow_share_altbase(w: Windows) -> None:
    c = _counts(w, fiber=80.0, scale=1.0, seed=0)
    y = normalise(c, w)
    assert y[w.fast].sum() + y[w.slow].sum() == pytest.approx(1.0)
    expected = features_from_counts(c[None, :], w)["slow_share_altbase"][0]
    assert y[w.slow].sum() == pytest.approx(expected)


def test_normalise_is_scale_free(w: Windows) -> None:
    c = _counts(w, fiber=0.0, scale=1.0, seed=1)
    np.testing.assert_allclose(normalise(3.0 * c, w), normalise(c, w))


def test_normalise_rejects_empty(w: Windows) -> None:
    with pytest.raises(ValueError):
        normalise(np.zeros(len(w.edges_ms)), w)


def test_plot_smoke(w: Windows, tmp_path: Path) -> None:
    curves = PooledCurves(
        edges_ms=w.edges_ms,
        bin_ms=w.bin_ms,
        rain=_counts(w, fiber=120.0, scale=0.6, seed=2),
        dry=_counts(w, fiber=0.0, scale=1.0, seed=3),
        pairs=(
            PairMinutes(date(2025, 6, 30), date(2025, 6, 2), selected_minutes=10, used_minutes=9),
        ),
    )
    summary = summarise(curves, w)
    assert summary["rain"]["slow_window_share"] > summary["dry"]["slow_window_share"]
    assert 3.8 <= summary["dry"]["peak_bin_lower_edge_ms"] < 4.1
    png, svg = tmp_path / "hero.png", tmp_path / "hero.svg"
    plot_hero(curves, w, png, svg)
    assert png.stat().st_size > 10_000
    assert svg.read_text(encoding="utf-8").lstrip().startswith("<?xml")


def _curves(w: Windows) -> PooledCurves:
    return PooledCurves(
        edges_ms=w.edges_ms,
        bin_ms=w.bin_ms,
        rain=_counts(w, fiber=60.0, scale=0.6, seed=4),
        dry=_counts(w, fiber=0.0, scale=1.0, seed=5),
        pairs=(
            PairMinutes(date(2025, 6, 30), date(2025, 6, 2), selected_minutes=10, used_minutes=9),
            PairMinutes(date(2025, 7, 25), date(2025, 7, 18), selected_minutes=8, used_minutes=8),
        ),
    )


def test_site_curves_match_hero_curves(w: Windows, cfg: ProjectConfig, tmp_path: Path) -> None:
    curves = _curves(w)
    doc = site_curves(curves, curves, w, cfg)
    lag = np.array(doc["lag_ms"])
    assert lag[0] >= X_RANGE_MS[0] and lag[-1] <= X_RANGE_MS[1]
    assert len(doc["storm"]) == len(doc["dry"]) == len(lag) == 200
    keep = (curves.centers_ms >= X_RANGE_MS[0]) & (curves.centers_ms <= X_RANGE_MS[1])
    np.testing.assert_allclose(doc["dry"], normalise(curves.dry, w)[keep] * 100, atol=6e-4)
    assert doc["summary"]["minutes"] == 17
    assert doc["summary"]["storm_slow_share"] == pytest.approx(
        normalise(curves.rain, w)[w.slow].sum(), abs=1e-4
    )
    assert doc["windows"]["slow_ms"] == [5.5, 9.0]
    assert doc["windows"]["fast_ms"] == [3.8, 5.5]
    # Stays small once minified.
    out = tmp_path / "curves.json"
    write_compact_json(out, doc)
    assert out.stat().st_size < 12_000
    assert json.loads(out.read_text())["injection"]["shift_bins"] == 50


def test_site_injection_indices_reproduce_injection_model(w: Windows, cfg: ProjectConfig) -> None:
    """Shifting the exported dry curve as the page does == inject() on raw counts, normalised."""
    curves = _curves(w)
    doc = site_curves(curves, curves, w, cfg)
    inj = doc["injection"]
    f = 0.1
    y = np.array(doc["dry"], dtype=np.float64)
    lo, hi, k = inj["source_start"], inj["source_stop"], inj["shift_bins"]
    moved = f * (y[lo:hi] + inj["dry_baseline"])
    y[lo:hi] -= moved
    y[lo + k : hi + k] += moved

    raw = inject(curves.dry[None, :], np.array([True]), f, w.fast, k)[0]
    keep = (curves.centers_ms >= X_RANGE_MS[0]) & (curves.centers_ms <= X_RANGE_MS[1])
    np.testing.assert_allclose(y, normalise(raw, w)[keep] * 100, atol=1e-3)
    assert lo == int(np.flatnonzero(np.isclose(np.array(doc["lag_ms"]), 3.825))[0])


def test_og_card_size(w: Windows, tmp_path: Path) -> None:
    png = tmp_path / "og.png"
    plot_og(_curves(w), w, png)
    head = png.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(head[16:20], "big") == 1200
    assert int.from_bytes(head[20:24], "big") == 630


def test_site_paths(tmp_path: Path) -> None:
    js, og = site_paths(Paths(root=tmp_path))
    assert js == tmp_path / "site" / "data" / "curves.json"
    assert og == tmp_path / "site" / "og.png"
