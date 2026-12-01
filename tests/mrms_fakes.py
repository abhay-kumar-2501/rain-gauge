"""Synthetic MRMS fixtures: a small regional grid, storm cells and an in-memory bucket.

Everything is generated in memory (tiny arrays, GRIB2 written with eccodes), so no real
radar file is needed in the repository.
"""

from __future__ import annotations

import gzip
from datetime import datetime

import eccodes
import numpy as np
import numpy.typing as npt

from pipeline.geometry import GEOD, Corridor
from pipeline.mrms import Grid, ObjectInfo, Product

TEST_GRID = Grid(lat_first=43.5, lon_first=271.0, dlat=0.01, dlon=0.01, nj=400, ni=1550)
"""0.01 deg grid covering the corridor plus 25 km (39.51-43.5 N, 271.0-286.49 E)."""


def empty_field(grid: Grid = TEST_GRID, value: float = 0.0) -> npt.NDArray[np.float32]:
    """A field filled with ``value`` (0 = no rain, -3 = no coverage)."""
    return np.full((grid.nj, grid.ni), value, dtype=np.float32)


def grid_lonlat(grid: Grid = TEST_GRID) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Cell-centre lon (-180..180) and lat arrays, shape ``(nj, ni)``."""
    lat = grid.lat_first - np.arange(grid.nj) * grid.dlat
    lon = grid.lon_first + np.arange(grid.ni) * grid.dlon - 360.0
    return np.meshgrid(lon, lat)


def add_cell(
    field: npt.NDArray[np.float32],
    lon: float,
    lat: float,
    radius_km: float,
    rate: float,
    grid: Grid = TEST_GRID,
) -> npt.NDArray[np.float32]:
    """Set every cell within ``radius_km`` of (lon, lat) to ``rate`` (in place)."""
    glon, glat = grid_lonlat(grid)
    # Restrict to a window before the geodesic distance for speed.
    near = (np.abs(glat - lat) < radius_km / 100 + 0.05) & (
        np.abs(glon - lon) < radius_km / 70 + 0.05
    )
    _, _, dist = GEOD.inv(
        np.full(near.sum(), lon), np.full(near.sum(), lat), glon[near], glat[near]
    )
    idx = np.flatnonzero(near)[np.asarray(dist) <= radius_km * 1000.0]
    field.reshape(-1)[idx] = rate
    return field


def point_at(corridor: Corridor, along_km: float, offset_km: float) -> tuple[float, float]:
    """Lon/lat of the point ``along_km`` down the path and ``offset_km`` to its left."""
    i = int(np.argmin(np.abs(corridor.station_s_km - along_km)))
    j = int(np.argmin(np.abs(corridor.offsets_km - offset_km)))
    if abs(corridor.offsets_km[j] - offset_km) < 1e-9:
        lons, lats = corridor.sample_lonlat
        return float(lons[j, i]), float(lats[j, i])
    # Beyond the sampled offsets: walk perpendicular from the station.
    lon0, lat0 = float(corridor.station_lon[i]), float(corridor.station_lat[i])
    if i + 1 < corridor.n_stations:
        az, _, _ = GEOD.inv(lon0, lat0, corridor.station_lon[i + 1], corridor.station_lat[i + 1])
    else:
        _, az_back, _ = GEOD.inv(
            corridor.station_lon[i - 1], corridor.station_lat[i - 1], lon0, lat0
        )
        az = az_back + 180.0
    lon, lat, _ = GEOD.fwd(lon0, lat0, az - 90.0, offset_km * 1000.0)
    return float(lon), float(lat)


def grib_bytes(field: npt.NDArray[np.floating], product: Product, grid: Grid = TEST_GRID) -> bytes:
    """Encode ``field`` as a gzipped GRIB2 message laid out like an MRMS file."""
    h = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    try:
        discipline, category, number = product.grib_id
        settings: list[tuple[str, float | int]] = [
            ("discipline", discipline),
            ("parameterCategory", category),
            ("parameterNumber", number),
            ("Ni", grid.ni),
            ("Nj", grid.nj),
            ("latitudeOfFirstGridPointInDegrees", grid.lat_first),
            ("longitudeOfFirstGridPointInDegrees", grid.lon_first),
            ("latitudeOfLastGridPointInDegrees", grid.lat_first - (grid.nj - 1) * grid.dlat),
            ("longitudeOfLastGridPointInDegrees", grid.lon_first + (grid.ni - 1) * grid.dlon),
            ("iDirectionIncrementInDegrees", grid.dlon),
            ("jDirectionIncrementInDegrees", grid.dlat),
            ("jScansPositively", 0),
            ("iScansNegatively", 0),
        ]
        for key, value in settings:
            eccodes.codes_set(h, key, value)
        eccodes.codes_set_values(h, np.asarray(field, dtype=np.float64).reshape(-1))
        return gzip.compress(eccodes.codes_get_message(h))
    finally:
        eccodes.codes_release(h)


def key_for(product: Product, valid: datetime) -> str:
    """Bucket key of an MRMS file valid at ``valid`` (UTC)."""
    return (
        f"CONUS/{product.value}/{valid:%Y%m%d}/MRMS_{product.value}_{valid:%Y%m%d-%H%M%S}.grib2.gz"
    )


class FakeStore:
    """In-memory bucket; counts ``get`` calls."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.gets = 0

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    def list(self, prefix: str) -> list[ObjectInfo]:
        return [
            ObjectInfo(k, len(v)) for k, v in sorted(self.objects.items()) if k.startswith(prefix)
        ]

    def get(self, key: str) -> bytes:
        self.gets += 1
        return self.objects[key]
