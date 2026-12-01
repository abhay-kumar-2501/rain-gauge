"""Tests for the polars stage contracts in pipeline.contracts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import polars as pl
import pytest
from hypothesis import given
from hypothesis import strategies as st

from pipeline.config import ExclusionKind, load_config
from pipeline.contracts import (
    EVENTS,
    EXCLUSION_KIND_DTYPE,
    FEATURES,
    FEATURES_WEATHER_COLUMNS,
    INTERVAL_FEATURES,
    REQUIRED_PAIRS,
    RESPONSE_KINDS,
    TRIGGER_KINDS,
    WEATHER,
    WEATHER_SENSITIVITY_COLUMNS,
    WEATHER_TIER2_COLUMNS,
    Check,
    ContractError,
    EventKind,
    FrameContract,
    Pair,
    drop_excluded,
    histogram_contract,
)

T0 = datetime(2024, 7, 10, 17, 0, tzinfo=UTC)


def _minutes(n: int) -> list[datetime]:
    return [T0 + timedelta(minutes=i) for i in range(n)]


# --- events ---------------------------------------------------------------------------


def _events(ts: list[int], side: list[int], kind: list[str]) -> pl.DataFrame:
    return pl.DataFrame({"ts_event": ts, "side": side, "kind": kind}, schema=EVENTS.schema)


def test_events_valid() -> None:
    df = _events([10, 10, 12], [1, -1, 1], ["trigger_trade", "trigger_mid", "response_bbo"])
    assert EVENTS.validate(df).equals(df)


def test_events_reorders_columns() -> None:
    df = _events([1], [1], ["response_trade"]).select("kind", "side", "ts_event")
    assert EVENTS.validate(df).columns == ["ts_event", "side", "kind"]


@given(st.lists(st.tuples(st.integers(1, 2**62), st.sampled_from([-1, 1])), max_size=50))
def test_events_accepts_any_sorted_signed_series(rows: list[tuple[int, int]]) -> None:
    rows = sorted(rows)
    df = _events([r[0] for r in rows], [r[1] for r in rows], ["response_bbo"] * len(rows))
    EVENTS.validate(df)


@pytest.mark.parametrize(
    ("df", "match"),
    [
        (_events([1, 2], [1, 0], ["trigger_trade"] * 2), "side is"),
        (_events([2, 1], [1, 1], ["trigger_trade"] * 2), "non-decreasing"),
        (_events([0], [1], ["trigger_trade"]), "ts_event > 0"),
        (_events([1], [1], ["trigger_trade"]).with_columns(pl.col("side").cast(pl.Int64)), "dtype"),
        (_events([1], [1], ["trigger_trade"]).drop("kind"), "missing columns"),
        (
            _events([1], [1], ["trigger_trade"]).with_columns(ts_recv=pl.lit(1)),
            "unexpected columns",
        ),
        (_events([1], [None], ["trigger_trade"]), "nulls"),  # type: ignore[list-item]
    ],
)
def test_events_invalid(df: pl.DataFrame, match: str) -> None:
    with pytest.raises(ContractError, match=match):
        EVENTS.validate(df)


def test_event_kinds_partition() -> None:
    assert set(EventKind) == TRIGGER_KINDS | RESPONSE_KINDS
    assert not TRIGGER_KINDS & RESPONSE_KINDS


def test_required_pairs() -> None:
    assert REQUIRED_PAIRS == (Pair.ES_SPY, Pair.ES_NQ)


# --- weather --------------------------------------------------------------------------


def _weather(**overrides: list[Any]) -> pl.DataFrame:
    n = 3
    cols: dict[str, list[Any]] = {
        "minute_utc": _minutes(n),
        "Rmax_path": [0.0, 60.0, 55.0][:n],
        "L25": [0.0, 20.0, 12.0][:n],
        "L50": [0.0, 11.0, 4.0][:n],
        "precip_type": ["none", "convective", "hail"][:n],
        "hail_or_brightband": [False, False, True][:n],
        "rain_secondary": [False, True, True][:n],
    }
    cols |= {c: [None] * n for c in WEATHER_TIER2_COLUMNS + WEATHER_SENSITIVITY_COLUMNS}
    cols |= overrides
    return pl.DataFrame(cols, schema=WEATHER.schema)


def test_weather_tier1_only_is_valid() -> None:
    WEATHER.validate(_weather())


def test_weather_tier2_filled_is_valid() -> None:
    WEATHER.validate(
        _weather(
            A_worst=[0.0, 41.0, 20.0],
            n_hops_out=[0, 2, 0],
            rain_primary=[False, True, False],
            frac_networks_impaired=[0.0, 0.25, 0.0],
        )
    )


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"L50": [0.0, 25.0, 4.0]}, "L50 <= L25"),
        ({"L25_wide": [0.0, 5.0, None], "L50_wide": [0.0, 9.0, None]}, "L50_wide <= L25_wide"),
        ({"Rmax_path": [-1.0, 60.0, 55.0]}, "Rmax_path >= 0"),
        ({"frac_networks_impaired": [0.0, 1.5, None]}, r"frac_networks_impaired in \[0, 1\]"),
        ({"minute_utc": [T0, T0, T0 + timedelta(minutes=1)]}, "duplicate"),
        ({"minute_utc": list(reversed(_minutes(3)))}, "not sorted"),
        ({"minute_utc": [T0 + timedelta(seconds=s) for s in (0, 90, 120)]}, "whole minute"),
        ({"L25": [0.0, None, 12.0]}, "nulls"),
    ],
)
def test_weather_invalid(overrides: dict[str, list[Any]], match: str) -> None:
    with pytest.raises(ContractError, match=match):
        WEATHER.validate(_weather(**overrides))


def test_weather_rejects_unknown_precip_type() -> None:
    with pytest.raises(pl.exceptions.InvalidOperationError):
        _weather(precip_type=["none", "drizzle", "hail"])


# --- histograms -------------------------------------------------------------------------


def test_histogram_contract_matches_config_grid() -> None:
    n_bins = load_config().histogram.n_bins
    contract = histogram_contract(n_bins)
    df = pl.DataFrame(
        {
            # Enum columns sort by category (declaration) order: es_spy before es_nq.
            "pair": ["es_spy", "es_spy", "es_nq"],
            "minute_utc": [T0, T0, T0],
            "replicate": [0, 1, 0],
            "n_triggers": [80, 120, 118],
            "counts": [[0] * n_bins, [1] * n_bins, [-1] * n_bins],
        },
        schema=contract.schema,
    )
    out = contract.validate(df)
    assert out.schema["counts"] == pl.Array(pl.Int32, n_bins)


def test_histogram_wrong_width_rejected() -> None:
    df = pl.DataFrame(
        {
            "pair": ["es_spy"],
            "minute_utc": [T0],
            "replicate": [0],
            "n_triggers": [1],
            "counts": [[0] * 3],
        },
        schema=histogram_contract(3).schema,
    )
    with pytest.raises(ContractError, match="counts"):
        histogram_contract(400).validate(df)


def test_histogram_needs_positive_bins() -> None:
    with pytest.raises(ValueError, match="positive"):
        histogram_contract(0)


# --- features ---------------------------------------------------------------------------


def _features(**overrides: list[Any]) -> pl.DataFrame:
    rows = 2
    cols: dict[str, list[Any]] = {name: [None] * rows for name in FEATURES.columns}
    cols |= {
        "pair": ["es_spy"] * rows,
        "minute_utc": _minutes(rows),
        "session_date": [date(2024, 7, 10)] * rows,
        "n": [120] * rows,
        "fallback": [False] * rows,
        "slow_share": [0.1] * rows,
        "slow_share_lo": [0.05] * rows,
        "slow_share_hi": [0.15] * rows,
        "t05": [3.9] * rows,
        "t50": [4.2] * rows,
        "t95": [7.0] * rows,
        "excluded": [False] * rows,
        "Rmax_path": [0.0] * rows,
        "L25": [0.0] * rows,
        "L50": [0.0] * rows,
        "precip_type": ["none"] * rows,
        "hail_or_brightband": [False] * rows,
        "rain_secondary": [False] * rows,
    }
    cols |= overrides
    return pl.DataFrame(cols, schema=FEATURES.schema)


def test_features_columns_follow_prd_names() -> None:
    for name in INTERVAL_FEATURES:
        assert {name, f"{name}_lo", f"{name}_hi"} <= set(FEATURES.columns)
    assert set(FEATURES_WEATHER_COLUMNS) <= set(FEATURES.columns)
    assert {"pair", "minute_utc", "n", "excluded", "realized_vol"} <= set(FEATURES.columns)


def test_features_valid_and_drop_excluded() -> None:
    df = FEATURES.validate(_features(excluded=[False, True], exclusion_kind=[None, "release"]))
    kept = drop_excluded(df)
    assert kept.height == 1
    assert "excluded" not in kept.columns
    assert "exclusion_kind" not in kept.columns


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"slow_share_lo": [0.2, 0.05]}, "slow_share_lo <= slow_share_hi"),
        ({"t05": [4.5, 3.9]}, "t05 <= t50 <= t95"),
        ({"excluded": [True, False]}, "exclusion_kind set iff excluded"),
        ({"exclusion_kind": ["fomc", None]}, "exclusion_kind set iff excluded"),
        ({"n": [-1, 1]}, "n >= 0"),
        ({"pair": ["es_nq", "es_spy"]}, "not sorted"),
        ({"minute_utc": [T0, T0]}, "duplicate"),
    ],
)
def test_features_invalid(overrides: dict[str, list[Any]], match: str) -> None:
    with pytest.raises(ContractError, match=match):
        FEATURES.validate(_features(**overrides))


def test_exclusion_kinds_match_config() -> None:
    assert pl.Enum([k.value for k in ExclusionKind]) == EXCLUSION_KIND_DTYPE


# --- FrameContract itself ---------------------------------------------------------------


def test_contract_rejects_unknown_key_columns() -> None:
    with pytest.raises(ValueError, match="unknown columns"):
        FrameContract(name="x", schema=pl.Schema({"a": pl.Int64()}), key=("b",))


def test_contract_empty_frame_validates() -> None:
    contract = FrameContract(
        name="x",
        schema=pl.Schema({"a": pl.Int64()}),
        key=("a",),
        checks=(Check("a > 0", pl.col("a") > 0),),
    )
    assert contract.validate(contract.empty()).height == 0
    for c in (EVENTS, WEATHER, FEATURES, histogram_contract(4)):
        c.validate(c.empty())
