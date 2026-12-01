"""Typed access to ``config/project.yaml`` and ``config/exclusions.csv``.

This is the only module that reads configuration. Stages receive a validated
:class:`ProjectConfig` (usually via :mod:`pipeline.cli`) and never hard-code the values
it holds. All models are frozen and reject unknown keys, so a typo in the YAML fails
loudly instead of silently falling back to a default.

Path resolution for :func:`load_config`: explicit argument, then the
``RAIN_GAUGE_CONFIG`` environment variable, then ``config/project.yaml`` in the checkout.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from pipeline.paths import default_paths

CONFIG_ENV_VAR = "RAIN_GAUGE_CONFIG"

_US_PER_MS = 1000
_NS_PER_US = 1000

PositiveFloat = Annotated[float, Field(gt=0)]
PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
MsWindow = tuple[float, float]


class ConfigError(ValueError):
    """Raised when a config or exclusions file is missing, unparsable or invalid."""


class Outcome(StrEnum):
    """Kill-test outcome. Note: write ``"null"`` quoted in YAML; bare ``null`` means unset."""

    STRONG = "strong"
    PARTIAL = "partial"
    NULL = "null"


class _Model(BaseModel):
    """Base for all config models: immutable and strict about unknown keys."""

    model_config = ConfigDict(extra="forbid", frozen=True)


def _ms_to_us(ms: float) -> int:
    """Convert milliseconds to whole microseconds, rejecting sub-microsecond values."""
    us = round(ms * _US_PER_MS)
    if abs(us - ms * _US_PER_MS) > 1e-6:
        raise ValueError(f"{ms} ms is not a whole number of microseconds")
    return us


def _check_window(name: str, window: MsWindow) -> None:
    lo, hi = window
    if not lo < hi:
        raise ValueError(f"{name} must satisfy lo < hi, got {list(window)}")


# --- datasets -------------------------------------------------------------------------


class SymbolType(StrEnum):
    """Databento ``stype_in`` values this project uses."""

    RAW_SYMBOL = "raw_symbol"
    CONTINUOUS = "continuous"


_CONTINUOUS_RE = re.compile(r"^[A-Z0-9]+\.[cvn]\.\d+$")


class DatasetSpec(_Model):
    """A Databento dataset request. ``schema`` in YAML is exposed as ``record_schema``."""

    dataset: str = Field(min_length=1)
    record_schema: str = Field(alias="schema", min_length=1)
    stype_in: SymbolType
    symbols: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _symbols_match_stype(self) -> Self:
        if self.stype_in is SymbolType.CONTINUOUS:
            bad = [s for s in self.symbols if not _CONTINUOUS_RE.match(s)]
            if bad:
                raise ValueError(f"continuous symbols must look like ES.v.0, got {bad}")
        return self


class FuturesSpec(DatasetSpec):
    """Futures dataset plus the front-month roll rule."""

    roll: str = Field(min_length=1)


class DatasetsConfig(_Model):
    """Market data sources (P1)."""

    futures: FuturesSpec
    equities: DatasetSpec


# --- dates ----------------------------------------------------------------------------

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class DatesConfig(_Model):
    """Kill-test dates and held-out months. Filled by rule, never by hand."""

    killtest_storm: tuple[date, ...] = ()
    """Top 3 storm days by the radar rule, in rank order; the verdict uses only these."""
    killtest_dry: tuple[date, ...] = ()
    """Matched dry day for each entry of ``killtest_storm``, same order."""
    extended_storm: tuple[date, ...] = ()
    """Storm days ranked 4..K for the pre-registered extended sample (never the verdict)."""
    extended_dry: tuple[date, ...] = ()
    """Matched dry day for each entry of ``extended_storm``, same order."""
    heldout_months: tuple[str, ...] = ()

    @field_validator("killtest_storm", "killtest_dry", "extended_storm", "extended_dry")
    @classmethod
    def _unique_dates(cls, v: tuple[date, ...]) -> tuple[date, ...]:
        if len(set(v)) != len(v):
            raise ValueError("dates must be unique")
        return v

    @field_validator("heldout_months")
    @classmethod
    def _months(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = [m for m in v if not _MONTH_RE.match(m)]
        if bad:
            raise ValueError(f"heldout_months must be YYYY-MM, got {bad}")
        if len(set(v)) != len(v):
            raise ValueError("heldout_months must be unique")
        return v

    @model_validator(mode="after")
    def _disjoint(self) -> Self:
        groups = {
            "killtest_storm": self.killtest_storm,
            "killtest_dry": self.killtest_dry,
            "extended_storm": self.extended_storm,
            "extended_dry": self.extended_dry,
        }
        names = list(groups)
        for i, first in enumerate(names):
            for second in names[i + 1 :]:
                overlap = set(groups[first]) & set(groups[second])
                if overlap:
                    raise ValueError(f"dates in both {first} and {second}: {sorted(overlap)}")
        if len(self.extended_dry) > len(self.extended_storm):
            raise ValueError("extended_dry has more dates than extended_storm")
        heldout = set(self.heldout_months)
        leaked = [d for g in groups.values() for d in g if d.strftime("%Y-%m") in heldout]
        if leaked:
            raise ValueError(f"kill-test dates fall in held-out months: {sorted(leaked)}")
        return self

    def is_heldout(self, day: date) -> bool:
        """True if ``day`` lies in a held-out month that analysis must not read."""
        return day.strftime("%Y-%m") in self.heldout_months


# --- session --------------------------------------------------------------------------


class SessionConfig(_Model):
    """Regular trading session in exchange-local time, trimmed at both ends."""

    tz: str
    open: time
    close: time
    trim_minutes: NonNegativeInt

    @field_validator("tz")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {v!r}") from exc
        return v

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.open < self.close:
            raise ValueError("session open must be before close")
        if 2 * self.trim_minutes >= self.session_minutes:
            raise ValueError("trim_minutes removes the whole session")
        return self

    @property
    def zone(self) -> ZoneInfo:
        """The session time zone."""
        return ZoneInfo(self.tz)

    @property
    def session_minutes(self) -> int:
        """Untrimmed session length in minutes (390 for 09:30-16:00)."""
        start = datetime.combine(date.min, self.open)
        end = datetime.combine(date.min, self.close)
        return (end - start) // timedelta(minutes=1)

    @property
    def analysis_minutes(self) -> int:
        """Session length after trimming both ends (380 for the default config)."""
        return self.session_minutes - 2 * self.trim_minutes

    def bounds_utc(self, day: date, *, trimmed: bool = True) -> tuple[datetime, datetime]:
        """Return ``[start, end)`` of the session on ``day`` as UTC datetimes (DST-aware)."""
        trim = timedelta(minutes=self.trim_minutes if trimmed else 0)
        start = datetime.combine(day, self.open, tzinfo=self.zone) + trim
        end = datetime.combine(day, self.close, tzinfo=self.zone) - trim
        return start.astimezone(UTC), end.astimezone(UTC)

    def minutes_utc(self, day: date, *, trimmed: bool = True) -> pl.Series:
        """Return the session's minute starts as a ``minute_utc`` series (Datetime ns, UTC)."""
        start, end = self.bounds_utc(day, trimmed=trimmed)
        return pl.datetime_range(
            start,
            end - timedelta(minutes=1),
            interval="1m",
            time_unit="ns",
            time_zone="UTC",
            eager=True,
        ).alias("minute_utc")


# --- histogram and features -----------------------------------------------------------


class HistogramConfig(_Model):
    """Response-histogram lag grid (P6).

    Bin ``i`` covers the half-open lag interval ``[lag_min + i*bin, lag_min + (i+1)*bin)``.
    """

    lag_min_ms: float
    lag_max_ms: float
    bin_us: PositiveInt
    baseline_ms: MsWindow

    @model_validator(mode="after")
    def _grid(self) -> Self:
        _check_window("lag range", (self.lag_min_ms, self.lag_max_ms))
        _check_window("baseline_ms", self.baseline_ms)
        span = _ms_to_us(self.lag_max_ms) - _ms_to_us(self.lag_min_ms)
        if span % self.bin_us:
            raise ValueError(f"bin_us={self.bin_us} does not divide the lag range ({span} us)")
        self.check_aligned("baseline_ms", self.baseline_ms)
        return self

    @property
    def bin_ns(self) -> int:
        """Bin width in nanoseconds."""
        return self.bin_us * _NS_PER_US

    @property
    def lag_min_ns(self) -> int:
        """Lower edge of the first bin in nanoseconds."""
        return _ms_to_us(self.lag_min_ms) * _NS_PER_US

    @property
    def lag_max_ns(self) -> int:
        """Upper (exclusive) edge of the last bin in nanoseconds."""
        return _ms_to_us(self.lag_max_ms) * _NS_PER_US

    @property
    def n_bins(self) -> int:
        """Number of lag bins (400 for -5..15 ms at 50 us)."""
        return (self.lag_max_ns - self.lag_min_ns) // self.bin_ns

    def bin_index(self, lag_ms: float) -> int:
        """Index of the bin whose lower edge is ``lag_ms``; the edge must lie on the grid."""
        offset = _ms_to_us(lag_ms) - _ms_to_us(self.lag_min_ms)
        if offset % self.bin_us or not 0 <= offset <= self.n_bins * self.bin_us:
            raise ValueError(f"{lag_ms} ms is not a bin edge of the histogram grid")
        return offset // self.bin_us

    def bin_slice(self, window: MsWindow) -> slice:
        """Slice of bin indices covering the half-open ms ``window`` exactly."""
        return slice(self.bin_index(window[0]), self.bin_index(window[1]))

    def check_aligned(self, name: str, window: MsWindow) -> None:
        """Raise ``ValueError`` unless both window edges are bin edges of this grid."""
        try:
            self.bin_index(window[0])
            self.bin_index(window[1])
        except ValueError as exc:
            raise ValueError(f"{name} {list(window)} is not aligned to the histogram grid") from exc


class FeaturesConfig(_Model):
    """Per-minute feature windows (P7). ``slow_share`` = slow mass / (fast + slow) mass."""

    fast_window_ms: MsWindow
    slow_window_ms: MsWindow
    min_triggers_per_min: PositiveInt
    fallback_window_min: PositiveInt

    @model_validator(mode="after")
    def _windows(self) -> Self:
        _check_window("fast_window_ms", self.fast_window_ms)
        _check_window("slow_window_ms", self.slow_window_ms)
        if self.fast_window_ms[1] > self.slow_window_ms[0]:
            raise ValueError("fast_window_ms must end at or before slow_window_ms starts")
        return self

    @property
    def share_window_ms(self) -> MsWindow:
        """Denominator window of ``slow_share``: fast start to slow end (3.8-9.0 ms)."""
        return (self.fast_window_ms[0], self.slow_window_ms[1])


# --- geometry, weather, matching, kill test -------------------------------------------


class CorridorConfig(_Model):
    """Tier-1 corridor: great circle between two sites with a buffer."""

    from_: str = Field(alias="from", min_length=1)
    to: str = Field(min_length=1)
    buffer_km: PositiveFloat
    sensitivity_buffer_km: PositiveFloat
    """Wider buffer for the pre-registered geometry-sensitivity labels (``*_wide``)."""

    @model_validator(mode="after")
    def _wider(self) -> Self:
        if not self.sensitivity_buffer_km > self.buffer_km:
            raise ValueError("sensitivity_buffer_km must exceed buffer_km")
        return self


class WeatherConfig(_Model):
    """Weather labelling parameters (P5)."""

    bands_ghz: tuple[PositiveFloat, ...] = Field(min_length=1)
    outage_db: PositiveFloat
    l50_km_threshold: PositiveFloat
    l25_km_threshold: PositiveFloat
    """``rain_secondary`` threshold and the storm-rule fallback label."""
    min_storm_minutes: PositiveInt

    @field_validator("bands_ghz")
    @classmethod
    def _sorted_unique(cls, v: tuple[float, ...]) -> tuple[float, ...]:
        if list(v) != sorted(set(v)):
            raise ValueError("bands_ghz must be strictly increasing")
        return v


class MatchingConfig(_Model):
    """Matched-control rule: same minute of day on ``dry_days`` dry days within ``within_weeks``."""

    dry_days: PositiveInt
    within_weeks: PositiveInt
    vol_terciles: bool
    rv_sample_seconds: PositiveInt
    """``realized_vol`` = sqrt of the sum of squared log changes of the trigger
    instrument's top-of-book mid, sampled every ``rv_sample_seconds`` within the minute."""


class GoThresholds(_Model):
    """Go criteria (all must hold; either effect-size bound suffices)."""

    slow_share_pp: PositiveFloat
    t50_ms: PositiveFloat
    min_days_same_sign: PositiveInt
    p: float = Field(gt=0, lt=1)
    control_ratio_max: float = Field(gt=0, le=1)


class NoGoThresholds(_Model):
    """No-go criteria: both effects below these bounds."""

    slow_share_pp: PositiveFloat
    t50_ms: PositiveFloat


class NoGoInterval(_Model):
    """Interval for the no-go rule: percentile interval of a moving-block bootstrap of
    minutes within each storm/dry pair (rain and matched dry minutes resampled jointly)."""

    level: float = Field(gt=0, lt=1)
    block_minutes: PositiveInt
    resamples: PositiveInt


class WeakGoRule(_Model):
    """Operationalisation of the PRD's qualitative weak-go rule (subject to G1 sign-off).

    Applies when Go fails and, in the onset subset or the top dose bin, the pooled effect
    reaches the go magnitude with permutation p < ``p`` and control ratio below
    ``control_ratio_max``.
    """

    onset_minutes: PositiveInt
    """Onset window: the first minutes after a rain episode begins."""
    episode_gap_minutes: NonNegativeInt
    """Rain minutes separated by gaps of at most this many minutes form one episode."""
    dose_label: Literal["L50", "A_worst"]
    """Dose variable for the verdict (tier 1: L50; A_worst is reported once tier 2 exists)."""
    dose_quantile: float = Field(gt=0, lt=1)
    """Rain minutes at or above this quantile of ``dose_label`` form the top dose bin."""
    p: float = Field(gt=0, lt=1)
    control_ratio_max: float = Field(gt=0, le=1)


class KilltestConfig(_Model):
    """Pre-registered kill-test parameters; mirrored in PRECOMMIT.md."""

    permutations: PositiveInt
    go: GoThresholds
    nogo: NoGoThresholds
    nogo_interval: NoGoInterval
    weak_go: WeakGoRule

    @model_validator(mode="after")
    def _nogo_below_go(self) -> Self:
        if not self.nogo.slow_share_pp < self.go.slow_share_pp:
            raise ValueError("nogo.slow_share_pp must be below go.slow_share_pp")
        if not self.nogo.t50_ms < self.go.t50_ms:
            raise ValueError("nogo.t50_ms must be below go.t50_ms")
        if not self.go.p <= self.weak_go.p:
            raise ValueError("weak_go.p must not be stricter than go.p")
        return self


class Gate0Config(_Model):
    """Gate 0: the clear-day ES->SPY mode must fall in ``mode_window_ms``."""

    mode_window_ms: MsWindow
    review_margin_us: PositiveInt
    """A miss within this margin of the window, with a matching clock offset, goes to
    Abhay for review instead of stopping automatically."""

    @model_validator(mode="after")
    def _window(self) -> Self:
        _check_window("gate0.mode_window_ms", self.mode_window_ms)
        return self


class SecondaryConfig(_Model):
    """Pre-registered secondary and robustness analyses. They never change the verdict."""

    alt_baseline_ms: MsWindow
    """Alternative baseline that avoids the reverse SPY->ES mode near -4 ms."""
    K_extended: PositiveInt
    """Target number of storm/dry pairs for the extended sample."""
    K_min: PositiveInt
    """Smallest extended sample worth reporting (largest K >= K_min that fits the budget)."""
    leading_edge_bin_us: PositiveInt
    """Bin width for the fast-mode leading-edge shift analysis."""

    @model_validator(mode="after")
    def _ks(self) -> Self:
        _check_window("secondary.alt_baseline_ms", self.alt_baseline_ms)
        if self.K_min > self.K_extended:
            raise ValueError("secondary.K_min must not exceed K_extended")
        return self


class SeedsConfig(_Model):
    """Fixed random seeds."""

    bootstrap: NonNegativeInt
    permutation: NonNegativeInt
    model: NonNegativeInt


# --- root -----------------------------------------------------------------------------


class ProjectConfig(_Model):
    """The whole of ``config/project.yaml``."""

    datasets: DatasetsConfig
    budget_usd_ceiling: Annotated[float, Field(ge=0)] | None
    dates: DatesConfig
    session: SessionConfig
    histogram: HistogramConfig
    features: FeaturesConfig
    corridor: CorridorConfig
    weather: WeatherConfig
    matching: MatchingConfig
    killtest: KilltestConfig
    gate0: Gate0Config
    secondary: SecondaryConfig
    seeds: SeedsConfig
    outcome: Outcome | None

    @model_validator(mode="after")
    def _cross_section(self) -> Self:
        h = self.histogram
        h.check_aligned("features.fast_window_ms", self.features.fast_window_ms)
        h.check_aligned("features.slow_window_ms", self.features.slow_window_ms)
        if self.histogram.baseline_ms[1] > self.features.fast_window_ms[0]:
            raise ValueError("histogram.baseline_ms must end before features.fast_window_ms starts")
        h.check_aligned("secondary.alt_baseline_ms", self.secondary.alt_baseline_ms)
        if h.bin_us % self.secondary.leading_edge_bin_us:
            raise ValueError("secondary.leading_edge_bin_us must divide histogram.bin_us")
        fast_lo, fast_hi = self.features.fast_window_ms
        g_lo, g_hi = self.gate0.mode_window_ms
        if not fast_lo <= g_lo < g_hi <= fast_hi:
            raise ValueError("gate0.mode_window_ms must lie inside features.fast_window_ms")
        if self.secondary.K_min < self.killtest.go.min_days_same_sign:
            raise ValueError("secondary.K_min is below killtest.go.min_days_same_sign")
        n_ranked = len(self.dates.killtest_storm) + len(self.dates.extended_storm)
        if n_ranked > self.secondary.K_extended:
            raise ValueError("more storm days configured than secondary.K_extended")
        n_storm = len(self.dates.killtest_storm)
        if n_storm and n_storm < self.killtest.go.min_days_same_sign:
            raise ValueError("fewer kill-test storm days than killtest.go.min_days_same_sign")
        return self


def config_path(path: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the config path: argument, then ``$RAIN_GAUGE_CONFIG``, then the default."""
    if path is not None:
        return Path(path)
    env = os.environ.get(CONFIG_ENV_VAR)
    return Path(env) if env else default_paths().config_file


def load_config(path: str | os.PathLike[str] | None = None) -> ProjectConfig:
    """Read and validate the project config. Raises :class:`ConfigError` on any problem."""
    resolved = config_path(path)
    try:
        raw: Any = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {resolved}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {resolved}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{resolved}: top level must be a mapping")
    try:
        return ProjectConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{resolved}: {exc}") from exc


# --- exclusions -----------------------------------------------------------------------


class ExclusionKind(StrEnum):
    """Why a span of minutes is excluded (FR-09)."""

    RELEASE = "release"
    FOMC = "fomc"
    HALT = "halt"
    INCIDENT = "incident"
    OTHER = "other"


EXCLUSIONS_SCHEMA = pl.Schema(
    {
        "date": pl.Date(),
        "start_et": pl.Time(),
        "end_et": pl.Time(),
        "kind": pl.Enum([k.value for k in ExclusionKind]),
        "note": pl.String(),
    }
)
"""Schema of the frame returned by :func:`load_exclusions`. Null times mean the whole day."""


def load_exclusions(path: str | os.PathLike[str] | None = None) -> pl.DataFrame:
    """Read ``config/exclusions.csv`` (``#`` lines are comments) into ``EXCLUSIONS_SCHEMA``.

    Raises :class:`ConfigError` on a bad header, unknown ``kind``, unparsable value, a row
    with only one of ``start_et``/``end_et``, or ``start_et >= end_et``.
    """
    resolved = Path(path) if path is not None else default_paths().exclusions_file
    try:
        raw = pl.read_csv(resolved, comment_prefix="#", infer_schema=False)
    except (OSError, pl.exceptions.PolarsError) as exc:
        raise ConfigError(f"cannot read exclusions {resolved}: {exc}") from exc
    if raw.columns != EXCLUSIONS_SCHEMA.names():
        raise ConfigError(f"{resolved}: header must be {','.join(EXCLUSIONS_SCHEMA.names())}")
    try:
        df = raw.select(
            pl.col("date").str.to_date("%Y-%m-%d"),
            pl.col("start_et").str.to_time("%H:%M"),
            pl.col("end_et").str.to_time("%H:%M"),
            pl.col("kind").cast(EXCLUSIONS_SCHEMA["kind"]),
            pl.col("note").fill_null(""),
        )
    except pl.exceptions.PolarsError as exc:
        raise ConfigError(f"{resolved}: {exc}") from exc
    one_sided = df.filter(pl.col("start_et").is_null() != pl.col("end_et").is_null())
    if one_sided.height:
        raise ConfigError(f"{resolved}: start_et and end_et must both be set or both empty")
    if df.filter(pl.col("start_et") >= pl.col("end_et")).height:
        raise ConfigError(f"{resolved}: start_et must be before end_et")
    return df
