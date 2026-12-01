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
    }
    assert block["matching"] == cfg.matching.model_dump()


def test_seeds_match_config(block: dict[str, Any], cfg: ProjectConfig) -> None:
    assert block["seeds"] == {
        "bootstrap": cfg.seeds.bootstrap,
        "permutation": cfg.seeds.permutation,
    }


def test_gate0_window_inside_fast_window(block: dict[str, Any], cfg: ProjectConfig) -> None:
    lo, hi = block["gate0"]["mode_window_ms"]
    fast_lo, fast_hi = cfg.features.fast_window_ms
    assert fast_lo <= lo < hi <= fast_hi


def _fmt(x: float) -> str:
    return f"{x:g}"


def test_human_table_states_config_values(cfg: ProjectConfig) -> None:
    text = PRECOMMIT.read_text(encoding="utf-8")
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
    ):
        assert phrase in text, phrase
