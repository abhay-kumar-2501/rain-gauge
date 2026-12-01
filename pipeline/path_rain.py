"""P5 path rain (FR-08, tier 1): per-minute rain labels on the Aurora -> Carteret corridor.

Each radar field (PrecipRate + PrecipFlag, one per 2-minute slot) is sampled by nearest
MRMS cell at the corridor samples of :mod:`pipeline.geometry`: ``n_stations`` stations
about 1 km apart along the great circle, on parallel offset lines every 1 km from -25 to
+25 km. Negative radar values (-3 no coverage, -1 missing) are masked before any maximum
or threshold. Then, for one field:

* ``Rmax_path``: maximum rain rate (mm/h) over all samples within +-``buffer_km`` (10 km).
* ``L25`` / ``L50``: path length (km) with rain **above** 25 / 50 mm/h, as the worst
  parallel line within +-``buffer_km``::

      L_T = max over |o| <= buffer_km of  sum_i ds * [R(s_i, o) > T]

  i.e. the longest stretch of heavy rain that some route parallel to the great circle, no
  farther than the buffer, would cross. Taking the max over whole lines (not over each
  cross-section separately) keeps ``L`` a property of one plausible route.
* ``L25_wide`` / ``L50_wide``: the same with +-``sensitivity_buffer_km`` (25 km), the
  pre-registered geometry-sensitivity labels (PRECOMMIT.md item f).
* ``precip_type``: the most frequent PrecipFlag class within +-``buffer_km`` among the
  samples with rain above 25 mm/h, or, if there are none, among all precipitating samples
  (flag > 0); ``none`` if no sample precipitates, ``no_coverage`` if no sample has
  coverage. Ties go to the more severe class (order of :data:`SEVERITY`). Restricting to
  heavy rain first makes the type describe the rain that drives the labels, not the
  light rain that covers most of a 1,181 km path on a wet day.
* ``hail_or_brightband``: true when the minute's binary rain labels **depend on** samples
  where radar overestimates rain: ``L50 > weather.l50_km_threshold`` or
  ``L25 > weather.l25_km_threshold`` holds, but no longer holds once samples flagged hail
  (7) or cool stratiform (10) are treated as dry. PrecipFlag has no bright-band class;
  "cool stratiform" (stratiform rain under a low melting layer) is used as the bright-band
  **proxy**. Results "with and without" these minutes (PRD) then drop exactly the minutes
  whose rain label hail or bright band could have created. (A simpler "any hail sample
  above 25 mm/h" rule flagged every rain minute of the 2025 storm days, because small
  hail cores sit inside nearly every convective line along a 1,181 km path.)
* ``rain_secondary``: ``L25`` > ``weather.l25_km_threshold`` (10 km).

Minutes: one row per regular-session minute (09:30-16:00 ET, untrimmed; P7 trims). Minute
``m`` takes the most recent field valid at or before ``m`` (2-minute radar held to the
next update, no interpolation). If that field is older than ``MAX_HOLD_MINUTES`` the stage
fails and names the missing slots: a gap is never filled silently. Tier-2 columns stay
null. Output: ``data/weather/<date>.parquet`` validated against ``contracts.WEATHER``.

Inputs come from P3 (``data/raw/mrms`` + manifest) or, with ``--stream``, straight from
the bucket into memory (same manifest, nothing raw written to disk).
"""

from __future__ import annotations

import argparse
import bisect
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
import numpy.typing as npt
import polars as pl

from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.contracts import UTC_NS, WEATHER, WEATHER_TIER2_COLUMNS, PrecipType
from pipeline.geometry import Corridor
from pipeline.ingest_mrms import configured_dates, raw_file, session_plan
from pipeline.mrms import (
    FLAG_CLASSES,
    FLAG_COOL_STRATIFORM,
    FLAG_HAIL,
    MRMS_CONUS_GRID,
    Grid,
    ManifestRow,
    MrmsError,
    PlanEntry,
    Product,
    S3Store,
    Store,
    check_grid,
    decode,
    manifest_frame,
    manifest_path,
    mask_missing,
    prefetch,
    read_manifest,
    sha256,
    write_manifest,
)
from pipeline.paths import Paths

RATE_25 = 25.0
RATE_50 = 50.0
"""mm/h thresholds that define ``L25`` and ``L50`` (part of the label names)."""

MAX_HOLD_MINUTES = 10
"""Longest a field may be held before the minute counts as missing radar (5 updates)."""

SEVERITY: tuple[PrecipType, ...] = (
    PrecipType.HAIL,
    PrecipType.CONVECTIVE,
    PrecipType.TROPICAL_CONVECTIVE,
    PrecipType.TROPICAL_STRATIFORM,
    PrecipType.COOL_STRATIFORM,
    PrecipType.WARM_STRATIFORM,
    PrecipType.SNOW,
)
"""Tie-break order for ``precip_type`` (most severe first)."""

FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True)
class CorridorSampler:
    """Precomputed grid indices of every corridor sample."""

    corridor: Corridor
    grid: Grid
    rows: npt.NDArray[np.intp]
    cols: npt.NDArray[np.intp]

    @classmethod
    def build(cls, corridor: Corridor, grid: Grid = MRMS_CONUS_GRID) -> CorridorSampler:
        """Index the corridor samples on ``grid`` (nearest cell)."""
        lon, lat = corridor.sample_lonlat
        rows, cols = grid.index(lon, lat)
        return cls(corridor, grid, rows, cols)

    def sample(self, field: npt.NDArray[np.floating]) -> FloatArray:
        """Values at the samples, shape ``(n_offsets, n_stations)``, negatives masked."""
        if field.shape != (self.grid.nj, self.grid.ni):
            raise MrmsError(f"field shape {field.shape} does not match the grid")
        return mask_missing(field[self.rows, self.cols])

    def sample_flags(self, field: npt.NDArray[np.floating]) -> npt.NDArray[np.int16]:
        """PrecipFlag codes at the samples (raw, -1/-3 kept), shape like :meth:`sample`."""
        if field.shape != (self.grid.nj, self.grid.ni):
            raise MrmsError(f"field shape {field.shape} does not match the grid")
        return np.rint(field[self.rows, self.cols]).astype(np.int16)


@dataclass(frozen=True)
class FieldLabels:
    """Labels for one radar field (one 2-minute slot)."""

    valid_utc: datetime
    Rmax_path: float
    L25: float
    L50: float
    L25_wide: float
    L50_wide: float
    Rmax_wide: float
    coverage: float
    """Share of +-buffer samples with valid (non-negative) rain rate."""
    precip_type: PrecipType | None
    hail_or_brightband: bool | None


def path_length(
    rate: FloatArray, line_mask: npt.NDArray[np.bool_], ds_km: float, thr: float
) -> float:
    """``max over selected lines of sum ds * [R > thr]`` (NaN counts as no rain)."""
    above = np.nan_to_num(rate[line_mask], nan=-1.0) > thr
    return float(np.max(above.sum(axis=1)) * ds_km) if above.size else 0.0


def dominant_type(flags: npt.NDArray[np.int16]) -> PrecipType:
    """Most frequent precipitating PrecipFlag class (ties: most severe)."""
    valid = flags[flags >= 0]
    if valid.size == 0:
        return PrecipType.NO_COVERAGE
    wet = valid[valid > 0]
    if wet.size == 0:
        return PrecipType.NONE
    codes, counts = np.unique(wet, return_counts=True)
    best: tuple[int, int] | None = None
    winner = PrecipType.NONE
    for code, count in zip(codes.tolist(), counts.tolist(), strict=True):
        cls = FLAG_CLASSES.get(int(code))
        if cls is None or cls not in SEVERITY:
            continue  # unused codes are ignored
        rank = (count, -SEVERITY.index(cls))
        if best is None or rank > best:
            best, winner = rank, cls
    return winner


def field_labels(
    valid_utc: datetime,
    rate: FloatArray,
    flags: npt.NDArray[np.int16] | None,
    corridor: Corridor,
    *,
    l50_km: float | None = None,
    l25_km: float | None = None,
) -> FieldLabels:
    """Labels for one sampled field (``rate``/``flags`` from :class:`CorridorSampler`).

    ``l50_km`` / ``l25_km`` (``weather.l50_km_threshold`` / ``l25_km_threshold``) are
    needed only with ``flags``, for ``hail_or_brightband``. Without ``flags`` (the coarse
    storm scan) ``precip_type`` and ``hail_or_brightband`` are None.
    """
    near = corridor.offset_mask(corridor.buffer_km)
    wide = corridor.offset_mask(corridor.sensitivity_buffer_km)
    ds = corridor.ds_km
    rate_near = rate[near]
    n_valid = int(np.isfinite(rate_near).sum())
    if n_valid == 0:
        raise MrmsError(f"{valid_utc}: no valid radar on the corridor")
    precip_type: PrecipType | None = None
    hail_bb: bool | None = None
    l25 = path_length(rate, near, ds, RATE_25)
    l50 = path_length(rate, near, ds, RATE_50)
    if flags is not None:
        if l50_km is None or l25_km is None:
            raise ValueError("hail_or_brightband needs l50_km and l25_km")
        flags_near = flags[near]
        heavy = np.nan_to_num(rate_near, nan=-1.0) > RATE_25
        precip_type = dominant_type(flags_near[heavy] if heavy.any() else flags_near)
        suspect = np.isin(flags, (FLAG_HAIL, FLAG_COOL_STRATIFORM))
        clean = np.where(suspect, 0.0, rate)
        hail_bb = bool(
            (l50 > l50_km and path_length(clean, near, ds, RATE_50) <= l50_km)
            or (l25 > l25_km and path_length(clean, near, ds, RATE_25) <= l25_km)
        )
    return FieldLabels(
        valid_utc=valid_utc,
        Rmax_path=float(np.nanmax(rate_near)),
        L25=l25,
        L50=l50,
        L25_wide=path_length(rate, wide, ds, RATE_25),
        L50_wide=path_length(rate, wide, ds, RATE_50),
        Rmax_wide=float(np.nanmax(rate[wide])),
        coverage=n_valid / rate_near.size,
        precip_type=precip_type,
        hail_or_brightband=hail_bb,
    )


def hold_to_minutes(
    fields: Sequence[FieldLabels],
    minutes: Sequence[datetime],
    *,
    max_hold_minutes: int = MAX_HOLD_MINUTES,
) -> list[FieldLabels]:
    """For each minute, the latest field valid at or before it (no interpolation).

    Raises :class:`MrmsError` listing the minutes whose latest field is older than
    ``max_hold_minutes`` (or that have none).
    """
    ordered = sorted(fields, key=lambda f: f.valid_utc)
    times = [f.valid_utc for f in ordered]
    out: list[FieldLabels] = []
    stale: list[datetime] = []
    limit = timedelta(minutes=max_hold_minutes)
    for m in minutes:
        i = bisect.bisect_right(times, m) - 1
        if i < 0 or m - times[i] > limit:
            stale.append(m)
            continue
        out.append(ordered[i])
    if stale:
        raise MrmsError(
            f"{len(stale)} minutes without radar newer than {max_hold_minutes} min, "
            f"first {stale[0]:%Y-%m-%d %H:%M}Z, last {stale[-1]:%H:%M}Z"
        )
    return out


def weather_frame(
    minutes: Sequence[datetime], held: Sequence[FieldLabels], cfg: ProjectConfig
) -> pl.DataFrame:
    """Build and validate the ``WEATHER`` table from held per-minute labels."""
    if any(h.precip_type is None or h.hail_or_brightband is None for h in held):
        raise ValueError("P5 needs PrecipFlag for every field")
    df = pl.DataFrame(
        {
            "minute_utc": pl.Series(list(minutes), dtype=UTC_NS),
            "Rmax_path": [h.Rmax_path for h in held],
            "L25": [h.L25 for h in held],
            "L50": [h.L50 for h in held],
            "precip_type": pl.Series([str(h.precip_type) for h in held]).cast(
                WEATHER.schema["precip_type"]
            ),
            "hail_or_brightband": [h.hail_or_brightband for h in held],
            "L25_wide": [h.L25_wide for h in held],
            "L50_wide": [h.L50_wide for h in held],
        }
    ).with_columns(
        rain_secondary=pl.col("L25") > cfg.weather.l25_km_threshold,
        **{c: pl.lit(None, dtype=WEATHER.schema[c]) for c in WEATHER_TIER2_COLUMNS},
    )
    return WEATHER.validate(df)


def session_minutes(cfg: ProjectConfig, day: date) -> list[datetime]:
    """Untrimmed regular-session minute starts on ``day`` (UTC)."""
    return [
        t.replace(tzinfo=UTC) if t.tzinfo is None else t
        for t in cfg.session.minutes_utc(day, trimmed=False).to_list()
    ]


# --- field sources ------------------------------------------------------------------------


@dataclass(frozen=True)
class SlotPair:
    """Rate and flag bytes for one slot."""

    slot_utc: datetime
    valid_utc: datetime
    rate: bytes
    flag: bytes


def _pair_entries(entries: Iterable[PlanEntry]) -> dict[datetime, dict[Product, PlanEntry]]:
    by_slot: dict[datetime, dict[Product, PlanEntry]] = {}
    for e in entries:
        by_slot.setdefault(e.slot_utc, {})[e.product] = e
    return by_slot


def stream_pairs(
    store: Store, entries: list[PlanEntry], manifest: list[ManifestRow]
) -> Iterator[SlotPair]:
    """Fetch rate+flag pairs into memory in slot order, appending manifest rows."""
    by_slot = _pair_entries(entries)
    present = [e for e in entries if not e.missing]
    pending: dict[tuple[datetime, Product], tuple[PlanEntry, bytes]] = {}
    for e in entries:
        if e.missing:
            manifest.append(ManifestRow(e, None))
    for e, data, digest in prefetch(store, sorted(present, key=lambda x: (x.slot_utc, x.product))):
        manifest.append(ManifestRow(e, digest))
        pending[(e.slot_utc, e.product)] = (e, data)
        pair = by_slot[e.slot_utc]
        keys = [(e.slot_utc, p) for p in (Product.PRECIP_RATE, Product.PRECIP_FLAG)]
        if all(k in pending for k in keys) and len(pair) == 2:
            rate_e, rate_b = pending.pop(keys[0])
            _, flag_b = pending.pop(keys[1])
            assert rate_e.valid_utc is not None
            yield SlotPair(e.slot_utc, rate_e.valid_utc, rate_b, flag_b)
    # Slots with only one product present cannot be labelled; they act as missing slots.


def local_pairs(paths: Paths, day: date) -> tuple[Iterator[SlotPair], list[ManifestRow]]:
    """Read P3's raw files for ``day``, verifying each against the manifest."""
    mpath = manifest_path(paths, day)
    if not mpath.exists():
        raise MrmsError(f"no MRMS manifest for {day}; run pipeline.ingest_mrms first")
    df = read_manifest(mpath)
    entries = [
        PlanEntry(
            Product(r["product"]),
            r["slot_utc"],
            r["key"],
            r["valid_utc"],
            r["size_bytes"],
        )
        for r in df.iter_rows(named=True)
    ]
    hashes = {r["key"]: r["sha256"] for r in df.iter_rows(named=True) if r["key"]}
    rows = [ManifestRow(e, hashes.get(e.key) if e.key else None) for e in entries]

    def gen() -> Iterator[SlotPair]:
        for slot, pair in sorted(_pair_entries(entries).items()):
            rate_e, flag_e = pair.get(Product.PRECIP_RATE), pair.get(Product.PRECIP_FLAG)
            if rate_e is None or flag_e is None or rate_e.missing or flag_e.missing:
                continue
            blobs = []
            for e in (rate_e, flag_e):
                data = raw_file(paths, day, e).read_bytes()
                if sha256(data) != hashes[e.key]:
                    raise MrmsError(f"{e.key}: hash differs from the manifest")
                blobs.append(data)
            assert rate_e.valid_utc is not None
            yield SlotPair(slot, rate_e.valid_utc, blobs[0], blobs[1])

    return gen(), rows


def label_pairs(
    pairs: Iterable[SlotPair], sampler: CorridorSampler, cfg: ProjectConfig
) -> list[FieldLabels]:
    """Decode, sample and label every slot pair."""
    out: list[FieldLabels] = []
    for p in pairs:
        grid_r, rate = decode(p.rate, Product.PRECIP_RATE)
        grid_f, flag = decode(p.flag, Product.PRECIP_FLAG)
        check_grid(grid_r, sampler.grid)
        check_grid(grid_f, sampler.grid)
        out.append(
            field_labels(
                p.valid_utc,
                sampler.sample(rate),
                sampler.sample_flags(flag),
                sampler.corridor,
                l50_km=cfg.weather.l50_km_threshold,
                l25_km=cfg.weather.l25_km_threshold,
            )
        )
    return out


def compute_day(
    cfg: ProjectConfig,
    paths: Paths,
    day: date,
    *,
    store: Store | None = None,
    sampler: CorridorSampler | None = None,
) -> tuple[pl.DataFrame, list[ManifestRow]]:
    """Per-minute weather for ``day``: streamed from ``store`` if given, else from P3 files.

    In streaming mode the manifest is (re)written here; in local mode P3 wrote it.
    """
    sampler = sampler or CorridorSampler.build(Corridor.from_config(cfg.corridor))
    if store is not None:
        entries = session_plan(store, cfg, day)
        manifest: list[ManifestRow] = []
        fields = label_pairs(stream_pairs(store, entries, manifest), sampler, cfg)
        write_manifest(manifest_path(paths, day), manifest_frame(manifest))
    else:
        pairs, manifest = local_pairs(paths, day)
        fields = label_pairs(pairs, sampler, cfg)
    minutes = session_minutes(cfg, day)
    held = hold_to_minutes(fields, minutes)
    return weather_frame(minutes, held, cfg), manifest


def write_weather(paths: Paths, day: date, df: pl.DataFrame) -> None:
    """Write ``data/weather/<date>.parquet`` atomically."""
    out = paths.weather(day)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.part")
    WEATHER.validate(df).write_parquet(tmp)
    tmp.replace(out)


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--stream",
        action="store_true",
        help="fetch radar from the bucket into memory instead of reading P3's files",
    )


def run(ctx: StageContext) -> None:
    """Stage entry point."""
    store: Store | None = S3Store() if ctx.args.stream else None
    sampler = CorridorSampler.build(Corridor.from_config(ctx.config.corridor))
    for day in ctx.select_dates(configured_dates(ctx.config)):
        out = ctx.paths.weather(day)
        if out.exists() and not ctx.force:
            ctx.log.info("%s: %s exists, skipping (use --force)", day, out)
            continue
        df, manifest = compute_day(ctx.config, ctx.paths, day, store=store, sampler=sampler)
        n_missing = sum(r.entry.missing for r in manifest)
        if n_missing:
            ctx.log.warning("%s: %d radar slots missing (held over, see manifest)", day, n_missing)
        write_weather(ctx.paths, day, df)
        ctx.log.info(
            "%s: %d minutes, L50>%g km in %d, peak L50 %.1f km, peak Rmax %.1f mm/h -> %s",
            day,
            df.height,
            ctx.config.weather.l50_km_threshold,
            df.filter(pl.col("L50") > ctx.config.weather.l50_km_threshold).height,
            df["L50"].max(),
            df["Rmax_path"].max(),
            out,
        )


if __name__ == "__main__":
    raise SystemExit(run_stage("path_rain", run, description=__doc__, add_arguments=_add_arguments))
