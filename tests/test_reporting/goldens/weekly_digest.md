# Weekly Digest — DO THIS: Reduce the hedge: Annual carry cost out of policy (1st week) (+2 more)

**As of:** 2026-08-05

## The action queue

**Do this**

- **Reduce the hedge: Annual carry cost out of policy (1st week)**
  - Annual carry cost a reading vs a band
  - Standing since 2026-08-05 (1st week).
  - How: Trim at the next roll rather than sell now.
- **Roll long PUT 4,150 2026-12-31 now (1st week)**
  - Time trigger: 28d to maturity — inside the 180d roll window. Rally trigger also at ROLL.
  - Standing since 2026-08-05 (1st week).
  - How: Open the Roll plan for the target strike and the cost of rolling, then place the roll on /design.
- **Settle 1 lot that expired 2026-07-06**
  - Still in the book past expiry: long PUT 150 2026-07-06.
  - Since 2026-07-06.
  - How: Record each settlement on /design's Settle form; the expired lot is priced at its intrinsic value until then.

## Where the program stands

IPS compliance: FAIL — Annual carry cost 1.15% vs. target ≤ 1.00% of notional.

| Reading | Value | |
|---|---|---|
| Hedge gain | +$1,000 | a |
| Next roll date | due now |  |

## What changed

Compared against the snapshot from 2026-07-29.

**Threshold crossings:**

- **Worst roll verdict:** MONITOR → ROLL (PUT 4,150, ROLL NOW, 28d to maturity — inside the 180d roll window)
- **Expired legs:** 0 → 1 leg past maturity
- **Carry budget:** within budget → over budget
- **IPS compliance (overall):** all pass → a metric failing
- **IPS compliance: Annual carry cost:** pass → fail

**Other material moves:**

- **Convexity:** 18.00% → 19.00% (+1.00%)
- **VIX:** 18.00 → 22.00 (+4.00)
- **Carry as % of notional:** 1.00% → 1.15% (+0.15pp)

## Roll status by leg

Where each leg stands right now. The crossing above reports what *changed*; this is the standing state behind it.

| Verdict | Action | Leg | Reason |
| --- | --- | --- | --- |
| ROLL | ROLL NOW | PUT 4,150 | 28d to maturity — inside the 180d roll window |
| EXPIRED | — | PUT 150 | expired 2026-07-06 (30d ago) — no roll recommendation |

---

# Part VII: Hedge Program Report

**Program:** SPX Tail Hedge (SPX)  
**Period:** Week of 2026-08-05  
**As of:** 2026-08-05

---

## 1. Cost

| Metric | Value |
|--------|-------|
| Annual theta (carry cost) | -$73,000 |
| Carry as % of book notional | 1.15% |
| IPS budget | ≤ 1.00% |
| Status | ✗ FAIL |

## 2. Protection

| Metric | Value |
|--------|-------|
| Put premium paid (long legs) | $300,000 (paid) |
| IPS crash scenario | -25% shock |
| Payoff ratio at crash (long puts only) | 8.5× |
| Crash convexity (hedge gain % of book) | 19.0% |
| IPS convexity target | 15.0%–25.0% of book |
| Status | ✓ PASS |

> "Payoff ratio at crash" is the handbook's Payoff-vs-Premium Multiple (payoff per dollar of premium paid) — distinct from the Offset Ratio (payoff per dollar of underlying loss offset) shown on `/monitor`. See the handbook's [Ratio Disambiguation](https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/ratio-disambiguation/) page.

## 3. Market Context

| Metric | Value |
|--------|-------|
| VIX | 22.0 |
| VIX regime | NORMAL |
| SKEW percentile | 45th percentile (trailing 1y) |
| Hedge-cost verdict | FAIR |
| Prices | Prices from the 2026-08-04 close. |
| Market readings | CACHED |

## 4. Return Framing

| | Value |
|---|-------|
| Annual carry drag | −1.15% |
| Carry cost this period | $1,400 over 7 day(s) |
| Cumulative carry cost since 2026-07-01 | $2,800 |
| Point-in-time premium invested | $300,000 |

> Before/after-hedge total return (start/end book value) is not tracked; the figures above are carry consumption only, not a return.

## 5. Monetization Realized

Realized gains: **n/a — planned (C4)**

_Monetization is reported separately and never netted against carry cost._  
IPS schedule: 2 step(s) defined.

## 6. IPS Compliance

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
Running v3.0.0
Dashboard: bookmark this program's own /monitor page — ask the operator for the address if you don't already have it saved.
No digest for two weeks usually means the system itself is down, not a quiet market — see the continuity annex: https://qwertytam.github.io/deltadewa-handbook/part-7/continuity-planning/
Do this — something needs a decision or an action, by its date where one is shown.
Worth a look — something changed or is coming due; no action required yet.
Nothing needs you — nothing is asked of you. A breach you accepted is still listed, and is still outside policy.
Theta: the ongoing daily cost of holding this hedge in a normal market — like an insurance premium (§1 Cost, above).
Convexity: how much value the hedge itself gains if a crash happens — the reason it's held (§2 Protection, above).
IPS: Investment Policy Statement — this program's own written rules behind every PASS/FAIL above (§6 IPS Compliance).
