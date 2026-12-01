"""P4 geometry (FR-04, tier 1): the Aurora -> Carteret great-circle corridor.

Tier 1 is the great circle (WGS-84 geodesic) from the CME data centre in Aurora, IL to
the Nasdaq data centre in Carteret, NJ, with a +-``corridor.buffer_km`` buffer (10 km,
the kill-test corridor) and a +-``corridor.sensitivity_buffer_km`` buffer (25 km, the
pre-registered geometry-sensitivity labels). The path is computed with
:class:`pyproj.Geod`, never by interpolating latitude and longitude: on this 1,181 km route
a straight line in lat/lon departs from the geodesic by up to ~24 km, more than the
primary buffer (see ``tests/test_geometry.py``).

Sites and their source (geocoded with OpenStreetMap Nominatim on 2026-12-01; building
centroids, accurate to ~100 m, which is far below the 1 km sampling step):

* ``Aurora_IL``: CyrusOne Aurora I, 2905 Diehl Road, Aurora, IL 60502, which houses the CME
  Globex matching engine (CME Group co-location pages; Databento, "Where is the CME
  matching engine located?"). 41.79805 N, 88.24664 W.
* ``Carteret_NJ``: Nasdaq data centre, 1400 Federal Boulevard, Carteret, NJ 07008.
  40.58451 N, 74.24334 W.

Sampling model (used by :mod:`pipeline.path_rain`): the geodesic is split into ``N``
equal segments of about 1 km (``N = ceil(D / 1 km)``); each along-track station is the
geodesic midpoint of one segment and carries the weight ``ds = D / N`` km, so path lengths
such as ``L50`` sum exactly to ``D`` when the whole path rains. Cross-track offset lines
are built every 1 km from -25 to +25 km: each station is moved by ``o`` km along the
geodesic perpendicular to the local forward azimuth (positive = left of travel, i.e.
north-west of the route). Offset line ``o`` is therefore a path parallel to the great
circle at distance ``|o|``.

Outputs: ``data/geo/corridor.geojson`` with the centre line (LineString), both buffer
polygons and the stations as a MultiPoint, all in lon/lat (EPSG:4326, longitudes in
-180..180).

TODO (tier 2, out of scope for tonight, task T10): rebuild per-network microwave tower
chains from current FCC licences with the IMC 2020 method, write
``data/geo/networks.geojson`` (no licensee contact names retained) and give each hop its
frequency so :mod:`pipeline.path_rain` can integrate per-hop attenuation (``A_h``,
``A_worst``, ``n_hops_out``, ``rain_primary``, ``frac_networks_impaired``).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import numpy as np
import numpy.typing as npt
from pyproj import Geod

from pipeline.cli import StageContext, run_stage
from pipeline.config import CorridorConfig

GEOD = Geod(ellps="WGS84")
"""The ellipsoid for every distance and path computation."""

STATION_SPACING_KM = 1.0
"""Target along-track spacing; the actual spacing is ``D / ceil(D / 1 km)``."""

OFFSET_STEP_KM = 1.0
"""Cross-track spacing of the parallel offset lines (MRMS cells are ~1.1 km x 0.83 km)."""

FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True)
class Site:
    """A named endpoint with WGS-84 coordinates (degrees, longitude in -180..180)."""

    name: str
    lat: float
    lon: float
    description: str


SITES: dict[str, Site] = {
    s.name: s
    for s in (
        Site(
            "Aurora_IL",
            41.79805,
            -88.24664,
            "CME Globex matching engine, CyrusOne Aurora I, 2905 Diehl Road, Aurora, IL",
        ),
        Site(
            "Carteret_NJ",
            40.58451,
            -74.24334,
            "Nasdaq data centre, 1400 Federal Boulevard, Carteret, NJ",
        ),
    )
}
"""Known corridor endpoints, keyed by the names used in ``corridor.from`` / ``corridor.to``."""


def site(name: str) -> Site:
    """Look up a site by its config name; raise ``KeyError`` with the known names."""
    try:
        return SITES[name]
    except KeyError:
        raise KeyError(f"unknown corridor site {name!r}; known: {sorted(SITES)}") from None


@dataclass(frozen=True)
class Corridor:
    """Tier-1 corridor: great circle ``start -> end`` with stations and offset lines."""

    start: Site
    end: Site
    buffer_km: float
    sensitivity_buffer_km: float
    spacing_km: float = STATION_SPACING_KM
    offset_step_km: float = OFFSET_STEP_KM

    def __post_init__(self) -> None:
        if not 0 < self.buffer_km < self.sensitivity_buffer_km:
            raise ValueError("need 0 < buffer_km < sensitivity_buffer_km")
        for name in ("buffer_km", "sensitivity_buffer_km"):
            ratio = getattr(self, name) / self.offset_step_km
            if abs(ratio - round(ratio)) > 1e-9:
                raise ValueError(f"{name} must be a multiple of offset_step_km")

    @classmethod
    def from_config(cls, cfg: CorridorConfig) -> Corridor:
        """Build the corridor named in ``config/project.yaml``."""
        return cls(
            start=site(cfg.from_),
            end=site(cfg.to),
            buffer_km=cfg.buffer_km,
            sensitivity_buffer_km=cfg.sensitivity_buffer_km,
        )

    # --- the centre line -------------------------------------------------------------
    @cached_property
    def length_km(self) -> float:
        """Geodesic length of the path in km."""
        _, _, dist_m = GEOD.inv(self.start.lon, self.start.lat, self.end.lon, self.end.lat)
        return float(dist_m) / 1000.0

    @property
    def n_stations(self) -> int:
        """Number of along-track stations (= number of equal segments)."""
        return math.ceil(self.length_km / self.spacing_km - 1e-9)

    @property
    def ds_km(self) -> float:
        """Path length represented by each station, km (``length_km / n_stations``)."""
        return self.length_km / self.n_stations

    @cached_property
    def _stations(self) -> tuple[FloatArray, FloatArray, FloatArray]:
        """Station lon, lat and forward azimuth (deg), at segment midpoints."""
        # Points on a geodesic: solve the direct problem from the start along the initial
        # azimuth. ``fwd`` returns the back azimuth at each point; +180 is the forward one.
        dist_m = (np.arange(self.n_stations) + 0.5) * self.ds_km * 1000.0
        lons, lats, back_az = GEOD.fwd(
            np.full(self.n_stations, self.start.lon),
            np.full(self.n_stations, self.start.lat),
            np.full(self.n_stations, self._initial_azimuth),
            dist_m,
        )
        forward_az = (np.asarray(back_az) + 180.0) % 360.0
        return np.asarray(lons), np.asarray(lats), forward_az

    @cached_property
    def _initial_azimuth(self) -> float:
        az, _, _ = GEOD.inv(self.start.lon, self.start.lat, self.end.lon, self.end.lat)
        return float(az)

    @property
    def station_lon(self) -> FloatArray:
        """Station longitudes, degrees (-180..180)."""
        return self._stations[0]

    @property
    def station_lat(self) -> FloatArray:
        """Station latitudes, degrees."""
        return self._stations[1]

    @property
    def station_s_km(self) -> FloatArray:
        """Along-track distance of each station from ``start``, km."""
        return (np.arange(self.n_stations, dtype=np.float64) + 0.5) * self.ds_km

    # --- offset lines ------------------------------------------------------------------
    @property
    def offsets_km(self) -> FloatArray:
        """Cross-track offsets of the parallel lines, km, from -sensitivity to +sensitivity."""
        n = round(self.sensitivity_buffer_km / self.offset_step_km)
        return np.arange(-n, n + 1, dtype=np.float64) * self.offset_step_km

    def offset_mask(self, buffer_km: float) -> npt.NDArray[np.bool_]:
        """Boolean mask over :attr:`offsets_km` selecting lines with ``|o| <= buffer_km``."""
        return np.abs(self.offsets_km) <= buffer_km + 1e-9

    @cached_property
    def sample_lonlat(self) -> tuple[FloatArray, FloatArray]:
        """Lon/lat of every sample, each of shape ``(n_offsets, n_stations)``.

        Row ``i`` is the line at ``offsets_km[i]``; positive offsets lie left of the
        direction of travel (azimuth - 90 degrees).
        """
        lon0, lat0, az = self._stations
        offs = self.offsets_km
        n_off, n_st = offs.size, lon0.size
        lons = np.empty((n_off, n_st))
        lats = np.empty((n_off, n_st))
        for i, o in enumerate(offs):
            if o == 0:
                lons[i], lats[i] = lon0, lat0
                continue
            lo, la, _ = GEOD.fwd(lon0, lat0, az - 90.0, np.full(n_st, o * 1000.0))
            lons[i], lats[i] = lo, la
        return lons, lats

    def buffer_polygon(self, buffer_km: float) -> list[tuple[float, float]]:
        """Closed ring (lon, lat) of the +-``buffer_km`` buffer around the path."""
        lon0, lat0, az = self._stations
        # Extend to the true endpoints so the polygon covers the whole path.
        lons = np.concatenate([[self.start.lon], lon0, [self.end.lon]])
        lats = np.concatenate([[self.start.lat], lat0, [self.end.lat]])
        azs = np.concatenate([[az[0]], az, [az[-1]]])
        d = np.full(lons.size, buffer_km * 1000.0)
        left_lon, left_lat, _ = GEOD.fwd(lons, lats, azs - 90.0, d)
        right_lon, right_lat, _ = GEOD.fwd(lons, lats, azs + 90.0, d)
        ring = list(zip(np.asarray(left_lon), np.asarray(left_lat), strict=True))
        ring += list(zip(np.asarray(right_lon)[::-1], np.asarray(right_lat)[::-1], strict=True))
        ring.append(ring[0])
        return [(float(x), float(y)) for x, y in ring]

    def cross_track_km(self, lon: float, lat: float) -> float:
        """Signed cross-track distance (km) of a point from the path (positive = left).

        Uses the nearest station and the bearing from it to the point relative to the
        local track azimuth: ``x = -d * sin(bearing - azimuth)``. The flat-earth error over
        the at most ~30 km involved is a few metres; meant for tests and diagnostics.
        """
        n = self.n_stations
        lon0, lat0, az = self._stations
        _, _, dist = GEOD.inv(np.full(n, lon), np.full(n, lat), lon0, lat0)
        i = int(np.argmin(dist))
        bearing, _, d = GEOD.inv(float(lon0[i]), float(lat0[i]), lon, lat)
        return -float(d) * math.sin(math.radians(float(bearing) - float(az[i]))) / 1000.0

    # --- export ------------------------------------------------------------------------
    def to_geojson(self) -> dict[str, Any]:
        """The corridor as a GeoJSON FeatureCollection (EPSG:4326)."""

        def feature(geometry: dict[str, Any], **props: Any) -> dict[str, Any]:
            return {"type": "Feature", "geometry": geometry, "properties": props}

        line = [(self.start.lon, self.start.lat)]
        line += list(zip(self.station_lon.tolist(), self.station_lat.tolist(), strict=True))
        line.append((self.end.lon, self.end.lat))
        common = {"from": self.start.name, "to": self.end.name, "length_km": self.length_km}
        return {
            "type": "FeatureCollection",
            "features": [
                feature(
                    {"type": "LineString", "coordinates": [list(p) for p in line]},
                    kind="centerline",
                    method="pyproj.Geod WGS84 geodesic",
                    **common,
                ),
                *(
                    feature(
                        {
                            "type": "Polygon",
                            "coordinates": [[list(p) for p in self.buffer_polygon(b)]],
                        },
                        kind="buffer",
                        buffer_km=b,
                        **common,
                    )
                    for b in (self.buffer_km, self.sensitivity_buffer_km)
                ),
                feature(
                    {
                        "type": "MultiPoint",
                        "coordinates": [
                            [round(x, 6), round(y, 6)]
                            for x, y in zip(self.station_lon, self.station_lat, strict=True)
                        ],
                    },
                    kind="stations",
                    ds_km=self.ds_km,
                    n_stations=self.n_stations,
                    **common,
                ),
                *(
                    feature(
                        {
                            "type": "Point",
                            "coordinates": [s.lon, s.lat],
                        },
                        kind="site",
                        name=s.name,
                        description=s.description,
                    )
                    for s in (self.start, self.end)
                ),
            ],
        }


def write_corridor(ctx: StageContext) -> None:
    """Write ``data/geo/corridor.geojson`` for the configured corridor."""
    corridor = Corridor.from_config(ctx.config.corridor)
    out = ctx.paths.corridor_geojson
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(corridor.to_geojson(), indent=None) + "\n", encoding="utf-8")
    ctx.log.info(
        "corridor %s -> %s: %.1f km, %d stations every %.3f km, buffers +-%g/+-%g km -> %s",
        corridor.start.name,
        corridor.end.name,
        corridor.length_km,
        corridor.n_stations,
        corridor.ds_km,
        corridor.buffer_km,
        corridor.sensitivity_buffer_km,
        out,
    )


if __name__ == "__main__":
    raise SystemExit(run_stage("geometry", write_corridor, description=__doc__))
