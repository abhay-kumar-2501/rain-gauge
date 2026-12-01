"""Placebo suite (FR-16): every placebo is exported, including any that "fail".

Each placebo reruns the kill-test statistic (:func:`pipeline.analysis.effects.analyse_subset`:
effect, circular-shift p, block-bootstrap interval, ES->NQ control) with labels that should
carry no route effect. None of them changes the verdict.

Implemented now:

* **temporal, shifted labels:** the storm-day rain labels moved by each of
  :data:`TEMPORAL_SHIFTS_MIN` minutes (build spec, "Temporal placebos": labels shifted
  +/-60 minutes), not wrapped; minutes shifted out of the session are dropped.
* **temporal, +/-1 day:** the storm-day labels applied to the previous / next weekday
  (compared with the same matched dry day), when P7 features for those days exist.

Interfaces waiting for data:

* **spatial** (rain 150-400 km off the corridor; rain in Texas): Lane B writes WEATHER-
  contract files to ``data/weather_placebo/<name>/<date>.parquet`` for each kill-test storm
  day, with ``L50`` computed on the placebo swath; :func:`spatial_placebo` labels minutes
  with ``L50 > weather.l50_km_threshold`` and runs the statistic. Names in
  :data:`SPATIAL_PLACEBOS`. Missing files are reported as not available.
* **after the close:** needs P7 features outside the session (not produced by Lane A yet);
  reported as not available.

Output: ``results/placebo.json``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from pipeline.analysis.data import DayFrame, DayPair, load_day
from pipeline.analysis.effects import SubsetResult, analyse_subset
from pipeline.analysis.report_io import write_json
from pipeline.analysis.stats import BoolArray, shift_labels
from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.contracts import WEATHER
from pipeline.paths import Paths

TEMPORAL_SHIFTS_MIN: tuple[int, ...] = (-60, 60)
"""Label shifts for the temporal placebo (build spec, "Identification design")."""

SPATIAL_PLACEBOS: tuple[str, ...] = ("offcorridor_150_400km", "texas")
"""Spatial placebo swaths Lane B is expected to provide."""


def _summary(sub: SubsetResult) -> dict[str, Any]:
    out = sub.to_dict()
    for o in out["outcomes"].values():
        lo, hi = o["main"]["interval"]
        o["main_interval_contains_zero"] = (
            None if lo is None or hi is None or lo != lo or hi != hi else bool(lo <= 0 <= hi)
        )
    return out


def label_placebo(
    cfg: ProjectConfig,
    name: str,
    description: str,
    pairs: Sequence[DayPair],
    labels: Sequence[BoolArray],
) -> dict[str, Any]:
    """Run the kill-test statistic with arbitrary placebo labels (one per storm day)."""
    return _summary(analyse_subset(cfg, name, description, pairs, labels, key=f"placebo:{name}"))


def temporal_shift_placebos(
    cfg: ProjectConfig, pairs: Sequence[DayPair], rain: Sequence[BoolArray]
) -> dict[str, Any]:
    """Rain labels shifted by each of :data:`TEMPORAL_SHIFTS_MIN` minutes."""
    out = {}
    for shift in TEMPORAL_SHIFTS_MIN:
        labels = [shift_labels(r, shift) for r in rain]
        out[f"shift_{shift:+d}min"] = label_placebo(
            cfg, f"temporal_shift_{shift:+d}", f"rain labels shifted {shift:+d} min", pairs, labels
        )
    return out


def _weekday(day: date, step: int) -> date:
    d = day + timedelta(days=step)
    while d.weekday() >= 5:
        d += timedelta(days=step)
    return d


def adjacent_day_placebos(
    cfg: ProjectConfig, paths: Paths, pairs: Sequence[DayPair], rain: Sequence[BoolArray]
) -> dict[str, Any]:
    """Storm-day labels on the previous / next weekday (needs their P7 features)."""
    out: dict[str, Any] = {}
    for step, name in ((-1, "previous_weekday"), (1, "next_weekday")):
        days = [_weekday(p.storm.day, step) for p in pairs]
        missing = [d.isoformat() for d in days if not paths.features(d).exists()]
        if missing:
            out[name] = {"status": "not available", "reason": f"no P7 features for {missing}"}
            continue
        placebo_pairs = [
            DayPair(storm=load_day(cfg, paths, d), dry=p.dry)
            for d, p in zip(days, pairs, strict=True)
        ]
        out[name] = label_placebo(
            cfg, f"temporal_{name}", f"storm-day labels on the {name}", placebo_pairs, rain
        ) | {"days": [d.isoformat() for d in days]}
    return out


def placebo_weather_path(paths: Paths, name: str, day: date) -> Path:
    """Where Lane B writes a spatial placebo's WEATHER-contract labels."""
    return paths.data_dir / "weather_placebo" / name / f"{day.isoformat()}.parquet"


def placebo_labels(cfg: ProjectConfig, frame: DayFrame, weather: pl.DataFrame) -> BoolArray:
    """``L50 > threshold`` from a WEATHER frame on ``frame``'s session grid."""
    w = WEATHER.validate(weather)
    start, _ = cfg.session.bounds_utc(frame.day)
    start_ns = int(start.timestamp()) * 1_000_000_000
    idx = (np.asarray(w.get_column("minute_utc").dt.epoch("ns").to_numpy()) - start_ns) // (
        60 * 1_000_000_000
    )
    l50 = np.asarray(w.get_column("L50").to_numpy(), dtype=float)
    out = np.zeros(frame.n, dtype=bool)
    ok = (idx >= 0) & (idx < frame.n)
    out[idx[ok]] = l50[ok] > cfg.weather.l50_km_threshold
    return out


def spatial_placebo(
    cfg: ProjectConfig, paths: Paths, name: str, pairs: Sequence[DayPair]
) -> dict[str, Any]:
    """Run one spatial placebo if Lane B's label files exist for every storm day."""
    files = [placebo_weather_path(paths, name, p.storm.day) for p in pairs]
    missing = [f.as_posix() for f in files if not f.exists()]
    if missing:
        return {"status": "not available", "reason": f"label files missing: {missing}"}
    labels = [
        placebo_labels(cfg, p.storm, pl.read_parquet(f)) for p, f in zip(pairs, files, strict=True)
    ]
    return label_placebo(cfg, f"spatial_{name}", f"rain on the {name} swath", pairs, labels)


def run_placebos(cfg: ProjectConfig, paths: Paths) -> dict[str, Any]:
    """Compute and write ``results/placebo.json``."""
    storm, dry = cfg.dates.killtest_storm, cfg.dates.killtest_dry
    pairs = [
        DayPair(storm=load_day(cfg, paths, s), dry=load_day(cfg, paths, d))
        for s, d in zip(storm, dry, strict=False)
    ]
    if not pairs:
        raise ValueError("placebos need the kill-test storm/dry days")
    rain = [p.storm.label_above("L50", cfg.weather.l50_km_threshold) for p in pairs]
    doc = {
        "title": "Placebo suite (FR-16); none of these change the verdict",
        "storm_days": [p.storm.day for p in pairs],
        "dry_days": [p.dry.day for p in pairs],
        "temporal_shift": temporal_shift_placebos(cfg, pairs, rain),
        "temporal_adjacent_day": adjacent_day_placebos(cfg, paths, pairs, rain),
        "spatial": {name: spatial_placebo(cfg, paths, name, pairs) for name in SPATIAL_PLACEBOS},
        "after_close": {
            "status": "not available",
            "reason": "P7 features cover the regular session only",
        },
    }
    write_json(paths.results_dir / "placebo.json", doc)
    return doc


def run(ctx: StageContext) -> None:
    """Stage entry point (whole sample: use --all)."""
    if not ctx.all_dates:
        raise ValueError("placebos use the configured kill-test sample; use --all")
    run_placebos(ctx.config, ctx.paths)
    ctx.log.info("wrote %s", ctx.paths.results_dir / "placebo.json")


if __name__ == "__main__":
    raise SystemExit(run_stage("analysis.placebo", run, description=__doc__))
