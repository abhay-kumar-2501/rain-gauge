"""Public-facing hero figure: the ES->SPY response curve in rain vs matched dry minutes.

Descriptive only; it changes nothing pre-registered and is not a test. It pools the
kill-test sample exactly as the kill test defines it:

* **Rain minutes:** storm-day minutes with ``L50 > weather.l50_km_threshold``
  (as in :func:`pipeline.analysis.killtest.rain_labels`), on the configured top-3 storm days.
* **Dry comparison:** the same clock minutes on each storm day's matched dry day.
* **Exclusions:** a minute is dropped if the exclusion calendar removes it on *either*
  day of the pair (the kill test's storm-minus-dry difference is missing there too).

For each side the replicate-0 P6 counts (signed, 50 us bins) are summed over the selected
minutes and pairs, then normalised the same way:

1. subtract the mean level of the clean (alternative) baseline window
   ``secondary.alt_baseline_ms`` (the primary -5..0 ms baseline contains the reverse
   SPY->ES mode, PRECOMMIT.md pre-unblinding note);
2. divide by the baseline-subtracted mass in ``fast_window_ms`` + ``slow_window_ms``
   (3.8-9.0 ms), the denominator of ``slow_share``.

So each curve integrates to 1 over 3.8-9.0 ms, and the mass it puts in the slow window is
the pooled (response-mass-weighted) ``slow_share_altbase``. That pooled share is not the
pre-registered estimator, which averages per-minute differences; both are reported in the
sidecar JSON. Minutes that P7 replaces by a trailing EWMA (too few triggers) enter here as
raw counts: pooling sums counts, so a quiet minute simply contributes little.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.analysis.data import load_day
from pipeline.analysis.injection import load_day_counts
from pipeline.analysis.report_io import jsonable, provenance, write_json
from pipeline.analysis.stats import FloatArray
from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig
from pipeline.features import Windows
from pipeline.paths import Paths

FIBER_MS = 6.5
"""Best published fiber latency Aurora->Carteret (Laughlin, Aguirre and Grundfest)."""

X_RANGE_MS: tuple[float, float] = (2.0, 12.0)

# Okabe-Ito palette (colour-blind safe); line styles differ too.
RAIN_COLOR = "#0072B2"
DRY_COLOR = "#E69F00"
FIBER_FILL = "#CC79A7"
INK, MUTED, GRID, BG = "#1a1a1a", "#555555", "#e6e6e6", "#ffffff"


@dataclass(frozen=True)
class PairMinutes:
    """Minutes used from one storm/dry pair."""

    storm: date
    dry: date
    selected_minutes: int
    """Storm-day minutes matching the selection (before exclusions)."""
    used_minutes: int
    """Selected minutes kept: not excluded on either day."""


@dataclass(frozen=True)
class PooledCurves:
    """Summed raw counts over the selected minutes, per side, on the P6 bin grid."""

    edges_ms: FloatArray
    """Lower edge of every bin, ms."""
    bin_ms: float
    rain: FloatArray
    dry: FloatArray
    pairs: tuple[PairMinutes, ...]

    @property
    def centers_ms(self) -> FloatArray:
        out: FloatArray = self.edges_ms + self.bin_ms / 2
        return out

    @property
    def minutes(self) -> int:
        return sum(p.used_minutes for p in self.pairs)


def pooled_curves(
    cfg: ProjectConfig,
    paths: Paths,
    storm: Sequence[date],
    dry: Sequence[date],
    *,
    rain_minutes: bool = True,
) -> PooledCurves:
    """Sum ES->SPY counts over the kill test's rain minutes and their dry-day twins.

    With ``rain_minutes=False``, use the storm days' labelled minutes *without* rain
    instead (a within-day placebo; ``PooledCurves.rain`` then holds those storm-day sums).
    """
    if len(storm) != len(dry):
        raise ValueError("storm and dry date lists differ in length")
    w = Windows.from_config(cfg)
    rain_sum = np.zeros(len(w.edges_ms))
    dry_sum = np.zeros(len(w.edges_ms))
    used: list[PairMinutes] = []
    for s, d in zip(storm, dry, strict=True):
        cs, cd = load_day_counts(cfg, paths, s), load_day_counts(cfg, paths, d)
        frame = load_day(cfg, paths, s)
        # Same rule as killtest.rain_labels (which takes DayPairs).
        rain = frame.label_above("L50", cfg.weather.l50_km_threshold)
        chosen = rain if rain_minutes else ~rain & frame.label_known("L50")
        sel = chosen & ~cs.excluded & ~cd.excluded
        rain_sum += cs.counts[cs.keep_idx[sel]].sum(axis=0)
        dry_sum += cd.counts[cd.keep_idx[sel]].sum(axis=0)
        used.append(PairMinutes(s, d, int(chosen.sum()), int(sel.sum())))
    return PooledCurves(w.edges_ms, w.bin_ms, rain_sum, dry_sum, tuple(used))


def normalise(counts: FloatArray, w: Windows) -> FloatArray:
    """Alt-baseline-subtracted counts scaled to unit mass over fast + slow windows."""
    c = np.asarray(counts, dtype=np.float64)
    sub = c - c[w.alt_baseline].mean()
    mass = sub[w.fast].sum() + sub[w.slow].sum()
    if not mass > 0:
        raise ValueError("no positive response mass in the 3.8-9.0 ms window")
    out: FloatArray = sub / mass
    return out


def summarise(curves: PooledCurves, w: Windows) -> dict[str, Any]:
    """Numbers quoted in the README caption (from the normalised curves)."""
    out: dict[str, Any] = {}
    for name, counts in (("rain", curves.rain), ("dry", curves.dry)):
        y = normalise(counts, w)
        peak = int(np.argmax(y[w.fast]) + (w.fast.start or 0))
        out[name] = {
            "slow_window_share": float(y[w.slow].sum()),
            "peak_bin_lower_edge_ms": float(curves.edges_ms[peak]),
        }
    return out


def plot_hero(curves: PooledCurves, w: Windows, png: Path, svg: Path | None = None) -> None:
    """Draw the hero chart (opaque light background, large type)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    x = curves.centers_ms
    keep = (x >= X_RANGE_MS[0]) & (x <= X_RANGE_MS[1])
    pct = 100.0  # fraction per bin -> percent per bin
    y_rain = normalise(curves.rain, w)[keep] * pct
    y_dry = normalise(curves.dry, w)[keep] * pct
    x = x[keep]
    bin_label = f"{curves.bin_ms:g}"
    slow_lo = float(curves.edges_ms[w.slow.start or 0])
    slow_hi = slow_lo + (w.slow.stop - (w.slow.start or 0)) * curves.bin_ms

    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "path"})
    fig, ax = plt.subplots(figsize=(12, 6.9), facecolor=BG)
    fig.subplots_adjust(left=0.085, right=0.975, top=0.80, bottom=0.17)
    ax.set_facecolor(BG)

    ax.axvspan(slow_lo, slow_hi, color=FIBER_FILL, alpha=0.13, lw=0, zorder=0)
    ax.axvline(FIBER_MS, color=FIBER_FILL, lw=1.6, ls=(0, (4, 3)), zorder=1)
    ax.axhline(0, color=MUTED, lw=0.8, zorder=1)

    ax.plot(
        x, y_dry, color=DRY_COLOR, lw=2.6, zorder=2, label="Same clock minutes on matched dry days"
    )
    ax.plot(
        x,
        y_rain,
        color=RAIN_COLOR,
        lw=1.8,
        ls=(0, (5, 1.5)),
        zorder=3,
        label=f"Storm minutes: heavy rain on the route ({curves.minutes} minutes, "
        f"{len(curves.pairs)} days)",
    )

    top = float(max(np.max(y_rain), np.max(y_dry)))
    ax.set_ylim(-0.12 * top, 1.18 * top)
    ax.set_xlim(*X_RANGE_MS)

    peak_x = float(x[np.argmax(y_rain)])
    ax.annotate(
        "Microwave:\njust under\n4 ms",
        xy=(peak_x - 0.04, 0.90 * top),
        xytext=(3.7, 0.62 * top),
        fontsize=17,
        color=INK,
        fontweight="bold",
        ha="right",
        va="center",
        linespacing=1.25,
        arrowprops={"arrowstyle": "-|>", "color": INK, "lw": 1.4},
    )
    ax.text(
        (slow_lo + slow_hi) / 2 + 0.55,
        0.62 * top,
        f"Fiber takes about {FIBER_MS:g} ms.\nIf rain pushed traffic onto fiber,\n"
        "a bump would appear here.",
        fontsize=16,
        color=INK,
        ha="center",
        va="center",
        linespacing=1.35,
    )
    ax.text(
        FIBER_MS + 0.07,
        -0.08 * top,
        f"{FIBER_MS:g} ms",
        fontsize=13,
        color=MUTED,
        ha="left",
        va="center",
    )

    ax.set_xlabel("Delay after a price move in Chicago (milliseconds)", fontsize=16, color=INK)
    ax.set_ylabel(f"Share of New Jersey's reaction\n(% per {bin_label} ms)", fontsize=15, color=INK)
    ax.tick_params(labelsize=14, colors=INK)
    ax.grid(axis="y", color=GRID, lw=0.8)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.legend(loc="upper right", fontsize=14, frameon=False, handlelength=2.6)

    fig.text(
        0.085,
        0.935,
        "Storm or no storm, the signal arrives on time",
        fontsize=25,
        fontweight="bold",
        color=INK,
        ha="left",
    )
    fig.text(
        0.085,
        0.865,
        "How fast an S&P 500 fund traded in New Jersey reacts to S&P 500 futures moves "
        "in Chicago:\nheavy rain on the route vs the same minutes on dry days",
        fontsize=15,
        color=MUTED,
        ha="left",
        va="center",
        linespacing=1.3,
    )
    fig.text(
        0.085,
        0.035,
        "Data: CME and Nasdaq exchange timestamps (Databento), NOAA radar; 3 storm days "
        "of summer 2025. Each curve: signed response minus\nits level at -3.4 to -0.6 ms, "
        f"scaled so the area from {w.edges_ms[w.fast.start or 0]:g} to {slow_hi:g} ms is "
        "100%. Shaded: the pre-registered fiber window (5.5 to 9 ms).",
        fontsize=10.5,
        color=MUTED,
        ha="left",
        va="bottom",
        linespacing=1.35,
    )

    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=150, facecolor=BG)
    if svg is not None:
        fig.savefig(svg, facecolor=BG, metadata={"Date": None})
    plt.close(fig)


# --- public site (site/) ------------------------------------------------------------------

SITE_DECIMALS = 3
"""Curve values are percent per bin; 3 decimals keeps the JSON small and below plot resolution."""


def _window_ms(w: Windows, win: slice, edges: FloatArray) -> list[float]:
    lo = win.start or 0
    return [round(float(edges[lo]), 4), round(float(edges[lo] + (win.stop - lo) * w.bin_ms), 4)]


def site_curves(
    curves: PooledCurves, placebo: PooledCurves, w: Windows, cfg: ProjectConfig
) -> dict[str, Any]:
    """``site/data/curves.json``: the hero chart's two curves on its x range, plus summary.

    Values are the hero chart's normalised curves in percent per bin. ``injection`` gives
    the index range (into ``lag_ms``) of the fast window and the shift in bins, so the page
    can draw the injection model (``pipeline.analysis.injection.inject``, expected mode)
    on the real dry curve without re-deriving bin edges. ``inject`` moves raw counts, which
    include the baseline level the curves subtract, so that level is exported too.
    """
    from pipeline.analysis.injection import SHIFT_MS, shift_bins

    x = curves.centers_ms
    keep = np.flatnonzero((x >= X_RANGE_MS[0]) & (x <= X_RANGE_MS[1]))
    k0, k1 = int(keep[0]), int(keep[-1]) + 1
    fast_lo, fast_hi = w.fast.start or 0, w.fast.stop
    shift = shift_bins(cfg, SHIFT_MS)
    if fast_lo < k0 or fast_hi + shift > k1:
        raise ValueError("the injection window does not fit inside the exported x range")
    pct = 100.0

    def curve(counts: FloatArray) -> list[float]:
        y = normalise(counts, w)[k0:k1] * pct
        return [round(float(v), SITE_DECIMALS) for v in y]

    def baseline(counts: FloatArray) -> float:
        # The subtracted baseline level in the curve's units. inject() moves raw counts, so
        # a page reproducing it on the normalised curve moves f * (y + baseline).
        c = np.asarray(counts, dtype=np.float64)
        level = c[w.alt_baseline].mean()
        mass = (c - level)[w.fast].sum() + (c - level)[w.slow].sum()
        return round(float(level / mass * pct), 5)

    summ = summarise(curves, w)
    plac = summarise(placebo, w)
    return {
        "description": "Pooled ES->SPY response in the kill test's rain minutes vs the same "
        "clock minutes on matched dry days (descriptive, post hoc; not a test). Same curves "
        "as results/figures/hero_rain_vs_dry.png.",
        "units": f"percent of the {X_RANGE_MS[0]:g}-{X_RANGE_MS[1]:g} ms chart's normalising "
        f"mass (3.8-9.0 ms) per {curves.bin_ms:g} ms bin",
        "bin_ms": curves.bin_ms,
        "lag_ms": [round(float(v), 4) for v in x[k0:k1]],
        "storm": curve(curves.rain),
        "dry": curve(curves.dry),
        "windows": {
            "fast_ms": _window_ms(w, w.fast, curves.edges_ms),
            "slow_ms": _window_ms(w, w.slow, curves.edges_ms),
            "alt_baseline_ms": [float(v) for v in cfg.secondary.alt_baseline_ms],
            "fiber_ms": FIBER_MS,
        },
        "injection": {
            "source_start": fast_lo - k0,
            "source_stop": fast_hi - k0,
            "shift_bins": shift,
            "shift_ms": SHIFT_MS,
            "storm_baseline": baseline(curves.rain),
            "dry_baseline": baseline(curves.dry),
            "model": "expected-mode injection (pipeline.analysis.injection.inject without rng): "
            "a fraction f of each raw bin in the fast window moves shift_bins later; on the "
            "normalised curve y that is f * (y + baseline) per bin",
        },
        "summary": {
            "minutes": curves.minutes,
            "storm_days": len(curves.pairs),
            "pairs": [
                {"storm": p.storm.isoformat(), "dry": p.dry.isoformat(), "minutes": p.used_minutes}
                for p in curves.pairs
            ],
            "storm_slow_share": round(summ["rain"]["slow_window_share"], 4),
            "dry_slow_share": round(summ["dry"]["slow_window_share"], 4),
            "storm_peak_bin_ms": summ["rain"]["peak_bin_lower_edge_ms"],
            "dry_peak_bin_ms": summ["dry"]["peak_bin_lower_edge_ms"],
        },
        "storm_day_no_rain": {
            "minutes": placebo.minutes,
            "storm_day_slow_share": round(plac["rain"]["slow_window_share"], 4),
            "dry_slow_share": round(plac["dry"]["slow_window_share"], 4),
            "note": "storm-day minutes without heavy rain on the path vs the same minutes on "
            "the matched dry day",
        },
        "provenance": provenance(),
    }


def smooth3(y: FloatArray) -> FloatArray:
    """Centred 3-bin running mean (edges keep their value): thumbnail legibility only."""
    out: FloatArray = np.array(y, dtype=np.float64, copy=True)
    out[1:-1] = (y[:-2] + y[1:-1] + y[2:]) / 3
    return out


def plot_og(curves: PooledCurves, w: Windows, png: Path) -> None:
    """1200 x 630 share card: the question, "No.", and a simplified version of the two curves.

    "Simplified" means a 3-bin (0.15 ms) running mean of the hero chart's curves, no y axis
    and fewer labels, so the shapes stay legible as a small LinkedIn thumbnail.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    x = curves.centers_ms
    keep = (x >= X_RANGE_MS[0]) & (x <= X_RANGE_MS[1])
    y_rain = smooth3(normalise(curves.rain, w))[keep]
    y_dry = smooth3(normalise(curves.dry, w))[keep]
    x = x[keep]
    top = float(max(np.max(y_rain), np.max(y_dry)))
    bottom = float(min(np.min(y_rain), np.min(y_dry), 0.0))
    slow_lo = float(curves.edges_ms[w.slow.start or 0])
    slow_hi = slow_lo + (w.slow.stop - (w.slow.start or 0)) * curves.bin_ms
    dry_text = "#9a6500"  # darker orange for text contrast on white

    plt.rcParams.update({"font.family": "DejaVu Sans"})
    fig = plt.figure(figsize=(12, 6.3), dpi=100, facecolor=BG)
    fig.text(
        0.06,
        0.88,
        "Does heavy rain slow\nWall Street's fastest\nconnection?",
        fontsize=36,
        fontweight="bold",
        color=INK,
        ha="left",
        va="top",
        linespacing=1.18,
    )
    fig.text(
        0.055,
        0.355,
        "No.",
        fontsize=120,
        fontweight="bold",
        color=RAIN_COLOR,
        ha="left",
        va="center",
    )
    fig.text(
        0.062,
        0.135,
        "Not by any amount I could detect.",
        fontsize=24,
        color=INK,
        ha="left",
        va="center",
    )
    fig.text(
        0.062,
        0.06,
        f"Real exchange data: {curves.minutes} storm minutes, summer 2025",
        fontsize=15,
        color=MUTED,
        ha="left",
        va="center",
    )

    ax = fig.add_axes((0.60, 0.20, 0.36, 0.58), facecolor=BG)
    ax.axvspan(slow_lo, slow_hi, color=FIBER_FILL, alpha=0.16, lw=0, zorder=0)
    ax.axvline(FIBER_MS, color=FIBER_FILL, lw=2, ls=(0, (4, 3)), zorder=1)
    ax.plot(x, y_dry, color=DRY_COLOR, lw=5, zorder=2, solid_capstyle="round")
    ax.plot(x, y_rain, color=RAIN_COLOR, lw=3, ls=(0, (3, 1.4)), zorder=3)
    ax.set_xlim(*X_RANGE_MS)
    ax.set_ylim(bottom - 0.04 * top, 1.1 * top)
    ax.set_yticks([])
    ax.set_xticks([2, 4, 6.5, 9, 12], ["2", "4", "6.5", "9", "12"])
    ax.set_xlabel("milliseconds", fontsize=15, color=MUTED, labelpad=4)
    ax.tick_params(labelsize=16, colors=MUTED, length=0, pad=6)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(MUTED)
    ax.text(4.5, 0.97 * top, "Storm", color=RAIN_COLOR, fontsize=20, fontweight="bold", va="center")
    ax.text(
        4.5, 0.82 * top, "Dry days", color=dry_text, fontsize=20, fontweight="bold", va="center"
    )
    ax.text(
        (slow_lo + slow_hi) / 2,
        0.48 * top,
        "fiber\nzone:\nno bump",
        color=INK,
        fontsize=18,
        ha="center",
        va="center",
        linespacing=1.2,
    )
    fig.text(
        0.60,
        0.86,
        "Signal delay, Chicago to New Jersey",
        fontsize=17,
        color=INK,
        ha="left",
        va="center",
    )

    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=100, facecolor=BG, metadata={"Software": None})
    plt.close(fig)


def write_compact_json(path: Path, document: Any) -> None:
    """Minified JSON for the site (a few kB instead of one value per line)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(jsonable(document), separators=(",", ":"), allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def site_paths(paths: Paths) -> tuple[Path, Path]:
    """``site/data/curves.json`` and the ``site/og.png`` share card."""
    d = paths.public_site_dir
    return d / "data" / "curves.json", d / "og.png"


def output_paths(paths: Paths) -> tuple[Path, Path, Path]:
    """PNG, SVG and JSON sidecar of the hero figure."""
    d = paths.figures_dir
    return d / "hero_rain_vs_dry.png", d / "hero_rain_vs_dry.svg", d / "hero_rain_vs_dry.json"


def run(ctx: StageContext) -> None:
    """Stage entry point: the configured kill-test sample only (use --all)."""
    if not ctx.all_dates:
        raise ValueError("the hero figure uses the configured kill-test sample; use --all")
    cfg = ctx.config
    w = Windows.from_config(cfg)
    curves = pooled_curves(cfg, ctx.paths, cfg.dates.killtest_storm, cfg.dates.killtest_dry)
    placebo = pooled_curves(
        cfg, ctx.paths, cfg.dates.killtest_storm, cfg.dates.killtest_dry, rain_minutes=False
    )
    png, svg, js = output_paths(ctx.paths)
    plot_hero(curves, w, png, svg)
    write_json(
        js,
        {
            "description": "Pooled ES->SPY response, kill-test rain minutes vs matched dry "
            "minutes (descriptive, post hoc; not a test).",
            "normalisation": "sum of replicate-0 counts over minutes; minus mean of "
            f"alt baseline {list(cfg.secondary.alt_baseline_ms)} ms; divided by mass in "
            f"{list(cfg.features.fast_window_ms)} + {list(cfg.features.slow_window_ms)} ms",
            "rain_rule": f"storm-day L50 > {cfg.weather.l50_km_threshold} km; minute kept "
            "only if not excluded on either day",
            "pairs": [p.__dict__ for p in curves.pairs],
            "minutes": curves.minutes,
            "summary": summarise(curves, w),
            "storm_day_no_rain_minutes": {
                "minutes": placebo.minutes,
                "summary": summarise(placebo, w),
                "note": "storm-day minutes with L50 known and not above the threshold "
                "(key 'rain' = storm day) vs the same minutes on the matched dry day",
            },
            "provenance": provenance(),
        },
    )
    site_json, og = site_paths(ctx.paths)
    write_compact_json(site_json, site_curves(curves, placebo, w, cfg))
    plot_og(curves, w, og)
    # No-JavaScript fallback image for the site's interactive chart.
    fallback = ctx.paths.public_site_dir / "img" / png.name
    fallback.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(png, fallback)
    ctx.log.info("wrote %s, %s, %s, %s, %s, %s", png, svg, js, site_json, og, fallback)


if __name__ == "__main__":
    raise SystemExit(run_stage("analysis.figures_public", run, description=__doc__))
