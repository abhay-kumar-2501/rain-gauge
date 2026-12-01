"""Canonical filesystem layout (docs/prd/03-build-spec.md, "Repo layout and config").

Every stage builds its input and output paths through :class:`Paths`, so the layout
lives in one place. Use :func:`default_paths` in stage code and ``Paths(root=tmp_path)``
in tests.

Environment overrides:

* ``RAIN_GAUGE_ROOT``: repository root (default: the checkout containing this file).
* ``RAIN_GAUGE_DATA_DIR``: location of the gitignored ``data/`` tree, e.g. an external disk.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
"""Root of the checkout that contains this package."""

ROOT_ENV_VAR = "RAIN_GAUGE_ROOT"
DATA_DIR_ENV_VAR = "RAIN_GAUGE_DATA_DIR"


def _day(d: date) -> str:
    """Format a session date as used in file names (``YYYY-MM-DD``)."""
    return d.isoformat()


@dataclass(frozen=True)
class Paths:
    """All canonical paths, relative to a repository ``root``.

    ``data_root`` defaults to ``root / "data"``; set it to keep raw data elsewhere.
    Methods only build paths; they never create directories or touch the disk.
    """

    root: Path
    data_root: Path | None = None

    # --- config -------------------------------------------------------------------
    @property
    def config_dir(self) -> Path:
        """``config/``: the single source of truth, in git."""
        return self.root / "config"

    @property
    def config_file(self) -> Path:
        """``config/project.yaml``."""
        return self.config_dir / "project.yaml"

    @property
    def exclusions_file(self) -> Path:
        """``config/exclusions.csv``: the exclusion calendar (FR-09)."""
        return self.config_dir / "exclusions.csv"

    # --- data/ (gitignored) ---------------------------------------------------------
    @property
    def data_dir(self) -> Path:
        """``data/``: raw and intermediate data; never committed."""
        return self.data_root if self.data_root is not None else self.root / "data"

    def raw_market(self, dataset: str, day: date, symbol: str | None = None) -> Path:
        """P1 output: ``data/raw/market/<dataset>/<date>.dbn.zst``.

        With ``symbol``, the per-symbol file ``<date>.<symbol>.dbn.zst``: P1 buys one
        request per symbol so that an optional symbol (e.g. the NQ control) can be bought
        later without re-buying the others.
        """
        stem = _day(day) if symbol is None else f"{_day(day)}.{symbol}"
        return self.data_dir / "raw" / "market" / dataset / f"{stem}.dbn.zst"

    def raw_mrms_dir(self, day: date) -> Path:
        """P3 output directory: ``data/raw/mrms/<date>/`` (GRIB2 files)."""
        return self.data_dir / "raw" / "mrms" / _day(day)

    def events(self, pair: str, day: date) -> Path:
        """P2 output: ``data/events/<pair>/<date>.parquet`` (contract ``EVENTS``)."""
        return self.data_dir / "events" / pair / f"{_day(day)}.parquet"

    def realized_vol(self, day: date) -> Path:
        """P2 side output: ``data/rv/<date>.parquet``, per-minute ES realized volatility.

        Holds only the derived volatility (no prices), computed where the raw book is read.
        """
        return self.data_dir / "rv" / f"{_day(day)}.parquet"

    @property
    def geo_dir(self) -> Path:
        """``data/geo/``: P4 output."""
        return self.data_dir / "geo"

    @property
    def corridor_geojson(self) -> Path:
        """P4 tier-1 corridor: ``data/geo/corridor.geojson``."""
        return self.geo_dir / "corridor.geojson"

    @property
    def networks_geojson(self) -> Path:
        """P4 tier-2 tower chains: ``data/geo/networks.geojson``."""
        return self.geo_dir / "networks.geojson"

    def weather(self, day: date) -> Path:
        """P5 output: ``data/weather/<date>.parquet`` (contract ``WEATHER``)."""
        return self.data_dir / "weather" / f"{_day(day)}.parquet"

    def histograms(self, pair: str, day: date) -> Path:
        """P6 output: ``data/hist/<pair>/<date>.parquet`` (contract from ``histogram_contract``)."""
        return self.data_dir / "hist" / pair / f"{_day(day)}.parquet"

    def histograms_fine(self, pair: str, day: date) -> Path:
        """P6 leading-edge output: ``data/hist_fine/<pair>/<date>.parquet``.

        Same contract as :meth:`histograms` on the ``secondary.leading_edge_bin_us`` grid,
        replicate 0 only (pre-registered secondary analysis d).
        """
        return self.data_dir / "hist_fine" / pair / f"{_day(day)}.parquet"

    def features(self, day: date) -> Path:
        """P7 output: ``data/features/<date>.parquet`` (contract ``FEATURES``)."""
        return self.data_dir / "features" / f"{_day(day)}.parquet"

    # --- results/ and manifests/ (committed) ------------------------------------------
    @property
    def results_dir(self) -> Path:
        """``results/``: P8 derived tables, publishable."""
        return self.root / "results"

    @property
    def figures_dir(self) -> Path:
        """``results/figures/``."""
        return self.results_dir / "figures"

    @property
    def verdict_file(self) -> Path:
        """``results/verdict.json``: written by the kill test."""
        return self.results_dir / "verdict.json"

    @property
    def manifests_dir(self) -> Path:
        """``manifests/``: Databento job IDs, MRMS keys and file hashes."""
        return self.root / "manifests"

    @property
    def spend_ledger(self) -> Path:
        """``manifests/spend_ledger.csv``: cumulative Databento spend, capped by the cost guard."""
        return self.manifests_dir / "spend_ledger.csv"

    def market_manifest(self, dataset: str, symbol: str, day: date) -> Path:
        """P1 manifest: ``manifests/market/<dataset>/<date>.<symbol>.json``."""
        return self.manifests_dir / "market" / dataset / f"{_day(day)}.{symbol}.json"

    # --- site ---------------------------------------------------------------------
    @property
    def public_site_dir(self) -> Path:
        """``site/``: the static one-page site served by GitHub Pages."""
        return self.root / "site"

    @property
    def site_data_dir(self) -> Path:
        """``site/static/data/``: P9 output and the only data the site reads."""
        return self.root / "site" / "static" / "data"

    def site_storm_dir(self, storm_id: str) -> Path:
        """``site/static/data/storms/<id>/``: per-storm artifacts."""
        return self.site_data_dir / "storms" / storm_id

    @property
    def site_quant_dir(self) -> Path:
        """``site/static/data/quant/``: quant-panel aggregates."""
        return self.site_data_dir / "quant"

    @property
    def site_schemas_dir(self) -> Path:
        """``schemas/site/``: JSON Schemas for every site artifact."""
        return self.root / "schemas" / "site"


def default_paths() -> Paths:
    """Return :class:`Paths` for this checkout, honouring the environment overrides."""
    root = Path(os.environ.get(ROOT_ENV_VAR, REPO_ROOT))
    data_dir = os.environ.get(DATA_DIR_ENV_VAR)
    return Paths(root=root, data_root=Path(data_dir) if data_dir else None)
