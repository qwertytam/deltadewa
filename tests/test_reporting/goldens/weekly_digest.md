# Weekly Digest — DO THIS: Reduce the hedge: it costs more than the budget allows (+2 more)

**As of:** 5 Aug 2026

## The action queue

**Do this**

- **Reduce the hedge: it costs more than the budget allows**
  - Annual carry cost a reading against a band, needs less hedge
  - Do now.
  - Standing since 5 Aug 2026 (new this week).
  - How: Trim at the next roll (long PUT 150 6 Jul 2026, now) rather than sell now.
- **Roll long PUT 4,150 31 Dec 2026 now**
  - Time trigger: 28d to maturity — inside the 180d roll window. Rally trigger also at ROLL.
  - Do now.
  - Standing since 5 Aug 2026 (new this week).
  - How: Open the Roll plan for the target strike and the cost of rolling, then place the roll on /design.
- **Settle 1 lot that expired 6 Jul 2026**
  - Still in the book past expiry: long PUT 150 6 Jul 2026.
  - Do now.
  - Since 6 Jul 2026.
  - How: Record each settlement on /design's Settle form; the expired lot is priced at its intrinsic value until then.

## Where the program stands

IPS compliance: FAIL — Annual carry cost 1.15% against ≤ 1.00% of notional; crash convexity (-25% shock) and vega sufficiency within policy.

| Reading | Value | |
|---|---|---|
| Hedge gain | +$1,000 | a |
| Next roll date | now |  |

Priced on the 4 Aug 2026 close; counted from 5 Aug 2026.

## What changed

Compared against the snapshot from 29 Jul 2026.

**Threshold crossings:**

- **Worst leg's plan action:** HOLD → ROLL NOW (PUT 4,150, 28d to maturity — inside the 180d roll window)
- **Expired legs:** 0 → 1 leg past maturity
- **Carry budget:** PASS → FAIL
- **IPS compliance (overall):** all pass → a metric failing
- **IPS compliance: Annual carry cost:** pass → fail

**Other material moves:**

- **Convexity:** 18.00% → 19.00% (+1.00 pp)
- **VIX:** 18.00 → 22.00 (+4.00 vol points)
- **Carry as % of notional:** 1.00% → 1.15% (+0.15 pp)

## Roll status by leg

Where each leg stands right now. The crossing above reports what *changed*; this is the standing state behind it.

| Action | Leg | Reason |
| --- | --- | --- |
| ROLL NOW | PUT 4,150 | 28d to maturity — inside the 180d roll window |
| EXPIRED | PUT 150 | expired 6 Jul 2026 (30 days ago) — no roll recommendation |

---

# Part VII: Hedge Program Report

**Program:** SPX Tail Hedge (SPX)  
**Period:** Week of 2026-08-05  
**As of:** 5 Aug 2026

---

## 1. Cost

_Priced on the 4 Aug 2026 close._

| Metric | Value |
|--------|-------|
| Annual carry (net theta) | $73,000 a year |
| Carry cost as % of notional a year | 1.15% |
| IPS budget | ≤ 1.00% |
| Status | ✗ FAIL |

> Net carry is the whole structure's theta: long legs cost $73,000 a year, short legs: $0 a year.

## 2. Protection

_Priced on the 4 Aug 2026 close._

| Metric | Value |
|--------|-------|
| Put premium paid (long legs) | $300,000 (paid) |
| IPS crash scenario | -25% shock |
| Payoff-vs-premium multiple at crash (long puts only) | 8.5× |
| Crash convexity (hedge gain % of book) | 19.0% |
| IPS convexity target | 15.0–25.0% of book |
| Status | ✓ PASS |

> The payoff-vs-premium multiple is crash payoff per dollar of premium paid. It is not the offset ratio (payoff per dollar of underlying loss offset) shown on `/monitor`. See the handbook's [Ratio Disambiguation](https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/ratio-disambiguation/) page.

## 3. Market Context

| Metric | Value |
|--------|-------|
| VIX | 22.0 |
| VIX regime | NORMAL |
| SKEW percentile | 45th percentile (trailing 1 year) |
| Protection to buy now | FAIR |
| Prices | Prices from the 2026-08-04 close. |
| Market readings (VIX, term structure, SKEW) | CACHED |

## 4. Return Framing

_Priced on the 4 Aug 2026 close._

| | Value |
|---|-------|
| Annual carry drag | −1.15% of notional a year |
| Carry cost this period | $1,400 over 7 days |
| Cumulative carry cost since 1 Jul 2026 | $2,800 |
| Point-in-time premium invested | $300,000 |

> Before/after-hedge total return (start/end book value) is not tracked; the figures above are carry consumption only, not a return.

## 5. Monetization Realized

_Priced on the 4 Aug 2026 close._

Realized gains: **n/a — planned (C4)**

_Monetization is reported separately and never netted against carry cost._  
IPS schedule: 2 steps defined.

## 6. IPS Compliance

_Priced on the 4 Aug 2026 close._

| Metric | Target | Actual | Status |
|--------|--------|--------|--------|
| Annual carry cost | ≤ 1.00% of notional | 1.15% | ✗ FAIL |
| Crash convexity (-25% shock) | 15.0%–25.0% of book | 19.0% | ✓ PASS |
| Vega sufficiency | 1.5%–4.0% per +10 vol pts | 2.5% | ✓ PASS |

**Overall: ✗ FAIL**

**Recommended action — Annual carry cost:** Carry is above the IPS budget — trim size.

## 7. Market timing (convexity × cost × gains)

**Verdict:** MAINTAIN  
**Rationale:** test rationale

> This is the market-timing answer only. What the program as a whole needs is the action queue's, above.

**Whether and how to buy:** Market timing decides whether: MAINTAIN, so it asks for no new purchase. Entry timing says only how, if a roll or a purchase comes up anyway: test entry recommendation.


---
Running v5.1.0
Dashboard: bookmark this program's own /monitor page — ask the operator for the address if you don't already have it saved.
No digest for two weeks usually means the system itself is down, not a quiet market — see the continuity annex: https://qwertytam.github.io/deltadewa-handbook/part-7/continuity-planning/
Do this — something needs a decision or an action, by its date where one is shown.
Worth a look — something changed or is coming due; it can wait.
Nothing needs you — nothing is asked of you. A breach you accepted is still listed, and is still outside policy.
Theta: the ongoing daily cost of holding this hedge in a normal market, like an insurance premium (§1 Cost, above).
Convexity: how much value the hedge itself gains if a crash happens, the reason it is held (§2 Protection, above).
Days and sessions: a day is a calendar day; a session is a trading day, the unit a price's age is counted in.
IPS: Investment Policy Statement, this program's own written rules behind every PASS/FAIL (§6 IPS Compliance).
Vega: how much a lot's value changes for each point of change in implied volatility.
Notional: the value of what the book protects: the base a percentage is a share of.
Roll window: the span before expiry in which the policy asks a leg to be rolled; it opens on the date shown.
(Nth week): how many weekly digests running have shown an item: the Nth, "new this week" for the first, or "new since the last weekly digest" for a first the last digest did not show; where the count may be longer than shown, the item says so.
pp: percentage points: the gap between two percentages.
Payoff-vs-premium multiple: the hedge's payoff in the crash divided by the premium paid for it.
CACHED: a market reading fetched earlier, still in its time
EXPIRED: past maturity: record its settlement; or priced at intrinsic value until settled
FAIL: outside policy; once accepted, listed quietly
FAIR: neither cheap nor expensive: the readings do not all agree
HOLD: no trigger has fired; one that cannot be measured does not fire
MAINTAIN: market timing: keep what is held
NORMAL: VIX mid-way up the band
PASS: inside policy
ROLL: a trigger is past its roll line
ROLL NOW: replace the leg now
