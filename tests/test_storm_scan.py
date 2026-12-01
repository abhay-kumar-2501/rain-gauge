"""Tests for the storm-day selection rule, dry matching and the config writer (T02)."""

from __future__ import annotations

import shutil
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from pipeline.config import load_config
from pipeline.paths import default_paths
from pipeline.storm_scan import (
    SCAN_SCHEMA,
    Confirmed,
    confirm_candidates,
    dry_candidates,
    parse_vix,
    rank_storms,
    results_frame,
    select,
    summer_sessions,
    write_config_dates,
)


def conf(
    day: date, l50: int, l25: int | None = None, wide: float = 0.0, peak: float = 20.0
) -> Confirmed:
    return Confirmed(
        day=day,
        L50_minutes=l50,
        L25_minutes=l25 if l25 is not None else l50,
        peak_L50=peak,
        peak_L25=peak,
        peak_Rmax=80.0,
        peak_L25_wide=wide,
        peak_L50_wide=0.0,
        hail_bb_minutes=0,
        missing_slots=0,
        first_rain_minute=None,
        last_rain_minute=None,
    )


def scan_row(
    day: date,
    est50: int = 0,
    est25: int = 0,
    dry: bool = False,
    vix: float = 15.0,
    eligible: bool = True,
) -> dict[str, object]:
    return {
        "date": day,
        "weekday": day.strftime("%a"),
        "eligible": eligible,
        "ineligible_reason": None if eligible else "FOMC day",
        "n_steps": 39,
        "n_missing_steps": 0,
        "est_L50_minutes": est50,
        "est_L25_minutes": est25,
        "scan_peak_L50": float(est50),
        "scan_peak_L25": float(est25),
        "scan_peak_Rmax": 0.0,
        "scan_peak_L25_wide": 0.0 if dry else 30.0,
        "scan_dry": dry,
        "vix": vix,
    }


def frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=SCAN_SCHEMA, orient="row").sort("date")


class FakeConfirmer:
    def __init__(self, truth: dict[date, Confirmed]) -> None:
        self.truth = truth
        self.calls: list[date] = []

    def __call__(self, day: date) -> Confirmed:
        self.calls.append(day)
        return self.truth.get(day, conf(day, 0))


def test_summer_sessions_2025() -> None:
    sessions = summer_sessions(2025)
    assert len(sessions) == 63  # Juneteenth and Independence Day closed
    assert date(2025, 6, 19) not in {s.day for s in sessions}
    reasons = {s.day: s.reason for s in sessions if s.reason}
    assert reasons == {
        date(2025, 6, 18): "FOMC day",
        date(2025, 7, 3): "early close",
        date(2025, 7, 30): "FOMC day",
    }


def test_summer_sessions_respect_whole_day_exclusions() -> None:
    exclusions = pl.DataFrame(
        {"date": [date(2025, 8, 1), date(2025, 8, 4)], "start_et": [None, "10:00"]},
        schema={"date": pl.Date(), "start_et": pl.String()},
    )
    reasons = {s.day: s.reason for s in summer_sessions(2025, exclusions)}
    assert reasons[date(2025, 8, 1)] == "whole-day exclusion"
    assert reasons[date(2025, 8, 4)] is None  # partial-day rows only remove minutes


def test_parse_vix_skips_missing() -> None:
    text = (
        "observation_date,VIXCLS\n2025-07-03,16.38\n2025-07-04,.\n2025-07-07,17.79\n2025-07-08,\n"
    )
    assert parse_vix(text) == {date(2025, 7, 3): 16.38, date(2025, 7, 7): 17.79}


def test_rank_storms_threshold_and_ties() -> None:
    d = [date(2025, 7, i) for i in (7, 8, 9, 10, 11)]
    confirmed = {
        d[0]: conf(d[0], 45, peak=20),
        d[1]: conf(d[1], 45, peak=30),  # same minutes, higher peak ranks first
        d[2]: conf(d[2], 29),  # below 30 minutes
        d[3]: conf(d[3], 90),
        d[4]: conf(d[4], 120),  # ineligible
    }
    ranked = rank_storms(confirmed, set(d[:4]), "L50", 30)
    assert [c.day for c in ranked] == [d[3], d[1], d[0]]


def test_confirmation_continues_while_estimates_are_close() -> None:
    days = [date(2025, 6, 2) + timedelta(days=i) for i in range(15)]
    ests = [200, 180, 160, 150, 140, 130, 120, 110, 100, 90, 85, 60, 20, 10, 10]
    scan = frame([scan_row(d, est50=e) for d, e in zip(days, ests, strict=True)])
    truth = {d: conf(d, e) for d, e in zip(days, ests, strict=True)}
    confirmer = FakeConfirmer(truth)
    confirmed: dict[date, Confirmed] = {}
    confirm_candidates(scan, "L50", confirmer, confirmed, k=6, confirm_top=10, margin=20)
    # 6th best confirmed = 130; continue while estimate >= 110; 10 minimum anyway.
    assert len(confirmer.calls) == 10
    confirmer = FakeConfirmer(truth)
    confirmed = {}
    confirm_candidates(scan, "L50", confirmer, confirmed, k=6, confirm_top=3, margin=20)
    assert confirmer.calls == days[:8]


def test_dry_candidates_same_weekday_month_vix() -> None:
    storm = date(2025, 7, 15)  # Tuesday, VIX 16
    rows = [
        scan_row(storm, est50=100, vix=16.0),
        scan_row(date(2025, 7, 1), dry=True, vix=20.0),
        scan_row(date(2025, 7, 8), dry=True, vix=16.5),
        scan_row(date(2025, 7, 22), dry=False, vix=16.0),  # wet
        scan_row(date(2025, 7, 29), dry=True, vix=15.5, eligible=False),  # FOMC-like
        scan_row(date(2025, 7, 16), dry=True, vix=16.0),  # Wednesday
        scan_row(date(2025, 8, 5), dry=True, vix=16.0),  # Tuesday, next month
    ]
    scan = frame(rows)
    got = dry_candidates(scan, storm, 16.0, {storm}, "same_month", 3)
    assert got == [date(2025, 7, 8), date(2025, 7, 1)]
    wider = dry_candidates(scan, storm, 16.0, {storm}, "within_weeks", 3)
    assert wider == [date(2025, 8, 5), date(2025, 7, 8), date(2025, 7, 1)]


def _season() -> tuple[pl.DataFrame, dict[date, Confirmed]]:
    storms = [date(2025, 6, 3), date(2025, 6, 26), date(2025, 7, 15), date(2025, 7, 16)]
    rows = [
        scan_row(d, est50=m, est25=m + 30, vix=15 + i)
        for i, (d, m) in enumerate(zip(storms, [60, 90, 120, 50], strict=True))
    ]
    truth = {d: conf(d, m, wide=40) for d, m in zip(storms, [60, 90, 120, 50], strict=True)}
    dry = {
        date(2025, 6, 10): 15.2,  # Tue
        date(2025, 6, 17): 15.0,  # Tue, nearer VIX for 3 Jun storm (VIX 15)
        date(2025, 6, 12): 16.1,  # Thu, the only Thursday: matches 26 Jun (VIX 16)
        date(2025, 7, 8): 17.0,  # Tue, fails the full-resolution check below
        date(2025, 7, 22): 17.5,  # Tue
        date(2025, 7, 23): 18.0,  # Wed
    }
    rows += [scan_row(d, dry=True, vix=v) for d, v in dry.items()]
    truth[date(2025, 7, 8)] = conf(date(2025, 7, 8), 0, wide=3.0)
    return frame(rows), truth


def test_select_ranks_and_matches() -> None:
    cfg = load_config()
    scan, truth = _season()
    confirmer = FakeConfirmer(truth)
    sel = select(scan, 2025, cfg, confirmer, confirm_top=10)
    assert sel.rule == "L50"
    assert sel.storms == [date(2025, 7, 15), date(2025, 6, 26), date(2025, 6, 3), date(2025, 7, 16)]
    assert sel.dry == [date(2025, 7, 22), date(2025, 6, 12), date(2025, 6, 17), date(2025, 7, 23)]
    assert sel.match_tier == ["same_month"] * 4
    assert any("2025-07-08" in n and "failed" in n for n in sel.notes)
    res = results_frame(scan, sel)
    roles = dict(zip(res["date"].to_list(), res["role"].to_list(), strict=True))
    assert roles[date(2025, 7, 15)] == "killtest_storm"
    assert roles[date(2025, 7, 16)] == "extended_storm"
    assert roles[date(2025, 7, 23)] == "extended_dry"


def test_select_falls_back_to_l25() -> None:
    cfg = load_config()
    days = [date(2025, 6, 2), date(2025, 6, 3), date(2025, 6, 4), date(2025, 6, 5)]
    scan = frame([scan_row(d, est50=10, est25=60) for d in days])
    truth = {d: conf(d, l50=10, l25=60 + i) for i, d in enumerate(days)}
    sel = select(scan, 2025, cfg, FakeConfirmer(truth), confirm_top=10)
    assert sel.rule == "L25"
    assert sel.storms == days[::-1]
    assert any("rule L50: only 0" in n for n in sel.notes)


def test_select_reports_no_rule() -> None:
    cfg = load_config()
    scan = frame([scan_row(date(2025, 6, 2), est50=40, est25=40)])
    sel = select(
        scan,
        2025,
        cfg,
        FakeConfirmer({date(2025, 6, 2): conf(date(2025, 6, 2), 40)}),
        confirm_top=10,
    )
    assert sel.rule is None and sel.storms == []


def test_write_config_dates_only_touches_date_keys(tmp_path: Path) -> None:
    src = default_paths().config_file
    dst = tmp_path / "project.yaml"
    shutil.copy(src, dst)
    values = {
        "killtest_storm": [date(2025, 7, 15), date(2025, 6, 26), date(2025, 6, 3)],
        "killtest_dry": [date(2025, 7, 22), date(2025, 6, 12), date(2025, 6, 17)],
        "extended_storm": [date(2025, 7, 16)],
        "extended_dry": [date(2025, 7, 23)],
    }
    write_config_dates(dst, values)
    cfg = load_config(dst)
    assert list(cfg.dates.killtest_storm) == values["killtest_storm"]
    assert list(cfg.dates.extended_dry) == values["extended_dry"]
    before, after = src.read_text().splitlines(), dst.read_text().splitlines()
    changed = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert len(changed) == 4
    assert all(b.split(":")[0].strip() in values for _, b in changed)
    assert "# filled by the radar rule" in dst.read_text()  # comments kept
    with pytest.raises(ValueError, match="refusing"):
        write_config_dates(dst, {"heldout_months": []})
