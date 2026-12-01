# Rain Gauge

Stopped. The pre-registered kill test came back null, so I didn't build the site.

## The idea

High-frequency trading firms send signals from Chicago (CME Aurora, where the E-mini S&P 500 futures, ES, trade) to New Jersey (Nasdaq Carteret, where the SPY ETF trades) over microwave links, which take about 3.96 ms, rather than fiber, which takes about 6.5 ms. Microwave fades in heavy rain. I asked whether storms along the 1,181 km path visibly slow the ES to SPY lead-lag relationship. I used Databento tick data and NOAA MRMS radar to look. If it worked, the plan was an interactive site showing the effect.

## What I built

All of this has been removed from `main`. It is preserved at the tag `pipeline-final` (see below).

- A Python pipeline:
  - Databento ingest with a cost guard and a spend ledger.
  - Signed trigger-to-response histograms at 50 microsecond resolution.
  - MRMS path-rain and attenuation estimates along the route.
  - Per-minute features built from the above.
- A pre-registration, with thresholds frozen in a git tag (`precommit-v1`) before any market data was bought.
- A Gate 0 sanity check on a clear-weather day.
- A kill test: matched storm and dry days, a circular-shift permutation test, a block bootstrap, and an ES to NQ control.
- CI with lint, strict mypy and 361 tests.

## What happened

Gate 0 passed. The clear-day histogram (2025-06-02) had a forward mode at 4.225 ms, inside the pre-set 3.9 to 4.6 ms window, and a mirrored reverse mode at -3.975 ms. On the other five days in the sample the forward mode sat at 3.975 ms, close to the straight-line speed-of-light limit of about 3.95 ms. Several of the informational sanity checks did not meet their expected values (peak width, leading-edge rise, clock offset), so it was a pass on the pre-registered criterion rather than a clean bill of health.

The kill test compared rain minutes on three storm days (2025-06-30, 2025-07-25, 2025-06-26) with matched dry days. The verdict was null (inconclusive): no go, weak-go or no-go rule held, and the pre-registration says to treat that as the weaker verdict.

| Outcome (ES to SPY) | Effect | p | Pre-set bar |
|---|---|---|---|
| slow_share, primary baseline | +10.5 pp | 0.18 | +10 pp and p < 0.01 |
| slow_share, alternative baseline | +1.3 pp | 0.53 | n/a (secondary) |
| t50 (median lag) | +0.126 ms | 0.024 | +0.3 ms and p < 0.01 |

The slow_share effect collapses once the baseline window is changed. The t50 shift is statistically visible but well below the 0.3 ms bar, and it is largely explained by market activity: storm-day minutes without rain shifted about as much (+0.08 ms, against +0.05 to +0.18 ms for rain minutes).

## Why I stopped

- The 3.95 ms microwave edge survives corridor rain. The share of mass at the edge is the same in rain and no-rain minutes of the same storm day (for example 0.145 vs 0.139). This is consistent with roughly ten or more redundant wireless routes on the corridor: rain on one path moves traders to another wireless path a few microseconds slower, not to fiber.
- The 5.5 to 9 ms "slow" window has no bump near the ~6.5 ms fiber latency. Its mass is the tail of a second fast peak at 4.2 to 4.3 ms, so the primary outcome had no signal to catch.
- The primary baseline window (-5 to 0 ms) overlapped the reverse SPY to ES peak.
- ES to NQ turned out not to be a valid latency control. Its t50 measures co-movement inside CME's matching engine, and its slow_share had one usable minute out of 444.
- The only residual is about 0.06 to 0.09 ms after adjusting for activity. That is about a fifth of the pre-set bar, and I found it after looking at the data. Testing it would be fishing, and even a positive result would reflect a change in the shape of the fast microwave mode, not fiber fallback.

Two independent reviews, one on statistics and one on market microstructure, agreed with accepting the null and stopping. A confirmatory run on ten new storm and dry pairs from summer 2024 was costed at about $26 and declined.

## What I'd do differently

- Test the physical prior (route redundancy) before building anything.
- Choose the outcome on the microwave edge itself rather than on a fiber-fallback window.
- Pick a baseline window that is clear of the reverse peak.
- Use a control that actually measures path latency.

## Cost

About $15 of market data (the spend ledger sums to $15.09).

## Where things are

The full code, the pre-registration, the kill-test report and the independent review are at the tag [`pipeline-final`](https://github.com/abhay-kumar-2501/rain-gauge/tree/pipeline-final). The most useful files there are `results/killtest_report.md` and `results/killtest_review.md`. The pre-registration is at the tag `precommit-v1`.

The repository is otherwise empty on purpose. There is no license file.
