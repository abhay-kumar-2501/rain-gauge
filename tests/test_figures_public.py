"""Public hero figure: normalisation and a plotting smoke test on synthetic counts."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from pipeline.analysis.figures_public import (
    PairMinutes,
    PooledCurves,
    normalise,
    plot_hero,
    summarise,
)
from pipeline.config import ProjectConfig, load_config
from pipeline.features import Windows, features_from_counts


@pytest.fixture(scope="module")
def w() -> Windows:
    cfg: ProjectConfig = load_config()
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
