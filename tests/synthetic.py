"""Synthetic P7 feature frames and P6 histograms that obey the shared contracts.

Used by the Lane C acceptance tests (kill test, Gate 0, matched controls, placebos).
Every frame returned here passes ``FEATURES.validate`` or ``histogram_contract``.
Values are in P7 units: ``slow_share`` is a fraction, times are ms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl
import yaml

from pipeline.config import ProjectConfig, load_config
from pipeline.contracts import (
    EXCLUSION_KIND_DTYPE,
    FEATURES,
    INTERVAL_FEATURES,
    PAIR_DTYPE,
    PRECIP_TYPE_DTYPE,
    WEATHER_TIER2_COLUMNS,
    Pair,
    histogram_contract,
)
from pipeline.paths import Paths

STORM_DAYS = (date(2024, 7, 10), date(2024, 7, 16), date(2024, 8, 6))
DRY_DAYS = (date(2024, 7, 17), date(2024, 7, 23), date(2024, 8, 13))

FloatArray = np.ndarray


def make_config(
    storm: tuple[date, ...] = STORM_DAYS,
    dry: tuple[date, ...] = DRY_DAYS,
    *,
    extended_storm: tuple[date, ...] = (),
    extended_dry: tuple[date, ...] = (),
    permutations: int | None = None,
    resamples: int | None = None,
) -> ProjectConfig:
    """The real config with test dates (and optionally fewer draws for speed)."""
    cfg = load_config()
    kt = cfg.killtest
    if permutations is not None:
        kt = kt.model_copy(update={"permutations": permutations})
    if resamples is not None:
        kt = kt.model_copy(
            update={"nogo_interval": kt.nogo_interval.model_copy(update={"resamples": resamples})}
        )
    dates = cfg.dates.model_copy(
        update={
            "killtest_storm": storm,
            "killtest_dry": dry,
            "extended_storm": extended_storm,
            "extended_dry": extended_dry,
        }
    )
    return cfg.model_copy(update={"dates": dates, "killtest": kt})


def ar1(rng: np.random.Generator, n: int, sd: float, phi: float = 0.5) -> FloatArray:
    """Stationary AR(1) noise with marginal standard deviation ``sd``."""
    e = rng.normal(0.0, sd * np.sqrt(1 - phi**2), n)
    out = np.empty(n)
    out[0] = rng.normal(0.0, sd)
    for i in range(1, n):
        out[i] = phi * out[i - 1] + e[i]
    return out


def block(n: int, *spans: tuple[int, int]) -> np.ndarray:
    """Boolean grid with ``[start, start+length)`` spans set."""
    out = np.zeros(n, dtype=bool)
    for start, length in spans:
        out[start : start + length] = True
    return out


@dataclass
class PairSpec:
    """Per-pair outcome model for one day (P7 units)."""

    slow_share_base: float = 0.35
    slow_share_sd: float = 0.05
    slow_share_effect: FloatArray | float = 0.0
    t50_base: float = 4.8
    t50_sd: float = 0.05
    t50_effect: FloatArray | float = 0.0


@dataclass
class DaySpec:
    """One synthetic session day."""

    day: date
    l50: FloatArray | None = None
    """L50 km per grid minute (default all zero: a dry day)."""
    spy: PairSpec = field(default_factory=PairSpec)
    nq: PairSpec = field(default_factory=lambda: PairSpec(slow_share_base=0.05, t50_base=0.3))
    excluded: np.ndarray | None = None
    """Boolean grid of excluded minutes."""
    excluded_value: float | None = None
    """If set, slow_share on excluded minutes is overwritten with this (to prove they drop)."""
    realized_vol: FloatArray | None = None
    l50_wide: FloatArray | None = None
    hail: np.ndarray | None = None
    seed: int = 0
    include_nq: bool = True


def make_features(cfg: ProjectConfig, spec: DaySpec) -> pl.DataFrame:
    """A FEATURES frame for ``spec`` (both pairs unless ``include_nq`` is False)."""
    n = cfg.session.analysis_minutes
    rng = np.random.default_rng([spec.seed, spec.day.toordinal()])
    minutes = cfg.session.minutes_utc(spec.day)
    l50 = np.zeros(n) if spec.l50 is None else np.asarray(spec.l50, dtype=float)
    l25 = l50 + 5.0
    l50w = l50 * 1.2 if spec.l50_wide is None else np.asarray(spec.l50_wide, dtype=float)
    l25w = np.maximum(l25 * 1.2, l50w)
    hail = np.zeros(n, dtype=bool) if spec.hail is None else spec.hail
    excluded = np.zeros(n, dtype=bool) if spec.excluded is None else spec.excluded
    rv = np.abs(rng.normal(1e-4, 2e-5, n)) if spec.realized_vol is None else spec.realized_vol
    weather = {
        "Rmax_path": np.where(l50 > 0, 80.0, 2.0),
        "L25": l25,
        "L50": l50,
        "precip_type": np.where(l50 > 0, "convective", "none"),
        "hail_or_brightband": hail,
        "rain_secondary": l25 > cfg.weather.l25_km_threshold,
        "L25_wide": l25w,
        "L50_wide": l50w,
    }
    frames = []
    pairs = [(Pair.ES_SPY, spec.spy)] + ([(Pair.ES_NQ, spec.nq)] if spec.include_nq else [])
    for pair, ps in pairs:
        ss = ps.slow_share_base + ar1(rng, n, ps.slow_share_sd) + ps.slow_share_effect
        t50 = ps.t50_base + ar1(rng, n, ps.t50_sd) + ps.t50_effect
        if spec.excluded_value is not None:
            ss = np.where(excluded, spec.excluded_value, ss)
        vals: dict[str, FloatArray] = {
            "slow_share": ss,
            "slow_share_altbase": ss + 0.02,
            "t05": np.minimum(t50 - 0.5, 3.95 + rng.normal(0, 0.01, n)),
            "t50": t50,
            "t95": t50 + 4.0,
            "peak_loc": 4.05 + rng.normal(0, 0.005, n),
            "peak_height": np.full(n, 100.0),
            "fwhm": np.full(n, 0.15),
            "fast_count": 200.0 * (1 - ss),
            "slow_count": 200.0 * ss,
            "early_mass": rng.normal(0, 1, n),
        }
        cols: dict[str, pl.Series] = {
            "pair": pl.Series([pair.value] * n, dtype=PAIR_DTYPE),
            "minute_utc": minutes,
            "session_date": pl.Series([spec.day] * n, dtype=pl.Date),
            "n": pl.Series(np.full(n, 400), dtype=pl.Int32),
            "fallback": pl.Series(np.zeros(n, dtype=bool)),
        }
        for name in INTERVAL_FEATURES:
            v = vals[name]
            cols[name] = pl.Series(v, dtype=pl.Float64)
            cols[f"{name}_lo"] = pl.Series(v - 0.01, dtype=pl.Float64)
            cols[f"{name}_hi"] = pl.Series(v + 0.01, dtype=pl.Float64)
        cols["realized_vol"] = pl.Series(rv, dtype=pl.Float64)
        cols["excluded"] = pl.Series(excluded)
        cols["exclusion_kind"] = pl.Series(
            ["release" if e else None for e in excluded], dtype=EXCLUSION_KIND_DTYPE
        )
        for name, v in weather.items():
            if name == "precip_type":
                cols[name] = pl.Series(v, dtype=PRECIP_TYPE_DTYPE)
            elif name in ("hail_or_brightband", "rain_secondary"):
                cols[name] = pl.Series(v, dtype=pl.Boolean)
            else:
                cols[name] = pl.Series(v, dtype=pl.Float64)
        for name in WEATHER_TIER2_COLUMNS:
            cols[name] = pl.Series([None] * n, dtype=FEATURES.schema[name])
        frames.append(pl.DataFrame(cols))
    return FEATURES.validate(pl.concat(frames).sort("pair", "minute_utc"))


def write_features(paths: Paths, frame: pl.DataFrame) -> None:
    """Write a features frame to ``data/features/<date>.parquet``."""
    day = frame.get_column("session_date")[0]
    path = paths.features(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(path)


def storm_scenario(
    cfg: ProjectConfig,
    *,
    spy_effect: float = 0.0,
    nq_effect: float = 0.0,
    onset_only_effect: float = 0.0,
    t50_effect: float = 0.0,
    sd: float = 0.05,
    t50_sd: float = 0.05,
    seed: int = 0,
    storm: tuple[date, ...] = STORM_DAYS,
    dry: tuple[date, ...] = DRY_DAYS,
) -> list[DaySpec]:
    """Storm days with two rain episodes (40 and 50 min) and flat dry days.

    ``spy_effect`` / ``nq_effect`` are added to ``slow_share`` on every rain minute;
    ``onset_only_effect`` only on the first ``weak_go.onset_minutes`` of each episode.
    """
    n = cfg.session.analysis_minutes
    onset = cfg.killtest.weak_go.onset_minutes
    specs: list[DaySpec] = []
    for i, day in enumerate(storm):
        a, b = 60 + 10 * i, 200 + 7 * i
        rain = block(n, (a, 40), (b, 50))
        onset_mask = block(n, (a, onset), (b, onset))
        l50 = np.where(rain, 15.0 + 10.0 * np.random.default_rng(i).random(n), 0.0)
        spy = PairSpec(
            slow_share_sd=sd,
            slow_share_effect=spy_effect * rain + onset_only_effect * onset_mask,
            t50_sd=t50_sd,
            t50_effect=t50_effect * rain,
        )
        nq = PairSpec(
            slow_share_base=0.05,
            slow_share_sd=sd,
            slow_share_effect=nq_effect * rain,
            t50_base=0.3,
            t50_sd=t50_sd,
        )
        specs.append(DaySpec(day=day, l50=l50, spy=spy, nq=nq, seed=seed))
    for day in dry:
        specs.append(
            DaySpec(
                day=day,
                spy=PairSpec(slow_share_sd=sd, t50_sd=t50_sd),
                nq=PairSpec(slow_share_base=0.05, slow_share_sd=sd, t50_base=0.3, t50_sd=t50_sd),
                seed=seed,
            )
        )
    return specs


# --- P6 histograms ------------------------------------------------------------------------


def make_histogram(
    cfg: ProjectConfig,
    day: date,
    *,
    pair: Pair = Pair.ES_SPY,
    forward_ms: float = 4.0,
    reverse_ms: float = -4.0,
    forward_rate: float = 30.0,
    reverse_rate: float = 10.0,
    slow_ms: float = 6.5,
    slow_rate: float = 2.0,
    width_ms: float = 0.05,
    background: float = 50.0,
    seed: int = 0,
) -> pl.DataFrame:
    """Replicate-0 P6 histograms with Poisson counts around planted modes."""
    h = cfg.histogram
    rng = np.random.default_rng([seed, day.toordinal()])
    bin_ms = h.bin_us / 1000
    centers = h.lag_min_ms + (np.arange(h.n_bins) + 0.5) * bin_ms

    def bump(mu: float, w: float) -> FloatArray:
        out: FloatArray = np.exp(-0.5 * ((centers - mu) / w) ** 2)
        return out

    rate = (
        background
        + forward_rate * bump(forward_ms, width_ms)
        + reverse_rate * bump(reverse_ms, width_ms)
        + slow_rate * bump(slow_ms, 0.8)
    )
    minutes = cfg.session.minutes_utc(day)
    counts = rng.poisson(rate, size=(len(minutes), h.n_bins)).astype(np.int32)
    df = pl.DataFrame(
        {
            "pair": pl.Series([pair.value] * len(minutes), dtype=PAIR_DTYPE),
            "minute_utc": minutes,
            "replicate": pl.Series(np.zeros(len(minutes)), dtype=pl.Int16),
            "n_triggers": pl.Series(np.full(len(minutes), 400), dtype=pl.Int32),
            "counts": pl.Series(list(counts), dtype=pl.Array(pl.Int32, h.n_bins)),
        }
    )
    return histogram_contract(h.n_bins).validate(df)


def write_histogram(paths: Paths, frame: pl.DataFrame, day: date, pair: Pair) -> None:
    """Write a P6 frame to ``data/hist/<pair>/<date>.parquet``."""
    path = paths.histograms(pair.value, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(path)


def write_config(cfg: ProjectConfig, path: Path) -> Path:
    """Dump ``cfg`` to a YAML file that ``load_config`` accepts."""
    raw = cfg.model_dump(mode="json", by_alias=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path
