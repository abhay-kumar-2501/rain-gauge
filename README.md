# Does heavy rain slow Wall Street's fastest connection? I checked. No detectable slowdown.

<p align="center">
  <img src="results/figures/hero_rain_vs_dry.png" width="100%"
       alt="Two nearly identical curves: how fast prices in New Jersey react to price moves in Chicago, during heavy rain on the route and on matched dry days. Both peak just under 4 milliseconds; neither shows a bump near the 6.5 millisecond fiber delay.">
</p>

<sub>Chart: real exchange data, not a simulation. Each curve is scaled so the area from 3.8
to 9 ms is 100%. Storm minutes carry a slightly heavier late tail (12.5% vs 9.7% of that area
falls in the shaded window), spread thinly out to 12 ms rather than piled up near 6.5 ms;
the minute-by-minute test fixed in advance puts the difference at +1.3 percentage points,
with a 95% range of −1.0 to +3.4. [How the chart is built](#the-response-curve-in-rain-and-dry-minutes-descriptive-post-hoc).</sub>

Trading firms beam price signals between Chicago and New Jersey over chains of microwave
towers, because signals travel faster through air than through glass fiber: about 4 milliseconds
(thousandths of a second) against about 6.5 by fiber cable. Heavy rain weakens microwave
signals, and in 2011–12 heavy rain on this route measurably changed how the market traded.
So when big storms sat on the route in summer 2025, did the fastest connection slow down?
I found no detectable slowdown: the fastest reactions kept arriving just under 4 ms, rain
or shine. The likely reason is that many competing tower networks cross the route (at
least nine in a 2020 count), and a storm covers only a small piece of a 1,181 km path.

**In numbers**

- **4 vs 6.5 ms:** microwave vs fiber, Chicago to New Jersey.
- **445 storm minutes on 3 storm days,** chosen by a radar rule, each compared with the same
  minutes on a matched dry day.
- **Rules fixed before any data was bought:** pass/fail thresholds were frozen in git
  first; the market data cost $15.09.
- **How big a slowdown could hide?** Under a simple model in which some of the market's fast
  reactions are delayed to fiber speed, the cleanest measure rules out more than about 4% of
  them being delayed (25% on the noisier measure chosen in advance).
  [Details](#sensitivity-how-big-a-fiber-shift-could-i-have-missed-post-hoc).

**Read on:** [the detailed summary](#the-detailed-write-up) ·
[how I tested it](#how-i-tested-it) · [results](#results) ·
[how big a slowdown I could have missed](#sensitivity-how-big-a-fiber-shift-could-i-have-missed-post-hoc) ·
[why no effect is the expected answer](#why-the-null-is-the-expected-answer) ·
[reproduce it](#reproduce)

---

## The detailed write-up

I tested whether heavy rain along the 1,181 km microwave path from CME's data centre in
Aurora, Illinois to Nasdaq's in Carteret, New Jersey slows high-frequency **ES→SPY
lead-lag**: how quickly SPY (the S&P 500 exchange-traded fund, quoted at Nasdaq) responds to
moves in ES (the S&P 500 E-mini future, traded at CME). The mechanism would be rain knocking
out microwave hops and pushing traffic onto slower fiber. I found no detectable effect. The
verdict, computed by code from thresholds I froze and tagged in git before buying any
market data, is **null** (pre-registered rule: inconclusive, which is scored as null). The
takeaway: the speed-of-light microwave edge at about 3.95 ms survives corridor storms,
which is what you would expect if many redundant wireless routes cross the corridor.

Total market-data cost: $15.09 (36 Databento requests, 12 trading days).

## Why it might have worked

- **Two roads.** Light in air covers the 1,181 km great circle in about 3.94 ms. Microwave
  tower chains get to about 3.96 ms ([Bhattacherjee et al., IMC 2020](https://bdebopam.github.io/papers/imc2020-hft.pdf));
  the best fiber takes about 6.5 ms ([Laughlin, Aguirre and Grundfest](https://arxiv.org/pdf/1302.5966)).
- **Rain fade.** Microwave links lose signal in heavy rain, more at higher frequencies.
  At 50 mm/h, ITU-R P.838-3 gives roughly 2.1 dB/km at 11 GHz against 0.36 dB/km at
  6 GHz. IMC 2020 documents at least one fast network running mainly at 11 GHz with
  48.5 km median hops.
- **A precedent.** [Shkilko and Sokolov (Journal of Finance, 2020)](https://econpapers.repec.org/RePEc:bla:jfinan:v:75:y:2020:i:6:p:2899-2927)
  found that in heavy corridor rain during 2011–2012, price impact and effective spreads
  fell about 7% and volatility about 6%. The effect was gone by 2013–2014. Nobody had measured latency in rain directly.

The hypothesis: in rain minutes, some ES→SPY responses should move from the ~4 ms
microwave mode to a ~6.5 ms fiber mode. The original plan is in [`docs/prd/`](docs/prd/).

## How I tested it

**Data.**
- CME Globex MDP3 (ES and NQ front month) and Nasdaq TotalView-ITCH (SPY), MBP-1, from
  Databento. Exchange timestamps (`ts_event`, nanoseconds) on both sides, never receive
  times.
- NOAA MRMS radar precipitation rate, every 2 minutes, sampled at 1 km steps along the
  great circle Aurora→Carteret with a ±10 km buffer. A minute is a **rain minute** when more
  than 10 km of the path has rain above 50 mm/h (`L50` > 10 km). Labels come from radar and
  geometry only, before any market data for that minute is looked at.

**Measurement.** For each trading minute I build a signed trigger→response histogram:
triggers are ES events that move the trade price or top-of-book mid (signed up/down),
responses are SPY quote changes and aggressive trades at Nasdaq, each weighted by trigger
sign × response sign, on 50 µs bins from −5 to +15 ms. Outcomes:

- `slow_share` (primary): response mass in the fiber window 5.5–9.0 ms ÷ mass in 3.8–9.0 ms,
  after subtracting a baseline level.
- `t50` (secondary): the lag by which half of the 0–15 ms response has arrived.

**Pre-registration.** [`PRECOMMIT.md`](PRECOMMIT.md) fixes the outcomes, windows, storm-day
rule, statistics, seeds and verdict thresholds. It was committed and tagged `precommit-v1`
at 11:34 UTC; the first market-data purchase in [`manifests/spend_ledger.csv`](manifests/spend_ledger.csv)
is at 12:46 UTC the same day. One amendment (spend ceiling $25 → $50) and one
pre-unblinding note were added before any storm-day data was bought; neither changed a
definition or threshold.

**Gate 0.** Before buying storm days, a single clear day must show a sharp ES→SPY mode
between 3.9 and 4.6 ms, or the project stops.

**Kill test.**
- Storm days chosen by a fixed radar rule, never from news: a scan of summer 2025 (63
  sessions) ranked days by minutes with `L50` > 10 km in trading hours. Top 3:
  2025-06-30, 2025-07-25, 2025-06-26.
- Each matched to a dry day on the same weekday in the same month with similar VIX.
- Effect = mean over rain minutes − mean over the same minutes of day on the matched dry
  day, pooled over the three pairs.
- Significance: circular-shift permutation test (5,000 rotations of the rain labels within
  each day). Interval: 95% moving-block bootstrap (15-minute blocks, 2,000 resamples).
- Control: the same test on ES→NQ, both inside Aurora.

## Results

### Gate 0: the measurement works

![Gate 0 histogram, 2025-06-02](results/figures/gate0_2025-06-02.png)

On the clear day 2025-06-02 (372 minutes, 249,533 triggers) the response rises sharply
just below 4 ms. The fast mode is bimodal: aggressive-trade responses peak at 3.975 ms and
quote responses at 4.225 ms, which is where the reported mode lands (FWHM 0.509 ms, peak
28.5 baseline SDs). The reverse SPY→ES mode mirrors it at −3.975 ms. On the other five
dates logged, both modes sit at ±3.975 ms. Gate 0 **passed**
([`results/gate0_2025-06-02.json`](results/gate0_2025-06-02.json)). The fiber window
5.5–9.0 ms is nearly empty on the clear day.

### The response curve in rain and dry minutes (descriptive, post hoc)

The chart at the top pools the kill test's own sample: the 445 rain minutes (`L50` > 10 km,
minutes excluded on either day of a pair dropped) on the three storm days, and the same
clock minutes on each matched dry day. For each side the raw signed ES→SPY counts are summed
over minutes, the mean level of the clean baseline window (−3.4 to −0.6 ms) is subtracted,
and the curve is divided by its mass in 3.8–9.0 ms, so the shaded area is the pooled
`slow_share` on the clean baseline. It is generated by `make figures`
([`pipeline/analysis/figures_public.py`](pipeline/analysis/figures_public.py); numbers in
[`results/figures/hero_rain_vs_dry.json`](results/figures/hero_rain_vs_dry.json)).

- Both curves have their leading peak in the 3.95–4.00 ms bin. The dry curve's highest bin
  is the 4.20 ms quote-response peak, which dominates on busy days; storm minutes were
  quieter.
- Pooled slow-window share: 12.5% in rain minutes vs 9.7% in matched dry minutes. The excess
  is spread thinly from about 6 to 12 ms (0.3 pp in 5.5–6 ms, 0.3 pp in 6–7 ms, 1.2 pp in
  7–8 ms, 0.9 pp in 8–9 ms), not a peak near 6.5 ms. Storm-day minutes *without* rain also
  show a heavier pooled tail than their dry twins (8.4% vs 7.2%, 671 minutes), so part of the gap is likely the storm day itself (for example, its lower activity) rather than rain on the path.
- The pooled share weights minutes by response mass and is not the pre-registered
  estimator, which averages per-minute differences: +1.3 pp, 95% interval [−1.0, +3.4],
  p = 0.53 (table below).

### Kill test: null

Rain minutes minus matched dry minutes, ES→SPY, top 3 storm days
([`results/killtest_report.md`](results/killtest_report.md)):

| Outcome | Effect | 95% interval | Permutation p | Pre-set Go bar |
|---|---|---|---|---|
| `slow_share`, primary baseline (−5 to 0 ms) | +10.5 pp | [+1.8, +24.5] | 0.176 | ≥ +10 pp, p < 0.01, control ratio < 0.25 |
| `slow_share`, alternative baseline (−3.4 to −0.6 ms), pre-registered secondary | +1.3 pp | [−1.0, +3.4] | 0.534 | (reported, not used for the verdict) |
| `t50` | +0.126 ms | [+0.085, +0.181] | 0.024 | ≥ +0.3 ms, p < 0.01, control ratio < 0.25 |

- **Go** failed: neither outcome reached p < 0.01, `t50` was under half the 0.3 ms bar, and
  the control-ratio condition failed for both.
- **Weak go** (storm-onset and top-dose subsets) failed on every condition.
- **No-go** also failed: it required |`slow_share`| < 3 pp and |`t50`| < 0.1 ms.
- No rule held, so the pre-registered verdict is **inconclusive, scored as null**.

The primary `slow_share` crossing 10 pp in magnitude is not a signal: its baseline window
contains the reverse SPY→ES mode (see below), one storm/dry pair contributes +29 pp while
another is −0.3 pp, and on the clean baseline the effect is +1.3 pp.

## Sensitivity: how big a fiber shift could I have missed? (post hoc)

This section was written after the verdict and changes nothing pre-registered
([`results/injection_report.md`](results/injection_report.md)).

I injected a synthetic fallback into the real data: in each rain minute of the storm days, a fraction
*f* of the signed responses in the 3.8–5.5 ms window is moved 2.5 ms later, into the fiber
window, with binomial rerouting noise. I then ran the pre-registered estimator and
permutation test on 1,000 placebo labellings per *f* (rotations of each day's real rain
labels). At *f* = 0 the recomputation matches the pipeline's outputs exactly and the
false-positive rate on the top 3 storm days is 4.4–5.0% at p < 0.05.

![Power to detect an injected fiber shift](results/figures/injection_power.png)

Top 3 storm days:

| Outcome | 80% power at p < 0.05 | Smallest *f* the observed interval excludes |
|---|---|---|
| `slow_share`, alternative (clean) baseline | *f* = 4.5% | *f* > 3.8% |
| `slow_share`, primary (pre-registered) baseline | *f* = 15.3% | *f* > 25.0% |
| `t50` | *f* = 8.7% | *f* > 14.4% |

With all six storm/dry pairs the clean-baseline figures are 3.3% (80% power) and 4.7%
(excluded).

What this does and does not bound. *f* is a share of the **delayed market response
mass**: the share of SPY's reaction to ES that arrives 2.5 ms late. It is **not** a bound on
how much traffic went over fiber. If one firm loses its microwave link and reroutes, other
firms on surviving microwave routes still respond at about 4 ms, and the market response
does not move. The injection model is also one stylised fallback; a reroute onto a slightly
slower wireless route (microseconds, not milliseconds) is invisible to this design.

## Why the null is the expected answer

<p align="center">
  <img src="results/figures/route_schematic.svg" width="100%"
       alt="Schematic, not a map: five microwave routes and one fiber route between Chicago and New Jersey; a storm cell 10 to 30 km across, drawn to scale, covers a short stretch of one microwave route.">
</p>


- **Route redundancy.** IMC 2020 counted nine connected licensed microwave networks between
  CME and New Jersey in April 2020; by 2025 the reviewers' estimate is ten or more,
  tens of km apart. Storm cells are 10–30 km across on a 1,181 km path. Losing one route
  moves traders to another wireless route, not to fiber.
- **No fiber bump.** The 5.5–9 ms window holds no bump near 6.5 ms; its mass is
  the smooth tail of the 4.2 ms quote-response peak.
- **The microwave edge is intact.** Within the same storm day, the share of mass at the
  3.93–3.98 ms edge is the same in rain and no-rain minutes (for example 0.145 vs 0.139).
- **Design flaws I found, recorded before unblinding or in review.**
  - The primary baseline window (−5 to 0 ms) contains the reverse SPY→ES mode at −3.975 ms:
    on the clear day its level is about 398 counts per bin against about 6 on the
    alternative window. I logged this in a pre-unblinding note after Gate 0.
  - ES→NQ is not a latency control. Its `t50` (0.03–0.27 ms) measures co-movement inside
    CME's matching engine, and its `slow_share` had 1 usable minute out of 444, so the
    control ratio carries no information.
- **The `t50` shift is mostly activity.** On dry days `t50` falls from 4.51 to 4.34 ms
  across trigger-count quintiles, and rain minutes had 0.51–0.75× the triggers of their
  matched dry minutes. Storm-day minutes *without* rain show a similar raw shift
  (+0.08 ms against +0.05 to +0.18 ms for rain minutes).
- **The residual I did not chase.** After adjusting for activity, an exploratory residual
  of about +0.06–0.09 ms remains, positive on 6 of 6 pairs. I did not run the confirmatory
  test (10 new pairs from summer 2024, about $26): the outcome was chosen after seeing the
  data, it is about a fifth of the 0.3 ms bar, and fiber fallback large enough to produce it
  would need roughly 30 pp of mass in the fiber window, against an observed shift of
  1–2 pp. Even if real, it would be a change in the shape of the microwave mode, not
  fiber fallback.

Two independent reviews after unblinding, one on statistics and one on market
microstructure, recomputed the primary effects with separate code, found no bug that
changes the verdict, and recommended accepting the null
([`results/killtest_review.md`](results/killtest_review.md)).

## What I would do differently

1. **Test the physical prior first.** Count the independent microwave routes and their
   frequencies before buying data. Ten redundant paths make fiber fallback implausible.
2. **Put the outcome on the microwave edge.** Measure the 3.93–3.98 ms edge and the
   shape of the fast mode, where a partial outage would show, rather than mass at fiber lags.
3. **Use a clean baseline.** Choose a baseline window that cannot contain the reverse mode.
4. **Use a real path-latency control,** such as a pair that crosses a different corridor,
   instead of a same-building pair that measures matching-engine co-movement.

## Reproduce

Prerequisites:
- [uv](https://docs.astral.sh/uv/) (installs the locked Python environment).
- A Databento API key in the `DATABENTO_API_KEY` environment variable (or a local `.env`,
  which is gitignored). Never commit it. The full pull cost $15.09 at the time; every
  request is priced first and an on-disk ledger hard-caps cumulative spend at $50.
- Radar comes from the public, anonymous `s3://noaa-mrms-pds` bucket at no cost.

```sh
make setup          # uv sync --frozen
make check          # ruff, mypy (strict), pytest: what CI runs
make market-price   # dry run: resolves symbols and prices every request, buys nothing
make killtest       # buys market data (cost-guarded), radar, features, Gate 0, kill test
make injection      # post-hoc signal-injection sensitivity analysis
make figures        # the response-curve chart at the top of this README
```

Storm and dry dates are already in `config/project.yaml`, written by the radar scan
(`make storm-scan` reruns it). Every stage accepts `DATES="--date YYYY-MM-DD"`. Reports and
figures land in `results/`; raw and intermediate data go to `data/`, which is gitignored.

Raw market data is not redistributed (Databento licence). The repo contains only derived
reports, figures and manifests (job IDs, request costs, radar keys and hashes).

## Repo map

```text
PRECOMMIT.md     pre-registration: outcomes, thresholds, amendments, pre-unblinding note
config/          project.yaml (thresholds, dates, seeds), exclusion calendar
pipeline/        ingest, geometry, path rain, histograms, features
  analysis/      gate0, killtest, secondary analyses, injection
results/         reports, verdict.json, figures
manifests/       Databento and MRMS manifests, spend ledger
docs/prd/        original product requirements
tests/           pytest suite
```

**Process.** Pre-registration tagged `precommit-v1` before any market data was bought;
the analysed code tagged `pipeline-final`; work merged through pull requests, with CI
(ruff, mypy strict, about 370 tests) on each. The PRD also planned a public website and a 2011–2012
comparison; I dropped both after the null.

## Licence

The code, reports and figures in this repository are released under the [MIT licence](LICENSE).
Raw market data is not included and is not covered by this licence: it comes from
Databento under Databento's own terms and is not redistributed here.
