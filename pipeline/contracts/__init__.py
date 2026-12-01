"""Shared data contracts between pipeline stages and with the site.

Import from here, not from the submodules:

* table contracts (polars): :data:`EVENTS` (P2), :data:`WEATHER` (P5),
  :func:`histogram_contract` (P6), :data:`FEATURES` (P7);
* vocabularies: :class:`Pair`, :class:`EventKind`, :class:`PrecipType`;
* site artifacts (JSON Schema): :class:`SiteArtifact`, :func:`validate_artifact`.
"""

from pipeline.contracts.frames import (
    EVENT_KIND_DTYPE,
    EVENTS,
    EXCLUSION_KIND_DTYPE,
    FEATURES,
    FEATURES_WEATHER_COLUMNS,
    INTERVAL_FEATURES,
    PAIR_DTYPE,
    PRECIP_TYPE_DTYPE,
    REQUIRED_PAIRS,
    RESPONSE_KINDS,
    TRIGGER_KINDS,
    UTC_NS,
    WEATHER,
    WEATHER_SENSITIVITY_COLUMNS,
    WEATHER_TIER2_COLUMNS,
    Check,
    ContractError,
    EventKind,
    FrameContract,
    Pair,
    PrecipType,
    drop_excluded,
    histogram_contract,
)
from pipeline.contracts.site import (
    SITE_SCHEMA_VERSION,
    SiteArtifact,
    load_schema,
    validate_artifact,
)

__all__ = [
    "EVENTS",
    "EVENT_KIND_DTYPE",
    "EXCLUSION_KIND_DTYPE",
    "FEATURES",
    "FEATURES_WEATHER_COLUMNS",
    "INTERVAL_FEATURES",
    "PAIR_DTYPE",
    "PRECIP_TYPE_DTYPE",
    "REQUIRED_PAIRS",
    "RESPONSE_KINDS",
    "SITE_SCHEMA_VERSION",
    "TRIGGER_KINDS",
    "UTC_NS",
    "WEATHER",
    "WEATHER_SENSITIVITY_COLUMNS",
    "WEATHER_TIER2_COLUMNS",
    "Check",
    "ContractError",
    "EventKind",
    "FrameContract",
    "Pair",
    "PrecipType",
    "SiteArtifact",
    "drop_excluded",
    "histogram_contract",
    "load_schema",
    "validate_artifact",
]
