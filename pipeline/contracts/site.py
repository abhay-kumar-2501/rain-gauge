"""Site artifact contracts: the JSON files P9 writes into ``site/static/data/``.

The JSON Schemas in ``schemas/site/`` are the source of truth, shared with the site
build. This module maps each artifact to its schema and relative path, and validates
documents before the exporter writes them.
"""

from __future__ import annotations

import json
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from pipeline.contracts.frames import ContractError
from pipeline.paths import REPO_ROOT, Paths

SITE_SCHEMA_VERSION = 1
"""Value of ``schema_version`` in every site JSON file; bump on a breaking change."""

SCHEMAS_DIR = Paths(REPO_ROOT).site_schemas_dir
"""Schemas are code: always read from this checkout, whatever ``RAIN_GAUGE_ROOT`` says."""


class SiteArtifact(StrEnum):
    """Every JSON artifact the site reads. The value names ``<value>.schema.json``."""

    VERDICT = "verdict"
    STORMS = "storms"
    LINKS = "links"
    SERIES = "series"
    NOTES = "notes"
    QUANT = "quant"
    QUANT_INDEX = "quant_index"
    ALLSTORMS = "allstorms"
    GAME = "game"
    ATTENUATION = "attenuation"

    @property
    def relpath_template(self) -> str:
        """Path under ``site/static/data/``, with ``{storm_id}`` or ``{name}`` placeholders."""
        return _RELPATHS[self]

    @property
    def schema_file(self) -> Path:
        """The artifact's JSON Schema file."""
        return SCHEMAS_DIR / f"{self.value}.schema.json"

    def relpath(self, *, storm_id: str | None = None, name: str | None = None) -> str:
        """Concrete path under ``site/static/data/`` (``storm_id`` for per-storm files,
        ``name`` = ``<window>_<threshold>_<year>`` for quant aggregates)."""
        template = self.relpath_template
        if "{storm_id}" in template and storm_id is None:
            raise ValueError(f"{self.value} needs storm_id")
        if "{name}" in template and name is None:
            raise ValueError(f"{self.value} needs name")
        return template.format(storm_id=storm_id, name=name)


_RELPATHS: dict[SiteArtifact, str] = {
    SiteArtifact.VERDICT: "verdict.json",
    SiteArtifact.STORMS: "storms.json",
    SiteArtifact.LINKS: "storms/{storm_id}/links.json",
    SiteArtifact.SERIES: "storms/{storm_id}/series.json",
    SiteArtifact.NOTES: "storms/{storm_id}/notes.json",
    SiteArtifact.QUANT: "quant/{name}.json",
    SiteArtifact.QUANT_INDEX: "quant/index.json",
    SiteArtifact.ALLSTORMS: "allstorms.json",
    SiteArtifact.GAME: "game.json",
    SiteArtifact.ATTENUATION: "attenuation.json",
}


@cache
def load_schema(artifact: SiteArtifact) -> dict[str, Any]:
    """Load (and cache) the JSON Schema for ``artifact``."""
    schema: dict[str, Any] = json.loads(artifact.schema_file.read_text(encoding="utf-8"))
    return schema


@cache
def _validator(artifact: SiteArtifact) -> Draft202012Validator:
    return Draft202012Validator(
        load_schema(artifact), format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def validate_artifact(artifact: SiteArtifact, document: object) -> None:
    """Raise :class:`ContractError` listing every schema violation in ``document``."""
    errors = sorted(_validator(artifact).iter_errors(document), key=lambda e: list(e.path))
    if errors:
        details = "; ".join(
            f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}" for e in errors
        )
        raise ContractError(f"{artifact.value}: {details}")
