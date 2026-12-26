# Market data — what is connected, and what is not

The one place that answers *"what market data are we looking to connect
up?"*.

Two things are true at once and are easy to conflate:

- The app **observes** six index-level readings, refreshed nightly, plus the
  SPX option chain and one Treasury yield.
- The app **prices the book** off four inputs: per-lot implied volatility,
  the risk-free rate, the dividend yield and spot. The feed supplies the
  first, second and fourth. **The dividend yield is the one input a person
  types**, and the one other control is an emergency override (see
  ["Pricing inputs"](#pricing-inputs-the-feed-9b-9c3)).

Since 9c.3 there is no typed spot, rate or volatility: the saved book holds
none, and nothing falls back to one.

## Observed readings

The six index readings are warmed by the nightly refresh job
(`deltadewa/marketdata/refresh.py`), which runs **daily, seven days a
week** — CBOE and FRED are closed at weekends, so a weekend run
re-observes Friday's close rather than leaving a 72-hour gap for the TTL
to absorb. See RUNBOOK §9 for the crontab line and §11 to run it by hand.

| Reading | Provider method | Source | Cache key | Read by |
| --- | --- | --- | --- | --- |
| VIX | `get_vix` | FRED `VIXCLS` | `vix_fred` | `assess_market_environment`, `analysis/health.py` |
| VIX history (252d) | `get_vix_history` | FRED `VIXCLS` | `vix_fred` (shared) | `analysis/health.py` |
| VIX term structure | `get_vix_term_structure` | CBOE (5 legs) | `spot_VIX9D`, `spot_VIX`, `spot_VIX3M`, `spot_VIX6M`, `spot_VIX1Y` | `assess_market_environment` |
| SKEW index | `get_skew_index` | CBOE | `spot_SKEW` | `assess_market_environment` |
| SKEW percentile | `get_skew_percentile` | CBOE | `skew_percentile_history` | `assess_market_environment` |
| Index close (SPX) | `get_spot` | CBOE | `spot_SPX` | `analysis.spot_reading.check_spot`, on `/health` only |
| Treasury yield | `get_rate(series)` | FRED `DGS*` | `rate_<series>` | The book's rate; `/design` Market data |
| SPX option chain | `get_option_chain(underlying)` | MarketData.app | `mdchain_SPX`, plus the previous session's copy as `mdchain_SPX.prev` (files carry a `.json` suffix) | The book's spot and per-lot IVs; candidate IVs; the Market data panel's quotes and liquidity |

Notes on the table:

- **Six index readings and nine cache files** (the two feed rows below the
  six add `rate_<series>` and `mdchain_SPX` with its `.prev`, three more
  files). `vix`/`vix_history` deliberately share `vix_fred`; the term
  structure fans out to five.
- **VIX arrives twice, from two sources.** The headline VIX comes from
  FRED (`vix_fred`); the term structure's front leg is CBOE
  (`spot_VIX`). They are the same index and will normally agree, but
  they are separately cached and can disagree on a partial-refresh day.
- **The index close never prices anything.** The book is priced on the
  index level the chain was struck at, one spot everywhere (#336's
  book-versus-observed line on `/monitor` went with the typed spot).
  `/health`'s `pricing.spot_check` compares the two for the same session,
  warning past `market_environment.index_spot_divergence_warn_pct`.
- Each series is fetched independently — one failure never aborts the run,
  and a failed series' previous cache entry is left untouched, because
  the disk cache only writes on success.
- **`chain` and `rate`** join the same run with the same rules (fetched
  independently, `LIVE` only on a real fetch, read back through the app's
  own path). `/health` lists them under `market_data.feed`, beside `series`
  and not in it: `series` is the environment's four-reading reduction.

### The skew percentile's window (#317)

The SKEW percentile is the inclusive rank of the latest SKEW close over a
trailing window of `market_environment.skew_lookback_days` sessions —
**1260 (≈ five years)** in the shipped template, the handbook's own window
([The Lookback Window](https://qwertytam.github.io/deltadewa-handbook/part-3/volatility-skew/#the-lookback-window)).
Before 8c it was an unsourced 252 that no caller overrode. The handbook
lets a program choose another window "provided it states the window every
time it quotes a percentile", so every surface does: `/design` reads
"88th percentile (trailing 5 years)", and so do both program-report renderers.

- **Coverage.** Cboe publishes SKEW from 1990-01-02 and the provider
  caches the whole file, so any window up to decades costs no extra
  download. A series shorter than the window raises `MarketDataError`
  rather than silently ranking a truncated sample; the refresh job
  fetches at the IPS window, so that failure is logged where an operator
  reads it.
- **What changing it does.** On 2026-11-06 (SKEW 153.55) the reading was
  90.5 on 252 sessions and 87.6 on 1260 — both above the 70 cut, so that
  day's verdict did not move. Over the preceding year the two windows
  labelled 84 of 252 sessions differently, always toward "more expensive"
  on five years: SKEW has drifted upward since 2021, so the five-year
  distribution's cuts sit lower (30th/70th: 134.8/147.0 vs 142.2/148.3
  on one year). The five-year window read LOW — "accumulate
  aggressively" — on 5 of those sessions, where the one-year window read
  LOW on 70.
- **Week over week.** `WeeklySnapshot` persists the window, and the digest
  reports a window change instead of a percentile move. A snapshot written
  before 8c holds 252 once converted for 2.0.0 (the window every earlier
  percentile was in fact ranked over, #527).
- There is no VIX rank beside the VIX band read. `health.compute_vol_regime`,
  the one trailing-252 rank of the VIX, was deleted in #429 because nothing
  called it, and the VIX is read only against the IPS band (below, inside or
  above).

## Pricing inputs: the feed (9b, 9c.3)

**What is fetched.** The nightly refresh adds the `rate` and the `chain` to
its six series. Both are required: `ips.yaml`'s `pricing_feed:` section
(`rate_series`, `feed_down_after_sessions`, `max_spread_pct`,
`override_warn_vol_points`) has no code defaults.

**The chain source** is **MarketData.app**
(`deltadewa/marketdata/marketdata_chain.py`), a paid API licensed for
internal use (no redistribution; this program's private app and encrypted
backup are internal). One request a run, for the whole chain (both roots,
every expiry) **of the last fully closed session**:
`?date=<session>&expiration=all`, about 25 credits (the vendor's daily
credit allowance depends on the plan; see its pricing page). A session is
served from 09:30 New York on the next trading day, so the refresh runs in
the morning (RUNBOOK §9) and the book is priced, all day, on the previous
session's close; over a weekend, on Thursday's until Monday 09:30. The
quotes are the session's close and `underlyingPrice` is the index's official
close (checked against Cboe's published close in the spike). A dated
response carries no vendor IV; every IV here is solved by this program's
engine anyway. If the vendor says a session is not yet released and names
the latest it serves, that one is fetched instead, once. The token is
`MARKETDATA_TOKEN` in the jobs container's `.env`, sent only in a header,
never logged. A missing or rejected token fails the `chain` series alone,
with the cause in the refresh log.

| Series | Source | Cache key |
| --- | --- | --- |
| `chain` | MarketData.app's SPX option chain for the last fully closed session, cached **raw** (a few MB) | `mdchain_SPX` (the previous session's copy kept as `.prev`) |
| `rate` | the FRED constant-maturity series the policy names (`pricing_feed.rate_series`) | `rate_<series>` |

Both live in the **cache folder**, `./cache` on the host (`/app/cache` in
the containers), which is **outside `exports/`**: the payload is vendor
data and must never be committed, ride the offsite backup, or become a
test fixture (tests build synthetic chains from the engine). The folder is
gitignored and rebuilt by one run of the refresh job; a restore starts
without it. What the job leaves under `exports/` is `chain-history/`
(below). A payload that downloads but does not parse never replaces a good
cache entry: the parse runs inside the fetch.

**The saved book and the priced book.** The saved book
(`portfolio/book_record.py`) is what only a person knows: the contracts and
trades, the underlying holding, the dividend yield and its confirmation, and
any override. It holds **no market input**, and a file that names one is
refused. When a process starts, the app and the weekly digest (its own
process, the same function) read the cached feed and the chain history once,
choose every input's value (`analysis/pricing_resolution.py`) and build the
**priced book** every page reads (`analysis/priced_book.py`). The priced
book is never saved, so a fetched number cannot reach the file, be stamped
as confirmed or be journaled as a trade. An edit re-resolves from the same
reading the process took at start, so a page never sees two chains.

**The app reads new prices only when it restarts.** There is no live reload
(#355: a book swapped under a render tears it), so a page reload re-renders
the same readings; the nightly refresh is followed by a restart of the app
(RUNBOOK §4.1, §9), and the app's date rolls forward with it. The header on
`/monitor` and `/design` says which close the book is priced on, and adds
that a newer close is cached when only a restart would price it. Nothing is
journaled to the position history when the inputs are resolved: they move
the marks, not the book.

**One source per lot, the first that has it:**

| Origin | What prices the lot |
| --- | --- |
| `OVERRIDE` | The emergency override |
| `FETCHED` | The newest session its source could have released |
| `LAST_GOOD` | The newest earlier session in which that contract quoted usably, from the cache or the chain history. A session's index level, rate and quotes are read together, so the IV is solved at its own session's spot and rate |
| `FILL` | A contract never quoted: the IV solved from its own opening fill price, until the chain quotes it |
| `EXPIRED` | A lot at or past expiry: intrinsic value, which no volatility changes |
| `UNMEASURED` | None of the above: the lot is not priced. It is left out of the priced book, and every whole-book figure (convexity, vega sufficiency, the carry grade, hedge efficiency) reads unmeasured |

Spot and the rate take an override (spot only), else the newest session. With
no spot or no rate at all, the book is not priced: the pages say so, the
digest sends a notice and writes no snapshot.

**Per-leg IV** is solved from the close **mid** with this program's own
European engine at the book's effective rate and dividend yield, at the
chain's own index level and session date. A vendor IV is an answer at the
vendor's own rate and yield; used beside different ones it misprices a
leg by about 6-8% per point of difference (see the spike, below), whereas the
solved IV reprices the leg to the mid by construction. The vendor's IV is
shown, never priced on. An IV and the (r, q) it was solved with are a
pair: changing the rate or the yield re-solves every IV; overriding spot
does not, and says so.

- *Matching.* The expiry comes from the contract symbol, never a computed
  third Friday. The standard `SPX` monthly is preferred; `SPXW` is used only
  where `SPX` does not list the date; `SPXO` is never matched. Each leg shows
  the contract that priced it.
- *A quote yields no IV* when it has no bid or no ask, is wider than
  `pricing_feed.max_spread_pct` of mid, cannot be solved (the mid is outside
  the no-arbitrage bounds at the book's r and q), or the contract is not
  listed. The vendor's `iv: 0` is irrelevant (the IV is solved), and a bid
  and an IV are tested separately.
- *Stale quotes.* The payload carries no per-contract quote time, so a
  quote's age is its chain's session's age ("Age in sessions", below). An old
  quote is still the last good price: it prices the lot and says how old it
  is.
- *Candidates.* A strike the book does not hold (the strike grid, the sizing
  workbench, the ladder composer, a roll's cost) takes its IV from the newest
  cached chain: the exact listed contract; else between the two listed strikes
  either side; else between the two listed expiries either side, in total
  variance. Nothing is extrapolated. **A candidate the chain cannot price is
  unmeasured** (#521, extended by 9c.3): past the chain's last listed expiry,
  outside its listed strikes, before its first expiry, or with no usable
  neighbouring quote. The panel says so and prints no figure or verdict, and a
  ladder with such a rung shows no totals. With no cached chain every
  candidate is unmeasured. A roll's cost, and a delta-based target, are
  unmeasured the same way: the held lot's own IV is no stand-in.
- *A time roll's later expiry* (#585) is one of the standard (`SPX` root)
  expiries the cached chain already lists: the one nearest the IPS entry tenor
  inside its maintain range. It costs no extra request or credit. Its new legs
  are priced as candidates, so a strike outside the listed range is
  unmeasured, and the chain history, which keeps only held contracts and fixed market points,
  cannot price one: after a restore it waits for the next refresh.
- *Monte Carlo* diffuses the underlying at the chain's at-the-money IV at its
  horizon. With no usable chain it uses VIXCLS as a labelled 30-day proxy.
  No verdict reads it, and it is the one place a proxy is used.

**Rate.** One book-level rate from one named FRED series
(`pricing_feed.rate_series`, `DGS1` in the template), converted from a
bond-equivalent yield to a continuous one. Per-leg rates were rejected: the
batch pricer, the crash repricing, the candidates and the Monte Carlo all
broadcast one book rate, so a per-leg rate would disagree with them for
about a percent of price. FRED publishes about a business day late; the
observation date is always shown and a late figure is the normal case, not
an alarm (#368).

**Dividend yield** is typed, and confirmed quarterly
(`review.dividend_yield_max_age_days`). Put-call parity measures the
dividend, funding and timing together and cannot isolate the yield, so it is
never fetched.

**Spot** is the chain's own index level, struck at the same instant as the
quotes the IVs are solved from. On a weekend or holiday the book prices at
the last trading day's close.

**Age in sessions** (#519). A fed value's age is the number of observation
days after its own date, up to the newest one its source could have released
when the process read the feed. A weekend, a holiday and the hours before a
release add nothing, so a healthy feed reads 0 and each missed session adds
1. It is not a count of calendar days: those ran to four on a healthy
Monday, so a limit loose enough for them was loose for real missed sessions.

| Series | Observation days | Counts as released |
| --- | --- | --- |
| Option chain | NYSE sessions | 09:30 New York on the next trading day |
| Index close (cross-check only) | NYSE sessions | as the chain; a source that publishes sooner reads 0 |
| FRED Treasury yield | Bond-market days | 17:00 New York on the first Federal Reserve business day after the observation |

FRED appears to post a day's yield the following afternoon. The 17:00 rule
is later on purpose: data already published reads 0, while an early rule
would show a healthy feed as 1 behind every morning. The two calendars
differ: the NYSE trades on Columbus Day and Veterans Day, when there is no
Treasury yield.

One limit, `pricing_feed.feed_down_after_sessions`, applies to the priced
close and the rate. It does **not** stop pricing: past it the book is still
priced on the last good close, and the program says PRICING FEED DOWN and
marks verdicts stale. The age is graded at the instant a page or `/health`
asks, so a refresh that stops shows without a restart. An app restarted
after a release but before the refresh reads 1 behind, which is true: a newer
value exists.

**Overrides** (spot, and one lot's IV) are an emergency tool, for a feed
number that is wrong. They are set on `/design`'s Market data panel, in a
closed disclosure (review, then confirm), last until cleared, and are listed
in the header on both pages and in the digest with their age and the feed's
figure beside them. The review warns when your number is far from the
feed's: past `market_environment.index_spot_divergence_warn_pct` for spot,
`pricing_feed.override_warn_vol_points` for an IV. The rate has no override.
Only the pin is saved (`spot_override` on the book, `volatility_override` on
a lot): the value, when it was set and when it was last reviewed. Overriding
spot does not re-solve the IVs.

**When the feed fails:**

| Situation | Priced on | What is said |
| --- | --- | --- |
| Normal | the last closed session | "Prices from the <session> close." |
| Behind, within the limit | the newest session held | "(n sessions behind)". Nothing alarms |
| Past `feed_down_after_sessions` | still the last good close | PRICING FEED DOWN: the banner, `/health` `degraded`, the digest headline, and "on prices n sessions old" beside verdicts |
| No spot or no rate anywhere | nothing | both pages say so; `/health` `degraded`; the digest sends a notice |
| The resolving code raises | the recorded history alone, else nothing | `/health` and the header say so; the weekly email still sends and pings |

**Realized carry.** A lot whose IV changed source between two weekly marks
(from its fill to the feed, or an override set or cleared) was re-priced with
no trade. The weekly figure names it, since part of it is a re-pricing, not
carry. `FETCHED` and `LAST_GOOD` are one source.

**Daily record.** After a live chain fetch the job appends one session's
rows to `exports/chain-history/SPX-<year>.jsonl`: the rate, each held
option's close quote, and about 120 fixed market points (the standard `SPX` expiries 30
days to 3 years out; the listed put nearest 5, 10, 20, 30, 40 and 50% out
of the money; the at-the-money put and call). The rows are raw (bid, ask,
the vendor's IV, open interest), so they can be re-solved at any rate and
yield later. About 34 KB a trading session, so about 9 MB a year, backed
up. It is this program's own IV history, and **where the last good prices
come from**: the cache keeps only the latest two chains and is not backed up,
so after a restore, or on a new host, the book is priced from these rows
until the next refresh.

## What a person still enters

| Input | Where it is set | Reviewed how |
| --- | --- | --- |
| Dividend yield | `/design` Quarterly review (confirm); Market data (a new value between reviews) | Due `review.dividend_yield_max_age_days` after its last confirmation; said in the header and the digest |
| Emergency override (spot, one lot's IV) | `/design` Market data, closed disclosure | Listed everywhere until cleared |

Neither sets `/health` to `degraded`: they are review items, not data
quality.

A confirmation records **when a person last checked the value**, not when it
was observed: there is no feed to observe it from.

## How freshness is graded

**The prices have one grade: sessions behind.** `analysis/provenance.py`
builds one `ProvenanceLedger` per request: the priced session and how many
sessions behind it is now, the one feed alarm
(`pricing_resolution.feed_alarm`), every active override, the dividend's
confirmation, unmeasured and fill- or last-good-priced lots, and any fault.
`freshness_sentence` is the line every surface opens with.

**The alarm fires when, and only when,** the priced close is more than
`pricing_feed.feed_down_after_sessions` behind, there is no chain close at
all (only an override spot can price a book then), or nothing is priced. That
replaced #398's two-channel rule, which graded a hand-entered channel that no
longer exists. A permanently red dead-man's switch is a false green from the
other side, so the following are said but never raise it: stale
market-environment readings, an active override, a due dividend.

**One lot on an old quote is warned, not alarmed.** The alarm reads the close
and the rate. A contract the chain stops quoting usably is priced on its last
good quote, or its opening fill, with no age limit. When that is past the
limit and older than the close, `old_quotes` says so in the header and digest
§3, beside the compliance verdict and in digest §6 and §7, and `/health`
counts the lots. It is not the alarm: the feed is delivering, and one thinly
quoted lot would otherwise hold the alarm up for weeks and hide a real
outage.

### Fetched readings

`Observation` carries two timestamps, and they answer different
questions:

- **`as_of`** — the *source series'* observation date. A Saturday run
  fetching Friday's close reports `as_of=Friday`.
- **`fetched_at`** — when this deployment last retrieved it.

**Staleness is measured against `fetched_at`, not `as_of`.** So a Monday
read of Friday's close grades as fresh if the cron wrote recently, even
though the datum itself is three days old. That is intended — the TTL
governs "has our refresh job stopped working?", not "has the market
moved?".

The boundary is policy, not a provider constant: it comes from
`market_environment.data_ttl_minutes` in `ips.yaml`. See
[yaml-config-guide.md](yaml-config-guide.md#disk-cache-and-ttl).

The deployed app is **read-only** by construction (`create_app` rejects a
fetch-capable provider), so it can reach only three of the five grades:

| Grade | Meaning | Banner |
| --- | --- | --- |
| `CACHED` | Cache entry within the TTL | None — the as-of stamp only |
| `STALE` | Cache entry exists but is past the TTL | Yes |
| `UNAVAILABLE` | No cache entry at all — cold start, or a refresh job that has never run against this key | Yes |

`LIVE` is reachable only by the refresh job itself, the one process
permitted to fetch. `STATIC` is the synthetic `StaticProvider` used in
tests and offline runs; it is never constructed by the deployed app.

Two consequences worth knowing:

- `UNAVAILABLE` on a running deployment usually means the cache *key* is
  missing, not that the network is down — the read-only provider prefers
  an arbitrarily stale cache entry over failing. A key that appears only
  after a code change (as `skew_percentile_history` did in #185) will
  read `UNAVAILABLE` until the refresh job that knows about it has run.
  That is exactly the #293 app/jobs image-drift failure mode.
- `assess_market_environment` still degrades **all** its readings
  together for the combined grade: if any one of its four fetches
  raises, the whole environment reports `UNAVAILABLE`. That reduction
  is deliberately conservative and #368 does not loosen it — what #368
  changed is that the four readings' individual provenance
  (`MarketEnvironment.series`, plus `fetched_at`/`oldest_series` for the
  combined reading) is now *kept* rather than discarded once combined,
  and surfaced on `/health`. A 2026-08-25 field test could not tell "VIX
  is on its normal, expected FRED lag" apart from "the pipeline
  stopped": `/health` read 08-21, the banner 08-20, `/monitor`'s spot
  08-23, with nothing distinguishing an expected per-series lag from a
  dead cron. `/health`'s `market_data.series` (per-reading
  quality/as_of/fetched_at) and `market_data.oldest_series` are that
  breakdown; the chrome stamp shows the same `fetched_at`/laggard pair
  inline: `Data as of 2026-08-21 (CACHED · refreshed
  2026-08-25 02:30 EDT · oldest series: vix)`. A series' observation date is
  shown as that date, never converted to a time (#506); `refreshed` is a
  real instant, shown in the program's timezone with the zone.

## Liquidity

Part X #12 Liquidity Risk needs per-strike bid/ask and open interest.
`/design`'s **Market data** panel shows each held lot's close quote with the
price: bid, ask and mid, spread, open interest and your share of it, volume,
and what is wrong with the quote, in words. `/monitor` shows the same view,
read-only and collapsed.

- **The quote is derived, never stored or typed.** Each lot is matched on the
  chain the book is priced from. It is the close of the session it names.
- **What grades it.** `ips.yaml`'s optional `liquidity:` section:
  `spread_warn_pct` (a wider spread reads Wide) and `open_interest_min`
  (optional; unset leaves open interest ungraded). The handbook names "wide
  bid-ask spreads" and "low open interest" as warning signs but gives **no
  number for either**, so there are no code defaults: with no section every
  quote is shown ungraded. The shipped templates use `spread_warn_pct: 10.0`
  — the top of the handbook's only stated range, "5–10% of the mid-price or
  wider in quiet markets" for 30–40% OTM ~18-month puts
  (`part-7/volatility-roll-yield`) — which describes a quiet market, not a
  handbook limit.
- **It never moves the feed alarm.** A wide spread says nothing about how old
  the prices are.
- **What it does not claim.**
  - **Depth** behind the top of book;
  - **intraday and stress-time widening**: a close quote says nothing about
    the bid in a crash, which is when the handbook says liquidity matters
    most. The feed is a once-a-day read after the close;
  - quotes for strikes the book does not hold.

## What is not connected

- **Intraday data.** Every feed here is a once-a-day read after the close.
  The 15-minute delay and in-session spreads were never measured and are out
  of scope.
- **A dividend yield.** It cannot be derived from the chain (see
  ["Fetched pricing inputs"](#fetched-pricing-inputs-9b)) and no free source
  publishes one cleanly. It stays typed.
- **Historical chains.** The free endpoint keeps none. What accumulates is
  this program's own `chain-history/` record, from the day the feed was
  turned on. Backtesting over past drawdowns, and a realised vol-surface
  history, remain a paid-data question (#156).
- **Depth and volume** behind a quote, beyond the traded volume the payload
  reports.

## Data sources and terms

| Source | What it supplies | Terms |
| --- | --- | --- |
| MarketData.app | The SPX option chain | Under its own licence |
| FRED | `VIXCLS` and the `DGS*` Treasury series | FRED |
| CBOE index history CSVs | `SPX`, `VIX`, `VIX9D`, `VIX3M`, `VIX6M`, `VIX1Y`, `SKEW` | Used under the operator's reading of [cboe.com/terms](https://www.cboe.com/terms), decided 2026-11-23 |

**Cboe's delayed-quote option chain is retired** (#523): Cboe prohibits
automated extraction of it. Nothing fetches it. That is separate from the
index history CSVs above.

No vendor payload is committed, put in the offsite backup or used as a test
fixture.

## Option-chain spike (9b.0)

*A record of the spike, kept as written: where it speaks of hand-entered
inputs and of "adopting" fetched ones, 9c.3 has since removed the typed
inputs and made the feed the only source.*

A one-off measurement that preceded the feed. **The source it measured is
retired (#523)**: nothing fetches it. What it found about contracts and quotes
(roots, symbols, spreads, solving from the mid) still holds; its payload shape
does not describe the chain the program now reads. It was run on 2026-11-16 against Cboe's delayed-quote chain for the
SPX (terms of use are the operator's to settle and are not revisited here),
one payload, fetched once, **after the close** (20:39
New York). The payload was kept outside the repo and is not committed.
No figure from the operator's book is recorded here: a leg is described by
class, and anything derived from the book's own inputs (a per-leg reading, a
compliance grade) stays with the operator. Where a lesson needs a number, it
is measured on listed contracts instead.

### Verdict per input

| Input | Verdict | Why, in one line |
| --- | --- | --- |
| Spot | **GO** | The chain's own `current_price` is struck at the same instant as its quotes and a trading day fresher than the nightly job's CBOE history file. |
| Risk-free rate | **GO** | FRED publishes eleven constant-maturity series, all one business day behind; the provider's own client reaches them. Which tenor stands for a whole book is a decision for 9b, not a data gap. |
| Per-leg IV | **GO, with a condition** | The listed contracts checked all had a two-sided quote and a vendor IV. Adopt the IV **solved from the mid at the same r and q the engine prices with**: on a one-year put, a 1 pp error in either moves the IV by 0.5–0.7 vol points and the price by 6–8% (2b). |
| Dividend yield | **NO-GO** to derive it | Put–call parity gives a number that is negative at 14 days and 0.2–0.5% beyond four months, not the published yield. It cannot separate the dividend from funding and timing. Keep it hand-entered. |
| Liquidity | **GO** for bid, ask and open interest | Present on every listed contract checked. There is **no per-contract quote time** (only the last trade's). The feed is designed as a **once-a-day read after the close**, like the nightly refresh above, so a close snapshot is what it supplies: spreads here are close-of-day spreads, and in-session spreads are out of scope. |

### 2a. The payload

- **URL.** `https://cdn.cboe.com/api/global/delayed_quotes/options/_SPX.json`
  answers `307` to the same path on `cdn-api.cboe.com`; a client must follow
  redirects (the provider's `requests` session does).
- **Size and time.** 13,579,238 bytes (1,827,830 gzipped), 30,424 contracts,
  about one second to download. Fetched 2026-11-17 01:39:03 UTC. The response
  carried `Last-Modified: 01:33:29 GMT` and `Cache-Control: max-age=0,
  s-maxage=5`.
- **Top level.** `timestamp`, `data`, `symbol` (`_SPX`).
- **`data`.** `options` (the contract list) beside the index's own fields:
  `symbol` (`^SPX`), `security_type`, `exchange_id`, `current_price`,
  `price_change`, `price_change_percent`, `bid`, `ask`, `bid_size`,
  `ask_size`, `open`, `high`, `low`, `close`, `prev_day_close`, `volume`,
  `iv30`, `iv30_change`, `iv30_change_percent`, `seqno`, `last_trade_time`,
  `tick`.
- **Per contract (23 fields, present on all).** `option`, `bid`, `bid_size`,
  `ask`, `ask_size`, `iv`, `open_interest`, `volume`, `delta`, `gamma`,
  `vega`, `theta`, `rho`, `theo`, `change`, `open`, `high`, `low`, `tick`,
  `last_trade_price`, `last_trade_time` (null on 6,236 contracts that have not
  traded), `percent_change`, `prev_day_close`.
- **Symbol.** OCC form: root, `YYMMDD`, `C` or `P`, then the strike times
  1000 as eight digits (`SPX261120C00400000` is a 400 call on 2026-11-20).
  Every symbol parsed. Roots: `SPX` 10,022, `SPXW` 19,728, `SPXO` 674.
- **Time zones: two clocks in one payload.** `timestamp` is a naive
  `YYYY-MM-DD HH:MM:SS` in **UTC**: it equals the response's `Last-Modified`
  to within two seconds (01:33:27 against 01:33:29 GMT), and read as New York
  time it would be five hours in the future. `last_trade_time`, on the index
  and on each contract, is naive **New York** time: today's values run
  09:30:02 to 16:14:59.
- **Units.** A contract's `iv` is a decimal fraction (0.2677); the index's
  `iv30` is in vol points (17.977).
- **`iv: 0`.** 1,745 of 30,424 contracts, 1,261 of them with a bid: deep
  in-the-money contracts the vendor does not solve. Among out-of-the-money
  contracts, 263 of 15,212, of which 233 have no bid: 232 inside 30 days, none
  between 31 and 365 days, 31 beyond a year. The reverse also occurs: far-dated
  puts with an IV and no bid (75 of the 94 puts on the December 2030 expiry).
  A flag must test the bid and the IV separately.

### 2b. The book's legs and the roll candidates against the chain

The book's legs were matched against the chain and the per-leg result was
reported to the operator. It is a reading of the operator's own legs and is not
recorded here (see the opening of this section). Everything below was measured
on listed contracts.

- **What was solved.** IV from the mid with `OptionValuation` (European,
  analytic), at the payload's own spot and the program's valuation date. A
  hand-entered book spot is older than the quotes, and solving with it would put
  that age into the IV.
- **An IV and the (r, q) it was solved with are a pair.** At the FRED rate and
  the parity yield for the expiry, the IV solved from the mid lands within 0.15
  vol points of the vendor's on every contract checked: the vendor quotes an IV
  consistent with the market's forward. Move r or q off that forward and the
  same mid gives a different IV, and the vendor IV stops repricing to the mid.
  Measured on three listed one-year puts (20, 30 and 40% out of the money, the
  2027-12-17 expiry):

  | Strike | Solved IV, +1 pp on q | Solved IV, +1 pp on r | Vendor IV priced at q + 1 pp, vs mid | Vendor IV priced at r + 1 pp, vs mid |
  | --- | --- | --- | --- | --- |
  | 20% out | −0.65 vol pts | +0.74 vol pts | +8.1% | −7.1% |
  | 30% out | −0.55 vol pts | +0.64 vol pts | +8.3% | −6.5% |
  | 40% out | −0.49 vol pts | +0.57 vol pts | +8.4% | −5.7% |

  So adopting a vendor IV while the engine keeps a hand-entered r and q that
  differ from the market's forward misprices the leg by about 6–8% per point
  of error; adopting the IV solved at the engine's own r and q reprices it to
  the mid by construction.
- **Quote time.** Among the contracts checked, one carried a two-sided quote
  and open interest in the thousands with a last trade four days before the
  snapshot, so `last_trade_time` says nothing about how old a quote is. The
  only quote time in the payload is `timestamp`.
- **Roll candidates.** Six puts: the three example-ladder rungs (20, 30 and 40%
  out of the money, snapped to the listed strike) on each of the two standard
  expiries a year or more out. All six have a bid, an ask and an IV. Spreads are
  1.9–3.3% of mid on the nearer expiry (open interest 1,126–8,290) and
  3.1–4.7% on the further one (open interest 46–645, thin at the 20% rung).
- **Depth of the chain.** Among the 15 `SPX` expiries 150 days or more out,
  more than 97% of puts carry a bid out to December 2028. It thins beyond:
  December 2030 has a bid on 18 of 94 puts.

### 2c. SPX (AM) and SPXW (PM)

- `SPX` lists 20 standard expiries, 2026-11-20 to 2031-12-19; `SPXW` lists 40,
  2026-11-16 to 2027-09-30, mostly daily and weekly. On a third Friday both
  roots list the date through 2027-03-19. From 2027-04-16 the standard monthly
  lists on `SPX` only; `SPXW` appears at month ends (2027-03-31, 04-30, 06-30,
  09-30).
- **A standard monthly expiry from 2027-04-16 on lists on `SPX` only**, the
  AM-settled monthly; `SPXW` does not list those dates. A leg on one of them
  can only be `SPX`. The book has no field that says which root a leg is; a
  matcher must check both roots and flag a date on which both list.
- A standard monthly moves off the third Friday when that Friday is an exchange
  holiday: the chain then lists the `SPX` expiry on the Thursday, with no
  `SPX` symbol for the Friday. A matcher must take the date from the symbol,
  not recompute a third Friday.
- A third root, `SPXO`, lists two Wednesdays (2026-11-18, 2026-12-16), 674
  contracts. It was not identified; it must not be matched as `SPX`.

### 2d. Dividend yield by put–call parity

Solved per expiry from call and put mids, `q = −ln((C − P + K·e^(−rT)) / S) / T`,
at the five strikes nearest the forward that quote two-sided, with `r` from the
FRED curve (continuously compounded, interpolated to the expiry) and `T` on 365
days. Median over the five strikes, `SPX` root, in percent:

| Expiry | Days | r | q |
| --- | --- | --- | --- |
| 2026-11-30 (`SPXW`) | 14 | 4.06 | −3.02 |
| 2026-12-18 | 32 | 4.06 | −0.75 |
| 2027-01-15 | 60 | 4.16 | −0.58 |
| 2027-02-19 | 95 | 4.28 | −0.09 |
| 2027-03-19 | 123 | 4.31 | +0.18 |
| 2027-05-21 | 186 | 4.38 | +0.21 |
| 2027-07-16 | 242 | 4.45 | +0.26 |
| 2027-09-17 | 305 | 4.52 | +0.34 |
| 2027-11-19 | 368 | 4.60 | +0.37 |
| 2028-06-16 | 578 | 4.73 | +0.45 |
| 2028-12-15 | 760 | 4.82 | +0.53 |
| 2029-12-21 | 1,131 | 4.86 | +0.53 |
| 2031-12-19 | 1,859 | 4.92 | +0.49 |

- From 60 days out to a year the five strikes of an expiry agree to 0.02 pp,
  and to 0.09 pp beyond; inside 30 days they spread by up to 0.14 pp. Where both
  roots list a date they agree to 0.03 pp.
- **Not stable across expiries**, and not close to the published figure: S&P
  Dow Jones Indices puts the trailing 12-month yield at 1.12% (2026-04-30); a
  third party's weighted indicated yield read 1.60% (2026-07-22). Neither was
  taken on the day of the snapshot.
- What a parity solve measures is the carry between the spot print and the
  options' forward: the dividend yield, any funding spread over Treasuries, and
  any timing gap between the spot and the quotes are in it together and cannot
  be separated from one payload. The short end's large negative values are
  what a small gap looks like when divided by a short `T`.

### 2e. FRED

- **Series.** Eleven exist: `DGS1MO`, `DGS3MO`, `DGS6MO`, `DGS1`, `DGS2`,
  `DGS3`, `DGS5`, `DGS7`, `DGS10`, `DGS20`, `DGS30`. `DGS2MO` and `DGS4MO`
  answer `404`.
- **Lag.** Probed on Monday 2026-11-16 at 20:45 New York, every series' newest
  observation was Friday 2026-11-13: one business day behind. One probe is one
  data point; when Monday's value posts was not measured. Each series' last
  ten rows hold one missing marker, on 2026-11-11 (Veterans Day); the
  provider's `dropna` already skips it.
- **Transport.** `curl` over HTTP/2 with a browser-style User-Agent failed on
  all thirteen requests (a stream error, then a timeout); `requests`, the
  provider's client, answered in 0.4 seconds. The cause was not isolated.
- At the same probe, the CBOE history file the nightly job reads for the SPX
  ended at Friday's close, the figure the chain reports as `prev_day_close`;
  the chain's `current_price` is Monday's.

### 2f. What adoption will change on deploy day

The program report was built twice over a copy of the book, by the digest's
own build path: **A**, the hand-entered inputs as they stand; **B**, the
fetched spot, a solved IV per leg (at B's rate and the unchanged dividend
yield), and the one-year FRED rate as the book's single rate. Both variants
were stamped as reviewed, so provenance does not differ, and the market
environment was one fixed provider at `CACHED` quality for both. The first run
used the shipped example IPS; it was then repeated on the live program state
and policy.

**The result is not recorded here.** A grade, a headline or a roll verdict
moved by a change of inputs is a reading of the operator's own book, and it
was reported to the operator directly. What the doc records is the method and
the standing lesson: adopting measured inputs can change the graded verdicts an
operator reads (compliance rows, roll verdicts, the digest headline), so the
comparison should be rerun on the live book, with the live IPS, before a
source change is deployed. `verdict-diff-reporter` is the agent for it.

What the preview cannot show: how adopted inputs would be stamped (both
variants here were stamped as reviewed), the live IPS's bands, and the real
market environment.

### What the switch does to realized carry

Digest section 4's realized carry is an identity over two boundary marks, both
priced on the `MODEL` basis: the engine at the book's hand-entered inputs. A
mark taken after adopting measured inputs prices the same lots differently with
no trade between the two marks, and the identity books that re-pricing as
carry, with no break named. Three facts frame the fix, all in the code today:

- `MarkBasis` says a mid-market basis would be a new member and a period whose
  marks disagree is refused (`realized_carry` raises). Section 4 then degrades
  to a stated error for any period that spans the switch, since-inception
  included.
- A second opening mark is refused by the history store, so the history cannot
  simply be restarted at the switch.
- Each mark already records the spot, rate, dividend yield and per-leg
  volatility it was priced on.

**Decision for 9b:** the switch itself is not marked: nothing is in
production, so no history spans it, and a new `MarkBasis` member (with every
period across it "not comparable") would be machinery for an event that
does not occur. What does recur is a single option's IV source changing
between two weekly marks (the feed failed, or came back), which re-prices
that option with no trade. Each mark records the IV's origin per option, and
a week whose two marks disagree on any option's origin is flagged in section
4: part of that figure is a re-pricing, not carry. The figure is still
printed, with the caveat.

### Limits

One payload, after the close, on a Monday. The feed is designed as a
once-a-day post-close read, so in-session spreads and the 15-minute delay were
not measured and are out of scope; they would need measuring only if an
intraday read were ever wanted. No second fetch, so the payload's regeneration
cadence is unknown. The book copy used for the legs was a book file from the
local exports directory; the verdict preview was then repeated on a copy of the
live program state and policy, and that result also went to the operator.

## Where the data lives

- **On disk:** the cache folder, `./cache` on the host and `/app/cache` in
  the containers, one JSON file per cache key, each holding `{"value": …,
  "fetched_at": …}`. It is **outside `exports/`**, so vendor payloads never
  ride the offsite backup. Both the `app` and `jobs` containers point at it
  via `DELTADEWA_CACHE_DIR` so a refresh actually warms what the app
  reads. Writes are atomic (a temporary file, then a rename). The one
  chain-derived file under `exports/` is `chain-history/`.
- **Endpoints and credentials:** see
  [yaml-config-guide.md](yaml-config-guide.md#live-market-data). Both
  endpoints are public; no API key is required for the six readings
  above.
