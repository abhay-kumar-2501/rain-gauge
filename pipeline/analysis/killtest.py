"""Kill test and verdict (FR-13), exactly as pre-registered in PRECOMMIT.md.

Inputs: the P7 features of every ``dates.killtest_storm`` day and its matched
``dates.killtest_dry`` day (``data/features/<date>.parquet``, contract ``FEATURES``, pairs
``es_spy`` and ``es_nq``), and the Gate 0 report of the decisive clear day
(``results/gate0_<date>.json``; default ``dates.killtest_dry[0]``, the first dry day bought).

Definitions (all numbers from config):

* **Rain minute:** storm-day minute with ``L50 > weather.l50_km_threshold``. Labels are
  read from every P7 row (radar only); outcomes only from rows kept by ``drop_excluded``.
* **Matched dry minute:** the same minute of the trimmed session (same ET minute of day) on
  the storm day's matched dry day. A rain minute counts only if both sides have the outcome.
* **Effect:** mean over rain minutes minus mean over their matched dry minutes, pooled over
  storm days by minute weight; ``slow_share`` in percentage points, ``t50`` in ms, ES->SPY.
  Per-day effects and the day-weighted mean are reported too.
* **Significance:** ``killtest.permutations`` circular shifts of the labels within each day
  (independent uniform shift per day, identity included), two-sided on the pooled effect,
  ``p = (1 + #{|T_b| >= |T_obs|}) / (B + 1)``; seed ``seeds.permutation``.
* **Control:** the identical computation on ES->NQ; control ratio = |ES->NQ| / |ES->SPY|.
* **Interval:** percentile interval (``nogo_interval.level``) of a moving-block bootstrap of
  minutes within each day pair, ``nogo_interval.block_minutes`` blocks, rain label and
  matched pair resampled jointly, ``nogo_interval.resamples`` resamples; seed
  ``seeds.bootstrap``.
* **Weak-go subsets:** (i) rain minutes in the first ``weak_go.onset_minutes`` of each
  episode (rain minutes joined across gaps of at most ``weak_go.episode_gap_minutes``);
  (ii) rain minutes with ``weak_go.dose_label`` at or above its ``weak_go.dose_quantile``
  quantile over all rain minutes of the storm days.

Decision order: Gate 0 -> Go -> Weak go -> No-go -> inconclusive. A Go or Weak-go rule
holds for an outcome only if *all* of its conditions hold for that same outcome.

Outputs: ``results/killtest_report.json`` (every intermediate number), ``results/
killtest_report.md`` and ``results/verdict.json`` (validated against the site ``verdict``
schema). ``--write-outcome`` also writes the outcome into ``config/project.yaml``.
"""

from __future__ import annotations

import argparse
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.analysis import gate0 as gate0_mod
from pipeline.analysis.data import DayPair, load_day
from pipeline.analysis.effects import EffectResult, SubsetResult, analyse_subset
from pipeline.analysis.report_io import jsonable, provenance, sha256_file, write_json
from pipeline.analysis.stats import BoolArray, episodes, onset_mask
from pipeline.cli import StageContext, run_stage
from pipeline.config import Outcome, ProjectConfig, config_path, load_config
from pipeline.contracts import SITE_SCHEMA_VERSION, SiteArtifact, validate_artifact
from pipeline.paths import Paths

RULE_GATE0_FAIL = "gate0_fail"
RULE_GATE0_REVIEW = "gate0_review"
RULE_GO = "go"
RULE_WEAK_GO = "weak_go"
RULE_NOGO = "nogo"
RULE_INCONCLUSIVE = "inconclusive"

_OUTCOME_FOR_RULE = {
    RULE_GATE0_FAIL: Outcome.NULL,
    RULE_GATE0_REVIEW: Outcome.NULL,
    RULE_GO: Outcome.STRONG,
    RULE_WEAK_GO: Outcome.PARTIAL,
    RULE_NOGO: Outcome.NULL,
    RULE_INCONCLUSIVE: Outcome.NULL,
}


# --- labels -----------------------------------------------------------------------------


def rain_labels(
    cfg: ProjectConfig, pairs: Sequence[DayPair], column: str = "L50"
) -> list[BoolArray]:
    """``column > weather.l50_km_threshold`` on each storm day."""
    return [p.storm.label_above(column, cfg.weather.l50_km_threshold) for p in pairs]


def onset_labels(cfg: ProjectConfig, rain: Sequence[BoolArray]) -> list[BoolArray]:
    """Weak-go subset (i): rain minutes in each episode's onset window."""
    wg = cfg.killtest.weak_go
    return [onset_mask(r, wg.episode_gap_minutes, wg.onset_minutes) for r in rain]


def dose_labels(
    cfg: ProjectConfig, pairs: Sequence[DayPair], rain: Sequence[BoolArray]
) -> tuple[list[BoolArray], float]:
    """Weak-go subset (ii): rain minutes at or above the pooled dose quantile."""
    wg = cfg.killtest.weak_go
    doses = [p.storm.labels[wg.dose_label] for p in pairs]
    pool = np.concatenate([d[r & np.isfinite(d)] for d, r in zip(doses, rain, strict=True)])
    if pool.size == 0:
        return [np.zeros_like(r) for r in rain], math.nan
    q = float(np.quantile(pool, wg.dose_quantile))
    with np.errstate(invalid="ignore"):
        labels = [r & np.isfinite(d) & (d >= q) for d, r in zip(doses, rain, strict=True)]
    return labels, q


# --- rules ------------------------------------------------------------------------------


def _go_threshold(cfg: ProjectConfig, outcome: str) -> float:
    go = cfg.killtest.go
    return {"slow_share": go.slow_share_pp, "t50": go.t50_ms}[outcome]


def _nogo_threshold(cfg: ProjectConfig, outcome: str) -> float:
    ng = cfg.killtest.nogo
    return {"slow_share": ng.slow_share_pp, "t50": ng.t50_ms}[outcome]


def _cond(value: float | int | None, op: str, threshold: float | int) -> dict[str, Any]:
    ok = False
    if value is not None and not (isinstance(value, float) and math.isnan(value)):
        ok = {
            ">=": value >= threshold,
            "<": value < threshold,
            "abs<": abs(value) < threshold,
        }[op]
    return {"value": value, "op": op, "threshold": threshold, "ok": bool(ok)}


@dataclass(frozen=True)
class RuleCheck:
    """One rule evaluated for one outcome (and subset)."""

    rule: str
    outcome: str
    subset: str
    conditions: dict[str, dict[str, Any]]

    @property
    def holds(self) -> bool:
        """True when every condition holds."""
        return all(c["ok"] for c in self.conditions.values())

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        return {
            "rule": self.rule,
            "outcome": self.outcome,
            "subset": self.subset,
            "holds": self.holds,
            "conditions": self.conditions,
        }


def go_checks(cfg: ProjectConfig, rain: SubsetResult) -> list[RuleCheck]:
    """Go, per outcome: magnitude, same sign on enough days, pooled p, control ratio."""
    go = cfg.killtest.go
    out = []
    for name, main in rain.main.items():
        out.append(
            RuleCheck(
                RULE_GO,
                name,
                rain.name,
                {
                    "effect_up_at_least_go": _cond(main.effect, ">=", _go_threshold(cfg, name)),
                    "days_same_sign_positive": _cond(
                        main.days_positive, ">=", go.min_days_same_sign
                    ),
                    "pooled_p": _cond(main.permutation.p_value, "<", go.p),
                    "control_ratio": _cond(rain.ratio(name), "<", go.control_ratio_max),
                },
            )
        )
    return out


def weak_go_checks(cfg: ProjectConfig, subsets: Sequence[SubsetResult]) -> list[RuleCheck]:
    """Weak go, per subset and outcome: go magnitude, p, control ratio."""
    wg = cfg.killtest.weak_go
    out = []
    for sub in subsets:
        for name, main in sub.main.items():
            out.append(
                RuleCheck(
                    RULE_WEAK_GO,
                    name,
                    sub.name,
                    {
                        "effect_up_at_least_go": _cond(main.effect, ">=", _go_threshold(cfg, name)),
                        "pooled_p": _cond(main.permutation.p_value, "<", wg.p),
                        "control_ratio": _cond(sub.ratio(name), "<", wg.control_ratio_max),
                    },
                )
            )
    return out


def nogo_check(cfg: ProjectConfig, rain: SubsetResult) -> RuleCheck:
    """No-go: both pooled effects small and both interval upper bounds below go."""
    conds: dict[str, dict[str, Any]] = {}
    for name in ("slow_share", "t50"):
        main = rain.main[name]
        conds[f"{name}_abs_below_nogo"] = _cond(main.effect, "abs<", _nogo_threshold(cfg, name))
        conds[f"{name}_upper_bound_below_go"] = _cond(
            main.bootstrap.hi, "<", _go_threshold(cfg, name)
        )
    return RuleCheck(RULE_NOGO, "slow_share+t50", rain.name, conds)


@dataclass(frozen=True)
class Decision:
    """Which rule fired, the outcome, and every rule evaluation."""

    rule: str
    outcome: Outcome
    reason: str
    flag_for_g1: bool
    gate0_status: str
    rule_without_gate0: str
    """The rule rules 2-5 give on their own (informational when Gate 0 did not pass)."""
    checks: list[RuleCheck] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form."""
        return {
            "rule": self.rule,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "flag_for_g1": self.flag_for_g1,
            "gate0_status": self.gate0_status,
            "rule_without_gate0": self.rule_without_gate0,
            "order": "gate0 -> go -> weak_go -> nogo -> inconclusive",
            "checks": [c.to_dict() for c in self.checks],
        }


def _fired(checks: Sequence[RuleCheck]) -> list[str]:
    return [f"{c.outcome} ({c.subset})" for c in checks if c.holds]


def decide(
    cfg: ProjectConfig,
    gate0_status: str,
    rain: SubsetResult,
    weak_subsets: Sequence[SubsetResult],
) -> Decision:
    """Apply the PRECOMMIT decision order."""
    go = go_checks(cfg, rain)
    weak = weak_go_checks(cfg, weak_subsets)
    nogo = nogo_check(cfg, rain)
    checks = [*go, *weak, nogo]
    if any(c.holds for c in go):
        rule, reason = RULE_GO, "Go holds for " + ", ".join(_fired(go))
    elif any(c.holds for c in weak):
        rule, reason = RULE_WEAK_GO, "Go fails; weak go holds for " + ", ".join(_fired(weak))
    elif nogo.holds:
        rule, reason = RULE_NOGO, "Go and weak go fail; both effects small, intervals exclude go"
    else:
        rule, reason = (
            RULE_INCONCLUSIVE,
            "No rule holds: treated as the weaker verdict (null) and flagged for G1",
        )
    base = rule
    if gate0_status == gate0_mod.FAIL:
        rule, reason = (
            RULE_GATE0_FAIL,
            "Gate 0 failed: the measurement does not work; project stops",
        )
    elif gate0_status == gate0_mod.REVIEW:
        rule, reason = (
            RULE_GATE0_REVIEW,
            "Gate 0 missed within the review margin with a matching clock offset (PRECOMMIT g): "
            f"verdict held at null pending review; rules 2-5 alone give '{base}'",
        )
    elif gate0_status != gate0_mod.PASS:
        raise ValueError(f"unknown Gate 0 status {gate0_status!r}")
    return Decision(
        rule=rule,
        outcome=_OUTCOME_FOR_RULE[rule],
        reason=reason,
        flag_for_g1=rule in (RULE_INCONCLUSIVE, RULE_GATE0_REVIEW),
        gate0_status=gate0_status,
        rule_without_gate0=base,
        checks=checks,
    )


# --- the whole kill test ----------------------------------------------------------------


@dataclass(frozen=True)
class KilltestResult:
    """Everything the report and the verdict are built from."""

    pairs: list[DayPair]
    rain: SubsetResult
    onset: SubsetResult
    dose: SubsetResult
    dose_threshold: float
    episodes: list[list[tuple[int, int]]]
    decision: Decision


def run_killtest(cfg: ProjectConfig, pairs: Sequence[DayPair], gate0_status: str) -> KilltestResult:
    """Compute the primary statistic, the weak-go subsets and the decision."""
    if not pairs:
        raise ValueError("the kill test needs at least one storm/dry day pair")
    pairs = list(pairs)
    rain = rain_labels(cfg, pairs)
    wg = cfg.killtest.weak_go
    onset = onset_labels(cfg, rain)
    dose, q = dose_labels(cfg, pairs, rain)
    rain_res = analyse_subset(
        cfg, "rain", f"rain minutes: L50 > {cfg.weather.l50_km_threshold} km", pairs, rain
    )
    onset_res = analyse_subset(
        cfg,
        "onset",
        f"rain minutes in the first {wg.onset_minutes} min of each episode "
        f"(gaps <= {wg.episode_gap_minutes} min)",
        pairs,
        onset,
    )
    dose_res = analyse_subset(
        cfg,
        "dose",
        f"rain minutes with {wg.dose_label} >= quantile {wg.dose_quantile} ({q:.3f})",
        pairs,
        dose,
    )
    decision = decide(cfg, gate0_status, rain_res, [onset_res, dose_res])
    return KilltestResult(
        pairs=pairs,
        rain=rain_res,
        onset=onset_res,
        dose=dose_res,
        dose_threshold=q,
        episodes=[episodes(r, wg.episode_gap_minutes) for r in rain],
        decision=decision,
    )


# --- verdict ----------------------------------------------------------------------------


def _estimate(
    e: EffectResult, level: float, estimator: str, *, upper: bool = False
) -> dict[str, Any]:
    lo, hi = e.bootstrap.lo, e.bootstrap.hi
    value = hi if upper else e.effect
    for name, x in (("value", value), ("interval lo", lo), ("interval hi", hi)):
        if not math.isfinite(x):
            raise ValueError(f"{e.pair.value} {e.outcome}: {name} undefined; cannot write verdict")
    out: dict[str, Any] = {
        "value": value,
        "interval": [lo, hi],
        "n": e.n,
        "n_days": len(e.per_day),
        "unit": e.unit,
        "estimator": estimator,
        "ci_level": level,
    }
    if upper:
        out["kind"] = "upper_bound"
    return out


def build_verdict(
    cfg: ProjectConfig,
    result: KilltestResult,
    gate0_report: dict[str, Any],
    prov: dict[str, str],
) -> dict[str, Any]:
    """The site ``verdict`` document (validated before return)."""
    level = cfg.killtest.nogo_interval.level
    est = "rain minus matched dry (pooled over minutes)"
    main = result.rain.main
    ctrl = result.rain.control
    if ctrl["slow_share"] is None or ctrl["t50"] is None:
        raise ValueError("ES->NQ control missing: the verdict schema requires control effects")
    if gate0_report.get("fwhm_ms") is None or gate0_report.get("mode_loc_ms") is None:
        raise ValueError("Gate 0 mode location or FWHM undefined; cannot write verdict")
    headline: dict[str, Any] = {
        "slow_share_effect_pp": _estimate(main["slow_share"], level, est),
        "t50_effect_ms": _estimate(main["t50"], level, est),
    }
    if result.decision.outcome is Outcome.NULL:
        headline["slow_share_upper_bound_pp"] = _estimate(
            main["slow_share"], level, "upper bound of the block-bootstrap interval", upper=True
        )
        headline["t50_upper_bound_ms"] = _estimate(
            main["t50"], level, "upper bound of the block-bootstrap interval", upper=True
        )
    doc: dict[str, Any] = {
        "schema_version": SITE_SCHEMA_VERSION,
        "pipeline_commit": prov["pipeline_commit"],
        "outcome": result.decision.outcome.value,
        "precommit": {"commit": prov["precommit_commit"], "tag": prov["precommit_tag"]},
        "gate0": {
            "passed": bool(gate0_report["passed"]),
            "date": gate0_report["date"],
            "mode_loc_ms": gate0_report["mode_loc_ms"],
            "fwhm_ms": gate0_report["fwhm_ms"],
            "criterion_ms": list(cfg.gate0.mode_window_ms),
        },
        "killtest": {
            "storm_days": [p.storm.day.isoformat() for p in result.pairs],
            "dry_days": [p.dry.day.isoformat() for p in result.pairs],
            "permutations": cfg.killtest.permutations,
            "p_value": main["slow_share"].permutation.p_value,
            "days_same_sign": main["slow_share"].days_positive,
            "slow_share_pp": _estimate(main["slow_share"], level, est),
            "t50_ms": _estimate(main["t50"], level, est),
            "control_slow_share_pp": _estimate(ctrl["slow_share"], level, est),
            "control_t50_ms": _estimate(ctrl["t50"], level, est),
            "control_ratio": result.rain.ratio("slow_share"),
        },
        "headline": headline,
    }
    validate_artifact(SiteArtifact.VERDICT, doc)
    return doc


# --- report -----------------------------------------------------------------------------


def config_snapshot(cfg: ProjectConfig) -> dict[str, Any]:
    """The config values the kill test used."""
    return {
        "killtest": cfg.killtest.model_dump(mode="json"),
        "gate0": cfg.gate0.model_dump(mode="json"),
        "seeds": cfg.seeds.model_dump(mode="json"),
        "l50_km_threshold": cfg.weather.l50_km_threshold,
        "session": cfg.session.model_dump(mode="json"),
        "secondary": cfg.secondary.model_dump(mode="json"),
        "sensitivity_buffer_km": cfg.corridor.sensitivity_buffer_km,
    }


def build_report(
    cfg: ProjectConfig,
    result: KilltestResult,
    gate0_report: dict[str, Any],
    *,
    secondary: dict[str, Any] | None = None,
    inputs: list[dict[str, str]] | None = None,
    prov: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Every intermediate number of the kill test, JSON-ready."""
    return {
        "title": "Kill test (FR-13): rain minutes minus matched dry minutes, ES->SPY",
        "provenance": prov,
        "config": config_snapshot(cfg),
        "inputs": {
            "storm_days": [p.storm.day.isoformat() for p in result.pairs],
            "dry_days": [p.dry.day.isoformat() for p in result.pairs],
            "files": inputs or [],
        },
        "gate0": gate0_report,
        "labels": {
            "rain_minutes_per_day": result.rain.label_minutes,
            "onset_minutes_per_day": result.onset.label_minutes,
            "dose_minutes_per_day": result.dose.label_minutes,
            "dose_threshold": result.dose_threshold,
            "episodes_per_day": [
                [{"first_minute": a, "last_minute": b} for a, b in eps] for eps in result.episodes
            ],
            "minute_index": "minutes since the trimmed session start (09:35 ET)",
        },
        "primary": result.rain.to_dict(),
        "weak_go_subsets": {"onset": result.onset.to_dict(), "dose": result.dose.to_dict()},
        "decision": result.decision.to_dict(),
        "secondary": secondary or {},
    }


# --- I/O --------------------------------------------------------------------------------


def write_outcome(outcome: Outcome, path: Path | None = None) -> None:
    """Set ``outcome:`` in ``config/project.yaml`` in place, keeping its comment."""
    resolved = config_path(path)
    text = resolved.read_text(encoding="utf-8")
    value = '"null"' if outcome is Outcome.NULL else outcome.value
    new, n = re.subn(r"^outcome:[^#\n]*", f"outcome: {value}".ljust(32), text, flags=re.M)
    if n != 1:
        raise ValueError(f"{resolved}: expected exactly one top-level 'outcome:' line")
    resolved.write_text(new, encoding="utf-8")
    if load_config(resolved).outcome is not outcome:
        raise ValueError(f"{resolved}: outcome did not round-trip")


def _portable_path(p: Path, paths: Paths) -> str:
    """Path for committed reports: repo-relative, or ``data/...`` for an external data dir.

    Never records an absolute local path, so reports stay machine-independent.
    """
    if p.is_relative_to(paths.root):
        return p.relative_to(paths.root).as_posix()
    if p.is_relative_to(paths.data_dir):
        return (Path("data") / p.relative_to(paths.data_dir)).as_posix()
    return p.name


def load_pairs(
    cfg: ProjectConfig, paths: Paths, storm: Sequence[date], dry: Sequence[date]
) -> tuple[list[DayPair], list[dict[str, str]]]:
    """Load storm/dry day pairs (zip order) and record input file hashes."""
    pairs, files = [], []
    for s, d in zip(storm, dry, strict=False):
        pairs.append(DayPair(storm=load_day(cfg, paths, s), dry=load_day(cfg, paths, d)))
        for day in (s, d):
            p = paths.features(day)
            files.append(
                {
                    "path": _portable_path(p, paths),
                    "sha256": sha256_file(p),
                }
            )
    return pairs, files


def report_paths(paths: Paths) -> tuple[Path, Path]:
    """``results/killtest_report.json`` and ``.md``."""
    return (
        paths.results_dir / "killtest_report.json",
        paths.results_dir / "killtest_report.md",
    )


def execute(
    cfg: ProjectConfig,
    paths: Paths,
    *,
    gate0_date: date | None = None,
    prov: dict[str, str] | None = None,
    with_secondary: bool = True,
) -> dict[str, Any]:
    """Run the kill test from files and write the report and verdict. Returns the report."""
    from pipeline.analysis.markdown import render_killtest_markdown
    from pipeline.analysis.secondary import run_secondaries

    storm, dry = cfg.dates.killtest_storm, cfg.dates.killtest_dry
    if not storm or len(dry) < len(storm):
        raise ValueError(
            "dates.killtest_storm and a matched dates.killtest_dry day each are required"
        )
    g_day = gate0_date or dry[0]
    g_report = gate0_mod.load_report(paths, g_day)
    prov = prov if prov is not None else provenance()
    json_path, md_path = report_paths(paths)
    try:
        pairs, files = load_pairs(cfg, paths, storm, dry)
    except FileNotFoundError as exc:
        if g_report["status"] != gate0_mod.FAIL:
            raise
        # Gate 0 failed before storm days were bought: the project stops here.
        stub = {
            "title": "Kill test (FR-13): stopped at Gate 0",
            "provenance": prov,
            "config": config_snapshot(cfg),
            "gate0": g_report,
            "decision": {
                "rule": RULE_GATE0_FAIL,
                "outcome": Outcome.NULL.value,
                "reason": "Gate 0 failed; storm-day features not available: " + str(exc),
                "flag_for_g1": False,
                "gate0_status": g_report["status"],
                "checks": [],
            },
            "verdict_file": None,
            "verdict_error": "kill test not run: Gate 0 failed",
        }
        write_json(json_path, stub)
        md_path.write_text(render_killtest_markdown(stub), encoding="utf-8")
        return stub
    result = run_killtest(cfg, pairs, g_report["status"])
    secondary = run_secondaries(cfg, paths, result) if with_secondary else {}
    report = build_report(cfg, result, g_report, secondary=secondary, inputs=files, prov=prov)
    verdict_error = None
    try:
        verdict = build_verdict(cfg, result, g_report, prov)
    except ValueError as exc:
        verdict, verdict_error = None, str(exc)
    report["verdict_file"] = (
        paths.verdict_file.relative_to(paths.root).as_posix() if verdict is not None else None
    )
    report["verdict_error"] = verdict_error
    write_json(json_path, report)
    md_path.write_text(render_killtest_markdown(jsonable(report)), encoding="utf-8")
    if verdict is None:
        raise ValueError(f"verdict.json not written: {verdict_error}")
    write_json(paths.verdict_file, verdict)
    return report


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gate0-date",
        type=date.fromisoformat,
        help="clear day whose Gate 0 report decides (default: dates.killtest_dry[0])",
    )
    parser.add_argument(
        "--write-outcome",
        action="store_true",
        help="also write the outcome into config/project.yaml",
    )


def run(ctx: StageContext) -> None:
    """Stage entry point (the kill test always uses the configured sample: use --all)."""
    if not ctx.all_dates:
        raise ValueError("the kill test runs on the configured storm/dry sample; use --all")
    report = execute(ctx.config, ctx.paths, gate0_date=ctx.args.gate0_date)
    decision = report["decision"]
    ctx.log.info("verdict: %s (%s) - %s", decision["outcome"], decision["rule"], decision["reason"])
    if ctx.args.write_outcome:
        write_outcome(Outcome(decision["outcome"]), ctx.args.config)
        ctx.log.info("wrote outcome %s to the config", decision["outcome"])


if __name__ == "__main__":
    raise SystemExit(
        run_stage("analysis.killtest", run, description=__doc__, add_arguments=add_arguments)
    )
