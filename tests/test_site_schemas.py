"""Tests for the site artifact JSON Schemas in schemas/site/ and their examples."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from pipeline.contracts import (
    SITE_SCHEMA_VERSION,
    ContractError,
    Pair,
    SiteArtifact,
    load_schema,
    validate_artifact,
)
from pipeline.contracts.site import SCHEMAS_DIR

EXAMPLES_DIR = SCHEMAS_DIR / "examples"
ARTIFACTS = list(SiteArtifact)


def _example(artifact: SiteArtifact) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES_DIR / f"{artifact.value}.example.json").read_text())
    return data


def test_one_schema_and_example_per_artifact() -> None:
    schemas = {p.name for p in SCHEMAS_DIR.glob("*.schema.json")}
    examples = {p.name for p in EXAMPLES_DIR.glob("*.example.json")}
    assert schemas == {f"{a.value}.schema.json" for a in ARTIFACTS}
    assert examples == {f"{a.value}.example.json" for a in ARTIFACTS}


@pytest.mark.parametrize("artifact", ARTIFACTS, ids=str)
def test_schema_is_valid_draft_2020_12(artifact: SiteArtifact) -> None:
    schema = load_schema(artifact)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize("artifact", ARTIFACTS, ids=str)
def test_schema_requires_version_and_commit(artifact: SiteArtifact) -> None:
    schema = load_schema(artifact)
    assert {"schema_version", "pipeline_commit"} <= set(schema["required"])
    assert schema["$defs"]["schemaVersion"]["const"] == SITE_SCHEMA_VERSION
    assert schema["additionalProperties"] is False


def test_shared_defs_are_identical_across_schemas() -> None:
    seen: dict[str, Any] = {}
    for artifact in ARTIFACTS:
        for name, definition in load_schema(artifact)["$defs"].items():
            assert seen.setdefault(name, definition) == definition, f"$defs/{name} drifted"


def test_pair_enums_match_python() -> None:
    expected = sorted(p.value for p in Pair)
    for artifact in (SiteArtifact.SERIES, SiteArtifact.QUANT):
        text = artifact.schema_file.read_text()
        for value in expected:
            assert f'"{value}"' in text


@pytest.mark.parametrize("artifact", ARTIFACTS, ids=str)
def test_example_validates(artifact: SiteArtifact) -> None:
    validate_artifact(artifact, _example(artifact))


@pytest.mark.parametrize("artifact", ARTIFACTS, ids=str)
def test_missing_commit_rejected(artifact: SiteArtifact) -> None:
    doc = _example(artifact)
    del doc["pipeline_commit"]
    with pytest.raises(ContractError, match="pipeline_commit"):
        validate_artifact(artifact, doc)


def test_wrong_schema_version_rejected() -> None:
    doc = _example(SiteArtifact.VERDICT)
    doc["schema_version"] = SITE_SCHEMA_VERSION + 1
    with pytest.raises(ContractError, match="schema_version"):
        validate_artifact(SiteArtifact.VERDICT, doc)


def test_headline_number_needs_interval_and_n() -> None:
    doc = _example(SiteArtifact.VERDICT)
    for field in ("interval", "n"):
        broken = copy.deepcopy(doc)
        del broken["killtest"]["slow_share_pp"][field]
        with pytest.raises(ContractError, match=field):
            validate_artifact(SiteArtifact.VERDICT, broken)
    broken = copy.deepcopy(doc)
    broken["headline"]["late_share_pct"]["interval"] = [1.0]
    with pytest.raises(ContractError):
        validate_artifact(SiteArtifact.VERDICT, broken)


def _retag(storms: list[dict[str, Any]], index: int, tag: str, kind: str = "storm") -> None:
    storms[index]["verdict_tag"] = tag
    storms[index]["kind"] = kind


def test_storms_requires_two_no_effect() -> None:
    doc = _example(SiteArtifact.STORMS)
    storms = doc["storms"]
    no_effect = [i for i, s in enumerate(storms) if s["verdict_tag"] == "no_effect"]
    for i in no_effect[1:]:
        _retag(storms, i, "clear_shift")
    with pytest.raises(ContractError, match="Too few items"):
        validate_artifact(SiteArtifact.STORMS, doc)


def test_storms_requires_a_dry_day() -> None:
    doc = _example(SiteArtifact.STORMS)
    for i, s in enumerate(doc["storms"]):
        if s["kind"] == "dry":
            _retag(doc["storms"], i, "no_effect")
    with pytest.raises(ContractError, match="does not contain"):
        validate_artifact(SiteArtifact.STORMS, doc)


def test_storms_dry_kind_and_tag_agree() -> None:
    doc = _example(SiteArtifact.STORMS)
    dry = next(s for s in doc["storms"] if s["kind"] == "dry")
    dry["verdict_tag"] = "no_effect"
    with pytest.raises(ContractError):
        validate_artifact(SiteArtifact.STORMS, doc)


def test_storms_exactly_one_featured() -> None:
    doc = _example(SiteArtifact.STORMS)
    for s in doc["storms"][:2]:
        s["featured"] = True
    with pytest.raises(ContractError, match="Too many items"):
        validate_artifact(SiteArtifact.STORMS, doc)


def test_storms_count_bounds() -> None:
    doc = _example(SiteArtifact.STORMS)
    doc["storms"] = doc["storms"][:7]
    with pytest.raises(ContractError):
        validate_artifact(SiteArtifact.STORMS, doc)


def test_game_needs_four_storm_rounds() -> None:
    doc = _example(SiteArtifact.GAME)
    doc["rounds"][0]["answer"] = not doc["rounds"][0]["answer"]
    with pytest.raises(ContractError):
        validate_artifact(SiteArtifact.GAME, doc)


@pytest.mark.parametrize(
    ("artifact", "kwargs", "expected"),
    [
        (SiteArtifact.VERDICT, {}, "verdict.json"),
        (SiteArtifact.SERIES, {"storm_id": "2024-07-10"}, "storms/2024-07-10/series.json"),
        (SiteArtifact.QUANT, {"name": "5_l50-10km_all"}, "quant/5_l50-10km_all.json"),
    ],
)
def test_relpaths(artifact: SiteArtifact, kwargs: dict[str, str], expected: str) -> None:
    assert artifact.relpath(**kwargs) == expected


def test_relpath_requires_placeholders() -> None:
    with pytest.raises(ValueError, match="storm_id"):
        SiteArtifact.LINKS.relpath()
    with pytest.raises(ValueError, match="name"):
        SiteArtifact.QUANT.relpath()


def test_schema_files_exist() -> None:
    for artifact in ARTIFACTS:
        assert isinstance(artifact.schema_file, Path)
        assert artifact.schema_file.is_file()
