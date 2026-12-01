"""Rain attenuation from ITU-R P.838-3 (specific attenuation model for rain).

The recommendation gives the specific attenuation ``gamma_R = k * R**alpha`` (dB/km) for a
rain rate ``R`` (mm/h), with ``k`` and ``alpha`` fitted as functions of frequency
``f`` (GHz, 1-1000)::

    log10 k = sum_j a_j * exp(-((log10 f - b_j) / c_j)**2) + m_k * log10 f + c_k
    alpha   = sum_j a_j * exp(-((log10 f - b_j) / c_j)**2) + m_a * log10 f + c_a

with four Gaussian terms for ``k`` and five for ``alpha``, and separate coefficient tables
for horizontal (``kH``, ``alphaH``) and vertical (``kV``, ``alphaV``) polarisation (P.838-3,
Tables 1-4). The tables below are transcribed from the recommendation; tests check the
result against values from its own frequency table (e.g. 10 GHz: kH = 0.01217,
alphaH = 1.2571) and against the PRD's illustration table.

Path attenuation (PRD "Weather labeling spec") integrates the radar field along a path
instead of using the P.530 path-reduction shortcut::

    A = sum_i k * R_i**alpha * ds_i      (dB)

This module is pure arithmetic; the per-hop ``A_h`` labels need tier-2 tower chains.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]

F_MIN_GHZ = 1.0
F_MAX_GHZ = 1000.0
"""Validity range of P.838-3."""


class Polarisation(StrEnum):
    """Linear polarisation of the link."""

    HORIZONTAL = "H"
    VERTICAL = "V"


@dataclass(frozen=True)
class _Fit:
    """One P.838-3 coefficient table: Gaussian terms plus a linear term in log10 f."""

    a: tuple[float, ...]
    b: tuple[float, ...]
    c: tuple[float, ...]
    m: float
    const: float

    def __call__(self, f_ghz: float) -> float:
        x = math.log10(f_ghz)
        gauss = sum(
            aj * math.exp(-(((x - bj) / cj) ** 2))
            for aj, bj, cj in zip(self.a, self.b, self.c, strict=True)
        )
        return gauss + self.m * x + self.const


# ITU-R P.838-3 (03/2005), Table 1: coefficients for kH.
_K_H = _Fit(
    a=(-5.33980, -0.35351, -0.23789, -0.94158),
    b=(-0.10008, 1.26970, 0.86036, 0.64552),
    c=(1.13098, 0.45400, 0.15354, 0.16817),
    m=-0.18961,
    const=0.71147,
)
# Table 2: coefficients for kV.
_K_V = _Fit(
    a=(-3.80595, -3.44965, -0.39902, 0.50167),
    b=(0.56934, -0.22911, 0.73042, 1.07319),
    c=(0.81061, 0.51059, 0.11899, 0.27195),
    m=-0.16398,
    const=0.63297,
)
# Table 3: coefficients for alphaH.
_ALPHA_H = _Fit(
    a=(-0.14318, 0.29591, 0.32177, -5.37610, 16.1721),
    b=(1.82442, 0.77564, 0.63773, -0.96230, -3.29980),
    c=(-0.55187, 0.19822, 0.13164, 1.47828, 3.43990),
    m=0.67849,
    const=-1.95537,
)
# Table 4: coefficients for alphaV.
_ALPHA_V = _Fit(
    a=(-0.07771, 0.56727, -0.20238, -48.2991, 48.5833),
    b=(2.33840, 0.95545, 1.14520, 0.791669, 0.791459),
    c=(-0.76284, 0.54039, 0.26809, 0.116226, 0.116479),
    m=-0.053739,
    const=0.83433,
)


@dataclass(frozen=True)
class RainCoefficients:
    """``k`` and ``alpha`` for one frequency and polarisation."""

    f_ghz: float
    polarisation: Polarisation
    k: float
    alpha: float

    def specific_attenuation(self, rain_mm_h: float) -> float:
        """``gamma_R = k * R**alpha`` in dB/km; zero for ``R <= 0``."""
        return self.k * rain_mm_h**self.alpha if rain_mm_h > 0 else 0.0


def coefficients(
    f_ghz: float, polarisation: Polarisation = Polarisation.HORIZONTAL
) -> RainCoefficients:
    """P.838-3 ``k`` and ``alpha`` at ``f_ghz`` (1-1000 GHz)."""
    if not F_MIN_GHZ <= f_ghz <= F_MAX_GHZ:
        raise ValueError(f"P.838-3 is valid for 1-1000 GHz, got {f_ghz}")
    k_fit, a_fit = (_K_H, _ALPHA_H) if polarisation is Polarisation.HORIZONTAL else (_K_V, _ALPHA_V)
    return RainCoefficients(f_ghz, polarisation, 10.0 ** k_fit(f_ghz), a_fit(f_ghz))


def specific_attenuation(
    rain_mm_h: FloatArray | float,
    f_ghz: float,
    polarisation: Polarisation = Polarisation.HORIZONTAL,
) -> FloatArray:
    """Vectorised ``gamma_R`` (dB/km). Non-positive or NaN rain gives 0 dB/km."""
    c = coefficients(f_ghz, polarisation)
    r = np.asarray(rain_mm_h, dtype=np.float64)
    safe = np.where(np.isfinite(r) & (r > 0), r, 0.0)
    return np.where(safe > 0, c.k * np.power(safe, c.alpha), 0.0)


def path_attenuation(
    rain_mm_h: FloatArray,
    ds_km: FloatArray | float,
    f_ghz: float,
    polarisation: Polarisation = Polarisation.HORIZONTAL,
) -> float:
    """Path attenuation ``A = sum_i k * R_i**alpha * ds_i`` in dB.

    ``rain_mm_h`` holds the rain rate at each path sample and ``ds_km`` the path length
    each sample represents (a scalar for uniform spacing). Missing samples (NaN or
    negative, MRMS's -3 / -1 codes) contribute nothing; mask them upstream if a hop with
    missing radar should be treated differently.
    """
    gamma = specific_attenuation(rain_mm_h, f_ghz, polarisation)
    ds = np.broadcast_to(np.asarray(ds_km, dtype=np.float64), gamma.shape)
    if np.any(ds < 0):
        raise ValueError("ds_km must be non-negative")
    return float(np.sum(gamma * ds))
