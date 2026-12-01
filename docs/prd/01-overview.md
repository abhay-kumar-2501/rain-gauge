# The Stock Market Is a Rain Gauge

2026-12-01 · @Abhay Kumar

## At a glance

This project tests whether the timestamps of stock trades, and nothing else, can reveal heavy rain between Chicago and New Jersey. It ships a website worth reading whichever way the test comes out.

- **Why it works:** traders race prices from Chicago to New Jersey over chains of microwave towers, because signals travel faster through air than through glass. Heavy rain knocks those links out, traffic falls back to slower fiber, and New Jersey reacts to Chicago a few thousandths of a second later.
- **What we build:** a website where you watch a real storm cross the corridor on radar, while a "market latency" needle built only from trade times swings at the same moment. Then you try guessing the weather from the market yourself.
- **What's at stake:** if the effect still shows up in today's data, the stock market works as a weather sensor nobody designed. If it doesn't, that's a story too: Wall Street has quietly made its networks storm-proof.

**What we don't know yet:** whether today's networks still slow down in rain. A day-1 test on three storm days decides which of three stories ships: strong, partial or null. Nothing in this doc promises the headline effect.

This tab is the overview. Site detail is in @Experience spec; pipeline, requirements and the 7-day plan are in @Build spec.

## How it works, in 30 seconds

A price change in Chicago can reach New Jersey two ways: fast by radio through the air, or slower by light through glass fiber.

<!-- embed: {'id': '.19261', 'h': 'c1d4ac64', 'caption': 'Chicago to New Jersey · microwave route, rain cell, fiber fallback', 'ref': 'node/9fd99b59-cff4'} -->

1. **The race.** Trading firms want Chicago's prices in New Jersey first. The straight-line distance is about 1,180 km, which light in air covers in just under 4 ms.
2. **The fast road.** Chains of microwave towers get within a hair of that limit: about 3.96 ms ([IMC 2020](https://bdebopam.github.io/papers/imc2020-hft.pdf)).
3. **The slow road.** The best fiber takes about 6.5 ms ([Laughlin et al.](https://arxiv.org/pdf/1302.5966)).
4. **The weak point.** Raindrops absorb microwaves. A violent enough downpour over one hop can drop that link.
5. **The trace.** Traffic on a broken network falls back to fiber and arrives about 2.5 ms later. That is the mark we look for in trade timestamps.

Whether today's networks still break in rain is the open question. Some now use lower radio bands that rain barely touches.

## Does the effect still exist? Prior evidence and the day-1 kill test

Nobody knows. The one published study found rain effects in 2011-2012 that vanished by 2013-2014, and nobody has measured latency in rain directly.

**What is established**

- [Shkilko and Sokolov (Journal of Finance, 2020)](https://econpapers.repec.org/RePEc:bla:jfinan:v:75:y:2020:i:6:p:2899-2927) studied January 2011 to December 2014 using rain at 83 NOAA stations along the corridor.
- In heavy rain during 2011-2012, price impact fell about 7%, effective spreads about 7% and volatility about 6%. Trade counts fell too.
- In 2013-2014 the effect disappeared. The authors attribute this to microwave data being sold to any subscriber from winter 2012-13.
- They measured trading costs, not latency. This project's latency measurement is new and untested.

**Why it may be gone today**

- Nine connected licensed microwave networks linked CME to New Jersey as of April 2020 ([IMC 2020](https://bdebopam.github.io/papers/imc2020-hft.pdf)). All nine must degrade for the fastest path to vanish.
- Some networks run mostly below 7 GHz, which is close to rain-proof. At 50 mm/h, 6 GHz loses about 0.36 dB/km against about 2.1 dB/km at 11 GHz (our arithmetic from [ITU-R P.838-3](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.838-3-200503-I!!MSW-E.docx)).
- We found no 2020-2026 reports of storms disrupting these links.

**Why it may still show**

- At least one fast network runs mainly at 11 GHz with 48.5 km median hops (IMC 2020). An 11 GHz hop should drop at roughly 50 mm/h over 15-20 km, assuming a 30-40 dB fade margin [VERIFY].
- The signal we look for is subtle: not the whole market slowing, but some responses moving from the ~4 ms microwave mode to the ~6.5 ms fiber mode.

**Three outcomes, three stories.** The site is designed to be compelling for each.

| Outcome | What the data shows | Story that ships | Odds (research agent's judgment, not a measurement) |
|---|---|---|---|
| Strong | Rain visibly shifts the Chicago→NJ response-time distribution today | "The stock market can tell you when it's raining in Ohio." | 15-25% |
| Partial | Only the most intense convective storms on 11 GHz hops show up | "The market notices only the worst storms." | 45-55% for a defensible signature in extreme windows |
| Null | No shift; we report an upper bound | "Wall Street storm-proofed its networks", plus a 2011-2012 demonstration: "the rain gauge that stopped working" | Remainder; a publishable story either way is about 85% |

**The day-1 kill test decides.** We compare the top 3 storm days from one summer (2023-2025) with 3 matched dry days, before building anything else.

<!-- embed: {'id': '.19965', 'rev': '11', 'h': 'c8349652', 'caption': 'kill-test decision flow · 1 gate, 3 verdicts, 3 stories', 'ref': 'node/d9e6532c-a810'} -->

Every path except a Gate 0 failure ends in a site that ships. The thresholds are fixed in git before any storm-day data is opened.

| Verdict | Threshold (rain minutes minus matched dry minutes) | Consequence |
|---|---|---|
| Gate 0 fail | Clear-day histogram shows no sharp mode at 3.9-4.6 ms | Project stops; the measurement itself does not work |
| Go | slow_share up ≥ 10 percentage points or t50 up ≥ 0.3 ms; same sign on ≥ 2 of 3 storm days; pooled p < 0.01; control effect < ¼ of main | Strong story; full inversion model |
| Weak go | Effect only at storm-onset windows or in the highest dose bin | Partial story; keep detection, drop the minute-level inversion claim |
| No-go | Change in t50 under 0.1 ms and slow_share change under 3 points, with a bootstrap interval excluding the go thresholds | Null story with upper bound, plus the 2011-2012 demonstration |

slow_share is the share of responses arriving in the fiber window (5.5-9 ms) rather than the microwave window. t50 is the time by which half the response has arrived. Storm days are picked from radar, never from news: the famous storms mostly hit outside trading hours.

## Data sources, access and cost

The whole project should cost under $100, probably nothing: market data fits inside Databento's $125 new-user credit and the weather data is free.

| Data | Source | What we use | Access | Cost |
|---|---|---|---|---|
| Chicago futures (ES, later NQ) | [Databento GLBX.MDP3](https://databento.com/docs/datasets/glbx-mdp3) | Top-of-book (MBP-1) events with nanosecond exchange timestamps; history from June 2010 | API key, pay per GB | Kill test (~12 days): a few dollars. ~60 days of ES + SPY: $20-$100 [VERIFY] |
| New Jersey stocks (SPY, later QQQ, IVV) | [Databento XNAS.ITCH](https://databento.com/catalog/us-equities) | Nasdaq top-of-book and trades, matching-engine timestamps | Same key | Included in the estimate above |
| Rain | [NOAA MRMS on AWS](https://registry.opendata.aws/noaa-mrms-pds/) | PrecipRate (mm/h, every 2 minutes) and PrecipFlag (convective, stratiform, snow, hail); archive from October 2020 | Anonymous S3, no account | Free |
| Tower routes | FCC licence filings, reconstructed with the [IMC 2020](https://bdebopam.github.io/papers/imc2020-hft.pdf) method | Tower positions, hop lengths, frequencies per network | Public | Free |
| 2011-2012 fallback weather | NOAA station precipitation as in the original paper, or NEXRAD archives [VERIFY] | Rain along the corridor before MRMS existed | Public | Free |

**Rules that bind the build**

- **Get the exact price before buying.** Call Databento's `metadata.get_cost` for every request ([metered pricing](https://databento.com/docs/api-historical/basics/metered-pricing)). The [free credit](https://databento.com/docs/faqs/usage-pricing-and-data-credits) expires after 6 months.
- **Publish aggregates only.** The site shows latency distributions and rain overlays, never prices or ticks. Databento says historical data needs no licence [unless redistributed](https://databento.com/blog/introduction-market-data-licensing); CME has a [derived-data licence](https://www.cmegroup.com/market-data/files/cme-derived-data-license-agreement.pdf) [VERIFY]. Get Databento's written confirmation before launch.
- **No named people, no firm attribution.** FCC filings list individual contacts and some private tower owners. We report licensees only in aggregate and never claim which trading firm uses which network.

**Backups if Databento falls through:** [WRDS through Penn State](https://guides.libraries.psu.edu/WRDS) (academic use only, no CME futures, TAQ subscription [VERIFY]) and [Massive flat files](https://massive.com/knowledge-base/article/which-timestamps-are-returned-for-polygons-stock-trades-and-nbbo-quotes) for stocks.

## Method: from trade timestamps to a rain detector

We time how long New Jersey takes to react to Chicago, minute by minute, and check whether that timing changes when radar shows heavy rain on the route.

1. **Find the triggers.** Each time the S&P 500 future (ES) changes price in Chicago, record the exchange timestamp and the direction, up or down.
2. **Find the responses.** Record every quote change and aggressive trade in the S&P 500 fund (SPY) on Nasdaq in New Jersey, with direction.
3. **Build the response histogram.** For each minute, count same-direction responses at each delay from −5 to +15 ms in 50 µs bins. A clear day should show a sharp spike near 4 ms.
4. **Reduce it to one number.** slow_share is the fraction of responses arriving in the fiber window (5.5-9 ms). It is the primary outcome, committed before we look at storm days.
5. **Label the weather independently.** From radar, compute rain rate along the corridor each minute and the signal loss each tower hop would suffer at 6, 11 and 18 GHz.
6. **Compare rain minutes with matched dry minutes.** Same minute of day, 5 dry days within 3 weeks, same volatility level.
7. **Try the inversion.** Train a model to say "storm on the path, yes or no" from market timing alone, with no weather inputs, and score it on storm days it never saw.

**Why a professional should believe it**

| Objection | Our answer |
|---|---|
| Exchange clocks differ | A constant offset cancels in rain-versus-dry. We track the clear-day peak daily to catch drift. |
| Storms coincide with volatile afternoons | Match on minute of day and volatility; drop data-release windows and FOMC days. |
| Volatility changes the response, not rain | Subtract a zero-distance control: ES→NQ inside one Chicago building, where rain cannot matter. |
| You picked the storms that worked | Storms are chosen from radar by a fixed rule. Misses and dry days are shown. |
| It is a coincidence | Placebos: rain 150-400 km off the route, the day before and after, storms after the close. Dose-response against computed signal loss. |
| Traders left; nothing slowed | Report absolute fast and slow response counts, not only the ratio. |

The idea has a precedent: [Messer et al. (Science, 2006)](https://www.tau.ac.il/~pinhas/papers/2006/Messer_et_al_SCIENCE_2006.pdf) measured rainfall from the fading of commercial phone-network microwave links. Full estimator, statistics and model specs are in @Build spec.

## The website experience

The site is one scrolling story that makes its case without a single click, then rewards anyone who starts to play.

**Three readers, one page**

| Reader | Arrives | Wants | What wins them |
|---|---|---|---|
| Layperson | From social, on a phone | To get it in 3 seconds | A storm crossing a line of towers while a big number changes |
| Professional (quant, HFT engineer) | On desktop, hunting the flaw | Controls, placebos, sample sizes | The misses shown beside the hits; every number with its interval |
| Builder (AI-startup engineer) | On desktop | Method and code | One command from raw data to figures; the model's score against baselines |

**The five design rules**

1. **Scrolling alone must land the argument.** The New York Times found only about 15% of readers touched interactives ([Reuters Institute](https://reutersinstitute.politics.ox.ac.uk/visual-storytelling-mobile-phone-news-audiences)). Sections 1-5 need no clicks.
2. **The payoff sits just below the fold.** Attention peaks around 1,200 px down the page ([Chartbeat](https://chartbeat.com/resources/research/scroll-behavior-across-the-web/)). The real storm replay is within two screens of the top.
3. **Concrete first, abstract later.** Open with a question, show one storm, then the statistics, and end with a sandbox ([Nicky Case](https://blog.ncase.me/how-i-make-an-explorable-explanation/)).
4. **Predict, then reveal.** Readers guess before they see the answer, which improves recall ([Distill](https://distill.pub/2020/communicating-with-interactive-articles/)).
5. **Show the doubt.** Every headline number carries a "How sure are we?" badge with its interval and sample size.

**The story in ten sections:** hook, why air beats glass, the corridor, what rain does, watch a storm, how sure are we, you be the gauge, what it means, methods, caveats.

**What people play with**

- **Storm scrubber.** Drag through a real storm: radar on the map above, the market's timing trace below, one shared cursor.
- **Pick a storm.** A gallery of 8-12 days, including at least two where nothing happened and one dry day.
- **The race.** Two pulses leave Chicago, one through air and one through glass, slowed about a billion-fold. Add rain and watch.
- **You be the gauge.** Eight rounds: look at the market trace, guess whether it was raining, then compare your score with the model's and with chance.
- **Plain / Quant switch.** One toggle opens the professional detail in place, without reordering the story.

**Each outcome has its own headline.** Strong: "The stock market can tell you when it's raining in Ohio." Partial: "The stock market only notices the worst storms." Null: "Wall Street used to slow down when it rained in Ohio. Then it fixed that." The partial wording is a design proposal [TEST].

We found nothing like it: current explainers offer maps without narrative or prose without data, and none pairs radar with a latency signal from trade times. Full specification is in @Experience spec.

## Requirements, architecture and build plan

The build is an offline Python pipeline that turns raw ticks and radar into small static files, and a static website that only reads those files.

**What must be true at launch**

1. The site's headline, hero and copy match the kill-test verdict: strong, partial or null.
2. A reader who only scrolls sees a real storm replay and the result within two screens.
3. Every published number shows an interval and a sample size, and links to its method.
4. Storms where nothing happened and a dry control day appear in the gallery.
5. One command rebuilds every figure from raw data; thresholds were committed to git before unblinding.
6. The site ships no prices or ticks, names no individuals, and attributes no network to any trading firm.
7. Pages load in 2.5 s or less on a mid-range phone and meet WCAG 2.2 AA.

**Architecture**

| Layer | Runs | Technology | Output |
|---|---|---|---|
| Pipeline | Once, on Abhay's MacBook | Python, polars, numba | Per-day event files, per-minute histograms, path-sampled rain (Parquet) |
| Analysis | Once, after the pipeline | Python | Effect estimates, placebos, model scores |
| Site artifacts | Once, after analysis | Python export | Per-storm JSON, radar frames, route GeoJSON, share images |
| Website | In the reader's browser | SvelteKit prerendered, D3 scales, canvas, MapLibre GL | Static files on a CDN; no backend |

**Seven days, five parallel lanes, one gate**

| Day | What happens | Gate |
|---|---|---|
| 1 | Kill test: pull 6 days of data, pass Gate 0, compute the verdict. Site scaffold and corridor map start in parallel. | Go / weak go / no-go, decided by Abhay from the pre-committed thresholds |
| 2-3 | Full data pull and pipeline (or the 2011-2012 pull under no-go). Weather labels. Hero, race and rain-slider sections built on schematic data. |  |
| 4 | Statistics, placebos and, under go or weak go, the inversion model. Storm scrubber wired to real artifacts. | Analysis frozen |
| 5 | Gallery, game, quant panel, methods. Copy finalised for the shipped outcome. |  |
| 6 | Accessibility, performance, share images, embeds. Reader tests with 5 lay readers. |  |
| 7 | Hostile review by a "quant sceptic" subagent, fixes, licensing confirmation, launch. | Release criteria met |

Site sections that do not depend on the result (air versus glass, the corridor, what rain does) are built from day 1, so no verdict wastes work. Numbered requirements with acceptance tests, the lane-by-lane plan and release criteria are in @Build spec.

## Success metrics, risks and open questions

Success means an honest result a professional cannot easily break, on a page a stranger reads past the halfway mark.

**Metrics**

| Goal | Measure | Target |
|---|---|---|
| The science holds up | Pre-committed primary outcome reported with interval, placebos and control, whatever the verdict | 100% of headline numbers |
| The detector beats the obvious | Lift in PR-AUC over a volatility-and-volume-only baseline, on held-out storm days (go and weak go only) | Reported honestly; no target set in advance |
| Laypeople get it | 5 lay readers each state the idea in one sentence after 10 seconds on the hero | 4 of 5 [TEST] |
| People read on | Share of visitors reaching section 5 (the storm replay) | 50% [TEST] |
| People play | Share who scrub a storm; share who finish the game | 20%; 10% [TEST] |
| People stay | Median engaged time | Over 90 s [TEST] |
| It is fast | LCP, INP, CLS at the 75th percentile on a mid-range Android phone on 4G | ≤ 2.5 s, ≤ 200 ms, ≤ 0.1 ([web.dev](https://web.dev/articles/defining-core-web-vitals-thresholds)) |
| Anyone can rerun it | Fresh clone to all figures | One command |

**Risks**

| Risk | Mitigation |
|---|---|
| The effect is small or absent | Three pre-designed stories; the null ships with an upper bound and the 2011-2012 demonstration |
| Gate 0 fails: no sharp 4 ms mode in the data | Stop on day 1 at a cost of a few dollars; report what was learned |
| A professional finds an error | Zero-distance control, placebos, misses shown, code public, hostile review before launch |
| Accusation of cherry-picking | Storms chosen from radar by a fixed rule; thresholds committed to git before unblinding |
| Readers leave before the payoff | Storm replay within two screens; static first frame; a visual every two scrolls |
| Nobody interacts | The argument lands by scrolling alone |
| "Milliseconds" means nothing to people | The race, slowed a billion-fold, makes the gap visible |
| The hero looks like a TV weather map | Dark map, single blue rain ramp, bright tower line, amber market readout |
| Too heavy on phones | ≤ 150 KB compressed JavaScript at first load; map and quant panel lazy-loaded |
| Read as trading advice | "What this cannot say" list: not a forecast, not a trading signal |
| Data licensing | Derived aggregates only; Databento's written confirmation before launch |
| Privacy | No named individuals from FCC filings; licensees in aggregate only |
| 2011-2012 fallback data is harder to get | Weather source and 2011-2012 Nasdaq coverage checked on day 1, in parallel with the kill test [VERIFY] |

**Open questions for Abhay**

1. Approve the kill-test thresholds as written, before any storm-day data is opened.
2. Budget ceiling for Databento beyond the $125 credit?
3. Launch headline: A ("…raining in Ohio") or C ("…runs [X] milliseconds late") under a strong result? [TEST] with 5 lay readers.
4. Dark theme by default? [TEST]
5. Domain name and host.
6. Is the game in scope under a null result? The spec proposes the 2011-2012 data for it.
7. Ask Prof. Posey or another faculty member for a pre-launch read?

The full list of decisions is in @Build spec.

## Sources

These links were gathered by three research passes for this PRD. Claims marked [VERIFY] in the text still need a direct check before launch.

**Prior evidence and the networks**

- Shkilko and Sokolov, "Every Cloud Has a Silver Lining", Journal of Finance 75(6), 2020: [journal record](https://econpapers.repec.org/RePEc:bla:jfinan:v:75:y:2020:i:6:p:2899-2927), [NBER draft](https://conference.nber.org/conf_papers/f90113/f90113.pdf), [Bank of Canada slides](https://www.bankofcanada.ca/wp-content/uploads/2017/07/every-cloud-silver-lining.pdf)
- Bhattacherjee et al., IMC 2020, HFT microwave networks reconstructed from FCC filings: [paper](https://bdebopam.github.io/papers/imc2020-hft.pdf)
- Laughlin, Aguirre and Grundfest, Chicago-New Jersey latency 2010-2012: [arXiv](https://arxiv.org/pdf/1302.5966)
- Budish, Cramton and Shim, ES-SPY correlation at millisecond scale: [NBER conference paper](https://conference.nber.org/conf_papers/f69665.pdf)
- Aquilina, Budish and O'Neill, latency races (QJE 2022): [NBER working paper](https://www.nber.org/papers/w29011)
- Quincy Data latency figures, 2016: [WatersTechnology](https://waterstechnology.com/technology/2458066/quincy-latency-reductions-nearing-perfection-on-aurora-nj-data-network)
- Hollow-core fiber in the New Jersey metro, November 2026: [announcement](https://www.webull.com/news/15854067056862208)

**Physics and measurement**

- ITU-R P.838-3, rain attenuation model: [recommendation](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.838-3-200503-I!!MSW-E.docx); ITU-R P.530-18: [recommendation](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.530-18-202109-I!!PDF-E.pdf)
- Messer, Zinevich and Alpert, rainfall from commercial microwave links (Science, 2006): [paper](https://www.tau.ac.il/~pinhas/papers/2006/Messer_et_al_SCIENCE_2006.pdf)
- Dobrev and Schaumburg, cross-market activity measure: [paper](https://www.atlantafed.org/-/media/documents/news/conferences/2018/1018-financial-stability-implications-of-new-technology/papers/dobrev-schaumburg_high-frequency-cross-market-trading.pdf)
- Hoffmann, Rosenbaum and Yoshida, lead-lag estimation: [arXiv](https://arxiv.org/pdf/1303.4871); Huth and Abergel, high-frequency lead-lag: [arXiv](https://www.arxiv.org/pdf/1111.7103)

**Data and licensing**

- Databento: [CME dataset](https://databento.com/docs/datasets/glbx-mdp3), [CME venue notes](https://databento.com/docs/venues-and-datasets/glbx-mdp3), [Nasdaq venue notes](https://databento.com/docs/venues-and-datasets/xnas-itch), [US equities catalog](https://databento.com/catalog/us-equities), [timestamping guide](https://databento.com/docs/architecture/timestamping-guide), [pricing and credits](https://databento.com/docs/faqs/usage-pricing-and-data-credits), [metered pricing](https://databento.com/docs/api-historical/basics/metered-pricing), [licensing introduction](https://databento.com/blog/introduction-market-data-licensing)
- CME: [derived-data licence agreement](https://www.cmegroup.com/market-data/files/cme-derived-data-license-agreement.pdf)
- NOAA MRMS: [product tables](https://nssl.noaa.gov/projects/mrms/operational/tables.php), [AWS open data](https://registry.opendata.aws/noaa-mrms-pds/), [Iowa Environmental Mesonet archive](https://mesonet.agron.iastate.edu/archive/mrms.php)
- Alternatives: [WRDS at Penn State](https://guides.libraries.psu.edu/WRDS), [Massive timestamps](https://massive.com/knowledge-base/article/which-timestamps-are-returned-for-polygons-stock-trades-and-nbbo-quotes)
- Storm records used to rule days in or out: [15 July 2024 Chicago derecho](https://www.weather.gov/lot/2024_07_15_Derecho), [29 June 2023 Indiana derecho](https://www.weather.gov/ind/june292023derecho), [14 July 2025 New Jersey flood](https://www.weather.gov/media/marfc/Flood_Event_List/Flood_Events_2025/07_14_2025FloodSummary.pdf), [29 September 2023 New York flood](https://weather.com/safety/floods/news/2023-09-29-new-york-city-flood-how-it-happened)

**Website design**

- Reader behaviour: [Reuters Institute on mobile visual stories](https://reutersinstitute.politics.ox.ac.uk/visual-storytelling-mobile-phone-news-audiences), [Chartbeat scroll research](https://chartbeat.com/resources/research/scroll-behavior-across-the-web/), [NN/g on headings](https://www.nngroup.com/articles/headings-pickup-lines/)
- Explorable explanations: [Bret Victor](https://worrydream.com/ExplorableExplanations/), [Nicky Case](https://blog.ncase.me/how-i-make-an-explorable-explanation/), [Distill](https://distill.pub/2020/communicating-with-interactive-articles/), [The Pudding on mobile scrollytelling](https://pudding.cool/process/responsive-scrollytelling/)
- Accessibility and performance: [Smashing Magazine on chart accessibility](https://www.smashingmagazine.com/2024/02/accessibility-standards-empower-better-chart-visual-design), [GOV.UK on text descriptions](https://accessibility.blog.gov.uk/2023/04/13/text-descriptions-for-data-visualisations/), [Core Web Vitals thresholds](https://web.dev/articles/defining-core-web-vitals-thresholds), [data sonification guide](https://data.europa.eu/apps/data-visualisation-guide/data-sonification)
- Existing explainers: [hobbyist HFT routes page](https://jthorvaldur.github.io/hft/routes.html), [Bloomberg on the Aurora towers](https://www.bloombergquint.com/bq-blue-exclusive/the-gazillion-dollar-standoff-over-two-high-frequency-trading-towers)
