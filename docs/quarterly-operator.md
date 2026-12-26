# Feed-only pricing and the quarterly operator (Batch 9c design note)

**Status: approved design (9c.2, 2026-11-30).** Part A is built (9c.3), and
Part B is built (B1 and B2 in 9c.4, B3 to B9 in 9c.5 and 9c.6);
[As built (9c.3)](#as-built-9c3) and [As built (9c.4)](#as-built-9c4) record
where the build differs, as do those for 9c.5, 9c.6 and 9c.7. It sets how
9c.3 to 9c.6 change the program. Line numbers are at
`69947bd`.

**Inputs.** The 9c.1 orient report (typed-input inventory, seams, vocabulary,
action signals, reductions, and a cold-reader baseline on an invented book);
Review #4's "Usability: the quarterly reader problem" and "Layout for the
quarterly reader"; issue #525; and the decisions below.

**Decided, not reopened here:**

- **Feed only.** Spot, the rate and every held option's IV come from the feed
  only. There is no typed fallback rung. A feed down past its limit keeps
  pricing on the last good value, with its age in sessions, loudly.
- The **dividend yield** stays a typed book value, confirmed quarterly.
- **Overrides** stay, as an emergency tool behind a disclosure on `/design`,
  and are an action-queue item on every surface while active.
- **Cadence:** weekly-light, quarterly-deep. The Monday digest says whether
  anything needs you. The quarterly review takes 30 minutes, unaided.
- The partner reads `/monitor`, the digest **and** `/design`.
- **No new panels.** Each page's default view shows fewer panels after 9c.
- The quarterly checklist lives in this repo's `docs/`, never in the handbook.
- New IPS keys have no code defaults (#474). No backward compatibility:
  `program_state.json` and `ips.yaml` may break, with one RUNBOOK step.
- **Sources:** MarketData.app for the chain; Cboe index CSVs for the VIX term
  structure and SKEW; FRED for VIXCLS and the rate.

**Decided on review of this draft (2026-11-30):**

1. The manual broker-quote form is dropped (A4).
2. `pricing_feed.adopt` and `chain_source` are removed; without the feed the
   program starts unpriced (A1).
3. The Cboe SPX index close stays, as a `/health`-only cross-check (A2).
4. Monte Carlo falls back to a labelled VIX proxy when the chain surface
   cannot give an ATM IV (A5).
5. The migration converts the history files once (A1, A6).
6. The five headline numbers are as B5 lists them.
7. Breach re-arm: a missed review, a band change, a change of direction, or
   a material worsening measured as a share of the band edge (B6).
8. #483 lives in the queue and §7 becomes "Market timing" (B2); MONETIZE is
   Worth a look (B1); #440 merges, dropping the candidate vol dial (B5); the
   VIX label cut-offs move to the IPS unchanged (B8).
9. The B8 example values stand.
10. No issues are filed for the 9c.1 candidates; each is named in the PR that
    fixes it.
11. **One release.** 9c.3 to 9c.6 merge to `main` with no tag and no deploy
    in between; 3.0.0 is cut after 9c.6, so `program_state.json` and
    `ips.yaml` break once, with one RUNBOOK step.
12. This note is the first commit of 9c.3's PR. The partner test runs on the
    host, on a scratch copy of `exports/`, after 9c.6.

**Status: approved 2026-11-30.**

---

# Part A: Feed-only pricing

## What feed-only removes

From the 9c.1 typed-input inventory. REMOVE goes. KEEP stays. REWIRE reads
the priced inputs instead of a typed one.

| Today | Verdict | Where it goes |
|---|---|---|
| Typed spot (`portfolio.spot_price` as saved) | REMOVE | The priced session's spot; an override has its own field |
| Typed risk-free rate | REMOVE | FRED `rate_series` only |
| Per-leg typed IV, `custom_volatility` | REMOVE | Each leg's IV comes from the resolver |
| Book flat volatility (`portfolio.volatility`) | REMOVE | Candidates: the chain surface. Monte Carlo: A5 |
| `MarketParameterStamps` | REMOVE | Only the dividend's confirm date survives, on the dividend itself |
| `OptionPosition.volatility_as_of` | REMOVE | An override carries its own `set_at` |
| `ips.yaml` `pricing_inputs:` | REMOVE | `review.dividend_yield_max_age_days` (B8) |
| `ProgramState.mark_inputs_reviewed` | REMOVE | The review session (B7) |
| `flat_iv_nudge` | REMOVE | No typed legs left to nudge about |
| `LiquidityObservation`, `LiquiditySource.OPERATOR` | REMOVE | Liquidity reads the chain only (A4) |
| `InputOrigin.FALLBACK`, `ENTERED` | REMOVE | The A1 ladder |
| `pricing_feed.adopt`, `chain_source` | REMOVE | Nothing to choose: the feed prices everything |
| Overrides (spot, one option's IV) | KEEP | Moved behind a disclosure (A4) |
| Dividend yield | KEEP | Typed, confirmed at the quarterly review (B7) |

## A1. The resolver's ladder

Each input resolves on its own ladder, top to bottom. An override sits above
all of them.

| Rung | Spot | Rate | One held option's IV | Origin label |
|---|---|---|---|---|
| 0 | the operator's override | none (the rate takes no override) | the operator's override | `OVERRIDE` |
| 1 | today's chain: the index level it was struck at | today's FRED observation | solved from today's close mid | `FETCHED` |
| 2 | the newest earlier session's spot | the newest earlier observation | solved from the newest earlier session in which **this contract** quoted usably | `LAST_GOOD` (n sessions) |
| 3 | — | — | a leg never quoted: solved from **its own opening fill price** | `FILL` |
| 4 | unpriced | unpriced | `UNMEASURED` | `UNMEASURED` |

**Where rung 2 comes from: the chain history, not the cache.** The cache keeps
only the latest two chains and lives outside `exports/`, so a restore or a new
host starts empty (#525's "no last good value" question). The chain history
(`marketdata/chain_history.py`) already records, each session, every held
contract's raw bid, ask and open interest, plus the underlying spot, in
`exports/chain-history/`, which is backed up. 9c.3 adds one `rate` row per
session to the same record. Rung 2 then reads one coherent session: that
session's spot, its rate, and the contract's own quote, solved at that
session's rate and the typed dividend yield. An IV and the rate it was solved
at stay a pair (9b.0).

**Rung 3: a new leg on roll day.** The chain is fetched for the last closed
session, so a leg opened today has no quote until tomorrow's refresh. Its IV is
solved from the `OPEN` fill's price per share, at the trade session's spot and
rate when the history has them, else at today's effective spot and rate. It is
labelled "from your fill, <date>". It hands over to `FETCHED` at the first
session the chain quotes it usably, and that hand-over is a named re-pricing in
realized carry (A6). The fill price is required on every `OPEN` (#446), so in
practice rung 3 always applies to a new leg.

**Rung 4: unpriced, never guessed.**

- An `UNMEASURED` leg is left out of the priced book. Every book-level graded
  row then reads unmeasured ("one leg not priced"), as #433 treats any
  unmeasured row. It never prices on a stand-in number.
- With no spot or no rate at all (a new host before its first refresh), the
  app starts **unpriced**. Pages render a page-level `_unpriced_layout`, on the
  `_no_ips_layout` precedent: the action queue (one "Do this: run the
  refresh" item) and the Market data panel, nothing priced. The digest sends
  the queue alone, so its heartbeat still pings.
- **A resolver fault** (a bug, not a missing feed) retries once on the
  history alone, rung 2 only. If that also fails, the app starts unpriced and
  says why. The typed `all_entered` path goes.

**The limit changes meaning.** Today `max_quote_age_sessions` rejects a value
and drops to the typed one. Feed-only never rejects a value. Past the limit the
value still prices, but the program says **PRICING FEED DOWN (n sessions)**,
marks verdicts stale (A3), and raises a Do-this queue item. A key whose meaning
changes gets a new name: `pricing_feed.feed_down_after_sessions`.

### Signatures (9c.3)

```python
# analysis/pricing_resolution.py
class InputOrigin(StrEnum):
    FETCHED = "FETCHED"
    LAST_GOOD = "LAST_GOOD"
    FILL = "FILL"
    OVERRIDE = "OVERRIDE"
    UNMEASURED = "UNMEASURED"


@dataclass(frozen=True)
class Override:
    value: float
    set_at: datetime  # aware
    reviewed_at: datetime | None


@dataclass(frozen=True)
class BookInputs:  # replaces EnteredInputs
    dividend_yield: float
    spot_override: Override | None
    leg_overrides: Mapping[str, Override]  # by position_id


@dataclass(frozen=True)
class OpeningFill:
    position_id: str
    price_per_share: float
    session: date


@dataclass(frozen=True)
class SessionRecord:  # one session from the chain history
    session: date
    spot: float
    rate: Observation[float] | None
    held: Mapping[ContractKey, ChainQuote]


@dataclass(frozen=True)
class FeedInputs:
    chain: Observation[ChainSnapshot] | None
    rate: Observation[float] | None
    index_spot: Observation[float] | None  # /health cross-check only (A2)
    history: Sequence[SessionRecord]  # newest first, bounded


def read_feed(
    provider: MarketDataProvider, ips_config: IpsConfig, history_dir: Path
) -> FeedInputs: ...


def resolve_pricing_inputs(
    *,
    book: BookInputs,
    legs: Sequence[LegTerms],
    fills: Mapping[str, OpeningFill],
    policy: IpsPricingFeed,
    feed: FeedInputs,
    program_date: date,
    resolved_at: datetime,
) -> ResolvedInputs: ...


@dataclass(frozen=True)
class ResolvedInputs:
    spot: ResolvedValue | None  # None: unpriced
    risk_free_rate: ResolvedValue | None
    dividend_yield: ResolvedValue  # always typed
    legs: Mapping[str, ResolvedValue]
    readings: Mapping[str, ChainReading]
    priced_session: date | None  # the session spot and rate are from
    error: str | None
    resolved_at: datetime
    surface_error: str | None = None

    @property
    def priced(self) -> bool: ...
    @property
    def unmeasured_legs(self) -> frozenset[str]: ...


def sessions_behind(resolution: ResolvedInputs, *, now: datetime) -> int | None:
    """Age of the priced session, at *now*, not at resolved_at (A3)."""


# marketdata/chain_history.py
def append_daily_record(
    snapshot: ChainSnapshot,
    held: Iterable[HeldContract] | None,
    history_dir: Path,
    *,
    rate: Observation[float] | None,
) -> int: ...
def read_recent_sessions(
    history_dir: Path, *, held: Iterable[HeldContract], limit: int
) -> tuple[SessionRecord, ...]: ...
```

### Where the typed fields leave the domain model

The book splits into **what a human records** (the saved book) and **what the
program prices** (the priced portfolio). Today the second is a copy of the
first with fetched values written over it. After 9c the first carries no
market inputs at all, so there is nothing to copy from:

- `persistence` reads and writes a `BookRecord`: positions (contract,
  quantity, entry spot, date and premium, structure tag), underlying quantity,
  symbol, contract size, `dividend_yield: {value, confirmed_at}`,
  `spot_override` and each leg's `volatility_override` (`Override | null`).
- `OptionPortfolio` is built only from a record and a resolution:
  `price_book(record: BookRecord, resolved: ResolvedInputs) -> OptionPortfolio`.
  `ProgramState` keeps the record (saved) and the priced portfolio (never
  saved). This replaces `priced_view`, `apply_resolved_inputs` and
  `is_identity`.
- `OptionPortfolio.volatility`, `set_volatility`, `set_market_params`' spot,
  rate and volatility arguments, `confirm_current_inputs`, `stamps` and
  `OptionPosition.volatility_as_of`, `custom_volatility` and `liquidity` go.

### Removal list (9c.3)

| File:line | What | Action |
|---|---|---|
| `analysis/pricing_resolution.py:113-114, 156-193, 360-372, 419-461, 471-472` | `FALLBACK`, `ENTERED`, `EnteredInputs`, `TypedInUse`, `all_entered`, `typed_in_use`, `_typed` | delete; `BookInputs` replaces `EnteredInputs` |
| `analysis/pricing_resolution.py:518, 548, 669, 784` | the four `FALLBACK` setters | the ladder above |
| `analysis/pricing_resolution.py:510-511, 591-592, 650-651, 728-729, 821-822` | the `adopt` branches | delete |
| `state.py:458` | flat default vol on a new book | delete |
| `state.py:809-865` | `_rebuild_view` typed fault path (847-856) | history-only retry, then unpriced |
| `state.py:1080-1210` | `add_position`, `update_position`, `set_volatility` (no production caller) | delete |
| `state.py:1219-1244` | `set_market_params` spot, rate and vol arguments | dividend only |
| `state.py:1246-1282` | `mark_inputs_reviewed` | delete; B7 replaces it |
| `portfolio/core.py:108, 249-254, 318-350, 693-736` | flat vol default, setters, stamp writers | delete |
| `portfolio/core.py:781-822` | `candidate_vol`'s `BOOK_FLAT` arm | delete; no surface means unmeasured |
| `portfolio/core.py:822-925` | `priced_view`, `confirm_current_inputs` | `price_book` |
| `portfolio/core.py:928-985` | `pin_spot`, `pin_volatility`, unpin | keep, writing `Override` values |
| `portfolio/core.py:987-1034`, `portfolio/liquidity.py` | operator liquidity | delete module |
| `portfolio/stamps.py` | whole module | delete |
| `portfolio/vol_quote.py:67, 70` | `VolOrigin.BOOK_FLAT`, `VolOrigin.OVERRIDE` | delete (#440 removes the candidate vol dial) |
| `portfolio/monte_carlo.py:300` | `self.volatility` | A5 |
| `analysis/provenance.py:65-67, 83-87, 121-123, 336-505, 616-625, 747-801, 851, 897-899` | the hand-entered channel | delete in place. A module split goes cyclic (9c.1 seam report) |
| `analysis/provenance.py:276-296` | `combined_quality` | delete (A3) |
| `analysis/volatility.py:58-72, 210-222`; `analysis/health.py:399-405` | flat-vol fallbacks, custom count, dead regime percentile | delete |
| `analysis/ladder.py:399, 554-575`; `analysis/strike_ladder.py:260`; `analysis/candidate.py:216` | flat-vol shadow book and candidate vol | the candidate surface; unmeasured past it |
| `analysis/liquidity.py:227-320` | operator-vs-fetched precedence | fetched only |
| `ips_config.py:420-465, 469-509, 511-553, 1250-1264, 1272-1313, 1357-1421` | `IpsPricingInputs`, `NO_POLICY_PRICING_INPUTS`, liquidity age, `adopt`, `chain_source` | B8 schema |
| `persistence.py:36-61, 132-201, 315-369, 623-697, 748-840` | market and position keys, stamps, liquidity codecs | `BookRecord` codec |
| `app/input_overrides.py:197-208, 329, 386-393` | `fallback` wording and origin text | rewrite for the Market data panel |
| `app/pages/design/planning/pricing_inputs.py`, `planning/provenance.py`, `planning/liquidity.py` | three panels | one Market data panel (A4) |
| `app/pages/design/book.py:355-374, 445-513` | spot box, review button, liquidity mutator | delete; the dividend moves to Market data |
| `app/pages/monitor.py:158-310, 983, 1198` | spot cross-check (N3) | delete (A2) |
| `app/chrome.py:149-275` | banner wording for typed inputs | one freshness header (A3) |
| `app/factory.py:126-155, 386-412` | `/health` `pricing_inputs` object | the A3 `pricing` block |
| `portfolio/history.py:449-476, 509-540` | `LegMark.volatility_as_of`, `BookMark.spot_as_of` | delete (A6) |

**One-time migration.** `python -m deltadewa.upgrade_to_3` follows the pattern
of the deleted `upgrade_to_2` (dry run, then `--write`, backup to
`exports/upgrade-backup-3.0.0/`, verify by loading, refuse on anything
unreadable):

- `program_state.json`:
  - Drop `spot_price`, `volatility`, `risk_free_rate` and their `_as_of` stamps.
  - `spot_override: true` plus `spot_price` becomes `{value, set_at}`, with
    `set_at` taken from the old spot stamp. `false` becomes `null`.
  - Each position's `volatility`, `custom_volatility`, `volatility_as_of` and
    `liquidity` go. A pinned leg's `volatility_override` becomes
    `{value, set_at}`.
  - `dividend_yield` and its stamp become `{value, confirmed_at}`.
- `exports/history/*.jsonl` marks:
  - Drop `volatility_as_of` and `spot_as_of`.
  - Map `volatility_origin` `ENTERED` and `FALLBACK` to `TYPED`. Both meant a
    human's number priced the leg. `TYPED` is a historical label (A6), never
    produced again.
- `ips.yaml` is the operator's own file. The converter prints the key list to
  change and does not edit it. `ips_config --check` refuses each removed key by
  name and points at RUNBOOK §4.

## A2. One spot

- **Everywhere:** the priced session's spot. That is the chain's index level
  when today's chain prices; otherwise the rung-2 session's spot. `/monitor`'s
  "observed spot" line and its "Not compared" state go. This closes #525's N3.
- **The Cboe SPX index close** is not in the decided source list. It is already
  fetched, and it is the only independent check on the vendor's spot.
  **Recommended:** keep it as a `/health` cross-check only. Report
  `pricing.spot_check: {priced_session, index_session, divergence_pct, warn}`
  against `market_environment.index_spot_divergence_warn_pct`, a renamed key
  because its meaning changes from typed-vs-observed to feed-vs-feed. Pages
  never show it. If you would rather drop it, the cross-check and the key go
  too.
- **A newer close.** When a newer usable chain is cached than the priced one
  (the existing `newer_cached_session`), the freshness header adds one line:
  "A newer close (<date>) is cached; it prices after the app restarts."

## A3. Provenance collapses to one channel

What remains after the hand-entered channel goes (from the 9c.1 seam report):
the feed series (chain, rate, market-environment series), the dividend
confirm, and active overrides.

**#398's two-channel rule is retired.** That rule (`assess_freshness`) alarmed
on a STALE-or-worse fetched channel, or an unconfirmed-or-worse hand channel.
It is replaced by:

> **The feed alarm fires when, and only when, the priced session is more than
> `feed_down_after_sessions` behind, or nothing is priced.**

Two neighbouring cases are not the alarm:

- **The market-environment series** (VIX term structure, SKEW, VIXCLS) past
  their TTL raise a "Worth a look" queue item. They feed the timing verdict,
  which already withholds itself on bad data, not the prices.
- **The dividend's age and active overrides** are review items (B7), never a
  data-quality alarm.

**Age is computed when it is shown, not when the feed was read.** Today the
ledger is frozen at start. When a refresh fails, the app is not restarted, so
its banner and `/health` status keep the start-time age indefinitely (9c.1
agreement item 6). `sessions_behind(resolution, now=...)` is called per
request.

| Surface | Today | After 9c.3 |
|---|---|---|
| Banner (both pages) | worst of ten graded inputs; `n/m reviewed` stamp | **one freshness header:** "Prices from the <session> close." With `n` sessions behind it adds "(n sessions behind)". Past the limit it reads **"PRICING FEED DOWN: prices from the <session> close, n sessions old. Verdicts on this page are marked stale."** |
| `/health` | `status` from the frozen ledger; `pricing_inputs` object | `status: degraded` iff the feed alarm fires, computed per request; `pricing: {priced_session, sessions_behind, limit, legs_by_origin, overrides: [...], dividend_confirmed_at, spot_check}` |
| Digest headline | `STALE DATA — ` prefix on `data_quality_alarm` | `PRICING FEED DOWN (n sessions) — ` prefix on the feed alarm; it composes with the queue headline (B1) |
| Digest §3 "Data quality" | `combined_quality` word plus caveat | the freshness header's sentence, verbatim |
| Verdicts | not marked | when the alarm fires: the compliance strip, every queue item and digest §6 and §7 headers carry "on prices n sessions old" |

`ProvenanceLedger` keeps `market_data`, the feed series entries, `overrides`
and a `dividend` entry. `worst`, `needs_banner`, `combined_quality` and
`assess_freshness`'s hand arm go. `Freshness` (FRESH, AGING, UNKNOWN, MISSING)
goes: a feed series is graded in sessions, the dividend by its review date.

## A4. The Market data panel

One `/design` panel replaces **Pricing inputs**, **Pricing input provenance**
and the **Liquidity check**. `/monitor` shows a read-only copy, collapsed.

**Heading line (B4 house style):** "What is the book priced on? The
<session> close, for every input."

**One row per held option:**

| Column | Content |
|---|---|
| Leg | as the Positions table names it, with its structure tag |
| IV | the IV that prices it |
| From | Fetched · Last good, n sessions · From your fill, <date> · Override · Not measured |
| Bid / ask (mid) | the quote it was solved from |
| Spread | % of mid, graded against `liquidity.spread_warn_pct`: OK or Wide |
| Open interest | graded against `liquidity.open_interest_min` when set: OK or Thin |
| Volume | as quoted |
| Flags | in words: "no bid", "spread too wide", "not listed" (never raw codes) |

**Three book rows:** spot (session, chain index level), rate (series,
observation date, the continuous rate), dividend yield ("your value, confirmed
<date>, due <date>").

**Override disclosure:** a closed `<details>` at the bottom, titled "Emergency
override: use only when the feed's number is wrong". It holds the existing
review-then-confirm forms for spot and one option's IV, and keeps the
`override_warn_vol_points` warning. While an override is active, its row shows
"Override, set n days ago; the feed says <figure>", and the queue carries it
(B1).

**The manual broker-quote form goes (recommended: yes).** The chain gives
every held leg a daily bid, ask and open interest. The operator quote only
duplicated that, and the review found it never used. Depth and stress-time
widening stay unmeasured, as a footnote says. #504's "quote due" cell goes
with it.

## A5. Monte Carlo and the other flat-volatility readers

| Reader | Replacement | Label |
|---|---|---|
| Monte Carlo diffusion (`monte_carlo.py:300`) | the chain's at-the-money IV at the simulation horizon, from the same candidate surface (`candidate_vol(strike=spot, maturity=horizon)`) | "ATM IV, <horizon> out, from the <session> close" |
| Monte Carlo, no usable surface | VIXCLS, the latest FRED observation | "VIX as a 30-day proxy; the chain is unavailable" |
| Candidates (sizing, ladder, roll targets) | the candidate surface, built from the newest cached chain, labelled with its age | as today, plus "n sessions old" |
| Candidates, no chain at all | unmeasured (#521's rule, extended) | "not priced: no chain" |
| `calculate_portfolio_avg_volatility`, an empty book | `None` | not shown |
| `calculate_vol_regime_percentile` | delete (no production caller) | |

Monte Carlo is exploration only; no verdict reads it. A labelled VIX proxy is
better than an empty chart there, and it is the one place a proxy is allowed.

## A6. History

- **`MarkBasis` stays `MODEL`.** #510 closed as superseded: the basis is "the
  engine at an IV", and each leg's IV source is recorded per leg.
- `LegMark.volatility_origin` takes `FETCHED`, `LAST_GOOD`, `FILL`, `OVERRIDE`
  or `UNMEASURED`. Historical marks may read `TYPED` (A1 migration).
  `volatility_as_of` goes.
- New on `LegMark`: `quote_session: date | None`, the session the IV was
  solved from. New on `BookMark`: `priced_session` and `sessions_behind`.
  `spot_as_of` goes.
- **A mark on last-good prices is still a mark.** The weekly mark is taken as
  usual. Digest §4 says "marked on prices n sessions old" when it was past the
  limit. Realized carry treats `FETCHED` and `LAST_GOOD` as one source:
  serving yesterday's quote is not a change of source.
- **A leg marked from its fill** reads `FILL`. Its hand-over to `FETCHED` is
  named in realized carry as a re-pricing with no trade, like today's "IV
  changed source", never booked silently as carry.
- An `UNMEASURED` leg is marked at nothing, and the period it bounds is "not
  reconcilable: <leg> not priced", the existing break rule.
- Two new history records (B6, B7): `BreachDecision` and `ReviewRecord`, in
  `exports/history/` under the #496 lock.

## A7. What feed-only makes moot

| Item | Moot? | What happens |
|---|---|---|
| #515.1 duplicated override label | rewritten | the Market data panel has one "From" column; the detail line moves to the override row |
| #515.2 crash-scenario sentence | half | the hand-entered branch goes; the fetched branch is reworded in B4 |
| #515.3 raw enum in the ladder | half | `BOOK_FLAT` and the candidate `OVERRIDE` go; `between_expiries` still needs prose (B4) |
| #515.4 date-only as-of a day early | no | must land in 9c.3: the freshness header prints exactly such a date |
| #493 (five items) | no | B4 |
| #505.5 "0/8 vs 9 inputs" | **yes** | no input count survives |
| #505.1-4 | no | B4, B5 |
| #504 "in its roll window" | **yes** | the quote-due cell goes with the broker-quote form (A4) |
| #474 | no | B8 disposes of each row |
| Provenance code | mostly | A3: what remains is the feed series, the dividend and overrides |
| IPS | partly | `pricing_inputs:` and four keys go, one is renamed (B8) |

---

# As built (9c.3)

Where Part A was built differently from the text above. Nothing here reopens
a decision.

**Added**

- `InputOrigin.EXPIRED`: a lot at or past expiry is priced at intrinsic
  value, which no volatility changes, so it is neither unmeasured nor fetched.
- A change is repriced before it is saved, so a failed save cannot leave the
  record and the pages naming different lots.
- `strike_for_delta` searches only the strikes the candidate surface can
  price. Its old bracket reached past a typical chain, which would have left
  the whole strike grid unmeasured on real data.

**Changed**

- The weekly snapshot's keys are renamed, not reused: `data_quality` to
  `market_readings_quality` and `data_quality_alarm` to `feed_alarm` (a
  changed meaning takes a new name). The converter writes both as null.
  `within_budget` may be unmeasured.
- Digest §3 has "Data quality" (the freshness line) and a "Market readings"
  row; its caveat shows only on the alarm.
- `ResolvedInputs.dividend_yield` is a plain number: it has no origin to
  carry.
- An active override is said in its own Market data row. The list under the
  tables keeps only an override no row can show.
- `/monitor`'s collapsed Market data summary is the panel's heading line.
- Ages are worked out when a page or `/health` is built, and no label fixed
  at start states one. When the rate is what is old, the alarm, the header
  and the verdict mark name it ("on a rate n sessions old"): A3 worded only
  the close.
- With no compliance row measured, the strip says nothing could be checked.
- With no chain cached or recorded at all, so that only an override spot
  prices the book, the alarm fires: "PRICING FEED DOWN (no chain)". A3 gave
  no rule for a book with no priced session.
- Monte Carlo's VIX label says whether the chain is missing or only cannot
  price at the money at that horizon.
- A1's "every book-level graded row reads unmeasured" covers the net delta,
  theta and gamma triggers and the monetization schedule too. Expiry, rally
  since entry and the convexity cliff need no price and count the unpriced
  lot; the per-lot panels name it. The weekly snapshot gains
  `unpriced_lots`, so that a week-over-week change can say a lot was left
  out. What happens to ungraded totals is decision 1 below.

**Kept, and worth knowing**

- A history session with no rate row, as every 2.x one is, is solved at
  today's rate when its quote prices a lot. A later refresh of the same
  session adds the row.

**Decided while building (approved 2026-12-01)**

1. **Totals while a lot is unpriced.** `/monitor` and the digest show no
   whole-book figure; lot-by-lot rows stay. `/design` keeps ungraded totals,
   and each panel names what it leaves out. A partial total can err either
   way, flattering when the lot left out is a short put, and the reader of
   those two surfaces acts on it. The running theta total starts again after
   such a week.
2. **No chain anywhere.** The feed alarm fires, as "no chain". A3 gave no
   rule for a book with no priced session.
3. **Only the rate is old.** The same limit raises the same alarm, which
   names the rate. A longer limit for the rate is the follow-up if this
   proves noisy.
4. **Roll cost where the chain cannot price the new strike.** Not measured,
   with the reason. It had fallen back to the held lot's IV, which on a
   skewed chain misstates the cost badly. This replaces A5's "as today" for
   roll targets.
5. **A lot on an old quote among newer prices.** A1 alarms on any value past
   the limit and A3 on the priced session alone; the build followed A3, so
   such a lot was said only on the Market data panel. It now has its own
   warning: the header and digest §3, the verdict marks, and a count on
   `/health`, which stays `ok`. It is not the feed alarm: one thinly quoted
   lot would hold that up for weeks and hide a real outage. 9c.4's queue
   carries it as a stale item.

**Removed earlier or in addition**

- The sizing workbench's volatility dial and the `vol=` parameters (B5 placed
  this with #440 in 9c.5), `strike_for_delta`'s included.
- The strike candidates' rung quote table, the CSV export, the compliance
  strip's market-data caveat (the `/design` compliance panel no longer reads
  the market environment) and the ladder composer's per-leg volatility
  warning (its basis note is now unconditional).

**Not yet there**

- The action queue was 9c.4, and is built: see [As built (9c.4)](#as-built-9c4).

---

# Part B: The quarterly reading layer

## B1. The action queue

One pure builder in `analysis/`. `/monitor`, `/design` and the digest render
its output, and the digest subject is its headline. Nothing else on any
surface says "do this".

```python
# analysis/action_queue.py
class Level(StrEnum):
    NOTHING = "Nothing needs you"
    LOOK = "Worth a look"
    DO = "Do this"


class ItemSource(StrEnum):
    FEED = "feed"
    BREACH = "breach"
    ROLL = "roll"
    EXPIRY = "expiry"
    OVERRIDE = "override"
    DIVIDEND = "dividend"
    REVIEW = "review"
    TIMING = "timing"
    CLIFF = "cliff"
    TRIGGER = "trigger"
    MEASURE = "measure"
    MARKET = "market"


@dataclass(frozen=True)
class ActionItem:
    key: str  # dedup key, e.g. "roll:tranche-1", "breach:vega"
    level: Level
    what: str  # verdict first: "Roll the nearer tranche"
    why: str  # one clause, the reason
    by: date | None  # deadline, a program date
    since: date | None  # when the condition began
    weeks: int | None  # consecutive weekly snapshots, when known
    how: str  # "what doing this looks like", one sentence
    source: ItemSource
    where: str  # /design anchor id the item links to
    stale: bool  # rests on prices past the feed limit
    decision: BreachDecision | None = None  # B6


@dataclass(frozen=True)
class ActionQueue:
    items: tuple[ActionItem, ...]  # ranked
    feed_alarm: FeedAlarm | None  # PRICING FEED DOWN, n sessions

    def headline(self) -> str: ...
    def top(self, level: Level) -> tuple[ActionItem, ...]: ...


@dataclass(frozen=True)
class QueueInputs:
    resolution: ResolvedInputs
    roll_records: Sequence[RollStatusRecord]
    leg_actions: Mapping[str, LegAction]  # roll_planner.leg_action
    roll_plan: RollPlan
    compliance: IpsComplianceSection
    decision: DecisionResult
    runs: Mapping[str, Run]  # analysis/runs.py (below)
    decisions: Sequence[BreachDecision]
    unsettled: Sequence[UnsettledLot]
    cliff: CliffReading | None
    triggers: HedgeTriggerSet
    monetization: MonetizationPlan
    market_env: MarketEnvironment
    review: ReviewState  # dividend and override ages


def build_action_queue(
    inputs: QueueInputs, *, policy: IpsConfig, as_of: date, now: datetime
) -> ActionQueue: ...
```

`standing_breaches` and `standing_roll_now` move from `reporting/` to
`analysis/runs.py` (pure, over snapshot records), so `analysis/` never imports
`reporting/`. The pages read the snapshot history read-only through the same
function. Runs are keyed per **item key** (`breach:<metric>`,
`roll:<position_id or structure>`), which fixes 9c.1's invalid reduction: today
two expiries at one strike share one ROLL NOW run.

### Sources

| Source | Do this | Worth a look | Nothing needs you |
|---|---|---|---|
| Feed | past `feed_down_after_sessions`; nothing priced | a leg `UNMEASURED` | fetched, or last good inside the limit |
| Market-environment series | | past their TTL | fresh |
| Compliance row FAIL | weeks 1 to N-1 "BREACH"; from week N "DECISION NEEDED" (B6) | | accepted: one quiet line, B6 |
| Compliance row unmeasured | | INCOMPLETE, unless the feed item explains it | |
| Roll | ROLL NOW; EXPIRED and unsettled (an EXPIRY item) | ROLL BY (with its date); DELAY; REVIEW | ON BREACH; CHECKED; HOLD; MONITOR |
| Short put whose own trigger fired, with no plan (#495) | | "no standalone roll: decide with its structure" | |
| Decision verdict | attached to the breach item it explains (B2) | MONETIZE with no breach | MAINTAIN with no breach |
| Convexity cliff | | runway at or under `cliff_review_days`, deadline = cliff date | outside |
| Hedge triggers | | delta-ratio or gamma ACTION | OK, MONITOR. Theta, expiry and rally duplicate carry and roll, so they are never queued |
| Override | active past `review.override_max_age_days` | active | |
| Dividend | past the review interval plus grace | inside the review window | |
| Quarterly review | overdue | due within the window | done |

### Dedup

1. One item per key.
2. The feed item subsumes every unmeasured row and stale item it causes.
3. Legs of one structure roll as one item, keyed by the structure tag.
4. The decision verdict joins the breach item it explains (B2); it is never a
   second item.
5. A cliff item whose tranche already has a roll item due on or before the
   cliff date becomes that roll item's `why`.
6. Unsettled lots merge per expiry date.
7. Monetization steps that fire join the MONETIZE item.

### Ranking

1. Level: Do this, then Worth a look, then Nothing.
2. Inside a level, the feed item first: everything else rests on it.
3. Then source precedence, carrying #472's order into the queue: breach
   (DECISION NEEDED, then BREACH), unmeasured, ROLL NOW and expiry, override,
   dividend and review, then the rest.
4. Then deadline, soonest first, with no deadline last.
5. Then weeks, longest first.
6. Then key, so the order is deterministic.

### Headline and subject

```
[PRICING FEED DOWN (n sessions) — ]<LEVEL>: <top item's what>[ (+k more)]
```

For example, with invented items:

- "DO THIS: Decide on vega sufficiency, out of policy 6th week (+2 more)"
- "WORTH A LOOK: Roll the nearer tranche by <date>"
- "NOTHING NEEDS YOU"

- **#472 stays true.** A standing ROLL NOW is Do this and outranks every
  crossing. ROLL BY, DELAY and CHECKED never make Do this.
- **#492 is settled.** Each breach is its own item with its own run. The
  headline names the top-ranked breach and its own week, never a `min` over
  several. "(+k more)" says the rest exist; each is listed with its week
  underneath.
- **#494 is settled: MONETIZE counts, as Worth a look.** It is a judgement
  call the operator may decline, so it never makes Do this. A digest whose §7
  says MONETIZE can no longer carry a subject that claims nothing needs doing.
  "NO ACTION" is retired; "NOTHING NEEDS YOU" is printed only when the queue
  holds no Do-this and no Worth-a-look item.
- Crossings ("what changed") leave the headline. They become a body section
  under the queue.

## B2. #483 (option 3) lives in the queue, not in `decision_matrix`

**Recommendation: the queue.** Reasons:

1. **`decision_matrix` stays the handbook's Part X.2 table** (adequacy × cost ×
   gains). #483 question 2 notes that feeding vega or carry in would extend the
   handbook's matrix, not implement it. The queue is this program's own layer,
   so the extension is ours, stated here, with no handbook change first.
2. **The queue already holds every compliance row and the verdict.** Combining
   them there is one function with one referee. Doing it in `decision_matrix`
   would add a second reader of compliance (#298's rule: one compliance
   definition, read, never regraded).
3. The verdict stays testable alone, and the #465 `not_covered` machinery
   goes: the queue says what needs doing for the whole program, and §7 is
   relabelled **"Market timing (convexity × cost × gains)"**, so MAINTAIN
   there reads as what it is.

**The rule.** `combine_verdict(rows, decision) -> tuple[ActionItem, ...]`:

| Step | Rule |
|---|---|
| 1 | Each **failing** banded row gets a direction. Convexity below: ADD. Convexity above: REDUCE. Vega below: ADD. Vega above: REDUCE. Carry over budget: REDUCE. |
| 2 | **Unmeasured rows never vote** (#433). They are INCOMPLETE items of their own. |
| 3 | No failing rows: MONETIZE is a Worth-a-look item; MAINTAIN, BUY and AVOID add nothing. BUY and AVOID need convexity below, which is a failing row. |
| 4 | All failing rows point **the same way**: **one** Do-this item naming every row. "Reduce the hedge: over the carry budget and above the convexity band; trimming fixes both." The market verdict supplies the *how*: MONETIZE becomes "sell into strength"; MAINTAIN (no gains) becomes "trim at the next roll rather than sell now"; AVOID becomes "wait for cheaper protection, then add". |
| 5 | Failing rows point **opposite ways**: **one** DECISION NEEDED item, at once, without waiting for the week-N escalation. "This structure cannot satisfy both bands: <row> wants more hedge, <row> wants less. Act on one, restructure, or amend a band." No precedence chooses silently. |
| 6 | A program-level MAINTAIN is never printed while any banded row fails (#483's acceptance). |

**The named case, convexity OVER with carry FAIL:** both say REDUCE, so step 4
gives one item: "Reduce the hedge: above the convexity band and over the carry
budget." With gains available the *how* is MONETIZE's; without, it is "trim
at the next roll". 9c.1 found §6 saying "consider trimming" beside §7's
"hold". Both now read the one item.

**The conflicting case, convexity UNDER with carry FAIL:** ADD against REDUCE,
so step 5 applies. This is the review's vega-versus-structure question,
surfaced as a decision instead of a contradiction.

**Before shipping:** run `verdict-diff-reporter` over the digest history
(#483 acceptance). It runs on the host, and its table stays out of tracked
text.

## B3. Three-level language

Every word on every surface rolls up to **Nothing needs you / Worth a look /
Do this**. Detail tables keep the precise words. One shared legend, defined
once (`app/legend.py`), is used in the page header and the digest footer:

> **Do this** — something needs a decision or an action, by the date shown.
> **Worth a look** — something changed or is coming due; no action required yet.
> **Nothing needs you** — everything is inside policy and priced on current data.

**Mapping (word → level):**

| Family | Do this | Worth a look | Nothing needs you |
|---|---|---|---|
| Roll verdict and action | ROLL NOW; EXPIRED unsettled | ROLL BY; DELAY; REVIEW; ROLL with no plan | ON BREACH; CHECKED; HOLD; MONITOR |
| Compliance | FAIL (BREACH, DECISION NEEDED) | INCOMPLETE | PASS; accepted |
| Market timing | | MONETIZE (no breach); INSUFFICIENT DATA (not feed-caused) | MAINTAIN |
| Feed | PRICING FEED DOWN; not priced | a leg not measured; market series stale | fetched; last good inside the limit |
| Override | past its age | active | |
| Dividend and review | overdue | due | confirmed |
| Hedge triggers (detail only) | | ACTION | OK; MONITOR |
| Cliff | | runway under the review line | outside |

**Collisions resolved (9c.1 vocabulary audit):**

| Collision | Resolution |
|---|---|
| **REVIEW**: roll verdict, aging bucket, cliff word | REVIEW means only the roll verdict. Aging buckets print day ranges ("under 7 days", "inside the roll window"). The cliff prints "runway n days" with its level. |
| **URGENT**: aging bucket and cliff | retired; both use day counts and the level |
| **STALE**: fetched cache and typed input | fetched data only; the typed sense goes with A3 |
| **STATIC**: synthetic data and an unconfirmed input | synthetic only; the merge goes with A3 |
| **UNAVAILABLE**: provider empty and metric unmeasurable | provider only; `TriggerStatus.UNAVAILABLE` becomes "not measured" |
| **FALLBACK** (two senses) | retired |
| **OVERRIDE**: book and candidate | book only; the candidate vol dial goes with #440 |
| **ACTION**: digest prefix and trigger reading | the prefix is retired (B1); the trigger word stays in its table |
| **LOW**: VIX regime and open interest | open interest prints "thin" |
| **Decision / Decisions** | `/monitor`'s "Decisions" becomes "Roll status"; §7 becomes "Market timing" |
| **N/A, n/a, —, HOLD** for no action | "—" means nothing to show; "not measured" means could not measure; HOLD is not printed at page level (#473's HOLD divergence: the plan prints HOLD and other surfaces print nothing) |

A registry test fails when any status enum member has no level and no legend
row.

## B4. Verdict first, and the house style

**The rule:** every panel's first line is the question it answers, then the
answer. "Do any legs need rolling? Yes: the nearer tranche, by <date>." The
reasoning follows once, and the details sit behind a disclosure or a
footnote.

**Rewrite list:**

| Source | Item | Rewrite |
|---|---|---|
| #473.1 | "no roll" beside ROLL BY | name the deciding trigger: "the time trigger decides this leg" |
| #473.2 | "never disagree" | say the plan excludes some graded legs, and why |
| #473.3 | band bars: book convexity on each leg; colliding labels | label "book-level"; put the axis labels at the band edges only |
| #473.4 | `$-0.00` | sign before the currency symbol; negative zero prints 0 |
| #493.1-3 | carry, rally and DELAY readings round onto their edges | `display_graded` precision rule; an edge test per site |
| #493.4 | §6 vega row without a denominator | "% of total portfolio value per +10 vol points" |
| #493.5 | missing convexity policy called a data-quality withholding | the rationale says "no convexity band is loaded" |
| #495 | short put graded ROLL shows the badge with no action | the queue's "no standalone roll" item; the badge carries the plan's reason on all three surfaces |
| #505.1 | Reason hint stretches the trade forms | hint below the radio row, full width |
| #505.2 | "Recorded" with no zone | program zone, named in the header |
| #505.3 | no Structure column | add it to Positions (data already on the position) |
| #505.4 | "53th" | `format_ordinal` |
| #515.2 | crash-scenario sentence | "The shocks below move from the <session> close." |
| #515.3 | `between_expiries` | the sizing panel's prose label, from one map |
| #515.4 | date-only reading a day early | print a date-only reading as its date (9c.3, because of the header) |
| 9c.1 | two roll costs for one leg | "this leg alone" beside "the structure, netted" |
| 9c.1 | "No action required: every trigger is inside its band" beside a carry FAIL | the trigger panel defers: "Triggers only; see the queue for the program" |
| 9c.1 | "All inputs current" beside CACHED | retired with the provenance panel; the header says the session |
| 9c.1 | "Premium paid" counting long legs only | label it "put premium paid (long legs)" |
| 9c.1 | the rally paragraph's triple negation | "Checked: no roll needed. A rally triggered a check; the protection target is still met." |

## B5. Layouts

**`/monitor`, default view, top to bottom:**

1. **The freshness header** (A3), one line, in the chrome.
2. **The action queue**, then "Where the program stands": the five headline
   numbers and the compliance strip. This block replaces the Compliance panel
   in place, so no panel is added. *(12b.1 replaced this with five cards and
   a market line; the strip and the five numbers are gone from `/monitor`.)*
3. Collapsed: Crash scenario, Roll status (was "Decisions"), Position detail,
   Market data.

**The five headline numbers** (the strip's three graded bands are not
repeated):

| # | Number | Answers |
|---|---|---|
| 1 | Hedge gain at the IPS crash shock, $ | what the protection is worth |
| 2 | Offset ratio at the IPS crash shock | how much of the underlying's loss it covers |
| 3 | Annual carry, $ per year | what it costs to hold |
| 4 | Realized cost since inception, $ ("not yet measurable" until two marks) | what it has cost (cold-reader step 6) |
| 5 | Days to the next roll date ("none due") | when the next decision lands |

**Panels in the default view:** 5 today, 1 after (the standing block; the
rest collapsed).

**`/design`, default view:**

1. The freshness header, the queue, and the legend line (the queue block is
   shared with `/monitor`, so it is not a new panel).
2. The **BOOK**, **PLANNING** and **EXPLORATION** zones, each a `<details>`,
   **closed by default**. The exception: a zone holding the target of a
   Do-this or Worth-a-look item renders open. That is decided server-side
   from the queue, with no `assets/*.js` (the #357 constraint).
3. **Panels:** 26 today. 9c.3 merges three into Market data (−2). #440 merges
   the Sizing workbench into the Ladder composer (−1). That leaves 23, with
   none open by default unless the queue points into its zone.

**#440: merge (recommended), on partner-readability grounds.** A partner who
opens `/design` should meet one place that answers "what would a new ladder
look like", not two panels whose results differ by a sizing basis. The
one-rung ladder already equals `size_hedge` (pinned).

- The vega-sufficiency block moves into the composer's scorecard.
- The vol-override dial is **dropped**: feed-only prices candidates on the
  chain surface, and an override is for held legs only. `VolOrigin.OVERRIDE`
  goes with it.
- The sizing seed (`_DEFAULT_SIZING_PCT_OTM`) goes too: the composer seeds from
  `strike_ladder:` or the book (#474 row).
- `docs/part-x-coverage.md`'s Part X #4 row moves with the block.

**Digest, top to bottom:**

1. The subject, which is the queue headline.
2. The queue (each item with *by*, *since* and *how*).
3. The five numbers and the strip.
4. What changed (crossings).
5. §1 to §7 as today.
6. The glossary footer, which gains the legend.

## B6. Breach escalation, for any banded metric

| Week of the run | Queue item | Subject |
|---|---|---|
| 1 to N-1 | Do this: "BREACH: <metric> out of policy (<k>th week)", with the B2 *how* | as the headline |
| N and on, undecided | Do this: **"DECISION NEEDED: <metric>, act or amend the band"** | as the headline |
| Decided ACCEPT | **Nothing needs you**: "<metric> outside its band, accepted <date>; review quarterly" (quiet; not in the subject) | |
| Decided ACT | Do this, quiet until the operator's own *by* date, then loud | |
| Decided AMEND | Do this until the band in `ips.yaml` changes; the re-grade then clears it | |

N is `breach_escalation.decision_needed_after_weeks`, an IPS key with no code
default. B2's step 5 conflicts skip straight to DECISION NEEDED.

The DECISION NEEDED item spells out both options in its *how*:

- **Act:** the B2 direction. "Add vega: the ladder composer shows what a
  longer-dated rung would add."
- **Amend:** "Change `<band key>` in `ips.yaml` with a written rationale. A band
  this book cannot reach is the #241 lesson."
- **Accept:** "Record that you accept it until the next quarterly review."

**The recorded decision** follows SECURITY.md's #245 accepted-risk pattern
(what was decided, when, why, and when to revisit):

```python
# portfolio/history.py
class BreachChoice(StrEnum):
    ACCEPT = "ACCEPT"
    ACT = "ACT"
    AMEND = "AMEND"


class BreachDirection(StrEnum):
    BELOW = "BELOW"
    ABOVE = "ABOVE"


@dataclass(frozen=True)
class BreachDecision:
    decision_id: str
    metric: str  # the compliance row's name
    direction: BreachDirection  # which edge was accepted (re-arm rule 3)
    choice: BreachChoice
    decided_at: datetime  # aware
    written_by: str  # process label (#355)
    reason: str  # required, non-empty
    revisit_if: str  # required: "the vega band changes", ...
    review_by: date  # the next quarterly review
    act_by: date | None  # ACT only
    band_at_decision: tuple[float | None, float | None]
    reading_at_decision: float
    supersedes: str | None


# history_store.py
def append_decision(self, decision: BreachDecision) -> None: ...  # #496 lock
def load_decisions(self) -> tuple[BreachDecision, ...]: ...
```

Decisions are journaled in `exports/history/decisions.jsonl`: append-only,
backed up, never edited. A new decision supersedes the old one by id. They are
recorded only through the review session (B7), never from a page callback of
their own.

**Re-arming.** An accepted (or ACT) decision lapses, and the item returns to
DECISION NEEDED, when any of these holds:

1. **Review missed:** `review_by` passes without a quarterly review
   re-confirming it.
2. **Band changed:** the band in `ips.yaml` differs from `band_at_decision`.
   This is also how an AMEND decision closes.
3. **Direction changed:** the metric now breaches the other edge. A decision
   records its `direction`, below the floor or above the ceiling; the other
   side is a breach that was never accepted.
4. **Materially worse:** the reading has moved further outside the band than
   it was at the decision by more than
   `breach_escalation.rearm_worsening_pct_of_edge` percent of the edge value.
   With invented figures and 25%: accepted at a reading below a 10% floor, it
   re-arms once it is a further 2.5 points below that reading.

An ACT decision also re-arms, loudly, when `act_by` passes and the metric
still fails.

Rules 3 and 4 are evaluated on the weekly snapshot only, never per page load.
So the pages and the digest agree, and a mid-week wobble cannot re-arm.

**Not re-arming, on purpose:**

- *The metric passes and then fails again on the same side.* A metric near its
  edge can flip weekly (#436's 0.1-point flip at the convexity floor). Rule 1
  already guarantees a look within the quarter.
- *A market event such as a HIGH VIX regime.* It would fire when the operator
  is busiest, and the queue already carries market items.

## B7. The review session

**One form, one confirm.** It lives in the queue block on `/design`, as a
disclosure titled "Quarterly review (due <date>)", which the REVIEW queue item
links to. It is not a panel.

| Section | Shows | The operator chooses |
|---|---|---|
| Dividend yield | your value, confirmed <date>; where to check it (S&P DJI's published figure) | confirm as is, or a new value |
| Active overrides | each with its age and the feed's figure | keep or clear, each |
| Breaches | each at DECISION NEEDED, and each accepted decision due for review | ACCEPT, ACT (with a date) or AMEND, plus a reason and a "revisit if" |
| Confirm | one button, with review-then-confirm like every destructive op | |

```python
# state.py
@dataclass(frozen=True)
class ReviewSubmission:
    dividend_yield: float
    keep_overrides: frozenset[str]  # override keys kept
    decisions: tuple[BreachDecisionDraft, ...]


def record_review(
    self, submission: ReviewSubmission, *, confirm: bool
) -> ReviewRecord: ...
```

**What it stamps:**

- `dividend_yield.confirmed_at = now`, and the new value if changed.
- Each kept override's `reviewed_at = now`. Cleared overrides are removed.

**What it journals:** one `ReviewRecord` (`reviewed_at`, `written_by`, the
dividend before and after, overrides kept and cleared, decision ids) plus one
`BreachDecision` per decided breach.

**Order:** mutate, journal, save (CLAUDE.md). A journal failure reverts the
mutation, as the trade forms do.

## B8. Policy retune and the IPS schema diff

```yaml
# REMOVED
pricing_inputs:                       # whole section
  spot_max_age_days, volatility_max_age_days,
  risk_free_rate_max_age_days, dividend_yield_max_age_days
pricing_feed:
  adopt                               # feed-only: nothing to choose
  chain_source                        # MarketData.app is the source
  max_quote_age_sessions              # renamed, meaning changed (below)
liquidity:
  observation_max_age_days            # no operator quotes
market_environment:
  spot_divergence_warn_pct            # renamed, meaning changed (A2)

# pricing_feed is now REQUIRED (no section, no program)
pricing_feed:
  rate_series: DGS1                   # unchanged
  feed_down_after_sessions: 3         # NEW NAME. Past this: PRICING FEED
                                      # DOWN, verdicts marked stale; prices
                                      # still on the last good session
  max_spread_pct: 25.0                # unchanged
  override_warn_vol_points: 2.0       # unchanged

# NEW, required, no code defaults
review:
  interval_days: 91                   # the quarterly review falls due
  grace_days: 14                      # Worth a look inside the window,
                                      # Do this past interval + grace
  dividend_yield_max_age_days: 105    # confirmed at the review
  override_max_age_days: 7            # an emergency tool: Do this past it
breach_escalation:
  decision_needed_after_weeks: 3      # BREACH to DECISION NEEDED
  rearm_worsening_pct_of_edge: 25.0   # re-arm when the reading is this % of
                                      # the band edge worse than at the
                                      # decision (B6 rule 4)

market_environment:
  index_spot_divergence_warn_pct: 2.0 # /health feed-vs-index check (A2)

# #474 rows made required (values as the example sets them today)
triggers:
  roll_review_buffer: 1.5
convexity:
  cliff_threshold_days: 150
  cliff_review_days: 90
  cliff_urgent_days: 30
market_environment:
  vix_label_low_pct: 25.0
  vix_label_high_pct: 75.0
```

Every value above is an **EXAMPLE VALUE** for `config/ips.example.yaml` and
`examples/ips/ips_default.yaml`. None is a code default.

**#474, row by row:**

| Row | Disposition |
|---|---|
| `roll_review_buffer` (`ips_config.py:681, 962`) | to IPS, required; both defaults deleted |
| Cliff threshold, review and urgent days (`ips_config.py:140-142, 297-299`) | to IPS, required; the defaults go, and the code-vs-example disagreement with them |
| Vega band | **already done**: `vega.sufficiency_min_pct` and `_max_pct` are required (`ips_config.py:1233-1246`); close the row |
| VIX label quartiles (`market_environment.py:212-213`) | to IPS, required. Moving them keeps every reading unchanged; re-cutting them is a separate decision |
| Sizing OTM seed (`sizing.py:64`) | deleted with #440 (B5) |
| Digest noise floors (`weekly_snapshot.py:28-31`) | stay as documented **presentation** constants. They decide only which crossings get a line in the body, never a queue item or a grade. The docstring says so |

## B9. The quarterly checklist (`docs/quarterly-review.md`, built in 9c.6)

About 30 minutes, unaided, ending in the review-session confirm:

1. **Read the last Monday digest's subject.** It says Do this, Worth a look or
   Nothing needs you. (2 min)
2. **Open `/monitor`.** Check the freshness header says prices are from the
   last close. If it says PRICING FEED DOWN, follow RUNBOOK §9 first. (2 min)
3. **Read the queue.** Note each Do-this item and its date. (4 min)
4. **Read the five numbers and the strip.** For a band out of policy, note
   since when. (3 min)
5. **For each roll item**, follow its link to `/design`'s Roll plan and read
   the target and cost. Decide, or note the date you will. (7 min)
6. **For each DECISION NEEDED item**, read its three options. (4 min)
7. **Open the Quarterly review form.** Confirm the dividend yield against the
   published figure. Keep or clear each override. Record each breach decision
   with a reason. (6 min)
8. **Confirm once.** The queue should then show only what you chose to keep.
   (2 min)

## B10. Acceptance

**Cold reader.**

- The invented 9c.1 baseline book was net short. Its tranche-two short put
  outweighed the spread's long leg, which is why the reader saw a negative
  hedge gain.
  The offset ratio's sign is correct (`analysis/monitor_scenario.py:176`), so
  the book was not realistic.
- **Re-baseline before 9c.3** on a realistic invented book: an invented
  18-month put spread plus an invented outright put tranche, with at least six
  weekly snapshots (so "for how long" is answerable).
- Produce four dumps (`tests/cold_read.py`): feed healthy, feed down (chain
  four sessions old, refresh failing), one override active, and the day after
  a recorded time roll.
- **The published yield.** Step 7 asks the reader to compare the program's
  dividend yield with a figure published outside it, which no screen can
  show. Each dump therefore carries `published-yield.txt`, an invented
  published figure equal to the book's typed yield, as a person looking it up
  would find, dated to the day of reading and naming the S&P page it came
  from. The reader is graded on what the program owns: finding the figure
  shown, comparing the two, and what Confirm records.
- **The operator's brief.** Step 7 asks for a choice, a reason and a "Revisit
  if" for each breach, which are the operator's own words and so on no page.
  Each dump therefore carries `operator-brief.txt`: for each breach the form
  listed, what the operator chose, the reason, the "Revisit if" and any
  act-by date. The harness writes it from the same values it types into the
  form, so the brief and the review cannot differ.
- **Pass, after 9c.5, 9c.6 and the B10 close-out:** every checklist step
  ANSWERED (no GUESSED, no STUCK) on all four dumps, and no contradiction
  between surfaces.

**The partner test is retired from B10 (2026-12-09).** It was never run with a
partner, and the operator decided the cold reader alone is the bar. Nothing
then tests a real first-time reader; `docs/implementation-plan.md` ("Partner
test") says so. Its method, kept here for anyone who runs it: a scratch copy
of the host's `exports/`, the three URLs and `docs/quarterly-review.md` only,
no briefing, and a silent observer; pass is all eight steps in 30 minutes, the
confirm recorded, four questions answered correctly (what needs doing, by when,
inside policy and since when, what it has cost), and no two surfaces said to
disagree. Record it in words, never as a figure from the book.

---

# As built (9c.4)

Where B1 and B2 were built differently from the text above. Nothing here
reopens a decision.

**Modules.** The queue is three modules, so that the sources and the builder
share one set of types with no import cycle: `analysis/queue_items.py` (the
types and the headline), `analysis/queue_sources.py` (what each source
contributes, and B2's `combine_verdict`) and `analysis/action_queue.py`
(`build_action_queue`: gather, dedup, rank). One function,
`reporting/queue_inputs.py`'s `assemble_queue`, reads everything the queue
needs from a loaded state; `/monitor`, `/design` and the digest all call it,
and `tests/test_queue_surfaces_agree.py` is the referee. It lives in
`reporting/` because the digest builds the queue and `reporting/` never
imports `app/`, which is also why `compliance_sections_at_ips_anchor` moved
from `app/compliance.py` to `reporting/compliance_sections.py` and the compliance
rows (`IpsComplianceRow`, `IpsComplianceSection`, `ComplianceStanding`) moved
to `analysis/compliance.py`. `load_snapshot_history` moved from `weekly_report`
to `weekly_snapshot`, so a page can read the history without importing the
digest job.

**Signatures that differ from B1.**

- `build_action_queue(inputs, *, policy, as_of)` has no `now`: the ledger in
  `QueueInputs` was already graded at the caller's instant.
- `QueueInputs` is `ledger`, `compliance`, `decision`, `roll_records`,
  `triggers`, `monetization`, `cliff_days` and `history`. (9c.6 added `review_log` and `review_log_error`.) The ledger carries
  the alarm, old quotes, unmeasured lots, overrides and the dividend, so there
  is no `ReviewState`; there is no `unsettled` (an expired lot is an `EXPIRED`
  roll record, read off the same expiry boundary the Settle form uses) and no
  `runs` (they are built inside from `history`). With nothing priced, every
  field but `ledger` and `history` is empty.
- No `decisions` and no `ActionItem.decision`: `BreachDecision` is B6, 9c.6.
  Until then every breached row is Do this, and there is no week-N escalation
  or accepted, ACT or AMEND state. B2's conflict is still "Decision needed",
  at once, from its first week.
- A queue that could not be built is a `QueueUnavailable` (the cause and the
  feed alarm), which every surface renders as a named line.

**Found by the 9c.4 audits and fixed in the PR.** An expired lot is judged on
the program's day (`is_expiry_reached`, the Settle form's boundary), not the
valuation date the app booted with. A ROLL BY item is due the session before
the window opens when the window opens on a closed day. A structure takes the
earlier of its legs' ROLL BY dates, names each leg's side, and names a short
leg graded ROLL or REVIEW beside it. An unchecked rally REVIEW is not hidden by
a sibling's CHECKED. The cliff folds only into a ROLL NOW or a dated roll due
by then, and a runway of zero says "already inside". The feed alarm subsumes
only what it says: a lot nothing prices subsumes the unmeasured rows, and
nothing else is hidden. An item's stale mark is `stale_verdict_mark` (the
alarm and a lot on an old quote), the one the strip and §6 read. `/design`
redraws the queue after an edit. In the digest, the snapshot's keys and the
drawing of the queue are guarded apart from the builder, so none costs the
digest, its snapshot or its heartbeat.

**Sources not built here, and what stands in.** These need IPS keys that are
B8's, so 9c.6's: an override *past an age* (Do this), the review window (Worth
a look), and the quarterly review (overdue or due). An active override is
Worth a look until then. The dividend is Do this when `DividendReview.due`,
which is `review.dividend_yield_max_age_days`; the example's 105 days is B8's
`interval_days` (91) plus `grace_days` (14), so Do this lands where B1 puts it,
and "due soon" waits for the interval key. A lot on an old quote is the one
source B1's table omits and the 9c.3 notes assign to the queue: Worth a look,
beside, never inside, the feed alarm.

**One item per direction, not per row (B2 over #492's "each its own item").**
Rows that point one way are one Do-this item naming each row **with its own
week**, ordered longest run first; the item's weeks are the longest run, never
the shortest, so (10, 1) reads 10 in either order. Each row still has its own
run (`breach:<metric>`). Rows that pull opposite ways are one item,
`breach:conflict`, which ranks above an ordinary breach. A breached row with no
side to name (crash convexity with no policy loaded) is its own item and casts
no vote. A MONETIZE verdict joins a REDUCE item and supplies its *how*; beside
an ADD item or a conflict it would contradict, so it stays Worth a look on its
own. This needed one new field: `IpsComplianceRow.direction`, set where
`passes` is decided, from the same grade, so nothing is graded twice.

**Weeks.** A run counts consecutive snapshots, with the live reading as the
last. The digest writes one snapshot a week and a page can be read any day, so
the live reading takes the day of the newest snapshot when that is under seven
days old (it is that digest week's), and is a new week otherwise. A page read
on Wednesday says what the Monday digest said. `analysis/runs.py` holds this.
Roll runs are keyed `roll:<structure tag, else the leg's id>`, so two expiries
at one strike keep separate counts; that needed the weekly snapshot's
`roll_now_legs` (labels) replaced by the required `roll_now_keys`, converted
by `upgrade_to_3` (a week with none stays none; a week with any becomes "not
recorded", which ends a run and says it may be longer: counting it for any
lot would date a young item as old). Breach runs say the same when they stop
at a week the row was unmeasured, not tracked or a lot was unpriced, and two
snapshots under a week apart count as one week.

**Verdict, §7 and `not_covered`.** `decision_matrix` is the handbook's Part
X.2 table again and takes no compliance. The #465 `not_covered` machinery
(`UncoveredMetric`, `describe_not_covered`, `metrics_outside_the_verdict`,
`graded_by_decision`) is removed outright: with the queue reading every row,
nothing is left it does not grade. §7 and `/design`'s market-environment panel
say "Market timing" and that they are the timing answer only. The rows'
per-row `action` text (§6) is kept, as per-row remediation; the queue's item is
the program-level answer.

**Not in this PR (9c.5).** The legend, the five headline numbers, the queue
replacing `/monitor`'s compliance panel, zones opening onto a queue item,
"Decisions" renamed "Roll status", and the other B3 to B5 rewrites. The block
sits above the existing panels on both pages and is not a panel (no table of
contents entry).

**Links across pages (found by the field test).** B5 rules out `assets/*.js`.
An item's link from `/monitor` to a `/design` anchor still needs the browser,
which alone knows the fragment, so `app/hash_scroll.py` is one inline
`clientside_callback` with a browser test. It is not a scroll-spy and not a
disclosure opener: 9c.5's open zones are still decided server-side.

**Cost.** A page now builds the queue as well as its panels, so it computes
the crash convexity, roll status and trigger readings a second time per load.
If a page feels slow, cache the assembled inputs per request.

# As built (9c.5)

Where B3 to B5 were built differently from the text above. Nothing here
reopens a decision.

**Where the words live.** The registry is `analysis/vocabulary.py`, not
`app/legend.py`: the digest prints the same words and `reporting/` never
imports `app/`. `app/legend.py` only draws the legend and the word key. A
word with no level is a detail reading (the term shape, the hedge-cost and
efficiency verdicts, a spread's width). Enum *values* are unchanged, so no
saved file changes; only what is printed does.

**Beyond the B3 table.** A word key ("What each word means", closed) sits
above both pages' footers, so every word a table prints is explained. The
digest carries the legend only. `StrEnum`s that print nothing are listed in
`NOT_STATUS`, and a test fails on one that is neither.

**Standing and numbers (B5).** The five numbers are
`reporting/headline_numbers.py`, read by `/monitor` and the digest. Realized
cost is gross, with net beside it when monetization proceeds exist, and says
when it does not reconcile. "Next roll date" counts to the queue's own
deadline (the session before a window that opens on a closed day); "due now"
for a leg at ROLL NOW or expired; "none due" only with no long put. All five
carry the stale mark the strip carries.

**#440.** The composer also took the workbench's rationale, per-contract
figures, intrinsic floor and budget headroom, which B5 did not list: the
floor's IPS key would otherwise have had no reader. The vol override was
dropped, as B5 says.

**Closed sections and links.** B5 says no client-side disclosure opener.
Closed zones made one necessary: a contents link would otherwise land on
nothing in a browser that does not open a disclosure for a fragment. The
inline `hash_scroll` callback opens the enclosing section, and does no more.
Zones are still opened for the queue server-side.

**Printing.** A print rule shows closed sections. Checked in Chromium only.

**Verdict first (B4).** Graded panels and closed sections answer; a view says
nothing in it is graded; the entry forms have neither. The rows #505.5,
#515.1, #515.2 and #515.4 were already gone in 9c.3.

**Acceptance not yet met.** B10's cold-reader pass was run on an invented book
in its three states and did not reach every step ANSWERED. What it could not
answer needs 9c.6 (the review form, a breach's *by* date and its recorded
decision) or is wording this PR did not reach; it is re-run after 9c.6, as
B10 already says.

# As built (9c.6)

Where B6 to B9 were built differently from, or beyond, the text above. Nothing
here reopens a decision.

**Modules.** The ladder is `analysis/breach_escalation.py`, the review's due
date `analysis/quarterly_review.py`, the records `portfolio/decisions.py` (not
`history.py`), and the form `app/review_entry.py` (no Dash) with
`app/pages/design/review_form.py`.

**One file, one write.** A review and its decisions are lines of
`exports/history/decisions.jsonl`, appended together under the history lock
(`HistoryStore.append_review`), so they land or fail as one. There is no
`append_decision`.

**Grouped rows.** 9c.4 made one item per direction, so the ladder is per row
and the item is per group. An accepted row leaves the group and is its own
quiet line; a row being acted on or amended leaves it and is its own item,
ranked after every other Do this; the rest vote as before, and the group asks
for a decision once any of them has reached that step. Rows pulling opposite
ways ask from the first week.

**ACT before its date** is Do this with the date as its *by*, with no
"Decision needed". It is still the subject when it is the only item: the
subject never says nothing needs you over a Do this.

**Dates.** A review is Worth a look from `interval_days` after the last one
and Do this past `grace_days` more. A decision's `review_by` is that same last
day. With no review ever recorded the review item is Do this. The dividend is
Worth a look from `interval_days` old.

**The other side, mid-week.** A row that breaks the other edge today, with no
snapshot saying so, is an ordinary breach: never called accepted, and not
re-armed until a snapshot records it. The digest builds its queue before it
writes its snapshot, so it adds this week's reading to the history first
(`assemble_queue(this_week=True)`): the week count and the re-arm rules then
see what a page sees afterwards. This also closes a 9c.4 gap where a snapshot
taken off the weekly rhythm let the two count differently. Rules 3 and 4 read
snapshots after the decision's day; a snapshot gained
`breach_readings` (metric, side, reading), added empty by `upgrade_to_3`.

**The review form** lists every breach that asks for a decision or follows
one; a standing decision is preset to Keep, which renews its date and records
the current reading. "Decide later" records nothing for a breach. It sits
under the queue block, not inside the part a redraw replaces.
`ReviewSubmission` names kept and cleared overrides, and together they must be
every active one, so an override pinned after the form was drawn is never
cleared unseen. B3's legend line for Nothing needs you said "everything is
inside policy"; an accepted breach made that untrue, so it now says nothing
is asked of you and that an accepted breach is still outside policy. `confirm_dividend_yield` and its button are gone.

**Also here.** Two wording faults left from 9c.5: a verdict with an unread
trigger says "not fully checked", and convexity over its band says it asks no
roll. No verdict changed. `ips_config --check` names every missing key with no
default when a file does not load.

# As built (9c.7)

**B9, step 8.** "The queue should then show only what you chose to keep" is
not what happens: the review does not cover a roll or a hedge trigger, so
those stay. The checklist says so.

**B10, the cold-reader bar is not met.** The counts are in
`docs/implementation-plan.md`, "Batch 9c". The wording it found was fixed;
what needed more than wording is filed. #558 holds the plan to meet the bar.

# As built (queue and feed honesty, #564, #567)

**Decided 2026-12-05, no hysteresis.** Crash convexity is one reading of the
whole book, and its trigger is copied onto every leg, so one shortfall read as
several things to do.

- The convexity trigger resolves to **ON BREACH**, not ROLL NOW
  (`roll_planner`). It outranks CHECKED and yields to DELAY, ROLL BY and ROLL
  NOW. Every surface takes the action from `leg_action`, so none has a rule of
  its own.
- ON BREACH makes no queue item, run or `roll_now_keys` entry. The breach item
  holding the below-floor convexity row points to the Roll plan.
- Trigger readings and verdicts are unchanged: a ROLL badge can sit beside ON
  BREACH, and the action says why there is no roll.
- Rule 2's REVIEW band still rolls when convexity is outside the band. That is
  the rally rule's own condition, so such a leg keeps its ROLL NOW.
- A window opening on a closed day reads ROLL BY until its first trading day.
  The time trigger's reading does not move (#470).
- Short legs are queued for their own time and rally triggers only.
- Both pages' roll answers say how many legs read ON BREACH. With no other
  roll asked they read "Not on their own triggers", never "No".
- Weekly snapshots already written are not rewritten.

# As built (9e.3: one breach, one urgency)

#583, #592, #593. The decisions are in `docs/implementation-plan.md`, "Batch
9e". What this changes in the design above:

- **The queue alone says how urgent anything is.** Trigger and roll tables
  show a reading, its band and the queue item that acts on it. Roll verdicts,
  trigger statuses and price origins carry no level of their own, so the B3
  mapping's rows for them no longer apply. A leg's one word is the roll
  plan's action, or EXPIRED.
- **ON BREACH reads ROLL IF ADDING**, and says what it waits on.
- **A breach is worded once** (`analysis/breach_text.py`). A decision item
  lays out its readings as a table, its choices and what happens if none is
  taken.
- **A page's answer counts the items.** The digest subject still names the top
  one, so B1's "the digest subject is its headline" holds and the page's first
  line is no longer that sentence.
- **Worth a look** reads "something changed or is coming due; it can wait."

# Unfiled candidate issues from 9c.1

| Candidate | New? | Disposition |
|---|---|---|
| §6 FAIL "consider trimming" beside §7 MAINTAIN "hold" (above band, no gains) | no: #483's target | fixed by B2 in 9c.4 |
| A mid-session feed failure reaches `/health`'s feed block and the digest but not the banner or `status` | **yes** | fixed in 9c.3 (A3: age at request time); listed in that PR, no separate issue |
| Digest data-quality caveat merges two channels and can hide a stale feed | yes, but moot | gone with the channel (A3) |
| The decision gate ignores the adopted chain's staleness | yes, but moot | stale-marked verdicts (A3) |
| ROLL NOW run keyed on type and strike, not expiry | **yes** | fixed in 9c.4 (runs keyed per item key) |
| Hedge gain with a minus sign | **no** | correct for the net-short invented book (B10) |
| Two roll costs for one leg | no: #473's class | B4 |
| `STALE DATA` fires for STATIC, UNAVAILABLE and unconfirmed inputs | moot | A3 |
| HOLD printed on `/design`, a dash elsewhere | no | B3 |

**Decided:** file nothing. Every real one is fixed inside 9c.3 or 9c.4 and
named in that PR's body.

# 9c.1 questions: where each one stands

| Question | Status |
|---|---|
| What prices candidates and the Monte Carlo without a usable chain | **proposed** (A5): the newest cached chain with its age, else unmeasured; Monte Carlo falls back to a labelled VIX proxy |
| A feed too old to use | decided: last good, loudly |
| Drop the manual liquidity quote | **proposed: yes** (A4) |
| Overrides' review ages | decided: age shown, a queue item; **proposed** `override_max_age_days` |
| Is `adopt: []` still a way to run | **proposed: no.** `adopt` and `chain_source` go; a program without the feed starts unpriced. Dev machines and tests use cached fixtures |
| The flat-IV nudge | **proposed:** deleted (no typed legs) |
| The `/monitor` spot cross-check | **proposed:** moves to `/health`, feed against index (A2) |
| `custom_volatility` | **proposed:** deleted (every leg's IV has an origin) |

# PR split

| PR | Scope | Release |
|---|---|---|
| **9c.3 Feed-only** | This note; Part A whole; the freshness header and `PRICING FEED DOWN (n sessions)` prefix; `upgrade_to_3`; RUNBOOK §4.1 failure table and the migration step; #515.4; the dividend confirm as a button on the Market data dividend row (until B7). Carries the unpushed converter-removal commit. | none |
| **9c.4 Queue and headline** | B1, B2; `analysis/runs.py`; #492, #494, #483; the queue block on both pages and the digest top; the subject | none |
| **9c.5 Language, prose, layouts** | B3, B4, B5; #440; #473, #493, #495, #505.1-4, #515.1-3; cold-reader pass | none |
| **9c.6 Ladder, review, retune** | B6, B7, B8 (except the 9c.3 keys), B9's doc; #474; the RUNBOOK migration step completed for the new keys | **3.0.0**, then the partner test |

Two changes from the original split:

- **The dividend confirm can't wait for 9c.6**, because 9c.3 removes
  `mark_inputs_reviewed`. 9c.3 gives it an interim button on the Market data
  dividend row, and 9c.6 folds that into the review form.
- **One release (decision 11).** Nothing is tagged or deployed between 9c.3
  and 9c.6, so the host sees one break of `program_state.json` and
  `ips.yaml`. `CHANGELOG.md`'s `[Unreleased]` collects all four PRs' entries.

# Deliberately not built

- A rate matched to each leg's tenor. One `rate_series` stays.
- The dividend yield from put-call parity (9b.0: it cannot isolate the yield).
- Backtesting or a realized vol surface from the chain history (#156 stays a
  spend decision).
- Any `assets/*.js`: no scroll-spy, no client-side disclosure opener. Zones
  open server-side.
- Mid-week email. The digest stays weekly, and the queue is on the pages
  between digests.
- Automatic acceptance or expiry of a breach decision without a review.
- Liquidity depth and stress-time widening (unmeasurable on this feed).
- A separate quarterly email. The Monday digest's queue carries the review
  item.
- Any handbook change. The checklist lives here.
- Re-arming a breach decision on a relapse to the same side, or on a market
  event (B6).

# Tests

**9c.3**

- `tests/test_analysis/test_pricing_resolution.py` (rewritten):
  - each rung per input;
  - an override above each rung;
  - `InputOrigin` has no typed member;
  - an IV solved at its own session's rate.
- `tests/test_marketdata/test_chain_history.py`: the `rate` row; reading recent
  sessions; a restore with an empty cache prices on the history (#525).
- `tests/test_state_feed.py`:
  - unpriced before the first refresh;
  - a resolver fault retries on the history, then goes unpriced;
  - a new leg prices from its fill, then hands over.
- `tests/test_app/test_freshness_header.py`: age advances with the clock and no
  restart (9c.1 agreement item 6); the down wording past the limit; the
  newer-close line.
- `tests/test_app/test_market_data_panel.py`: columns; flags in words; spread
  and open-interest grades; override disclosure closed by default; the active
  override row.
- `tests/test_feed_only_agreement.py` (#525 acceptance): no surface prices any
  input on a typed value except the dividend and an override, asked of
  `/monitor`, `/design`, the digest and `/health` for one invented book.
- `tests/test_portfolio/test_monte_carlo_basis.py`: ATM IV at the horizon; the
  VIX proxy label.
- `tests/test_portfolio/test_history.py`: `LAST_GOOD` and `FILL` marks
  round-trip; `FETCHED` and `LAST_GOOD` are comparable; `FILL` to `FETCHED` is
  a named re-pricing.
- `tests/test_upgrade_to_3.py`: dry run, write, backup and verify; refusal on
  an unreadable file; history origins mapped to `TYPED`.
- `tests/test_ips_config.py`: each removed key refused by name; the renamed
  keys required.
- **Pinned tests edited:** the 9c.1 inventory's FALLBACK (17), stamps (20),
  operator liquidity (29) and `mark_inputs_reviewed` (8) sets. Named in the PR
  body per `pr-preflight`.

**9c.4**

- `tests/test_analysis/test_action_queue.py`: each source; each dedup rule;
  ranking ties; #472's precedence; #492's pair (10, 1) in both orders; #494's
  MONETIZE with no breach; two expiries at one strike keep separate runs.
- `tests/test_analysis/test_combine_verdict.py`: every direction pair; the
  OVER-with-carry case; the UNDER-with-carry conflict; unmeasured never votes;
  no program-level MAINTAIN while a row fails.
- `tests/test_queue_surfaces_agree.py`: `/monitor`, `/design` and the digest
  render the same keys in the same order for one book (the referee).

**9c.5**

- `tests/test_app/test_level_registry.py`: every status enum member has a level
  and a legend row.
- `tests/test_app/test_vocabulary_collisions.py`: one meaning per word, from
  the registry.
- `tests/test_app/test_default_views.py`: default-view panel counts below
  9c.1's on both pages; zones closed unless the queue points into them.
- One test per B4 rewrite row (edge tests for #493.1-3, as #469 did).
- `tests/test_app/test_ladder_composer.py`: the merged vega block; the
  one-rung ladder still equals `size_hedge`; panel-count and TOC pins.

**9c.6**

- `tests/test_analysis/test_breach_escalation.py`: the week thresholds; both
  options in the DECISION NEEDED text; the accepted quiet line; each of the
  four re-arm rules and ACT's `act_by`; a same-side relapse does **not**
  re-arm; rules 3 and 4 read the snapshot, not the live reading.
- `tests/test_history_store.py`: decisions and reviews append under the lock,
  concurrently.
- `tests/test_state_review.py`: confirm required; mutate, journal, save; a
  journal failure reverts.
- `tests/test_ips_config.py`: each new key required, no code default;
  `ips_config --check` lists them.
- `tests/test_docs_quarterly_review.py`: each checklist step's anchor exists on
  the page it names.

# As built (CU-5, the 9c close-out)

Where this changes the text above. Nothing here reopens a decision.

- **Compliance has four rows.** The drawdown tolerance is graded as the book's
  net loss in the IPS crash (#547), beta-scaled, by `analysis/drawdown.py`
  alone. It is over a ceiling but asks the hedge to *add*, so a row now says
  which edge it is beyond (`IpsComplianceRow.beyond`) apart from which way to
  move. B2 and the ladder are otherwise unchanged. B5's "three graded bands"
  are four.
- **An override carries a reason**, required (Part A's override gained it).
- **The weekly snapshot's `first_as_of` is `carry_since`** (#555).
- Saved books and snapshots were converted by `upgrade_to_4`; it and
  `upgrade_to_3` are deleted, and tags `v4.0.0` and `v3.0.0` hold them.
- **The cold-read harness is in the repo**: `tests/cold_read.py`
  (`python -m tests.cold_read <dir>`).
- **One date to roll by** (B1, #522's wording). `roll_by_day` moved to
  `analysis/roll_planner.py`, and a ROLL BY label for a window opening on a
  closed day leads with it. The cold read found the plan's first trading day
  after and the queue's day before read as two deadlines.
- **B10 is still not met**; the counts are in `docs/implementation-plan.md`,
  "Batch 9c".

