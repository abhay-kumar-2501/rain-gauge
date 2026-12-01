# Experience spec

The site must make its argument by scrolling alone; every interaction is a bonus, never a requirement.

## Audiences and the 3-second test

The hero must pass one test: a stranger who sees it for 3 seconds can say what the page claims.

| Audience | Context | Question in their head | What they need by when | Failure looks like |
|---|---|---|---|---|
| Layperson | Phone, from a social link, no finance background | "What is this and why should I care?" | The idea in 3 s; a real storm within two screens | Bounce at the hero; "is this a weather site?" |
| Professional (quant, HFT engineer) | Desktop, sceptical | "Where is the flaw?" | Controls, placebos and sample sizes one click away, by section 6 | One unhedged claim or one wrong latency figure |
| Builder (AI-startup engineer) | Desktop | "How was it made and can I run it?" | Method, code link and model scores by section 9 | No repo, no baselines |

**The 3-second test protocol [TEST]**

1. Show 5 lay readers the hero on a phone for 3 seconds, then hide it.
2. Ask: "What is this page about?" Pass = the answer mentions both the stock market and rain or weather.
3. Show it for 10 more seconds. Ask: "How does it work?" Pass = the answer mentions a link or signal between two places that rain disrupts.
4. Ship when 4 of 5 pass both. Otherwise change the headline first, the hero visual second.

**Evidence the design leans on**

- Only about 15% of New York Times readers touched interactives, so the argument must land by scrolling ([Reuters Institute](https://reutersinstitute.politics.ox.ac.uk/visual-storytelling-mobile-phone-news-audiences)).
- Viewership peaks near 550 px and attention near 1,200 px down the page ([Chartbeat](https://chartbeat.com/resources/research/scroll-behavior-across-the-web/)). The payoff goes just below the fold.
- Headlines that work are specific, front-loaded and free of hype ([NN/g](https://www.nngroup.com/articles/headings-pickup-lines/)).
- Reactive documents let readers test the author's claims themselves ([Bret Victor](https://worrydream.com/ExplorableExplanations/)).

**The gap this fills.** HFTNetView has rigorous maps but no narrative, weather or market data. A [hobbyist routes page](https://jthorvaldur.github.io/hft/routes.html) has inconsistencies professionals pounce on. [Bloomberg's Aurora towers feature](https://www.bloombergquint.com/bq-blue-exclusive/the-gazillion-dollar-standoff-over-two-high-frequency-trading-towers) is prose only.

## Headline and hero, by outcome

The headline, subhead and hero readout are chosen by the kill-test verdict; no copy is written that the data cannot support.

**Kicker on every variant:** "The Stock Market Is a Rain Gauge" (the brand line, small, above the headline). Under partial it gains "(in the worst storms)"; under null it becomes "The Stock Market Was a Rain Gauge". Both are proposals [TEST].

| Outcome | Headline | Subhead | Hero readout |
|---|---|---|---|
| Strong, option A (recommended) | The stock market can tell you when it's raining in Ohio. | Traders beam prices from Chicago to New Jersey over a chain of radio towers. Heavy rain breaks the chain. We can see it happen using nothing but the timestamps of trades. | "New Jersey is [X] ms behind Chicago" |
| Strong, option C | When it storms in Pennsylvania, Wall Street runs [X] milliseconds late. | Same as A | Same as A |
| Partial | The stock market only notices the worst storms. | Traders beam prices from Chicago to New Jersey over radio towers. Ordinary rain does nothing. A violent enough storm leaves a mark we can find in the timestamps of trades. | "[X]% of the fastest messages arrived late" |
| Null | Wall Street used to slow down when it rained in Ohio. Then it fixed that. | In 2011, storms between Chicago and New Jersey showed up in the stock market. We went looking for them in today's trades. They are gone. Here is how we know. | Split readout: "2012: [X]% arrived late" beside "2024: no measurable change (under [Y] ms)" |

Test A against C with 5 lay readers [TEST]. Place names in headlines must match the hero storm's actual location.

**Hero composition (all outcomes)**

- Dark corridor map from Chicago to New Jersey. The tower chain is one thin bright line.
- A 12-second loop of one real storm: radar crosses the route, wet tower segments dim, the readout changes.
- The storm's date and time (ET) are always visible, with the label "real data".
- Scroll cue at the bottom and a "Pick another storm" link that jumps to the gallery.

**Hero states**

| State | Behaviour |
|---|---|
| First paint | Static poster frame at the storm's peak, with headline, readout and date. No JavaScript needed to read it. |
| Playing | Loop plays up to 3 times, then rests on the peak frame. |
| Offscreen | Paused. |
| Reduced motion | Never plays; poster frame plus a "Play storm" button. |
| Paused by the reader | A visible pause control stops it at any time. |
| Data failed to load | Poster stays; no error shown in the hero. |

**Null-outcome hero.** The loop plays a 2011-2012 storm where the readout moves, then a recent storm where it stays flat. The flat line is the story, so it must be visibly a measurement, with its interval drawn, not an empty chart.

## Narrative arc

Ten sections move from one concrete storm to the general claim, then hand the reader the controls. Sections 1-5 are scroll-driven and need no clicks.

| # | Section | The reader learns | Main visual | Interaction (optional) | Changes by outcome? |
|---|---|---|---|---|---|
| 1 | Hook | The claim, in one sentence | Hero storm loop | Pick another storm | Yes: headline, readout, storm |
| 2 | Why air beats glass | Light is about a third slower in glass than in air, so radio through air wins | The race: two lanes, two pulses | Replay; add rain | No |
| 3 | The corridor | About 25 towers, over 1,100 km, each in line of sight of the next | Corridor map with tower chain | Tap a tower: height, band, licensee type | No |
| 4 | What rain does | Heavy rain absorbs the radio signal; high bands suffer far more than low | One link with a rain-rate slider | 6 vs 11 GHz toggle; fiber fallback lights up | No |
| 5 | Watch a storm | What the market's timing did during one real storm | Radar map above, timing trace below, shared cursor | Storm scrubber | Yes: which storm, what the trace shows |
| 6 | How sure are we? | The result across every storm, with misses and a dry-day control | Small multiples of all storms | Open the quant panel | Yes: effect, partial effect or upper bound |
| 7 | You be the gauge | How hard, or easy, the detection is | 8-round guessing game | Guess, reveal, share score | Yes: see the game spec |
| 8 | What it means | Markets are physical; speed has measurable costs | Two or three annotated facts | None | Light: framing sentence |
| 9 | Methods | Exactly how it was done | Collapsible steps, data dictionary, code link | Expand; copy parameters | No |
| 10 | Caveats and FAQ | What this cannot say | Plain list | Expand answers | Light |

**Section rules**

- Each section opens with a one-sentence lead that states its point. A reader who reads only the ten leads gets the whole argument.
- Section 5 starts within about two screens of the top on a phone [TEST].
- A visual appears at least every two scrolls.
- Section 8 cites the trading-cost results of [Shkilko and Sokolov](https://econpapers.repec.org/RePEc:bla:jfinan:v:75:y:2020:i:6:p:2899-2927) and the microsecond races of [Aquilina, Budish and O'Neill](https://www.nber.org/papers/w29011): races last 5-10 µs and make up about 20% of volume.
- Section 4 uses the attenuation table below, labelled "illustration from a standard model".

**Rain loss by radio band (dB per km)**

| Rain rate | 6 GHz | 11 GHz | 18 GHz | 23 GHz | 80 GHz |
|---|---|---|---|---|---|
| 10 mm/h (moderate) | 0.03 | 0.29 | 0.85 | 1.35 | 6.0 |
| 25 mm/h (heavy) | 0.12 | 0.88 | 2.3 | 3.4 | 11.6 |
| 50 mm/h (violent) | 0.36 | 2.1 | 4.9 | 7.0 | 18.9 |

Horizontal polarisation, the research agent's arithmetic from [ITU-R P.838-3](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.838-3-200503-I!!MSW-E.docx); recompute in the pipeline before publishing [VERIFY]. The adjectives are ours.

**Under a null result,** sections 5-7 run on 2011-2012 storms first, then show recent storms beside them. If the 2011-2012 latency demonstration also shows nothing (it has never been measured), section 5 presents the paper's published cost results instead and says so.

## Signature interactions

Seven interactions carry the exploring; each works by keyboard, has a defined resting state and reads only precomputed files.

### I1. Storm scrubber (section 5)

- **Purpose:** let the reader see radar and market timing move together, or fail to.
- **Layout:** map on top, timing trace below, one shared time cursor. Trace shows slow_share (or t50) with its uncertainty band; rain on the path is drawn as a blue band under the same axis.
- **Inputs:** drag on the time axis; play/pause; speed 1x, 4x, 16x; left/right arrows step one frame; Home/End jump to start/end.
- **Default:** auto-plays the featured storm once when scrolled into view, then stops at the peak.
- **States:** loading (poster + skeleton trace), playing, paused, ended (shows "Try a dry day"), error (static image + text summary).
- **Mobile:** map sticks to the top 45% of the screen; thumb-scrub on the trace; annotations are fixed labels, never hover.
- **Annotations:** 2-4 fixed notes per storm, written by hand, such as "storm reaches the route" and "links at 11 GHz should fade here".
- **Outcome variants:** strong and partial show a recent storm; null shows a 2011-2012 storm with a "then vs now" switch.

### I2. Pick-a-storm gallery (sections 1, 5, 6)

- **Purpose:** prove the featured storm was not cherry-picked.
- **Content:** 8-12 cards. At least 2 are storms with no effect and 1 is a dry control day. Each card: date, where the storm crossed, peak rain rate, a sparkline of the trace, and a plain verdict ("clear shift", "nothing", "dry day").
- **Inputs:** tap or Enter selects; selection loads that storm in the scrubber and updates the URL.
- **Default:** featured storm selected. Card order is by date, not by effect size.
- **Mobile:** one horizontally scrolling row with scroll-snap.

### I3. The race (section 2)

- **Purpose:** make "milliseconds" visible.
- **Content:** two pulses leave Chicago together, one through air (about 4 ms), one through glass (about 6.5 ms), with time slowed about a billion-fold and a running ms counter. Labelled "illustration".
- **Inputs:** Replay; "Add rain" toggle, which fades the air pulse mid-route so the glass pulse arrives first.
- **Default:** plays once on scroll-in, rain off.
- **Mobile:** route runs top to bottom [TEST].

### I4. Rain slider and band toggle (section 4)

- **Purpose:** show why only heavy rain matters, and why the low band shrugs it off.
- **Inputs:** rain rate slider 0-100 mm/h; band toggle 6 / 11 GHz; hop length fixed at a labelled typical value.
- **Output:** signal bar that drains toward a marked fade margin; when it crosses, the microwave link breaks and the dashed fiber route lights up automatically.
- **Default:** 11 GHz, slider animates once from 0 to 50 mm/h on scroll-in, then rests.
- **Note:** fade margin is an assumption (30-40 dB [VERIFY]) and is labelled as one.

### I5. You be the gauge (section 7)

- **Purpose:** predict-then-reveal; the reader feels how detectable the signal is.
- **Flow:** 8 rounds. Each shows a 30-minute timing trace with no date. The reader answers "Storm on the route?" yes or no, then sees the radar for that window.
- **Result:** "You 6/8, our model [X]/8, chance 4/8", plus a share card.
- **Round set:** drawn from held-out days only, 4 storm and 4 dry, order shuffled per visit, fixed answer file.
- **States:** not started, in round, revealed, finished, replay.
- **Outcome variants:** partial uses only the extreme storms and says so. Null uses 2011-2012 windows, then one bonus round of recent data to show the signal is gone. If no era shows a signal, the game is cut.

### I6. Quant panel (section 6, and anywhere in Quant mode)

- **Purpose:** give a professional everything needed to attack the claim.
- **Views:** rain vs dry response-time distributions with intervals; effect by attenuation bucket (dose-response); response histogram for the selected storm; placebo results; zero-distance control; sample sizes.
- **Controls:** averaging window 1 / 5 / 30 s; rain threshold; year filter. Every combination is precomputed.
- **Default:** primary pre-committed specification, marked as such. Any other setting shows a "not the pre-registered spec" tag.
- **Mobile:** static images of the default view with a "view as table" link.

### I7. Sound (optional, section 5)

- **Purpose:** hear the delay. A click in the left ear for Chicago, the echo in the right for New Jersey; the gap widens when responses slow.
- **Default:** off. One labelled button turns it on; it stops with the scrubber.
- **Build last;** cut first if time runs short.

## Plain / Quant progressive disclosure

One page serves both readers: Plain is the default, and a header switch opens the professional detail in place.

| Element | Plain mode | Quant mode |
|---|---|---|
| Header switch | "Plain / Quant", Plain selected | Quant selected; state kept in `?mode=quant` and local storage |
| Section order | Fixed | Identical; nothing is reordered or hidden |
| "For quants" drawers | Collapsed, one line visible | Expanded inline under the paragraph they support |
| Numbers | Rounded, with the "How sure are we?" badge | Full precision, interval, n, estimator name |
| Terms (latency, fiber, attenuation, slow_share) | Dotted underline; tap or Enter opens a one-sentence definition | Same |
| Footnote markers | Link each lay claim to its method paragraph in section 9 | Same |
| Quant panel (I6) | Reached by a button in section 6 | Open by default in section 6 |

**Rules**

- Plain text never depends on a drawer. Removing every drawer leaves a complete article.
- Each drawer answers one question a professional would ask at that point, in under 120 words, such as "Which timestamps?" or "Why not the peak location?".
- Details-on-demand lowers the load on readers who do not want them ([Distill](https://distill.pub/2020/communicating-with-interactive-articles/)).
- Switching mode keeps the scroll position on the same paragraph.

**Drawer list (minimum)**

| Section | Drawer question |
|---|---|
| 2 | What are the actual latencies, and what is the speed-of-light floor? |
| 3 | How were the tower routes reconstructed, and how current are they? |
| 4 | Which attenuation model, and what fade margin is assumed? |
| 5 | Which timestamps, which events count as trigger and response? |
| 5 | Why slow_share instead of the peak location? |
| 6 | What are the matched controls, placebos and the zero-distance control? |
| 6 | What was committed before unblinding? |
| 7 | How is the model validated, and what are the baselines? |

## Visual design system

Rain is blue, the market is amber, and the two never share a hue; that one rule lets a reader decode every chart on the site.

**Colour roles**

| Thing | Encoding | Second encoding (not colour) |
|---|---|---|
| Rain | Single-hue sequential ramp, blue to cyan. Not the multi-colour TV weather ramp. | Direct labels in mm/h at the legend ends |
| Market timing | Amber line and readouts | Line weight; uncertainty band |
| Towers and microwave links | Near-white thin line | Solid stroke; breaks into gaps when a link is down |
| Fiber | Muted violet | Dashed stroke |
| Dry-day control | Neutral grey | Labelled "dry day" |
| Background | Dark by default; light theme through `prefers-color-scheme` [TEST] |  |

Exact hex values are chosen by the site engineer and must pass 3:1 contrast for marks and 4.5:1 for text against both themes ([Smashing Magazine](https://www.smashingmagazine.com/2024/02/accessibility-standards-empower-better-chart-visual-design)).

**Type**

| Use | Face | Size |
|---|---|---|
| Narrative body | Serif | 18-20 px, 60-70 characters per line |
| UI, labels, controls | Sans-serif | 14-16 px |
| Numbers in readouts, tables, axes | Monospace with tabular figures | Matches context |
| Hero readout | Monospace, tabular | Largest element after the headline |

**Map**

- Minimal vector basemap: state outlines and a few city labels. No roads, no terrain.
- On desktop the corridor is rotated to run flat, left (Chicago) to right (New Jersey). A small north arrow shows the rotation.
- On phones the corridor keeps the same left-to-right orientation in the sticky map [TEST].

**Charts**

- Time runs left to right, in Eastern Time. Latency is in ms. The axis shows zero where zero is meaningful.
- Every estimate is drawn with its uncertainty band. No bare lines.
- The chart title states the takeaway ("Slow responses doubled as the storm crossed"), not the variable name.
- Series are labelled directly on the chart, not in a detached legend.
- Every visual carries one of two tags: "illustration" or "real data, [date]".

**Motion**

- Motion encodes only time or cause and effect. Nothing moves for decoration.
- UI transitions last 200-400 ms with easing.
- The hero stops after 3 plays. Every animation has a pause control and respects reduced-motion settings.
- No scroll hijacking, no swipe capture, no `vh` units for layout on mobile ([The Pudding](https://pudding.cool/process/responsive-scrollytelling/)).

## Trust and honesty patterns

The site earns belief by showing its doubt in the same place as its claims, never in a footer.

| Pattern | Where | Specification |
|---|---|---|
| "How sure are we?" badge | Beside every headline number | Tap or Enter opens: the interval, the sample size (storm days and minutes), and a link to the method paragraph |
| Misses shown | Gallery, section 6 small multiples | Storms with no effect appear with equal size and position; never filtered out |
| Dry control | Gallery, scrubber "Try a dry day" | One matched dry day replayable in the same view |
| Era statement | Section 6 and section 8 | States that the published effect existed in 2011-2012 and was gone by 2013-2014, and which years this site uses |
| Schematic vs data tag | Every visual | "illustration" or "real data, [date]" |
| Pre-commitment note | Section 6 drawer, methods | Says which outcome and thresholds were fixed before storm data was examined, with the git commit link |
| Non-default settings tag | Quant panel | Any setting other than the pre-committed one is tagged as exploratory |
| Route provenance | Section 3, methods | "Tower routes are reconstructions from public FCC filings, not confirmed by operators" |
| Data provenance | Methods, footer | "Derived aggregates only; no prices or ticks are published" |
| Judgment vs measurement | Anywhere a prior or estimate is quoted | Labelled as judgment |

**"What this cannot say" (section 10, verbatim list)**

- It cannot identify which firm or which network failed in a storm.
- It is not causal proof for any single storm.
- It is not a weather forecast and not a trading signal.
- Exchange timestamps limit the precision; the two exchanges' clocks are not guaranteed to agree.
- It says nothing about rain away from this one route.

**Copy rules**

- No claim is stronger than the kill-test verdict supports. "Can tell" is allowed only under a strong result.
- Hedge once, where the uncertainty applies, with a number. No blanket disclaimers.
- Null and partial results are stated as findings, in the active voice, not as apologies.
- Quotes from sources stay under 15 words and carry a link.

## Shareability

Every storm and every moment has its own link, image and clip, so the thing people share is the evidence itself.

| Asset | Specification |
|---|---|
| State URLs | `?storm=2023-07-12&t=1432&mode=quant` restores storm, time cursor (HHMM, ET) and mode. Unknown values fall back to defaults silently. The date shown is an example format, not a chosen storm. |
| "Copy link to this moment" | Button on the scrubber; copies the current state URL; confirms with a short text notice |
| Per-storm share image | 1200 × 630 px: map with radar at peak, the readout, date, site name. Generated at build time. Default page image uses the featured storm. |
| Embed | `/embed/storm/<id>`: the scrubber alone, with attribution link, no header; "Copy embed code" button |
| Clip | 10-second MP4 and GIF per storm, same framing as the share image |
| Game result card | Image with "I scored 6/8 guessing the weather from the stock market", the model's score and chance |

**15-second vertical video (script)**

| Time | Picture | Words on screen |
|---|---|---|
| 0-3 s | Dark map, towers light up Chicago to New Jersey | The outcome's headline, phrased as a question |
| 3-9 s | Radar crosses the towers; the readout changes | The readout only |
| 9-13 s | Tower segments dim; dashed fiber lights up | "Rain breaks the radio links traders use, so prices arrive late." |
| 13-15 s | Site name | URL |

Under partial and null results the 9-13 s line changes to match: "Only the worst storms leave a mark" or "It used to. Not any more." [TEST]

## Accessibility

The site meets WCAG 2.2 AA, and nothing essential depends on sight of colour, hover, motion or a mouse.

| Requirement | Specification |
|---|---|
| Keyboard | Every control reachable and operable by keyboard, with a visible focus ring, in reading order |
| Scrubber | A real slider (`role="slider"` or native range input) with value text such as "2:32 PM ET, heavy rain on route" |
| Chart text summaries | Each chart has a description detailed enough to redraw it ([GOV.UK](https://accessibility.blog.gov.uk/2023/04/13/text-descriptions-for-data-visualisations/)), plus a "view as table" link |
| Storm narration | Each storm has a 3-5 sentence text account of what the radar and the trace did, available without playing the animation |
| Contrast | 3:1 for chart marks and UI components, 4.5:1 for text, in both themes |
| Colour independence | Dashes, breaks and direct labels carry every distinction colour carries |
| Motion | Pause control on every animation; `prefers-reduced-motion` shows static frames with a play button |
| Touch targets | At least 44 × 44 px |
| Hover | Nothing essential on hover; definitions and badges open on tap, Enter or Space |
| Game | Playable by keyboard and screen reader; each round's trace has a text description that does not give away the answer |
| Sound | Off by default; never the only carrier of information |
| Language | Page language set; plain-language reading level for Plain mode [TEST with the 5 lay readers] |

## Performance budgets

The page must be readable within 2.5 seconds on a mid-range Android phone on 4G, because slow mobile pages lose readers before the story starts.

| Budget | Limit | Measured how |
|---|---|---|
| Largest Contentful Paint | ≤ 2.5 s at p75 ([web.dev](https://web.dev/articles/defining-core-web-vitals-thresholds)) | Lighthouse mobile profile in CI; field data after launch |
| Interaction to Next Paint | ≤ 200 ms at p75 | Same |
| Cumulative Layout Shift | ≤ 0.1 at p75 | Same |
| JavaScript at first load | ≤ 150 KB compressed [TEST] | Build report |
| Total first-load weight, including hero poster | ≤ 600 KB [TEST] | Build report |
| Data per storm | ≤ 1.5 MB (radar frames + series) | Artifact export check |
| Scrubbing frame rate | 60 fps desktop, ≥ 30 fps mobile | Manual profile on one mid-range phone |

**How the budgets are met**

- The hero is a static poster image first; the loop loads after first paint.
- Map library, quant panel and audio load only when their section approaches the viewport.
- All dimensions are reserved in CSS so nothing shifts when data arrives.
- Traces draw on canvas; radar is a short muted video or WebP sprite, not live tiles.
- No backend calls. Every file is static and cacheable.

## Analytics events and engagement targets

Analytics are cookieless, aggregate-only and honour Do Not Track; they exist to answer four questions about engagement.

**Targets [TEST]**

| Question | Metric | Target |
|---|---|---|
| Do people reach the payoff? | Share of visits with `section_view` for section 5 | 50% |
| Do people explore? | Share of visits with `scrub_started` | 20% |
| Do people play? | Share of visits with `game_completed` | 10% |
| Do people stay? | Median engaged time | Over 90 s |

These are design assumptions, not benchmarks from comparable sites.

**Events**

| Event | Fires when | Properties |
|---|---|---|
| `section_view` | A section is at least half visible for 1 s | section number |
| `scroll_depth` | Reader passes 25, 50, 75, 100% | depth |
| `engaged_time` | Every 15 s of visible, active time | bucket |
| `hero_loop_completed` | Hero loop finishes one play | play count |
| `storm_selected` | A gallery card is chosen | storm id, source section |
| `scrub_started` | First drag or key step on the scrubber | storm id |
| `scrub_seconds` | Scrubber loses focus or page hides | storm id, seconds |
| `race_replayed` | Replay pressed | rain on/off |
| `rain_toggle` | "Add rain" or slider first moved | section |
| `fiber_toggle` | Fiber fallback toggled | on/off |
| `game_started` | Round 1 answered |  |
| `game_completed` | Round 8 revealed | score |
| `mode_switched` | Plain / Quant switch used | new mode |
| `methods_opened` | A methods block or drawer is expanded | drawer id |
| `link_copied` | "Copy link to this moment" | storm id |
| `embed_copied` | Embed code copied | storm id |
| `sound_on` | Sound enabled |  |

**Privacy rules**

- No cookies, no fingerprinting, no user identifiers, no IP storage. Events are counted, not linked into per-person histories.
- Do Not Track or Global Privacy Control switches analytics off entirely.
- The thresholds in "fires when" are design choices; the engineer may tune them and must document the final values in the methods section.

## Copy deck: hero and section leads

These are draft leads for each section; read top to bottom, the ten leads alone tell the story. Bracketed values are filled from the analysis, never by hand.

Hero headline, subhead and readout are in "Headline and hero, by outcome" above.

**Leads that do not change with the outcome**

| # | Section title | Lead |
|---|---|---|
| 2 | Why air beats glass | Light is about a third slower in glass than in air. So the fastest way from Chicago to New Jersey is not a cable. It is a radio beam. |
| 3 | The corridor | About 25 towers carry the signal across more than 1,100 km. Each one must see the next. |
| 4 | What rain does | Raindrops soak up radio waves. A drizzle does nothing. A violent downpour over one stretch can silence a link, and the message takes the slow road through glass. |
| 9 | Methods | Everything here can be rerun with one command. Here is exactly what we did. |
| 10 | Caveats and FAQ | What this can tell you is narrow. Here is what it cannot. |

**Leads that change with the outcome**

| # | Strong | Partial | Null |
|---|---|---|---|
| 5 Watch a storm | On [date], a storm crossed [place]. Watch what happened to the time New Jersey took to react. | Most storms leave no trace. This one, on [date], did. | On [2011-12 date], a storm crossed [place] and New Jersey fell behind. Now watch a bigger storm in [recent year]. |
| 6 How sure are we? | Across [n] storm days, late responses rose from [a]% to [b]%. Here is every storm, including the ones where nothing happened. | Of [n] storm days, [k] show a shift. They are the [k] most violent. Here are all [n]. | Across [n] recent storm days, the change is smaller than [Y] ms. If rain still slows the market, it is by less than that. |
| 7 You be the gauge | Here is the market's timing for 30 minutes. Was it storming on the route? | Same, with: "These are the hard cases and the extreme ones." | It is 2012. Here is the market's timing. Was it storming? Then try the same in [recent year]. |
| 8 What it means | The market is a physical machine. Weather reaches it. | The market is a physical machine, built to shrug off all but the worst weather. | A decade ago weather reached the market. Engineering closed that gap, and we can measure how tightly. |

**Microcopy**

| Element | Text |
|---|---|
| Scroll cue | "Scroll to see how" |
| Gallery link | "Pick another storm" |
| Scrubber end state | "Try a dry day" |
| Badge | "How sure are we?" |
| Mode switch | "Plain / Quant" |
| Visual tags | "illustration" / "real data, [date]" |
| Game result | "You [s]/8 · our model [m]/8 · chance 4/8" |
| Race toggle | "Add rain" |
| Copy link | "Copy link to this moment" |

All leads are proposals [TEST]. The 2011-2012 leads assume the latency demonstration works in that era, which is unverified.
