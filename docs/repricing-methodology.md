# Appendix — Crash Repricing Methodology

*Belongs at `docs/repricing-methodology.md`; cross-reference it from the
handbook's [Part VI crash-convexity
definition](https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/crash-convexity/).
The handbook lives at
[qwertytam/deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook)
and now carries its own worked appendix on this topic, [A4 Crash Repricing
Methodology](https://qwertytam.github.io/deltadewa-handbook/0.1/appendices/a4-crash-repricing-methodology/);
this file remains the normative spec the codebase implements against.*

*Both handbook links above are **pinned to handbook version 0.1**, deliberately
rather than by neglect. This file is normative, and §4's worked example is the
regression anchor `tests/test_analysis/test_crash_repricing.py` asserts, so the
citations have to keep pointing at the text those goldens were reconciled
against: a definition edited afterwards would leave this spec citing something
it does not implement. Drop the `/0.1/` segment for the current version of
either page.*

This appendix closes the ambiguity the handbook's Part VI left open: it defines
**exactly** how the crash hedge value is repriced. It is **normative** — the
implementation in `analysis/health.py` and `analysis/candidate.py` must follow it,
and the worked example in §4 is the regression anchor. It resolves review findings
**C1, C4, and Mo1**.

---

## 1. Definition (restated precisely)

$$\text{crash convexity} = \frac{V_{\text{crash}} - V_{\text{today}}}{P_{\text{today}}}$$

Three properties the current code violates, now made explicit:

- **Hedge-only.** $V$ is the value of the **option legs only**. The underlying /
  equity position is **excluded** from both terms. *(C1: the metric must not net
  the equity loss into convexity — that produced the chronic "every scenario
  fails" reading.)*
- **Repriced, not intrinsic, not expiry.** $V_{\text{crash}}$ is the legs
  **repriced** at the crash spot and crash vol — full option value including time
  value. It is **not** intrinsic value and **not** value at expiry. *(C1/C4: the
  intrinsic basis zeroes every strike more than the crash-move OTM.)*
- **Instantaneous.** The crash is a jump **at the current valuation date**.
  Time-to-maturity is **unchanged**; the valuation date does **not** advance.

$P_{\text{today}}$ is the protected portfolio value today — the reference the IPS
band (+10% … +20% at −25%) is stated against. The numerator is the change in
**hedge** value; the denominator is the **book**.

---

## 2. The crash state — skew-aware vol shock

From today's state ($S_0$, each leg's $\sigma_i$, $r$, $q$, valuation date $t_0$),
construct the crash state:

| Quantity | Rule | Source |
|---|---|---|
| Crash spot | $S_{\text{crash}} = S_0 (1 + m)$ | `convexity.crash_scenario_pct` — signed **percent** of spot (e.g. **-25.0**, *not* a decimal fraction); required, no default. $m$ is the decimal fraction $m = \text{crash\_scenario\_pct} / 100$. |
| Crash vol (per leg) | $\sigma_{i,\text{crash}} = \sigma_{i,\text{today}} + \Delta\sigma + \kappa\, w_i$ | `convexity.crash_vol_shock` — additive **decimal** vol (required, no default; the example file sets **0.15**, flat ATM base) + `convexity.skew_steepening` — additive **decimal** vol (required, no default; the example file sets **0.08**, **0.0** is none; the §4 worked example sets it to **0.10**) anchored at `convexity.skew_reference_delta` — **decimal** put-delta magnitude in (0, 0.5) (required, no default; **0.10** in the example file) |
| Rate / dividend | held at today's values | — |
| Time to maturity | **unchanged** ($t_0$ fixed) | — |
| Engine | European closed form (QuantLib `AnalyticEuropeanEngine` = Black–Scholes) | README: American forbidden for SPX |

**The shock is skew-aware.** Every leg gets the flat additive bump $\Delta\sigma$
(`vol_shock`, +0.15) at its own today-vol; deep-OTM puts get an *additional*
steepening on top, up to $\kappa$ (`skew_steepening`, +0.10) at the ~10-delta
wing — computed **per leg**, against that leg's own wing, not the book's:

$$\sigma_{i,\text{crash}} = \sigma_{i,\text{today}} + \Delta\sigma + \kappa\, w_i,
\qquad
w_i = \begin{cases}
\min\!\left(1,\; \dfrac{\ln(S_0/K_i)}{\ln(S_0/K_{\text{ref},i})}\right) & K_i < S_0 \text{ (OTM put)}\\[1.2em]
0 & \text{calls, ATM/ITM puts}
\end{cases}$$

$K_{\text{ref},i}$ is **leg $i$'s own ~10-delta wing** — the strike whose European
put-delta magnitude equals `skew_reference_delta` (0.10) at *that leg's own* tenor
and today-vol, solved once per leg (`_solve_wing_strike`). The weight $w_i$ is
**linear in log-moneyness** $\ln(S_0/K_i)$ against today's spot: $w = 0$ at ATM
(and for calls / ITM puts, which do not steepen), rising to $w = 1$ at the leg's
own wing. Because the anchor is the leg's own wing — a property of that strike and
tenor, not of what else the book holds — **a leg's crash vol is independent of
book composition** (M1.7). Setting $\kappa = 0$ recovers the flat bump exactly and
solves no wing.

**Capped at the wing, never extrapolated.** For a put *deeper* than its own
~10-delta wing ($K_i < K_{\text{ref},i}$) the $\min$ binds: the steepening holds
flat at $\kappa$ rather than continuing to grow. This is deliberate. $\kappa$ is
calibrated to the ~10-delta wing (§5), and **no skew observation constrains the
model past it** — the 5-delta / 2-delta region the linear slope would extrapolate
into is not something the historical episodes pin down. Inventing vol there would
overstate deep-tail IV; **holding it flat is the conservative direction** — capped
steepening *under*-states deep-tail IV, so it under- rather than over-states
protection, the safe error for a tail program.

**Calibration of $\kappa$.** In a real sell-off deep-OTM index puts gain *more* IV
than ATM — the put wing steepens. In 2008 and 2020 the ≈10-delta wing steepened by
**15+ vol points** over ATM at the peak (CBOE SKEW / index-put surface history).
**+0.10** is a deliberately conservative central estimate (plausible range
+0.05…+0.20): understating the steepening errs toward *less* apparent protection,
the safe direction for a tail program. It is calibrated from the historical
episodes alone, not to any book's target band (see §5, and the rationale in
`docs/implementation-plan.md`).

**`convexity.crash_scenario_pct`, `.crash_vol_shock`, `.skew_steepening`, and
`.skew_reference_delta` are each a single source of truth** across every crash
panel — the health gauge, the scenario table, the summary ladder, and the
roll-status trigger all read the same four knobs via one `CrashShock` (§5/§8),
so a crash number is identical across surfaces at equal depth. This removes
the −20% / −25% split (**Mo1**); no panel carries its own constant.
`skew_reference_delta` — the wing the steepening anchors to — is
IPS-configurable and defaults to 0.10; every surface now consumes the
configured value, not a hardcoded fallback (§8).

---

## 3. Formula

$$V_{\text{today}} = \sum_i \text{price}\big(S_0,\,K_i,\,\sigma_i,\,r,\,q,\,T_i,\,\text{style}_i\big)\cdot q_i \cdot c_i$$

$$V_{\text{crash}} = \sum_i \text{price}\big(S_{\text{crash}},\,K_i,\,\sigma_i+\Delta\sigma+\kappa\, w_i,\,r,\,q,\,T_i,\,\text{style}_i\big)\cdot q_i \cdot c_i$$

where $q_i$ = signed contract quantity, $c_i$ = contract size, $T_i$ unchanged,
and the per-leg skew weight $w_i$ — anchored at each leg's own ~10-delta wing and
capped there — is defined in §2 ($\kappa = 0$ gives the flat bump). Reprice via
the **existing** `OptionValuation` / `BatchPricer` — do not add a new pricer.

**Intrinsic floor** (reported as a separate, clearly-labelled column — *never* the
headline number):

$$V_{\text{crash}}^{\text{floor}} = \sum_i \max\big(\phi_i (K_i - S_{\text{crash}}),\,0\big)\cdot q_i \cdot c_i \quad (\phi=1 \text{ for puts})$$

The floor is the conservative lower bound the docstrings intended; §4 shows why it
must not be the headline (it reads 2.5× where the repriced value is 17.5×).

---

## 4. Worked example (reproducible — the regression anchor)

> **This book reads ABOVE the canonical band, by design (4.2).** The handbook's
> crash-convexity canon settled at **+10%…+20% at −25% SPX**
> (`part-7/typical-hedge-program-targets`), below where the §4 book has always
> read. §4 is a deliberately deep 20/30/40-OTM ladder, kept fixed as the *engine
> regression anchor* — it exists to prove the crash-repricing model is faithful,
> which it does precisely by landing high, not by hugging a policy band. Its own
> local check band (+15%…+25%, unrelated to `ips.yaml`'s canon) is pinned in
> `tests/test_analysis/test_crash_repricing.py` as `_ANCHOR_BAND_MIN`/`_MAX` for
> that reason. It is **no longer** the "in-band book to open in the monitor for
> demos" — see `examples/portfolios/spx_tail_20m.yaml`'s header. Precedent:
> M1.6 refined the crash shock rather than re-size this book when the model was
> wrong; the canonical band has now moved instead of the book, and the same
> instinct points the same way.

A conformant $20M book: three-rung 20/30/40%-OTM ladder, 18-month tenor,
weighted 35/40/25 by contract count, carry ≈ 1%.

**Inputs:** $S_0 = 6600$, $m = -0.25 \Rightarrow S_{\text{crash}} = 4950$;
today vol $20\%$ (flat, illustrative); $r = 4.5\%$, $q = 1.5\%$, $T = 1.5$y,
contract size 100, European puts. Crash vol is the flat base
$\Delta\sigma = +0.15$ (35% at ATM) **plus** the per-leg skew steepening
$\kappa = +0.10$, anchored at each leg's own ~10-delta wing. At this common tenor
and today-vol all three rungs share the wing $K_{\text{ref}} \approx 5213$
(≈21% OTM): the 20%-OTM rung sits just *shallower* than its wing, reaching
$w = 0.95$ (+9.5 vol pts), while the 30% and 40% rungs sit *past* the wing and
**cap** at $\kappa$ (+10.0 vol pts each). Crash vols are thus
**44.5% / 45.0% / 45.0%** across the 20/30/40%-OTM rungs.

| Leg | Strike | Qty | $w$ | Crash vol | Price today | Price crash | Intrinsic (crash) | Value today | Value crash |
|---|---|---|---|---|---|---|---|---|---|
| 20% OTM | 5280 | 23 | 0.95 | 44.5% | 95.39 | 1097.54 | 330.00 | \$219,392 | \$2,524,349 |
| 30% OTM | 4620 | 26 | 1.00 | 45.0% | 27.19 | 754.47 | 0.00 | \$70,696 | \$1,961,615 |
| 40% OTM | 3960 | 16 | 1.00 | 45.0% | 4.77 | 462.53 | 0.00 | \$7,627 | \$740,040 |
| **Hedge** | | | | | | | | **\$297,715** | **\$5,226,004** |

- Hedge value today **\$297,715** — 1.49% of the \$20M book, ≈ **0.99%/yr** carry
  (skew is a crash-state effect, so $V_{\text{today}}$ is unchanged from the flat
  bump).
- Hedge value in crash **\$5,226,004** (repriced) — a **≈17.5×** multiple.
- Intrinsic floor **\$759,000** — only **2.5×**, and it zeroes the 30% and 40% legs.

$$\text{convexity} = \frac{5{,}226{,}004 - 297{,}715}{20{,}000{,}000} = \mathbf{+24.64\%} \;\Rightarrow\; \textbf{ABOVE the canonical +10\%…+20\% band (this book's own +15\%…+25\% check band, by design — see box above).}$$

**Before/after.** Under the pre-M1.6 *flat* $+0.15$ bump (every leg at 35% crash
vol) this same book read $V_{\text{crash}} = \$3{,}895{,}901$, a **13.1×** multiple
and **+18.0%** convexity. M1.6's first skew shock anchored the steepening to the
book's *deepest held* put and read **+22.5%** (16.1×); M1.7 re-anchors it **per
leg** to each leg's own ~10-delta wing (capped there), lifting the two deep rungs
to the full $\kappa$ and reading **+24.64%** (17.5×). All three sit inside this
book's own +15%…+25% check band — each refinement recovers convexity the flat
bump *understated* on the low strikes. (All three also sit above the *canonical*
+10%…+20% band — see the box at the top of this section.)

**The intrinsic bug, for contrast:** the intrinsic-only basis gives
$(759{,}000 - 297{,}715)/20{,}000{,}000 = \mathbf{+2.3\%}$ — and the pre-M1.2 code
further netted the equity loss on top, which is how a conformant book once read as
*failing* on every row.

> Prices are Black–Scholes European; QuantLib's `AnalyticEuropeanEngine` returns the
> same values. Capture the repo engine's own outputs as golden values on the first
> correct run and confirm they sit within ~0.5% of the table above (small
> differences are day-count / calendar conventions, not errors).

---

## 5. IPS parameters

| Key | Unit | Default | Notes |
|---|---|---|---|
| `convexity.crash_scenario_pct` | percent of spot (e.g. `-25.0`) | *(none — required)* | **Single source** for every crash panel (Mo1). Must be negative. |
| `convexity.crash_vol_shock` | decimal additive vol | `0.15` | Flat additive bump (ATM base). See calibration note. |
| `convexity.skew_steepening` | decimal additive vol | `0.0` | Extra vol reached at each leg's own ~10-delta wing over ATM — capped there, interpolated (linear in log-moneyness) below it (M1.6/M1.7). `0.0` recovers the flat bump; the §4 worked example sets it to `0.10`. See calibration note. |
| `convexity.skew_reference_delta` | decimal put-delta magnitude, in (0, 0.5) | `0.10` | Put-delta magnitude of the wing the steepening anchors to — the per-leg reference at which the steepening reaches full $\kappa$ (M1.7). |
| `convexity.crash_floor_reported` | boolean | `true` | Whether to surface the intrinsic-floor column. `false` drops the floor from `/design`'s sizing panel, the only live surface that reports it (#273). |

**How these reach the pricer (M1.8/M1.9).** The four *pricing* keys above travel as
one frozen `CrashShock` value object (`analysis/crash_repricing.py`), built with
`CrashShock.from_ips(ips_config.convexity)`. Every crash-pricing entry point takes
one, **required and with no default**, so a surface cannot state part of the crash
basis and silently inherit the rest — which is exactly how `skew_reference_delta`
came to be honoured by the sizing workbench but dropped by the book gauges before
M1.8. Sweeping surfaces (the shock grid, the payoff ladder, the summary rungs)
change depth through `shock.at_pct(...)`, which carries the vol basis along by
construction.

Since M1.9 that is true of **every** surface — book gauges, scenario table, sizing
workbench, strike ladder, and the summary widget all take the object and all build
it the same way, so there is one construction path as well as one skew function.
No pricing signature accepts an individual crash scalar, and no `CrashShock`
parameter is optional (an optional one would let a caller reprice spot-only by
omission). Structural guards in `tests/test_analysis/test_crash_repricing.py` pin
all three properties, and `tests/test_crash_pricing_contract.py` enforces the
underlying rule package-wide by AST scan: **no crash-pricing input may carry a
default anywhere**, so a future entry point cannot reintroduce the defect. The
defaults that legitimately exist are `IpsConvexity`'s own fields — policy
declaring its fallbacks, which is where they belong.

`floor_reported` is presentation and stays off the object. So does the **target band**
(`target_min_pct` / `target_max_pct`), which remains on `IpsConvexity` and travels its
own path: pricing and policy are deliberately separable, so omitting policy can never
quietly change what is priced.

**Calibration note for `vol_shock`.** In 2008 and 2020, index-put implied vols
expanded roughly **+20 to +40 points** at the peak. **+15** is a deliberately
conservative, mid-cycle ATM baseline — set it to your own crash-vol view. It is a
policy input, so it belongs in the IPS, not in presentation config.

**Calibration note for `skew_steepening`.** The flat bump lifts every leg equally;
in a real crash the deep-OTM wing steepens *above* ATM. In 2008/2020 the ≈10-delta
put wing ran **15+ vol points** over ATM at the peak; **+0.10** is a conservative
central estimate (range +0.05…+0.20) derived from those episodes alone — never
tuned to a book's target band (calibration condition 1). It is the extra vol at
the ~10-delta wing (`skew_reference_delta`), reached per leg and **capped there**
(§2), not at whatever the book's deepest holding happens to be. Understating it
errs toward less apparent protection, the safe direction for a tail program.

---

## 6. Implementation map (what M1.2 changes)

- **`analysis/health.py`** — replace the `include_underlying` / intrinsic crash path
  with §3: hedge-only, repriced, instantaneous. Anchor the scenario at
  `convexity.crash_scenario_pct`.
- **`analysis/candidate.py`** (sizing + strike ladder) — reprice candidates at the
  crash state per §3 (**C4**); keep intrinsic as the floor column only.
- **`roll_status.py`** convexity trigger — no change needed; it consumes the
  corrected metric and stops firing spuriously once the number is right.
- **Mo1 single-source** — `health.py` default (`0.80`), the README figure, and
  `dashboard.yaml` all defer to `convexity.crash_scenario_pct`; delete the local
  constants.

---

## 7. Acceptance tests (normative)

1. **Golden values** — the §4 portfolio reprices to $V_{\text{today}} = \$297{,}715$
   and $V_{\text{crash}} = \$5{,}226{,}004$ within tolerance; convexity =
   **+24.64% ± ε** and the repriced payoff ratio ≈ **17.53×** (skew-aware, per-leg
   wing). A separate no-op test pins the flat baseline at $\kappa = 0$: **+18.0%**,
   $V_{\text{crash}} = \$3{,}895{,}901$, **13.1×**. These values are frozen as the
   engine anchor and read **above** the canonical +10%…+20% band by design (see
   the box at the top of §4) — do not re-derive them against the canon.
2. **Band** — the canonical example (`examples/portfolios/spx_protective_put.yaml`)
   yields convexity within **+10%…+20%** at −25%. Under the flat bump it read
   **+14.25%** (below the pre-4.2 +15% floor, but inside today's +10%…+20% band);
   the honestly-calibrated per-leg skew shock lifts it to **≈+16.1%**, comfortably
   in-band under either band — **so no re-size is needed** (the "record the
   re-size decision either way" outcome). The book is unchanged (two puts,
   5200/4900, 5 contracts each).
3. **Hedge-only invariant** — adding or removing the equity leg does **not** change
   convexity (guards against C1 regressing).
4. **Repriced invariant** — the 30% and 40% OTM legs contribute **> 0** at −25%
   (guards against C4 regressing); the intrinsic-floor column is strictly less than
   the repriced value for any strike beyond the crash move.
5. **Per-leg / composition-independent** — a leg's crash vol depends only on its own
   strike and tenor versus its own ~10-delta wing, so adding a deeper put leaves a
   shallower leg's crash vol unchanged, and a *candidate* priced at a held strike
   reproduces that held leg's per-contract crash value exactly (M1.7).
6. **Single-source** — changing `convexity.crash_scenario_pct`,
   `.crash_vol_shock`, `.skew_steepening`, or `.skew_reference_delta` moves the
   health gauge, the scenario table, the summary ladder, and the roll trigger
   together (identical at equal depth) — all four travel as one `CrashShock`
   (§5/§8).

---

## 8. Known simplifications (documented, not defects)

- **Skew steepening — implemented and unified (M1.6/M1.7).** The deep-OTM wing
  steepens above ATM via `convexity.skew_steepening` (§2), so the shock no longer
  understates convexity on the lowest strikes. Two earlier limitations are now
  **resolved**:
  - **Composition-dependence — RESOLVED (M1.7, `b1f4e3d`).** M1.6 anchored the
    steepening to the book's *deepest held* put, so a leg's crash vol moved with
    what else was held. The anchor is now each leg's **own ~10-delta wing** — a
    property of the strike and tenor alone — so a leg's crash vol is independent of
    book composition.
  - **Book / candidate split — RESOLVED (M1.7 candidate wiring).** The sizing /
    strike-ladder / candidate path priced standalone candidates on the *flat* bump
    (understating their payoffs ≈23% and over-hedging); with the per-leg absolute
    anchor a candidate steepens against its own wing exactly as a held leg does, so
    both now price the crash on one skew function — a candidate at a held strike
    reproduces that leg's per-contract crash value exactly.
  - **Anchor not reaching the book surfaces — RESOLVED (M1.8, `CrashShock`).** The
    book gauges forwarded `skew_steepening` but dropped `skew_reference_delta`,
    falling back to the pricer's own `0.10`. Invisible at the shipped default and
    divergent the moment the IPS anchor moved — the candidate path honoured it and
    the gauges did not. All four pricing inputs now travel as one required
    `CrashShock` (§5), so the basis cannot be partially stated.
  What remains is the shock's **term structure**: one cross-sectional
  linear-in-log-moneyness slope $\kappa$. The *per-leg tenor* is already captured
  (each leg's wing is solved at its own tenor and today-vol), so the open item is
  narrower than before — how the slope itself varies **across** tenors, not the
  per-leg tenor — a natural next refinement.
- **Rates / dividends held constant.** Rates typically fall in a crash; the effect
  is second-order for long puts and is out of scope for this baseline.
- **Single instantaneous horizon.** The crash is modelled as one jump at $t_0$; the
  term structure of a crash path is not modelled here (that is the Monte Carlo
  surface's job — see M3).
