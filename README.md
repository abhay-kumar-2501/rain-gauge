# The Stock Market Is a Rain Gauge

Can stock-trade timestamps alone reveal heavy rain between Chicago and New Jersey?

Trading firms send prices from Chicago (CME, Aurora) to New Jersey (Nasdaq, Carteret)
over chains of microwave towers, about 4 ms end to end; fiber takes about 6.5 ms. Heavy
rain can knock out a microwave hop, pushing traffic onto fiber. This project measures,
minute by minute, how fast SPY in New Jersey responds to ES in Chicago, and tests whether
that timing shifts when radar shows heavy rain on the route. It ends in a static website
that tells the story whichever way the test comes out.

The full product requirements are in [`docs/prd/`](docs/prd/).

## Three outcomes, decided by a pre-registered kill test

| Outcome | What the data shows | Story |
|---|---|---|
| `strong` | Rain visibly shifts the Chicago→New Jersey response-time distribution | The market can tell you when it is raining in Ohio |
| `partial` | Only the most intense storms leave a mark | The market notices only the worst storms |
| `null` | No shift; an upper bound is reported | Wall Street storm-proofed its networks |

The primary outcome (`slow_share`), the kill-test statistic and the go / weak-go / no-go
thresholds are fixed in [`PRECOMMIT.md`](PRECOMMIT.md) and tagged before any storm-day
data is pulled. The verdict is computed by code and written to `config/project.yaml`
(`outcome`).

## Layout

```text
config/          project.yaml (single source of truth), exclusions.csv
pipeline/        offline pipeline, one CLI module per stage (P1-P9)
  config.py      typed config loader (the only reader of config/)
  paths.py       canonical data / results / manifests / site paths
  contracts/     polars table contracts (P2, P5, P6, P7) and site JSON validation
  cli.py         shared --date / --all stage entry point
  analysis/      P8: gate0, killtest, matched, placebo, dose, model
schemas/site/    JSON Schemas for every file the site reads, with examples
tests/           pytest suite
data/            raw and intermediate data (gitignored)
results/         derived per-minute data and figures (committed)
manifests/       Databento job IDs, MRMS keys, hashes, spend ledger (committed)
site/            SvelteKit site; reads only site/static/data/
```

## Quickstart

Requires [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed by uv).

```sh
make setup   # uv sync --frozen
make test    # pytest
make check   # ruff, mypy and pytest, as in CI
make help    # all targets, including the pipeline stages
```

Pipeline stages run in PRD order through `make killtest` and `make all`; each stage
takes `--date YYYY-MM-DD` or `--all`. Market data needs a Databento key in the
`DATABENTO_API_KEY` environment variable and is capped by `budget_usd_ceiling`.

## Status

Foundation only: config, data contracts, site schemas, CI and the pre-registration.
Stage modules, the analysis and the site are being built by parallel lanes; see
[`CONTRIBUTING.md`](CONTRIBUTING.md).
