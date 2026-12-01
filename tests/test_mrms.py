"""Tests for MRMS keys, slot planning, decoding, masking and the P3 manifest."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from pipeline.config import load_config
from pipeline.ingest_mrms import LEAD_MINUTES, ingest_day, raw_file, session_plan
from pipeline.mrms import (
    MRMS_CONUS_GRID,
    Grid,
    MrmsError,
    Product,
    check_grid,
    decode,
    manifest_path,
    mask_missing,
    parse_key,
    plan,
    read_manifest,
    slots,
)
from pipeline.paths import Paths
from tests.mrms_fakes import TEST_GRID, FakeStore, empty_field, grib_bytes, key_for

RATE, FLAG = Product.PRECIP_RATE, Product.PRECIP_FLAG
DAY = date(2025, 7, 15)  # summer: session 13:30-20:00 UTC


def utc(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def test_parse_key() -> None:
    key = "CONUS/PrecipRate_00.00/20250715/MRMS_PrecipRate_00.00_20250715-180038.grib2.gz"
    assert parse_key(key) == (RATE, utc(2025, 7, 15, 18, 0, 38))
    with pytest.raises(ValueError, match="not an MRMS key"):
        parse_key("CONUS/PrecipRate_00.00/20250715/README.txt")


def test_slots_align_to_two_minutes() -> None:
    got = slots(utc(2025, 7, 15, 13, 21, 30), utc(2025, 7, 15, 13, 30))
    assert got == [utc(2025, 7, 15, 13, m) for m in (20, 22, 24, 26, 28)]
    assert slots(utc(2025, 7, 15, 13, 30), utc(2025, 7, 15, 14, 30), 10)[-1] == utc(
        2025, 7, 15, 14, 20
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        slots(datetime(2025, 7, 15), datetime(2025, 7, 16))


def test_plan_matches_files_and_reports_missing() -> None:
    store = FakeStore()
    t0 = utc(2025, 7, 15, 13, 30)
    for minute, second in [(0, 0), (2, 41), (6, 0)]:  # 13:34 missing; 13:32 file at :41 s
        store.put(key_for(RATE, t0 + timedelta(minutes=minute, seconds=second)), b"x")
    store.put(key_for(FLAG, t0), b"y")  # other product ignored
    entries = plan(store, RATE, slots(t0, t0 + timedelta(minutes=8)))
    assert [e.missing for e in entries] == [False, False, True, False]
    assert entries[1].valid_utc == utc(2025, 7, 15, 13, 32, 41)
    assert entries[2].key is None and entries[2].slot_utc == utc(2025, 7, 15, 13, 34)


def test_plan_spans_utc_midnight() -> None:
    store = FakeStore()
    for t in (utc(2025, 1, 6, 23, 58), utc(2025, 1, 7, 0, 0)):
        store.put(key_for(RATE, t), b"x")
    entries = plan(store, RATE, slots(utc(2025, 1, 6, 23, 58), utc(2025, 1, 7, 0, 2)))
    assert [e.missing for e in entries] == [False, False]


def test_session_plan_is_dst_aware() -> None:
    cfg = load_config()
    summer = session_plan(FakeStore(), cfg, date(2025, 7, 15), (RATE,))
    winter = session_plan(FakeStore(), cfg, date(2025, 1, 15), (RATE,))
    lead = timedelta(minutes=LEAD_MINUTES)
    assert summer[0].slot_utc == utc(2025, 7, 15, 13, 30) - lead
    assert summer[-1].slot_utc == utc(2025, 7, 15, 19, 58)
    assert winter[0].slot_utc == utc(2025, 1, 15, 14, 30) - lead
    assert winter[-1].slot_utc == utc(2025, 1, 15, 20, 58)
    assert len(summer) == len(winter) == (390 + LEAD_MINUTES) // 2
    assert all(e.missing for e in summer)


def test_decode_roundtrip_and_validation() -> None:
    field = empty_field(TEST_GRID)
    field[0, :3] = [-3, -1, 12.5]
    grid, values = decode(grib_bytes(field, RATE), RATE)
    assert grid == TEST_GRID
    np.testing.assert_allclose(values[0, :3], [-3, -1, 12.5], atol=0.01)
    with pytest.raises(MrmsError, match="expected PrecipFlag"):
        decode(grib_bytes(field, RATE), FLAG)
    with pytest.raises(MrmsError, match="corrupt gzip"):
        decode(b"not gzip", RATE)
    with pytest.raises(MrmsError, match="grid changed"):
        check_grid(grid, MRMS_CONUS_GRID)


def test_grid_index_handles_0_360_longitudes() -> None:
    # Cell centres sit at x.xx5 deg: 41.005 N, 87.995 W is row 1399, column 4200.
    j1, i1 = MRMS_CONUS_GRID.index(np.array([-87.995]), np.array([41.005]))
    j2, i2 = MRMS_CONUS_GRID.index(np.array([272.005]), np.array([41.005]))
    assert (j1[0], i1[0]) == (j2[0], i2[0]) == (1399, 4200)
    # Any point within half a cell maps to the same cell.
    j3, i3 = MRMS_CONUS_GRID.index(np.array([-87.9990]), np.array([41.0084]))
    assert (j3[0], i3[0]) == (1399, 4200)
    with pytest.raises(MrmsError, match="outside"):
        MRMS_CONUS_GRID.index(np.array([0.0]), np.array([41.0]))


def test_mask_missing() -> None:
    out = mask_missing(np.array([-3.0, -1.0, 0.0, 60.0]))
    assert np.isnan(out[:2]).all()
    assert out[2:].tolist() == [0.0, 60.0]
    assert np.nanmax(out) == 60.0


TINY = Grid(lat_first=41.0, lon_first=272.0, dlat=0.01, dlon=0.01, nj=2, ni=2)


def _fill_bucket(store: FakeStore, day: date, *, skip: set[datetime]) -> None:
    cfg = load_config()
    blobs = {p: grib_bytes(empty_field(TINY), p, TINY) for p in Product}
    for e in session_plan(store, cfg, day):
        if e.slot_utc not in skip:
            store.put(key_for(e.product, e.slot_utc), blobs[e.product])


def test_ingest_manifest_is_complete(tmp_path: Path) -> None:
    cfg = load_config()
    paths = Paths(root=tmp_path)
    store = FakeStore()
    gap = utc(2025, 7, 15, 15, 0)
    _fill_bucket(store, DAY, skip={gap})
    rows = ingest_day(store, cfg, paths, DAY)
    manifest = read_manifest(manifest_path(paths, DAY))
    # Every planned slot of both products appears exactly once, missing ones included.
    n_slots = (390 + LEAD_MINUTES) // 2
    assert manifest.height == len(rows) == 2 * n_slots
    assert manifest.select("product", "slot_utc").is_duplicated().sum() == 0
    missing = manifest.filter(status="missing")
    assert missing.height == 2
    assert set(missing["slot_utc"].to_list()) == {gap}
    assert missing["key"].is_null().all() and missing["sha256"].is_null().all()
    ok = manifest.filter(status="ok")
    assert ok["sha256"].str.len_chars().unique().to_list() == [64]
    for r in rows:
        if not r.entry.missing:
            assert raw_file(paths, DAY, r.entry).exists()
    # A re-run downloads nothing and leaves the manifest unchanged.
    gets = store.gets
    ingest_day(store, cfg, paths, DAY)
    assert store.gets == gets
    assert read_manifest(manifest_path(paths, DAY)).equals(manifest)


def test_manifest_csv_columns(tmp_path: Path) -> None:
    store = FakeStore()
    _fill_bucket(store, DAY, skip=set())
    ingest_day(store, load_config(), Paths(root=tmp_path), DAY)
    header = pl.read_csv(manifest_path(Paths(root=tmp_path), DAY), n_rows=1).columns
    assert header == ["product", "slot_utc", "key", "valid_utc", "size_bytes", "sha256", "status"]
