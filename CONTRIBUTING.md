# Contributing

Several lanes work on this repo in parallel (see `docs/prd/03-build-spec.md`, "7-day
plan"). These rules keep their work compatible.

## Branches

`<type>/<lane>-<topic>`, where `type` is one of `feat`, `fix`, `chore`, `docs`, `test` and
`lane` is the lane letter in lower case, for example:

- `feat/a-histogram-kernel`
- `feat/b-mrms-ingest`
- `test/c-killtest-permutation`
- `fix/e-scrubber-keyboard`

Branch from an up-to-date `main`. Nobody commits to `main` directly.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `chore:`,
`ci:`, `docs:`, `test:`, `refactor:`. Imperative subject of at most 72 characters; a body
explaining *why* when it is not obvious. Keep commits small and logical.

## Pull requests

1. Push the branch and open a PR to `main` using the template.
2. CI must be green (ruff, ruff format, mypy, pytest; plus the site job once `site/` exists).
3. At least one review approval.
4. Squash-merge. Delete the branch afterwards.

Run `make check` before pushing; it runs exactly what CI runs for Python.

## Shared contracts

Use these instead of re-deriving values or layouts:

- **Config:** `pipeline.config.load_config()` is the only reader of
  `config/project.yaml`; never hard-code a value that lives there.
- **Paths:** `pipeline.paths.default_paths()` builds every data, results, manifests and
  site path.
- **Stage tables:** validate with `pipeline.contracts` (`EVENTS`, `WEATHER`,
  `histogram_contract(n_bins)`, `FEATURES`) before writing.
- **Site artifacts:** validate with `pipeline.contracts.validate_artifact()` against
  `schemas/site/`. A breaking schema change bumps `schema_version` and updates the
  examples in `schemas/site/examples/`.
- **Stage CLIs:** use `pipeline.cli.run_stage()` so every stage takes `--date` or `--all`.

Changing a contract is a cross-lane change: say so in the PR title and summary.

## Pre-registration

`PRECOMMIT.md` and the matching values in `config/project.yaml` are frozen once tagged.
Changing them after the tag is a reported deviation, never a silent edit.

## Data and secrets

- Never commit `data/`, raw market data, prices or ticks. `results/` and `manifests/` are
  committed.
- Never commit secrets. The Databento key is read only from the `DATABENTO_API_KEY`
  environment variable; do not write it to files, logs or config.
- No personal names from FCC filings and no claims linking a network to a trading firm.
