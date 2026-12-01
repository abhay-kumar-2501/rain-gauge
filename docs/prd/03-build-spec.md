# Build spec

Everything here is something an engineer builds, runs or tests; the day-1 kill test gates all work after it.

## Functional requirements

Thirty-four requirements, each with a test an engineer can run. P0 = must ship; P1 = ship if the schedule holds; cut order is P1 from the bottom up.

**Data and pipeline**

| ID | P | Requirement | Acceptance test |
|---|---|---|---|
| FR-01 | P0 | Cost guard: every Databento request is priced with `metadata.get_cost` first and refused above the configured ceiling | Unit test with a mocked cost above ceiling raises; log shows cost per job |
| FR-02 | P0 | Ingest ES and SPY top-of-book for configured dates into per-day Parquet of signed events with nanosecond integer `ts_event` | Row counts match Databento job metadata; schema test passes; no `ts_recv` used downstream |
| FR-03 | P0 | Ingest MRMS PrecipRate and PrecipFlag for the same sessions from the public S3 bucket, with file hashes recorded | Manifest lists every key and hash; missing files reported, not silently skipped |
| FR-04 | P0 | Build the tier-1 corridor (great circle Aurora→Carteret, ±10 km buffer) and sample rain along it per minute | Known-storm fixture: path rain is non-zero when radar shows the cell on the route |
| FR-05 | P1 | Build tier-2 tower chains per network from FCC filings, with hop frequency and length | Hop count and median hop length per network within 10% of IMC 2020 figures, or the difference explained |
| FR-06 | P0 | Compute per-minute response histograms (−5 to +15 ms, 50 µs bins) for each configured pair | Synthetic test: injected 4.0 ms lag is recovered within one bin |
| FR-07 | P0 | Compute per-minute features (slow_share, t05, t50, t95, peak location, height, FWHM, n) with bootstrap intervals | Synthetic mixture of 4 ms and 6.5 ms modes returns the planted slow_share within its interval |
| FR-08 | P0 | Compute per-minute weather labels (Rmax_path, L25, L50, per-hop attenuation, primary and secondary binary labels) | Unit test against hand-computed attenuation for one hop and one rain profile |
| FR-09 | P0 | Exclusion calendar: releases, FOMC days, halts, incidents, first and last 5 minutes | Excluded minutes absent from every downstream table |
| FR-10 | P0 | Timezone correctness: exchange time in UTC, sessions in ET, including DST changes | Tests on one date each side of a DST switch |
| FR-11 | P0 | One command runs raw → figures → site artifacts | `make all` on a clean clone with cached raw data reproduces artifact hashes |

**Analysis**

| ID | P | Requirement | Acceptance test |
|---|---|---|---|
| FR-12 | P0 | Gate 0 report: clear-day histogram with mode location and width | Report states pass/fail against the 3.9-4.6 ms criterion |
| FR-13 | P0 | Kill-test report: per-day and pooled effect, permutation p-value, control effect, verdict | Verdict is computed by code from config thresholds, not typed by hand |
| FR-14 | P0 | Pre-commitment: thresholds and primary outcome are in a tagged git commit dated before the first storm-day pull | Tag exists; data-pull log timestamps are later than the tag |
| FR-15 | P0 | Matched-control estimator and triple difference against the zero-distance control | Returns zero within interval on a shuffled-label dataset |
| FR-16 | P0 | Placebo suite: spatial, temporal, after-close | All placebo results exported, including any that fail |
| FR-17 | P1 | Dose-response by attenuation bucket and event study around threshold crossing | Figures generated for the quant panel |
| FR-18 | P1 | Inversion model with leave-one-storm-day-out validation, baselines and calibration (go and weak go only) | Held-out months never read before the final scoring run; baseline table exported |
| FR-19 | P0 | Null path: upper-bound estimate, and the 2011-2012 pipeline run with pre-MRMS weather | Upper bound exported with interval; 2011-2012 Gate 0 report produced |

**Website**

| ID | P | Requirement | Acceptance test |
|---|---|---|---|
| FR-20 | P0 | Outcome switch: one config value (`strong`, `partial`, `null`) selects headline, hero, leads, game set and section 5-7 content | Build each variant; snapshot tests show the right copy; no strong-only claim appears in the other two |
| FR-21 | P0 | Hero per the Experience spec, with static first frame | With JavaScript disabled, headline, readout, date and poster are visible |
| FR-22 | P0 | Sections 1-5 complete by scrolling alone | Scripted scroll-only session shows every section 1-5 visual in its final state |
| FR-23 | P0 | Storm scrubber (I1) with all states and keyboard control | Keyboard-only test completes play, pause, step, speed change; URL updates |
| FR-24 | P0 | Gallery (I2) with at least 2 no-effect storms and 1 dry day | Build fails if the storm manifest lacks them |
| FR-25 | P0 | Race (I3) and rain slider (I4) | Visual regression test at rain off/on, 6/11 GHz |
| FR-26 | P1 | Game (I5) from the held-out answer set | Score arithmetic test; answer file not exposed before reveal in the round UI |
| FR-27 | P0 | Plain / Quant switch with drawers and URL state | Mode persists on reload; scroll position holds within one paragraph |
| FR-28 | P1 | Quant panel (I6) from precomputed aggregates | Every control combination resolves to an existing file |
| FR-29 | P0 | "How sure are we?" badge on every headline number | Lint: any number rendered through the headline-number component without interval and n fails the build |
| FR-30 | P0 | Share: state URLs, per-storm share image, copy-link | Link opened in a fresh browser restores storm, time and mode |
| FR-31 | P1 | Embed route, clips, game card, sound (I7) | Embed renders in an iframe at 360 px wide |
| FR-32 | P0 | Accessibility per the Experience spec | Automated audit has zero critical issues; manual keyboard and screen-reader pass on sections 1-7 |
| FR-33 | P0 | Performance budgets per the Experience spec | Lighthouse mobile CI thresholds enforced; bundle-size check in CI |
| FR-34 | P0 | Compliance: no prices or ticks in any shipped file; no personal names from FCC data; no firm-to-network claims | Automated scan of the build output for price-like fields and for names in the FCC contact list; manual copy review |

## Offline data pipeline

Ten stages run once on a laptop and turn raw ticks and radar into small static files; the market and weather branches never read each other's data until stage 7.

| Stage | Does | Reads | Writes | Format and size |
|---|---|---|---|---|
| P0 Config | Pins datasets, schemas, symbols, roll rule, dates, thresholds, seeds |  | `config/project.yaml` | YAML, in git |
| P1 Market ingest | Prices each request, downloads ES MBP-1 and SPY Nasdaq top-of-book + trades | Databento GLBX.MDP3, XNAS.ITCH | `data/raw/market/<dataset>/<date>.dbn.zst` + job manifest | About 0.5-2 GB compressed per day [VERIFY with `get_cost`]; 60 days fits on a laptop |
| P2 Event extraction | Keeps events that change ES trade price or top-of-book mid, and SPY quote changes and aggressive trades; signs each ±1 | P1 | `data/events/<pair>/<date>.parquet` | Parquet: `ts_event` (int64 ns), `side` (int8), `kind` (enum) |
| P3 Radar ingest | Downloads PrecipRate and PrecipFlag for each session | `s3://noaa-mrms-pds` | `data/raw/mrms/<date>/` + key/hash manifest | GRIB2, about 1 MB per file, about 200 files per product per session |
| P4 Geometry | Builds the tier-1 corridor; tier 2 builds tower chains per network | FCC licence data; IMC 2020 method | `data/geo/corridor.geojson`, `data/geo/networks.geojson` | GeoJSON, under 1 MB; no contact names retained |
| P5 Path rain | Samples the radar field along the corridor and along each hop; integrates attenuation | P3, P4 | `data/weather/<date>.parquet` | One row per minute (2-minute radar held to the next update); per-hop table in tier 2 |
| P6 Response histograms | Two-pointer merge of trigger and response events into signed lag counts | P2 | `data/hist/<pair>/<date>.parquet` | 400 bins × 390 minutes per pair per day |
| P7 Features and join | Per-minute timing features with bootstrap intervals; joins weather labels and exclusions | P5, P6 | `data/features/<date>.parquet` | One row per minute per pair |
| P8 Analysis and model | Gate 0, kill test, matched controls, placebos, dose-response, inversion model | P7 | `results/*.parquet`, `results/figures/`, `results/verdict.json` | Small |
| P9 Site export | Writes everything the site reads, and nothing else | P4, P5, P7, P8 | `site/static/data/` | JSON, GeoJSON, WebP or MP4; ≤ 1.5 MB per storm |

**Rules**

- **Timestamps:** use `ts_event` on both sides (CME tag 60 TransactTime; Nasdaq matching-engine time). Never `ts_recv`: Databento captures CME and Nasdaq at different sites ([CME](https://databento.com/docs/venues-and-datasets/glbx-mdp3), [Nasdaq](https://databento.com/docs/venues-and-datasets/xnas-itch)).
- **Kernel:** the P6 merge is written with numba or polars; it is the only performance-critical code.
- **Idempotent stages:** each stage skips dates whose output exists with a matching input hash.
- **Pairs:** ES→SPY at Nasdaq is required. ES→NQ (zero-distance control, inside Aurora) is required. NQ→QQQ, SPY at NYSE Arca (Mahwah), SPY→IVV (control inside Carteret) and the reverse direction SPY→ES are added if budget allows.
- **Front month:** ES and NQ use the front contract under the roll rule pinned in config.
- **Radar resolution:** about 1 km grid [VERIFY]; MRMS archive starts October 2020 ([IEM](https://mesonet.agron.iastate.edu/archive/mrms.php)).
- **Nothing raw leaves the laptop.** Only P9 output is deployed; the public repo carries code and derived per-minute data.

## Measurement and statistics spec

The primary outcome is slow_share, the fraction of Chicago-triggered responses that arrive in the fiber window; the peak of the response is expected not to move.

**Why the peak will not move.** If any one network survives the rain, the fastest responses still arrive at about 4 ms. The signal is mass migrating from the ~4 ms mode to a ~6.5 ms fiber mode, or the fast mode thinning.

**Events**

| Role | Definition |
|---|---|
| Trigger | ES front-month event that changes the trade price or the top-of-book mid, signed +1 up, −1 down |
| Response | SPY best-bid-or-offer change or aggressive trade on Nasdaq, signed the same way |
| Session | Regular hours, first and last 5 minutes dropped |
| Exclusions | ±2 minutes around 8:30, 10:00 and 14:00 ET releases; FOMC days; halts; exchange incidents |

**Estimators**

1. **Signed response histogram (primary).** For each trigger, count responses at lags −5 to +15 ms in 50 µs bins, weighted by trigger sign × response sign. Subtract the baseline taken from −5 to 0 ms.
2. **Cross-market activity** ([Dobrev and Schaumburg](https://www.atlantafed.org/-/media/documents/news/conferences/2018/1018-financial-stability-implications-of-new-technology/papers/dobrev-schaumburg_high-frequency-cross-market-trading.pdf)) as a second view of the same lag structure.
3. **Lead-lag cross-check** ([Hoffmann, Rosenbaum and Yoshida](https://arxiv.org/pdf/1303.4871)) on mid-price changes, using the Hayashi-Yoshida estimator, not previous-tick sampling ([Huth and Abergel](https://www.arxiv.org/pdf/1111.7103)).

**Per-minute features**

| Feature | Definition |
|---|---|
| `slow_share` (primary) | Response mass in 5.5-9 ms ÷ response mass in 3.8-9 ms |
| `t05`, `t50`, `t95` | Time by which 5%, 50%, 95% of the 0-15 ms response has arrived |
| `peak_loc`, `peak_height`, `fwhm` | Location, height and full width at half maximum of the fast mode |
| `fast_count`, `slow_count` | Absolute response counts in the fast and slow windows |
| `early_mass` | Response mass before about 3.9 ms: common information or clock error, tracked separately |
| `n` | Trigger count in the minute |

- If `n` < 50 triggers in a minute [VERIFY], use a trailing 5-minute exponentially weighted window.
- Intervals come from a bootstrap over triggers.
- Use location and shape, not height; height scales with volatility.

**Clocks.** Venue clocks are not guaranteed to agree ([Databento timestamping guide](https://databento.com/docs/architecture/timestamping-guide)). A constant offset cancels in rain-versus-dry. Check drift by tracking the clear-day peak location daily; it should be stable to about 10 µs.

**Gate 0.** The clear-day histogram must show a sharp mode at 3.9-4.6 ms. If it does not, the project stops.

**Identification design**

| Element | Specification |
|---|---|
| Matched controls | For each rain minute: the same minute of day on 5 dry days within ±3 weeks, in the same realized-volatility tercile |
| Triple difference | (rain − dry) × (ES→SPY − ES→NQ). The zero-distance pair absorbs volatility effects that are not about the route. |
| Dose-response | Effect by bucket of worst-hop attenuation; expect a threshold near the fade margin, not a smooth slope |
| Event study | ±30 minutes around the threshold crossing; a real effect is step-like within 1-2 minutes |
| Spatial placebos | Rain 150-400 km off the corridor; rain in Texas |
| Temporal placebos | The same clock time ±1 day; labels shifted ±60 minutes; storms after the close |
| Geography | West-to-east crossing time should match the effect's duration; a New Jersey-only storm should affect the Carteret-Mahwah metro lag |
| Direction | Both ES→SPY and SPY→ES should degrade |
| Composition | Report `fast_count` and `slow_count`: did fast traders fall back to fiber, or withdraw? |

**Confounders tracked, not solved:** summer convection overlaps the afternoon volume surge; non-rain fades (multipath and ducting on calm humid mornings, wet snow, icing); redundancy reroutes that add only microseconds; radar overestimates in hail and bright band, handled with PrecipFlag.

**Kill-test statistic.** Mean over rain minutes minus mean over matched dry minutes, for `slow_share` and `t50`. Significance by circular-shift permutation: 5,000 rotations of the rain labels within each day. Run the identical test on ES→NQ. Verdict thresholds are in the overview tab and live in config.

**Prior work to match.** [Laughlin, Aguirre and Grundfest](https://arxiv.org/pdf/1302.5966) stacked SPY responses to ES price changes over ±30 ms. [Budish, Cramton and Shim](https://conference.nber.org/conf_papers/f69665.pdf) found the ES-SPY correlation peak near 8-9 ms in 2011 data. The 2011-2012 run should reproduce slower modes of that order before it is trusted.

## Weather labeling spec

Each trading minute gets a rain label computed from radar and route geometry alone, before any market data for that minute is examined.

**Inputs**

- MRMS PrecipRate (mm/h, 2-minute updates) and PrecipFlag (convective, stratiform, snow, hail) ([product tables](https://nssl.noaa.gov/projects/mrms/operational/tables.php)), from the anonymous bucket `s3://noaa-mrms-pds` ([registry](https://registry.opendata.aws/noaa-mrms-pds/)).
- Geometry tier 1: great circle Aurora→Carteret with a ±10 km buffer. Used for the kill test.
- Geometry tier 2: tower chains per network with hop frequencies, rebuilt from current FCC licences with the [IMC 2020](https://bdebopam.github.io/papers/imc2020-hft.pdf) method. Used for the full analysis.

**Labels per minute**

| Label | Definition | Tier |
|---|---|---|
| `Rmax_path` | Maximum rain rate on the path, mm/h | 1 |
| `L25`, `L50` | Path length in km with rain above 25 and 50 mm/h | 1 |
| `A_h` at 6, 11, 18 GHz | Per-hop attenuation in dB: sum over path samples of k·R^α·Δs, with k and α from ITU-R P.838-3 | 2 |
| `A_worst` | Largest `A_h` on the chain | 2 |
| `n_hops_out` | Number of hops with `A_h` > 30 dB | 2 |
| `rain_primary` (binary) | Any 11 GHz hop with `A_h` > 30 dB | 2 |
| `rain_secondary` (binary) | `L25` > 10 km | 1 |
| `frac_networks_impaired` | Share of the reconstructed networks with at least one hop out | 2 |
| `precip_type` | Dominant PrecipFlag class on the path | 1 |

```latex
A_h = \sum_{i \in \text{hop}} k(f)\, R_i^{\alpha(f)}\, \Delta s_i
```

**Rules**

- Integrate the radar field along each hop. Do not use the [P.530](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.530-18-202109-I!!PDF-E.pdf) path-reduction shortcut, which is built for point rain rates.
- The 30 dB outage threshold stands in for an assumed 30-40 dB fade margin [VERIFY]. It is a config value and the dose-response analysis tests it.
- Until tier 2 exists, the kill test uses `L50` > 10 km as its rain definition.
- Flag minutes where PrecipFlag is hail or bright band; radar overestimates rain there. Report results with and without them.
- Radar updates every 2 minutes; each minute takes the most recent field. No interpolation.

**Storm-day selection (fixed rule)**

1. Scan one summer (2023-2025) of MRMS on the tier-1 corridor during regular trading hours.
2. Keep days with at least 30 minutes where `L50` > 10 km.
3. Rank by minutes above threshold. The top 3 are the kill-test storm days.
4. Match each with a dry day: same weekday, same month, similar volatility.
5. Consider Friday 29 September 2023 (New York and New Jersey flooding) as a fourth day if its heavy rain fell in trading hours [VERIFY].

Do not pick storms from news reports. The [15 July 2024 Chicago derecho](https://www.weather.gov/lot/2024_07_15_Derecho) struck between 8:25 and 10:30 PM CDT, after the close. The [29 June 2023 Indiana derecho](https://www.weather.gov/ind/june292023derecho) likely passed south of the corridor. The [14 July 2025 New Jersey flood](https://www.weather.gov/media/marfc/Flood_Event_List/Flood_Events_2025/07_14_2025FloodSummary.pdf) was likely in the evening.

**2011-2012 weather.** MRMS does not reach back that far. Use NOAA station precipitation as the original paper did (83 stations, 15-minute totals), or NEXRAD archives [VERIFY]. Labels will be coarser, so the 2011-2012 run reports only the tier-1 style labels.

## Inversion model spec

The model answers one yes/no question per minute, "is a convective cell on the path?", from market timing alone; it is built only under a go or weak-go verdict.

| Item | Specification |
|---|---|
| Unit | One trading minute |
| Target | `rain_primary` (any 11 GHz hop above 30 dB). Under weak go: storm-onset windows only, and no minute-level claim. |
| Features | Per-minute timing features; their 5- and 15-minute rolling means and slopes; the same features for the zero-distance control; minute of day; realized volatility |
| Forbidden inputs | Any weather variable, date, or day identifier |
| Realistic resolution | Binary "cell on path" at 5-15 minute resolution. Not rain rate, not location. |

**Models, in order**** of complexity. Keep a step only if it improves held-out PR-AUC; report every step tried****.**

1. Threshold on `slow_share`.
2. Logistic regression.
3. Gradient boosting.
4. Two-state hidden Markov model over the score, to smooth minute-level flicker.
5. Small 1-D temporal CNN, only if steps 1-4 show signal.

**Validation**

- Leave-one-storm-day-out cross-validation. Never split by minute: neighbouring minutes share a storm.
- Final test on held-out months that no code reads until the scoring run.
- Isotonic calibration; publish the reliability curve and Brier score.

**Metrics**

| Metric | Why |
|---|---|
| PR-AUC | Positives are under about 2% of minutes; ROC-AUC alone flatters |
| ROC-AUC | For comparison with other work |
| Precision at 50% recall | The number a lay reader can grasp |
| Event detection rate and delay against radar onset | Storm-level, matches the site's story |
| False alarms per dry day | The cost of trusting the gauge |

**Baselines (all reported beside the model)**

| Baseline | Guards against |
|---|---|
| Climatology by minute of day and month | The model learning "summer afternoons" |
| Volatility and volume only | The model learning "busy markets". **Headline number = lift over this.** |
| Shuffled-day features | Leakage in the pipeline |
| Off-path rain as the target | The model detecting weather in general, not the route |

**Game score.** The site's "our model [X]/8" is the calibrated model's thresholded answer on the same 8 held-out windows the reader sees.

The approach mirrors rainfall sensing from commercial microwave links ([Messer et al., 2006](https://www.tau.ac.il/~pinhas/papers/2006/Messer_et_al_SCIENCE_2006.pdf)), with trade timing standing in for received signal level.

## Precomputed artifacts the site needs

The site computes nothing; stage P9 writes every file below into `site/static/data/`.

| Artifact | File | Contents | Limit |
|---|---|---|---|
| Verdict | `verdict.json` | `strong`, `partial` or `null`; headline numbers with interval and n; pre-commitment commit hash |  |
| Storm manifest | `storms.json` | 8-12 entries: id, date, place, peak rain, verdict tag, featured flag; at least 2 no-effect and 1 dry |  |
| Routes | `corridor.geojson`, `fiber.geojson` | Tower chain and schematic fiber route; tower attributes: height, band, licensee type (no personal names) | Under 1 MB |
| Radar per storm | `storms/<id>/radar.webm` or WebP sprite | Cropped to the corridor, recoloured to the blue ramp, about 5-minute steps (consider 2-minute) | Part of 1.5 MB per storm |
| Per-link rain | `storms/<id>/links.json` | Per frame, per hop: rain rate and attenuation, link up/down |  |
| Timing series | `storms/<id>/series.json` | `slow_share`, `t50`, counts, at 10-30 s steps with intervals; rain-on-path series | JSON or Arrow |
| Annotations and narration | `storms/<id>/notes.json` | 2-4 fixed annotations; 3-5 sentence text narration; chart text summary |  |
| Quant aggregates | `quant/<window>_<threshold>_<year>.json` | Distributions, dose-response, placebos, control, sample sizes for every allowed control combination |  |
| Small multiples | `allstorms.json` | One compact trace per storm day and dry control |  |
| Game set | `game.json` | 8 held-out windows: trace, answer, radar frame id, model answer |  |
| Attenuation table | `attenuation.json` | k and α by band for the rain slider |  |
| Share assets | `share/<id>.png`, `share/<id>.mp4`, `share/<id>.gif` | 1200 × 630 image; 10-second clip |  |

Every JSON file carries a `schema_version` and the pipeline commit hash. The site build fails on a missing or mismatched file.

## Site architecture

The site is a set of prerendered static files on a CDN with no backend; all state lives in the URL and local storage.

| Concern | Choice | Reason |
|---|---|---|
| Framework | SvelteKit, fully prerendered (static adapter) | Small bundles; article HTML readable before JavaScript loads |
| Scales and layout maths | D3 scales and shapes only | No full charting library needed |
| Traces and histograms | Canvas | Smooth scrubbing at 30-60 fps |
| Map | MapLibre GL with a minimal vector style, lazy-loaded | Rotation, vector crispness, no API key lock-in. Not deck.gl: the data is small. |
| Scroll triggers | scrollama or IntersectionObserver | No scroll hijacking |
| Radar | Pre-rendered muted video or WebP sprite, positioned over the map | No tile server |
| Hosting | Static CDN | No backend to run or secure |
| Analytics | Cookieless aggregate counter | See the Experience spec |
| State | `?storm`, `?t`, `?mode` in the URL; mode also in local storage | Shareable moments |

**Routes**

| Route | Content |
|---|---|
| `/` | The article, all ten sections |
| `/embed/storm/<id>` | Scrubber only, with attribution |
| `/methods` | Optional standalone copy of section 9 for linking [TEST] |

**Component map**

| Component | Used in | Reads |
|---|---|---|
| `Hero` | Section 1 | `verdict.json`, featured storm files, poster image |
| `Race` | Section 2 | None (illustration) |
| `CorridorMap` | Sections 1, 3, 5 | `corridor.geojson`, `fiber.geojson` |
| `RainLink` | Section 4 | `attenuation.json` |
| `StormScrubber` | Section 5, embed | `storms/<id>/*` |
| `StormGallery` | Sections 1, 5, 6 | `storms.json` |
| `SmallMultiples` | Section 6 | `allstorms.json` |
| `QuantPanel` | Section 6 | `quant/*.json` |
| `GaugeGame` | Section 7 | `game.json` |
| `SureBadge`, `HeadlineNumber` | Everywhere | `verdict.json` |
| `Drawer`, `Term`, `ModeSwitch` | Everywhere | Copy files |

**Rules**

- All copy lives in one file per outcome (`copy/strong.md`, `copy/partial.md`, `copy/null.md`) plus `copy/shared.md`. Components contain no prose.
- Headline numbers render only through `HeadlineNumber`, which refuses a value without interval and n.
- The outcome is read from `verdict.json` at build time. There is no runtime switch a reader can flip.
- The site can be built end to end on schematic fixture data, so site work never waits for the pipeline.

## Repo layout and config

One repository holds the pipeline and the site, joined only by the exported data folder and one config file.

```text
rain-gauge/
  config/
    project.yaml          # the single source of truth (below)
    exclusions.csv        # release times, FOMC days, halts, incidents
  pipeline/
    ingest_market.py      # P1  (cost guard lives here)
    extract_events.py     # P2
    ingest_mrms.py        # P3
    geometry.py           # P4
    path_rain.py          # P5
    histograms.py         # P6  (numba kernel)
    features.py           # P7
    analysis/             # P8: gate0, killtest, matched, placebo, dose, model
    export_site.py        # P9
  tests/                  # synthetic-lag, attenuation, timezone, schema tests
  data/                   # gitignored: raw, events, hist, weather, features
  results/                # derived per-minute data + figures (publishable)
  manifests/              # Databento job IDs, MRMS keys, hashes
  site/
    src/routes/           # /, /embed/storm/[id]
    src/lib/components/
    src/lib/copy/         # strong.md, partial.md, null.md, shared.md
    static/data/          # P9 output; fixtures until real data lands
  Makefile                # make killtest | make all | make site
  PRECOMMIT.md            # thresholds + primary outcome, tagged before unblinding
```

****** (keys an engineer must not hard-code elsewhere)**

```yaml
datasets:
  futures: {dataset: GLBX.MDP3, schema: mbp-1, symbols: [ES, NQ], roll: front_month}  # exact roll rule: open question
  equities: {dataset: XNAS.ITCH, schema: mbp-1, symbols: [SPY]}                         # plus trades; QQQ, IVV if budget allows
budget_usd_ceiling: null        # Abhay to set
dates:
  killtest_storm: []            # filled by the radar rule, not by hand
  killtest_dry: []
  heldout_months: []            # chosen before any analysis
session: {tz: America/New_York, open: "09:30", close: "16:00", trim_minutes: 5}
histogram: {lag_min_ms: -5, lag_max_ms: 15, bin_us: 50, baseline_ms: [-5, 0]}
features:
  fast_window_ms: [3.8, 5.5]
  slow_window_ms: [5.5, 9.0]
  min_triggers_per_min: 50      # [VERIFY]
  fallback_window_min: 5
corridor: {from: Aurora_IL, to: Carteret_NJ, buffer_km: 10}
weather:
  bands_ghz: [6, 11, 18]
  outage_db: 30                 # stands in for a 30-40 dB fade margin [VERIFY]
  l50_km_threshold: 10
  min_storm_minutes: 30
matching: {dry_days: 5, within_weeks: 3, vol_terciles: true}
killtest:
  permutations: 5000
  go: {slow_share_pp: 10, t50_ms: 0.3, min_days_same_sign: 2, p: 0.01, control_ratio_max: 0.25}
  nogo: {slow_share_pp: 3, t50_ms: 0.1}
seeds: {bootstrap: 0, permutation: 0, model: 0}
outcome: null                   # strong | partial | null, written by make killtest
```

**Conventions**

- Python 3.11+, polars and numba for data, pytest for tests. Node LTS for the site. Exact versions pinned in lock files.
- The Databento API key is read from an environment variable and never committed.
- `data/` never enters git. `results/` and `manifests/` do.
- Every pipeline stage is a CLI that takes `--date` or `--all` and reads only `config/project.yaml`.

## 7-day plan across parallel subagents

Five subagent lanes run in parallel for seven days; only the day-1 verdict and the day-4 analysis freeze block other lanes.

<!-- embed: {'id': '.33964', 'rev': '12', 'h': '8ed002e6', 'caption': '7-day plan · 5 lanes, 2 gates', 'ref': 'node/94fa24d2-a7a2'} -->

The site lanes (D, E) build on fixture data from day 1 and swap in real storms on day 4, so they never wait for the pipeline. Lane B is free from day 4 and joins testing.

**Lanes**

| Lane | Owns | Never touches |
|---|---|---|
| A. Market pipeline | P1, P2, P6, P7; cost guard; synthetic-lag tests | Weather code, site |
| B. Weather and geometry | P3, P4, P5; storm-day scan; attenuation tests | Market data |
| C. Analysis and model | P8, P9; Gate 0; kill test; placebos; model; verdict | Raw ingest |
| D. Site story | Shell, design system, hero, sections 2-4 and 8-10, copy for three outcomes, accessibility | Pipeline |
| E. Site interactions | Scrubber, gallery, small multiples, game, quant panel, share assets, embed | Pipeline |

**Tasks and dependencies**

| ID | Day | Lane | Task | Depends on | Done when |
|---|---|---|---|---|---|
| T01 | 1 | C | Write `PRECOMMIT.md` and config thresholds; tag the commit | Abhay approves thresholds | Tag pushed before any storm pull |
| T02 | 1 | B | Scan one summer of MRMS; output ranked storm days and matched dry days | T01 | 3 storm + 3 dry dates in config |
| T03 | 1 | A | Cost guard; pull 1 clear day of ES + SPY; event extraction; histogram kernel | T01 | Synthetic-lag test passes |
| T04 | 1 | C | Gate 0 on the clear day | T03 | Pass/fail report |
| T05 | 1 | A, C | Pull the 6 kill-test days; features; kill-test report | T02, T04 | `verdict.json` written |
| T06 | 1 | D | Site scaffold, design tokens, fixture data schema, `HeadlineNumber` | None | Fixture site builds |
| T07 | 1 | E | Corridor map with tier-1 route; scrubber on fixture data | T06 | Keyboard-operable scrubber |
| T08 | 1 | B | Check 2011-2012 weather source and 2011-2012 Nasdaq data coverage | None | One-paragraph feasibility note |
| **G1** | 1 | Abhay | **Go / weak go / no-go** | T05, T08 | Outcome set in config |
| T09 | 2-3 | A | Full pull (about 60 days), or the 2011-2012 pull under no-go; control pairs | G1 | Events and histograms for all dates |
| T10 | 2-3 | B | Tier-2 tower chains; per-hop attenuation labels | G1 | FR-05, FR-08 pass |
| T11 | 2-3 | D | Hero, race, corridor section, rain slider; three copy files drafted | T06 | Sections 1-4 scroll-complete on fixtures |
| T12 | 2-3 | E | Gallery, small multiples, state URLs | T07 | FR-24, FR-30 pass on fixtures |
| T13 | 4 | C | Matched controls, triple difference, placebos, dose-response; upper bound under no-go | T09, T10 | Results exported |
| T14 | 4 | C | Inversion model (go and weak go only) | T13 | Baseline table and game set exported |
| T15 | 4 | C, E | P9 export; scrubber wired to real storms | T13 | Real storm plays end to end |
| **G2** | 4 | Abhay | **Analysis freeze** | T13-T15 | No further changes to estimates |
| T16 | 5 | E | Game, quant panel | T14, G2 | FR-26, FR-28 pass |
| T17 | 5 | D | Final copy for the shipped outcome; sections 6, 8, 9, 10; drawers | G2 | Every number rendered from `verdict.json` |
| T18 | 6 | D, E | Accessibility pass; performance pass; share images, clips, embed | T16, T17 | FR-31 to FR-33 pass |
| T19 | 6 | Abhay | 3-second test and read-through with 5 lay readers | T17 | 4 of 5 pass, or headline changed |
| T20 | 7 | C | Hostile review: a fresh "quant sceptic" subagent tries to break every claim | T17 | Every finding fixed or added to caveats |
| T21 | 7 | All | Fixes; licensing confirmation; reproducibility run on a clean clone; launch | T18-T20 | Release criteria met |

**If the schedule slips, cut in this order:** sound, clips and GIFs, embed, tier-2 geometry for networks beyond the fastest few, CNN, extra pairs (NQ→QQQ, Arca), game.

**What each verdict changes after G1**

|  | Go | Weak go | No-go |
|---|---|---|---|
| T09 pull | About 60 recent days | About 60 recent days, weighted to extreme storms | Recent storm days for the bound, plus 2011-2012 days |
| T14 model | Minute-level detector | Storm-onset detector only | Skipped, or 2011-2012 only if the signal is there |
| Copy file | `strong.md` | `partial.md` | `null.md` |
| Game | Recent held-out windows | Extreme storms, stated as such | 2011-2012 windows, or cut |

## Release criteria

The site launches only when every box below is ticked; any unticked box is a launch blocker, not a follow-up.

**Evidence**

1. Verdict computed by code from pre-committed thresholds; commit tag predates the first storm-day pull.
2. Every headline number on the site comes from `verdict.json` with interval and n.
3. Placebo and zero-distance control results are published, including any that look bad.
4. Held-out months were read exactly once, for the final score.
5. Hostile review complete; each finding fixed or listed under caveats.
6. Every [VERIFY] in this doc is resolved or its claim is removed from the site.

**Experience**

1. 3-second test passed by 4 of 5 lay readers.
2. Scroll-only session shows sections 1-5 complete on a phone.
3. Gallery includes at least 2 no-effect storms and 1 dry day.
4. All P0 requirements pass their acceptance tests.
5. Accessibility: zero critical automated issues; manual keyboard and screen-reader pass.
6. Performance budgets met in CI on the mobile profile.
7. Copy contains no claim stronger than the verdict; "illustration" and "real data" tags on every visual.

**Compliance**

1. Databento's written confirmation that publishing these derived aggregates is permitted; CME derived-data terms checked.
2. Build-output scan finds no prices, ticks or personal names.
3. No statement links any network to a trading firm.
4. "Not a forecast, not a trading signal" appears in section 10.

**Reproducibility**

1. `make all` on a clean clone reproduces the artifact hashes.
2. Public repo contains code, manifests and derived per-minute data, and no raw market data.

## Reproducibility checklist

A stranger with a Databento key should be able to rebuild every figure with one command.

1. One config file pins datasets, schemas, symbols, roll rule and dates.
2. Databento job IDs and MRMS object keys are recorded with file hashes in `manifests/`.
3. All random seeds are fixed in config: bootstrap, permutation, model.
4. One command runs raw → figures → site artifacts.
5. Thresholds and the primary outcome are committed and tagged in git before unblinding.
6. Held-out months stay untouched until the single final scoring run; the run is logged.
7. Timezone tests cover CME time in UTC and sessions in ET, across a DST change.
8. Code and derived per-minute data are published. Raw ticks never are.
9. Lock files pin every Python and Node dependency.
10. The README states the cost to reproduce, from `metadata.get_cost`, and the date it was priced.

## Open questions requiring Abhay's decisions

Eleven decisions belong to Abhay; the first three block day 1.

**Before day 1**

| # | Decision | Default if unanswered | Blocks |
|---|---|---|---|
| 1 | Approve the kill-test thresholds and primary outcome as written | None: work does not start | T01 |
| 2 | Databento budget ceiling beyond the $125 credit | $0 beyond credit | T03 |
| 3 | Which summer to scan for the kill test (2023, 2024 or 2025) | The most recent with full MRMS and Databento coverage | T02 |

**At the gates**

| # | Decision | Default if unanswered | Blocks |
|---|---|---|---|
| 4 | G1 verdict sign-off, including borderline results that fall between weak go and no-go | Treat borderline as the weaker verdict | T09 onward |
| 5 | Under no-go: is the 2011-2012 demonstration worth its extra data cost and weather work? | Yes, if T08 says both sources exist | T09 |
| 6 | Held-out months for the final model test | The last two calendar months of the sample | T14 |

**Before launch**

| # | Decision | Default if unanswered | Blocks |
|---|---|---|---|
| 7 | Headline A or C under a strong result, after the 5-reader test | A | T17 |
| 8 | Dark theme as default | Dark | T06 |
| 9 | Domain, host and analytics provider | Static host's free subdomain; no analytics until chosen | T21 |
| 10 | Faculty or practitioner read before launch | Skip if it delays launch more than 2 days | T21 |
| 11 | Public repo licence and whether the author's name and university appear on the site | Ask before publishing either | T21 |

**Facts still to verify (owner: the lane named)**

| Item | Owner | When |
|---|---|---|
| Exact Databento cost for 12 and 60 days, via `metadata.get_cost` | A | Day 1 |
| Raw data size per day (0.5-2 GB is an estimate) | A | Day 1 |
| Minimum triggers per minute (50) gives stable features | A, C | Day 1 |
| MRMS grid resolution (about 1 km) and archive completeness for the chosen summer | B | Day 1 |
| Hours of heavy rain on 29 September 2023 relative to trading hours | B | Day 1 |
| Pre-MRMS weather source for 2011-2012, and Nasdaq ITCH coverage for those years | B | Day 1 |
| Typical fade margin on these links (30-40 dB assumed) | B | Day 2-3 |
| Current FCC licences still match the 2020 network picture (9 networks, bands, hop lengths) | B | Day 2-3 |
| Whether any hollow-core fiber runs the long-haul Chicago-New Jersey route; only a New Jersey metro deployment was announced ([2 November 2026](https://www.webull.com/news/15854067056862208)) | D | Before copy freeze |
| CME derived-data terms and Databento's written confirmation | Abhay | Before launch |
| WRDS TAQ availability at Penn State, as a backup | Abhay | Only if Databento fails |
