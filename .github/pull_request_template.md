## Summary

<!-- What changes and why, in a few sentences. Name the lane (A-E) if it applies. -->

## FRs addressed

<!-- e.g. FR-06 (histograms), FR-09 (exclusions). Write "none" for tooling-only changes. -->

## Test plan

<!-- Commands run and what they showed, e.g. `make check`; synthetic or fixture tests added. -->

## Checklist

- [ ] `make check` passes locally (ruff, mypy, pytest)
- [ ] New or changed stage tables validate against `pipeline.contracts`
- [ ] New or changed site JSON validates against `schemas/site/`
- [ ] Config values read through `pipeline.config.load_config()`, none hard-coded
- [ ] No pre-registered value changed (`PRECOMMIT.md`, `config/project.yaml` thresholds)
- [ ] No data, raw ticks, prices or secrets committed; no personal names from FCC data
