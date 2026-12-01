# Rain Gauge: developer and pipeline entry points.
#
# Pipeline targets call `uv run python -m pipeline.<stage>` in the PRD's stage order
# (docs/prd/03-build-spec.md, "Offline data pipeline"). Stage modules are written by the
# individual lanes; until a module exists its target fails with "No module named ...".
#
# Every stage takes --date YYYY-MM-DD or --all. Override with e.g.
#   make market DATES="--date 2024-07-10"

UV    ?= uv
PY    := $(UV) run python -m
DATES ?= --all
SCAN_ARGS ?=

.DEFAULT_GOAL := help
.PHONY: help setup lint format typecheck test check \
        market market-price weather weather-stream storm-scan features pipeline \
        gate0 killtest injection analysis export all site

help: ## List targets
	@grep -E '^[a-z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-14s %s\n", $$1, $$2}'

# --- development -----------------------------------------------------------------------

setup: ## Install the locked Python environment
	$(UV) sync --frozen

lint: ## Ruff lint and format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Apply ruff fixes and formatting
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## mypy (strict) over pipeline/ and tests/
	$(UV) run mypy

test: ## Run the test suite
	$(UV) run pytest

check: lint typecheck test ## Everything CI runs for Python

# --- pipeline (P1-P9) --------------------------------------------------------------------

market: ## P1 ingest (cost-guarded), P2 events, P6 histograms
	$(PY) pipeline.ingest_market $(DATES)
	$(PY) pipeline.extract_events $(DATES)
	$(PY) pipeline.histograms $(DATES)

market-price: ## P1 dry run: resolve symbols and price every request; buys nothing
	$(PY) pipeline.ingest_market $(DATES) --dry-run

weather: ## P3 radar ingest, P4 geometry, P5 path rain
	$(PY) pipeline.ingest_mrms $(DATES)
	$(PY) pipeline.geometry --all
	$(PY) pipeline.path_rain $(DATES)

weather-stream: ## P4 + P5 straight from the bucket (no raw radar on disk)
	$(PY) pipeline.geometry --all
	$(PY) pipeline.path_rain --stream $(DATES)

storm-scan: ## T02 radar scan of a summer; add SCAN_ARGS="--write-config" to set dates
	$(PY) pipeline.storm_scan --all $(SCAN_ARGS)

features: ## P7 features and join (needs market + weather)
	$(PY) pipeline.features $(DATES)

pipeline: market weather features ## P1-P7

gate0: ## Gate 0 report on the clear day
	$(PY) pipeline.analysis.gate0 $(DATES)

killtest: pipeline gate0 ## P1-P7, Gate 0, then the kill test (writes verdict and outcome)
	$(PY) pipeline.analysis.killtest --all --write-outcome

injection: ## Post-hoc signal-injection sensitivity analysis of the kill test (never changes the verdict)
	$(PY) pipeline.analysis.injection --all

analysis: ## P8: matched controls, placebos, dose-response, model
	$(PY) pipeline.analysis.matched --all
	$(PY) pipeline.analysis.placebo --all
	$(PY) pipeline.analysis.dose --all
	$(PY) pipeline.analysis.model --all

export: ## P9: write site/static/data/
	$(PY) pipeline.export_site --all

all: killtest analysis export ## Raw data to site artifacts in one command (FR-11)

# --- site ----------------------------------------------------------------------------------

site: ## Build the static site (once site/package.json exists)
	@if [ -f site/package.json ]; then cd site && npm ci && npm run build; \
	else echo "site/ not scaffolded yet; nothing to build"; fi
