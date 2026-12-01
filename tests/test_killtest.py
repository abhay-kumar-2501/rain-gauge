"""Kill-test acceptance tests (FR-13) on synthetic P7 features."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pipeline.analysis import killtest
from pipeline.cli import EXIT_FAILURE, EXIT_OK, run_stage
from pipeline.config import Outcome, ProjectConfig, load_config
from pipeline.contracts import Pair, SiteArtifact, validate_artifact
from pipeline.paths import Paths
from tests.synthetic import (
    DRY_DAYS,
    STORM_DAYS,
    DaySpec,
    block,
    make_config,
    make_features,
    make_histogram,
    storm_scenario,
    write_config,
    write_features,
    write_histogram,
)

PROV = {
    "pipeline_commit": "0123abcd",
    "precommit_tag": "precommit-v1",
    "precommit_commit": "89abcdef",
}


def _setup(
    tmp_path: Path,
    specs: list[DaySpec],
    cfg: ProjectConfig | None = None,
    *,
    gate0_kw: dict[str, Any] | None = None,
) -> tuple[ProjectConfig, Paths]:
    cfg = cfg or make_config()
    paths = Paths(root=tmp_path)
    for spec in specs:
        write_features(paths, make_features(cfg, spec))
    write_histogram(
        paths, make_histogram(cfg, DRY_DAYS[0], **(gate0_kw or {})), DRY_DAYS[0], Pair.ES_SPY
    )
    from pipeline.analysis import gate0

    gate0.run_day(cfg, paths, DRY_DAYS[0], figure=False)
    return cfg, paths


def _run(tmp_path: Path, specs: list[DaySpec], **kw: Any) -> dict[str, Any]:
    cfg, paths = _setup(tmp_path, specs, **kw)
    return killtest.execute(cfg, paths, prov=PROV)


def _verdict(tmp_path: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((tmp_path / "results" / "verdict.json").read_text())
    validate_artifact(SiteArtifact.VERDICT, doc)
    return doc


def test_planted_effect_is_strong(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, spy_effect=0.12))
    d = report["decision"]
    assert d["rule"] == "go"
    assert d["outcome"] == "strong"
    ss = report["primary"]["outcomes"]["slow_share"]
    main = ss["main"]
    assert main["effect"] == pytest.approx(12.0, abs=1.5)
    assert main["days_positive"] == 3
    assert main["p_value"] < cfg.killtest.go.p
    assert ss["control_ratio"] < cfg.killtest.go.control_ratio_max
    v = _verdict(tmp_path)
    assert v["outcome"] == "strong"
    assert v["killtest"]["permutations"] == cfg.killtest.permutations
    assert v["precommit"] == {"commit": "89abcdef", "tag": "precommit-v1"}
    assert v["gate0"]["passed"] is True
    md = (tmp_path / "results" / "killtest_report.md").read_text()
    assert "Verdict: `strong`" in md


def test_zero_effect_tight_noise_is_null_via_nogo(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, sd=0.01, t50_sd=0.02))
    d = report["decision"]
    assert d["rule"] == "nogo"
    assert d["outcome"] == "null"
    assert not d["flag_for_g1"]
    v = _verdict(tmp_path)
    assert v["outcome"] == "null"
    ub = v["headline"]["slow_share_upper_bound_pp"]
    assert ub["kind"] == "upper_bound"
    assert ub["value"] < cfg.killtest.go.slow_share_pp


def test_onset_only_effect_is_partial(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, onset_only_effect=0.15, sd=0.03))
    d = report["decision"]
    assert d["rule"] == "weak_go"
    assert d["outcome"] == "partial"
    fired = [c for c in d["checks"] if c["rule"] == "weak_go" and c["holds"]]
    assert {c["subset"] for c in fired} == {"onset"}
    main = report["primary"]["outcomes"]["slow_share"]["main"]
    assert main["effect"] < cfg.killtest.go.slow_share_pp


def test_effect_equally_in_control_is_not_go(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, spy_effect=0.12, nq_effect=0.12))
    d = report["decision"]
    assert d["rule"] == "inconclusive"
    assert d["outcome"] == "null"
    assert d["flag_for_g1"]
    go = next(c for c in d["checks"] if c["rule"] == "go" and c["outcome"] == "slow_share")
    assert go["conditions"]["effect_up_at_least_go"]["ok"]
    assert not go["conditions"]["control_ratio"]["ok"]


def test_t50_effect_alone_can_go(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, t50_effect=0.4, sd=0.01))
    d = report["decision"]
    assert d["rule"] == "go"
    assert [c["outcome"] for c in d["checks"] if c["rule"] == "go" and c["holds"]] == ["t50"]


def test_excluded_minutes_are_dropped(tmp_path: Path) -> None:
    cfg = make_config()
    n = cfg.session.analysis_minutes
    specs = storm_scenario(cfg, sd=0.01, t50_sd=0.02)
    # Exclude the first 10 minutes of the first rain episode and poison them.
    for s in specs[:3]:
        s.excluded = block(n, (int(np.flatnonzero(s.l50)[0]), 10))
        s.excluded_value = 5.0
    report = _run(tmp_path, specs)
    assert report["decision"]["rule"] == "nogo"
    main = report["primary"]["outcomes"]["slow_share"]["main"]
    assert abs(main["effect"]) < 1.0
    assert [d["n"] for d in main["per_day"]] == [80, 80, 80]
    # labels still come from radar on excluded minutes
    assert [d["n_label_minutes"] for d in main["per_day"]] == [90, 90, 90]


def test_deterministic_under_fixed_seeds(tmp_path: Path) -> None:
    cfg = make_config()
    specs = storm_scenario(cfg, spy_effect=0.05)
    _run(tmp_path / "a", specs)
    _run(tmp_path / "b", specs)
    for name in ("killtest_report.json", "verdict.json", "killtest_report.md"):
        a = (tmp_path / "a" / "results" / name).read_text()
        b = (tmp_path / "b" / "results" / name).read_text()
        assert a == b, name


def test_seed_changes_draws(tmp_path: Path) -> None:
    cfg = make_config()
    specs = storm_scenario(cfg, spy_effect=0.01)
    base = _run(tmp_path / "a", specs)["primary"]["outcomes"]["slow_share"]["main"]
    seeds = cfg.seeds.model_copy(update={"permutation": 1, "bootstrap": 1})
    other_cfg = cfg.model_copy(update={"seeds": seeds})
    other = _run(tmp_path / "b", specs, cfg=other_cfg)["primary"]["outcomes"]["slow_share"]["main"]
    assert base["effect"] == other["effect"]
    assert base["interval"] != other["interval"]
    assert base["permutation"]["n_extreme"] != other["permutation"]["n_extreme"]


def test_gate0_fail_stops_and_overrides(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(
        tmp_path,
        storm_scenario(cfg, spy_effect=0.12),
        gate0_kw={"forward_ms": 3.0, "reverse_ms": -3.0},
    )
    d = report["decision"]
    assert d["rule"] == "gate0_fail"
    assert d["outcome"] == "null"
    assert d["rule_without_gate0"] == "go"
    v = _verdict(tmp_path)
    assert v["gate0"]["passed"] is False
    assert v["outcome"] == "null"


def test_gate0_fail_without_storm_data_writes_stub(tmp_path: Path) -> None:
    cfg = make_config()
    dry_only = [s for s in storm_scenario(cfg) if s.day in DRY_DAYS]
    cfg, paths = _setup(tmp_path, dry_only, gate0_kw={"forward_ms": 3.0, "reverse_ms": -3.0})
    report = killtest.execute(cfg, paths, prov=PROV)
    assert report["decision"]["rule"] == "gate0_fail"
    assert not (tmp_path / "results" / "verdict.json").exists()
    assert "stopped at Gate 0" in (tmp_path / "results" / "killtest_report.md").read_text()


def test_gate0_review_holds_verdict_at_null(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(
        tmp_path,
        storm_scenario(cfg, spy_effect=0.12),
        gate0_kw={"forward_ms": 3.775, "reverse_ms": -4.225},
    )
    d = report["decision"]
    assert d["rule"] == "gate0_review"
    assert d["outcome"] == "null"
    assert d["flag_for_g1"]


def test_missing_control_blocks_verdict(tmp_path: Path) -> None:
    cfg = make_config()
    specs = storm_scenario(cfg, spy_effect=0.12)
    for s in specs:
        s.include_nq = False
    c, paths = _setup(tmp_path, specs)
    with pytest.raises(ValueError, match="control missing"):
        killtest.execute(c, paths, prov=PROV)
    report = json.loads((tmp_path / "results" / "killtest_report.json").read_text())
    # Without the control, Go cannot hold: the ratio is undefined.
    assert report["decision"]["rule"] != "go"
    assert report["verdict_file"] is None


def test_cli_and_write_outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_config()
    _, paths = _setup(tmp_path, storm_scenario(cfg, spy_effect=0.12))
    cfg_file = write_config(cfg, tmp_path / "project.yaml")
    monkeypatch.setattr(killtest, "provenance", lambda: PROV)
    argv = ["--all", "--config", str(cfg_file), "--write-outcome"]
    assert (
        run_stage(
            "analysis.killtest",
            killtest.run,
            argv=argv,
            paths=paths,
            add_arguments=killtest.add_arguments,
        )
        == EXIT_OK
    )
    assert load_config(cfg_file).outcome is Outcome.STRONG
    assert _verdict(tmp_path)["outcome"] == "strong"
    argv = ["--date", "2024-07-10", "--config", str(cfg_file)]
    assert (
        run_stage(
            "analysis.killtest",
            killtest.run,
            argv=argv,
            paths=paths,
            add_arguments=killtest.add_arguments,
        )
        == EXIT_FAILURE
    )


def test_write_outcome_keeps_comment(tmp_path: Path) -> None:
    src = Path(__file__).resolve().parents[1] / "config" / "project.yaml"
    dst = tmp_path / "project.yaml"
    dst.write_text(src.read_text())
    killtest.write_outcome(Outcome.NULL, dst)
    line = next(x for x in dst.read_text().splitlines() if x.startswith("outcome:"))
    assert line.startswith('outcome: "null"')
    assert "# strong | partial" in line
    assert load_config(dst).outcome is Outcome.NULL


def test_dose_subset_uses_top_tercile(tmp_path: Path) -> None:
    cfg = make_config()
    report = _run(tmp_path, storm_scenario(cfg, sd=0.01, t50_sd=0.02))
    labels = report["labels"]
    total = sum(report["labels"]["rain_minutes_per_day"])
    assert sum(labels["dose_minutes_per_day"]) == pytest.approx(total / 3, abs=2)


def test_report_json_is_complete(tmp_path: Path) -> None:
    cfg = make_config()
    _run(tmp_path, storm_scenario(cfg, spy_effect=0.12))
    report = json.loads((tmp_path / "results" / "killtest_report.json").read_text())
    assert report["config"]["killtest"]["permutations"] == 5000
    assert len(report["inputs"]["files"]) == 6
    assert all(len(f["sha256"]) == 64 for f in report["inputs"]["files"])
    prim = report["primary"]["outcomes"]["slow_share"]
    assert len(prim["main"]["per_day"]) == len(STORM_DAYS)
    assert prim["main"]["bootstrap"]["resamples"] == 2000
    sec = report["secondary"]
    for key in (
        "a_alt_baseline",
        "b_within_day_did",
        "c_extended",
        "d_leading_edge",
        "e_clock_offset",
        "f_wide_buffer",
        "hail_brightband_excluded",
    ):
        assert key in sec
    assert sec["c_extended"]["status"] == "not available"
    assert sec["d_leading_edge"]["large_trigger_subset"]["status"] == "not available"
    did = sec["b_within_day_did"]["es_spy.slow_share"]
    assert did["effect"] == pytest.approx(12.0, abs=2.0)
    assert did["p_value"] < 0.01


def test_portable_path_never_records_absolute_paths(tmp_path: Path) -> None:
    from pipeline.paths import Paths

    repo, external = tmp_path / "repo", tmp_path / "elsewhere" / "data"
    inside = Paths(root=repo)
    outside = Paths(root=repo, data_root=external)
    assert killtest._portable_path(repo / "data/features/d.parquet", inside) == (
        "data/features/d.parquet"
    )
    assert killtest._portable_path(external / "features/d.parquet", outside) == (
        "data/features/d.parquet"
    )
    assert killtest._portable_path(tmp_path / "other/x.parquet", outside) == "x.parquet"
