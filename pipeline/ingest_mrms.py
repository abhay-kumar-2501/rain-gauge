"""P3 radar ingest (FR-03): MRMS PrecipRate and PrecipFlag for one trading session.

Lists the anonymous bucket ``s3://noaa-mrms-pds`` for every UTC date the session touches,
assigns one file to each 2-minute slot from ``LEAD_MINUTES`` before the open to the close
(regular hours, untrimmed, DST-aware via ``session.tz``), downloads the files to
``data/raw/mrms/<date>/<product>/`` and writes ``manifests/mrms/<date>.csv`` with every
key, its size and SHA-256. Slots with no file in the bucket are written to the manifest
with ``status=missing`` and logged as a warning: nothing is skipped silently.

A re-run skips files already on disk whose hash matches the manifest (``--force``
re-downloads). For a disk-free run, ``python -m pipeline.path_rain --stream`` fetches the
same files into memory, writes the same manifest, and never stores the raw GRIB2.

``--all`` ingests every configured kill-test and extended date.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.mrms import (
    ManifestRow,
    ObjectInfo,
    PlanEntry,
    Product,
    S3Store,
    Store,
    manifest_frame,
    manifest_path,
    plan,
    prefetch,
    read_manifest,
    sha256,
    slots,
    write_manifest,
)
from pipeline.paths import Paths

LEAD_MINUTES = 10
"""Radar fetched before the open so the first session minute always has a held field."""

PRODUCTS: tuple[Product, ...] = (Product.PRECIP_RATE, Product.PRECIP_FLAG)


def configured_dates(cfg: ProjectConfig) -> list[date]:
    """Every kill-test and extended date in the config."""
    d = cfg.dates
    return sorted({*d.killtest_storm, *d.killtest_dry, *d.extended_storm, *d.extended_dry})


def session_plan(
    store: Store, cfg: ProjectConfig, day: date, products: tuple[Product, ...] = PRODUCTS
) -> list[PlanEntry]:
    """Plan every 2-minute slot of the session on ``day`` for ``products``."""
    start, end = cfg.session.bounds_utc(day, trimmed=False)
    slot_starts = slots(start - timedelta(minutes=LEAD_MINUTES), end)
    listing: dict[str, list[ObjectInfo]] = {}
    entries: list[PlanEntry] = []
    for product in products:
        entries += plan(store, product, slot_starts, listing=listing)
    return entries


def raw_file(paths: Paths, day: date, entry: PlanEntry) -> Path:
    """Local path of a planned file: ``data/raw/mrms/<date>/<product>/<file name>``."""
    if entry.key is None:
        raise ValueError("missing entries have no file")
    return paths.raw_mrms_dir(day) / entry.product.value / entry.key.rsplit("/", 1)[-1]


def ingest_day(
    store: Store, cfg: ProjectConfig, paths: Paths, day: date, *, force: bool = False
) -> list[ManifestRow]:
    """Download the session's files to disk and write the manifest; return its rows."""
    entries = session_plan(store, cfg, day)
    known: dict[str, str] = {}
    mpath = manifest_path(paths, day)
    if mpath.exists() and not force:
        for row in read_manifest(mpath).filter(status="ok").iter_rows(named=True):
            known[row["key"]] = row["sha256"]

    rows: list[ManifestRow] = []
    to_fetch: list[PlanEntry] = []
    for e in entries:
        if e.missing:
            rows.append(ManifestRow(e, None))
            continue
        local = raw_file(paths, day, e)
        if e.key in known and local.exists() and sha256(local.read_bytes()) == known[e.key]:
            rows.append(ManifestRow(e, known[e.key]))
        else:
            to_fetch.append(e)
    for e, data, digest in prefetch(store, to_fetch):
        local = raw_file(paths, day, e)
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_suffix(local.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(local)
        rows.append(ManifestRow(e, digest))
    write_manifest(mpath, manifest_frame(rows))
    return rows


def report_missing(ctx: StageContext, day: date, rows: list[ManifestRow]) -> int:
    """Log every missing slot; return how many there were."""
    missing = [r.entry for r in rows if r.entry.missing]
    for e in missing:
        ctx.log.warning("%s: no %s file for slot %s", day, e.product.value, e.slot_utc)
    return len(missing)


def run(ctx: StageContext) -> None:
    """Stage entry point."""
    store = S3Store()
    days = ctx.select_dates(configured_dates(ctx.config))
    if not days:
        ctx.log.warning("no dates configured; nothing to ingest")
    for day in days:
        rows = ingest_day(store, ctx.config, ctx.paths, day, force=ctx.force)
        n_missing = report_missing(ctx, day, rows)
        n_bytes = sum(r.entry.size or 0 for r in rows)
        ctx.log.info(
            "%s: %d files (%.1f MB), %d missing slots -> %s",
            day,
            len(rows) - n_missing,
            n_bytes / 1e6,
            n_missing,
            manifest_path(ctx.paths, day),
        )


if __name__ == "__main__":
    raise SystemExit(run_stage("ingest_mrms", run, description=__doc__))
