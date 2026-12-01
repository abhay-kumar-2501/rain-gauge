"""Polars table contracts between pipeline stages (P2, P5, P6, P7).

Each contract fixes column names (the PRD's names, verbatim), dtypes, nullability, the
unique sort key and row-level invariants. Producers call ``CONTRACT.validate(df)``
before writing; consumers may call it after reading. Units: times and lags are
milliseconds unless the column name says otherwise; timestamps are UTC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

import polars as pl

from pipeline.config import ExclusionKind


class ContractError(ValueError):
    """Raised when a table or document does not satisfy its contract."""


# --- shared vocabularies --------------------------------------------------------------


class Pair(StrEnum):
    """Trigger-to-response pairs (build spec, "Pairs"). The value is the on-disk id."""

    ES_SPY = "es_spy"  # ES (Aurora) -> SPY at Nasdaq (Carteret); primary, required
    ES_NQ = "es_nq"  # ES -> NQ inside Aurora; zero-distance control, required
    NQ_QQQ = "nq_qqq"  # optional
    ES_SPY_ARCA = "es_spy_arca"  # SPY at NYSE Arca (Mahwah); optional
    SPY_IVV = "spy_ivv"  # control inside Carteret; optional
    SPY_ES = "spy_es"  # reverse direction; optional


REQUIRED_PAIRS: tuple[Pair, ...] = (Pair.ES_SPY, Pair.ES_NQ)
"""Pairs the kill test needs; the others are added if budget allows."""


class EventKind(StrEnum):
    """Why an event was kept in P2."""

    TRIGGER_TRADE = "trigger_trade"  # trigger-instrument trade that changed the trade price
    TRIGGER_MID = "trigger_mid"  # trigger-instrument top-of-book mid change
    RESPONSE_BBO = "response_bbo"  # response-instrument best bid or offer change
    RESPONSE_TRADE = "response_trade"  # response-instrument aggressive trade


TRIGGER_KINDS: frozenset[EventKind] = frozenset({EventKind.TRIGGER_TRADE, EventKind.TRIGGER_MID})
RESPONSE_KINDS: frozenset[EventKind] = frozenset({EventKind.RESPONSE_BBO, EventKind.RESPONSE_TRADE})


class PrecipType(StrEnum):
    """MRMS PrecipFlag classes (one per product class), plus no coverage."""

    NO_COVERAGE = "no_coverage"
    NONE = "none"
    WARM_STRATIFORM = "warm_stratiform"
    COOL_STRATIFORM = "cool_stratiform"
    CONVECTIVE = "convective"
    TROPICAL_STRATIFORM = "tropical_stratiform"
    TROPICAL_CONVECTIVE = "tropical_convective"
    SNOW = "snow"
    HAIL = "hail"


def _enum(values: type[StrEnum]) -> pl.Enum:
    return pl.Enum([v.value for v in values])


PAIR_DTYPE = _enum(Pair)
EVENT_KIND_DTYPE = _enum(EventKind)
PRECIP_TYPE_DTYPE = _enum(PrecipType)
EXCLUSION_KIND_DTYPE = _enum(ExclusionKind)

UTC_NS = pl.Datetime(time_unit="ns", time_zone="UTC")
"""Dtype of every ``minute_utc`` column: the minute's start, UTC, nanosecond unit."""


# --- the contract type ----------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """A row invariant: ``expr`` must be true (or null) on every row."""

    description: str
    expr: pl.Expr


@dataclass(frozen=True)
class FrameContract:
    """Schema plus invariants for one stage's table.

    ``validate`` checks, in order: exact column set, dtypes, nulls in non-nullable
    columns, uniqueness and ascending order of ``key``, then every ``Check``. It returns
    the frame with columns in canonical order, so writers can pass it straight on.
    Enum key columns sort in category (declaration) order, e.g. ``es_spy`` before ``es_nq``.
    """

    name: str
    schema: pl.Schema
    key: tuple[str, ...]
    nullable: frozenset[str] = frozenset()
    checks: tuple[Check, ...] = field(default=())

    def __post_init__(self) -> None:
        unknown = (set(self.key) | self.nullable) - set(self.schema.names())
        if unknown:
            raise ValueError(f"{self.name}: key/nullable name unknown columns {sorted(unknown)}")

    @property
    def columns(self) -> list[str]:
        """Column names in canonical order."""
        return self.schema.names()

    def empty(self) -> pl.DataFrame:
        """A zero-row frame with this schema."""
        return pl.DataFrame(schema=self.schema)

    def validate(self, df: pl.DataFrame) -> pl.DataFrame:
        """Return ``df`` in canonical column order, or raise :class:`ContractError`."""
        errors = self._schema_errors(df)
        if errors:
            raise ContractError(f"{self.name}: " + "; ".join(errors))
        df = df.select(self.columns)
        errors = self._row_errors(df)
        if errors:
            raise ContractError(f"{self.name}: " + "; ".join(errors))
        return df

    def _schema_errors(self, df: pl.DataFrame) -> list[str]:
        errors: list[str] = []
        missing = [c for c in self.columns if c not in df.columns]
        extra = [c for c in df.columns if c not in self.schema]
        if missing:
            errors.append(f"missing columns {missing}")
        if extra:
            errors.append(f"unexpected columns {extra}")
        for name, dtype in self.schema.items():
            if name in df.columns and df.schema[name] != dtype:
                errors.append(f"column {name!r} has dtype {df.schema[name]}, expected {dtype}")
        return errors

    def _row_errors(self, df: pl.DataFrame) -> list[str]:
        errors: list[str] = []
        required = [c for c in self.columns if c not in self.nullable]
        null_counts = df.select(pl.col(required).null_count()).row(0, named=True)
        errors += [f"{n} nulls in non-nullable column {c!r}" for c, n in null_counts.items() if n]
        if self.key and df.height:
            keys = df.select(self.key)
            if keys.is_duplicated().any():
                errors.append(f"duplicate rows for key {list(self.key)}")
            elif not keys.equals(keys.sort(self.key)):
                errors.append(f"rows not sorted by {list(self.key)}")
        for check in self.checks:
            bad = df.select((~check.expr).fill_null(value=False).sum()).item()
            if bad:
                errors.append(f"{bad} rows violate: {check.description}")
        return errors


def _non_negative(columns: Sequence[str]) -> tuple[Check, ...]:
    return tuple(Check(f"{c} >= 0", pl.col(c) >= 0) for c in columns)


_ON_MINUTE = Check(
    "minute_utc is a whole minute", pl.col("minute_utc").dt.truncate("1m") == pl.col("minute_utc")
)


# --- P2 events: data/events/<pair>/<date>.parquet ---------------------------------------

EVENTS = FrameContract(
    name="events",
    schema=pl.Schema({"ts_event": pl.Int64(), "side": pl.Int8(), "kind": EVENT_KIND_DTYPE}),
    key=(),
    checks=(
        Check("side is +1 or -1", pl.col("side").is_in([-1, 1])),
        Check("ts_event > 0", pl.col("ts_event") > 0),
        Check("ts_event is non-decreasing", pl.col("ts_event").diff().fill_null(0) >= 0),
    ),
)
"""P2 signed events for one pair and one session date.

* ``ts_event``: exchange timestamp (CME tag 60 / Nasdaq matching engine), int64 ns since
  the Unix epoch, UTC. Never ``ts_recv``.
* ``side``: +1 if the event moved the price/mid up, -1 if down.
* ``kind``: :class:`EventKind`; trigger kinds belong to the pair's trigger instrument,
  response kinds to its response instrument.

Rows are sorted by ``ts_event`` (ties allowed, e.g. a trade and a mid change at once).
"""


# --- P5 weather: data/weather/<date>.parquet --------------------------------------------

WEATHER_TIER2_COLUMNS: tuple[str, ...] = (
    "A_worst",
    "n_hops_out",
    "rain_primary",
    "frac_networks_impaired",
)
"""Columns that stay null until tier-2 tower chains exist."""

WEATHER_SENSITIVITY_COLUMNS: tuple[str, ...] = ("L25_wide", "L50_wide")
"""Pre-registered geometry-sensitivity labels on the ``corridor.sensitivity_buffer_km``
swath; secondary only, nullable until produced."""

WEATHER = FrameContract(
    name="weather",
    schema=pl.Schema(
        {
            "minute_utc": UTC_NS,
            # tier 1: corridor
            "Rmax_path": pl.Float64(),  # mm/h, maximum rain rate on the path
            "L25": pl.Float64(),  # km of path with rain > 25 mm/h
            "L50": pl.Float64(),  # km of path with rain > 50 mm/h
            "precip_type": PRECIP_TYPE_DTYPE,  # dominant PrecipFlag class on the path
            "hail_or_brightband": pl.Boolean(),  # radar likely overestimates rain
            "rain_secondary": pl.Boolean(),  # L25 > 10 km
            # sensitivity: same labels on the wider corridor buffer
            "L25_wide": pl.Float64(),
            "L50_wide": pl.Float64(),
            # tier 2: tower chains (null until built)
            "A_worst": pl.Float64(),  # dB, largest per-hop attenuation on any chain
            "n_hops_out": pl.Int32(),  # hops with A_h > outage_db
            "rain_primary": pl.Boolean(),  # any 11 GHz hop with A_h > outage_db
            "frac_networks_impaired": pl.Float64(),  # share of networks with >= 1 hop out
        }
    ),
    key=("minute_utc",),
    nullable=frozenset(WEATHER_TIER2_COLUMNS + WEATHER_SENSITIVITY_COLUMNS),
    checks=(
        _ON_MINUTE,
        *_non_negative(
            ["Rmax_path", "L25", "L50", "A_worst", "n_hops_out", "L25_wide", "L50_wide"]
        ),
        Check("L50 <= L25", pl.col("L50") <= pl.col("L25")),
        Check("L50_wide <= L25_wide", pl.col("L50_wide") <= pl.col("L25_wide")),
        Check(
            "frac_networks_impaired in [0, 1]",
            pl.col("frac_networks_impaired").is_between(0, 1),
        ),
    ),
)
"""P5 per-minute weather labels for one session date, computed from radar and geometry
only. One row per session minute; each minute takes the most recent 2-minute radar field."""


# --- P6 histograms: data/hist/<pair>/<date>.parquet --------------------------------------


def histogram_contract(n_bins: int) -> FrameContract:
    """P6 contract for a histogram grid of ``n_bins`` (use ``cfg.histogram.n_bins``).

    Wide layout, one row per (``pair``, ``minute_utc``, ``replicate``):

    * ``minute_utc``: minute containing the trigger.
    * ``replicate``: 0 is the full sample; 1..R are bootstrap replicates over triggers
      (each trigger weighted by an independent Poisson(1) draw, seeded from
      ``seeds.bootstrap``). R may be 0. P7 derives feature intervals from replicates.
    * ``n_triggers``: (weighted) trigger count in the minute.
    * ``counts``: signed response counts per lag bin; bin ``i`` covers
      ``[lag_min + i*bin, lag_min + (i+1)*bin)`` with lag = response ``ts_event`` -
      trigger ``ts_event``. Each response adds trigger ``side`` x response ``side``.
      Raw counts; the baseline is subtracted in P7.
    """
    if n_bins <= 0:
        raise ValueError("n_bins must be positive")
    return FrameContract(
        name="histograms",
        schema=pl.Schema(
            {
                "pair": PAIR_DTYPE,
                "minute_utc": UTC_NS,
                "replicate": pl.Int16(),
                "n_triggers": pl.Int32(),
                "counts": pl.Array(pl.Int32(), n_bins),
            }
        ),
        key=("pair", "minute_utc", "replicate"),
        checks=(_ON_MINUTE, *_non_negative(["replicate", "n_triggers"])),
    )


# --- P7 features: data/features/<date>.parquet -----------------------------------------

INTERVAL_FEATURES: tuple[str, ...] = (
    "slow_share",
    "slow_share_altbase",
    "t05",
    "t50",
    "t95",
    "peak_loc",
    "peak_height",
    "fwhm",
    "fast_count",
    "slow_count",
    "early_mass",
)
"""Features reported with bootstrap interval columns ``<name>_lo`` and ``<name>_hi``."""

FEATURES_WEATHER_COLUMNS: tuple[str, ...] = tuple(c for c in WEATHER.columns if c != "minute_utc")
"""P5 labels joined onto P7 by ``minute_utc``; null where radar is missing."""


def _feature_schema() -> pl.Schema:
    cols: dict[str, pl.DataType] = {
        "pair": PAIR_DTYPE,
        "minute_utc": UTC_NS,
        "session_date": pl.Date(),
        "n": pl.Int32(),
        "fallback": pl.Boolean(),
    }
    for name in INTERVAL_FEATURES:
        cols |= {name: pl.Float64(), f"{name}_lo": pl.Float64(), f"{name}_hi": pl.Float64()}
    cols |= {
        "realized_vol": pl.Float64(),
        "excluded": pl.Boolean(),
        "exclusion_kind": EXCLUSION_KIND_DTYPE,
    }
    cols |= {c: WEATHER.schema[c] for c in FEATURES_WEATHER_COLUMNS}
    return pl.Schema(cols)


FEATURES = FrameContract(
    name="features",
    schema=_feature_schema(),
    key=("pair", "minute_utc"),
    nullable=frozenset(
        {
            *(c for f in INTERVAL_FEATURES for c in (f, f"{f}_lo", f"{f}_hi")),
            "realized_vol",
            "exclusion_kind",
            *FEATURES_WEATHER_COLUMNS,
        }
    ),
    checks=(
        _ON_MINUTE,
        *_non_negative(["n", "realized_vol"]),
        *(
            Check(f"{f}_lo <= {f}_hi", pl.col(f"{f}_lo") <= pl.col(f"{f}_hi"))
            for f in INTERVAL_FEATURES
        ),
        Check(
            "t05 <= t50 <= t95", (pl.col("t05") <= pl.col("t50")) & (pl.col("t50") <= pl.col("t95"))
        ),
        Check(
            "exclusion_kind set iff excluded",
            pl.col("excluded") == pl.col("exclusion_kind").is_not_null(),
        ),
    ),
)
"""P7 per-minute features, one row per pair and trimmed-session minute.

* ``n``: trigger count in the minute. ``fallback`` is true when ``n`` was below
  ``features.min_triggers_per_min`` and the trailing exponentially weighted window of
  ``features.fallback_window_min`` minutes was used instead.
* ``slow_share``: baseline-subtracted response mass in ``slow_window_ms`` divided by mass
  in ``share_window_ms`` (primary outcome). ``slow_share_altbase``: the same with the
  pre-registered ``secondary.alt_baseline_ms`` baseline (secondary only).
  ``t05``/``t50``/``t95``: ms by which 5/50/95% of the 0-15 ms response has arrived.
  ``peak_loc`` (ms), ``peak_height``, ``fwhm`` (ms): fast mode.
  ``fast_count``/``slow_count``: absolute response mass in each window.
  ``early_mass``: response mass before the fast window. Null when undefined.
* ``realized_vol``: sqrt of the sum of squared ``matching.rv_sample_seconds`` log changes
  of the trigger instrument's top-of-book mid within the minute (PRECOMMIT.md), for
  matched-control terciles. Prices stay inside the pipeline.
* ``excluded``/``exclusion_kind``: minute falls in ``config/exclusions.csv``. Analysis
  must call :func:`drop_excluded` first.
* ``session_date``: the minute's date in ``session.tz``.
* Weather labels from :data:`WEATHER`, joined by ``minute_utc``.
"""


def drop_excluded(features: pl.DataFrame) -> pl.DataFrame:
    """Remove excluded minutes and the exclusion columns (FR-09: absent downstream of P7)."""
    return features.filter(~pl.col("excluded")).drop("excluded", "exclusion_kind")
