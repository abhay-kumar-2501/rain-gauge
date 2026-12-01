"""Gate 0 (FR-12) on synthetic P6 histograms."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pipeline.analysis import gate0
from pipeline.cli import EXIT_OK, run_stage
from pipeline.contracts import Pair
from pipeline.paths import Paths
from tests.synthetic import DRY_DAYS, make_config, make_histogram, write_config, write_histogram

DAY = DRY_DAYS[0]


def _report(**kw: Any) -> dict[str, Any]:
    cfg = make_config()
    report, _ = gate0.gate0_report(cfg, DAY, make_histogram(cfg, DAY, **kw), None, None)
    return report


def test_planted_mode_passes() -> None:
    r = _report()
    assert r["status"] == "pass"
    assert r["passed"] is True
    assert r["mode_loc_ms"] == pytest.approx(4.025)  # centre of the bin holding 4.0 ms
    # Gaussian with sigma 50 us: FWHM 2.355 sigma = 118 us, within one bin of resolution.
    assert r["fwhm_ms"] == pytest.approx(0.118, abs=0.05)
    assert r["reverse_mode_loc_ms"] == pytest.approx(-4.025)
    assert r["clock_offset_ms"] == pytest.approx(0.0)
    assert r["peak_to_baseline_sd"] > 10
    checks = {c["check"]: c["ok"] for c in r["sanity_checks"]}
    assert checks["forward_mode"] and checks["fwhm"] and checks["reverse_mode"]
    assert checks["control_es_nq"] is None


def test_mode_outside_window_fails() -> None:
    r = _report(forward_ms=3.0, reverse_ms=-3.0)
    assert r["status"] == "fail"
    assert r["passed"] is False


def test_near_miss_without_offset_fails() -> None:
    r = _report(forward_ms=3.78, reverse_ms=-3.78)
    assert r["status"] == "fail"


def test_near_miss_explained_by_clock_offset_is_review() -> None:
    # True latency 4.0 ms, clock offset -0.225 ms: forward at 3.775, reverse at -4.225.
    r = _report(forward_ms=3.775, reverse_ms=-4.225)
    assert r["status"] == "review"
    assert r["review"] is True
    assert r["passed"] is False
    assert r["clock_offset_ms"] == pytest.approx(-0.2, abs=0.05)


def test_miss_beyond_margin_fails_even_with_offset() -> None:
    r = _report(forward_ms=3.5, reverse_ms=-4.5)
    assert r["status"] == "fail"


def test_control_histogram_checks() -> None:
    cfg = make_config()
    main = make_histogram(cfg, DAY)
    ctrl = make_histogram(
        cfg, DAY, pair=Pair.ES_NQ, forward_ms=0.03, reverse_ms=-0.03, slow_rate=0.0
    )
    report, _ = gate0.gate0_report(cfg, DAY, main, ctrl, None)
    checks = {c["check"]: c["ok"] for c in report["sanity_checks"]}
    assert checks["control_es_nq_mode"] is True


def test_excluded_minutes_are_dropped() -> None:
    cfg = make_config()
    hist = make_histogram(cfg, DAY)
    minutes = set(cfg.session.minutes_utc(DAY).to_list()[:30])
    full, n_full, _ = gate0.pooled_counts(cfg, hist, DAY, Pair.ES_SPY, None)
    part, n_part, _ = gate0.pooled_counts(cfg, hist, DAY, Pair.ES_SPY, minutes)
    assert n_full - n_part == 30
    assert part.sum() < full.sum()


def test_cli_writes_report_and_figure(tmp_path: Path) -> None:
    cfg = make_config()
    paths = Paths(root=tmp_path)
    write_histogram(paths, make_histogram(cfg, DAY), DAY, Pair.ES_SPY)
    cfg_file = write_config(cfg, tmp_path / "project.yaml")
    code = run_stage(
        "analysis.gate0", gate0.run, argv=["--all", "--config", str(cfg_file)], paths=paths
    )
    assert code == EXIT_OK
    report = json.loads((tmp_path / "results" / f"gate0_{DAY}.json").read_text())
    assert report["status"] == "pass"
    assert (tmp_path / report["figure"]).stat().st_size > 1000
