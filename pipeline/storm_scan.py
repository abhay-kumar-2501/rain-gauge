"""T02 storm-day scan: pick the kill-test dates by the pre-registered radar rule.

Implements "Storm-day selection (fixed rule)" and the storm-rule fallback in PRECOMMIT.md:

1. **Scan.** Every regular NYSE session from 1 June to 31 August of ``--summer`` (default
   2025) is sampled at ``--step-minutes`` (10) from the open to the close (09:30-16:00 ET,
   UTC slots derived with ``zoneinfo``). Each PrecipRate field is streamed from the bucket
   into memory, sampled on the corridor (:mod:`pipeline.path_rain`) and dropped: no radar
   is written to disk (the brief allows up to ~200 MB; the scan uses none). The estimate
   of rain minutes is ``step x (number of samples with L50 > 10 km)``.
2. **Confirm.** Candidates are re-run at full 2-minute resolution with P5
   (:func:`pipeline.path_rain.compute_day`, streaming), which also writes
   ``data/weather/<date>.parquet`` and ``manifests/mrms/<date>.csv``. At least
   ``--confirm-top`` (10) candidates, in order of the estimate, are confirmed; confirmation
   continues while the next candidate's estimate is within ``CONFIRM_MARGIN_MIN`` (20 min,
   two samples) of the K-th best confirmed count, up to ``CONFIRM_CAP`` days, so the
   top-K ranking does not depend on the coarse estimate.
3. **Rank.** Days with at least ``weather.min_storm_minutes`` (30) session minutes with
   ``L50`` > ``weather.l50_km_threshold`` (10 km) qualify, ranked by those minutes (ties:
   higher peak ``L50``, then earlier date). Ranks 1-3 are the kill-test storm days, ranks
   4-``secondary.K_extended`` the extended sample. Fallback (pre-registered): if fewer
   than 3 days qualify, the rule is re-run with ``L25`` > ``weather.l25_km_threshold``;
   if that still gives fewer than 3, the previous summer is scanned (2025 -> 2024 -> 2023).
4. **Dry match.** For each storm day in rank order: a day with the same weekday in the
   same month, radar-dry on the wide corridor all session (``L25_wide`` = 0, i.e. no
   cell above 25 mm/h within +-25 km, first at the 10-minute samples, then confirmed
   at full resolution), not already used, with the nearest VIX close (FRED ``VIXCLS``,
   the pre-registered free volatility proxy; ties: earlier date). If no such day exists,
   the match widens to the same weekday within +-``matching.within_weeks`` weeks inside
   the scanned summer; the tier used is recorded.

Eligibility (both arms): a full NYSE session (``exchange_calendars`` XNYS; early closes
excluded), not a scheduled FOMC statement day (PRECOMMIT removes FOMC days from the
analysis, so such a day would contribute no minutes), and no whole-day row in
``config/exclusions.csv``. Ineligible days are still scanned and reported.

Outputs: ``results/storm_scan_<summer>.parquet`` (one row per session day),
``results/storm_scan_<summer>.md`` (ranked report) and
``manifests/mrms_scan/<summer>.csv`` (key and SHA-256 of every scanned file).
``--write-config`` writes the dates to ``config/project.yaml`` (``dates.killtest_storm``,
``killtest_dry``, ``extended_storm``, ``extended_dry`` only).

``--all`` runs the selection; ``--date D`` scans and confirms one day and logs its labels
(no selection), e.g. to check a single candidate.
"""

from __future__ import annotations

import argparse
import io
import re
import threading
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from pipeline.cli import StageContext, run_stage
from pipeline.config import ConfigError, ProjectConfig, load_config, load_exclusions
from pipeline.contracts import WEATHER
from pipeline.geometry import Corridor
from pipeline.mrms import (
    ManifestRow,
    ObjectInfo,
    Product,
    S3Store,
    Store,
    check_grid,
    decode,
    manifest_frame,
    manifest_path,
    plan,
    prefetch,
    read_manifest,
    slots,
    write_manifest,
)
from pipeline.path_rain import CorridorSampler, compute_day, field_labels, write_weather
from pipeline.paths import Paths

DEFAULT_SUMMER = 2025
FALLBACK_SUMMERS: dict[int, int] = {2025: 2024, 2024: 2023}
"""Next summer to scan under the storm-rule fallback (PRECOMMIT allows 2023-2025)."""

N_VERDICT = 3
"""Kill-test storm days (the verdict sample)."""

CONFIRM_MARGIN_MIN = 20
CONFIRM_CAP = 20

VIX_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS"
"""FRED CBOE Volatility Index daily close (free CSV, no key)."""

FOMC_DAYS: frozenset[date] = frozenset(
    date(int(d[:4]), int(d[5:7]), int(d[8:]))
    for d in (
        "2023-02-01",
        "2023-03-22",
        "2023-05-03",
        "2023-06-14",
        "2023-07-26",
        "2023-09-20",
        "2023-11-01",
        "2023-12-13",
        "2024-01-31",
        "2024-03-20",
        "2024-05-01",
        "2024-06-12",
        "2024-07-31",
        "2024-09-18",
        "2024-11-07",
        "2024-12-18",
        "2025-01-29",
        "2025-03-19",
        "2025-05-07",
        "2025-06-18",
        "2025-07-30",
        "2025-09-17",
        "2025-10-29",
        "2025-12-10",
    )
)
"""Scheduled FOMC statement days (federalreserve.gov FOMC meeting calendars)."""

RULE_LABELS: tuple[str, ...] = ("L50", "L25")
"""The primary rule label, then the pre-registered fallback label."""


# --- calendar --------------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionDay:
    """A regular NYSE session in the scanned summer and whether it may be selected."""

    day: date
    reason: str | None
    """Why the day cannot be a storm or dry day (None = eligible)."""

    @property
    def eligible(self) -> bool:
        """True if the day may be selected."""
        return self.reason is None


def summer_sessions(summer: int, exclusions: pl.DataFrame | None = None) -> list[SessionDay]:
    """All XNYS sessions from 1 June to 31 August, flagged for eligibility."""
    import exchange_calendars as xcals

    cal = xcals.get_calendar("XNYS", start=f"{summer}-01-01", end=f"{summer}-12-31")
    sessions = cal.sessions_in_range(f"{summer}-06-01", f"{summer}-08-31")
    early = {d.date() for d in cal.early_closes}
    whole_day: set[date] = set()
    if exclusions is not None and exclusions.height:
        whole_day = set(exclusions.filter(pl.col("start_et").is_null())["date"].to_list())
    out: list[SessionDay] = []
    for ts in sessions:
        d = ts.date()
        reason = (
            "early close"
            if d in early
            else "FOMC day"
            if d in FOMC_DAYS
            else "whole-day exclusion"
            if d in whole_day
            else None
        )
        out.append(SessionDay(d, reason))
    return out


# --- volatility proxy ------------------------------------------------------------------------


def parse_vix(csv_text: str) -> dict[date, float]:
    """FRED VIXCLS CSV -> {date: close}; FRED marks holidays with '.' or blanks."""
    df = pl.read_csv(io.StringIO(csv_text), infer_schema=False)
    date_col, value_col = df.columns[0], df.columns[1]
    df = df.filter(pl.col(value_col).str.contains(r"^\d")).select(
        pl.col(date_col).str.to_date("%Y-%m-%d"), pl.col(value_col).cast(pl.Float64)
    )
    return dict(zip(df[date_col].to_list(), df[value_col].to_list(), strict=True))


def load_vix(paths: Paths, *, refresh: bool = False) -> tuple[dict[date, float], str]:
    """Fetch (or reuse) ``data/external/VIXCLS.csv``; return closes and the file's SHA-256."""
    from pipeline.mrms import sha256

    path = paths.data_dir / "external" / "VIXCLS.csv"
    if refresh or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(VIX_URL, headers={"User-Agent": "rain-gauge-pipeline"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            path.write_bytes(resp.read())
    data = path.read_bytes()
    return parse_vix(data.decode("utf-8")), sha256(data)


# --- bandwidth accounting -------------------------------------------------------------------


class CountingStore:
    """Wraps a :class:`Store` and counts downloaded bytes (thread-safe)."""

    def __init__(self, inner: Store) -> None:
        self.inner = inner
        self.bytes = 0
        self.files = 0
        self._lock = threading.Lock()

    def list(self, prefix: str) -> list[ObjectInfo]:
        return self.inner.list(prefix)

    def get(self, key: str) -> bytes:
        data = self.inner.get(key)
        with self._lock:
            self.bytes += len(data)
            self.files += 1
        return data


# --- scan ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayScan:
    """Coarse (every ``step``) PrecipRate labels for one session."""

    day: date
    n_steps: int
    n_missing: int
    L50: tuple[float, ...]
    L25: tuple[float, ...]
    Rmax: tuple[float, ...]
    L25_wide: tuple[float, ...]
    manifest: tuple[ManifestRow, ...]


def scan_day(
    store: Store,
    cfg: ProjectConfig,
    sampler: CorridorSampler,
    day: date,
    step_minutes: int,
) -> DayScan:
    """Stream the session's PrecipRate at ``step_minutes`` and label each sample."""
    start, end = cfg.session.bounds_utc(day, trimmed=False)
    entries = plan(store, Product.PRECIP_RATE, slots(start, end, step_minutes))
    rows: list[ManifestRow] = [ManifestRow(e, None) for e in entries if e.missing]
    l50: list[float] = []
    l25: list[float] = []
    rmax: list[float] = []
    l25w: list[float] = []
    for e, data, digest in prefetch(store, entries):
        rows.append(ManifestRow(e, digest))
        grid, field_ = decode(data, Product.PRECIP_RATE)
        check_grid(grid, sampler.grid)
        assert e.valid_utc is not None
        lab = field_labels(e.valid_utc, sampler.sample(field_), None, sampler.corridor)
        l50.append(lab.L50)
        l25.append(lab.L25)
        rmax.append(lab.Rmax_path)
        l25w.append(lab.L25_wide)
    n_missing = sum(e.missing for e in entries)
    return DayScan(
        day, len(entries), n_missing, tuple(l50), tuple(l25), tuple(rmax), tuple(l25w), tuple(rows)
    )


SCAN_SCHEMA = pl.Schema(
    {
        "date": pl.Date(),
        "weekday": pl.String(),
        "eligible": pl.Boolean(),
        "ineligible_reason": pl.String(),
        "n_steps": pl.Int32(),
        "n_missing_steps": pl.Int32(),
        "est_L50_minutes": pl.Int32(),
        "est_L25_minutes": pl.Int32(),
        "scan_peak_L50": pl.Float64(),
        "scan_peak_L25": pl.Float64(),
        "scan_peak_Rmax": pl.Float64(),
        "scan_peak_L25_wide": pl.Float64(),
        "scan_dry": pl.Boolean(),
        "vix": pl.Float64(),
    }
)


def scan_frame(
    scans: Sequence[DayScan],
    sessions: Sequence[SessionDay],
    vix: dict[date, float],
    cfg: ProjectConfig,
    step_minutes: int,
) -> pl.DataFrame:
    """Per-day scan statistics in :data:`SCAN_SCHEMA`."""
    by_day = {s.day: s for s in sessions}
    l50_thr, l25_thr = cfg.weather.l50_km_threshold, cfg.weather.l25_km_threshold

    def peak(xs: tuple[float, ...]) -> float | None:
        return max(xs) if xs else None

    records = []
    for s in scans:
        sess = by_day[s.day]
        records.append(
            {
                "date": s.day,
                "weekday": s.day.strftime("%a"),
                "eligible": sess.eligible,
                "ineligible_reason": sess.reason,
                "n_steps": s.n_steps,
                "n_missing_steps": s.n_missing,
                "est_L50_minutes": step_minutes * sum(x > l50_thr for x in s.L50),
                "est_L25_minutes": step_minutes * sum(x > l25_thr for x in s.L25),
                "scan_peak_L50": peak(s.L50),
                "scan_peak_L25": peak(s.L25),
                "scan_peak_Rmax": peak(s.Rmax),
                "scan_peak_L25_wide": peak(s.L25_wide),
                "scan_dry": s.n_missing == 0 and all(x == 0 for x in s.L25_wide),
                "vix": vix.get(s.day),
            }
        )
    return pl.DataFrame(records, schema=SCAN_SCHEMA, orient="row").sort("date")


# --- confirmation (full resolution) ---------------------------------------------------------


@dataclass(frozen=True)
class Confirmed:
    """Full-resolution (per-minute) summary of one session."""

    day: date
    L50_minutes: int
    L25_minutes: int
    peak_L50: float
    peak_L25: float
    peak_Rmax: float
    peak_L25_wide: float
    peak_L50_wide: float
    hail_bb_minutes: int
    missing_slots: int
    first_rain_minute: str | None
    last_rain_minute: str | None


def summarize_weather(
    day: date, df: pl.DataFrame, cfg: ProjectConfig, missing_slots: int
) -> Confirmed:
    """Summarise a ``WEATHER`` table for ranking and dry-day checks."""
    rain = df.filter(pl.col("L50") > cfg.weather.l50_km_threshold)

    def et(fn: str) -> str | None:
        if rain.height == 0:
            return None
        t = getattr(rain["minute_utc"], fn)()
        return str(t.astimezone(cfg.session.zone).strftime("%H:%M"))

    return Confirmed(
        day=day,
        L50_minutes=rain.height,
        L25_minutes=df.filter(pl.col("L25") > cfg.weather.l25_km_threshold).height,
        peak_L50=float(df["L50"].max() or 0.0),  # type: ignore[arg-type]
        peak_L25=float(df["L25"].max() or 0.0),  # type: ignore[arg-type]
        peak_Rmax=float(df["Rmax_path"].max() or 0.0),  # type: ignore[arg-type]
        peak_L25_wide=float(df["L25_wide"].max() or 0.0),  # type: ignore[arg-type]
        peak_L50_wide=float(df["L50_wide"].max() or 0.0),  # type: ignore[arg-type]
        hail_bb_minutes=int(df["hail_or_brightband"].sum()),
        missing_slots=missing_slots,
        first_rain_minute=et("min"),
        last_rain_minute=et("max"),
    )


Confirmer = Callable[[date], Confirmed]


def make_confirmer(
    store: Store, cfg: ProjectConfig, paths: Paths, sampler: CorridorSampler, *, force: bool
) -> Confirmer:
    """Full-resolution P5 run (streaming) that also writes the weather parquet + manifest.

    A day whose weather parquet and manifest already exist is summarised from them
    (unless ``force``), so an interrupted scan resumes without re-downloading.
    """

    def confirm(day: date) -> Confirmed:
        out, mpath = paths.weather(day), manifest_path(paths, day)
        if out.exists() and mpath.exists() and not force:
            df = WEATHER.validate(pl.read_parquet(out))
            n_missing = read_manifest(mpath).filter(status="missing").height
            return summarize_weather(day, df, cfg, n_missing)
        df, manifest = compute_day(cfg, paths, day, store=store, sampler=sampler)
        write_weather(paths, day, df)
        return summarize_weather(day, df, cfg, sum(r.entry.missing for r in manifest))

    return confirm


# --- selection -----------------------------------------------------------------------------


@dataclass
class Selection:
    """Outcome of the rule for one summer."""

    summer: int
    rule: str | None
    """``L50`` (primary), ``L25`` (fallback) or None (fewer than 3 days qualify)."""
    storms: list[date] = field(default_factory=list)
    dry: list[date | None] = field(default_factory=list)
    match_tier: list[str | None] = field(default_factory=list)
    confirmed: dict[date, Confirmed] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def minutes_of(c: Confirmed, label: str) -> int:
    """Confirmed rule minutes for ``label`` (``L50`` or ``L25``)."""
    return c.L50_minutes if label == "L50" else c.L25_minutes


def peak_of(c: Confirmed, label: str) -> float:
    """Confirmed peak path length for ``label``."""
    return c.peak_L50 if label == "L50" else c.peak_L25


def confirm_candidates(
    scan: pl.DataFrame,
    label: str,
    confirm: Confirmer,
    confirmed: dict[date, Confirmed],
    *,
    k: int,
    confirm_top: int,
    margin: int = CONFIRM_MARGIN_MIN,
    cap: int = CONFIRM_CAP,
) -> None:
    """Confirm eligible candidates in order of their estimate (see module docstring)."""
    est = f"est_{label}_minutes"
    order = (
        scan.filter(pl.col("eligible") & (pl.col(est) > 0))
        .sort([est, f"scan_peak_{label}", "date"], descending=[True, True, False])
        .select("date", est)
        .rows()
    )
    for n_done, (day, estimate) in enumerate(order):
        if n_done >= cap:
            break
        if n_done >= confirm_top:
            counts = sorted((minutes_of(c, label) for c in confirmed.values()), reverse=True)
            kth = counts[k - 1] if len(counts) >= k else 0
            if estimate < kth - margin:
                break
        if day not in confirmed:
            confirmed[day] = confirm(day)


def rank_storms(
    confirmed: dict[date, Confirmed],
    eligible: set[date],
    label: str,
    min_minutes: int,
) -> list[Confirmed]:
    """Qualifying confirmed days, best first (minutes, then peak, then earlier date)."""
    qual = [
        c for d, c in confirmed.items() if d in eligible and minutes_of(c, label) >= min_minutes
    ]
    return sorted(qual, key=lambda c: (-minutes_of(c, label), -peak_of(c, label), c.day))


def dry_candidates(
    scan: pl.DataFrame,
    storm: date,
    vix_storm: float,
    used: set[date],
    tier: str,
    within_weeks: int,
) -> list[date]:
    """Dry-day candidates for ``storm``, nearest VIX first (ties: earlier date)."""
    pool = scan.filter(
        pl.col("eligible")
        & pl.col("scan_dry")
        & pl.col("vix").is_not_null()
        & (pl.col("date").dt.weekday() == storm.isoweekday())
        & ~pl.col("date").is_in(sorted(used))
    )
    if tier == "same_month":
        pool = pool.filter(pl.col("date").dt.month() == storm.month)
    else:
        lo, hi = storm - timedelta(weeks=within_weeks), storm + timedelta(weeks=within_weeks)
        pool = pool.filter(pl.col("date").is_between(lo, hi))
    pool = pool.with_columns(dist=(pl.col("vix") - vix_storm).abs()).sort("dist", "date")
    return pool["date"].to_list()


MATCH_TIERS: tuple[str, ...] = ("same_month", "within_weeks")


def match_dry(
    scan: pl.DataFrame,
    storms: Sequence[date],
    confirm: Confirmer,
    confirmed: dict[date, Confirmed],
    within_weeks: int,
    notes: list[str],
) -> tuple[list[date | None], list[str | None]]:
    """Pick one radar-dry, VIX-nearest day per storm day, in storm rank order."""
    vix = dict(zip(scan["date"].to_list(), scan["vix"].to_list(), strict=True))
    used: set[date] = set(storms)
    out: list[date | None] = []
    tiers: list[str | None] = []
    for storm in storms:
        if vix.get(storm) is None:
            raise ValueError(f"no VIX close for storm day {storm}")
        chosen: tuple[date, str] | None = None
        for tier in MATCH_TIERS:
            for cand in dry_candidates(scan, storm, vix[storm], used, tier, within_weeks):
                if cand not in confirmed:
                    confirmed[cand] = confirm(cand)
                c = confirmed[cand]
                if c.peak_L25_wide == 0 and c.missing_slots == 0:
                    chosen = (cand, tier)
                    break
                notes.append(
                    f"dry candidate {cand} for {storm} failed full-resolution check "
                    f"(peak L25_wide {c.peak_L25_wide:.1f} km, {c.missing_slots} missing slots)"
                )
            if chosen:
                break
        if chosen is None:
            notes.append(f"no dry match for {storm}")
            out.append(None)
            tiers.append(None)
            continue
        used.add(chosen[0])
        out.append(chosen[0])
        tiers.append(chosen[1])
    return out, tiers


def select(
    scan: pl.DataFrame,
    summer: int,
    cfg: ProjectConfig,
    confirm: Confirmer,
    *,
    confirm_top: int,
) -> Selection:
    """Apply the fixed rule (with the L25 fallback) to one scanned summer."""
    k = cfg.secondary.K_extended
    eligible = set(scan.filter("eligible")["date"].to_list())
    sel = Selection(summer=summer, rule=None)
    for label in RULE_LABELS:
        confirm_candidates(scan, label, confirm, sel.confirmed, k=k, confirm_top=confirm_top)
        ranked = rank_storms(sel.confirmed, eligible, label, cfg.weather.min_storm_minutes)
        if len(ranked) >= N_VERDICT:
            sel.rule = label
            sel.storms = [c.day for c in ranked[:k]]
            break
        sel.notes.append(f"rule {label}: only {len(ranked)} qualifying days in {summer}")
    if sel.rule is None:
        return sel
    sel.dry, sel.match_tier = match_dry(
        scan, sel.storms, confirm, sel.confirmed, cfg.matching.within_weeks, sel.notes
    )
    return sel


# --- outputs -------------------------------------------------------------------------------


def results_frame(scan: pl.DataFrame, sel: Selection) -> pl.DataFrame:
    """Scan frame joined with confirmation results and selected roles."""
    conf = pl.DataFrame(
        [vars(c) for c in sel.confirmed.values()],
        schema={
            "day": pl.Date(),
            "L50_minutes": pl.Int32(),
            "L25_minutes": pl.Int32(),
            "peak_L50": pl.Float64(),
            "peak_L25": pl.Float64(),
            "peak_Rmax": pl.Float64(),
            "peak_L25_wide": pl.Float64(),
            "peak_L50_wide": pl.Float64(),
            "hail_bb_minutes": pl.Int32(),
            "missing_slots": pl.Int32(),
            "first_rain_minute": pl.String(),
            "last_rain_minute": pl.String(),
        },
        orient="row",
    ).rename({"day": "date"})
    roles: list[dict[str, object]] = []
    n_verdict = N_VERDICT
    for i, storm in enumerate(sel.storms):
        group = "killtest" if i < n_verdict else "extended"
        roles.append(
            {"date": storm, "role": f"{group}_storm", "rank": i + 1, "pair_with": sel.dry[i]}
        )
        if sel.dry[i] is not None:
            roles.append(
                {
                    "date": sel.dry[i],
                    "role": f"{group}_dry",
                    "rank": i + 1,
                    "pair_with": storm,
                    "match_tier": sel.match_tier[i],
                }
            )
    role_df = pl.DataFrame(
        roles,
        schema={
            "date": pl.Date(),
            "role": pl.String(),
            "rank": pl.Int32(),
            "pair_with": pl.Date(),
            "match_tier": pl.String(),
        },
        orient="row",
    )
    return (
        scan.join(conf, on="date", how="left")
        .with_columns(confirmed=pl.col("L50_minutes").is_not_null())
        .join(role_df, on="date", how="left")
        .sort("date")
    )


def _fmt(x: object, nd: int = 1) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def report_markdown(
    res: pl.DataFrame,
    sel: Selection,
    cfg: ProjectConfig,
    *,
    step_minutes: int,
    vix_sha: str,
    radar_bytes: int,
    radar_files: int,
) -> str:
    """Human-readable ranked report."""
    label = sel.rule or "L50"
    thr = cfg.weather.l50_km_threshold if label == "L50" else cfg.weather.l25_km_threshold
    lines = [
        f"# Storm-day scan, summer {sel.summer}",
        "",
        "Generated by `python -m pipeline.storm_scan --all` (rule in PRECOMMIT.md, "
        "'Storm-day selection'; method in the `pipeline/storm_scan.py` docstring).",
        "",
        f"- Sessions scanned: {res.height} (1 Jun - 31 Aug, NYSE regular sessions); "
        f"eligible: {res['eligible'].sum()}.",
        f"- Scan step: {step_minutes} min on MRMS PrecipRate; confirmation at 2-min "
        f"resolution for {res['confirmed'].sum()} days.",
        f"- Missing radar: {res['n_missing_steps'].sum()} of {res['n_steps'].sum()} scan "
        "samples; full-resolution missing slots are listed per day below.",
        f"- Rule used: **{sel.rule or 'none (fewer than 3 qualifying days)'}** "
        f"(minutes with {label} > {thr:g} km, at least "
        f"{cfg.weather.min_storm_minutes} minutes in 09:30-16:00 ET).",
        f"- Volatility proxy: FRED VIXCLS daily close (sha256 `{vix_sha[:16]}...`).",
        f"- Radar read: {radar_files} files, {radar_bytes / 1e9:.2f} GB (scan plus "
        "full-resolution days, from the manifests), streamed into memory: no raw radar is "
        "written to disk.",
        "",
        "## Selected pairs",
        "",
        "| Rank | Sample | Storm day | Rain minutes | Peak L50 (km) | Peak Rmax (mm/h) | "
        "Heavy rain (ET) | Dry day | Match | VIX storm / dry |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    by_day = {r["date"]: r for r in res.iter_rows(named=True)}
    for i, storm in enumerate(sel.storms):
        s = by_day[storm]
        d = by_day.get(sel.dry[i]) if sel.dry[i] else None
        rain_col = "L50_minutes" if label == "L50" else "L25_minutes"
        window = (
            f"{s['first_rain_minute']}-{s['last_rain_minute']}" if s["first_rain_minute"] else "-"
        )
        lines.append(
            f"| {i + 1} | {'kill test' if i < N_VERDICT else 'extended'} | {storm} "
            f"({s['weekday']}) | {s[rain_col]} | {_fmt(s['peak_L50'])} | "
            f"{_fmt(s['peak_Rmax'])} | {window} | "
            f"{_fmt(sel.dry[i])}{' (' + d['weekday'] + ')' if d else ''} | "
            f"{_fmt(sel.match_tier[i])} | {_fmt(s['vix'], 2)} / "
            f"{_fmt(d['vix'], 2) if d else '-'} |"
        )
    lines += [
        "",
        "## Confirmed candidates (full 2-minute resolution)",
        "",
        "| Date | Eligible | Est. L50 min (10-min) | L50 min | L25 min | Peak L50 | "
        "Peak Rmax | Peak L25_wide | Hail/BB min | Missing slots |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in res.filter("confirmed").sort("L50_minutes", descending=True).iter_rows(named=True):
        lines.append(
            f"| {r['date']} ({r['weekday']}) | {'yes' if r['eligible'] else r['ineligible_reason']}"
            f" | {r['est_L50_minutes']} | {r['L50_minutes']} | {r['L25_minutes']} | "
            f"{_fmt(r['peak_L50'])} | {_fmt(r['peak_Rmax'])} | {_fmt(r['peak_L25_wide'])} | "
            f"{r['hail_bb_minutes']} | {r['missing_slots']} |"
        )
    lines += [
        "",
        "## Top of the coarse scan (10-minute samples)",
        "",
        "| Date | Eligible | Est. L50 min | Est. L25 min | Peak L50 | Peak Rmax | Dry (+-25 km) |",
        "|---|---|---|---|---|---|---|",
    ]
    top = res.sort(["est_L50_minutes", "scan_peak_L50"], descending=True).head(20)
    for r in top.iter_rows(named=True):
        lines.append(
            f"| {r['date']} ({r['weekday']}) | {'yes' if r['eligible'] else r['ineligible_reason']}"
            f" | {r['est_L50_minutes']} | {r['est_L25_minutes']} | {_fmt(r['scan_peak_L50'])} | "
            f"{_fmt(r['scan_peak_Rmax'])} | {'yes' if r['scan_dry'] else 'no'} |"
        )
    n_dry = res.filter(pl.col("scan_dry") & pl.col("eligible")).height
    lines += [
        "",
        f"Eligible radar-dry days at the 10-minute samples: {n_dry}.",
        "",
        "## Ineligible sessions",
        "",
    ]
    inel = res.filter(~pl.col("eligible"))
    lines += [f"- {r['date']}: {r['ineligible_reason']}" for r in inel.iter_rows(named=True)] or [
        "- none"
    ]
    if sel.notes:
        lines += ["", "## Notes", "", *[f"- {n}" for n in sel.notes]]
    return "\n".join(lines) + "\n"


_DATE_KEYS = ("killtest_storm", "killtest_dry", "extended_storm", "extended_dry")


def write_config_dates(path: Path, values: dict[str, list[date]]) -> None:
    """Rewrite only the four ``dates.*`` lists in ``config/project.yaml``, keeping comments.

    The edited file is validated with :func:`load_config`; on failure it is left unchanged.
    """
    unknown = set(values) - set(_DATE_KEYS)
    if unknown:
        raise ValueError(f"refusing to write keys other than {_DATE_KEYS}: {sorted(unknown)}")
    text = path.read_text(encoding="utf-8")
    new = text
    for key, days in values.items():
        rendered = "[" + ", ".join(d.isoformat() for d in days) + "]"
        pattern = re.compile(rf"^(  {key}:)\s*\[[^\]\n]*\][ \t]*(#?)", re.MULTILINE)
        m = pattern.search(new)
        if m is None:
            raise ConfigError(f"dates.{key} not found as a flow list in {path}")
        # One space after the key; a trailing comment keeps two spaces before its '#'.
        line = f"{m.group(1)} {rendered}" + ("  #" if m.group(2) else "")
        new = new[: m.start()] + line + new[m.end() :]
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(new, encoding="utf-8")
    try:
        load_config(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    path.write_text(new, encoding="utf-8")


def radar_volume(paths: Paths, summer: int, days: Sequence[date]) -> tuple[int, int]:
    """Bytes and file count of the radar behind a selection, summed from the manifests."""
    frames = [paths.manifests_dir / "mrms_scan" / f"{summer}.csv"]
    frames += [manifest_path(paths, d) for d in days]
    total = n = 0
    for f in frames:
        ok = read_manifest(f).filter(status="ok")
        total += int(ok["size_bytes"].sum())
        n += ok.height
    return total, n


# --- stage ---------------------------------------------------------------------------------


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--summer", type=int, default=DEFAULT_SUMMER, help="summer to scan")
    parser.add_argument("--step-minutes", type=int, default=10, help="coarse scan step")
    parser.add_argument("--confirm-top", type=int, default=10, help="minimum confirmations")
    parser.add_argument(
        "--write-config", action="store_true", help="write the selected dates to project.yaml"
    )
    parser.add_argument(
        "--no-fallback-summer",
        action="store_true",
        help="do not scan the previous summer when fewer than 3 days qualify",
    )


def scan_summer(
    ctx: StageContext,
    store: Store,
    sampler: CorridorSampler,
    summer: int,
    vix: dict[date, float],
) -> pl.DataFrame:
    """Coarse scan of every session in ``summer``; writes the scan manifest.

    The coarse table is cached in ``data/scan/storm_scan_<summer>_coarse.parquet`` and
    reused unless ``--force``.
    """
    cache = ctx.paths.data_dir / "scan" / f"storm_scan_{summer}_coarse.parquet"
    if cache.exists() and not ctx.force:
        ctx.log.info("reusing coarse scan %s", cache)
        return pl.read_parquet(cache)
    try:
        exclusions = load_exclusions()
    except ConfigError as exc:
        ctx.log.warning("exclusions not applied: %s", exc)
        exclusions = None
    sessions = summer_sessions(summer, exclusions)
    step = int(ctx.args.step_minutes)
    scans: list[DayScan] = []
    for i, s in enumerate(sessions):
        scans.append(scan_day(store, ctx.config, sampler, s.day, step))
        sc = scans[-1]
        ctx.log.info(
            "[%d/%d] %s: peak L50 %.1f km, est %d min above %g km, %d missing",
            i + 1,
            len(sessions),
            s.day,
            max(sc.L50, default=0.0),
            step * sum(x > ctx.config.weather.l50_km_threshold for x in sc.L50),
            ctx.config.weather.l50_km_threshold,
            sc.n_missing,
        )
    manifest = manifest_frame(r for sc in scans for r in sc.manifest)
    write_manifest(ctx.paths.manifests_dir / "mrms_scan" / f"{summer}.csv", manifest)
    frame = scan_frame(scans, sessions, vix, ctx.config, step)
    cache.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(cache)
    return frame


def run(ctx: StageContext) -> None:
    """Stage entry point."""
    store = CountingStore(S3Store())
    corridor = Corridor.from_config(ctx.config.corridor)
    sampler = CorridorSampler.build(corridor)
    confirm = make_confirmer(store, ctx.config, ctx.paths, sampler, force=ctx.force)

    if ctx.day is not None:
        c = confirm(ctx.day)
        ctx.log.info("%s full resolution: %s", ctx.day, c)
        return

    vix, vix_sha = load_vix(ctx.paths)
    summer: int | None = int(ctx.args.summer)
    while summer is not None:
        scan = scan_summer(ctx, store, sampler, summer, vix)
        sel = select(scan, summer, ctx.config, confirm, confirm_top=int(ctx.args.confirm_top))
        res = results_frame(scan, sel)
        volume = radar_volume(ctx.paths, summer, list(sel.confirmed))
        ctx.log.info("downloaded in this run: %d files, %.2f GB", store.files, store.bytes / 1e9)
        out = ctx.paths.results_dir / f"storm_scan_{summer}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        res.write_parquet(out)
        report = report_markdown(
            res,
            sel,
            ctx.config,
            step_minutes=int(ctx.args.step_minutes),
            vix_sha=vix_sha,
            radar_bytes=volume[0],
            radar_files=volume[1],
        )
        out.with_suffix(".md").write_text(report, encoding="utf-8")
        ctx.log.info("wrote %s and %s", out, out.with_suffix(".md"))
        if sel.rule is not None:
            break
        summer = None if ctx.args.no_fallback_summer else FALLBACK_SUMMERS.get(summer)
        ctx.log.warning("fewer than %d qualifying days; next summer: %s", N_VERDICT, summer)
    else:
        raise RuntimeError("no summer yields 3 storm days under the rule or its fallback")

    pairs = [(st, dr) for st, dr in zip(sel.storms, sel.dry, strict=True)]
    verdict, extended = pairs[:N_VERDICT], pairs[N_VERDICT:]
    if any(dr is None for _, dr in verdict):
        raise RuntimeError(f"unmatched kill-test storm days: {sel.notes}")
    # The extended sample keeps only matched pairs (largest K >= K_min, PRECOMMIT item c).
    extended = [(st, dr) for st, dr in extended if dr is not None]
    values: dict[str, list[date]] = {
        "killtest_storm": [st for st, _ in verdict],
        "killtest_dry": [dr for _, dr in verdict if dr is not None],
        "extended_storm": [st for st, _ in extended],
        "extended_dry": [dr for _, dr in extended if dr is not None],
    }
    ctx.log.info("selection (%s rule): %s", sel.rule, values)
    if ctx.args.write_config:
        write_config_dates(ctx.paths.config_file, values)
        ctx.log.info("wrote dates to %s", ctx.paths.config_file)


if __name__ == "__main__":
    raise SystemExit(
        run_stage("storm_scan", run, description=__doc__, add_arguments=_add_arguments)
    )
