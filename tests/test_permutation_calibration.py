"""Calibration of the circular-shift permutation p-value under the null (slow).

Run with ``uv run pytest -m slow``. Under no effect, with autocorrelated noise like the
per-minute features, the kill-test p-value should be close to uniform.
"""

from __future__ import annotations

import numpy as np
import pytest

from pipeline.analysis.stats import DaySeries, draw_shifts, permutation_test, rng_for
from tests.synthetic import ar1, block

N_RUNS = 1000
ROTATIONS = 199
N_MIN = 380


def _null_pvalues() -> np.ndarray:
    rng = np.random.default_rng(2024)
    rain = [block(N_MIN, (60 + 10 * i, 40), (200 + 7 * i, 50)) for i in range(3)]
    pvals = np.empty(N_RUNS)
    for run in range(N_RUNS):
        days = [
            DaySeries(ar1(rng, N_MIN, 7.0) - ar1(rng, N_MIN, 7.0) + rng.normal(0, 3), lab)
            for lab in rain
        ]
        shifts = draw_shifts([N_MIN] * 3, ROTATIONS, rng_for(run, "calibration"))
        pvals[run] = permutation_test(days, shifts).p_value
    return pvals


@pytest.mark.slow
def test_pvalues_are_uniform_under_the_null() -> None:
    p = _null_pvalues()
    for alpha in (0.05, 0.1, 0.25, 0.5):
        rate = float((p <= alpha).mean())
        se = np.sqrt(alpha * (1 - alpha) / N_RUNS)
        assert abs(rate - alpha) < 3.5 * se + 1 / (ROTATIONS + 1), (alpha, rate)
    # Kolmogorov-Smirnov distance to U(0, 1); 1.63/sqrt(n) is the 1% critical value.
    ps = np.sort(p)
    grid = np.arange(1, N_RUNS + 1) / N_RUNS
    ks = max(np.max(grid - ps), np.max(ps - (grid - 1 / N_RUNS)))
    assert ks < 1.63 / np.sqrt(N_RUNS) + 1 / (ROTATIONS + 1)
