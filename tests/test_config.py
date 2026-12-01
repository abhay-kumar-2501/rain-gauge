"""Tests for pipeline.config: loading, validation, derived values and exclusions."""

from __future__ import annotations

import copy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from pipeline.config import (
    CONFIG_ENV_VAR,
    ConfigError,
    Outcome,
    ProjectConfig,
    SymbolType,
    load_config,
    load_exclusions,
)
from pipeline.paths import REPO_ROOT


@pytest.fixture
def raw() -> dict[str, Any]:
    """The committed config as a plain mapping, for mutation in tests."""
    data: dict[str, Any] = yaml.safe_load((REPO_ROOT / "config" / "project.yaml").read_text())
    return data


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "project.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_committed_config_loads() -> None:
    cfg = load_config()
    assert cfg.datasets.futures.dataset == "GLBX.MDP3"
    assert cfg.datasets.futures.record_schema == "mbp-1"
    assert cfg.datasets.futures.stype_in is SymbolType.CONTINUOUS
    assert cfg.datasets.futures.symbols == ("ES.v.0", "NQ.v.0")
    assert cfg.datasets.equities.stype_in is SymbolType.RAW_SYMBOL
    assert cfg.datasets.equities.symbols == ("SPY",)
    assert cfg.corridor.from_ == "Aurora_IL"
    assert cfg.corridor.sensitivity_buffer_km == 25
    assert cfg.budget_usd_ceiling == 50
    assert cfg.gate0.mode_window_ms == (3.9, 4.6)
    assert cfg.secondary.K_extended == 6
    assert cfg.histogram.bin_slice(cfg.secondary.alt_baseline_ms) == slice(32, 88)
    # The committed outcome is written by `make killtest --write-outcome`, so it is not
    # asserted here; test_outcome_unset covers the unset case on a temp config.
    assert cfg.killtest.permutations == 5000


def test_derived_histogram_values() -> None:
    cfg = load_config()
    h = cfg.histogram
    assert h.n_bins == 400
    assert h.bin_ns == 50_000
    assert (h.lag_min_ns, h.lag_max_ns) == (-5_000_000, 15_000_000)
    assert h.bin_index(-5) == 0
    assert h.bin_index(15) == 400
    assert h.bin_slice(cfg.features.fast_window_ms) == slice(176, 210)
    assert h.bin_slice(cfg.features.slow_window_ms) == slice(210, 280)
    assert h.bin_slice(h.baseline_ms) == slice(0, 100)
    assert cfg.features.share_window_ms == (3.8, 9.0)
    with pytest.raises(ValueError, match="not a bin edge"):
        h.bin_index(4.01)


def test_env_var_overrides_path(
    tmp_path: Path, raw: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    raw["killtest"]["permutations"] = 7
    monkeypatch.setenv(CONFIG_ENV_VAR, str(_write(tmp_path, raw)))
    assert load_config().killtest.permutations == 7


def test_explicit_path_beats_env(
    tmp_path: Path, raw: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CONFIG_ENV_VAR, str(tmp_path / "missing.yaml"))
    assert load_config(REPO_ROOT / "config" / "project.yaml").killtest.permutations == 5000


def test_outcome_unset(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["outcome"] = None
    assert load_config(_write(tmp_path, raw)).outcome is None


def test_outcome_values(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["outcome"] = "null"
    assert load_config(_write(tmp_path, raw)).outcome is Outcome.NULL
    raw["outcome"] = "maybe"
    with pytest.raises(ConfigError, match="outcome"):
        load_config(_write(tmp_path, raw))


def test_dates_parse(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["dates"] = {
        "killtest_storm": ["2024-07-10", "2024-07-16", "2024-08-06"],
        "killtest_dry": ["2024-07-17"],
        "heldout_months": ["2024-09"],
    }
    cfg = load_config(_write(tmp_path, raw))
    assert cfg.dates.killtest_storm[0] == date(2024, 7, 10)
    assert cfg.dates.is_heldout(date(2024, 9, 3))
    assert not cfg.dates.is_heldout(date(2024, 8, 3))


def _set(data: dict[str, Any], dotted: str, value: object) -> dict[str, Any]:
    out = copy.deepcopy(data)
    *parents, leaf = dotted.split(".")
    node = out
    for key in parents:
        node = node[key]
    node[leaf] = value
    return out


@pytest.mark.parametrize(
    ("dotted", "value", "match"),
    [
        ("histogram.bin_us", 30, "does not divide"),
        ("histogram.lag_min_ms", 20, "lo < hi"),
        ("histogram.baseline_ms", [0, -5], "lo < hi"),
        ("features.fast_window_ms", [3.81, 5.5], "not aligned"),
        ("features.slow_window_ms", [5.0, 9.0], "fast_window_ms must end"),
        ("features.slow_window_ms", [9.0, 5.5], "lo < hi"),
        ("session.tz", "Mars/Olympus", "unknown time zone"),
        ("session.close", "09:00", "open must be before close"),
        ("session.trim_minutes", 200, "whole session"),
        ("killtest.nogo.slow_share_pp", 12, "nogo.slow_share_pp"),
        ("killtest.nogo.t50_ms", 0.3, "nogo.t50_ms"),
        ("killtest.go.p", 1.5, "p"),
        ("weather.bands_ghz", [11, 6], "strictly increasing"),
        ("budget_usd_ceiling", -1, "budget_usd_ceiling"),
        ("dates.heldout_months", ["2024-13"], "YYYY-MM"),
        ("dates.killtest_storm", ["2024-07-10"], "min_days_same_sign"),
        ("seeds.extra", 1, "extra"),
        ("datasets.futures.symbols", ["ES"], "continuous symbols"),
        ("datasets.futures.stype_in", "parent", "stype_in"),
        ("corridor.sensitivity_buffer_km", 10, "sensitivity_buffer_km"),
        ("gate0.mode_window_ms", [3.5, 4.6], "inside features.fast_window_ms"),
        ("gate0.mode_window_ms", [4.6, 3.9], "lo < hi"),
        ("secondary.alt_baseline_ms", [-3.41, -0.6], "not aligned"),
        ("secondary.leading_edge_bin_us", 7, "must divide"),
        ("secondary.K_min", 7, "K_min must not exceed"),
        ("secondary.K_min", 1, "below killtest.go.min_days_same_sign"),
        ("dates.extended_storm", ["2024-07-10"] * 2, "unique"),
        ("killtest.weak_go.p", 0.001, "weak_go.p must not be stricter"),
        ("killtest.weak_go.dose_label", "Rmax_path", "dose_label"),
        ("killtest.weak_go.dose_quantile", 1.0, "dose_quantile"),
        ("killtest.nogo_interval.level", 95, "level"),
        ("matching.rv_sample_seconds", 0, "rv_sample_seconds"),
    ],
)
def test_invalid_configs_rejected(
    tmp_path: Path, raw: dict[str, Any], dotted: str, value: object, match: str
) -> None:
    with pytest.raises(ConfigError, match=match):
        load_config(_write(tmp_path, _set(raw, dotted, value)))


def test_overlapping_and_heldout_dates_rejected(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["dates"]["killtest_storm"] = ["2024-07-10", "2024-07-11"]
    raw["dates"]["killtest_dry"] = ["2024-07-10"]
    with pytest.raises(ConfigError, match="both killtest_storm and killtest_dry"):
        load_config(_write(tmp_path, raw))
    raw["dates"]["killtest_dry"] = ["2024-07-17"]
    raw["dates"]["heldout_months"] = ["2024-07"]
    with pytest.raises(ConfigError, match="held-out months"):
        load_config(_write(tmp_path, raw))


def test_extended_dates(tmp_path: Path, raw: dict[str, Any]) -> None:
    storm = ["2024-07-10", "2024-07-16", "2024-08-06"]
    raw["dates"]["killtest_storm"] = storm
    raw["dates"]["extended_storm"] = ["2024-08-07", "2024-08-08", "2024-08-09"]
    cfg = load_config(_write(tmp_path, raw))
    assert len(cfg.dates.extended_storm) == 3
    raw["dates"]["extended_storm"].append("2024-08-12")
    with pytest.raises(ConfigError, match="K_extended"):
        load_config(_write(tmp_path, raw))
    raw["dates"]["extended_storm"] = ["2024-07-10"]
    with pytest.raises(ConfigError, match="both killtest_storm and extended_storm"):
        load_config(_write(tmp_path, raw))
    raw["dates"]["extended_storm"] = []
    raw["dates"]["extended_dry"] = ["2024-07-17"]
    with pytest.raises(ConfigError, match="more dates than extended_storm"):
        load_config(_write(tmp_path, raw))


def test_missing_and_malformed_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("- just\n- a list\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(bad)
    bad.write_text("key: [unclosed\n")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(bad)


def test_models_are_frozen() -> None:
    cfg = load_config()
    with pytest.raises(ValueError, match="frozen"):
        cfg.seeds.bootstrap = 1  # type: ignore[misc]
    assert isinstance(cfg, ProjectConfig)


# --- session and timezones (FR-10) ----------------------------------------------------


@pytest.mark.parametrize(
    ("day", "start", "end"),
    [
        # 2024-03-10 is the US spring-forward switch: EST (UTC-5) before, EDT (UTC-4) after.
        (
            date(2024, 3, 8),
            datetime(2024, 3, 8, 14, 35, tzinfo=UTC),
            datetime(2024, 3, 8, 20, 55, tzinfo=UTC),
        ),
        (
            date(2024, 3, 11),
            datetime(2024, 3, 11, 13, 35, tzinfo=UTC),
            datetime(2024, 3, 11, 19, 55, tzinfo=UTC),
        ),
        # 2024-11-03 is the fall-back switch.
        (
            date(2024, 11, 1),
            datetime(2024, 11, 1, 13, 35, tzinfo=UTC),
            datetime(2024, 11, 1, 19, 55, tzinfo=UTC),
        ),
        (
            date(2024, 11, 4),
            datetime(2024, 11, 4, 14, 35, tzinfo=UTC),
            datetime(2024, 11, 4, 20, 55, tzinfo=UTC),
        ),
    ],
)
def test_session_bounds_across_dst(day: date, start: datetime, end: datetime) -> None:
    session = load_config().session
    assert session.bounds_utc(day) == (start, end)


def test_session_minutes() -> None:
    session = load_config().session
    assert session.session_minutes == 390
    assert session.analysis_minutes == 380
    minutes = session.minutes_utc(date(2024, 7, 1))
    assert minutes.len() == 380
    assert minutes.name == "minute_utc"
    assert minutes[0] == datetime(2024, 7, 1, 13, 35, tzinfo=UTC)
    assert session.minutes_utc(date(2024, 7, 1), trimmed=False).len() == 390


# --- exclusions ------------------------------------------------------------------------

_HEADER = "date,start_et,end_et,kind,note\n"


def test_committed_exclusions_parse() -> None:
    df = load_exclusions()
    assert df.columns == ["date", "start_et", "end_et", "kind", "note"]


def test_exclusions_rows(tmp_path: Path) -> None:
    path = tmp_path / "ex.csv"
    path.write_text(
        "# comment\n" + _HEADER + "2024-07-03,09:58,10:02,release,ISM\n2024-07-31,,,fomc,\n"
    )
    df = load_exclusions(path)
    assert df.height == 2
    assert df["kind"].to_list() == ["release", "fomc"]
    assert df["start_et"][1] is None
    assert df["note"][1] == ""


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("2024-07-03,09:58,10:02,storm,x\n", "ex.csv"),
        ("2024-07-03,09:58,,release,x\n", "both be set"),
        ("2024-07-03,10:02,09:58,release,x\n", "before end_et"),
        ("07/03/2024,09:58,10:02,release,x\n", "ex.csv"),
    ],
)
def test_exclusions_invalid(tmp_path: Path, body: str, match: str) -> None:
    path = tmp_path / "ex.csv"
    path.write_text(_HEADER + body)
    with pytest.raises(ConfigError, match=match):
        load_exclusions(path)


def test_exclusions_bad_header(tmp_path: Path) -> None:
    path = tmp_path / "ex.csv"
    path.write_text("day,kind\n")
    with pytest.raises(ConfigError, match="header"):
        load_exclusions(path)
