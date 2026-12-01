"""Tests for ITU-R P.838-3 rain attenuation (FR-08 hand-computed check)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from pipeline.attenuation import (
    Polarisation,
    coefficients,
    path_attenuation,
    specific_attenuation,
)

H, V = Polarisation.HORIZONTAL, Polarisation.VERTICAL


@pytest.mark.parametrize(
    ("f_ghz", "pol", "k", "alpha"),
    [
        # Values printed in the frequency table of ITU-R P.838-3.
        (10, H, 0.01217, 1.2571),
        (20, H, 0.09164, 1.0568),
        (30, H, 0.2403, 0.9485),
        (10, V, 0.01129, 1.2156),
        (20, V, 0.09611, 0.9847),
    ],
)
def test_coefficients_match_recommendation_table(
    f_ghz: float, pol: Polarisation, k: float, alpha: float
) -> None:
    c = coefficients(f_ghz, pol)
    assert c.k == pytest.approx(k, rel=2e-3)
    assert c.alpha == pytest.approx(alpha, abs=2e-4)


def test_hand_computed_11ghz() -> None:
    # Hand calculation of the kH fit at f = 11 GHz (x = log10 11 = 1.0413927):
    x = math.log10(11)
    terms = [
        -5.33980 * math.exp(-(((x + 0.10008) / 1.13098) ** 2)),
        -0.35351 * math.exp(-(((x - 1.26970) / 0.45400) ** 2)),
        -0.23789 * math.exp(-(((x - 0.86036) / 0.15354) ** 2)),
        -0.94158 * math.exp(-(((x - 0.64552) / 0.16817) ** 2)),
    ]
    k = 10 ** (sum(terms) - 0.18961 * x + 0.71147)
    assert k == pytest.approx(0.017719, rel=1e-4)
    c = coefficients(11)
    assert c.k == pytest.approx(k, rel=1e-12)
    assert c.alpha == pytest.approx(1.2140, abs=1e-4)
    # gamma = k R^alpha at 50 mm/h: 0.017719 * 50**1.2140 = 2.046 dB/km.
    assert c.specific_attenuation(50) == pytest.approx(2.046, abs=0.002)


# PRD "Rain loss by radio band" table (docs/prd/02-experience-spec.md), dB/km.
PRD_TABLE = {
    (10, 6): 0.03, (10, 11): 0.29, (10, 18): 0.85, (10, 23): 1.35, (10, 80): 6.0,
    (25, 6): 0.12, (25, 11): 0.88, (25, 18): 2.3, (25, 23): 3.4, (25, 80): 11.6,
    (50, 6): 0.36, (50, 11): 2.1, (50, 18): 4.9, (50, 23): 7.0, (50, 80): 18.9,
}  # fmt: skip


@pytest.mark.parametrize(("rain", "f_ghz"), sorted(PRD_TABLE))
def test_prd_table(rain: int, f_ghz: int) -> None:
    got = float(specific_attenuation(rain, f_ghz))
    # Every cell agrees within 3%; 13 of 15 also round to the PRD's printed digits.
    # Exceptions at 50 mm/h: 6 GHz gives 0.355 (PRD 0.36), 11 GHz gives 2.046 (PRD 2.1).
    assert got == pytest.approx(PRD_TABLE[(rain, f_ghz)], rel=0.03, abs=0.005)


def test_prd_last_digit_disagreements_are_small() -> None:
    g11 = float(specific_attenuation(50, 11))
    g6 = float(specific_attenuation(50, 6))
    assert round(g11, 1) == 2.0 and abs(g11 - 2.1) / 2.1 < 0.03
    assert round(g6, 2) == 0.35 and abs(g6 - 0.36) / 0.36 < 0.02


def test_path_attenuation_uniform_and_profile() -> None:
    gamma50 = float(specific_attenuation(50, 11))
    assert path_attenuation(np.full(10, 50.0), 1.0, 11) == pytest.approx(10 * gamma50)
    # Hand profile: 5 km at 25 mm/h, 2 km at 50 mm/h, 3 km dry, 0.5 km steps.
    rain = np.array([25.0] * 10 + [50.0] * 4 + [0.0] * 6)
    expected = 5 * 0.017719 * 25**1.2140 + 2 * 0.017719 * 50**1.2140
    assert path_attenuation(rain, 0.5, 11) == pytest.approx(expected, rel=1e-3)
    # Non-uniform steps and missing values (NaN, MRMS negatives) contribute nothing.
    rain = np.array([50.0, np.nan, -3.0, 50.0])
    ds = np.array([1.0, 5.0, 5.0, 2.0])
    assert path_attenuation(rain, ds, 11) == pytest.approx(3 * gamma50)


def test_lower_bands_attenuate_less() -> None:
    g = [float(specific_attenuation(50, f)) for f in (6, 11, 18, 23, 80)]
    assert g == sorted(g)


@pytest.mark.parametrize("f_ghz", [0.5, 1001])
def test_out_of_range(f_ghz: float) -> None:
    with pytest.raises(ValueError, match="1-1000 GHz"):
        coefficients(f_ghz)


def test_negative_step_rejected() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        path_attenuation(np.array([10.0]), np.array([-1.0]), 11)
