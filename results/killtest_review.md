# Kill-test review

Two independent reviewers checked the kill test after it ran: one on statistics, one on market microstructure. Each had read-only access to the code, the data and the report. Their checks after unblinding are exploratory and don't change the pre-registered verdict.

## Implementation
- Both primary effects were recomputed from the P7 features with separate code and match the report: slow_share +10.511 pp (n = 444); t50 +0.1261 ms (n = 405).
- The permutation test (p = 0.026 on re-run vs 0.024 reported), the block bootstrap and the decision order follow PRECOMMIT.md.
- **No bug changes the verdict.** `null` (inconclusive) is computed correctly.

## Caveats on the design
1. **Primary baseline is contaminated.** The −5 to 0 ms window contains the reverse SPY→ES peak, as recorded in the pre-unblinding note. With the alternative baseline, slow_share is +1.3 pp (p = 0.53).
2. **ES→NQ is not a zero-distance latency control.** Its t50 (0.03–0.27 ms) measures co-movement inside CME's matching engine. Its slow_share has 1 usable minute out of 444, so control ratios for slow_share carry no information.
3. **No fiber signal in the slow window.** The 5.5–9 ms window holds no bump near the ~6.5 ms fiber latency. Its mass is the smooth tail of a second fast peak at 4.2–4.3 ms. That peak is present every day and dominant on busy days, which is why the Gate 0 mode reads 4.225 ms on 2025-06-02.

## Evidence
- **Activity drives t50.** On dry days t50 falls from 4.51 to 4.34 ms across trigger-count quintiles. Storm days, and rain minutes within them, were *quieter* than their matches: rain minutes had 0.51–0.75× the matched dry triggers.
- **Placebo.** Storm-day minutes *without* rain show a raw t50 shift similar to rain minutes: +0.08 ms vs +0.05 to +0.18 ms.
- **Activity-adjusted residual (exploratory).** About +0.06–0.09 ms within storm days, positive on 6/6 day pairs in the extended sample. Leaving out 2025-07-14 (a within-day difference of 0.35 ms) cuts it to +0.088 ms. That is about a fifth of the 0.3 ms Go bar.
  - It would mean about 30 pp of mass moving to fiber lags. The observed shift is 1–2 pp. So even if real, it reflects a change in the shape of the fast microwave mode, not fiber fallback.
- **Microwave edge intact.** The share of mass at the 3.93–3.98 ms speed-of-light edge is the same in rain and no-rain minutes of the same storm day: for example 0.145 vs 0.139 and 0.130 vs 0.134.
- **Physical prior.** By 2025 the Chicago–New Jersey corridor carries roughly ten or more independent wireless networks, tens of km apart, with large fade margins. Storm cells are 10–30 km across on a 1,181 km path. Losing one route moves traders to another wireless route, a few microseconds slower, not to fiber.

## Decision
Both reviewers recommended accepting the null and stopping, and so does the project lead's critique.

A confirmatory test of the ~0.06 ms residual was costed: 10 new storm/dry pairs from summer 2024, about $26. It was declined, for two reasons:
- even a positive result couldn't support the pre-registered hypothesis;
- it would test an outcome chosen after seeing the data.

The 3.95 ms microwave edge survives corridor rain, which is consistent with redundant routes. The apparent t50 shift is mostly market activity.
