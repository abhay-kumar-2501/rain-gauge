"""Tests for the tier-1 corridor geometry (P4, FR-04)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Point, Polygon

from pipeline.cli import EXIT_OK, run_stage
from pipeline.config import load_config
from pipeline.geometry import GEOD, SITES, Corridor, site, write_corridor
from pipeline.paths import Paths


@pytest.fixture(scope="module")
def corridor() -> Corridor:
    return Corridor.from_config(load_config().corridor)


def test_endpoints_and_length(corridor: Corridor) -> None:
    assert corridor.start is SITES["Aurora_IL"]
    assert corridor.end is SITES["Carteret_NJ"]
    # Aurora -> Carteret is about 1,181 km on the WGS-84 ellipsoid.
    assert corridor.length_km == pytest.approx(1181.1, abs=0.5)
    assert corridor.n_stations == 1182
    assert corridor.ds_km == pytest.approx(1.0, abs=0.01)
    assert corridor.n_stations * corridor.ds_km == pytest.approx(corridor.length_km)


def test_stations_lie_on_the_geodesic(corridor: Corridor) -> None:
    s, e = corridor.start, corridor.end
    n = corridor.n_stations
    _, _, d1 = GEOD.inv(
        np.full(n, s.lon), np.full(n, s.lat), corridor.station_lon, corridor.station_lat
    )
    _, _, d2 = GEOD.inv(
        corridor.station_lon, corridor.station_lat, np.full(n, e.lon), np.full(n, e.lat)
    )
    # A point on the geodesic splits it exactly: d(start, p) + d(p, end) = D.
    np.testing.assert_allclose(
        (np.asarray(d1) + np.asarray(d2)) / 1000, corridor.length_km, atol=1e-3
    )
    np.testing.assert_allclose(np.asarray(d1) / 1000, corridor.station_s_km, atol=1e-3)


def test_great_circle_midpoint_differs_from_linear_interpolation(corridor: Corridor) -> None:
    s, e = corridor.start, corridor.end
    (mid_lon,), (mid_lat,) = zip(*GEOD.npts(s.lon, s.lat, e.lon, e.lat, 1), strict=True)
    # The geodesic midpoint is (to within half a station) a corridor station...
    _, _, d = GEOD.inv(mid_lon, mid_lat, corridor.station_lon[590], corridor.station_lat[590])
    assert d < 1000
    assert corridor.cross_track_km(mid_lon, mid_lat) == pytest.approx(0, abs=0.05)
    # ...while the lat/lon average lies ~24 km off the path: outside the 10 km buffer.
    lin_lon, lin_lat = (s.lon + e.lon) / 2, (s.lat + e.lat) / 2
    off = corridor.cross_track_km(lin_lon, lin_lat)
    assert off < -corridor.buffer_km  # south-east of (right of) the great circle
    assert abs(off) == pytest.approx(24, abs=1.5)
    assert mid_lat > lin_lat  # the great circle bows north


def test_offset_lines_are_parallel_at_their_offset(corridor: Corridor) -> None:
    lons, lats = corridor.sample_lonlat
    assert lons.shape == (corridor.offsets_km.size, corridor.n_stations)
    assert corridor.offsets_km[0] == -25 and corridor.offsets_km[-1] == 25
    for row in (0, 15, 25, 35, 50):
        for col in (10, 600, 1170):
            got = corridor.cross_track_km(lons[row, col], lats[row, col])
            assert got == pytest.approx(corridor.offsets_km[row], abs=0.05)
    assert corridor.offset_mask(10).sum() == 21
    assert corridor.offset_mask(25).sum() == 51


@pytest.mark.parametrize(
    ("offset_km", "inside_10", "inside_25"),
    [
        (0, True, True),
        (9, True, True),
        (-9.5, True, True),
        (11, False, True),
        (-24, False, True),
        (26, False, False),
    ],
)
def test_buffer_membership(
    corridor: Corridor, offset_km: float, inside_10: bool, inside_25: bool
) -> None:
    lon0, lat0 = corridor.station_lon[400], corridor.station_lat[400]
    az, _, _ = GEOD.inv(lon0, lat0, corridor.station_lon[401], corridor.station_lat[401])
    lon, lat, _ = GEOD.fwd(lon0, lat0, az - 90.0, offset_km * 1000)
    p = Point(lon, lat)
    assert Polygon(corridor.buffer_polygon(10)).contains(p) is inside_10
    assert Polygon(corridor.buffer_polygon(25)).contains(p) is inside_25


def test_unknown_site() -> None:
    with pytest.raises(KeyError, match="unknown corridor site"):
        site("Mahwah_NJ")


def test_corridor_must_have_wider_sensitivity_buffer() -> None:
    with pytest.raises(ValueError, match="buffer"):
        Corridor(SITES["Aurora_IL"], SITES["Carteret_NJ"], buffer_km=25, sensitivity_buffer_km=10)


def test_stage_writes_geojson(tmp_path: Path) -> None:
    code = run_stage("geometry", write_corridor, argv=["--all"], paths=Paths(root=tmp_path))
    assert code == EXIT_OK
    doc = json.loads((tmp_path / "data" / "geo" / "corridor.geojson").read_text())
    kinds = [f["properties"]["kind"] for f in doc["features"]]
    assert kinds == ["centerline", "buffer", "buffer", "stations", "site", "site"]
    buffers = [
        f["properties"]["buffer_km"] for f in doc["features"] if f["properties"]["kind"] == "buffer"
    ]
    assert buffers == [10, 25]
    line = doc["features"][0]["geometry"]["coordinates"]
    assert line[0] == [SITES["Aurora_IL"].lon, SITES["Aurora_IL"].lat]
    assert line[-1] == [SITES["Carteret_NJ"].lon, SITES["Carteret_NJ"].lat]
    assert all(-180 <= x <= 180 for x, _ in line)
