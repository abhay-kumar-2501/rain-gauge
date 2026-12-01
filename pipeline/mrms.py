"""MRMS access shared by P3 (:mod:`pipeline.ingest_mrms`), P5 (:mod:`pipeline.path_rain`)
and the storm-day scan (:mod:`pipeline.storm_scan`).

Facts this module encodes (checked against the bucket and the NSSL product tables,
https://www.nssl.noaa.gov/projects/mrms/operational/tables.php):

* Bucket ``s3://noaa-mrms-pds`` (anonymous). Keys look like
  ``CONUS/PrecipRate_00.00/20250715/MRMS_PrecipRate_00.00_20250715-180000.grib2.gz``:
  the folder date and the file time are **UTC** valid times. Files arrive every 2
  minutes; the seconds field is not always ``00``, so times are parsed from the key, never
  constructed.
* Grid (verified on every decoded file): regular lat/lon, 7000 x 3500 cells of 0.01 deg
  (about 1.11 km north-south and 0.83 km east-west at 41 N), first point 54.995 N /
  230.005 E, rows north to south, **longitudes 0-360**.
* PrecipRate (discipline 209, category 6, parameter 1): mm/h. PrecipFlag (209/6/0):
  class codes in :data:`FLAG_CLASSES`. Negative values are not data: -3 no coverage,
  -1 missing. They are masked (NaN) before any maximum or threshold.
"""

from __future__ import annotations

import bisect
import gzip
import hashlib
import logging
import re
import time
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt
import polars as pl

from pipeline.contracts import PrecipType
from pipeline.paths import Paths

log = logging.getLogger(__name__)

BUCKET = "noaa-mrms-pds"
REGION = "CONUS"
UPDATE_MINUTES = 2
"""MRMS PrecipRate / PrecipFlag update interval."""

FloatArray = npt.NDArray[np.float64]


class Product(StrEnum):
    """MRMS products used by the weather branch (value = bucket folder name)."""

    PRECIP_RATE = "PrecipRate_00.00"
    PRECIP_FLAG = "PrecipFlag_00.00"

    @property
    def grib_id(self) -> tuple[int, int, int]:
        """(discipline, parameterCategory, parameterNumber) in the GRIB2 file."""
        return (209, 6, 1) if self is Product.PRECIP_RATE else (209, 6, 0)


FLAG_CLASSES: dict[int, PrecipType] = {
    -3: PrecipType.NO_COVERAGE,
    0: PrecipType.NONE,
    1: PrecipType.WARM_STRATIFORM,
    3: PrecipType.SNOW,
    6: PrecipType.CONVECTIVE,
    7: PrecipType.HAIL,
    10: PrecipType.COOL_STRATIFORM,
    91: PrecipType.TROPICAL_STRATIFORM,
    96: PrecipType.TROPICAL_CONVECTIVE,
}
"""PrecipFlag codes (NSSL table). Codes 2, 4, 5, 8, 9 are unused; -1 (missing) maps to
no coverage when classifying."""

FLAG_HAIL = 7
FLAG_COOL_STRATIFORM = 10

_KEY_RE = re.compile(
    r"^(?P<region>[A-Za-z]+)/(?P<product>[A-Za-z0-9_.]+)/(?P<day>\d{8})/"
    r"MRMS_(?P=product)_(?P<stamp>\d{8}-\d{6})\.grib2\.gz$"
)


class MrmsError(RuntimeError):
    """Raised for missing radar, corrupt files or an unexpected grid."""


def day_prefix(product: Product, utc_day: date, region: str = REGION) -> str:
    """Bucket prefix listing one product for one UTC date."""
    return f"{region}/{product.value}/{utc_day:%Y%m%d}/"


def parse_key(key: str) -> tuple[Product, datetime]:
    """Return the product and UTC valid time encoded in a bucket key."""
    m = _KEY_RE.match(key)
    if m is None:
        raise ValueError(f"not an MRMS key: {key!r}")
    stamp = datetime.strptime(m["stamp"], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
    return Product(m["product"]), stamp


# --- object store ------------------------------------------------------------------------


@dataclass(frozen=True)
class ObjectInfo:
    """A listed bucket object."""

    key: str
    size: int


class Store(Protocol):
    """Read-only object store (the real bucket, or a fake in tests)."""

    def list(self, prefix: str) -> list[ObjectInfo]:
        """All objects under ``prefix``."""
        ...

    def get(self, key: str) -> bytes:
        """The object's bytes."""
        ...


class S3Store:
    """Anonymous (unsigned) access to ``s3://noaa-mrms-pds`` with simple retries."""

    def __init__(self, bucket: str = BUCKET, retries: int = 4) -> None:
        import boto3
        from botocore import UNSIGNED
        from botocore.config import Config

        self.bucket = bucket
        self.retries = retries
        self._client: Any = boto3.client(
            "s3",
            region_name="us-east-1",
            config=Config(
                signature_version=UNSIGNED,
                max_pool_connections=32,
                retries={"max_attempts": retries, "mode": "standard"},
            ),
        )

    def list(self, prefix: str) -> list[ObjectInfo]:
        paginator = self._client.get_paginator("list_objects_v2")
        out: list[ObjectInfo] = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            out += [ObjectInfo(o["Key"], int(o["Size"])) for o in page.get("Contents", [])]
        return out

    def get(self, key: str) -> bytes:
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                body: bytes = self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
                return body
            except Exception as exc:  # network errors: retry with backoff, then raise
                last = exc
                time.sleep(2**attempt)
        raise MrmsError(f"cannot download s3://{self.bucket}/{key}: {last}") from last


# --- planning: which file serves which 2-minute slot ---------------------------------------


@dataclass(frozen=True)
class PlanEntry:
    """One expected radar slot for one product, and the key that fills it (if any)."""

    product: Product
    slot_utc: datetime
    key: str | None
    valid_utc: datetime | None
    size: int | None

    @property
    def missing(self) -> bool:
        """True when no file exists for this slot."""
        return self.key is None


def slots(start: datetime, end: datetime, step_minutes: int = UPDATE_MINUTES) -> list[datetime]:
    """Slot starts ``t`` (UTC, aligned to ``step_minutes``) covering ``[start, end)``.

    The first slot is the aligned slot containing ``start``, so the field valid at
    ``start`` is always included.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("slots needs timezone-aware datetimes")
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    step = timedelta(minutes=step_minutes)
    t = midnight + ((start - midnight) // step) * step
    out: list[datetime] = []
    while t < end:
        out.append(t)
        t += step
    return out


def plan(
    store: Store,
    product: Product,
    slot_starts: Iterable[datetime],
    *,
    slot_minutes: int = UPDATE_MINUTES,
    listing: dict[str, list[ObjectInfo]] | None = None,
) -> list[PlanEntry]:
    """Match listed files to slots: slot ``t`` takes the earliest file valid in
    ``[t, t + slot_minutes)``. Slots without a file are returned with ``key=None``.

    ``listing`` caches prefix listings across calls (pass the same dict to reuse them).
    """
    slot_list = sorted(slot_starts)
    if not slot_list:
        return []
    cache = listing if listing is not None else {}
    files: list[tuple[datetime, ObjectInfo]] = []
    for utc_day in sorted({t.date() for t in slot_list} | {slot_list[-1].date()}):
        prefix = day_prefix(product, utc_day)
        if prefix not in cache:
            cache[prefix] = store.list(prefix)
        for obj in cache[prefix]:
            try:
                prod, valid = parse_key(obj.key)
            except ValueError:
                continue
            if prod is product:
                files.append((valid, obj))
    files.sort(key=lambda f: f[0])
    width = timedelta(minutes=slot_minutes)
    out: list[PlanEntry] = []
    times = [f[0] for f in files]
    for t in slot_list:
        i = bisect.bisect_left(times, t)
        if i < len(files) and files[i][0] < t + width:
            valid, obj = files[i]
            out.append(PlanEntry(product, t, obj.key, valid, obj.size))
        else:
            out.append(PlanEntry(product, t, None, None, None))
    return out


# --- manifest ----------------------------------------------------------------------------

MANIFEST_SCHEMA = pl.Schema(
    {
        "product": pl.String(),
        "slot_utc": pl.Datetime("us", "UTC"),
        "key": pl.String(),
        "valid_utc": pl.Datetime("us", "UTC"),
        "size_bytes": pl.Int64(),
        "sha256": pl.String(),
        "status": pl.String(),
    }
)
"""One row per (product, slot). ``status`` is ``ok`` or ``missing`` (no file in the
bucket); ``key``/``valid_utc``/``size_bytes``/``sha256`` are empty for missing slots."""


def manifest_path(paths: Paths, day: date) -> Path:
    """``manifests/mrms/<date>.csv``: keys and hashes of every radar file used for a session."""
    return paths.manifests_dir / "mrms" / f"{day.isoformat()}.csv"


@dataclass(frozen=True)
class ManifestRow:
    """A fetched (or missing) file, as recorded in the manifest."""

    entry: PlanEntry
    sha256: str | None


def manifest_frame(rows: Iterable[ManifestRow]) -> pl.DataFrame:
    """Rows -> a frame in :data:`MANIFEST_SCHEMA`, sorted by product then slot."""
    records = [
        {
            "product": r.entry.product.value,
            "slot_utc": r.entry.slot_utc,
            "key": r.entry.key,
            "valid_utc": r.entry.valid_utc,
            "size_bytes": r.entry.size,
            "sha256": r.sha256,
            "status": "missing" if r.entry.missing else "ok",
        }
        for r in rows
    ]
    df = pl.DataFrame(records, schema=MANIFEST_SCHEMA, orient="row")
    return df.sort("product", "slot_utc")


def write_manifest(path: Path, df: pl.DataFrame) -> None:
    """Write a manifest CSV (creating ``manifests/mrms/``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    df.write_csv(path, datetime_format="%Y-%m-%dT%H:%M:%SZ")


def read_manifest(path: Path) -> pl.DataFrame:
    """Read a manifest CSV back into :data:`MANIFEST_SCHEMA`."""
    raw = pl.read_csv(path, infer_schema=False)
    return raw.select(
        pl.col("product"),
        pl.col("slot_utc").str.to_datetime("%Y-%m-%dT%H:%M:%SZ", time_zone="UTC", time_unit="us"),
        pl.col("key"),
        pl.col("valid_utc").str.to_datetime("%Y-%m-%dT%H:%M:%SZ", time_zone="UTC", time_unit="us"),
        pl.col("size_bytes").cast(pl.Int64),
        pl.col("sha256"),
        pl.col("status"),
    )


def sha256(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def fetch_verified(store: Store, entry: PlanEntry) -> tuple[bytes, str]:
    """Download ``entry`` and check its size against the listing; return bytes and hash."""
    if entry.key is None:
        raise MrmsError(f"slot {entry.slot_utc} of {entry.product} has no file")
    data = store.get(entry.key)
    if entry.size is not None and len(data) != entry.size:
        raise MrmsError(f"{entry.key}: got {len(data)} bytes, listing says {entry.size}")
    return data, sha256(data)


def prefetch(
    store: Store, entries: list[PlanEntry], workers: int = 8
) -> Iterator[tuple[PlanEntry, bytes, str]]:
    """Fetch present entries concurrently, yielding them in order.

    At most ``2 * workers`` files are held in memory at once; nothing touches the disk.
    """
    present = [e for e in entries if not e.missing]
    window = 2 * workers
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending: dict[int, Future[tuple[bytes, str]]] = {}
        nxt = 0
        for i, entry in enumerate(present):
            while nxt < len(present) and nxt < i + window:
                pending[nxt] = pool.submit(fetch_verified, store, present[nxt])
                nxt += 1
            data, digest = pending.pop(i).result()
            yield entry, data, digest


# --- decoding ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Grid:
    """A regular lat/lon grid, rows north to south, longitudes 0-360."""

    lat_first: float
    lon_first: float
    dlat: float
    dlon: float
    nj: int
    ni: int

    def index(
        self, lon: FloatArray, lat: FloatArray
    ) -> tuple[npt.NDArray[np.intp], npt.NDArray[np.intp]]:
        """Nearest-cell (row, column) indices for lon (-180..180 or 0..360) and lat."""
        lon360 = np.mod(np.asarray(lon, dtype=np.float64), 360.0)
        j = np.rint((self.lat_first - np.asarray(lat, dtype=np.float64)) / self.dlat)
        i = np.rint((lon360 - self.lon_first) / self.dlon)
        if np.any((j < 0) | (j >= self.nj) | (i < 0) | (i >= self.ni)):
            raise MrmsError("sample points fall outside the MRMS grid")
        return j.astype(np.intp), i.astype(np.intp)


MRMS_CONUS_GRID = Grid(lat_first=54.995, lon_first=230.005, dlat=0.01, dlon=0.01, nj=3500, ni=7000)
"""The operational CONUS grid; every decoded file must match it."""


def decode(gz_bytes: bytes, product: Product) -> tuple[Grid, npt.NDArray[np.float32]]:
    """Decode one gzipped MRMS GRIB2 message into its grid and a ``(nj, ni)`` array.

    Raw values are returned unmasked (use :func:`mask_missing`). Raises
    :class:`MrmsError` if the message is not the expected product or grid layout.
    """
    import eccodes

    try:
        raw = gzip.decompress(gz_bytes)
    except (OSError, EOFError) as exc:
        raise MrmsError(f"corrupt gzip for {product}: {exc}") from exc
    handle = eccodes.codes_new_from_message(raw)
    try:

        def get(key: str) -> Any:
            return eccodes.codes_get(handle, key)

        ident = (get("discipline"), get("parameterCategory"), get("parameterNumber"))
        if ident != product.grib_id:
            raise MrmsError(f"expected {product} {product.grib_id}, file has {ident}")
        if get("gridType") != "regular_ll":
            raise MrmsError(f"unexpected gridType {get('gridType')}")
        if get("jScansPositively") != 0 or get("iScansNegatively") != 0:
            raise MrmsError("unexpected scanning mode (expected north-to-south, west-to-east)")
        grid = Grid(
            lat_first=round(float(get("latitudeOfFirstGridPointInDegrees")), 6),
            lon_first=round(float(get("longitudeOfFirstGridPointInDegrees")), 6),
            dlat=round(float(get("jDirectionIncrementInDegrees")), 6),
            dlon=round(float(get("iDirectionIncrementInDegrees")), 6),
            nj=int(get("Nj")),
            ni=int(get("Ni")),
        )
        values = eccodes.codes_get_values(handle).astype(np.float32, copy=False)
    finally:
        eccodes.codes_release(handle)
    if values.size != grid.nj * grid.ni:
        raise MrmsError(f"value count {values.size} != {grid.nj} x {grid.ni}")
    return grid, values.reshape(grid.nj, grid.ni)


def mask_missing(values: npt.ArrayLike) -> FloatArray:
    """Float copy of ``values`` with every negative code (-3, -1, ...) set to NaN."""
    out = np.asarray(values, dtype=np.float64).copy()
    out[out < 0] = np.nan
    return out


def check_grid(grid: Grid, expected: Grid = MRMS_CONUS_GRID) -> None:
    """Raise :class:`MrmsError` if ``grid`` differs from the operational CONUS grid."""
    if grid != expected:
        raise MrmsError(f"MRMS grid changed: {grid} != {expected}")
