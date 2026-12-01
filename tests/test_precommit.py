"""PRECOMMIT.md must never drift from config/project.yaml."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from pipeline.config import ProjectConfig, load_config
from pipeline.paths import REPO_ROOT

PRECOMMIT = REPO_ROOT / "PRECOMMIT.md"
_BLOCK = re.compile(r"<!-- precommit:yaml[^>]*-->\s*```yaml\n(.*?)```", re.DOTALL)


@pytest.fixture(scope="module")
def block() -> dict[str, Any]:
    matches = _BLOCK.findall(PRECOMMIT.read_text(encoding="utf-8"))
    assert len(matches) == 1, "PRECOMMIT.md needs exactly one precommit:yaml block"
    data: dict[str, Any] = yaml.safe_load(matches[0])
    return data


@pytest.fixture(scope="module")
def cfg() -> ProjectConfig:
    return load_config(REPO_ROOT / "config" / "project.yaml")


def test_outcomes(block: dict[str, Any]) -> None:
    assert block["primary_outcome"] == "slow_share"
    assert block["secondary_outcome"] == "t50"


def test_killtest_matches_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["killtest"] == cfg.killtest.model_dump()


def test_features_and_histogram_match_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["features"] == cfg.features.model_dump(mode="json")
    assert block["histogram"] == cfg.histogram.model_dump(mode="json")


def test_selection_and_matching_match_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["storm_selection"] == {
        "l50_km_threshold": cfg.weather.l50_km_threshold,
        "min_storm_minutes": cfg.weather.min_storm_minutes,
        "fallback_l25_km_threshold": cfg.weather.l25_km_threshold,
    }
    assert block["matching"] == cfg.matching.model_dump()


def test_seeds_match_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["seeds"] == {
        "bootstrap": cfg.seeds.bootstrap,
        "permutation": cfg.seeds.permutation,
    }


def test_gate0_matches_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["gate0"] == cfg.gate0.model_dump(mode="json")


def test_secondary_matches_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["secondary"] == {
        **cfg.secondary.model_dump(mode="json"),
        "sensitivity_buffer_km": cfg.corridor.sensitivity_buffer_km,
    }
    assert block["budget_usd_ceiling"] == cfg.budget_usd_ceiling


def test_block_covers_every_preregistered_key(block: dict[str, Any]) -> None:
    assert set(block) == {
        "primary_outcome",
        "secondary_outcome",
        "features",
        "histogram",
        "gate0",
        "storm_selection",
        "matching",
        "killtest",
        "seeds",
        "secondary",
        "budget_usd_ceiling",
    }


def _fmt(x: float) -> str:
    """Format a number as the prose does (typographic minus sign)."""
    return f"{x:g}".replace("-", "\N{MINUS SIGN}")


def test_human_table_states_config_values(cfg: ProjectConfig) -> None:
    text = " ".join(PRECOMMIT.read_text(encoding="utf-8").split())  # ignore line wrapping
    go, nogo = cfg.killtest.go, cfg.killtest.nogo
    for phrase in (
        f"up ≥ {_fmt(go.slow_share_pp)} percentage points",
        f"up ≥ {_fmt(go.t50_ms)} ms",
        f"≥ {go.min_days_same_sign} of 3 storm days",
        f"pooled p < {_fmt(go.p)}",
        f"({_fmt(go.control_ratio_max)}) of main",
        f"under {_fmt(nogo.t50_ms)} ms",
        f"under {_fmt(nogo.slow_share_pp)} points",
        f"**{cfg.killtest.permutations:,}** rotations",
        f"**{_fmt(cfg.gate0.mode_window_ms[0])} and {_fmt(cfg.gate0.mode_window_ms[1])} ms**",
        f"within **{cfg.gate0.review_margin_us} µs**",
        f"K = **{cfg.secondary.K_extended}**",
        f"K ≥ **{cfg.secondary.K_min}**",
        f"**{cfg.secondary.leading_edge_bin_us} µs** bins",
        f"**±{_fmt(cfg.corridor.sensitivity_buffer_km)} km** corridor buffer",
        f"(**${_fmt(cfg.budget_usd_ceiling or 0)}**)",
        "**{} to {} ms**".format(*map(_fmt, cfg.secondary.alt_baseline_ms)),
        f"p < **{_fmt(cfg.killtest.weak_go.p)}**",
        f"control ratio < **{_fmt(cfg.killtest.weak_go.control_ratio_max)}**",
        f"first **{cfg.killtest.weak_go.onset_minutes} minutes**",
        f"at most **{cfg.killtest.weak_go.episode_gap_minutes} minutes**",
        f"quantile ≥ **{_fmt(cfg.killtest.weak_go.dose_quantile)}**",
        f"of `{cfg.killtest.weak_go.dose_label}`",
        f"**{_fmt(cfg.killtest.nogo_interval.level * 100)}%** percentile interval",
        f"**{cfg.killtest.nogo_interval.block_minutes}-minute** blocks",
        f"**{cfg.killtest.nogo_interval.resamples:,}** resamples",
        f"squared **{cfg.matching.rv_sample_seconds}-second** log changes",
        "**Gate 0 → Go → Weak go → No-go → inconclusive.**",
    ):
        assert phrase in text, phrase
