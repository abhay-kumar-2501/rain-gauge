"""Tests for P5 path rain: the FR-04 known-storm fixture, masking, holding and the table."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from pipeline.config import load_config
from pipeline.contracts import WEATHER, WEATHER_TIER2_COLUMNS, PrecipType
from pipeline.geometry import Corridor
from pipeline.ingest_mrms import ingest_day, session_plan
from pipeline.mrms import MrmsError, Product
from pipeline.path_rain import (
    MAX_HOLD_MINUTES,
    CorridorSampler,
    FieldLabels,
    compute_day,
    dominant_type,
    field_labels,
    hold_to_minutes,
    session_minutes,
)
from pipeline.paths import Paths
from tests.mrms_fakes import (
    TEST_GRID,
    FakeStore,
    add_cell,
    empty_field,
    grib_bytes,
    key_for,
    point_at,
)

T0 = datetime(2025, 7, 15, 18, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def corridor() -> Corridor:
    return Corridor.from_config(load_config().corridor)


@pytest.fixture(scope="module")
def sampler(corridor: Corridor) -> CorridorSampler:
    return CorridorSampler.build(corridor, TEST_GRID)


def labels(
    sampler: CorridorSampler, rate: np.ndarray, flag: np.ndarray | None = None
) -> FieldLabels:
    flags = sampler.sample_flags(flag) if flag is not None else None
    return field_labels(T0, sampler.sample(rate), flags, sampler.corridor, l50_km=10, l25_km=10)


# --- FR-04 known-storm fixture --------------------------------------------------------------


def test_cell_on_route_gives_path_rain(sampler: CorridorSampler, corridor: Corridor) -> None:
    rate = empty_field()
    lon, lat = point_at(corridor, 600, 0)
    add_cell(rate, lon, lat, radius_km=8, rate=60)
    lab = labels(sampler, rate)
    assert lab.Rmax_path == pytest.approx(60)
    # The centre line crosses the full 16 km diameter.
    assert pytest.approx(16, abs=1.5) == lab.L50
    assert lab.L25 == lab.L50
    assert lab.L50_wide == pytest.approx(lab.L50, abs=1e-9)


def test_cell_30_km_off_route_gives_zero(sampler: CorridorSampler, corridor: Corridor) -> None:
    rate = empty_field()
    lon, lat = point_at(corridor, 600, 30)
    assert corridor.cross_track_km(lon, lat) == pytest.approx(30, abs=0.1)
    add_cell(rate, lon, lat, radius_km=8, rate=60)
    lab = labels(sampler, rate)
    assert lab.Rmax_path == 0
    assert lab.L25 == lab.L50 == 0
    # The +-25 km sensitivity swath reaches the cell's edge (22 km from the path).
    assert lab.L50_wide > 0
    assert lab.Rmax_wide == pytest.approx(60)


def test_line_max_is_not_cross_section_max(sampler: CorridorSampler, corridor: Corridor) -> None:
    # Two 6 km stretches of heavy rain on opposite sides of the path, at different places
    # along it: a single parallel route crosses at most one of them.
    rate = empty_field()
    for along, side in ((300, 8), (700, -8)):
        for s in range(along, along + 6):
            lon, lat = point_at(corridor, s + 0.5, side)
            add_cell(rate, lon, lat, radius_km=0.6, rate=70)
    lab = labels(sampler, rate)
    assert pytest.approx(6, abs=1.5) == lab.L50
    assert lab.L50 < 9  # a per-cross-section max would give ~12 km


def test_thresholds_are_strictly_above(sampler: CorridorSampler, corridor: Corridor) -> None:
    rate = empty_field()
    lon, lat = point_at(corridor, 500, 0)
    add_cell(rate, lon, lat, radius_km=5, rate=50)  # exactly 50 mm/h: not "above 50"
    lab = labels(sampler, rate)
    assert lab.L50 == 0
    assert lab.L25 > 0


# --- missing values -----------------------------------------------------------------------


def test_missing_values_are_masked_before_max(sampler: CorridorSampler, corridor: Corridor) -> None:
    rate = empty_field(value=-3)  # no coverage everywhere...
    lon, lat = point_at(corridor, 200, 0)
    add_cell(rate, lon, lat, radius_km=3, rate=30)  # ...except one rain cell
    lon, lat = point_at(corridor, 900, 0)
    add_cell(rate, lon, lat, radius_km=3, rate=-1)  # explicit missing code
    lab = labels(sampler, rate)
    assert lab.Rmax_path == pytest.approx(30)
    assert lab.L25 > 0 and lab.L50 == 0
    assert 0 < lab.coverage < 0.05


def test_all_missing_raises(sampler: CorridorSampler) -> None:
    with pytest.raises(MrmsError, match="no valid radar"):
        labels(sampler, empty_field(value=-3))


# --- PrecipFlag ---------------------------------------------------------------------------


def test_dominant_type() -> None:
    f = np.array
    assert dominant_type(f([-3, -3], dtype=np.int16)) is PrecipType.NO_COVERAGE
    assert dominant_type(f([0, 0, -3], dtype=np.int16)) is PrecipType.NONE
    assert dominant_type(f([0, 1, 1, 6], dtype=np.int16)) is PrecipType.WARM_STRATIFORM
    assert dominant_type(f([1, 6], dtype=np.int16)) is PrecipType.CONVECTIVE  # tie -> severe
    assert dominant_type(f([7, 6, 6], dtype=np.int16)) is PrecipType.CONVECTIVE


def test_precip_type_describes_the_heavy_rain(sampler: CorridorSampler, corridor: Corridor) -> None:
    rate, flag = empty_field(), empty_field()
    for along in range(100, 1100, 20):  # widespread light warm-stratiform rain
        lon, lat = point_at(corridor, along, 0)
        add_cell(rate, lon, lat, radius_km=6, rate=5)
        add_cell(flag, lon, lat, radius_km=6, rate=1)
    lon, lat = point_at(corridor, 610, 0)
    add_cell(rate, lon, lat, radius_km=3, rate=80)
    add_cell(flag, lon, lat, radius_km=3, rate=6)
    assert labels(sampler, rate, flag).precip_type is PrecipType.CONVECTIVE
    no_heavy = np.where(rate > 25, 5, rate).astype(np.float32)
    assert labels(sampler, no_heavy, flag).precip_type is PrecipType.WARM_STRATIFORM


def test_hail_flag_marks_labels_that_depend_on_hail(
    sampler: CorridorSampler, corridor: Corridor
) -> None:
    lon, lat = point_at(corridor, 400, 0)
    rate = add_cell(empty_field(), lon, lat, radius_km=8, rate=80)  # L50 ~ 16 km
    # A small hail core inside a convective cell: the label survives without it.
    flag = add_cell(empty_field(), lon, lat, radius_km=8, rate=6)
    add_cell(flag, lon, lat, radius_km=1.5, rate=7)
    lab = labels(sampler, rate, flag)
    assert lab.L50 > 10 and lab.hail_or_brightband is False
    # The whole cell flagged hail: without it there is no rain minute.
    flag = add_cell(empty_field(), lon, lat, radius_km=8, rate=7)
    assert labels(sampler, rate, flag).hail_or_brightband is True
    # Cool stratiform (bright-band proxy) counts the same way.
    flag = add_cell(empty_field(), lon, lat, radius_km=8, rate=10)
    assert labels(sampler, rate, flag).hail_or_brightband is True
    # Hail on light rain creates no label, so nothing is flagged.
    light = add_cell(empty_field(), lon, lat, radius_km=8, rate=20)
    assert labels(sampler, light, flag).hail_or_brightband is False


def test_flags_need_thresholds(sampler: CorridorSampler) -> None:
    rate, flag = empty_field(), empty_field()
    with pytest.raises(ValueError, match="l50_km"):
        field_labels(T0, sampler.sample(rate), sampler.sample_flags(flag), sampler.corridor)


# --- holding the 2-minute field -----------------------------------------------------------


def _field(t: datetime, l50: float) -> FieldLabels:
    return FieldLabels(t, l50, l50, l50, l50, l50, l50, 1.0, PrecipType.NONE, False)


def test_two_minute_hold_without_interpolation() -> None:
    t = [T0 + timedelta(minutes=m) for m in (0, 2, 6)]  # the 18:04 field is missing
    fields = [_field(t[0], 0.0), _field(t[1], 20.0), _field(t[2], 40.0)]
    minutes = [T0 + timedelta(minutes=m) for m in range(8)]
    held = hold_to_minutes(fields, minutes)
    assert [h.L50 for h in held] == [0, 0, 20, 20, 20, 20, 40, 40]


def test_hold_refuses_stale_radar() -> None:
    fields = [_field(T0, 0.0)]
    ok = [T0 + timedelta(minutes=MAX_HOLD_MINUTES)]
    assert len(hold_to_minutes(fields, ok)) == 1
    with pytest.raises(MrmsError, match="without radar"):
        hold_to_minutes(fields, [T0 + timedelta(minutes=MAX_HOLD_MINUTES + 1)])
    with pytest.raises(MrmsError, match="without radar"):
        hold_to_minutes(fields, [T0 - timedelta(minutes=1)])


# --- session minutes (UTC vs ET) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "first_utc_hour"),
    [
        (date(2025, 7, 15), 13),  # EDT
        (date(2025, 1, 15), 14),  # EST
        (date(2025, 3, 7), 14),  # Friday before the March switch
        (date(2025, 3, 10), 13),  # Monday after it
        (date(2025, 10, 31), 13),  # Friday before the November switch
        (date(2025, 11, 3), 14),  # Monday after it
    ],
)
def test_session_minutes_follow_dst(day: date, first_utc_hour: int) -> None:
    minutes = session_minutes(load_config(), day)
    assert len(minutes) == 390
    assert minutes[0] == datetime(day.year, day.month, day.day, first_utc_hour, 30, tzinfo=UTC)
    assert minutes[-1] - minutes[0] == timedelta(minutes=389)


# --- end to end: synthetic bucket -> P3 -> P5 ---------------------------------------------


def _bucket(corridor: Corridor, day: date, skip: set[datetime]) -> FakeStore:
    cfg = load_config()
    store = FakeStore()
    start, _ = cfg.session.bounds_utc(day, trimmed=False)
    storm_from, storm_to = start + timedelta(minutes=60), start + timedelta(minutes=100)
    lon, lat = point_at(corridor, 500, 2)
    wet_rate = add_cell(empty_field(), lon, lat, radius_km=9, rate=75)
    wet_flag = add_cell(empty_field(), lon, lat, radius_km=9, rate=6)
    blobs = {
        (True, Product.PRECIP_RATE): grib_bytes(wet_rate, Product.PRECIP_RATE),
        (True, Product.PRECIP_FLAG): grib_bytes(wet_flag, Product.PRECIP_FLAG),
        (False, Product.PRECIP_RATE): grib_bytes(empty_field(), Product.PRECIP_RATE),
        (False, Product.PRECIP_FLAG): grib_bytes(empty_field(), Product.PRECIP_FLAG),
    }
    for e in session_plan(store, cfg, day):
        if e.slot_utc in skip:
            continue
        wet = storm_from <= e.slot_utc < storm_to
        store.put(key_for(e.product, e.slot_utc), blobs[(wet, e.product)])
    return store


@pytest.mark.parametrize("stream", [False, True])
def test_compute_day_end_to_end(
    tmp_path: Path, corridor: Corridor, sampler: CorridorSampler, stream: bool
) -> None:
    cfg = load_config()
    day = date(2025, 7, 15)
    gap = datetime(2025, 7, 15, 16, 0, tzinfo=UTC)
    store = _bucket(corridor, day, skip={gap})
    paths = Paths(root=tmp_path)
    if not stream:
        ingest_day(store, cfg, paths, day)
    df, manifest = compute_day(cfg, paths, day, store=store if stream else None, sampler=sampler)
    assert WEATHER.validate(df).height == 390
    assert sum(r.entry.missing for r in manifest) == 2  # both products at 16:00
    rain = df.filter(pl.col("L50") > cfg.weather.l50_km_threshold)
    # 40 minutes of storm, 14:30-15:10 UTC, labelled minute by minute.
    assert rain.height == 40
    assert rain["minute_utc"].min() == datetime(2025, 7, 15, 14, 30, tzinfo=UTC)
    assert rain["precip_type"].unique().to_list() == ["convective"]
    assert rain["rain_secondary"].all()
    assert df.filter(pl.col("L50") == 0)["precip_type"].unique().to_list() == ["none"]
    for c in WEATHER_TIER2_COLUMNS:
        assert df[c].is_null().all()
