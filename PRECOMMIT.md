# Pre-registration: primary outcome and kill-test thresholds

This file fixes the primary outcome, the kill-test statistic and the verdict thresholds
**before any storm-day market data is pulled** (FR-14). It is committed and tagged in git;
the tag's date must precede every storm-day entry in the data-pull logs under
`manifests/`. Any later change to the values below is a deviation and must be reported as
one on the site.

The machine-readable block at the end is the authoritative copy. A test
(`tests/test_precommit.py`) fails if it ever disagrees with `config/project.yaml`, where
the pipeline reads these values.

Sources: `docs/prd/01-overview.md` (verdict table) and `docs/prd/03-build-spec.md`
(measurement, weather labelling and storm-day selection specs).

## Primary outcome: `slow_share`

For each trading minute and pair, `slow_share` is the fraction of the Chicago-triggered
response that arrives in the fiber window:

> response mass in **5.5-9.0 ms** ÷ response mass in **3.8-9.0 ms**

- Triggers: ES front-month events that change the trade price or the top-of-book mid,
  signed +1 up, −1 down.
- Responses: SPY best-bid-or-offer changes and aggressive trades on Nasdaq, signed the
  same way.
- Response mass: the signed response histogram (lags −5 to +15 ms, 50 µs bins, each
  response weighted by trigger sign × response sign) minus its baseline, the mean level
  over −5 to 0 ms.
- Fast (microwave) window 3.8-5.5 ms; slow (fiber) window 5.5-9.0 ms.
- Timestamps are `ts_event` on both sides, never `ts_recv`.
- Session: regular hours, first and last 5 minutes dropped; minutes in the exclusion
  calendar (±2 minutes around 8:30, 10:00 and 14:00 ET releases, FOMC days, halts,
  exchange incidents) are removed.
- Minutes with fewer than 50 triggers use a trailing 5-minute exponentially weighted
  window. Per-minute intervals come from a bootstrap over triggers.

## Secondary outcome: `t50`

The time, in ms, by which 50% of the 0-15 ms response has arrived.

## Gate 0

On a clear (dry) day, the ES→SPY response histogram must show a sharp mode between
**3.9 and 4.6 ms**. The report states the mode location and its full width at half
maximum. If the mode is absent or outside that window, the project stops: the
measurement itself does not work, subject only to the clock-offset review in item (g)
below.

## Storm-day selection (fixed rule)

1. Scan one summer (2023, 2024 or 2025) of MRMS PrecipRate on the tier-1 corridor
   (great circle Aurora→Carteret, ±10 km) during regular trading hours.
2. Keep days with at least **30 minutes** where `L50` > **10 km**.
3. Rank by minutes above that threshold. The top 3 are the kill-test storm days.
4. Match each storm day with a dry day: same weekday, same month, similar volatility.
5. Friday 29 September 2023 may be added as a fourth storm day only if its heavy rain
   fell in trading hours.

Storm days are never chosen from news reports. The chosen dates are written to
`config/project.yaml` (`dates.killtest_storm`, `dates.killtest_dry`) by the radar scan.

## Rain minutes

Until tier-2 tower chains exist, a minute is a **rain minute** when `L50` > 10 km on the
tier-1 corridor (path length with rain above 50 mm/h). Labels come from radar and
geometry alone, before any market data for that minute is examined. Minutes flagged as
hail or bright band are reported with and without.

## Matched controls

For each rain minute: the same minute of day on **5** dry days within **±3 weeks**, in the
same realized-volatility tercile. In the day-1 kill test the dry days available are the
matched dry days from the selection rule, so a storm day's rain minutes are compared
with the same minutes of day on its matched dry day.

**Realized volatility** (for the terciles): per minute, the square root of the sum of
squared **1-second** log changes of the ES front-month top-of-book mid within that
minute. Terciles are computed over all analysis minutes of the days in the sample.
Prices are used only inside the pipeline to compute this number and are never exported.

## Kill-test statistic and significance

- **Effect:** mean over rain minutes minus mean over matched dry minutes, for `slow_share`
  (in percentage points) and for `t50` (in ms), on ES→SPY. Reported per storm day and
  pooled over storm days.
- **Significance:** circular-shift permutation test, **5,000** rotations of the rain labels
  within each day; p is the share of rotations whose pooled effect is at least as large
  in absolute value as the observed one (counting the observed labelling).
- **Control:** the identical test on ES→NQ, the zero-distance pair inside Aurora.
- Random seeds are fixed in config (`seeds.bootstrap`, `seeds.permutation`).

## Verdict thresholds

The verdict is computed by code from these thresholds, never typed by hand (FR-13).

| Verdict | Threshold (rain minutes minus matched dry minutes) | Consequence |
|---|---|---|
| Gate 0 fail | Clear-day histogram shows no sharp mode at 3.9-4.6 ms | Project stops |
| Go | `slow_share` up ≥ 10 percentage points or `t50` up ≥ 0.3 ms; same sign on ≥ 2 of 3 storm days; pooled p < 0.01; control effect < ¼ (0.25) of main | Strong story (`outcome: strong`); full inversion model |
| Weak go | Effect only at storm-onset windows or in the highest dose bin | Partial story (`outcome: partial`); detection kept, no minute-level inversion claim |
| No-go | Change in `t50` under 0.1 ms and `slow_share` change under 3 points, with a bootstrap interval excluding the go thresholds | Null story (`outcome: "null"`) with an upper bound, plus the 2011-2012 demonstration |

### How the verdict is computed

Decision order: **Gate 0 → Go → Weak go → No-go → inconclusive.** The first rule that
holds decides; "effect" always means the pooled ES→SPY effect over the top 3 storm days
(rain minutes minus matched dry minutes), and "control ratio" means |ES→NQ effect| ÷
|ES→SPY effect| for the same outcome.

1. **Gate 0** as above. A fail stops the project (subject to the review in item (g)).
2. **Go** exactly as in the table.
3. **Weak go** (operationalisation of the PRD's qualitative rule, subject to Abhay's
   sign-off at G1). Go fails and, in either subset below, the pooled effect reaches the
   go magnitude (`slow_share` ≥ 10 pp or `t50` ≥ 0.3 ms) with permutation p < **0.05**
   and control ratio < **0.25**:
   - (i) **storm-onset windows:** the first **15 minutes** after each rain episode begins
     on a storm day, where an episode is a run of rain minutes with gaps of at most
     **5 minutes**;
   - (ii) **highest dose bin:** rain minutes in the top tercile (quantile ≥ **0.6667**)
     of `L50`. Once tier 2 exists the same subset by `A_worst` is reported; it does not
     change the day-1 verdict.
4. **No-go:** the pooled effect is under 3 pp for `slow_share` and under 0.1 ms for `t50`
   (absolute values), and the bootstrap interval excludes the go thresholds: the upper
   bound of the interval is below +10 pp for `slow_share` **and** below +0.3 ms for `t50`.
   The interval is the **95%** percentile interval from a moving-block bootstrap of
   minutes within each storm/dry day pair, with **15-minute** blocks, rain and matched dry
   minutes resampled jointly, **2,000** resamples, seed `seeds.bootstrap`.
5. **Inconclusive:** none of the above holds. It is treated as the weaker verdict
   (`outcome: "null"`) and flagged for Abhay at G1.

## Pre-registered secondary and robustness analyses (reported alongside, do not change the verdict)

Everything in this section is fixed now, computed by code and published whatever it
shows. **None of it changes the primary outcome, its definitions, the top-3 storm-day
sample or the verdict thresholds above;** the verdict is computed only as specified in
the sections above.

a. **Alternative baseline.** `slow_share` and `t50` recomputed with the baseline taken
   from **−3.4 to −0.6 ms** instead of −5 to 0 ms, because the primary window contains the
   reverse SPY→ES mode near −4 ms (which moves in rain). Reported beside the primary
   numbers as `slow_share_altbase`.
b. **Within-day difference-in-differences.** (storm-day rain minutes − same-day non-rain
   minutes) − (the same minutes of day on the matched dry day), for `slow_share` and
   `t50`. Significance by the same circular-shift permutation, applied to the differenced
   series.
c. **Extended sample.** K = **6** storm/dry pairs, the top 6 by the same radar rule and
   the same dry-day matching, reduced to the largest K ≥ **3** that fits the budget. The
   pooled effect over K pairs is reported; the verdict still comes from the top 3 only.
d. **Fine timing and composition.** The leading-edge shift of the fast mode (`t05` and
   `peak_loc`) on **5 µs** bins, rain minus matched dry; `fast_count` per trigger compared
   with the ES→NQ control; and the kill-test statistic on a large-trigger-only subset.
e. **Clock offset.** Each day, the offset estimate δ = midpoint of the forward (+L) and
   reverse (−L) modes is logged. It is not used to correct any timestamp.
f. **Geometry sensitivity.** Rain labels on a **±25 km** corridor buffer (`L25_wide`,
   `L50_wide`) beside the ±10 km primary; the kill-test statistic is re-run with the
   wider label.
g. **Gate 0 review.** A Gate 0 miss whose mode lies within **200 µs** of the 3.9-4.6 ms
   band, with a clock offset δ that accounts for it, is flagged for Abhay's review
   instead of stopping the project automatically.

## Implementation decisions

These fill open questions in the PRD; they do not change it.

- **Front month:** Databento continuous symbols ranked by prior-day volume, `ES.v.0` and
  `NQ.v.0` with `stype_in="continuous"`; exactly one `instrument_id` per day is asserted.
  SPY is requested by raw symbol.
- **Schema:** MBP-1 only. It already carries trades, so no separate trades-schema
  purchase.
- **Request window:** session hours only, with explicit UTC bounds 13:25-20:05 in summer
  (14:25-21:05 in winter), derived with `zoneinfo` from the ET session, never a fixed
  offset.
- **Ordering:** Databento files are ordered by `ts_recv`; events are sorted by `ts_event`
  before the trigger-response merge.
- **Geometry:** the great circle Aurora→Carteret is computed with `pyproj.Geod`, not by
  interpolating latitude and longitude.
- **MRMS:** file times are UTC; longitudes are 0-360; negative values mean missing and are
  masked before any maximum.
- **Cost guard:** every request is priced with `metadata.get_cost` first, **and** a
  cumulative on-disk spend ledger (`manifests/spend_ledger.csv`) is hard-capped at
  `budget_usd_ceiling` (**$50**) (raised from $25 by the 2026-12-01 amendment below). Spend is recorded before the response is parsed, and a
  cached date is never requested again.
- **Purchase order:** one dry day of ES and SPY first; Gate 0 runs on it before any storm
  day is bought.
- **Storm-rule fallback:** if `L50` > 10 km for 30 minutes yields fewer than 3 days in the
  chosen summer, the rule is re-run with `L25` > 10 km; if that still yields fewer than 3,
  the next summer is scanned with the same sequence.

## Known limitations

- Databento's XNAS.ITCH history starts on 2018-05-01 (from research; [VERIFY] with the
  free `metadata.get_dataset_range`). A 2011-2012 run therefore cannot use Databento for
  the New Jersey leg and needs another source.

## Amendments

- **2026-12-01, before any market-data purchase:** spend ceiling raised from $25 to $50 by
  Abhay. Budget only; no threshold, definition or sample rule changed.

### Pre-unblinding note (2026-12-01T12:52Z)

Pre-unblinding note (2026-12-01, written after Gate 0 on dry day 2025-06-02 and before
any storm-day data was bought). It changes no definition, threshold or sample.

- On the clear day the primary baseline window (−5 to 0 ms) contains the reverse SPY→ES
  mode at −3.975 ms: the baseline level is about 398 counts per bin, against about 6 on
  the −3.4 to −0.6 ms window. This biases clear-day `slow_share` by about −11 percentage
  points (−0.050 with the primary baseline, +0.061 with the alternative).
- That reverse mode travels the same microwave route, so rain may move it out of the
  window: the primary statistic's baseline can itself respond to rain. The direction of
  that effect is not established.
- The pre-registered alternative-baseline secondary (a) is therefore the key robustness
  check. The verdict stays as pre-registered; any disagreement between the primary and
  alternative-baseline verdicts goes to Abhay at G1.
- Gate 0 observations: the fast mode is bimodal (aggressive-trade responses peak at about
  3.975 ms, BBO responses at 4.225 ms), and the clear-day fiber window (5.5-9.0 ms) is
  nearly empty.
- Dry day 2025-06-12 falls in the ES June roll week. It is kept as selected by the
  pre-registered rule and flagged.

## Machine-readable thresholds

<!-- precommit:yaml (parsed by tests/test_precommit.py; keep in sync with config/project.yaml) -->
```yaml
primary_outcome: slow_share
secondary_outcome: t50
features:
  fast_window_ms: [3.8, 5.5]
  slow_window_ms: [5.5, 9.0]
  min_triggers_per_min: 50
  fallback_window_min: 5
histogram: {lag_min_ms: -5, lag_max_ms: 15, bin_us: 50, baseline_ms: [-5, 0]}
gate0:
  mode_window_ms: [3.9, 4.6]
  review_margin_us: 200
storm_selection:
  l50_km_threshold: 10
  min_storm_minutes: 30
  fallback_l25_km_threshold: 10
matching: {dry_days: 5, within_weeks: 3, vol_terciles: true, rv_sample_seconds: 1}
killtest:
  permutations: 5000
  go: {slow_share_pp: 10, t50_ms: 0.3, min_days_same_sign: 2, p: 0.01, control_ratio_max: 0.25}
  nogo: {slow_share_pp: 3, t50_ms: 0.1}
  nogo_interval: {level: 0.95, block_minutes: 15, resamples: 2000}
  weak_go:
    onset_minutes: 15
    episode_gap_minutes: 5
    dose_label: L50
    dose_quantile: 0.6667
    p: 0.05
    control_ratio_max: 0.25
seeds: {bootstrap: 0, permutation: 0}
# Secondary analyses: reported alongside, never change the verdict.
secondary:
  alt_baseline_ms: [-3.4, -0.6]
  K_extended: 6
  K_min: 3
  leading_edge_bin_us: 5
  sensitivity_buffer_km: 25
budget_usd_ceiling: 50
```

This file and these thresholds are committed before any storm-day data pull.
