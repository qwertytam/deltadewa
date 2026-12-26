# deltadewa — Implementation Plan

Derived from the full review (`main @ 5998d5d`, reviewed 2026-07-15). This is a
working document: drive Claude Code through it one milestone at a time.

## Decisions locked

- **End goal:** semi-production.
- **Platform:** interactive `hedge_design` → **Dash**; `monitor` → **live view +
  headless report artifact**.
- **Sequencing:** fix the correctness (engine) layer first, *then* rebuild the UI
  in Dash on a trusted engine.
- **Obviated notebook UX findings** (M6, Mo5, Mo7, parts of M5/M2): skip the
  notebook versions; build them correctly, once, in Dash.
- **Docs:** refresh `CLAUDE.md` now (it misdirects agentic tooling); defer the
  rest of the doc sweep to post-migration.
- No backward/legacy compatibility required — clean changes welcome.

## Working agreement (applies to every milestone)

- **Plan mode first.** Propose file list + function signatures, get approval, then
  edit. (Matches `CLAUDE.md`.)
- **Tests-first** for anything in `analysis/`, `portfolio/`, `valuation/`,
  `persistence/`. New numeric behavior gets a regression test pinned to a
  handbook/IPS reference value.
- **One PR per milestone**, small conventional commits.
- **The gate must be green before "done":** `ruff check .`, `pylint deltadewa`
  (10.00), `mypy deltadewa` (strict), `pytest`. The clock-shift probe (M1.11)
  is deliberately **outside** this list — see there for why. (`nbqa ruff` +
  headless notebook execution were part of this gate until M2.6 retired them
  from CI — the app + report tests now cover both notebook surfaces; see
  M2.6's close-out for the coverage mapping. Stage 4.3 then deleted the
  notebooks and the `nbqa`/`nbstripout`/`jupytext` toolchain outright.)
- Read the sibling module before adding to it; match its style.

---

## Phase 0 — Tooling & memory (do literally first; < 1 session)

**Status: done** — PRs #186, #187, #188.

Highest leverage per line, because it makes every later Claude Code session and
every gate run more reliable.

- **M0.1 — `CLAUDE.md` refresh.** Fix the stale "Work in progress" section (sizing
  / strike-ladder / monetization are done, tested, and wired), the handbook path
  (`examples/` → `docs/`), and the test count (~47 → 70 files / 1,009
  tests, as of the 2026-07-15 review). <!-- Every raw test/file count in
  this doc's milestone close-outs is a dated snapshot, not the current
  suite size — deliberately not kept fresh, because a hardcoded number
  here re-drifts by design and no gate step catches it (this exact figure
  did, within the same phase). See #207. Current size:
  `poetry run pytest --co -q | tail -1`. -->
- **M0.2 — Gate hygiene (Mi3, tooling not docs).** Resolve the ruff D203/D211 and
  D212/D213 warnings, the pylint `W0012` from ruff rule names sitting in pylint's
  disable list, the pre-commit ruff pin (`0.14.9`) vs dev-group (`>=0.5.3`), and
  the mypy cache built under 3.14 against a 3.11 pin. *These degrade the gate you
  run every milestone — treating them as tooling, not the deferred doc sweep. Say
  the word if you'd rather defer.*

---

## Phase 1 — Correctness release (platform-independent)

All in `analysis/` / `portfolio/` / `valuation/` / `persistence/`. No UI. Survives
the migration unchanged. Maps onto the review's P0 + P1.

### M1.1 — Stop data loss & silent mispricing (P0)

**Status: done** — PRs #189, #190.

- **C3** — preserve `entry_spot`, `entry_date`, `entry_premium`, `position_id`
  through `update_market_conditions()` (`core.py:471-496`). ~5 lines.
- **C2 (logic half)** — serialize `exercise_style` in JSON export/import and honor
  it on YAML import; default imports and factory from the IPS style; align
  `default_exercise_style` propagation in the import-apply step
  (`persistence.py:152-178,377-420,466-475`; `export_controls.py:264-280`). *The
  editor-dropdown default (`portfolio_controls.py:175`) is deferred to Dash.*
- **M4** — `set_volatility()` routes through `update_volatility()` so the displayed
  vol updates the QuantLib quote and invalidates the Greek cache
  (`core.py:154-162`).

**Acceptance:** European book → save JSON → reload stays European (no silent
American re-mark); moving the rate/dividend inputs preserves cost basis and
identity; `set_volatility(0.33)` reprices the leg. Round-trip + reprice regression
tests added.

### M1.2 — Crash-metric correctness core (P1, the flagship)

**Status: done** — PRs #192, #193. Spec: `docs/repricing-methodology.md`.

- **C1** — reimplement crash convexity per the handbook ([Crash
  Convexity](https://qwertytam.github.io/deltadewa-handbook/part-6/crash-convexity/)):
  hedge-only,
  repriced at the crash spot via `BatchPricer`, with a configurable crash-vol
  shock, anchored at the IPS −25%. Remove the `include_underlying=True` /
  intrinsic path from the metric (`health.py:40-70`, `pnl.py:43-60`).
- **C4** — reprice sizing / strike-ladder candidates at the crash spot
  (`candidate.py:61-68`) with the same vol shock; keep intrinsic as an explicit
  "floor" column only.
- **Mo1** — single-source the crash scenario (−25%) from the IPS; remove the
  −20%/−25% split (`health.py:40` default `0.80`, README, `dashboard.yaml`).

**Acceptance (as shipped):** regression tests pin the methodology §4 worked
example — hedge value today ≈ $297,715, in crash ≈ $3,895,901 (13.1×), convexity
**+18.0%**, intrinsic floor ≈ $759,000 — on the conformant $20M book, which lands
inside the +15–25% band with `meets_target` true; the `roll_status` convexity
trigger stops firing spuriously. The §4 book ships as a loadable example
(`examples/portfolios/spx_tail_20m.yaml`); the band assertion anchors on it, not on
`spx_protective_put.yaml` (invariants only there).

> **Superseded by M1.6.** The skew-aware shock recomputed these §4 anchors to
> crash ≈ $4,788,166 (16.1×), convexity **+22.5%** (still in-band); V_today
> ($297,715) and the intrinsic floor ($759,000) are unchanged. The flat values
> above (+18.0% / 13.1×) are now pinned as the `skew=0.0` no-op proof.

### M1.3 — Decision-layer definitions (P1)

**Status: done** — PR #194.

- **M1** — redefine `delta_drift` as drift of the *hedge's* delta versus a stated
  target hedge ratio (new IPS field), not distance from full neutrality
  (`health.py:101-118`, `hedge_triggers.py:165-169`); fix the gauge range/coloring
  assumptions and the unset-`underlying_quantity` degenerate-0 case.
- **M3** — reprice live legs at the horizon via `BatchPricer` in Monte Carlo and
  expiry P&L instead of valuing all legs at intrinsic at the nearest maturity
  (`monte_carlo.py:127-170`, `pnl.py:28-69`); explicitly label the risk-neutral
  drift (stop presenting "probability of profit" as real-world); swap in
  `vectorized_pnl_at_expiry` and correct the perf docstring.
- **Mo4** — compute a true vol-regime percentile from the VIX history the provider
  already downloads, or relabel honestly as min-max normalization
  (`health.py:155-183`).

**Acceptance:** a laddered −30% @ 12m book shows the live 18m/24m value
(not $0) in both MC and crash; delta-drift reads sanely against target on the
conformant book; the regime figure is a real percentile or honestly named.

### M1.4 — Config & trigger hygiene

**Status: done** — PR #195.

- **Mo2** — move the `hedge_cost_verdict` thresholds out of `dashboard.yaml` into
  the IPS (policy vs presentation) (`market_environment.py:284-291`); dedup the
  vol band (0.15/0.35, currently in three places) and the skew bands (fractions
  vs percentiles) to one source; delete the validated-but-unused
  `ips.pricing.american_use_closed_form` knob (`ips_config.py:154`).
- **Mo3** — use `portfolio.valuation_date` not `now()`
  (`hedge_triggers.py:160`, `roll_status.py:231`); complete the `from_ips` mapping
  (expiry / gamma / theta-excellent are hardcoded); recalibrate the inert gamma
  bands (10/30 vs measured 0.23) to SPX scale or drive from IPS; add
  beta-adjustment (handbook [Beta-Adjusted Hedge Sizing](https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/));
  make `underlying_quantity` fail loud rather
  than degrade metrics to 0.
- **Mi4 / Mi5 / Mi6** — naive-timestamp DTE (`position_detail.py:48`);
  `include_underlying` default mismatch between scalar and vectorized P&L;
  silently-dropped unsolvable ladder rungs; IPS `annual_carry_pct` default
  `2.0` → `1.0` (align to the handbook family-office ceiling it cites).

  **Mi4 closed by Stage 4.4 (#182).** This line only ever scoped the naive-DTE
  item, which M1.4/#195 made moot; the `load_ips_config` path-typing and
  UTC-display halves were never assigned to a milestone, which made the index
  read as more closed than it was. Stage 4.4 took all three, and found the
  defect underneath the first: M1.4 had corrected the *base* of the day count
  (wall clock → `valuation_date`) but left the timestamp subtraction, which
  floored every displayed DTE a day below the tenor the book was priced on.
  `deltadewa/clock.py` is now the single source for both the program's trading
  date and its day counts. Currency configurability is split out as #264.
- **Crash vol-shock single-source** — tie `crash_vol_shock` to
  `crash_scenario_pct` so the two cannot diverge: when a crash scenario is
  supplied, the vol shock must be sourced from the IPS too. Remove the independent
  `= 0.0` fallback in `health.calculate_health_metrics` (retired in #435; see
  `part-x-coverage.md`) and `crash_payoff`
  (`compute_crash_convexity`) so a supplied scenario can never be repriced
  spot-only by omission. M1.2 made the `calculate_crash_convexity_pct` primitive
  require `crash_vol_shock`; this closes the same gap at the metric-assembly
  callers, where the `= 0.0` degradation default still pairs with a non-`None`
  scenario. Absent IPS must **disable** the crash gauges (the
  `crash_scenario_pct is None` path), not silently reprice at a 0.0 shock — same
  fail-loud-not-degrade discipline as `underlying_quantity` above.

- **Canonical example convexity — measured, decision made (2026-07-19).**
  `examples/portfolios/spx_protective_put.yaml` reads **+14.27%** under the shipped
  flat vol bump — ~0.7pp under the 15% floor. Measured alternative: under a modest
  crash-skew steepening the *same* book reads **+15.4%** (in band). **Signed off:
  refine the shock, do not re-size.** No sizing change made. Full rationale and the
  work itself now live in **M1.6** below.

**Acceptance:** what-if valuation dates move trigger/roll logic; no threshold
defined in two places; the shipped carry default matches its own handbook; a
supplied crash scenario can never be repriced with a spot-only (`0.0`) vol shock,
and a missing IPS disables the crash gauges rather than repricing spot-only.

### M1.5 — Engine test backfill (Mo6, the part that must precede re-skinning)

*Order within Phase 1: FIX 1 (to green) → M1.5a (exercise-style) → European-parity → health.py → stress.py → approx sweep → close-out. Tests are written against the post-M1.5a signatures.*

- Add the European-parity suite (the SPX-critical path has 3 tests vs 17 for the
  American default), direct tests for `health.py` (the gauge brain), and pin every
  C1–C4 / M1 / M3 behavior. Convert the most fragile `float ==` assertions to
  `pytest.approx` where crash-repricing introduces small numerical variation.
- Add characterization tests for `dashboard/stress.py` (~1,440 lines, zero
  coverage) **before** M2.1 extracts it — grid shapes, monotonicity, real time
  value via `BatchPricer`, cache-hit reuse reproducing first-pass values exactly,
  and a small golden grid on `spx_tail_20m.yaml`. These exist to make the
  extraction a provably pure refactor.

- **Residual from M1.4 — last spot-only degradation path (must land before the
  tag).** `crash_payoff.compute_crash_convexity` still takes
  `ips_convexity: IpsConvexity | None = None` and derives
  `vol_shock = ips_convexity.crash_vol_shock if ... else 0.0` (`crash_payoff.py`
  ~L363). When `ips_convexity` is omitted the fallback does **not** merely drop the
  IPS-anchored row: it reprices the **entire curve and every scenario row**
  spot-only, understating all 51 grid points while still looking plausible. It is
  documented in a comment rather than surfaced, and the M1.4 tie closed this at
  `health.calculate_health_metrics` (retired in #435) but not here.
  **Resolution — separate the pricing input from the policy target.** Make
  `crash_vol_shock` an **explicit required parameter** of
  `compute_crash_convexity` (and of the `scenario_rows` wrapper at ~L447), so
  every caller must state the shock it is pricing with and no path can reprice
  spot-only by omission. Keep `ips_convexity` optional, but **only** for the
  target-band comparison (`target_min_pct` / `target_max_pct`) — it must no longer
  carry a pricing input. Update the two call sites
  (`crash_payoff.py:447`, `dashboard/crash_payoff_display.py:185`) to source the
  shock from `IpsConvexity.crash_vol_shock`. Same fail-loud-not-degrade discipline
  as `calculate_crash_convexity_pct` (M1.2) and `underlying_quantity` (M1.4).
  **Status: signatures done (commit `33f8fbd`); NOT yet green** — 21 tests still call
  `compute_crash_convexity()` without the required shock. Updating those call sites is
  part of this fix, not a follow-up: the PR merges only once the gate is green. Tests
  that assert a §4 golden must pass the shock that golden was computed with (`0.15`);
  others pass an explicit realistic value.

**Acceptance:** each fix above is guarded by a test that fails on the old
behavior; the `stress.py` characterization suite passes unchanged across the M2.1
extraction; **no crash-repricing entry point retains a defaulted vol shock** —
pinned by a test asserting `compute_crash_convexity` cannot be called without an
explicit `crash_vol_shock`, plus a repo-wide check that no `= 0.0` (or otherwise
defaulted) vol-shock parameter survives in any crash path.

### M1.5a — Remove forbidden American exercise-style defaults (own PR, before the tag)

**Status: signatures drafted, rollout deferred to this milestone.** Surfaced by the
M1.5 audit. This is a genuine correctness defect, not hygiene, so it gates the tag:
`ExerciseStyle.AMERICAN` is the silent default at `valuation.py:64`,
`portfolio/position.py:20`, `portfolio/core.py:40`, `portfolio/factory.py:141`, and
`persistence.py:352,463,568`, while `README:46-51` states the American approximation
overstates SPX puts (+2.3–4.8%) and **must not be used**. Forgetting the argument
selects a forbidden model. M1.1 fixed serialization round-trips but left the
construction path; the review's own C2 note asked to make the constructor default
explicit-only. `test_factory.py` currently rides the American default silently.

**Why it needs a strategy.** ~70–90 call sites across 18–20 files (production +
fixtures). A single giant edit is unreviewable and error-prone. Two design points make
it tractable and correct:

- **Two layers, two treatments.** Low-level *pricing primitives* (`OptionValuation`,
  `OptionPosition`) make `exercise_style` **required — no default**; that is where the
  "impossible to silently get American" guarantee lives. The *config/file boundary*
  (`OptionPortfolio`, `factory.py`, `persistence.py`) must **resolve the default from
  the IPS** `default_exercise_style` when a per-position value is absent, and error if
  neither is present — never fall back to a hardcoded `AMERICAN`. (A portfolio YAML may
  legitimately omit per-leg style and expect the program default, which for SPX is
  European.)
- **Let mypy drive the rollout.** Once a parameter is required, `mypy --strict` names
  every missing call site precisely — turning "find 70–90 sites" into a mechanical,
  tool-guided sweep rather than a manual grep. Fix exactly what mypy flags, per layer.

**Sequenced rollout — one commit per layer, gate green after each (never a giant red PR):**

1. **Primitives required.** `exercise_style` required on `OptionValuation` (`valuation.py:64`)
   and `OptionPosition` (`position.py:20`). Lead with a **fixture sweep**: update the shared
   test fixtures/`conftest` to construct with explicit style so most test call sites inherit
   rather than being hand-edited; in particular re-point `test_valuation.py`'s American
   fixture (~L142) — this dovetails with M1.5's European-parity work below.
   Commit: `fix(valuation): require explicit exercise style on pricing primitives`
2. **Boundary resolves from IPS.** `OptionPortfolio` (`core.py:40`), `factory.py:141`,
   `persistence.py:352,463,568`: replace the hardcoded `AMERICAN` default/fallback with
   resolution from the IPS `default_exercise_style`; error (fail loud) when neither
   per-position nor IPS supplies one. Void the "preserve legacy behaviour" comment — no
   back-compat is required. Commit: `fix(portfolio): resolve exercise style from IPS, no American fallback`
3. **Structural guard.** A test that constructing a primitive without a style is a
   parameter/type error, and a repo-wide check that no `= ExerciseStyle.AMERICAN` default
   survives in any signature. `test_factory.py` and other fixtures now assert the style they
   actually intend. Commit: `test(valuation): guard against forbidden American defaults`

**Acceptance:** no `= ExerciseStyle.AMERICAN` default survives anywhere; constructing a
pricing primitive without a style fails (mypy + runtime); the config/file boundary sources
its default from the IPS and errors when none is available; the full gate is green after
every commit, not just at the end.

> **Ordering:** M1.5a lands **before** the M1.5 test backfill (B–E) so those tests are
> written against final constructor signatures, and **before** the tag. FIX 1's 21-test
> cleanup can land in parallel; M1.5a's fixture sweep and M1.5's European-parity suite
> touch the same fixtures, so do M1.5a first.
>
> **Checkpoint:** at the end of Phase 1 the monitor notebook is unchanged but now
> shows correct numbers. Tag a **"correctness release"** here before touching UI.

### M1.6 — Skew-aware crash shock (deliberately *after* the correctness tag)

**Status: DONE (2026-07-21).** Landed on `feat/skew-aware-crash-shock` in two
commits: `a639199` (mechanism, default off, byte-for-byte no-op proof) and
`b29d750` (adopt `0.10`, wire the four book-convexity surfaces, recompute the §4
goldens + methodology). Sequenced post-tag on purpose: nothing failed beforehand
(the canonical book asserts invariants only; the band test anchors on the §4
fixture), so doing it against a tagged baseline gave a clean before/after on a
stable reference point.

**Resolution (auditable close-out).**

- **Calibration — signed off, from history alone.** `skew_steepening = 0.10`:
  extra vol at the deepest OTM tail over ATM, weight **linear in log-moneyness**
  `ln(S/K)` (0 at ATM → 1 at the deepest held put). Anchored on 2008/2020
  index-put skew, where the ≈10-delta wing steepened **15+ vol points** over ATM at
  the peak; 0.10 is a conservative central estimate (range 0.05–0.20), derived
  before observing where the book lands (condition 1). See
  `docs/repricing-methodology.md` §2/§5.
- **Recomputed §4 goldens (skew-aware):** convexity **+18.0% → +22.5%**, payoff
  **13.1× → 16.1×**, V_crash **$3,895,901 → $4,788,166**. V_today ($297,715) and
  the intrinsic floor ($759,000) are unchanged — skew is a crash-state effect only.
  The flat baseline is still pinned as the `skew=0.0` no-op proof.
- **Canonical book re-measured — NO re-size.** `spx_protective_put.yaml` reads
  **+16.55%** at −25% under the adopted shock (`crash_vol_shock` +0.15,
  `skew_steepening` +0.10), **+1.55 pp above the +15% floor** — vs **+14.27%**
  under the old flat bump (0.73 pp under). The honestly-calibrated shock lifts it
  into band with margin, so the book is conformant and **no sizing change is made**
  (honors the 2026-07-19 sign-off, "refine the shock, do not re-size").
- **Deferred → now tracked as M1.7 below:** sizing / strike-ladder / candidate stay on
  the flat bump — they price *standalone* candidate strikes, where each candidate
  would be its own tail and receive the full steepening (overstating shallow
  payoffs → undersizing the hedge); wiring them needs a per-strike skew anchor.
  Also deferred: the shock's **term structure** (M1.6 ships one cross-sectional
  log-moneyness slope; tenor-dependence not modelled — methodology §8).

**Motivation.** The shipped flat bump (`+0.15` on every leg) is documented-
conservative on the low strikes (methodology §8): crash skew steepening is an
empirical fact — deep-OTM puts reliably gain more IV than ATM in a sell-off.
Measured on `spx_protective_put.yaml`: **+14.27%** flat vs **+15.4%** under a
modest steepening (deep-OTM tail `+0.05` over ATM); `~+0.03` at the tail already
clears the floor (14.97%). *(These were exploratory sensitivities; the calibration
signed off from 2008/2020 history was `+0.10`, under which the book reads **+16.55%**
— see the Resolution block above.)*

**Work.** Add an optional `convexity.skew_steepening` to the IPS, consumed by
`analysis/crash_repricing`, lifting deep-OTM IV more than ATM. Zero steepening is
the default and must reproduce today's numbers **exactly**.

**Three conditions on how it is done:**

1. **Calibrate independently, never to the band.** The steepening parameter must be
   derived from historical crash episodes (2008 / 2020 index skew) with sources
   cited — *then* observe where the canonical book lands. If an honest calibration
   leaves it under the floor, the example gets re-sized after all. Deriving the
   parameter from the desired outcome would convert a correctness fix into
   motivated reasoning — the exact failure mode Phase 1 exists to undo.
2. **Treat it as a methodology change, not a parameter.** It moves *every* crash
   number — gauge, payoff ratio, sizing, strike ladder, roll trigger — and
   invalidates the §4 golden anchors (`+18.0%`, `13.1×`, `$3,895,901`, `$759,000`).
   Recompute the goldens, rewrite methodology §2 / §4 / §8, and update the
   regression fixtures in the same change.
3. **Keep the flat bump shipping until then**, as the documented default.

**Acceptance:** `skew_steepening = 0` reproduces the current §4 goldens exactly
(no-op proof); the calibration is documented with sources; §4 goldens and the
appendix are recomputed together; `spx_protective_put.yaml` is re-measured under
the honest calibration and the re-size decision recorded either way.

---

### M1.7 — Unify the crash-shock skew across book and candidate surfaces

**Status: DONE (closed 2026-07-25).** Per-leg re-anchor, candidate wiring,
methodology re-golden, and the regression guards all landed; the full gate is green
and every acceptance number was re-confirmed from the engine at close-out (table
below). Promoted from M1.6's deferred sub-bullet because it is a cross-surface
inconsistency with a directional bias, not a cosmetic gap — and closed before M2.3
surfaces the sizing workbench in Dash, so book and workbench cannot disagree in
front of a user.

**Resolution.** Landed in two commits, full gate green after each:

- **`b1f4e3d` — per-leg wing re-anchor.** `_leg_crash_vol` anchors each leg's
  steepening to its own ~10-delta wing (`skew_reference_delta`, IPS-configurable,
  default 0.10), capped there; `_tail_log_moneyness` / `_skew_weight` deleted. The
  function takes no book context, so a leg's crash vol is composition-independent.
  §4 re-goldened in place at **+24.64%** (17.5×, `V_crash` ≈ $5.23M); canonical
  **+16.11%**, neither re-sized; `skew = 0.0` still a byte-for-byte no-op.
- **`fix(sizing)` — candidate wiring (this commit).** `evaluate_candidate` takes
  the skew as **required** params; `size_hedge` and `build_strike_ladder` source
  them from `ips_config.convexity`. The flat-bump split is gone: a candidate at a
  held strike reproduces that leg's per-contract crash value exactly, and the
  sizing payoff agrees with the gauge at equal depth.

**Still-deferred follow-ups (tracked; not blocking M1.7 acceptance):**

- ~~**Book surfaces source `skew_reference_delta` from the IPS.**~~ ✅ **RESOLVED
  (M1.8, closed 2026-07-26).** `crash_payoff` / `health` / `roll_status` no longer
  inherit `crash_hedge_value`'s `0.10`; the anchor reaches every book surface and
  the scenario grid. Two points worth recording about *how* it was closed:

  - **Closed with a `CrashShock` pricing object, not by passing `IpsConvexity`
    down.** Handing the pricers the policy object would have been fewer lines and
    would have fixed the anchor just as well — but it would have put
    `target_min_pct` / `target_max_pct` on the pricing path, collapsing the
    separation M1.5 established deliberately. With the band travelling alongside
    the pricing inputs, a caller that omitted policy would silently change *what
    gets priced*, not merely lose the band comparison. `CrashShock` carries the
    four pricing fields and nothing else; `compute_crash_convexity` and
    `build_strike_ladder` still take `ips_convexity` separately, for
    `meets_target` only. Two tests pin the object's field list.
  - **The pylint arity block is gone because one object replaced four scalars.**
    The deferral's stated blocker was `max-args = 8`: `_build_scenario_rows`,
    `_leg_crash_vol`, and `evaluate_candidate` each sat at exactly 8, so a fourth
    scalar was an `R0913` failure. Bundling *reduced* arity everywhere it touched
    — `_leg_crash_vol` 8→6, `_build_scenario_rows` 8→7, `evaluate_candidate` 8→5,
    `crash_hedge_value` 6→3 — so the fix arrives with headroom rather than a
    `# pylint: disable`. pylint stays at 10.00/10.

- **Crash-shock term structure** — one cross-sectional slope, no tenor dependence
  (methodology §8).
- ~~**Notebook crash-panel wiring**~~ ✅ **RESOLVED (M1.9)** — both notebooks now
  pass a `CrashShock` to `NetHedgeSummary` and `compute_crash_convexity`; the
  latter had been raising `TypeError` on a required kwarg since M1.4.

**Resolved since (auditable close-out):**

- **Methodology doc re-golden — RESOLVED** (`feat(crash): re-golden §4 …`).
  `docs/repricing-methodology.md` §2/§4/§5/§7/§8 rewritten under the capped
  per-leg ~10-delta anchor — the numbers `b1f4e3d` moved (the split the policy
  forbids, now closed in one commit): §4 = **+24.64% / 17.5× / $5.23M** (V_today
  and the intrinsic floor unchanged); canonical **asserted in-band at ~+16.1%**
  and not re-sized; §8 marks composition-dependence and the book/candidate split
  resolved, leaving the shock's term structure as the remaining simplification.
- **Structural regression guards — RESOLVED**
  (`test(crash): guard skew consistency, composition invariance, and ceiling
  proximity`). Five load-bearing M1.7 properties are now pinned so a future
  re-calibration can't silently break them: (1) §4 anchored on the **convexity
  value** (+24.64%, riding 0.36pp under the +25% ceiling by design), not the
  `meets_target` boolean; (2) health gauge == roll trigger == summary ladder ==
  crash_payoff scenario table at equal depth under the skew-aware shock; (3)
  **composition invariance** as a first-class byte-for-byte test (no leg's crash
  vol depends on what else the book holds); (4) **no-op** — `skew_steepening=0.0`
  reproduces the flat baseline byte-for-byte at the primitive; (5) **fail-loud** —
  `skew_steepening` is now required (no default) on the health gauge, mirroring
  `crash_vol_shock` (M1.4/M1.5), with source guards confirming the roll trigger and
  scenario table source it from the IPS.

**M1.7 CLOSE-OUT (DONE, 2026-07-25).** Full gate green (pytest 1332 passed /
2 xfailed, mypy clean, ruff check + format clean, pylint 10.00/10) and every
acceptance number re-confirmed from the engine at close-out:

| Property | Confirmed |
| --- | --- |
| §4 book convexity | **+24.64%** (V_crash ≈ $5.23M, 17.5×) — rides 0.36pp under the +25% ceiling |
| Canonical convexity | **+16.10%** (valuation 2026-07-25; ≈+16.1%) — in-band, +1.10pp over the +15% floor, not re-sized |
| Book == candidate at equal depth | per-contract crash payoff identical (K5280: $109,754.31 on both paths) |
| Composition invariance | a held leg's crash vol is byte-identical after adding a deeper put |
| `skew = 0` no-op | V_crash byte-identical to the parameter-omitted call |
| No silent skew default | no production crash path reprices flat by omission (below) |

**Decisions (recorded against the measured numbers, not preference).**

- **D3 — faithful ~10-delta wing anchor, not a %OTM proxy.** The steepening anchors
  to each leg's own ~10-delta wing, solved per leg (`_solve_wing_strike`). A
  fixed-%OTM proxy only preserved §4's band because §4's tail happens to sit at
  40% OTM — a property of *that book*, not of the calibration; on a book whose tail
  sits elsewhere the proxy misplaces the anchor. The delta wing is a market-faithful
  reference that holds for any book.
- **D5 — cap the steepening at the wing, never extrapolate.** No skew calibration
  exists beyond the ~10-delta wing, so extrapolating the slope past it would
  fabricate deep-tail IV; holding it flat under-states it (the conservative direction
  for a tail program). Measured: capping returns §4 from the **uncapped +27.71%**
  (out of band, over the +25% ceiling) to the **in-band +24.64%** — the cap is what
  keeps a faithful anchor in-band.
- **D4 — no canonical re-size.** The canonical reads **+16.10%** under the honest
  per-leg model — **cap-invariant** (its legs are shallower than their own wings, so
  the cap never binds: capped == uncapped == +16.10%), **+1.10pp over the +15%
  floor**. That in-band reading is a property of the honest model, not of M1.6's
  book-relative artifact (which inflated the shallow leg's steepening by tracking the
  *deepest held* put). In-band on the honest number ⇒ no re-size.
- **§4 re-goldened in place at +24.64%**, riding **0.36pp under the +25% ceiling by
  design** (a deliberately deep 20/30/40 ladder), pinned by **value, not the
  `meets_target` boolean** (the Prompt E guard), so any re-calibration surfaces as a
  visible number change rather than a silent flip.

**Resolved.** The **book/candidate split** is closed (a candidate at a held strike
reproduces that leg's per-contract crash value exactly) and **composition-dependence**
is closed (per-leg anchor). The **≈23% sizing over-hedge bias** is gone: M1.6's
flat-bump candidate under-stated the tail payoff, so sizing bought ≈23% more carry
than the skew gauge implied; the candidate now carries the same per-leg skew, so the
bias is eliminated.

**No silent skew default.** The shipped `config/ips.yaml` sets `skew_steepening:
0.10` explicitly (it does not inherit the `0.0` policy default); the health gauge and
`evaluate_candidate` **require** the skew (no default); and every book surface (roll
trigger, health metrics, scenario table, crash-payoff display) **sources** it from
the IPS — guarded by `test_skew_steepening_is_required_on_the_gauge` and the roll /
table source guards. The `= 0.0` defaults that remain are deliberate no-op ergonomics
no crash path relies on: the today-value primitive (`hedge_value`, skew-free by
definition), the payoff entry points (all production callers pass skew), and the
`NetHedgeSummary` widget + the `IpsConvexity` dataclass — the same posture
`crash_vol_shock` carries.

**Remaining deferral.** The shock's **term structure** — one cross-sectional slope;
each leg's wing is already solved at its own tenor, so what remains is how the slope
itself varies *across* tenors (methodology §8).

**The problem, one root.** M1.6 anchors the skew weight to the book's deepest held
put (`_tail_log_moneyness` = `ln(S / min(otm_put_strikes))`). Two consequences:

- **Book vs workbench split.** The four book surfaces price crash convexity with
  skew (§4 book payoff 13.1× → 16.1×); sizing / strike-ladder / candidate stay on
  the flat bump because a standalone candidate has no book tail. Net effect: sizing
  on the lower flat payoffs **over-hedges relative to the skew gauge** — ≈ 23% more
  carry in the §4 case. Conservative (over-protect, not under-protect), but a real
  inconsistency and a real carry cost.
- **Book-composition dependence.** Because the anchor is the deepest *held* put, the
  steepening applied to a fixed leg changes when the book's deepest strike changes —
  market skew at a strike is not a function of what else is held.

**Key design decision (the deeper exploration — resolve before implementing).**
Two shapes:

- **(A) Re-anchor to absolute moneyness** — steepening as a slope in vol-points per
  unit `ln(S/K)` (or anchored to a fixed reference wing, e.g. the N-delta strike),
  calibrated from history. Book legs and candidates then use one identical function
  of their own moneyness: the candidate deferral dissolves and the composition
  dependence goes with it. Requires re-deriving the calibration in slope terms and
  recomputing the §4 goldens again.
- **(B) Per-strike skew anchor on the candidate path only** — keep the book-relative
  model, give the candidate evaluator a fixed reference tail so it stops treating
  each candidate as its own deepest strike. Smaller change; leaves the
  composition-dependence in the book surfaces.
Recommendation: (A) — it fixes both consequences at one root and keeps a single
skew function everywhere. Confirm the calibration can be expressed as an absolute
slope consistent with the signed-off `0.10`-at-the-tail figure before committing.

**Acceptance (all met):** one skew function drives book and candidate surfaces; a
fixed leg's crash vol is independent of book composition; the sizing payoff ratio
and the gauge convexity agree at equal depth on the §4 book; goldens recomputed
(methodology doc re-golden tracked as a follow-up above); `skew = 0` still a
byte-for-byte no-op.

> **Note (2026-08-27, 4.2 — the band canon moved).** This is a dev log; the
> entries above (M1.6/M1.7, and the golden-value tables further down this
> file) are left as-written and remain an accurate record of what was true
> when each milestone landed. They are **no longer current policy**. The
> handbook has since settled crash-convexity canon at **+10%…+20% at −25%
> SPX** (was the +15%…+25% these entries cite) and skew-percentile canon at
> **30/70** (was 25/75) — see #344 and `docs/part-x-coverage.md`'s handbook
> staleness-sweep notes. 4.2 (chore/one-canon) moved the *code* defaults
> (`ips_config.DEFAULT_SKEW_LOW_PCTILE`/`_HIGH_PCTILE`, now 30.0/70.0; the
> shipped `config/ips.example.yaml`/`examples/ips/ips_default.yaml` convexity
> band was already 10–20 since #248) to match. The §4 golden book itself
> (`+24.64%`, `$297,715`/`$5,226,004`) is **unchanged and deliberately kept
> that way** — it now reads *above* the canonical band by design, not
> in-band; see the box at the top of `docs/repricing-methodology.md` §4 and
> `tests/test_analysis/test_crash_repricing.py`'s `_ANCHOR_BAND_MIN`/`_MAX`.
> The canonical golden (`spx_protective_put.yaml`, `+16.098902%`) is
> unaffected either way — it sits inside both the old and the new band. 4.2
> also renamed `triggers.roll_time_months` →
> `triggers.roll_at_months_remaining` (#338) and
> `triggers.delta_drift_warn_pct`/`_action_pct` →
> `triggers.delta_ratio_deviation_warn_pct`/`_action_pct` (#335) — both are
> breaking changes for a live `config/ips.yaml`. Also (#338):
> `convexity.cliff_threshold_days` in the shipped example configs moved
> 180 → 150, decoupled from `roll_at_months_remaining`'s 6.0-month default
> (6.0 × 30 ≈ 180 days) so the two no longer read as one setting by
> numeric coincidence — example data only, not a policy or code change.

### M1.8 — `CrashShock`: thread the crash pricing basis as one value object

**Status: DONE (closed 2026-07-26).** Closes the first M1.7 deferred follow-up.

**The defect.** `IpsConvexity` carries four crash *pricing* knobs. M1.7 wired all
four into the candidate surfaces but left the book surfaces
(`health.calculate_crash_convexity_pct`, `crash_payoff.*`, `roll_status`) forwarding
only three — `skew_reference_delta` fell to `crash_hedge_value`'s own `0.10`. At the
shipped anchor the two agree, so nothing was visibly wrong; **move the IPS anchor and
the sizing workbench followed while the gauges did not**, silently re-opening the
book-vs-candidate divergence M1.7 closed. Threading it as a fourth scalar was
arity-blocked: `_build_scenario_rows`, `_leg_crash_vol`, and `evaluate_candidate`
each sat at exactly `max-args = 8`.

**Resolution.** A frozen `CrashShock` (`crash_scenario_pct`, `crash_vol_shock`,
`skew_steepening`, `skew_reference_delta`) in `analysis/crash_repricing.py`, with
`from_ips(IpsConvexity)`, a derived `crash_move`, and `at_pct()` for depth sweeps.
It is **required with no default** on `crash_hedge_value`, `crash_convexity_pct`,
the health gauge, and every `crash_payoff` entry point — extending M1.7's fail-loud
rule from `skew_steepening` to the whole basis. Arity cleared everywhere
(`_leg_crash_vol` 8→6, `_build_scenario_rows` 8→7, `crash_hedge_value` 6→3).

**Pricing and policy stay separate (M1.5).** `CrashShock` carries **no** band
fields; `compute_crash_convexity` keeps `ips_convexity` as its own argument for
`meets_target`, and `roll_status` reads `target_min_pct` / `target_max_pct` straight
off `IpsConvexity`. Two tests pin this structurally.

**Decisions.**

- **D1 — the depth is bundled, with `at_pct()` for sweeps.** The alternative (keep
  `crash_move` a separate parameter) leaves the scenario un-single-sourced and lets a
  call site price a depth unrelated to the IPS.
- **D2 — every field required.** `from_ips` is the intended construction path, so no
  surface can half-state the crash and inherit the rest — the precise mechanism by
  which the anchor went missing.
- **D3 — `evaluate_candidate` keeps its scalar signature.** Scoped to the book
  surfaces; it builds a `CrashShock` inline at its `crash_hedge_value` call, leaving
  `sizing.py`, `strike_ladder.py`, and their tests untouched. Converting it (8→5
  args) is a clean follow-up.
- **D4 — `crash_intrinsic_floor` unchanged.** Takes no vol or skew input, so it is
  structurally outside the defect.
- **D5 — `hedge_value` drops through to `_reprice_leg`.** Today's value has no crash
  state; routing it through `crash_hedge_value` would mean fabricating a zero shock
  whose anchor is never read — reintroducing the very default being removed.
  Numerically identical to the old `crash_move=0, vol_shock=0` call.

**Value-neutral by construction — goldens unchanged, not re-goldened.** Verified by
diffing engine output before and after: **byte-identical**.

| Property | Confirmed |
| --- | --- |
| §4 book convexity | **+24.639527%** (V_today $298,098.88 → V_crash **$5,226,004.24**, **17.5311×**) |
| Canonical (`spx_protective_put.yaml`) | **+16.098902%** — in-band, not re-sized (as-of **2026-07-26**; absolute maturity, so the load is pinned) |
| `spx_tail_20m.yaml` | **+24.641991%** (as-of-invariant: relative `maturity_days`) |
| K5280 per-contract | **$109,754.308967** on both book and candidate paths |
| Per-leg crash vols | K5280 `0.4446183769`; K4620/K3960 capped at `0.4500000000` |
| `skew = 0` no-op | V_crash `3897393.1217789161`, unchanged |

**Regression guards (8 new).** The load-bearing ones move the IPS anchor to `0.05`
and require the health gauge, scenario table, and roll trigger to follow, plus
book==candidate parity at that non-default anchor. **Verified to fail against a
reproduced defect** (a plugin pinning the book path's anchor back to `0.10`): 4 of 5
fail, three with byte-identical before/after values — the silent-no-op signature. The
fifth (cross-surface consistency) passes under the defect *by design*, because the
old code dropped the anchor uniformly; its docstring says so, and it guards against a
future **partial** re-threading instead. Also pinned: `from_ips` field round-trip,
`at_pct` preserving the vol basis, `CrashShock` having no field defaults, and its
carrying no band fields.

**Gate at close-out (2026-07-26):** pytest **1340 passed / 2 xfailed**, mypy
clean, ruff check + format clean, pylint **10.00/10** (the arity gate that
blocked the scalar approach).

### M1.9 — One pricing-input object everywhere (candidate path + widget)

**Status: DONE (closed 2026-07-26).** Completes M1.8: after this there is a
single crash pricing-input object and a single construction path
(`CrashShock.from_ips`) across every surface.

M1.8 converted the book surfaces (and, as a forced consequence, all of
`crash_payoff`). Three callers were left threading the scalars:

- **`evaluate_candidate`** took the four scalars and bundled them internally
  (M1.8 decision D3, deliberately deferred). It now takes `shock: CrashShock`
  — **8 args → 5** — and `sizing.size_hedge` / `strike_ladder.build_strike_ladder`
  build it with `CrashShock.from_ips(ips_config.convexity)`, the same call the
  book surfaces make. Both keep a local read of `shock.crash_scenario_pct` for
  `required_crash_offset` (drawdown-tolerance policy maths, not pricing) so the
  depth has one source within each function.
- **`NetHedgeSummary`** carried `crash_vol_shock=0.0`, `skew_steepening=0.0`,
  `skew_reference_delta=0.10` as ctor defaults. Both notebooks passed only the
  first, so **the summary's crash-convexity ladder priced on a flat bump while
  the health gauge priced it skew-aware** — a live divergence, and the last
  `crash_vol_shock` default on a pricing path. Replaced by a required
  `shock: CrashShock`; the rungs use `shock.at_pct(...)`.
- **Notebook crash cells** (both notebooks) now pass the shock. This also
  fixes the pre-existing `TypeError` in the `compute_crash_convexity` cells,
  which had been calling it without its required kwarg since M1.4 — nbqa mypy
  on the notebooks drops **17 → 15** errors (the remaining 15 are unrelated
  and pre-existing).

**Audit (the acceptance criterion).** After the change:

- no caller threads the crash scalars individually — the only remaining
  `crash_vol_shock=` / `skew_steepening=` / `skew_reference_delta=` sites are
  `CrashShock.from_ips` itself, `ips_config`'s YAML parse into `IpsConvexity`,
  and `default_crash_shock()`;
- **no parameter default for any crash pricing scalar survives** outside
  `IpsConvexity`'s own field defaults, where they belong;
- **no `CrashShock` parameter is optional or defaulted** anywhere — an optional
  one would reopen the M1.5 spot-only bug.

Pinned by three new structural guards: no pricing entry point accepts a crash
scalar in its signature; every one requires `shock` with no default; and both
candidate surfaces construct via `CrashShock.from_ips`.

**Pricing and policy still separate.** `compute_crash_convexity` keeps
`ips_convexity` as its own optional argument for `meets_target` only, and
`build_strike_ladder` reads the band off `IpsConvexity` on its own path.

**Value-neutral.** Goldens byte-identical to the pre-M1.8 baseline: §4
**+24.639527%** / V_crash **$5,226,004.24** / **17.5311×**; canonical
**+16.098902%**; K5280 per-contract **$109,754.308967** on both paths;
`skew = 0` V_crash **3897393.1217789161**.

**Gate at close-out (2026-07-26):** pytest **1343 passed / 2 xfailed**, mypy
clean, ruff check + format clean, pylint **10.00/10**, nbqa ruff clean on
both notebooks.

**Still deferred:** see the M1.10 ledger below.

### M1.10 — Close-out: a structural guard against the whole defect class

**Status: DONE (closed 2026-07-26).** Closes the `skew_reference_delta` work
(M1.8 + M1.9) with a guard aimed at the *class*, not the instance.

**Why a repo-wide guard.** Every regression in this area has been the same
shape — a crash-pricing input carrying a default, so a surface that omitted it
inherited a basis nobody chose:

| Milestone | Input | Silent behaviour when omitted |
| --- | --- | --- |
| M1.4/M1.5 | `crash_vol_shock` | repriced **spot-only** |
| M1.7 | `skew_steepening` | repriced a **flat bump** |
| M1.8 | `skew_reference_delta` | ignored the **IPS wing anchor** |
| M1.9 | all three (`NetHedgeSummary`) | ladder priced **flat vs a skewed gauge** |

Each was previously fixed one input at a time, by a guard naming that input.
`tests/test_crash_pricing_contract.py` replaces that pattern with an **AST scan
of the whole package**: no function anywhere may declare a default for any
crash-pricing parameter, under any of its historical spellings, nor for the
`CrashShock` that now carries them. A *new* entry point reintroducing the
defect fails without anyone having to remember this history.

The scan is verified two ways: it was run against a deliberately reintroduced
default (`crash_hedge_value(skew_reference_delta=0.10)`) and reported it with
an exact file:line; and four meta-guards prove the walk is not passing
vacuously — it must reach >200 functions, must visit each of the six
crash-pricing modules by name, and the default-detector itself is unit-tested
in both directions. `IpsConvexity`'s field defaults are out of scope by
construction: they are dataclass fields, not parameters, and are exactly where
policy should declare its fallbacks.

**Also pinned: the wing cap is not a propagation failure.** Tuning the anchor
moves only strikes *inside* the wing; past it the M1.7 cap holds the steepening
flat at `skew_steepening` (D5 — never extrapolate past the calibration). On the
sizing fixture the 0.10 wing sits at ~21.6% OTM and the 0.05 wing at ~28.3%, so
a 40%-OTM candidate is *correctly* anchor-independent. Both sides of that
boundary are now tested, so a future reader checking propagation on a deep
strike does not read the cap as a regression.

**Verification at close-out.**

| Check | Result |
| --- | --- |
| Anchor propagates — book | gauge, scenario table, roll trigger all move (3 tests) |
| Anchor propagates — candidate | `size_hedge` payoff moves at 20% OTM |
| Book == candidate | equal at equal depth, and at a non-default anchor |
| §4 golden | **+24.639527%** (V_crash **$5,226,004.24**, **17.5311×**) |
| Canonical golden | **+16.098902%** — in-band, not re-sized |
| K5280 per-contract | **$109,754.308967** on both paths |
| `skew = 0` no-op | V_crash **3897393.1217789161**, byte-identical |
| Gate (at close-out, 2026-07-26) | pytest **1357 / 2 xfailed**, mypy clean, ruff clean, **pylint 10.00/10**, nbqa ruff clean |

Goldens are byte-identical to the pre-M1.8 baseline throughout: M1.8/M1.9/M1.10
changed how parameters travel, never what is computed.

**Ledger — still deferred after this work.**

| Item | Status |
| --- | --- |
| **Crash-shock term structure** — one cross-sectional slope, no tenor dependence | Open (methodology §8) |
| **`default_crash_shock()`** — prices `0.15 / 0.0 / 0.10` when `ips_convexity is None` | ✅ Closed in 5.0.0 (#587): deleted. It restated three `ips.yaml` keys that now have no code default, so `crash_scenario_table` takes the IPS and there is no pre-IPS crash basis. |
| **`_shock_to_multiplier`** (`crash_payoff.py`) — defined and tested, called nowhere | ✅ Closed: function and its test deleted in `4ed97bf` |
| **Tier-4 metrics** #12 Liquidity Risk, #13 Delta Drift, #14 Vega Term Exposure | Open. **Corrected by the 2026-08-06 Part X re-audit:** only #12 is data-blocked. #13 (`Δ(−5%) − Δ(0)`) and #14 (vega by maturity bucket) are surfacing gaps the engine already supports — see `part-x-coverage.md`. |

**Ledger — judgment calls made beyond the brief.** Recorded because each
changed the shape of the fix, not just its wording:

| # | Call | Rationale |
| --- | --- | --- |
| J-1 | `hedge_value` reimplemented on `_reprice_leg` rather than routing through `crash_hedge_value` | Routing it would need a fabricated zero `CrashShock` whose anchor is never read — reintroducing the default being deleted. Byte-identical result. |
| J-2 | `crash_intrinsic_floor` left on `crash_move` | Takes no vol or skew input; structurally outside the defect. |
| J-3 | `NetHedgeSummary` first gained a `skew_reference_delta` kwarg (M1.8) before becoming shock-only (M1.9) | Adapting at the call site would have hardcoded `0.10` in a widget — the same defect class being fixed. |
| J-4 | `crash_payoff_display`'s hardcoded `0.15` folded into `default_crash_shock()` | Was a silent duplicate of `_DEFAULT_CRASH_VOL_SHOCK`; consolidating it is what created the tracked `default_crash_shock()` item above. |
| J-5 | `crash_payoff` converted in M1.8 rather than M1.9 | Forced, not discretionary: it calls both converted primitives. |
| J-6 | Two M1.8 guards rewritten after they passed against a reproduced defect | A guard that cannot fail proves nothing; one compared against the pricing primitive rather than a book surface. |
| J-7 | Canonical golden recorded as **+16.0989** | The brief cited +16.12; the engine reads +16.0989. Originally asserted at `abs=0.1` because the reading was valuation-date sensitive; the load is now pinned to **2026-07-26** (the date that figure was measured) and asserted at `abs=0.001`. Confirmed from the engine rather than pinned to a new literal. |
| J-8 | `sizing` / `strike_ladder` read depth back off `shock.crash_scenario_pct` for `required_crash_offset` | That is drawdown policy maths, not pricing, but it should not re-read the config separately. |
| J-9 | Fixed the adjacent broken `compute_crash_convexity` notebook cells | Same one-line pattern in the same cells being edited; leaving a known `TypeError` two cells away would be strange. Scope extension beyond the brief. |
| J-10 | Added a companion test asserting the cap **is** anchor-independent past the wing | The first draft of the candidate propagation test used a 30%-OTM strike and failed — correctly, because of the cap. Pinning both sides stops that being misread later. |

### M1.11 — Clock-shift determinism probe (last thing before Phase 2)

**Status: DONE (closed 2026-07-27).** Phase 2 rebuilds the UI on top of this
suite, so the suite has to be trustworthy in a way that a green run today does
not by itself demonstrate: a test asserting a wall-clock-dependent value passes
until the calendar reaches it, then fails as mystery breakage on an unrelated
branch months later.

**What it caught.** `tests/clockshift_plugin.py` is a pytest plugin that moves
`datetime.now()` / `today()` by *N* days for the whole suite. It found four such
tests in `TestBuildPutValuation` (#205, fixed in `962010a`) — a hardcoded
`2026-10-01` expiry priced against a `now()` valuation date, which would have
started failing in **October 2026**.

**Three load-bearing invariants**, each discovered by a wrong answer and each
carrying a `DO NOT REMOVE` comment, because all three read like tidy-uppable
noise:

| # | Invariant | What breaks without it |
| --- | --- | --- |
| 1 | `numpy`/`pandas`/`QuantLib` are imported *before* the type swap | pandas caches a pointer to `datetime.datetime` in its C layer at import; importing after the swap segfaults in `nattype.__pyx_tp_traverse` — no traceback, no output |
| 2 | The patch is unconditional, **including at shift 0** | `ShiftedDatetime` subclasses the real `datetime`, so once `datetime.date` is patched `isinstance(a_datetime, datetime.date)` is `False`. A green +0 **control** is the only thing separating that type-identity breakage from real date drift |
| 3 | Loaded via `-p`, never a conftest fixture | `-p` imports before conftest and before any test or `deltadewa` module, so import-time constants bind the shifted clock. Patching after collection shifts the library while leaving the test module feeding it unshifted — that once reported **23** broken tests when only **4** were real |

**Where it runs, and why not in the gate.** The probe substitutes a type that C
extensions hold pointers to, so a dependency bump can crash it in a way that has
nothing to do with the code under review. Blast radius, not runtime, is why it
stays out — the suite is ~8s, so the full matrix is ~30s.

- **Nightly, authoritative** — `.github/workflows/clockshift.yml`, the full
  `+0/+90/+1000/+3000` matrix against `main`, `fail-fast: false` so a `+1000`
  failure cannot cancel the `+0` control.
- **Per-PR, advisory** — `clockshift-advisory` in `ci.yml`, `+0/+1000`, with
  `continue-on-error: true`. The author gets the signal in minutes; a probe
  crash can never block the merge. **It must not become a required check.**
- **Locally** — `make test-clockshift` (override `CLOCK_SHIFT_MATRIX` to scope).

**Honest limit.** A *scheduled* workflow runs against `main` and therefore
cannot be a required check. What the nightly delivers is a red run on `main` and
a failure notification within a day of the commit that introduced the drift —
early enough to be attributed, not early enough to be prevented. The advisory
per-PR job is what closes that window, at the cost of not being able to enforce.

**The probe has its own meta-guard.** Same principle as ledger row **J-6** — a
guard that cannot fail proves nothing. `tests/test_clockshift_canary.py` is two
tests, live at *every* shift including 0, with deliberately no `skipif`, no
inverted exit code and no hardcoded golden (a golden inside a determinism canary
would itself drift). They assert the shift reaches **library** code, and that a
DTE-sensitive price moves under it — self-calibrating against one day of theta
rather than a fixed number. They run in the default gate too, where they pin the
unshifted branch and catch a `CLOCK_SHIFT_DAYS` left set in someone's shell.

**Verification at close-out.**

| Check | Result |
| --- | --- |
| Bites proof — #205 bomb reintroduced | default gate **green** (the bomb is invisible today; that is the point) |
| Bites proof — same bomb under the matrix | **red at +90** on exactly the four `TestBuildPutValuation` tests, **+0 control green** |
| Bites proof — bomb reverted | all four shifts green, `make` exit 0 |
| Canary negative control (probe not loaded, `CLOCK_SHIFT_DAYS=90`) | both tests fail — a probe that stops shifting cannot pass silently |
| Gate (at close-out, 2026-07-27) | pytest **1361 / 2 xfailed**, mypy clean, ruff clean, **pylint 10.00/10**, nbqa ruff clean |

**Verified on the pinned interpreter (2026-07-27).** Everything above was first
measured on local Python **3.14** while both workflows pin **3.11** — and the
probe's mechanism (a `datetime.datetime` subclass swapped in around the
`numpy`/`pandas`/`QuantLib` imports) is exactly the kind of thing that is
version- and wheel-sensitive, so that green was not evidence about the
interpreter CI actually runs. Both legs were therefore re-run **in CI**, on
`ubuntu-latest` + `actions/setup-python@v6` → **CPython 3.11.15** with manylinux
wheels, dispatched at `clockshift.yml`:

| Leg | Ref | Run | Result |
| --- | --- | --- | --- |
| Full matrix, clean env (2026-07-27) | `main` @ `6fb7f61` | [30299949442](https://github.com/qwertytam/deltadewa/actions/runs/30299949442) | **all four shifts green** — `1361 passed, 2 xfailed` at +0, +90, +1000, +3000 |
| Bites proof, #205 bomb restored (2026-07-27) | throwaway branch @ `a147534` | [30300061144](https://github.com/qwertytam/deltadewa/actions/runs/30300061144) | **+0 green** (`1361 passed`); **+90/+1000/+3000 red, exactly 4 failures**, all in `TestBuildPutValuation` |

The four, with the assertion each produced once the option had aged past its
hardcoded `2026-10-01` expiry: `test_delta_is_negative` (`assert 0.0 < 0.0`),
`test_price_is_positive` (`assert 0 > 0.0`), `test_vol_override_changes_price`
(`assert 0 > 0`), and `test_exercise_style_from_portfolio` (`RuntimeError:
earliest > latest exercise date`). The fifth restored call site,
`test_returns_option_valuation`, correctly does **not** fail — it asserts
`isinstance`, which is time-independent. That is the shape of the original #205
finding, reproduced on 3.11.

No segfault, and no silent no-op: a failure at +90 requires
`portfolio.valuation_date` to have genuinely moved 90 days *inside library
code*, and the canary would have failed the matrix leg if the shift had stopped
landing. CI-on-3.11 is also stronger evidence than a locally built 3.11 — the
C-extension hazard lives in the wheels, and a macOS/arm64 build would have
swapped the version variable while introducing a platform one. The bomb branch
was deleted from `origin` as soon as the run was read; `main` is the restored
state, and the matrix leg above *is* that restore.

*Runtime on CI:* ~16.4s per shift, so the matrix is ~65s of test time. The
~8s/~30s figures quoted above are a local machine. Neither is the reason the
probe stays out of the gate.

**Two loose ends, closed 2026-07-28.**

**1. The applied shift now reaches the log — and is enforced, not just
printed.** Every caller runs `pytest -q` (the nightly matrix directly, the
advisory job and local runs via `Makefile:17`), and `-q` suppresses
`pytest_report_header`. So the plugin's `clockshift: +N days` line never
reached a CI log and the step name was the only record of the shift — a label
the run never had to live up to. Worse, that header echoed `CLOCK_SHIFT_DAYS`
back: even visible, it was the shift *requested*, never the shift *applied*.

`pytest_report_header` is therefore replaced by a `trylast` `pytest_configure`
in `tests/clockshift_plugin.py` that (a) **measures** the offset in force —
`datetime.datetime.now()` looked up through the module attribute, the same
lookup library code makes, minus the real clock — and writes it through the
terminal reporter, which is not verbosity-gated; and (b) raises `UsageError`
if the substitution is not live, or if the measured offset is not the
requested one. `trylast` is required: `-p` plugins register after the builtins
and `pytest_configure` runs last-registered-first, so at default order the
terminal reporter does not exist yet.

The fix is in the plugin, not the workflows, deliberately. Dropping `-q` would
have been two edits in two files, and any future `-q` would silently undo it —
the same shape of rot as the hardcoded test count. One plugin edit covers the
nightly, the advisory job and `make test-clockshift` at once.

Confirmed on the pinned interpreter by dispatching the matrix at
`ci/clockshift-applied-shift-in-log`
([30368957981](https://github.com/qwertytam/deltadewa/actions/runs/30368957981)),
all four legs green at `1361 passed, 2 xfailed` (2026-07-28), each logging
its own shift
under `-q`:

```text
+0d     clockshift: requested +0 days,     applied +0 days     (Python 3.11.15)
+90d    clockshift: requested +90 days,    applied +90 days    (Python 3.11.15)
+1000d  clockshift: requested +1000 days,  applied +1000 days  (Python 3.11.15)
+3000d  clockshift: requested +3000 days,  applied +3000 days  (Python 3.11.15)
```

The guard is a **fast fail, not a new claim** —
`test_probe_moves_the_library_clock` already asserted the same property one
hook later. What it adds is a clear message before collection instead of an
assertion failure, and coverage if the canary is ever removed. Both branches
were shown to fire (row **J-6** again — a guard that cannot fail proves
nothing): with the swap deleted, all four legs exit 4 **including the +0
control**, which is why the type-identity check is there and not just the
offset check; with the swap live but `now()` no longer adding `SHIFT`, +1000
exits 4 reporting `requested +1000 days, measured 0:00:00.000184`. At +0 that
second branch is vacuous by construction — a zero offset is the correct answer
there — so the +0 control's guard is the type-identity one.

**2. `.mypy_cache/3.14/` — instruction to delete it recorded as a deliberate
no-op.** It is **not** deleted, and still on disk. The instruction rested on a
false premise, mine: this section once said the directory was stale, and that
was wrong. `[tool.mypy]` sets no `python_version`, so mypy targets the running
interpreter — `3.14/` is simply what a 3.14 venv produces, and it regenerates
on the next run. Pinning `python_version = "3.11"` would be worse, not better:
`mypy --python-version 3.11 deltadewa` dies on `numpy/__init__.pyi:737: Type
statement is only supported in Python 3.12 and greater`, because the numpy
resolved *for a 3.14 venv* ships stubs needing ≥3.12. The only honest way to
type-check against 3.11 is to be on 3.11, which the gate does on every push.
**M0.2 stays closed.**

The invariant that actually matters is the ignore, and it holds:
`.gitignore:186` is `.mypy_cache/` — a **directory-level** entry, so no
version subdir can ever be committed, not merely the one that exists today.

```console
$ git check-ignore -v .mypy_cache/3.11/foo .mypy_cache/3.14/bar .mypy_cache/anything
.gitignore:186:.mypy_cache/   .mypy_cache/3.11/foo
.gitignore:186:.mypy_cache/   .mypy_cache/3.14/bar
.gitignore:186:.mypy_cache/   .mypy_cache/anything
$ git ls-files .mypy_cache | wc -l
0
```

## Phase 2 — Dash rebuild (build on the trusted engine)

**Locked decisions (from the UX/deployment discussion):**

- **Audience & purpose.** The monitor's job is *understanding / shared decisions*
  for a non-technical partner reviewing every month or two — not reassurance, not
  idiot-proofing, and **not** the you're-not-around continuity case (explicitly out
  of scope; if the operator is gone the hedge may lapse). Horizon is **months, not
  years** — bias to the fastest correct path, skip long-durability polish.
- **Monitor content.** Organized around the three questions a person asks —
  *what does it cost / what do we get / what are we doing* — **leading with the
  crash** (the partner's focus). A **two-knob scenario explorer** (spot move, vol
  move) with live repricing is the interactive heart of the "what do we get"
  section. Principle: **legible cold, every time** — re-teach as it shows, because
  the reader returns after weeks with no context loaded.
- **Design tool.** Stays a dense expert workshop (used together, ~monthly). No
  simplification budget spent here — it all goes to the monitor.
- **App shape.** **One Dash app, two pages** (`/monitor`, `/design`) sharing the
  engine and data layer.
- **Deployment.** DigitalOcean **VPS** + **Docker Compose** + **Tailscale** for all
  access (MFA via the tailnet sign-in; no public exposure, no login page to build).
  Deploy the *thin* app early (M2.3) so the surfaces are built against the real
  environment.
- **Report.** Emailed weekly heartbeat. Stale-data policy: **send anyway, stamped
  stale, staleness impossible to miss** — never silently skips, never silently
  prices on old data.
- **Backup.** Cheap version: nightly `git commit && push` of `exports/` to a private
  **offsite** repo on a git host other than the VPS's own, so a VPS loss can't take
  the backup with it (which host: see private ops doc). Optional `age` encryption
  if desired.
- **Model & sub-agent usage.** See CLAUDE.md's "Model & sub-agent usage" section: tier
  by step (Haiku for orient/verify/sweep, Opus for M2.1 compute-API design and M2.4 the
  monitor, Sonnet for implementation), and delegate to the read-only agents —
  `fast-processor` (orient), `gate-runner` (code gate), `dash-smoke-runner` (app smoke),
  `doc-sync-checker` (doc drift).

**Sequencing note.** Two deliberate choices: deployment sits *in the middle* (M2.3),
not at the end, so the monitor and design surfaces are built against the deployed
environment rather than guessing at it; and the **monitor (M2.4) comes before the
design tool (M2.5)** because it is the harder design problem with the real
(least-expert) reader, so it gets fresh attention rather than Phase-2 fatigue.

### M2.1 — Extract the compute layer

**Status: done** — commits `550d3f1`, `9ba6a54`, `3d2a1df` on
`m2.1-extract-compute-layer` (PR: "M2.1 — extract the compute layer behind a
shock-driven primitive with a pluggable vol mapping").

Pull the repricing + scenario logic out of `dashboard/stress.py` (and wherever else
it's tangled with notebook display) into clean `analysis/` functions with tests —
organized around **what the surfaces need**, not what the notebook cells call today.
The heart is a *"reprice the hedge at spot −X%, vol +Y%"* function that takes an
**arbitrary set of shocks** (so exposing a third dial later is a UI change, not an
engine change); both the monitor's crash story and the design tool consume it.

**Fix-then-extract** the two `stress.py` xfail bugs from M1.5 first (the
`valuation_date` state-leak at `stress.py:897`, and the `get_portfolio_state_hash`
cache-key gap omitting `underlying_quantity`/`contract_size`/`exercise_style`), then
extract — so the extraction is a provably pure refactor. Pure Python, no Dash yet.
Closes **Mo6**'s stress-coverage gap.

**Findings:**

- **(a) The primitive was never the fork — the vol mapping was.** Before this
  milestone three repricing paths had grown independently: the crash gauge
  (`crash_repricing.py`), the 2D spot/vol grid (`scenarios.py::scenario_grid_spot_vol`),
  and the dashboard's heatmap orchestration. Measured on the §4 golden book at the
  crash overlap point, the naive grid knob underreported the crash-repriced hedge
  value by **25.4%**. Spot-only reprices agreed to the cent — the pricing primitive
  itself was already unified. The entire gap was which vol-shock → sigma' rule was
  applied. This is what `analysis/repricing.py` (`MarketState`, `MarketShock`,
  `VolMapping`) and `crash_repricing.py`'s `crash_skew_vol` now share as one
  vocabulary, per their module docstrings.
- **(b) `days_forward` as the third dial designs out the state-leak, rather than
  patching it.** The M1.5 bug (`stress.py:897`) mutated `portfolio.valuation_date`
  to a shocked value and restored it afterward — a window in which a mid-loop read
  or an exception could observe the shocked state. Making the date shift a plain
  field on `MarketShock` (defaulting to `0`, i.e. "absent is unambiguously
  instantaneous") means every reprice derives its shocked date from the shock
  object and prices through a fresh, scratch `OptionValuation` — there is no
  portfolio mutation to forget to restore. Guarded by
  `TestNoMutationSurvivesInTheScenarioPath` (`test_repricing.py`), which AST-checks
  that neither `scenarios.py` nor `_render_spot_vol_heatmap` ever assigns
  `.valuation_date`.
  - **Residual, deliberately not removed:** `scenario_grid()` (the *time/price*
    grid behind the time-heatmap panel — a separate, older function from
    `scenario_grid_spot_vol`) still ends with a restore-only
    `portfolio.update_market_conditions(...)` call. It never sets a shocked value
    (so it doesn't reintroduce the M1.5 hazard), but it is a real, still-present
    mutation: it exists because `BatchPricer` prices via scratch objects whose
    construction writes QuantLib's *global* `Settings.instance().evaluationDate`
    singleton, which would otherwise leak the last-swept `time_point` into
    unrelated later pricing. Documented in place (`scenarios.py`, at the call
    site) rather than removed.
- **(c) Cross-surface vol-mapping decision (binding for M2.4/M2.5).** `/monitor` is
  **crash-skew throughout** — the health gauge, the two-knob scenario explorer, and
  any heatmap on that page all price through `crash_skew_vol`, so everything on one
  screen agrees with everything else on it. `/design` (the workbench,
  `StressDashboard`) uses `proportional_vol`. The two surfaces differ only because
  they answer different questions — "what does the crash story look like" vs. "how
  does this book behave under a generic vol move" — not because of an accidental
  default. `VolMapping` is **required, never defaulted**, at every entry point
  (`scenario_grid_spot_vol`, `get_or_calculate_spot_vol`, `reprice_legs_at`,
  `reprice_portfolio`) specifically so a caller can't silently fall back to the
  wrong surface's model.
- **(d) The unit-mismatch trap.** Grid `vol_scenarios` are *absolute target average
  volatility levels*; `CrashShock.crash_vol_shock` is *additive*. The two only
  disagree once a book has enough skew for the difference between "shift every leg
  to level L" and "bump every leg by δ" to matter — which is invisible on a flat
  book (both collapse to the same number) and is why mapping-agreement tests must
  use a skewed fixture (`TestMappingsDistinguishOnASkewedBook`), not the flat §4
  golden alone.

**Verified at close-out:** both former M1.5 xfails now pass for real
(`TestSpotVolHeatmapGrid::test_valuation_date_and_engines_unaffected_by_spot_vol_render`,
`TestScenarioGridCacheInvalidationGap::test_cache_miss_on_underlying_quantity_change`);
`TestReprisePortfolioAgreesWithCrashHedgeValue::test_agrees_to_the_cent_at_the_ips_crash_point`
(explorer == crash gauge at the IPS point) and
`TestMappingsDistinguishOnASkewedBook::test_three_mappings_give_three_different_values`
both hold; the M1.5 `stress.py` heatmap characterization suite is unchanged; full
gate green (`ruff`, `mypy` strict, `pylint` 10.00/10, `pytest` — 1394
passed at close-out, 2026-07-29).

### M2.2 — Dash skeleton + shared layer (thin app)

**Status: done** — commits `2020cbd`, `1c3ab2f`, `0a9034d`, `c2f8bfe` on
`feat/m2.2a-observation-provenance` (PR: "M2.2 — Dash skeleton and shared
provenance/session layer").

The app shell, thin but real: the two-page structure (`/monitor`, `/design`), a
shared data-provider wrapper that surfaces as-of timestamps and an unmissable
**STATIC / STALE** banner (**M5**), and server-side session/state — real session
persistence, dirty-flag autosave under `exports/`, import-overwrite guard,
confirm-on-remove (**M6**, built once). App-level smoke tests (Dash testing harness /
Playwright — already a dependency) begin replacing the notebook-execution CI gate.
A running app with plumbing, before either surface is fleshed out.

**Findings:**

- **(a) M5 needed a `Protocol` return-type change, not a wrapper.** Every
  `MarketDataProvider` method returns `Observation[T]` rather than a bare
  value with a parallel provenance-only accessor alongside it. A wrapper
  approach would let a caller reach past it and read the unwrapped value
  directly, silently dropping provenance by omission; making
  `Observation[T]` the *only* return type means skipping it is a type
  error, not a quiet choice a caller can make without noticing.
- **(b) One shared `ProgramState`, not per-session.** There is one hedge
  program and one book, so `state.py` builds a single server-side instance
  (constructed once via `ProgramState.load(...)`, threaded through
  `create_app`) rather than a per-browser-session copy. Saves are atomic —
  write to a temp file under `exports/` and rename over the target — so a
  crash mid-write can never leave a half-written file that the next load
  silently trusts.
- **(c) The app is a pure reader.** `CboeFredProvider(read_only=True)`
  (added this milestone) never issues a live fetch: a fresh cache hit is
  still `CACHED`, anything else falls back to the last cached value as
  `STALE`, and only a totally empty cache raises. A cron job (later
  milestone) is what's expected to keep the cache warm — a feed outage
  degrades the chrome banner to an honest STALE rather than taking the
  dashboard down.
- **(d) The app-test path for `dash-smoke-runner`.** Lives at
  `tests/test_app/` — already exactly what the agent's own instructions
  expect, no agent-file change needed. `dash.testing`'s own browser/runner
  fixtures need `selenium` and `multiprocess`, neither a project
  dependency; the harness (`tests/test_app/conftest.py`,
  `test_app_smoke.py`) instead drives Playwright directly against a
  `werkzeug.serving.make_server` instance. This is the *beginning* of the
  app-level replacement for the notebook-execution CI step, not the end of
  it — that step is retired in **M2.6**; the notebooks still execute today.

**Verified at close-out:** `dash-smoke-runner`'s first real invocation
reports **SMOKE PASSED** (both pages boot and render with no client-side
error, no leaked traceback); full gate green (`ruff`, `mypy deltadewa`
strict, `ruff format`, `pylint` 10.00/10, `pytest` — 1473 passed at
close-out, 2026-07-30); both
`monitor_dashboard.ipynb` and `hedge_design.ipynb` still execute cleanly via
`jupyter nbconvert --execute` — confirming M2.6, not M2.2, is what retires
that CI step.

### M2.3 — Deploy the thin app (the "Phase 2.5", brought forward)

**Status: done** — containerization work landed as commits `fb7000a`,
`3ff5c44`, `a1c979c`, squashed into `3b0e58a` (PR #213) and `46b554b`
(PR #215) on `main`; closed out via PR "M2.3 — deploy the thin app to the
VPS behind Tailscale" after live verification on the provisioned droplet.

Stand up the box *now*, while the app is thin, so M2.4/M2.5 are built and tested
against the real runtime. Provision the DigitalOcean VPS; a `Dockerfile` pinning
Python + QuantLib + every wheel and a `compose.yaml` defining the app, the mounted
`exports/` state dir, and restart policy; install Tailscale on the box and each
laptop; bind Dash to the tailnet. Success = the skeleton reachable by **bookmark**
from the partner's laptop over the tailnet, no public port. Write a one-page
**RUNBOOK stub** (fresh-box recovery: install Docker + Tailscale → clone → restore
`exports/` → `docker compose up -d`); finalise it in Phase 3.

**Findings:**

- **(a) The bind-address decision, not UFW, is the security boundary.**
  Inside the container Dash listens on `0.0.0.0:8050` (`DELTADEWA_HOST`,
  set only in the `Dockerfile`'s `ENV` — the code's own default stays
  `127.0.0.1`, per `__main__.py`). That's safe only because
  `compose.yaml` publishes the port to `${BIND_ADDR:-127.0.0.1}` on the
  *host*, not `0.0.0.0` — Docker inserts published ports into the `nat`
  table ahead of any UFW/iptables rule, so a published port bypasses the
  host firewall entirely. `BIND_ADDR` is set to the droplet's Tailscale IP
  via a gitignored `.env` (RUNBOOK §1); an unset `.env` fails
  locked-down (loopback-only) rather than open. RUNBOOK §2's exposure
  check verifies both directions and is mandatory after any `ports:`
  change.
- **(b) gunicorn over the dev server, one worker.** `ProgramState` is one
  shared in-memory instance per the module's own docs ("one hedge
  program, one instance") — a second worker *process* would fork it into
  an independently-drifting portfolio. `gunicorn --workers 1
  --worker-class gthread --threads 4` gets concurrency from threads
  sharing that one process's memory instead; the default sync worker
  class ignores `--threads` entirely, so `gthread` is required, not
  cosmetic. `deltadewa/app/wsgi.py` gives gunicorn and local dev one
  shared app-construction function so the two paths can't drift apart.
- **(c) `/health` is reserved for M2.6's dead-man's switch, not a bare
  liveness probe.** `factory.py`'s `/health` route is cheap (no
  repricing) but reports `state_loaded` (whether `ProgramState` actually
  restored a persisted file, not just "the process is up") and the
  provenance of the freshest market-data reading, reusing the same
  `assess_market_environment` call `_serve_layout` already makes for the
  chrome banner. This is deliberately more than a liveness check because
  M2.6's monitoring needs to distinguish "container is up" from "the data
  pipeline behind it is actually healthy."
- **(d) QuantLib-in-Docker was a non-issue.** `python:3.11-slim` +
  QuantLib installs from a prebuilt manylinux wheel — no build toolchain
  (gcc/cmake/Boost headers) needed in the image, confirmed both locally
  via colima and on the droplet. Image is 1.32 GB; Jupyter/notebook/
  Playwright remain in the main dependency group and are unused at
  container runtime — a follow-up, not addressed here.
- **(e) The deployed app is deliberately content-free.** What's live is
  the M2.2 skeleton plus this milestone's ops plumbing (Dockerfile,
  compose, `/health`, RUNBOOK) — no monitor/design surfaces beyond what
  M2.2 already shipped. M2.4/M2.5 build their real content against this
  already-live environment rather than deploying blind at the end of
  Phase 2.

**Verified at close-out** (2026-08-03, live on the provisioned droplet over
Tailscale): `gate-runner` green (`ruff`, `mypy` strict, `pytest` — 1500
passed at close-out, `pylint` 10.00/10); `dash-smoke-runner` green (24/24 app-level
tests; both pages render; banner logic for all five provenance states —
live, cached, stale, static, unavailable — verified). On the box itself:
`/health` returns `200` with `state_loaded: false` and
`market_data.source: UNAVAILABLE` — the honest, correct response for a
box that has never run a market-data fetch (M2.6's cron doesn't exist
yet), not a bug; `/monitor` and `/design` both return `200`, and the
rendered chrome shows the matching `UNAVAILABLE` banner and "No as-of
date" stamp — confirming the provenance chain is live end-to-end on the
real box, not just in tests. `docker compose restart app` survives
cleanly: the container is back `Up` within seconds and `/health` is
identical before and after, confirmed from off-box over Tailscale, since
`BIND_ADDR` intentionally leaves nothing listening on the host's own
loopback — an unplanned second confirmation that the exposure design
holds even from the host itself.

### M2.4 — The monitor (lead with the crash)

**Status: done** — commits `dc7f70c`, `083b3cd`, `43b12fc`, `6bea05d`, `51689da`,
`84dea56`, `94079e8`, `5dcd068`, `da4db65`, `641d904`, `c03d177`, `24384b1`,
`541a04b`, plus a partner-feedback fix commit, on `feat/m2.4-engine-gaps` (PR:
"M2.4 — the crash-led monitor").

The partner's surface, and the highest-care work in Phase 2. Three sections, each
answering one question:

- **What is this costing us?** — the carry story: why we pay, how much, that it's
  the price of protection, not a loss.
- **What do we get for it?** — the payoff story, and the interactive heart. The
  **two-knob scenario explorer** (spot move, vol move) lives here, **leading with
  the crash**: the first screen is essentially "here's what happens if it crashes,"
  with live repricing and a clear before/after. Engine takes arbitrary shocks
  (M2.1); the monitor **exposes two**, with room for a third later.
- **What are we doing about it, and why?** — the roll/monetization verdicts with
  their **reasoning surfaced** ("holding because convexity is in band and we're
  outside the roll window," not just a green light).

Through-line: **legible cold, every time** — plain-language framing on every panel,
bands drawn so "in range" is obvious without recalling the threshold; optimise for
the smart reader returning after eight weeks, not the daily expert. As-of stamps and
STALE banners everywhere (**M5**). Resolve **M2** (the inert hedge-success gauge):
omit it until realized-carry tracking exists rather than ship a permanently-neutral
gauge.

**Findings:**

- **(a) The quantity dial is scenario-local, with a structural guard, not just a
  convention.** The scenario explorer's three dials (spot, vol, quantity) never
  call a `ProgramState` mutator — `monitor_scenario.build_scenario` takes
  `quantity` as a plain argument and reprices/recomputes carry against it without
  ever touching `portfolio.underlying_quantity` or triggering an autosave.
  `tests/test_app/test_monitor.py::TestScenarioLocalGuard` pins this by
  exercising every dial across its full range and asserting `state.dirty` stays
  `False` and no new file appears under `exports/` — a reader moving the dials
  cannot accidentally mutate the shared book, and the test would fail loudly if
  a future change made that possible.
- **(b) The dials start at the IPS crash-anchor point, so the explorer *is* the
  gauge at first paint, structurally.** `render()` initialises
  `spot_pct`/`vol_points`/`quantity` from
  `ips_config.convexity.crash_scenario_pct`/`.crash_vol_shock`/
  `portfolio.underlying_quantity` — not just numerically equal to the gauge's
  own inputs, but built through the identical `CrashShock.from_ips(...)`
  pathway the gauge itself uses. `TestAgreement` pins the headline number
  against `crash_hedge_value(portfolio, shock=CrashShock.from_ips(...))` to the
  cent, the structural guarantee M2.1 was built to make possible.
- **(c) `crash_skew_vol` is threaded through every /monitor repricing path, not
  just the gauge.** The vol dial is not a flat vol bump: `CrashShock.to_shock()`/
  `.vol_mapping()` — the pair `build_scenario`, `crash_value_curve`, and the
  curve-reshaping callback all call — routes through `crash_skew_vol`'s
  wing-anchored skew mapping internally, the same basis `calculate_crash_convexity_pct`
  (the gauge) uses. The monitor never assembles a raw `MarketShock` anywhere;
  this is what keeps the scenario explorer's curve and headline number
  consistent with the gauge as the dials move, not just at the default position.
- **(d) Explanatory, not actionable — by omission, not restraint.** The monitor
  has no roll/monetize/edit buttons anywhere; DECISIONS shows a verdict badge
  plus `fmt.roll_verdict_reason` text, band bars, and the monetization
  schedule as read-only numbers. `register_callbacks` wires exactly three
  dials and a reset button, none of which reach a `ProgramState` mutator —
  matching CLAUDE.md's framing of `/monitor` as the "read-mostly book review"
  page, distinct from `/design`'s editor. The legibility pass (3-s.f. headline
  numbers with exact values in a `title` tooltip, band bars for in-range-at-a-
  glance, the collapsed per-leg ledger, and a plain-language rewrite assuming
  no program vocabulary) is what makes that read-only page legible cold rather
  than merely inert.
- **(e) Two partner-facing fixes from the first live review.** Showing the
  deployed page cold surfaced two real gaps no test caught: the spot-shock
  slider's tooltip rendered behind the payoff-curve card (the slider handle's
  own `transform` opens a nested stacking context, so the tooltip's `z-index`
  only won locally — fixed by giving `.dial-row` its own explicit
  `position: relative; z-index` so the whole subtree paints above the graph),
  and the page never showed the reference spot price the shock dials move
  from, despite it already being on `portfolio.spot_price` — added as a plain
  sentence under the "Crash scenario" heading. Neither needed new engine code.

**Verified at close-out:** `gate-runner` green (`ruff`, `mypy` strict,
`ruff format`, `pylint` 10.00/10, `pytest` — 1578 passed at close-out,
2026-08-03); `dash-smoke-runner`
green (79/79 app-level tests, both `/monitor` and `/design` render cleanly),
with `TestAgreement` and `TestScenarioLocalGuard` confirmed passing by exact
node ID. Deployed live to the droplet (RUNBOOK §4) with the repo's own golden
SPX tail-hedge fixture (`examples/portfolios/spx_tail_20m.yaml`) loaded as
demo data — reproduced that fixture's own published numbers exactly ($298,099
hedge value today, $5,226,004 in the IPS crash scenario, 17.5x) before
shipping it, so the partner review was against real, checked economics, not
an empty book. `/monitor` confirmed rendering over the tailnet with an honest
`MARKET DATA UNAVAILABLE` banner (no live market-data provider configured on
the droplet yet — an `[M2.6 TODO]`, not a bug). Partner reviewed the live page
cold; both fixes from that review verified fixed on the redeployed droplet
before commit.

### M2.5 — The design workbench

**Status: done** — commits `933ad5d`, `7d06f82`, `aa91ff9`, `86f49d8` (engine
prerequisites: entry_premium's write path, `underlying_quantity`'s guarded
mutator, the percent/fraction validation seam on both grid specs, and the
Monte Carlo `persist_cache` opt-out), `bbe47b4` (BOOK zone: per-request page,
IPS gate, position editor, guarded import/export), `fe9bc1b` (PLANNING zone:
sizing, ladder, roll, monetization), `782d930` (EXPLORATION zone: stress
heatmaps and MC distribution), `2eee9d3` (the cross-page shared-book
regression test below), `b5b7678` (a finding-ID correction caught while
writing this section — see the note under Mi5/Mi6 below), all on
`feat/m2.5-design-exploration`; closed out via PR "M2.5 — the design
workbench" after live verification on the droplet.

The dense expert tool migrated to Dash — sizing / ladder / monetization / roll
planners on the corrected engine, plus the three notebook stress surfaces
(spot-vol heatmap, time-price heatmap, MC distribution), plus the position
editor. Position editor gains the missing **`entry_premium`** and
**`underlying_quantity`** inputs (**Mo3/Mo7**); reactive panels eliminate the
stale-panel / re-run-cells problem (**Mo7**); the C2 editor exercise-style
default (deferred from M1.5a) lands here, defaulting from the IPS. No red
primary buttons; no leaked tracebacks or `DEBUG:` prints. Import/export via
the guarded session layer (supersedes **Mo5**). Less design agonising — the
reader is the operator.

**Findings:**

- **(a) The IPS gate is page-level, not per-panel — because the editor
  needs it too, not just the planners.** `render()`/`register_callbacks()`
  both short-circuit on `app.ips_config is None` before building anything.
  The planners obviously need policy (sizing targets, ladder bands, roll
  thresholds are all IPS-derived) — but so does the BOOK zone's add-form:
  its exercise-style default has no other source (C2), and without a
  policy to plan against, a bare editor with no planning context isn't a
  useful degraded state, it's just a different kind of broken page. One
  gate, one `_no_ips_layout()`, matching `/monitor`'s own discipline
  (M2.4) rather than inventing a second no-IPS story.
- **(b) Add/remove only — `update_position` exists and stays deliberately
  unwired.** Changing a position on `/design` is remove + add, not an
  in-place edit; there is no "update" form anywhere in `pages/design.py`,
  and no test references `ProgramState.update_position` from this page.
  The reasons: an in-place edit UI has to reconcile *which* fields changed
  against `entry_spot`/`entry_date`/`entry_premium`'s cost-basis semantics
  (a changed strike isn't "the same position, different strike," it's
  economically a different position), and remove+add reuses the exact
  guarded mutators and confirm-dialog discipline the rest of the page
  already has — no new mutation shape to review or misuse.
  `update_position` isn't deleted (other callers may still want it), it's
  just not this page's editing model.
- **(c) Both bases render on one page now, so both are labelled, not just
  the one that might surprise a reader.** PLANNING prices **crash-skew**
  (`CrashShock.from_ips(ips_config.convexity)`, identical to `/monitor`'s
  gauge) and EXPLORATION prices **proportional vol** (every leg scaled so
  the vega-weighted average reaches the dial's level, via
  `proportional_vol` — always passed explicitly to `ScenarioGridCache`,
  never defaulted, M2.1 finding (c)). Four mechanisms carry that split so
  a reader meets it as a design fact, not a bug: a zone header naming the
  basis on both zones; a boundary sentence between them stating the
  expected discrepancy *in advance*; a `basis_chip(...)` on every
  repricing panel (now shared with `/monitor`'s own crash-scenario header,
  so the vocabulary is one program-wide vocabulary, not `/design`-local);
  and honest units — EXPLORATION's spot-vol y-axis is labelled an
  *absolute IV level*, `/monitor`'s dial is labelled an *additive bump* —
  the exact unit mismatch that hid M2.1's −25.4% gap. EXPLORATION
  cross-references `/monitor` by link only; it never re-renders a crash
  number itself, so there is exactly one place either basis's number is
  computed.
- **(d) The grid compute is live-reactive with no Recompute button,
  because the numbers said the button was solving a problem that doesn't
  exist.** Measured on `examples/portfolios/spx_tail_20m.yaml` (3 legs) on
  the corrected engine: spot-vol grid 21×21 (the default resolution)
  **0.061 s**, 41×41 (the slider's max) **0.217 s**, time-price grid
  10×13 **0.003 s**, Monte Carlo 100,000 paths **0.019 s** — all well
  under the threshold where a reader would perceive "frozen" rather than
  "updating." Every dial uses `dcc.Input(..., debounce=True)` or
  `dcc.Slider(..., updatemode="mouseup")` so a drag or keystroke run
  commits once, not per pixel/character; one `ScenarioGridCache` lives on
  `ProgramDashApp` for the app's lifetime (not per-callback), so a dial
  moved back to a value already seen is free; each panel's output is
  wrapped in `dcc.Loading` so the sub-quarter-second case still reads as
  "working." A button would have added a click to every interaction to
  save a cost nobody can perceive, and would have reintroduced exactly
  the stale-panel problem (Mo7) this milestone exists to remove.
- **(e) A finding-ID mislabel, caught and corrected while writing this
  section.** The unsolvable-ladder-rungs surfacing (M1.4's strike-ladder
  bullet, third clause — "silently-dropped unsolvable ladder rungs") had
  been cited in this milestone's own code and tests as finding **"Mi5."**
  That ID already belongs to a different, unrelated, already-closed
  finding — the `include_underlying` scalar/vectorized P&L default
  mismatch, pinned in `tests/test_portfolio/test_pnl.py` and confirmed by
  `tests/test_ips_config.py`'s own `Mi6` comment on the neighbouring
  carry-ceiling fix. The unsolvable-rungs gap was never given its own
  number in the finding index at all — commit `b5b7678` removes the wrong
  ID from `design.py`/`test_design.py` rather than inventing a right one.
  Recorded here so the mistake doesn't get re-copied from this file the
  way it was copied *into* the code from an earlier planning draft.
- **(f) A live-observed, deliberately-deferred gap: `wsgi.py`'s production
  entrypoint still doesn't set `default_exercise_style`.** Confirmed live
  on the droplet, not hypothetically: the sizing panel degrades to its
  own engine-level message ("`portfolio.default_exercise_style` must be
  set before evaluating candidates...") — via `_safe_render`, not a
  traceback — for the box's currently-loaded book, because
  `ProgramState.load(Path("exports"))` in `wsgi.py` never passes
  `default_exercise_style`. This is the exact entrypoint-level gap flagged
  as explicitly out of scope when the BOOK zone landed (`/design`'s own
  add-form always supplies an explicit style per leg, C2, so it never hits
  this path) — live review just confirms the gap is real for any book
  whose portfolio-level default was never set some other way. Not fixed
  here (it's a one-line, already-scoped-out entrypoint change, not a
  `/design` change); worth a small follow-up PR passing
  `default_exercise_style=ips_config.pricing.exercise_style` once the IPS
  config is available at `wsgi.py`'s call site.

**Verified at close-out:** `gate-runner` green (`ruff`, `mypy deltadewa`
strict, `ruff format`, `pylint` 10.00/10, `pytest` — 1669 passed at
close-out, 2026-08-04; one
timing-sensitive perf test, `test_vol_update_faster_than_rebuild`,
flaked once under load and passed cleanly on three immediate reruns —
untouched by this milestone's changes, not a regression); `dash-smoke-runner`
green (124/124 app-level tests, both pages render with no client-side error
and no leaked traceback). `TestSharedBookAcrossPages` (new this milestone)
pins the cross-page guarantee directly: a position added through
`state.add_position` — the real BOOK-zone write path — appears on
`/monitor`'s next render; `entry_premium` flips `/monitor`'s monetization
panel from "no entry price is recorded" to a real gain percentage;
`underlying_quantity` flips `/monitor`'s offset-ratio figure from "n/a" to a
real ratio.

Deployed live to the droplet (`git fetch && git checkout
feat/m2.5-design-exploration && docker compose build && docker compose up
-d`, RUNBOOK §4) and confirmed over Tailscale with a real headless-browser
check (not just `curl`, since Dash's initial HTML response is a client-side
shell — the served `assets/deltadewa.css` was checked first to confirm the
new build, not a stale image, was actually running): both `/monitor` and
`/design` render client-side with zero console/page errors and no leaked
traceback; `/design` shows all three zones (`.zone-book`, `.zone-planning`,
`.zone-exploration`) and 9 basis chips (1 PLANNING header, 4 PLANNING panels,
1 EXPLORATION header, 3 EXPLORATION panels); the MC panel's Plotly graph
renders. Against the live book, `/monitor` and `/design`'s
monetization panels agree on the current hedge gain to one
decimal place — the crash-skew single-source claim (finding (c)), confirmed
live, not just in `TestPlanningZoneAgreesWithMonitor`.

### M2.6 — Headless report + cron + backup (the heartbeat)

**Status: done** — code, docs, and the live droplet deploy all verified
(see close-out below).

The Part VII board report as a parametrised, schedulable entrypoint rendering
deterministic HTML/PDF, with **M8** content: return framing from tracked start/end
book values, realized monetization, and an as-of stamp. Golden-file regression test.
**Stale-data policy: send stamped-stale, impossible to miss.** Host cron drives three
jobs: market-data refresh, the weekly report email, and the `exports/` backup
push. Backup goes to a private **offsite** repo (host: see private ops doc;
optional `age` encryption, deliberately deferred — a backup you can't decrypt is
worse than one you can). The **email-delivery mechanism** was a mail vendor's v3 REST API,
called directly via `requests` rather than adding its SDK as a dependency —
superseded the same day by the provider-agnostic SMTP transport (#229), before
the live verification below. The
notebook-execution CI steps are retired now that app + report tests cover both
surfaces.

- **Weekly-digest-leads-with-change.** The digest leads with what changed since
  last week — verdict crossings, band exits, staleness — rather than repeating a
  near-identical report 52×/year. Return framing shows the week's own carry cost
  alongside the cumulative figure since the first snapshot, so one week of pure
  theta doesn't read as a loss story on its own (`weekly_snapshot.py`: that
  cumulative figure is carry cost, a flow, not premium paid, a stock — the
  latter would double-count or miss cash entirely across a roll).
- **Stamped-stale policy, concretely.** The staleness banner always renders,
  driven by `MarketContextSection.data_quality` — already the worst `Source`
  across every live observation `assess_market_environment` makes
  (`Observation.combine`). The digest is never silently skipped for stale data.
- **Refresh job's partial-failure semantics.** Each of the six series the app
  depends on is fetched independently; one failure never aborts the run and
  never blanks a prior cache entry (the disk cache only writes on success).
  Exit 0 = every series refreshed live; 1 = partial (the normal early-morning
  state — FRED's VIXCLS publishes with a lag); 2 = total failure. Callers
  should treat 0/1 alike and escalate only on sustained 1s or any 2.
- **Dead-man's-switch model.** Two independent healthchecks.io-style checks,
  because the two jobs fail independently: REFRESH pings on exit 0 and 1, not
  2 (so a routine partial morning doesn't page); DIGEST pings only on a
  confirmed send — the one path where silence is dangerous, since a missing
  weekly email reads exactly like "a quiet week."

**Findings closed:**

- **M8 (partial — corrected post-close-out, see #171)** — the as-of stamp
  shipped (`ReportHeader.as_of`, both renderers). Return framing did
  *not* ship as originally claimed here: start/end book values are still
  untracked, and §4 rendered a literal `PENDING` inside every digest even
  though the digest's own lede stated real carry-cost numbers above it —
  a contradiction fixed in a follow-up PR by rewiring §4 to that same
  carry-cost framing (not book-value return) instead of duplicating it in
  the lede. Realized monetization remains an honest placeholder, now
  citing #70 (the issue it's actually blocked on) instead of a stale,
  unrelated finding ID. M8 stays open until #70 lands.
- **M5** — chain now complete end to end. The Dash-native STALE/STATIC banner
  itself shipped in M2.2, but until this milestone's refresh cron actually runs
  on the droplet, production could only ever show `UNAVAILABLE` (confirmed at
  the M2.3 close-out) — never the `CACHED` state the banner logic was built
  for. The droplet verification below is what finally exercises that state for
  real.

> **Checkpoint:** notebooks retired; the app is live on the VPS behind Tailscale,
> reachable by the partner without the operator; the weekly report emails; CI green
> on the new (app + report) gate.

**Verified at close-out (code):** `gate-runner` green (`ruff`, `ruff format`,
`mypy` strict — 120 files, `pylint` 10.00/10, `pytest` — 1753 passed at
close-out, 2026-08-06) against
the full (`dev`+`test` groups) install; `dash-smoke-runner` green (129/129
app-level tests). `poetry install --only main` in a scratch venv, then
importing `deltadewa.app.wsgi`, `marketdata.refresh`, `reporting.weekly_report`,
the email-transport module, and `heartbeat` all succeed with matplotlib,
seaborn, ipywidgets, ipyfilechooser, the whole Jupyter/notebook stack,
Playwright, and IPython genuinely absent — confirming the `dev`/`test` group
split (image-slimming work below) didn't silently break the production import
graph. `docker build`: **758 MB**, down from the M2.3 close-out's recorded
1.32 GB (a ~43% reduction); the built image runs and `/health` responds
correctly.

**Verified live (2026-08-09):** the droplet deploy + manual job run +
email/backup verification (RUNBOOK §4/§11/§12) all confirmed on the
provisioned box — the Phase 2 checkpoint above is met, not aspirational.
Refresh cron running (6/6 series fetched); `/health` reads `CACHED` with a
real `as_of` — the state M2.2's banner logic was built for but the M2.3
close-out could only ever show `UNAVAILABLE` (no cron had run yet); weekly
digest delivering and the offsite backup pushing (which mail provider and
backup host: see private ops doc); both
`REFRESH_HEARTBEAT_URL`/`DIGEST_HEARTBEAT_URL` heartbeats green.

Three deploy findings surfaced during this verification, undocumented
anywhere until now (full detail in RUNBOOK; the provider, port and backup
host this deployment actually uses are in the private ops doc):

- A host platform may block outbound mail ports, so the relay/port
  combination must be one the platform leaves open; a digest job that hangs
  on connect points at the port before the credentials (RUNBOOK §10).
- A mail relay may require the sending IP allowlisted — a rebuilt host
  silently fails to send until its new IP is added on the relay's side
  (RUNBOOK §7).
- `ops/backup-exports.sh` only set the git remote on first init; an
  `exports/.git` restored with an HTTPS remote instead of the SSH alias
  makes the cron push hang on a credential prompt with no TTY to answer
  it (RUNBOOK §10). Since fixed: the script reconciles the remote on
  every run (#250).

---

### M2.7 — Restore the Part X coverage the Dash rebuild dropped

**Status: done.** A surfacing milestone, not a rebuild: every engine function
already existed and was unit-tested. Driven by `docs/part-x-coverage.md`'s
2026-08-06 re-audit, which found five handbook items the M2.4/M2.5 Dash
rebuild silently stopped surfacing, with no decision recorded anywhere to
drop them.

Six commits:

1. **`analysis/hedge_efficiency.py`** — the convexity÷carry ratio (Part X
   **#5**/**#15**), which existed nowhere in the codebase. Both handbook
   worked examples are pinned as tests. Band from a new
   `convexity.efficiency_min_ratio`/`_max_ratio` IPS pair (the handbook's
   3/6 reading), not a module literal.
2. **`/monitor`** — the ratio in the cost panel, as one plain-language
   sentence. No big number, no band bar: the page already carries five and
   two, and M2.4's "legible cold" through-line rules out a sixth headline.
   A test pins that.
3. **`/design`** — a market-environment panel carrying **#6**, **#7**, **#8**
   *and* the decision matrix + entry-timing tree. Those three readings are
   exactly the matrix's inputs; splitting them from the verdict across
   surfaces is what lost them.
4. **`/design`** — **#4** vega sufficiency in the sizing panel and **#10**'s
   net-delta scalar in BOOK. The vega band moved from `dashboard.yaml`
   (presentation) to a new `vega:` IPS section, with the existing values
   carried over verbatim so no reading changed meaning.
5. **`/design`** — the hedge-trigger set (**#11**'s other half).
   `analysis/hedge_triggers.py` had no functional consumer at all; a pure
   `evaluate_hedge_trigger_set` was extracted from the console-printing
   `evaluate_hedge_triggers`, whose signature and output are unchanged and
   whose test suite passed with no edits — the contract that no firing point
   moved.
6. **Docs** — `part-x-coverage.md` rewritten to the post-M2.7 state, with the
   conscious retirements (Part VII report → emailed deliverable; #2's
   discrete table → the curve) recorded as decisions rather than leftovers,
   and **#9**'s skew-beta scalar stated as never built rather than lost.

**Left open, deliberately:** #12 (data-blocked), #13/#14 (surfacing gaps not
in this milestone's brief), #9's scalar (a genuine feature — it needs a
repricing pass at a perturbed skew), the four remaining Jupyter-only health
gauges, `dashboard.yaml`'s now-duplicated `vega_sufficiency` block, and
`entry_timing_tree`'s hardcoded VIX thresholds (a pre-existing policy leak of
the M1.4 class, surfaced but not fixed here). All six are listed in
`part-x-coverage.md`.

**Verified at close-out:** `gate-runner` green (`pytest` — 1847 passed at
close-out, 2026-08-07 — M2.8's number; M2.7 has no close-out figure
recorded separately, since M2.8 merged 12 minutes later the same day);
`mypy` strict, `ruff check` clean, `pylint` 10.00/10.

- **#5/#15 reduce to one function.** `hedge_efficiency()`
  (`analysis/hedge_efficiency.py:104`) computes
  `crash_payoff / abs(annual_carry)` (`:152`) — the dollar form. Its
  docstring (`:19-26`) shows why that's also the percentage form: both
  `crash_repricing.crash_convexity_pct` and `carry.carry_vs_budget`
  already normalize by the same protected book —
  `abs(underlying_quantity * spot)` — before `hedge_efficiency` ever sees
  the inputs, so the normalizer cancels and no second function is
  needed. `tests/test_analysis/test_hedge_efficiency.py`'s
  `TestHandbookWorkedExamples` pins both handbook worked examples
  verbatim (`1.5M / 300k = 5x`, `22% / 3% = 7.3`).
- **Vega band moved, values unchanged.** `config/ips.yaml`'s new `vega:`
  section (`sufficiency_min_pct: 20.0`, `sufficiency_max_pct: 50.0`)
  carries `dashboard.yaml`'s `vega_sufficiency` gauge values over
  verbatim (`max_val: 20` → `sufficiency_min_pct`, `end: 50` →
  `sufficiency_max_pct`) — moving the metric onto a policy surface
  didn't silently change what a reading means. `dashboard.yaml` keeps
  its own copy since the Jupyter gauge still reads it; retiring that
  copy was left out on purpose (see `part-x-coverage.md`).

  **Superseded by #241 (2026-08-10): the band is now 1.5 / 4.0.** The
  carried-over values were not a band. `dashboard.yaml`'s gauge is a
  signed, symmetric display axis (−50…+50, green above +20, nothing bad
  above it), so `end: 50` was an axis bound, not a ceiling. The metric
  divides by total portfolio value — options *plus* underlying — and the
  equity leg dominates that denominator on a tail hedge, so the shipped
  books price at +1.8% to +2.7% (`spx_tail_20m` +2.70%). The 20–50 band
  was unreachable and `/design` read "outside band" for every book in the
  repo for the life of M2.7. `tests/test_ips_config.py::TestVegaSufficiency`
  now pins the *scale* rather than the values. See
  `part-x-coverage.md`'s "Where the vega band went".

- **#241 also made `ips.yaml` the sole owner of the cliff thresholds.**
  `parameters.convexity_cliff_days` and the `convexity_cliff` gauge's
  `min_val`/`mid_val`/`max_val` are gone from `config/dashboard.yaml` and
  all three `examples/dashboard/*.yaml` profiles;
  `convexity.cliff_threshold_days` / `cliff_review_days` /
  `cliff_urgent_days` are the only definition. Unlike the vega case the
  carry-over itself was sound — those three were genuine grading lines on
  a one-sided day-count axis. `widgets/health_dashboard.py`'s hardcoded
  fallback still holds a copy, annotated obsolete pending #242 rather than
  rewired, since that surface is being retired. `delta_drift`'s gauge band
  (`min_val: 5.0` / `max_val: 10.0`, duplicating
  `triggers.delta_drift_warn_pct` / `delta_drift_action_pct`) is the one
  policy-in-presentation duplication left, and goes with the notebooks.
- **`/monitor` stays a sentence, not a sixth headline.**
  `_efficiency_sentence()` (`app/pages/monitor.py:146`) is a deliberate
  `html.P`, never a `band_bar`/`big-number` — the page already carries
  five big numbers and two band bars. Pinned by
  `test_app/test_monitor.py::TestHedgeEfficiencySentence::test_stays_a_sentence_not_a_sixth_headline`,
  which asserts zero `.big-number`/`.band-bar` descendants on the
  rendered paragraph.

---

### M2.8 — Delta Drift, Vega Term Exposure, and the entry-timing VIX policy leak

**Status: done** — PR #232, merged 2026-08-07.

Closes the last two Part X items the 2026-08-06 re-audit left as
data-blocked (they were surfacing gaps, not data gaps) and the policy leak
M2.7 surfaced when it put the entry-timing tree on a page for the first
time.

- **§13 Delta Drift** —
  `analysis/scenarios.ScenariosMixin.calculate_delta_drift`
  (`scenarios.py:212`), the handbook's `Δ(−5%) − Δ(0)` (hedge-only,
  signed; `DELTA_DRIFT_SHOCK_PCT = -5.0`, `scenarios.py:58`), summed over
  option legs. `/design` PLANNING panel beside hedge rebalance triggers.
- **§14 Vega Term Exposure** —
  `analysis/maturity.MaturityMixin.calculate_vega_by_maturity`
  (`maturity.py:114`), reusing `classify_maturity_bucket`
  (`maturity.py:60`) via the same `add_maturity_buckets` helper
  `carry.py:106` already applies to theta — one bucketing scheme, so the
  theta panel (`monitor_dashboard.ipynb`, `carry_display.py`) and the new
  vega panel (`/design` EXPLORATION) cannot disagree on bucket
  boundaries.
- **Policy leak.** `entry_timing_tree`'s three VIX thresholds
  (`vix_very_high`/`vix_caution`/`vix_low`) were Python defaults;
  `design.py` called it supplying none of them, so the rendered verdict
  was driven by hardcoded numbers invisible to `ips.yaml`. Moved to
  `IpsMarketEnvironment` (`ips_config.py:169-171`) and made required
  keyword-only params with no default (`decision_matrix.py:302-310`, the
  M1.4/M1.5 fail-loud pattern) — the function can no longer be called
  without them. `config/ips.yaml`'s `market_environment:` section now
  carries the three stops; `design.py:814-819` is the fixed call site.
- **Docs.** `part-x-coverage.md` updated: §13/§14 → **PRESENT**, §12
  (liquidity) is now the only genuinely data-blocked Part X item, tracked
  in #156 (the options-chain feed — Tier-4 liquidity, skew-aware pricing,
  backtesting). #9's skew-beta scalar stays explicitly "never built" —
  not part of this milestone's brief.

**Verified at close-out:** `gate-runner` green (`ruff`, `mypy` strict,
`pylint` 10.00/10, `pytest` — 1847 passed at close-out, 2026-08-07);
`dash-smoke-runner` green (headless `/design`, both new panels).

### Fix — refresh job's silent no-op (post-M2.8, pre-Phase 3)

**Status: done** — branch `fix/refresh-job-silent-noop`.

`refresh.py`'s cron built its `CboeFredProvider` with the same TTL the
read-only app reads with, so `_request_with_fallback` returned a within-TTL
disk-cache hit before ever attempting a live fetch — the job still logged
"Refreshed N/N series" and exited 0 with `fetched_at` frozen. Fixed with an
explicit `force_fetch` constructor flag (bypasses the fresh-cache
short-circuit; decoupled from the app's read-side TTL, which is untouched)
and a corrected `refresh_all()` counting rule: only `Source.LIVE` counts as
refreshed, so a `CACHED`/`STALE` result logs as "NOT refreshed" and can no
longer stand in for a real observation. **Exit 0 now means what it always
should have** — all six series fetched live — so partial (exit 1) is a more
frequent, and more honest, reading than before; the heartbeat still pings on
0 and 1, so this doesn't change alerting, only what the log shows.

**A fourth instance of the same defect shape.** Every occurrence below is a
policy or config value that kept the surface reporting normally while
silently not doing what that surface implied:

| Where | Value | Silent behaviour |
| --- | --- | --- |
| M1.4/M1.5 | `crash_vol_shock` | repriced **spot-only** |
| M1.8 | `skew_reference_delta` | ignored the **IPS wing anchor** |
| M2.1 | vol mapping (implicit per repricing path, pre-`VolMapping`) | **25.4%** underreport on the grid knob vs. the crash gauge |
| this fix | refresh job's fetch | a cache hit stood in for a live observation; `fetched_at` stopped advancing behind a green exit code |

M1.10 closed the pricing-side occurrences with a structural, package-wide
guard (`test_crash_pricing_contract.py`'s AST scan against any
crash-pricing-parameter default, anywhere in the package). This fix has no
equivalent — `force_fetch` is one flag at one call site, not a scanned class
of parameters, so the mitigation here is narrower than M1.10's. Four
occurrences across two unrelated subsystems (the pricing engine, the
market-data refresh job) is enough evidence to treat "a value that silently
degrades while the surface still reports success" as a defect class worth
checking for deliberately during review — not discovering a fifth time.

---

## Phase 3 — Docs & handbook (post-migration, per your call)

**Status: done** — PRs #268 (Stage 4.5: #170/#179/#180/#185), #269 (the meta
files), #270 (the A4 appendix), #275 (the version bump), with the residue
closed in Phase 4's M4.6/M4.7. What actually landed is written up there,
since the work ran inside Phase 4 rather than before it.

**The item list below was written on 2026-07-15 with the rest of this plan,
and was partly overtaken by the time it was executed.** Two of its premises
were stale: the README's test-file count (the `~47 test files` figure M0.1
had already corrected once — the suite passed 1,900 during Phase 4), and
the `100% matplotlib` chart-stack claim in #179. The tree actually holds 8
matplotlib modules against 3 plotly ones, and **no current doc asserted
either figure**, so there was nothing to correct — the checklist item
outlived the drift it was filed against. Stage 4.5 therefore re-ran
`doc-sync-checker` against the tree as it stood and fixed what came back,
rather than working the July list line by line; the per-item disposition is
in the close-out comment on #179. The version line below is the same
failure in miniature: it targeted 0.1.0 → 0.2.0, was rewritten to
0.4.2 → 0.5.0, and the bump that actually shipped was 0.6.0 → 0.7.0.

**Still open, and moved to the backlog rather than carried here:** the
handbook's *content* additions beyond A4 — the SPX deep-OTM execution
section, the concentrated single-name basis/beta guidance (and the crash-beta
gap below), the §1256 wash-sale correction, the cash/margin section, the
quantified put-spread vs outright economics, and the Quick Start "1–2%" vs
benchmark "0.5–1.5%" reconciliation. Phase 3 closed the *drift*; the missing
methodology is a writing task, not a sync task.

- README (chart stack, feature status, `__version__` 0.4.2 → 0.5.0 — this
  line originally targeted 0.1.0 → 0.2.0 and had already drifted three
  releases behind by M2.6; re-check the actual current version in
  `pyproject.toml` before using this figure rather than trusting it again)
  and a
  **QUICKSTART rewrite against the real API** (**M7** — Example 1 imports a
  nonexistent `AmericanOption`) — now stable against Dash, not thrown away.
- Mi1 residual drift: "Section 6/7" / "MODE 0" output references, "American
  options" comments (`core.py:537`, `valuation.py:1`).
- Mi2: correct the `batch_pricer.py:55` threading/`evaluationDate` claims and add
  a real safety test.
- Handbook additions the review flagged: a **repricing-methodology appendix**
  (the ambiguity that let C1/C4 happen — a "reprice at −25% with +X vol points"
  worked example) — **done**, as the handbook's `A4 Crash Repricing
  Methodology`, describing the shipped engine (skew treatment, `CrashShock`,
  the no-defaults rule) with engine-derived goldens. Writing it surfaced
  three drifts in `docs/repricing-methodology.md` — §5's IPS key paths name a
  `crash:` section and key names that do not exist, §2/§7 still claim
  `skew_reference_delta` is unthreaded (M1.8 threaded it), and
  `crash_floor_reported` had no live consumer (#273 has since wired it to
  `/design`'s sizing panel, so that third one is closed) — the first two are
  **not yet fixed there**;
  the appendix documents the shipped reality instead. Still open: an SPX
  deep-OTM **execution** section, concentrated
  single-name **basis/beta** guidance, the §1256 **wash-sale** correction, a
  **cash/margin** section, and quantified **put-spread vs outright** economics.
  Reconcile the Quick Start "1–2%" vs benchmark "0.5–1.5% / 1% ceiling" tension.
  - **Concentrated single-name crash-beta gap (opened by the [Beta-Adjusted
    Hedge Sizing](https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/)
    beta multiplier).** M1.4 shipped `IpsSizing.portfolio_beta` — the handbook's
    beta-adjusted sizing (`hedge notional = book × β`) — but the handbook only
    covers a *diversified* book with a stable β near 1.0. It gives **no
    process** for (a) estimating a *crash* beta for a concentrated,
    single-name-heavy book (betas fan out and rise in a sell-off), nor (b)
    deciding **when single-name (idiosyncratic) put overlays are warranted**
    versus index puts alone. The shipped multiplier deliberately does not
    invent this; index puts under-protect idiosyncratic risk, and this section
    must supply the missing methodology before that book type is sized here.
- Add CHANGELOG / CONTRIBUTING / SECURITY; fix the LICENSE author vs repo-owner
  mismatch.

### Stage 4.4 — the Jupyter layer retirement (#279) — DONE

Stage 4.3 deleted the notebooks but deliberately left the layer they drove.
#279 closed it: `deltadewa/dashboard/` (12 modules), `deltadewa/widgets/` (11),
`deltadewa/config.py`, their 253 tests, the symbols they were the last caller
of, the unread `dashboard_config_*.yaml` surface, and the whole
ipywidgets/Jupyter dependency stack (`poetry.lock` 166 → 80 packages; IPython
no longer installed). Full record in `docs/part-x-coverage.md`, "The Jupyter
layer itself — retired (#279)".

Close-out numbers (dated snapshot, per the note at the top of this doc — use
`poetry run pytest --co -q | tail -1` for the current figure): 1987 → 1729
tests, mypy 123 → 97 source files, `tests/test_app` unchanged at 203/203 with
both pages rendering. The production image is unaffected — the Dockerfile
installs `--only main` and Stage 4.3 already took that win.

Two findings were recorded rather than acted on, both now in
`part-x-coverage.md`:

- ~~`triggers.rally_rebalance_pct` is validated, documented and handbook-backed
  but read by nothing — the only IPS key with no reader.~~ **Built in 5a
  (#297)**, and replaced rather than wired: the scalar became the handbook's
  four named bands (`rally_monitor_pct`/`_review_pct`/`_action_pct`/
  `_urgent_pct` = 5/10/15/20), surfaced per tranche on the roll-status table
  and book-level on the hedge-trigger panel and the digest. See
  `part-x-coverage.md`. The same work turned up **#384**: the neighbouring
  strike-drift trigger implements a *retired* handbook rule (a 45% OTM level)
  as a 40 pp change since entry, and cannot fire for this program.
- ~~**A second orphan set**~~ **(retired in #312, below)**: the matplotlib half of `deltadewa/visualization/` —
  `base.py` (`OptionCharts`) and its five mixins, plus `convenience.py` and
  `_protocols.py`. 8 modules, ~2,760 lines, 51 tests, no importer outside
  `visualization/` and its own tests. Retiring it is what would let
  `matplotlib` and `pillow` go; kept out of #279 to keep that PR reviewable.

---

## Phase 4 — Exposure, ops correctness, and the notebook retirement

**Shipped**, 2026-08-10 → 2026-08-12, across ~25 PRs. Released as 0.6.0
(#251) and 0.7.0 (#275).

**This phase was not in the plan, and the name records why.** The 2026-07-15
review that produced this document looked for engine defects, UI-migration
risk and doc drift. It did not treat **public-repo exposure** or
**false-green monitoring** as risk classes at all — so neither appears
anywhere in Phases 0–3, and neither could have been scheduled. Every
milestone below was opened by a defect found after the fact, most of them
while doing something else: #241 arrived as a tidy-up request and turned out
to be a band no book could sit inside; #243 arrived as a one-line ops nit and
turned out to be the first of four; #245 arrived because someone read the
repo as a stranger would.

The one milestone here that *was* foreseeable — M4.4, retiring the notebooks
— is also the one that behaved: it followed M2.7's lesson, ran a parity pass
before deleting anything, and converted what it found into issues rather than
losses. That contrast is the phase's main lesson and is written up under
"The defect class" below.

### M4.0 — The private ops doc and the RUNBOOK scrub

Groundwork rather than a PR of its own: the constraint the rest of the phase
enforced. Three issues filed the same day (#243, #244, #245) had one thing in
common — **this repository is public and was being written as though it were
not.** The resolution was to put operational values in a private ops doc off
the repo, and have tracked files reference it.

PR #250 carried the scrub: brand names, hostname, repo name, SSH alias, key
path and the deployment's SMTP port came out of `docs/RUNBOOK.md`, each
replaced with a placeholder and a "see private ops doc" pointer (8 of them
now). A grep across the tree confirmed no literal droplet name existed
anywhere to scrub. The rule was written down later, in `SECURITY.md` (#269),
naming the three incidents that established it.

**Left open, deliberately:** this document's own historical mentions. It is a
dev log, not a live procedure, and rewriting history in the same PR that
changes procedure makes both harder to review. That is Stage 5's call, and
this milestone's record deliberately keeps it that way.

**Since decided (#475, 2026-11-14):** the lines in this document that named
which mail provider, backup host, port and allowlist behaviour this
deployment uses were scrubbed to "see private ops doc", with the technical
lessons kept and the vendors dropped, and the superseded mail-vendor design
record in M2.6 was de-vendored with it. Generic provider lists and the hosting
platform's public policies stay; `SECURITY.md`'s standing rule now draws
that line explicitly. The backup deploy key's file path, which had crept back
into the RUNBOOK after the #250 scrub above, is out again, and
`tests/test_public_repo_hygiene.py` now fails the gate if it (or a sizing
figure, or a provider name outside the generic lists) returns. The old text
remains in git history — accepted risk on the #351 pattern, no rewrite.

### M4.1 — #241: `ips.yaml` as sole owner of the vega and cliff bands (PR #247)

The issue asked to de-duplicate `dashboard.yaml`'s `vega_sufficiency` block
against `ips.yaml`'s `vega:` section. **Tracing the consumers first showed the
premise was wrong and hid a worse bug.** The two files never carried the same
band. M2.7 had seeded the IPS band from the gauge's `max_val: 20` and
`end: 50`, but that gauge is a *signed, symmetric display axis* (−50…+50,
green above +20, nothing bad above it) — `end: 50` was an axis bound, not a
ceiling. The resulting 20–50 band was unreachable: the metric divides by
total portfolio value, options *plus* underlying, and the equity leg
dominates that denominator on a tail hedge, so the shipped books price at
+1.8% to +2.7%. **`/design` read "outside band" for every book in the repo,
needle pinned off the left edge, for the entire life of M2.7.**

Recalibrated to 1.5 / 4.0. The new test pins the **scale, not the values** —
retune the band freely, but one the canonical book cannot sit inside is a
bug, not a policy.

The genuine #241-shaped duplication was next door, and this branch created it
one commit earlier: `parameters.convexity_cliff_days` and the gauge's
`min_val`/`mid_val`/`max_val` (30/90/180) really were grading lines and
really were copied. `convexity.cliff_*` is now the only definition.

The same PR ported the **convexity cliff** to `/design`. Auditing the four
Jupyter-only health gauges before retiring the notebooks found three needed
nothing (vega sufficiency and delta drift were already surfaced; hedge
success is deliberately omitted per M2.4's finding M2, since it cannot
compute a real value without the position-history layer, #70) and one — the
cliff — was surfaced nowhere with no decision recorded to drop it. Two
departures from the neighbouring panels: no band bar, because the metric is
one-sided and a two-sided bar would read a long-dated book as "outside band";
and a fifth basis chip, "position maturities (nothing priced)", because the
cliff reads no market input and cannot honestly carry the book-Greeks chip.
Two engine readings the page must not repeat verbatim: the no-long-puts
sentinel (999) would render an *unhedged* book as the safest possible one,
and the runway floors at 0, so 120 DTE and 30 DTE both compute 0 — reported
as "already inside" rather than "0 days".

**Verified at close-out:** `pytest` 1878 passed, `mypy` strict on 121 files,
`ruff` clean, `pylint` 10.00/10; 169 app tests green with the vega panel
stating the new 1.5%–4.0% band.

### M4.2 — #245: config templating (PR #248), and #249, the miss it left (PR #257)

**#245.** `config/ips.yaml` and `config/dashboard.yaml` held this program's
real policy, tracked in a public repo with full history. Both are now
gitignored behind `config/*.example.yaml` templates, mirroring the existing
`.env`/`.env.example` split. Every value with no code-level fallback became a
documented placeholder; values that already equal a public code default were
kept and labelled as such, since repeating a number already in the source
discloses nothing.

The instructive part is how the test dependency was found. **Nine test files
depended on the real `config/ips.yaml` at its default path, and only two
named it in a form a literal `grep` would find** — the rest assembled the
path from separate `"config"` / `"ips.yaml"` string joins, invisible to that
search. They were found by physically removing the real files and running the
suite, not by static search. Confirmed against a simulated clean checkout:
full suite green with both files absent, and the app booted from nothing but
the two `.example` files.

**#249 — the same policy, mirrored somewhere the audit didn't look.**
`examples/ips/ips_default.yaml` was never example data. It was seeded from
the real `config/ips.yaml` at the first IPS commit and *kept in sync with it
as policy changed*, so the public repo shipped the live program name, carry
budget, convexity targets and every trigger, byte-for-byte. #245's audit had
covered two files by name and missed it. Several leaked values are handbook
constants this program adopted rather than bespoke choices, unremarkable
individually — **it was the whole file matching at once, plus the program
name, that identified the program.** `tests/test_example_configs.py` now
pins whole-file equality against the canonical template plus each of the nine
enumerated values, since a *partial* re-sync is the realistic regression.

Neither PR removes the values from git history. That is Stage 5.

### M4.3 — #243/#244: backup self-heal and log rotation (PRs #250, #254, #255, #256)

**#243** — `ops/backup-exports.sh` hardcoded a real backup-repo name as its
fallback default, and only ran `git remote add` at first init, so **a later
URL change silently had no effect**. `BACKUP_REMOTE` is now required with no
default (`:?`, the fail-loud idiom `compose.yaml` already used), and the
script reconciles `exports/.git`'s origin against it on every run.

**#244** — `ops/logrotate-deltadewa.conf`, two stanzas because the deploy-
owned and root-owned logs cannot share a `create` line. No
`postrotate`/`copytruncate`: every writer is a short-lived cron invocation
that reopens with `>>`.

**Then the field testing started, and found three more.** PR #254: logrotate
runs as root, judged the deploy-owned log directory to have insecure
permissions, and **silently skipped rotation** — so #244 shipped without
working. A one-line `su deploy deploy` fixed it; confirmed in production,
where `refresh.log` and `digest.log` were being skipped. PR #255 (#253):
`/etc/deltadewa/backup.env` was read with a plain `source`, which has no
notion of "already set" — the file silently overrode an explicitly-set
`BACKUP_REMOTE`, making the crontab-inline home inert and field overrides
impossible. The environment now wins, and the script logs which source did.
PR #256 (#252): the clean-tree path pinged the heartbeat **unconditionally**,
so a push that had failed to land on some earlier run — and then stopped
generating local changes to flag it — could report green indefinitely. An
unchanged working tree only means there is nothing *new* to push, never that
a *previous* push landed. It now compares `git ls-remote` against local HEAD
before pinging. The same PR closed the "broken monitoring is itself
unmonitored" gap: a failed ping stays exit-0 (a monitoring hiccup must never
read as a backup outage) but now writes a status file that the weekly digest
surfaces as a caveat banner.

**#254, #253 and #252 were all found by running the #243 fix on the droplet,
not by reviewing it.** See "The defect class" below.

### M4.4 — #242: the notebook retirement (PR #263)

Deletes `monitor_dashboard.ipynb`, `hedge_design.ipynb`, `example.py`,
`setup_nbstripout.sh`, the `nbstripout`/`nbqa`/`jupytext` toolchain, the
`.gitattributes` output filter, the gate's notebook-lint step, and
`widgets/health_dashboard.py`.

**A parity pass ran before any deletion, per the M2.7 lesson that a deletion
milestone's risk is silently dropping a surface** — and it earned its keep.
Six items had no Dash equivalent and no recorded decision. Two were retired
with rationale (the consolidated Greeks chart, superseded by `/design`'s
stress surfaces; the session change-log *display* — the log itself is still
recorded by `ProgramState`). Four became issues, and all four shipped in
M4.8: #258, #259, #260, #261, plus #262 for a Dash change-log view.

The pass also found **a false PRESENT in `part-x-coverage.md`**: the table
credited `/design`'s "Roll planner" panel to `roll_planner.build_roll_plan`,
but the panel rendered `roll_status.evaluate_roll_status`, and
`build_roll_plan` had never had a consumer outside the notebook. **The row
was wrong because a panel title matched a module name.** Corrected to
PARTIAL; #258 restored it for real.

**Recorded consequence:** `config/dashboard.yaml` now has no reader at all —
the deleted widget was its only consumer. The file, its template, the
presets and their guide are kept and flagged pending a decision, rather than
left looking live. `deltadewa/dashboard/` and `deltadewa/widgets/` survive
minus the one module, annotated as having no product consumer; retiring that
layer is a separate decision (#279, 21 modules) and was deliberately not
bundled here.

### M4.5 — #182: the trading clock, calendar day counts, config path typing (PR #265)

The program's "today" was `datetime.now(tz=UTC)`, and QuantLib takes its
valuation date from `.day`/`.month`/`.year` — so the whole book rolled
forward at 20:00 America/New_York. **A US family office reviewing the book
after dinner saw a 7.3% drop on a 21-day SPX put from the clock alone, with
no market move behind it.**

Two defects, one root cause: *a date-valued concept carried in a timestamp.*
`program.timezone` in `ips.yaml` (policy — it changes numbers) decides which
day's close the book prices against; `deltadewa/clock.py` is the single seed;
and every day count goes through `days_between`, because subtracting
timestamps **floored the result a day low**, which crossed
`expiry_urgent_days` and `expiry_soon_days` a day early.

One golden moved, and had been wrong before:
`test_call_spread_net_credit_both_unlimited` asked for a 30-day spread but
captured the maturity *before* building the portfolio, so the tenor floored
to 29 and the golden pinned a 29-day option's values. Every tenor in that
class is now anchored on the valuation date, so no golden depends on the hour
it runs.

Two smaller items rode along. `load_ips_config(path: Path)` called
`path.exists()` directly, so the obvious call — passing a string — died with
`AttributeError`; the review that filed #182 hit this writing its own
verification scripts. And display timestamps moved onto a new `program_now()`:
the as-of banner names the zone (`17:00 EDT`, not `21:00 UTC`), export
filenames stamp in program time, and `weekly_report`'s `--as-of` default —
`date.today()`, the last naive clock read in the package — **dated a
Sunday-evening digest to Monday on the UTC droplet.**

**Deliberately left on UTC:** the market-data cache TTL, the Monte Carlo
staleness threshold, `exported_at`, and audit-log timestamps. Those measure
elapsed time or record an instant, which is what UTC is for — the bug was
only ever in treating a *date* as an instant.

### M4.6 — Phase 3's docs, executed (PRs #268, #269, #270, #275)

Four PRs, one paragraph each, because they did the obvious thing and it
worked.

**#268 (Stage 4.5)** — the defect-driven docs pass: #170's QUICKSTART rewrite
(the first example imported a nonexistent `AmericanOption`, so **every
example crashed on its first import**; all four now run verbatim against the
package, which was checked rather than assumed), #179's stale American-only
and notebook-era references, #180's false thread-safety claim in
`batch_pricer.py`, and #185's negligible-nits batch (a shared cache key that
let two readings overwrite each other, a spot bump made relative to spot
rather than an absolute 0.01, and a proof-by-comment that a hypothetical
double-fallback is structurally unreachable).

**#269** — the meta files: `CHANGELOG.md` reconstructed from git history with
every version/date pair verified against its tag, `CONTRIBUTING.md`
documenting the gate (pylint's bar is the full 10.00, not a clean exit) and
the sub-agent workflow, and `SECURITY.md` naming the three exposure
incidents. Pre-v0.4.0 history is deliberately not backfilled, to avoid a
reconstruction that drifts from what happened.

**#270** — the **A4 Crash Repricing Methodology** appendix, closing the Phase
3 handbook item. Part VI defines crash convexity but leaves `V_crash`'s
mechanics unspecified — *the ambiguity that let C1 and C4 happen.* Written as
a description of the shipped engine rather than a restatement of the spec:
every figure in the worked example is the engine's own output. Writing it
surfaced three drifts in `docs/repricing-methodology.md`, recorded and
**deliberately not fixed there** — correcting a normative spec is a separate
call. They became #271/#272/#273, closed in M4.7.

**#275** — the 0.7.0 bump. The `doc-sync-checker` run ahead of it surfaced
two items and they were filed separately rather than folded in (#274, and the
close of #267).

**Verified at close-out:** `pytest` 1905 passed, `mypy` clean, `ruff` clean,
`pylint` 10.00/10; `secret-scanner` clean.

### M4.7 — The defect residue (PRs #276, #277, #278, #280, #281)

**#266 (PR #276) — theta came back 0.0.** `_compute_theta`'s numeric fallback
bumped the global `evaluationDate` and re-read `NPV()` to get a one-day price
difference. That never worked: `_setup_quantlib` builds every term structure
against a fixed reference date, so **`NPV()` does not observe the singleton**
— `price_tomorrow == price_today` exactly, on a 30d ATM put whose true theta
is −1.995/day. It was also unreachable: all three engines populate theta
natively (63/63 cases), because theta is a time derivative both closed-form
and grid engines carry. So the branch was **dead code hiding a wrong
answer.** Deleted rather than repaired — carry and hedge-efficiency divide by
theta, so a loud failure beats a silent zero.

**#180 (PR #277) — three documentation items, one live defect underneath.**
The real hazard was never the torn price the old comment worried about; an
`OptionValuation` does not read the global back when pricing. The one live
read is `isExpired()`, and with the global past a position's maturity that
leg's NPV and every Greek **return 0.0 silently, no exception, while the
object's own dates stay correct.** Reachable, because a cache hit constructs
nothing and so nothing reset the global on that path: on a 4-leg book,
pricing at +0d, then +45d, then +0d again returned **497.30 against a true
818.58** — the two short legs simply gone. Fixed by re-asserting the date on
every cache hit, under the existing cache lock. Note for anyone trusting the
probe: **the clock-shift matrix cannot catch this class at all**, because it
moves the wall clock, which shifts valuation date and maturities *together*
and so preserves exactly the relationship `isExpired()` reads.

**#179/#274 (PR #278) — doc drift, re-derived rather than replayed.** The
July checklist was run through a fresh `doc-sync-checker` pass instead of
item by item; most bullets were moot. Two real items came back, both in
CLAUDE.md. A finding was recorded but not fixed: **none of the 8 matplotlib
visualization modules has a live consumer** now that the notebooks are gone —
tested but orphaned. Also deliberately left: this document's ~12 hardcoded
"N passed" counts, which are dated historical snapshots rather than live
claims, and rewriting a changelog-style history to stay current would fight
its own purpose.

**#273 (PR #280) — an IPS flag with no effect.** `crash_floor_reported` had
exactly one reader, in the Jupyter layer #263 had just orphaned. The only
live surface that reports the floor, `/design`'s sizing panel, bound
`ips_config.convexity` but rendered the floor text unconditionally — **so
setting the key `false` changed nothing a user could see.** The policy it
expresses is real: the floor reads 2.5x against the repriced 17.5x, so a
program may reasonably decline to put it on the page rather than risk it
being read as the protection on offer.

**#271/#272 (PR #281) — a spec that cited a schema that does not exist.**
`repricing-methodology.md` §5 named an `ips.crash.*` namespace; the shipped
keys live under `convexity:`, and the units were wrong too
(`crash_scenario_pct` is a signed percent, not the decimal fraction the
formula uses). §2/§7 still claimed `skew_reference_delta` was unthreaded,
contradicting §8's own RESOLVED record for M1.8.

**Verified at close-out:** `pytest` 1919 passed (PR #277), `mypy` clean,
`ruff` clean, `pylint` 10.00/10, and the **full clock-shift matrix green at
+0/+90/+1000/+3000**; `doc-sync-checker` 0 drift on PR #281.

### M4.8 — Notebook parity: the four issues M4.4 opened (PRs #282–#285)

**#261 (PR #282) — the portfolio shape guard.** It ran once per notebook
session until Stage 4.3 deleted both notebooks without replacing it. Restored
on two surfaces: a CLI stderr banner on import (exit stays 0 — this is a
warning, not a failure) and a persistent, CSS-quiet indicator on both pages.
`/design`'s copy updates on every book-version bump, since `/design` can
change a book's shape without re-importing it. No new conformance criteria —
it reuses the existing `classify_portfolio_shape`.

**#260 (PR #283) — the volatility profile.** `get_volatility_stats` was
intact and tested but had no product consumer, so the vega-weighted average
that every EXPLORATION grid reprices against was invisible to the people
reading those grids. The panel sits *first* in EXPLORATION — above the grids
it explains, not as a standalone statistic.

**#259 (PR #284) — position aging and the expiration calendar.** The
interesting part is the threshold decision: the buckets were reduced to ones
`IpsTriggers` already supports rather than the widget's literal 7/14/21/45,
because the handbook expresses expiry policy in *months* and promoting
14d/45d to new IPS keys **would have invented policy the program does not
have** (and that ladder is short-dated vocabulary a 12–18 month put book
would never leave "LONG-TERM" in). The upper two boundaries are exactly
`roll_status`'s own roll window, so the aging panel and the roll table agree
by construction, and the labels carry no day numbers — an `ips.yaml` edit
moves both together.

**#258 (PR #285) — the roll plan, and a correctness fix under it.**
`build_roll_plan` — the false PRESENT M4.4 found — now drives a real panel.
Wiring it surfaced a bug in `gamma_theta_delay`: it was **missing the
handbook's "put has moved nearer the money" condition**, so it would defer a
roll on a *rally* trigger, citing gamma the position was not accumulating.
Both branches are now pinned. The two panel titles are kept deliberately
distinct — **"Roll plan"** (the decision) versus **"Roll status by tranche"**
(the evidence) — because a title matching a module name is precisely what
produced the false PRESENT.

**The git log is misleading here, and this is the record that corrects it.**
PR **#286 is an empty duplicate of #284** — zero files changed
(`git diff 3bc7490 9edf269` returns nothing). The log shows two commits with
identical subject lines 91 minutes apart, which reads as two separate pieces
of work on #259. It is one. **#284 is the real merge.**

**Verified at close-out:** `pytest` 1987 passed, `pylint` 10.00/10, `ruff`
and `mypy` clean; 203 app tests green with `/design` rendering its full panel
set; `policy-leak-checker` and `secret-scanner` CLEAN on each of the four.

### The defect class this phase kept finding

More useful to a future reader than the milestone list above. Phase 4 found
the same shape five more times, in two flavours.

**Silent no-op config surfaces** — a setting a user can set, that does
nothing:

| Issue | The surface | What it silently didn't do |
| --- | --- | --- |
| #243 | `BACKUP_REMOTE` | changing the remote URL had **no effect** — set only at first init |
| #253 | `BACKUP_REMOTE` via environment | an explicit override was **silently replaced** by `backup.env` |
| #273 | `convexity.crash_floor_reported` | setting it `false` changed **nothing on the page** |

**Plausible-wrong-answer computations** — a number that is not obviously
broken, and is wrong:

| Issue | The reading | Why it was plausible |
| --- | --- | --- |
| #252 | backup heartbeat **green** | it never contacted the remote at all |
| #266 | theta **≈ 0** | term structures never repriced, so the bump was a no-op |

Add #241's unreachable vega band (every book "outside band" for a whole
milestone) and #180's legs silently valued at 0.0, and the pattern is not
subtle.

**The through-line: this codebase's characteristic failure mode is silence,
not error.** Nothing crashed. No exception was raised, no exit code went
non-zero, no log line said anything was wrong. In every case the surface kept
reporting normally while the thing behind it was inert or wrong. That is a
direct consequence of how much of this system is *policy read from config and
rendered to a page* — a layer where the natural failure is "the value was
never consulted", which looks exactly like "the value was consulted and
everything is fine".

This extends the table under "Fix — refresh job's silent no-op" above, which
recorded four occurrences and concluded they were "enough evidence to treat
this as a defect class worth checking for deliberately during review — not
discovering a fifth time." **Phase 4 discovered it five more times.** The
prediction was right and the mitigation was too weak: M1.10's structural
guard works because it is an AST scan over a *closed* set of pricing
parameters, and there is no equivalent scan for "config key with no live
reader" or "computation whose input never moves".

**And three of the four ops bugs were found by testing the fix, not by
reviewing the code.** #254, #253 and #252 all came out of running #243's fix
on the droplet. Review reads what the code says; only execution reveals what
it does *not* do. For this defect class specifically — where the symptom is
absence — **reading is close to useless and running is close to sufficient.**
The practical rule: when a fix touches a config surface or a monitoring path,
budget for a field test, because the code review will pass.

### The exposure audit needed three passes

Recorded separately because it is the same lesson in a different domain, and
it is **directly relevant to Stage 5.**

1. **#245 fixed the files that were noticed.** `config/ips.yaml` and
   `config/dashboard.yaml` — the two files anyone would name if asked where
   the config lives.
2. **#249 found the same policy mirrored somewhere else.**
   `examples/ips/ips_default.yaml` had been seeded from the real config and
   kept in sync as policy changed. It was not on the list because it was
   filed under "examples", and #245's audit had covered files by name.
3. **Only the third pass audited the class.** #249's PR re-ran the audit over
   *the whole tracked tree* rather than patching the one file that got
   noticed — `examples/dashboard/*`, `examples/portfolios/*`, test fixtures,
   docstrings, both notebooks, `docs/`. That pass found the remaining hits
   (two prose references quoting a live TTL) and, more importantly, produced
   the first statement of coverage anyone could rely on.

**The lesson for Stage 5:** the first two passes each fixed what they were
pointed at and each *felt* complete. An audit scoped to named files cannot
tell you what it missed — only an audit scoped to the *class* of value can.
Stage 5 rewrites git history, which is a one-shot, hard-to-repeat operation;
it must be scoped as pass 3, not pass 1. The `secret-scanner` sub-agent
exists because of this sequence, and the standing rule in `SECURITY.md` is
its written form.

### A finding gets filed once

Batch 3d's blast-radius-style prompts asked for the same two findings — the
refresh heartbeat pinging on exit code alone with no read-back verification,
and nothing asserting `app`/`jobs` resolve the same `DELTADEWA_CACHE_DIR` —
to be filed in the plan step *and again* in the implementation step. Both
landed twice: #371 duplicated #377, #372 duplicated #378. The later pair are
the ones kept, because a second pass over the same ground wrote the better
version — #378 in particular reasoned through *why* the finding is P2 and
not P1 (the deployed `compose.yaml` hardcodes both cache dirs to the same
literal, so the divergence it warns about cannot currently happen) and
proposed a concrete manifest fix, neither of which the first filing had.

**Standing rule: a finding surfaced while planning or auditing gets filed
once, at the point it is discovered, and is then referenced by number —
never re-filed as a "new" finding by a later step that rediscovers the same
thing independently.** Before opening an issue, check whether one already
covers it (`gh issue list`, or search the finding's file:line). If a later
pass genuinely improves on an earlier filing's reasoning, fold that
reasoning into the existing issue as a comment rather than opening a
sibling — a second open issue for one defect is itself a small instance of
the "silence reads as fine" problem above: two trackers for one fault make
it look like more coverage exists than does.

## Batch 5 — the rally trigger, and the panels around it that couldn't act on it

**Status: done** — PRs #389, #390 (both merged 2026-08-31).

*Naming note: this "Batch 5" (the operator's own numbering for a run of
post-Phase-4 feature branches) is unrelated to "Stage 5" elsewhere in
this doc (the still-deferred git-history rewrite in "The exposure audit
needed three passes," below) — the same digit, two different counters.*

Two PRs, back to back on the same branch lineage, both post-Phase-4: **5a**
closed the rally-rebalance trigger the IPS had carried unread since June (a
finding Stage 4.4 had recorded rather than acted on) and the roll-side bugs
turned up while building it; **5b** closed four panels that rendered
*something* but not something a reader could act on. Neither reopens the
M0–M4 milestone numbering above — each is tracked by issue number instead,
per "A finding gets filed once".

### 5a — the rally trigger (PR #389, branch `fix/roll-and-exposure`)

- **#297** — the handbook's Rule 2 rally-rebalance trigger, validated,
  documented, and read by nothing since Stage 4.4 recorded that as a
  finding. `IpsTriggers.rally_rebalance_pct` — one scalar that sat on no
  IPS-band boundary — is **replaced**, not wired: four named bands
  (`rally_monitor_pct`/`_review_pct`/`_action_pct`/`_urgent_pct` =
  5/10/15/20), graded per tranche by `roll_status` and book-level by
  `hedge_triggers`. A second commit on the same issue fixed `from_ips`,
  which parsed the file but never mapped the four new keys onto
  `IpsTriggers` — the trigger was correct and unreachable at once, and the
  test written for it constructed `IpsTriggers` directly rather than
  through `from_ips`, so it could not have caught the gap it was meant to
  guard.
- **#384** — found by the same archaeology that built #297: the
  neighbouring strike-drift trigger transcribed the handbook's 45%-OTM
  *level* as a 40 pp *change since entry*, so it could not fire in
  practice (a 15%-OTM put needs a ~89% rally to trip it) — and the
  handbook has since deleted the rule outright in favour of the rally
  trigger. `IpsTriggers.strike_drift_max_otm_pct`/`_review_fraction` and
  `RollStatusRecord.drift_trigger` (with the `suppressed` MONITOR-demotion
  it fed) are retired — the demotion existed only to catch an over-eager
  `ROLL` sourced from the drift trigger, which cannot happen once drift no
  longer contributes to the verdict, so it went as dead code, not a
  feature. **Breaking for a live `config/ips.yaml`**, same as #297.
- **#333** — a spread rolls as one structure and no leg is silently
  dropped; the roll planner previously priced each leg of a spread
  independently and could recommend rolling one side without the other.
- **#305** — maturity buckets are policy
  (`maturity_buckets.edges_days` in the IPS), replacing the pre-existing
  7/30/60/90 scheme sized for weeklies, which put an entire 18-month
  ladder in one terminal bucket and answered nothing for this program's
  tenor.
- **#373 / #306 / #374** — an expired leg reads as `EXPIRED`, not
  `URGENT`; per-tranche convexity is computed per tranche instead of
  broadcasting one book-level scalar onto every row; and the roll-status
  verdict stops collapsing every `RollStatusRecord` to one severity word
  with no way back to which leg fired it or why.

**Verified at close-out:** gate green; `dash-smoke-runner` 296/296 app
tests, with the `EXPIRED` verdict, the new roll-status columns, roll-plan
exclusion of ineligible legs, the rally trigger, and per-tranche vega
buckets all rendering.

### 5b — panels that render something you can act on (PR #390, branch `fix/panels-that-render`)

Ships as **v0.9.0** — minor, not patch, because #316 adds a new IPS
section and #334 changes what an already-rendered figure means.

- **#326** — the strike ladder had three distinct dead ends collapsed into
  one undifferentiated paragraph: unparseable input, no underlying to size
  against, and every requested rung mathematically unsolvable. A panel
  that *raises* was already `panel_guard.safe_render`'s job (#363/#376);
  the fix here is for a panel that returns nothing raised and nothing
  useful — a new `NoticeKind` (`INPUT`/`BLOCKED`/`EMPTY`/`ERROR`) on a new
  `panel_notice`, an `EMPTY` state that names every unsolvable rung and
  draws no table, and a `blocked_hint` on `safe_render` naming which zone
  to go fix.
- **#334** — the expiration calendar and position-aging tables netted a
  long and a short leg in one row down to a single figure, so a real
  offsetting pair rendered as `$0`/`$0`, indistinguishable from an empty
  row. The net stays the headline (it answers what unwinding the row
  realises today); a new `SignedTotals` carries the gross sides too, and a
  mixed row now shows an `L … · S …` line, flagged amber only when it also
  nets to ~zero — the one case the issue was about. Investigated and ruled
  out: the suspected cause (both legs pricing identically) doesn't hold —
  different strikes price differently and net correctly; the `$0`/`$0` an
  operator saw was a same-strike pair, a legibility defect, not a pricing
  one.
- **#316** — the sizing workbench and strike ladder seeded their maturity
  dials from a hardcoded `0.5`/`0.5, 1.0, 2.0` rather than policy. New
  optional `maturity_selection:` IPS section (`entry_tenor_years` /
  `maintain_min_years` / `maintain_max_years`). **Additive, not
  breaking** — omit the section and the 1.5/1.0/2.0 built-in defaults
  apply.
- **#330** — the time-x-price stress heatmap sorted its price index
  descending, inverting it relative to the spot-x-vol heatmap beside it
  on Plotly's bottom-to-top categorical axis. Confirmed
  orientation-only: `matrix`/`text`/`y_labels` all derive from the same
  `pivot.index`, so no cell can be mispaired with its label.
- ~~**#358 — decided, not built.**~~ ✅ **BUILT (Batch 7e.2)** — the
  approach recorded here held: a small server-side sort over the domain
  objects (`_sort_rungs`/`_toggle_sort_state` in
  `deltadewa/app/pages/design/planning/ladder.py`), not a
  `dash_table.DataTable` migration — DataTable cells are data, not
  components, so the `verdict-badge` spans and conditional row classes
  could not have survived the move. Scoped to the strike ladder only, as
  decided; the other ten `.planning-table` tables are unaffected.

**Verified at close-out:** `gate-runner` green — `pytest` 2112 passed,
`mypy` strict clean (103 files), `pylint` 10.00/10; `dash-smoke-runner`
323/323; `boot-wiring-checker` on `maturity_selection` WIRED end-to-end
(schema → `_parse_maturity_selection` → `IpsConfig` → `state.py` →
`factory.py` → `design.py`'s two dial defaults); `policy-leak-checker`
CLEAN; `secret-scanner` CLEAN; `reduction-auditor`'s false-green pass on
the calendar 7/7 FAITHFUL.

### Not backfilled here

Everything between Phase 4's close and 5a — roughly #292 through #383,
including the clock-fixture seeding (#321/#343), the `/monitor` panel-level
error boundary (#362/#363), and the crash-convexity/skew re-canon
(#294/#303/#335/#338) — shipped across `v0.8.0`–`v0.8.6` but was never written up here in this
doc's milestone format; `CLAUDE.md`'s "Work in progress" section is the
running narrative for that stretch today, and `CHANGELOG.md` now has the
release-by-release list (backfilled in #390). Folding that stretch into
this doc's format is a separate pass, not done as part of recording
Batch 5. The Batch 3d provenance ledger from that stretch has its status
below.

## Batches 3d to 8e.1, and #308 — status, recorded after the fact

These shipped without a section here (#460). Each entry gives the status, the
merge and the first tag that contains it. `CLAUDE.md`'s "Work in progress"
carries the narrative and the decisions, and `CHANGELOG.md` lists them from
`[0.9.3]`.

### Batch 3d — one provenance ledger (#367, #368)

**Status: done** — PR #379 (`cdd5b9a`), merged 2026-08-26; first tag
`v0.8.4`. Hand-entered pricing inputs are graded beside the fetched market
readings, per series.

### #308 — `pages/design.py` split into `pages/design/`

**Status: done** — PR #400 (`2472d68`), merged 2026-09-03; first tag
`v0.9.3`. One module per panel; `page.py` is the composition layer.

### Batch 7e — navigation, sorting, print, tooltips, encrypted backup

**Status: done** — PR #406 (`feb3c8e`), merged 2026-09-05; first tag
`v0.9.3`. Closed #323, #357, #358, #388, #315 and #320.

### Batch 8b — the digest keeps its promises (#398, #399)

**Status: done** — PR #426 (`2d3dd77`), merged 2026-09-09; first tag
`v0.9.3`. The stale-data alarm now follows the two-channel rule.

### Batch 8c — skew window, liquidity checklist, skew beta

**Status: done** — PR #430 (`0efe0dd`), merged 2026-11-09; first tag
`v0.9.3`. The code half of #317 (the issue stays open for its handbook half)
and review findings N5 and N9 to N11. N11 left forward variance unbanded, so
#417 is still open.

### Batch 8d — a ladder, as an object (#410)

**Status: done** — PR #443 (`6fb2fe9`), merged 2026-11-09; first tag
`v0.9.3`. The Strike candidates grid and the Ladder composer.

### Batch 8e.1 — the position history (#313, #262)

**Status: done** — PR #444 (`cf9304e`), merged 2026-11-09; first tag
`v0.9.3`. Fills and boundary marks, realized carry in digest section 4, and
the Book changes panel. The same PR retired the matplotlib half of
`visualization/` (#312).

## Batch 9a — one referee for the convexity band

**Status: done.** The setup (#464), PR A (`fix/convexity-referee`, #466),
which closed #434, #431, #433, #436, #442 and #435, and PR B
(`fix/verdicts-say-why`, #468), which closed #432, #461, #462 and #463, were
released as 0.10.0. 9a.7b (#484) was released as 0.11.0: see below.
Follow-ups filed from this batch and still open: #473, #474, #476, #477,
#483, #492, #493, #494 and #495.

Review #4 found that "is crash convexity inside the IPS band?" was answered
in 13 places (nine that set a verdict, four that re-graded for prose), and
that they disagreed about what an *unmeasured* reading is, whether a figure
at another crash depth may be graded, and how a reading is rounded. Nothing
refereed them. `analysis/convexity_band.py` is now the only module that
orders a reading against `target_min_pct`/`target_max_pct`
(`grade_convexity`, returning `BELOW`/`WITHIN`/`ABOVE`/`UNMEASURED`); every
`bool` "meets" in the program is derived from its grade, never recomputed,
and a grep test fails if an inline comparison reappears.

**The referee's rule** (also in its module docstring, so it has one home):

- **Bounds are inclusive at both ends.** Exactly the floor or the ceiling is
  `WITHIN`.
- **The band belongs to one depth.** It is stated at the IPS crash depth
  (handbook: +10%..+20% at -25% SPX). A reading at any other depth is
  `UNMEASURED` against it, not a breach and not a pass (#431). The caller
  passes the depth the reading was taken at, so nothing has to remember.
- **Unmeasured is not breaching.** `None` in gives `UNMEASURED` out and
  `meets is None`, never `False` (#433). A book with no underlying has no
  protected notional, so `crash_convexity_pct` returns `None` there instead of
  a measured `0.0` that every grader read as a below-band miss. The IPS
  compliance section gains a third verdict, `INCOMPLETE`: nothing breached,
  but a banded metric could not be read. Vega's unmeasured row reads
  unmeasured too, as its own docstring always said.
- **Grade on the unrounded value, and never print a figure that contradicts
  its grade** (in the spirit of #393's freshness rule). One decimal place
  unless that puts the printed figure on the other side of a band edge from
  its grade (9.96% against a 10.0% floor is "9.96%", not "10.0%"); if two
  places still touch the edge it prints a strict-signed edge ("<10.00%").
  The ladder composer's IPS-depth cell printed "5.0%" beside a FAIL for a 4.99%
  reading until this rule found it.

**Decided, not reopened:** #436 keeps **gross** sizing (2026-11-13). Sizing
covers the offset on gross payoff, convexity is the gain over the hedge's value today, and an
offset-sized hedge can land 0.1pp under the floor. `sizing.GROSS_SIZING_NOTE`
says so beside every "covers the offset"; the §4 golden book's positions and
every contract count are unchanged.

**#442** pins `/monitor`'s dial path at its defaults to the composer's
scorecard through one helper, `monitor_scenario.ips_anchor_dials`. **#435**
retires `calculate_health_metrics`, an entry point with no product consumer
since #279; its single-source test now points at the live
`calculate_crash_convexity_pct`.

Tests: `tests/test_analysis/test_convexity_band.py` (the referee and the
no-inline-comparison guard) and `tests/test_app/test_convexity_surfaces_agree.py`
(every surface's grade equals the referee's over the same boundary grid, a
zero-underlying book through each builder, and the #436/#442 agreements).

### PR B: each verdict says what drove it

PR A made one number answer one question. PR B makes each verdict say which
trigger it came from, and says so in one voice.

**The roll plan's rule** (`roll_planner.leg_action`, also its module
docstring):

- A leg's action is **the most urgent of what each of its three triggers
  resolves to**, on `HOLD < CHECKED < DELAY < ROLL_BY < ROLL_NOW`
  (`_ACTION_URGENCY`, the one place the order is written). Time: ROLL is
  `ROLL_NOW`; REVIEW is `DELAY` where `gamma_theta_delay` applies, otherwise
  `ROLL_BY`. Convexity below the band is `ROLL_NOW`. Rally: ROLL is
  `ROLL_NOW`; REVIEW is `CHECKED` while convexity is in band, else
  `ROLL_NOW`.
- `ROLL_BY` is a roll that is **due, not overdue**: Rule 1's review buffer
  (181-270d at the shipped IPS), outside the window. It carries the date the
  window opens (`roll_status.roll_window_opens`: maturity less the window), and
  every surface prints it as `ROLL BY 2026-10-23`. Named `ROLL BY`, not the
  plan's `ROLL_DUE`, because `position_aging` already labels a leg *inside*
  the window "ROLL DUE".
- **The rationale names the trigger that produced the action**, never one
  that merely shares the leg's verdict (#461 was a verdict match). A tie goes
  to the earlier trigger in `roll_status.TRIGGER_PRECEDENCE` (time,
  convexity, rally), the order `verdict_reason` uses, so the table and the
  plan cannot name different triggers. A trigger that fired but lost is added
  as one sentence.
- `rally_review_cleared` lost two conditions, "the verdict is REVIEW" and
  "the time trigger is not also at REVIEW". Both existed because the action
  came from one worst verdict; each trigger now resolves on its own.

**One statement, five surfaces.** `roll_planner.leg_action_label` is what
`/design`'s roll plan, the roll status table, `/monitor`'s Decisions, the
digest's per-leg table and the snapshot's worst leg all print. The digest
still reduces `RollVerdict`; an action is never ranked there. The
`worst_roll_action` snapshot field is optional on disk.

**#463**: the time trigger's reason states Rule 1's rule with both edges read
from the IPS (`roll_status.time_trigger_phrase`). **#432**: the report's
convexity row is `CONVEXITY_ROW_LABEL`, "Crash convexity (hedge gain % of
book)", pinned by a test against the figure's definition. **#462**: the
digest's "Data quality" crossing is worded from the alarm that flipped.

Tests: `tests/test_analysis/test_roll_by.py` (the dated action, attribution
and what must not move), `tests/test_app/test_roll_action_surfaces_agree.py`
(five surfaces, one action and date), and additions in `test_roll_status.py`,
`test_weekly_report.py`, `test_weekly_snapshot.py` and `test_program_report.py`.

### 9a.7b: the verdict-trust tail

**Status: done** — PR #484 (`e97ad79`), merged 2026-11-15; first tag
`v0.11.0`. It closed #465, #467, #469, #470, #471 and #472, and fixed a count
in the digest's carry line: a leg standing at ROLL NOW sets the digest
headline, a rally REVIEW whose convexity cannot be measured gives no roll
action, the vega row never prints a figure that contradicts its grade, and the decision verdict
names the failing IPS rows it did not grade. `CHANGELOG.md` `[0.11.0]` has the
detail.

---

## Batch 9d.1 — trade forms on `/design` (#446)

**Status: done** — PR #486 (`ee16437`), merged 2026-11-16; first tag
`v0.11.0`. Close, Settle and Roll forms (review, then confirm), the
unsettled-expiry prompt, and required fees on Add. See RUNBOOK §6.1 and
`docs/part-x-coverage.md`, "The trade forms (9d.1)".

---

## Batch 9b — prices from a feed instead of typed-in numbers (1.0.0)

**Status: done.** 9b.0 (spike, PR #508), PR-A (fetch and store, #511), PR-B
(adoption, #512) and the chain-source switch (#514); released as 1.0.0.

Every price used to rest on four typed numbers: spot, the rate, the dividend
yield and each option's IV. The 9b.0 spike found three of them fetchable
(the dividend yield is not: put-call parity cannot isolate it) and that the
IV is better solved from the mid by this program's own engine than taken from
a vendor, whose rate and dividend differ from the book's.

- **PR-A** fetches and stores the chain and a Treasury rate, moves the
  market-data cache out of `exports/` (the payload is vendor data, not
  backup), fills the liquidity check from the chain, keeps a small daily
  record of it under `exports/chain-history/`, and shows it on a read-only
  panel. Nothing was priced on it.
- **PR-B** prices on it: a typed book plus a derived priced view, resolved
  once at start (so the nightly refresh is followed by an app restart), one
  origin per input, overrides and a fallback ladder (D8), a dividend-yield
  edit, candidate IVs on the same smile, and a realized-carry flag for an IV
  that changed source. Closed #413 on its root cause and superseded #510.
- **#514** made the chain's source a required policy key
  (`pricing_feed.chain_source`: `none`, `marketdata`, `cboe`) after Cboe
  began refusing automated clients, and added MarketData.app as the licensed
  source. Its lower tiers serve only fully closed sessions, so the book is
  priced one session behind; a tier that serves same-day quotes would be a
  small follow-up. **`cboe` has since been retired** (#523, PR #529, in
  2.0.0): `chain_source` is `none` or `marketdata`.

The decisions, so they are not re-litigated: resolve once at start and
restart nightly (not a live reload); one book rate from one named series; a
fetched value is never saved to the book; an override lasts until cleared and
is listed so it is not forgotten; new policy keys have no code defaults.
Follow-ups filed: #513 (flaky form-fill tests on slow runners) and #515
(wording on the adopted-pricing screens). See `docs/market-data.md`, "Fetched
pricing inputs", and RUNBOOK §4.1.

---

## Batch 9c — the quarterly operator (3.0.0)

**Status: built and released as 3.0.0; partner test not yet run.** The
release follows `docs/RELEASING.md` and RUNBOOK §9. The design is `docs/quarterly-operator.md`, whose "As built" notes record where
the build differs.

| Step | What | PR |
|---|---|---|
| 9c.1, 9c.2 | Orient report (not tracked) and design note | note in #544 |
| 9c.3 | The pricing feed alone prices the program | #544 |
| 9c.4 | One action queue and its headline | #550 |
| 9c.5 | Verdict first, one vocabulary, quieter pages | #551 |
| 9c.6 | The breach ladder, the quarterly review, policy without code defaults | #553 |
| 9c.7 | The checklist (`docs/quarterly-review.md`), cold read, partner test | #559 |

### Cold read (9c.7, 2026-12-04)

An invented book, read as page text only, feed healthy, feed down and with an
override active. The first eight questions are the ones the 9c.1 baseline
asked; this table is the tracked record of both runs:

| Question | 9c.1 baseline | 9c.7 |
|---|---|---|
| Does anything need me? | guessed | answered |
| By when? | guessed | guessed |
| Inside policy; if not, which rule and for how long? | guessed; stuck on how long | guessed |
| Is any number stale or typed? | guessed | guessed |
| The next roll, and when? | guessed | guessed |
| What did it cost? | guessed | guessed |
| What must I confirm? | guessed | stuck |
| What if the feed is down? | stuck in part | stuck |

The two runs are not like for like: the baseline had one weekly snapshot, no
review form, and no real outage.

On the checklist's own eight steps in the three states (24 readings): 8
answered, 10 guessed, 6 stuck. **The bar in the design's B10 (every step
answered) is not met.** #558 holds the plan to close it.

- Fixed as wording, after the read and **not re-read**: items with no date,
  what the week count means, a feed fault the reader cannot mend, an override
  in the header, cost "not yet measurable", the Roll plan's heading over a
  spread nothing asks to roll, what to type for a breach, a dividend yield
  that cannot be checked, and what stays in the queue after the confirm.
- Filed: #554 (old prices not said on most `/design` sections), #555 (the
  theta total's date), #556 (figures needed to act on a trim or a roll), #557
  (smaller wording).
- Not exercised: the invented book never started its position history, so no
  realized-cost figure was read.

### Cold read (CU-5, 2026-12-05)

The same three states, built by the harness now in the repo
(`tests/cold_read.py`), with at least six weekly marks.

| | Answered | Guessed | Stuck |
|---|---|---|---|
| Eight checklist steps in three states, 9c.7 | 8 | 10 | 6 |
| Eight checklist steps in three states, CU-5 | 14 | 7 | 3 |
| The eight questions in three states, CU-5 | 11 | 11 | 2 |

The questions by state (the 9c.7 read recorded one verdict per question, so
the two are not like for like):

| Question | Feed healthy | Feed down | Override |
|---|---|---|---|
| Does anything need me? | answered | answered | answered |
| By when? | guessed | guessed | guessed |
| Inside policy; if not, which rule and for how long? | answered | answered | answered |
| Is any number stale or typed? | guessed | answered | guessed |
| The next roll, and when? | guessed | guessed | guessed |
| What did it cost? | answered | answered | guessed |
| What must I confirm? | answered | guessed | guessed |
| What if the feed is down? | stuck | answered | stuck |

**B10 is still not met**, so #558 stays open.

- Most of the guessed readings came from one fault: the queue and the roll plan
  gave two dates for one roll when the window opened on a closed day.
- Stuck in all three states: the dividend-yield check, which needs a figure
  published outside the program. No screen change can answer it for a reader
  who may not look it up.
- Fixed after the read and **not re-read**: the one roll-by date; a grouped
  breach says which way every row goes and which row's week count may be
  short; a same-expiry roll is said not to answer a time trigger; the word
  key explains the week count and PRICING FEED DOWN; the review's act-by and
  confirm wording; and three phrases that read as contradictions. The harness
  now prices on the previous close, holds one price while the feed is down and
  prints the email's subject; three reported contradictions were its own.
- Filed: #583 (two urgencies for one reading), #584 (figures with no units or
  basis), #585 (no figures for a time roll's later expiry).

### Cold read (9e.7, 2026-12-09)

Run on `main` at 9e.5 (#632 merged). **9e.6 is not on `main`**: the carry row
and the theta keys are as 9c.6 left them, so the carry readings below are
pre-9e.6 and must be re-read after it. The harness (`tests/cold_read.py`)
built the four states of the invented book and dumped their pages. One
`cold-reader` per state was given only its pages, the checklist and the eight
questions: no source, no docs. The baseline is CU-5, the last tracked read,
because the 9e.1 orient was a session report and was never tracked.

| Checklist | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 6 | 1 | 1 |
| Feed down | 6 | 1 | 1 |
| Override | 6 | 1 | 1 |
| After a time roll | 6 | 1 | 1 |
| 9e.7, four states (32 readings) | 24 | 4 | 4 |
| CU-5, three states (24 readings) | 14 | 7 | 3 |
| 9e.7, the same three states | 18 | 3 | 3 |

| Eight questions | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 5 | 3 | 0 |
| Feed down | 7 | 1 | 0 |
| Override | 5 | 3 | 0 |
| After a time roll | 5 | 3 | 0 |
| 9e.7, four states (32 readings) | 22 | 10 | 0 |
| CU-5, three states (24 readings) | 11 | 11 | 2 |

**B10 is not met.** Every state has a step that is guessed or stuck. Step 7,
the dividend-yield check, is stuck in all four. Amending that step alone
would still leave guessed steps in three states, so B10 needs fixes as well
as the decision below.

**Stopped here, as the plan asks: the partner test waits.** The fixes, each
with where it came from (the reader's state, or an auditor):

1. **The dividend-yield check (step 7, all four states).** The published S&P
   figure is on no page, and the program cannot show it. This is the
   operator's decision before 9e.8: change the checklist step, or amend B10.
   No screen change answers it.
2. **The decision's date (steps 3 and 6; "by when" in two states).** An
   undated **Do this** item prints no date, and the form's Act-by field takes
   a date for a choice that reads "at the next roll". Fix: the form takes the
   roll's date for that choice, and an undated item says it is for today.
3. **Two runs for one item (healthy).** The same convexity item reads "new
   this week" in one place and "standing since … (7th week)" in another. Fix:
   one run per item, as 9e.4 decided.
4. **Two sizes for one roll cost (step 5, healthy and feed down).** "As held"
   and "covering count" are printed without the count named.
5. **A realized cost with no stated basis (step 6, override; "by when" and
   cost in other states).** The cost is shown on `/monitor` while `/design`
   says no book change is recorded, and "marks" is never defined. Fix: say
   what the figure is measured from.
6. **Readings that move at Confirm (override).** Carry and convexity change
   between the screen before Confirm and the one after, with no reason given.
   Fix: say on the post-Confirm screen that the override was cleared and the
   book is priced on the feed again.
7. **Urgency that disagrees with its own text (healthy, feed down).** A
   reading past its outer line is queued **Worth a look**, while its How says
   to rebalance. **Corrected in the B10 close-out:** 9e.5 did not cover this.
   The level is right by design; the How reads as an order.
8. **ROLL means two things (digest, every state).** "Worst roll verdict: ROLL"
   can be a convexity shortfall, which is ROLL IF ADDING. Fix: the digest
   prints the convexity case as ROLL IF ADDING (vocabulary collision C1).
9. **FAIL against accepted (override, after review).** The legend gives FAIL
   the level **Do this**, but an accepted FAIL reads **Nothing needs you**.
   Fix: the legend says an accepted FAIL is listed quietly.
10. **Words with no gloss (every state).** "Keep", "Leave it, not renewed",
    "Revisit if", "Decide later", "before monetization", "marks", "skew
    beta", "VaR", "gamma drift", "hedge efficiency", "Your value" against
    "Override", and "delta-ratio target". PRICING FEED DOWN is glossed only in
    a footnote. Fix: a glossary entry in the PR that owns each surface.
11. **A favourable word on a failing reading (override).** "ATTRACTIVE" sits
    beside a multiple above its band. The false-green audit of that strip has
    not been run; run it before deciding.
12. **Three words for not measured.** "Not yet measurable", "not graded yet"
    and "not measured" all say the same thing. Fix: one word for one state.
13. **The clock on `/health` and on the pages (every state).** `/health`
    reads the wall clock; the pages read the program's pinned day. The
    harness pins the day, so part of this is the harness. **Corrected in the
    B10 close-out:** the stamps are product code reading `datetime.now`, not
    `clock.py` (the cache manifest's write time, its age, and the saved book's
    export stamp), so the harness's one pin could not cover them.
14. **Feed down, outside its own state (Q8 guessed in three states).** Only
    the feed-down state answers "what if the feed is down". Fix: a pointer on
    the healthy pages to what the book is priced on if the feed stops.
15. **Old quotes counted two ways (feed down).** `/health` counts no lots on
    old quotes, while each leg on `/design` says its quote is past the
    feed-down limit. Fix: one test, or say the two are different tests.
16. **Formatter bypasses (format-auditor).** 135 render sites: 63 through the
    shared formatter, 54 bypass it, 13 are ambiguous, 5 are unitless (three of
    the bypasses are `/health`'s ISO fields, which are sanctioned). Priorities:
    the digest's "What changed" labels percentage-point moves as "%"; instants
    print in New York whatever `program.timezone` says; and "days" appears
    with no count basis. The 9e.4 ratchet did not catch any of these. Fix:
    `format_pp` for the moves, a timezone argument at each instant, and a basis
    in `format_days`.
17. **Registry words that never print (vocabulary).** `ACT_OVERDUE` is never
    rendered. Several words are typed into the queue, not printed through
    `say()`, and `UNGRADED` is blank. Fix: render or remove `ACT_OVERDUE`, and
    route the typed copies through `say()`.

Vocabulary, for the record: about 110 words; 11 collisions, 12 synonym sets
and 11 orphans. The format-auditor's and vocabulary-auditor's reports are in
the session only, and the readers' reports too: they quote page text and so
are not tracked here.

### Cold read (B10 close-out, 2026-12-10)

Run on `main` after close-out PR 4 (#643), so 9e.6 and the close-out's four
PRs are all in. The harness (`tests/cold_read.py`) built the four states of the
invented book. One `cold-reader` (Haiku) per state was given only that state's
pages, `docs/quarterly-review.md` as the checklist and the eight questions:
no source, no other docs. The readers' reports quote page text and so are
kept in the session, not here.

The eight checklist steps, by state:

| Step | Healthy | Feed down | Override | After a time roll |
| --- | --- | --- | --- | --- |
| 1. The email's subject | answered | answered | answered | answered |
| 2. The price line | answered | answered | answered | answered |
| 3. "Does anything need doing?" | guessed | guessed | guessed | guessed |
| 4. "Where the program stands" | answered | answered | answered | guessed |
| 5. The roll plan | answered | answered | answered | answered |
| 6. A decision's choices | answered | answered | answered | answered |
| 7. The quarterly review | stuck | guessed | stuck | guessed |
| 8. Confirm | answered | answered | answered | answered |

| Checklist | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 6 | 1 | 1 |
| Feed down | 6 | 2 | 0 |
| Override | 6 | 1 | 1 |
| After a time roll | 5 | 3 | 0 |
| This read, four states (32 readings) | 23 | 7 | 2 |
| 9e.7, four states (32 readings) | 24 | 4 | 4 |

The eight questions, by state:

| Question | Healthy | Feed down | Override | After a time roll |
| --- | --- | --- | --- | --- |
| Does anything need me? | answered | answered | answered | answered |
| By when? | guessed | guessed | guessed | answered |
| Inside policy; if not, which rule and for how long? | answered | answered | answered | guessed |
| Is any number stale or typed? | guessed | answered | guessed | guessed |
| The next roll, and when? | answered | answered | answered | guessed |
| What did it cost? | answered | answered | guessed | guessed |
| What must I confirm? | answered | answered | answered | answered |
| What if the feed is down? | guessed | answered | answered | answered |

| Eight questions | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 5 | 3 | 0 |
| Feed down | 7 | 1 | 0 |
| Override | 5 | 3 | 0 |
| After a time roll | 4 | 4 | 0 |
| This read, four states (32 readings) | 21 | 11 | 0 |
| 9e.7, four states (32 readings) | 22 | 10 | 0 |

**B10 is not met.** Two steps fail in every state: step 3 (guessed in all
four) and step 7 (stuck or guessed in all four). A fifth step, 4, is guessed
after a time roll. The bar was 32 of 32; it is 23. The read is no better than
9e.7's, and the questions, which are not the bar, are no better either. **9e.8
waits.**

What failed, and where it comes from:

1. **Step 3, the decision's date (all four states).** The decision item
   prints no date of its own, and the checklist says an undated **Do this** is
   for today. But its **Act** choice carries a "by" date, which a reader takes
   for the decision's, or cannot reconcile with "today". 9e.7's fix 2 reached
   the checklist and the form, not the item. Fix: the item says what it is
   due, in its own words.
2. **Step 7, the yield and the form (all four states).** (a) The harness's
   `published-yield.txt` has no as-of day and does not name the S&P page, so
   a reader cannot call it current. That is the harness's fault. (b) Two
   readers could not fill the breach part of the form "from the pages": it
   asks for a choice, a reason and a "Revisit if", which are the operator's
   words. That is the brief's fault: the harness should supply the operator's
   decisions, as it supplies the published yield. (c) After a roll, step 7.3
   points at "the date on the roll's item" and the form at "the date above",
   but no roll item exists in that state. That is the checklist's and the
   form's fault.
3. **Step 4, after a time roll.** A vega row reads "new this week" and sits in
   the breach form, while the Monday email's compliance rows read it PASS and
   the checklist says a breach only just begun is not in the form yet.
4. **Contradictions between surfaces**, by class (the states they were
   found in):
   - `/health`'s cache-manifest age against the page's "prices read" time
     (all four). **The harness:** its pin returns noon in whatever zone a
     caller asks for, so two stamps from one pinned moment differ by the
     zone's offset. Not a product fault.
   - **Fetched** on the pages, **CACHED** on `/health` and in the digest, for
     the same readings (healthy, override, after a roll); and **STALE** on
     `/health` where the pages say **Last good** (feed down).
   - **ACCEPTED: nothing to do before the review** on a confirmed breach,
     against the legend's level for **accepted**, **Nothing needs you**
     (override, after a roll).
   - The digest's compliance rows include a net-loss row that no page shows
     (healthy, feed down, after a roll).
   - A decision "holds until" one date and is to be acted on "by" another
     (healthy, override).
   - The digest's theta carry starts a week before the history the pages say
     begins (healthy, override).
   - A roll's cost is printed for two sizes ("as held" and "covering count")
     and no page says which is the trade (healthy, feed down, override).
     9e.7's fix 4 named the count; it did not say which to use.
   - "Leave it, not renewed" "does not cancel it" in the checklist and
     "lapses on its date" on the form (healthy, after a roll).
   - Old quotes counted two ways: `/health` counts no lot on an old quote,
     while each leg on `/design` says its quote is past the limit (feed down;
     9e.7's item 15, still there).
   - The digest's figures and the pages' differ with no valuation day beside
     each (feed down, healthy).
   - After a roll only: the digest's replacement strike against Book changes;
     "Hedge cost: FAIR" beside a decision that says the hedge costs more than
     the budget allows; "with any trades recorded" against trades marked
     after the last mark.
   - The checklist says the cost line reads **Not yet measurable**; the page
     says **Not checked yet** (close-out PR 4 reworded the page; the
     checklist was not updated).
5. **Words with no gloss on `/monitor` and `/design`** (every state): IPS (the
   digest glosses it, the pages do not), theta, vega, gamma, convexity, IV,
   chain, OTM, DTE, "runway", "high-gamma window", "a closed day", "tasks" as a
   count word.

The fixes, in order of how many states each clears: the decision item's own
date (1), the harness's published yield, operator decisions and clock pin
(2a, 2b, 4), the checklist and form for a state with no roll item (2c), the
checklist's cost wording (4), the vega row (3), and one word per reading for
Fetched / CACHED / STALE and for **accepted** (4). Each is filed (#644 the decision's date, #645 the harness, #646 the
checklist and the form, #647 one word per reading, #648 two answers for one
thing, #649 the pages' glossary, #650-#655 what the earlier PRs left); built in
close-out PR 5 (`fix/b10-5-reread`), which closes #644-#655 and #616. The
re-read is the next section.

### Cold read (B10 close-out re-read, 2026-12-10)

Run on `main` after close-out PR 5 (#659) merged, with no code change. The
harness built the four states of the invented book; one `cold-reader` (Haiku)
per state was given only that state's pages (each file named, including
`published-yield.txt` and `operator-brief.txt`), `docs/quarterly-review.md` as
the checklist and the eight questions. The day of reading was the day the pages
state. The readers' reports quote page text and so stay in the session.

Two first readings were discarded and re-run, since the fault was the brief's:
one reader was given a folder and could not list it, and one saw only three of
the ten files. The four readings below each had every file.

The eight checklist steps, by state:

| Step | Healthy | Feed down | Override | After a time roll |
| --- | --- | --- | --- | --- |
| 1. The email's subject | answered | answered | answered | answered |
| 2. The price line | answered | answered | answered | answered |
| 3. "Does anything need doing?" | answered | answered | answered | answered |
| 4. "Where the program stands" | answered | answered | answered | guessed |
| 5. The roll plan | answered | answered | answered | answered |
| 6. A decision's choices | guessed | guessed | guessed | answered |
| 7. The quarterly review | answered | answered | guessed | answered |
| 8. Confirm | answered | answered | answered | answered |

| Checklist | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 7 | 1 | 0 |
| Feed down | 7 | 1 | 0 |
| Override | 6 | 2 | 0 |
| After a time roll | 7 | 1 | 0 |
| This read, four states (32 readings) | 27 | 5 | 0 |
| Previous re-read, four states (32 readings) | 23 | 7 | 2 |

The eight questions, by state:

| Question | Healthy | Feed down | Override | After a time roll |
| --- | --- | --- | --- | --- |
| Does anything need me? | answered | answered | answered | answered |
| By when? | answered | answered | guessed | answered |
| Inside policy; if not, which rule and for how long? | answered | answered | answered | guessed |
| Is any number stale or typed? | guessed | answered | answered | answered |
| The next roll, and when? | answered | answered | answered | answered |
| What did it cost? | answered | answered | answered | guessed |
| What must I confirm? | answered | answered | guessed | answered |
| What if the feed is down? | guessed | answered | guessed | guessed |

| Eight questions | Answered | Guessed | Stuck |
| --- | --- | --- | --- |
| Feed healthy | 6 | 2 | 0 |
| Feed down | 8 | 0 | 0 |
| Override | 5 | 3 | 0 |
| After a time roll | 5 | 3 | 0 |
| This read, four states (32 readings) | 24 | 8 | 0 |
| Previous re-read, four states (32 readings) | 21 | 11 | 0 |

**B10 is not met.** No step is stuck, and steps 3 and 7, which failed in every
state last time, are now answered in all but one. But five steps are still
guessed (bar: none), and every state has at least one contradiction between
surfaces (bar: none). The bar was 32 of 32; it is 27. **9e.8 waits.** (Superseded: the operator released 5.0.0
with B10 unmet; see the issues below.)

What is still guessed, and why:

1. **Step 6, what an Act choice trades (healthy, feed down, override).** The
   choice's text says the trim reaches every option lot, short ones too, while
   the roll plan resizes one lot; and what the choice does to convexity, vega
   and the net loss is "not worked out here". A reader cannot say which lots
   Act touches or what it leaves in or out of policy. Override also reads the
   restructure option as not costable, since the ladder's rungs cannot be
   priced.
2. **Step 7, the override part (override).** The form shows neither Keep nor
   Clear chosen, the review step shows Clear, and `operator-brief.txt` says
   nothing about the override. **The harness's fault:** the brief lists
   breaches only.
3. **Step 4, how long (after a time roll).** Carry's row says since when;
   convexity's row says only its week count, with no start date.
4. **By when (override).** The carry decision's item says "Due now" while its
   Act choice carries a by date; the page does not say which governs.
5. **What if the feed is down (healthy, override, after a time roll).** The
   limit past which the feed counts as down is on no page, and who mends it
   is a pointer to the RUNBOOK.
6. **Stale or typed (healthy).** The market readings are stamped at the start
   of the day while the prices are a close, so a reader cannot tell which close
   a reading is.
7. **Cost after a roll (after a time roll).** The roll's cash is in Book
   changes and no page totals it or says whether it is "cost"; the realized
   cost beside it says some changes are not in it.

Contradictions between surfaces, by class (the states they were found in):

- **Delta-ratio target.** The word key says the target is the share of
  equity delta the hedge should offset; the trigger's deviation reads from the
  net delta. Read one way the deviation is small, the other way large
  (all four).
- **Fetched on the pages, CACHED on `/health`** for the chain and the rate,
  beside a word key that says CACHED means fetched earlier (override, after a
  roll). #647 glossed the pair; it did not make one word.
- **Accepted-until date.** The checklist says the form shows the last day the
  next review can be on time; the form shows a day after the grace period
  (healthy, override). Also "until the next review" in the word key against a
  later date on the form (feed down).
- **Net delta "Past its outer line" in `/design`, "This can wait" in the
  queue** (feed down, after a roll). Each reader assumed an outer line is not
  urgency; no page says so.
- **Digest against pages**, from different valuation days. Readers explained
  these by the new "Priced on" line, but only by assuming it (feed down, after
  a roll). In the feed-down state the digest's realized carry equals its model
  theta in the same section that says they "will not agree".
- **Runway.** "The longest put" in the word key; "the nearest long put" in the
  cliff panel (override, healthy).
- **Trigger name.** The delta note cites "Delta ratio deviation"; the row is
  "Net delta vs target" (healthy).
- **Numbers that move on Confirm** when an override is cleared: the decision
  was made on figures the book no longer shows (override).
- **/health against pages.** The manifest reads as just written while the page
  says to refresh; history reads fine while a weekly mark was priced past the
  limit (feed down).
- **A crash payoff** in the strike candidates reads below the intrinsic value of
  the put it describes (healthy). Not yet checked: it may be a basis the page
  does not say.
- **Market-readings stamp** against the close (healthy, after a roll).

Not contradictions, but flagged: "stood since" equals the first day of the
history in every state (it may be counted from the history's start, and no page
says); and words with no gloss that cost a reader (the crash-skew chip, "tenor",
"rung", "tranche", "gross", "pp", "covering count", "net loss", "FAIR",
"CACHED", "runway" and the ladder's terms).

The fixes, in order of how many states each clears: the delta-ratio target's
one meaning (all four); the Act choice naming the lots it trims and saying what
it does to the other rows (3); the feed-down limit stated on a page (3); one
word, or a stated difference, for Fetched / CACHED (2); the accepted-until
date, checklist and form agreeing (2); convexity's start date (1); the
override's line in the brief, in the harness (1); a roll's cash totalled and
named (1); the market readings' stamp (1); glosses for the words above. Each
is filed, #661-#678 (the delta-ratio target #661, the Act choice #662, the
feed-down limit #663, Fetched/CACHED #664, the accepted-until date #665,
convexity's start #666, the harness's override brief #667, the roll's cash
#668, the readings' stamp #669, the glosses #670, and the remaining
contradictions #671-#678). The operator has decided to release v5 with B10
unmet; these stay open against #558.

### Partner test

**Retired from B10 (2026-12-09), by the operator's decision.** It was never
run with a partner: on 2026-12-04 the operator ran the setup and the steps
themselves, which checks the setup and not what a first-time reader can do.
B10 is now the cold reader alone, so nothing tests a real first-time reader.
The method is kept in the design's history, not as a gate. If a partner does
run it, record it here in words and never as a figure from the book.

---

## Batch 9d — what the program cost

**Status: done.** 9d.3 (history health, #601) and 9d.4 (cost since inception,
#604) are merged, and both shipped in 4.0.0 (#611). Review #4 put 9d last on
the path: the trade forms, then history health, then cost since inception.
Part IX says that question decides whether a family keeps hedging. The trade
forms shipped first, as "9d.1" (above). This batch's steps are 9d.1 orient
(a session report, not tracked), 9d.2 this note, 9d.3 and 9d.4.

The orient's code findings, so they are not re-derived: realized carry has one
arithmetic (`realized_carry`), but `/monitor`, digest §1 and §4 each gate it
differently. `since_inception` compares IV origins only at its two end marks,
so a source change that flips and flips back inside the span is never named
(N13, #566). The Book changes panel's "since the last mark" uses recorded
time where the identity uses trade date. A missing `marks.jsonl` makes the
weekly job write a fresh opening mark (`history_cli.take_mark`,
`is_opening=not existing`): the history silently restarts. An absent
`decisions.jsonl` re-arms every accepted breach with no cause named. A
missing or unreadable snapshot shortens every week count with no word said.
`calculate_hedge_success_pct` has no product caller.

### The decisions

1. **Cost since inception is gross realized carry, from the opening mark
   to the latest, on model marks.** It is the handbook's identity
   (`V0 + P − R_routine − V1`), mark-to-market at both ends, never a cash
   sum. Gross is the figure because it is the premium the budget is
   written against; net of monetization is said beside it whenever
   monetization was received. It carries no live-book gate: it contains no
   price read today, and is labelled as of its closing mark's date. Digest §1's
   "not measured" while §4 prints the figure goes with that gate.
   - **A re-pricing period counts in full, and is named.** A mark holds one
     value per lot, under one IV source, so the re-pricing cannot be
     separated from carry. Each source change at any period boundary in the
     span is listed beside the figure: lot, from, to, which mark. A
     re-pricing is not a reconciliation break. "Not reconciled" means a fill,
     fee or lot is unexplained, so a reader can tell a re-pricing from a
     missing fee without leaving the page.
   - The test cases are invented: a hand-over to the feed, and one that
     flips back. Before 9d.4 merges, a copy of a real history is checked in
     the session for whether each source change it holds is a real change
     or only a label.
   - **A change of `MarkBasis` starts the span again.** The identity refuses
     a cross-basis period, so the figure runs from the latest basis change
     and says that the marks changed basis on that date.
   - **One function computes it, and one function words it.**
     `analysis/realized_carry.cost_since_inception` replaces
     `since_inception`, which is deleted. It sums every period between
     consecutive marks: on one basis that equals the end-to-end figure, and a
     test asserts it. Its breaks and re-pricings are the union over all
     periods. `reporting/program_cost.cost_lines` gives the figure and its
     note to the `/monitor` headline, digest §1 and §4, and the gauge.

2. **Hedge success (#447) is realized carry against the carry budget.**
   Part IX judges a program on its budget, its convexity and keeping to its
   rules, never on P&L. Convexity and the rules are already graded.
   `calculate_hedge_success_pct` sets a modelled crash P&L against carry,
   the framing Part IX rejects, so it is deleted.
   - The reading is `gross_annual_pct` since inception beside
     `budget.annual_carry_pct`, with the span in days.
   - **Ungraded, and said so, until the span covers a year**, the budget's own
     period. Annualising a few weeks is not a reading of an annual budget.
     After a year it reads within or over budget.
   - It is never a second compliance row and never a queue item. The theta
     carry row stays the budget's one grade, and this is said beside it.

3. **History health (#445).** `analysis/history_health.assess_history`
   grades one condition per finding. `/health` reads a cached assessment,
   re-run when a history file's size or modification time changes, so each
   check is one `stat` and stays O(1).

   | Condition | `/health` | Queue |
   | --- | --- | --- |
   | `UNREADABLE`: a history or decisions file does not parse (file and line named) | degraded | Do this |
   | `LOST`: a file has fewer records than the newest snapshot recorded (missing or truncated) | degraded | Do this |
   | `DUPLICATE`: one event id or mark date recorded twice | degraded | Do this |
   | `UNEXPLAINED`: `reconcile_book` cannot explain a lot the book holds | degraded | Do this |
   | `MARK_LATE`: the newest mark is older than `history.mark_late_after_days` | degraded | Do this |
   | `GAP`: two consecutive marks further apart than that limit | said | none |
   | `NOT_STARTED`: no opening mark and no fills | said | none |

   **The rule** (in `health_checks.py`'s docstring, beside the feed's):
   status degrades only on a present fault a person can mend now. A
   history that cannot be read, has lost records, holds one twice, cannot
   explain a lot, or has missed its mark degrades it. A past gap does not:
   it cannot be mended, and a switch that stays degraded is ignored.
   - `history.mark_late_after_days` is a new required IPS key with no code
     default. **Breaking for a live `config/ips.yaml`.**
   - The digest heartbeat still means "the digest arrived", and it is not
     withheld. A degraded history reaches the digest's subject through the
     queue, as every "do this" does.
   - The backup job checks the history parses before archiving it. If it
     does not, the job keeps the last good archive and does not ping, so a
     heartbeat watches the one file that cannot be rebuilt.
   - **Only `history_cli init` writes an opening mark.** The weekly job, with
     no marks, refuses the mark and says so rather than restart the history.
     An empty book still takes its mark (V1 = 0) before the digest refuses.
   - `LOST` needs a count to compare against. The weekly snapshot gains
     `history_records` (marks, events and decisions, as counted when the
     digest ran). Older snapshots are converted once to `null`, meaning
     not recorded.

4. **A missing week (#548) is bridged and named.**
   - A run carries over an unrecorded week when the snapshots on both
     sides hold the condition. An unknown week is not a break, and a count
     that restarts would read low on a headline.
   - `Run` gains `unrecorded_weeks`. Every count with one says so ("5th
     week, 1 not recorded"), on the pages, the queue and the digest.
     `since` stays the first snapshot's date, so the count is weeks since
     then.
   - "What changed" names its comparison date, and how many weeks back it
     is, when that is not last week.
   - The snapshot loader validates field types, so a wrong-typed file is
     skipped and named like an unreadable one, never fatal to the digest.
     The digest's diff step is guarded too.

5. **Digest §4 (#488, #555) states:**
   - the figure and its note from `cost_lines`;
   - the latest period;
   - the re-pricings, every one;
   - the reasons it is not reconciled, all of them, grouped by kind;
   - `reconcile_book`'s lot findings against the saved record;
   - the closing mark's `sessions_behind` when it is not zero. This
     replaces #488's spot age, whose fields 9c.3 removed.
   - **One positive line when the span is clean:** "Every recorded fill and
     fee ties to the marks, and every lot held is explained."

   The theta total stays a separate, labelled model figure dated as #555
   fixed it, and the gauge from 2 sits under it.

6. **In 9d:** #534. It is three lines in a store the book is priced from,
   so it rides in 9d.3. **Out:** #448's sweep. It is unrelated to the
   history and goes to a later cleanup batch, except
   `calculate_hedge_success_pct`, which 9d.4 deletes and notes there.

7. **Two PRs:** 9d.3 is history health: 3, 4, the opening-mark guard and
   #534. 9d.4 is cost since inception: 1, 2 and 5. 9d.3 goes first,
   because 9d.4's §4 reads its assessment for the lot findings.

### As built (9d.3)

Where the build differs from the decisions above:

- **`NOT_STARTED` counts fills only.** An imported book is a book edit, so a
  host that has imported and not yet run `init` reads NOT STARTED, not LOST.
  Fills with no mark at all are LOST.
- **The backup stops on damage, not on every degraded finding.**
  `history_cli check` exits `0` (whole), `10` (degraded, every file whole: a
  late mark or an unexplained lot) or `20` (`UNREADABLE`, `LOST` or
  `DUPLICATE`, the `DAMAGING` set). The codes are `10` and `20`, not `1` and
  `2`, because a crashed Python exits `1` and a docker failure `125`: any
  code other than these three is "could not be checked", never "whole". The
  backup keeps the last good archive and does not ping on `20` or when the
  check cannot run; a late mark must not stop backups. The check runs in the `jobs` container and needs no policy:
  without `ips.yaml` the late-mark grade alone is left out
  (`mark_late_after_days=None`), since the backup script's own rule is that a
  policy fault never trips its heartbeat.
- **A skipped snapshot is said beside the queue** (`ActionQueue.notes`, from
  `read_snapshot_history`'s skipped files), on both pages and in the digest,
  and as a said-only `SNAPSHOT SKIPPED` finding on `/health` and in
  `history_cli check`. It is not a queue item and does not degrade, because
  nothing a person does tonight changes the week's count except a restore.
  The digest's heartbeat is unchanged: it still means "the digest arrived".
  `/health`'s cache keys on each snapshot file, since a file rewritten in
  place leaves its directory's time alone.
- **A loss is named every week, not once.** The snapshot's `history_records`
  is a high-water mark (`HistoryRecords.high_water`): the digest writes the
  larger of what it counts now and what the last snapshot held, so a file
  that lost records is still short of the baseline next Monday. The count is
  guarded: an unreadable directory leaves the field empty and the digest
  still goes out.
- **`init` cannot restart a lost history.** It refuses when `marks.jsonl`
  holds a mark, and when the last weekly snapshot counted marks the file no
  longer holds. A routine `mark` with no marks says marks were lost if the
  history had started, and to run `init` if it never did.
- **A gap rounds to whole weeks** (`round(days / 7) - 1` unrecorded), so a
  digest a few days late is no missing week.
- The empty-book mark already ran before the digest's refusal; it now needs a
  started history like every routine mark.

### As built (9d.4)

Where the build differs from the decisions above:

- **`CostLines` has more than four fields.** `figure`, `net_figure`,
  `annualised`, `net_annualised`, `note`, `budget`, `repricings` and
  `measured`, and a `detail` property (the gauge sentence, then every
  re-pricing) that `/monitor` prints under the figure. `HeadlineNumber`
  gains `detail` for it; the digest's §1 prints the value and note only and
  leaves the list to §4.
- **Breaks are typed.** `RealizedCarry.breaks` is `tuple[Break, ...]`, a
  `BreakKind` and its sentence, so §4 can group every reason by kind instead of
  listing five and counting the rest.
- **A re-pricing is not a break.** `RealizedCarry.repricings` holds them and
  `reconcilable` ignores them. `since_inception` is deleted;
  `cost_since_inception` sums the periods.
- **Which reasons are the union.** A reason read off a fill or an edit is
  the union over the periods; one read off a mark (expired unsettled, not
  priced, priced from a corrected opening price) is read once over the marks,
  so a mark shared by two periods says it once and two lots on one contract
  say it twice. A fill on the wrong side of a mark is read at the span's two
  ends instead: a re-dated fill moves its lot and its cash across an inner
  mark, and the span still ties, so the span is not called unreconcilable for
  it. Each period that has a reason the span lacks is named in §4
  (`ProgramCost.periods`), and the clean line is not printed while one does.
- **The gauge.** Within or over budget needs the span to cover 365 days
  (the budget's own period, `BUDGET_PERIOD_DAYS`, not a policy threshold) and
  to be reconciled and one book (`ProgramCost.holding_changed`: the
  underlying holding the same at every mark); otherwise it is ungraded and
  says why. A graded sentence says how many re-pricings it includes. The
  denominator is the portfolio's value at the span's start, said in the
  sentence, since the theta row uses book notional. The rate prints with
  `display_carry`, so a hair over the budget never reads equal to it.
- **Where it sits.** `/monitor`: under the five numbers in "Where the program
  stands", not in the crash scenario's cost panel, which is inside a
  section that needs every lot priced and moves with the dials. Digest §4:
  the sentence under the theta rows.
- **§4 reads the history check.** The digest runs the same
  `assess_program_history` the queue does and §4 lists its `UNEXPLAINED`
  findings. With no check (it raised) §4 says the lots were not checked, and
  the clean line is printed only when the check ran, found no damage and no
  unexplained lot, and the span has no break.
- **The closing mark's age.** §4 says a close from an earlier session is
  that many sessions old whenever it is not zero; past
  `feed_down_after_sessions` the stronger line stays.
- **§1 has no live-book gate** for the realized cost: a lot unpriced now does
  not hide a figure that reads no price today. A lot a *mark* could not price
  still reads "not measured".
- **#555 was already fixed** (CU-5): the carry total's date is the start of
  its first integrated week. 9d.4 left it alone.
- `history_cli status` lists the re-pricings too.

### Signatures

```python
# analysis/history_health.py (pure)
class HistoryCondition(StrEnum): ...  # the seven above, words in vocabulary.py


@dataclass(frozen=True)
class HistoryFinding:
    condition: HistoryCondition
    detail: str
    file: str | None


@dataclass(frozen=True)
class HistoryHealth:
    findings: tuple[HistoryFinding, ...]

    @property
    def degraded(self) -> bool: ...


def assess_history(
    loaded: HistoryLoad,  # history_store.HistoryStore.inspect()
    *,
    positions: Sequence[LegRecord],
    recorded: HistoryRecords | None,  # newest snapshot's history_records
    today: date,
    mark_late_after_days: int,
) -> HistoryHealth: ...


# analysis/queue_sources.py
def history_items(health: HistoryHealth) -> list[ActionItem]: ...


# analysis/runs.py: Run gains `unrecorded_weeks: int`


# analysis/realized_carry.py
@dataclass(frozen=True)
class Break:
    kind: BreakKind
    text: str


@dataclass(frozen=True)
class Repricing:
    position_id: str
    lot: str
    was: str
    now: str
    earlier_mark: date
    mark: date


@dataclass(frozen=True)
class ProgramCost:
    status: CostStatus  # NOT_STARTED, ONE_MARK, MEASURED, LEAVES_OUT_LOTS
    carry: RealizedCarry | None
    repricings: tuple[Repricing, ...]
    basis_since: date | None
    start_mark: BookMark | None
    end_mark: BookMark | None


def cost_since_inception(history: PositionHistory) -> ProgramCost: ...


# reporting/program_cost.py
@dataclass(frozen=True)
class CostLines:
    figure: str
    net_figure: str | None
    annualised: str | None
    net_annualised: str | None
    note: str
    budget: str | None  # the gauge sentence
    repricings: tuple[str, ...]
    measured: bool


def cost_lines(cost: ProgramCost, *, budget_pct: float | None) -> CostLines: ...
```

### Tests

- **9d.3:** one test per condition and per level; the mark-late limit at
  exactly the limit and one day over; a pin test that `/health` carries the
  check; no opening mark from the weekly job; a bridged run and its words;
  a wrong-typed snapshot skipped and named; the backup check's exit code;
  #534 writing nothing for no rows.
- **9d.4:** on invented histories:
  - the period sum equals the end-to-end figure;
  - a flip-and-back re-pricing is named;
  - a source change on a lot opened mid-span is named (#566);
  - a basis change restarts the span;
  - the `/monitor` headline and §4 read the same `CostLines` (an agreement
    test at one instant, the first there has been);
  - the measured headline value is asserted;
  - §4's clean line;
  - the gauge before and after a year.

  Then `false-green-auditor` and `agreement-auditor` run over §4 and the
  headline.

### Step order

- **9d.3:** the rule and the IPS key; `HistoryStore.inspect` and duplicate
  detection; `assess_history`; the snapshot key and its conversion;
  `/health`; the queue source; the opening-mark guard and the empty-book
  mark; the loader, `runs` and the digest's words for a missing week; the
  backup check; #534; RUNBOOK §12, CHANGELOG, a field test in the PR body.
- **9d.4:** `cost_since_inception`; `cost_lines`; the headline and §4
  rewired; §4's additions; the gauge; delete `calculate_hedge_success_pct`;
  `docs/part-x-coverage.md`, CHANGELOG, the two auditors.

---

## Batch 9e — the decisions

**Status: done — released as 5.0.0 (tag `v5.0.0`, release PR #679, 2026-12-10).** The PRs: 9e.3 #626, 9e.4 #627, 9e.5 #632, close-out PR 1 #639, PR 2 (9e.6) #641, PR 3 #642, PR 4 #643, PR 5 #659, and the release #679. B10 itself was not met when it shipped, and the operator released with it unmet: #661-#678 stay open against #558. The target is #558: the quarterly operator design's
cold-read bar (B10). A reader with no context answers the eight questions
without guessing. Steps: 9e.1 orient, 9e.2 this note, 9e.3–9e.6 the PRs, 9e.7
the cold re-read on four states (feed healthy, feed down, override, after a
time roll), 9e.8 the release.

What the orient found, so it is not re-derived:

- A breach was said once per row in an item's title, again in its reasons and
  again in its facts; the carry trim was said twice more.
- Trigger tables graded readings the queue already grades, with their own
  words and colours.
- ON BREACH did not say what the roll waits on.
- Dates and figures go through no single function.
- Two carry percentages stand beside one budget on different denominators, and
  a book that earns theta reads FAIL (#588, #607).

### Decided

1. **A breach is said once, and only the queue says how urgent it is**
   (#583, #593). Grades stay where they are made; a table shows the reading,
   its band and the queue item that acts on it. One module words a breach
   (`analysis/breach_text.py`).
2. **A decision is readings and choices** (#593): a title, one sentence, a
   table (reading, now, policy, needs), each choice with what it costs, and
   what happens if none is taken. A page's answer counts the items; the digest
   subject names the top one.
3. **ON BREACH reads ROLL IF ADDING** (#592) and names the reading, the
   threshold and the decision it waits on.
4. **Dates read "6 Dec 2026" everywhere**, through one module of reader
   formatters, with a unit and a basis on every figure (#594, #584). A test
   keeps new sites from going round it.
5. **The carry budget is written against net carry**, short legs included. A
   net theta gain spends nothing. One denominator: |underlying| × spot. Zero
   notional is not measured (#588, #607).
6. **`triggers.theta_cost_*` are retired**: annual theta is checked once,
   against the carry budget.

### The PRs

- **9e.3** — decisions 1–3. Words only: no verdict, grade or figure moves.
  `ActionItem` kept its `what`/`why`/`how` names and gained `readings`,
  `choices` and `default`.
- **9e.4** — decision 4, with #533 and #609. **Built.** `formatters/values.py`
  is the one module; `app/format.py` and the local duplicates are gone; the
  digest's figure sections state their price day; `tests/test_reader_formats.py`
  pins the rule (rules A and B strict, C a ratchet). Words and formats only: no
  verdict, grade or figure moves. One decision the plan left open: a date with
  no value reads "—" (`format_date(None)`), the program's word for nothing to
  show.
  Left on purpose, not missed: the console-only reports with no product caller
  (`analysis/summary.py`, `OptionPortfolio.summary`, the `evaluate_hedge_triggers`
  printers, `reporting/audit.py`) and the engine's own warning text; Plotly's
  tick and hover formats (d3 strings, no per-point formatter). **The format
  pass (decision 11, PR 3) reversed two of the original exceptions:** the
  percent helpers in `analysis/convexity_band.py`, `carry.py` and
  `drawdown.py` now call `format_pct` (keeping their #493 precision), and the
  "N lots not priced" header goes through `lots_not_priced`.
- **9e.5** — readings that disagree: #588, #607, #589, #590, #591, #578, #581,
  #582. It also takes what 9e.3 left because a verdict would move:
  - the rally review recheck rolls strikes up above the convexity ceiling as
    well as below the floor (`roll_status._convexity_recheck`); the handbook's
    condition reads as below the floor;
  - a leg's `RollVerdict` still takes the book's convexity trigger, so the
    weekly snapshot's worst verdict can read ROLL on a shortfall alone;
  - for the same reason Roll status counts a short put among the legs asking
    when only the book's shortfall graded it, where the plan and the queue ask
    nothing of it.
  **9e.5 built** (#588, #607, #589, #590, #591, #578, #581, #582), one commit
  each. Decisions made on the way, so they are not re-litigated:
  - Carry (decision 5): the budget is graded on net theta; a gain spends
    nothing; zero notional is not measured; the theta row and the realized
    gauge are both a share of notional a year, the gauge's rate taken on each
    period's own starting notional. The digest says the long/short split;
    `/monitor`'s cost panel does not.
  - #582: the tolerance is a share of the book's actual value, as the
    net-loss row reads it, so sizing's offset is `book * (beta * crash -
    tolerance)`. The handbook's beta page is silent on the tolerance.
  - #578: `ProgramState.load` states follow the program's day (a rebuild with
    no feed read); a state built directly keeps the date it was given. The
    digest's `--as-of` still reads the book on the process's own day
    (agreement-auditor's row 8): left, not decided.
  - #581: the live reading is counted at the reader's day only.
  - Not taken from the list above: the rally recheck direction, the leg
    verdict's convexity trigger and the short-put row count, because each
    moves a verdict.
- **9e.6** — **built (PR 2).** Policy without code defaults (#587, with
  `upgrade_to_5` and #543). Breaking: eleven `ips.yaml` keys are required,
  `triggers.theta_cost_*` are removed and `HedgeTriggerThresholds` has no
  defaults. The four verdict moves went in with it (see decision 10). The
  digest's hedge-efficiency line, which PR 1 noted as absent, is not built
  here: it adds a surface decision 10 does not name, and is filed instead.
- **9e.7** — the cold re-read, run on `main` at 9e.5: **B10 not met**; the
  fixes are in "Cold read (9e.7, 2026-12-09)", and what follows is decided in
  "Batch 9e — B10 Close out Decisions". **9e.8** — release 5.0.0, done: #679, tagged `v5.0.0`.

The two questions left open under #558 are decided there: the harness
supplies the dividend-yield figure, and the partner test is retired from B10.

---

## Batch 9e — B10 Close out Decisions

**Status: done — decided, PRs 1-5 merged (#639, #641, #642, #643, #659), and released as 5.0.0 (#679). The re-read after PR 5 (2026-12-10) did not meet B10, and the operator released 5.0.0 with it unmet (see "Cold read (B10 close-out re-read, 2026-12-10)").** It covers everything left before 9e.8,
done now:

- the B10 fixes;
- 9e.6;
- the verdict moves 9e.5 left;
- a format pass;
- the vocabulary registry.

Nothing waits for the live roll, and nothing is deferred past 5.0.0.

**B10, as amended (2026-12-09):** every checklist step is ANSWERED on all four
dumps (feed healthy, feed down, override, after a time roll), and no two
surfaces contradict each other.

- The partner test is no longer part of B10. This was the operator's
  decision: nothing now tests a real first-time reader, and the plan says so.
- The eight questions help diagnose, but they are not the bar.

The 9e.7 read failed 8 of 32 step readings (4 stuck, 4 guessed) and found
contradictions in every state.

### Why B10 is not met

| Cause | What it failed | Kind |
| --- | --- | --- |
| A. The yield check needs a figure from outside the program | step 7, all four states | the bar |
| B. A grouped breach says one run for rows whose runs differ | step 4 (feed down, after a roll); a contradiction | words |
| C. "At the next roll" names no roll and no date, and the harness typed an unrelated act-by date | a contradiction in three states | words, harness |
| D. `/health` stamps come from the wall clock, while the pages read `clock.py` | step 1 (feed healthy); a contradiction in every state | the clock rule |
| E. A choice's figure is not labelled as its cost | step 6 (override) | words |
| F. Sentences that are true but read as contradictions (decision 7) | one contradiction each | words |
| G. Words on the checklist's path have no gloss | no failed step; the reader hesitated | glossary |

### Decisions

1. **The bar.** B10 is the cold reader alone, as amended above.
   - Not chosen: *keep the partner test as a release gate* (the code is not
     blocked, but the tag would wait on a person); *release without it and
     leave it open* (the bar stays half met, with no end date).

2. **The yield check (A).** The harness gives the reader an invented
   published yield, as a partner would look it up. The reader is then graded
   on what the program owns: finding the figure shown, comparing the two, and
   what Confirm records.
   - Not chosen: *count the step answered once the reader can say where to
     look* (grades a step the reader did not finish); *move the check to the
     operator* (the review loses its only check of the one typed pricing
     input); *show the published figure* (a new source with no API, and the
     feed rule keeps the yield typed).

3. **Four PRs, in order**, then the re-read and the release. Each has its own
   gate and auditors:
   1. **B10 fixes** (decisions 4–9): words and harness only, so no verdict
      moves.
   2. **9e.6 and the verdict moves** (decision 10): breaking.
   3. **The format pass** (decision 11).
   4. **The vocabulary registry** (decision 12).

   The breaking change goes second, so the format and vocabulary passes run
   over the final code.
   - Not chosen: *two PRs* (the words PR would be too large to review);
     *one PR* (a verdict move would hide among word changes).

4. **The run (B).** When the rows' runs agree, the item says "both readings
   have stood since <date>". When they differ, it names its oldest row ("the
   oldest, <metric>, has stood since <date>"), and each row keeps its own.
   Keys and runs are unchanged.
   - Not chosen: *drop the item's line when the rows differ* (the queue
     ranks by the item's age); *always give a run per row* (repeats a run
     9e.3 says once).

5. **The decision's date (C).** "At the next roll" names the roll: the leg
   class and its roll-by date, from one function that both the headline's
   next roll date and the queue read. The act-by help gives that date, and the
   harness types it.
   - Not chosen: *prefill the act-by box* (a value the operator did not type
     would be recorded as theirs); *give the item its own due date* (changes
     what a decision is due by).

6. **The clock (D).** Every stamp a reader sees on `/health` or a page comes
   from `clock.program_now()`: the cache manifest's write time, its age, and
   the saved book's export stamp. In production that is the same instant, and
   the harness's one pin then covers them. Pure TTL and file-age arithmetic
   that never prints stays, each with a one-line reason.
   - Not chosen: *patch more `datetime` names in the harness* (the rule
     stays broken in product modules).

7. **The contradictions in F, worded away. A choice's cost (E).**
   - FAIL's gloss: "outside policy; once accepted, listed quietly".
   - The realized cost names its basis: value lost between weekly marks, with
     any trades. The empty Book changes panel says weekly marks are not
     listed there.
   - After Confirm: "Override cleared: the book is priced on the feed again."
   - `/health` emits counts and no sentence, so its old-quote count has no
     text to reword. The contradiction is the per-leg flag "quote past the
     feed-down limit", which fires on a lot priced from the newest close,
     while the count excludes it. The leg reads its age instead, and RUNBOOK
     §12 says what the count counts.
   - A trigger item's How reads "If you rebalance, …" under Worth a look
     (9c.4's level, unchanged).
   - The header drops the quality word (CACHED, LIVE) for the origin and the
     age, as 9e.2 decided. The quality words stay on `/health`.
   - A choice leads with what it costs now, then what it does.

8. **Glossary (G).** The words on the checklist's path get a gloss where they
   are shown: Keep, Leave it, not renewed, Revisit if, Decide later, marks,
   before monetization, and not graded yet. PRICING FEED DOWN joins the word
   key.

9. **"ATTRACTIVE" beside a multiple above its band.** `false-green-auditor`
   runs in PR 1. It is fixed there if the word is false; if not, the result
   is recorded.

10. **9e.6 and the verdict moves (PR 2, breaking).**
    - **9e.6:** #587 (the twelve keys lose their code defaults);
      `triggers.theta_cost_*` are retired and `HedgeTriggerThresholds`' defaults
      removed; and #543. `upgrade_to_5` converts a 4.x `ips.yaml` once
      (RUNBOOK §9), and is deleted once the host is converted. `upgrade_to_4`
      goes with it.
    - **The roll check:** "after the roll" is read on the harness's invented
      time roll. `history-auditor` runs on the harness's copy, not on the live
      history.
    - **The verdict moves:**
      - the rally review recheck rolls strikes up only below the convexity
        floor;
      - a leg's verdict no longer takes the book's convexity trigger, so a
        shortfall alone reads HOLD;
      - Roll status no longer counts a short put that only the shortfall
        graded;
      - the digest prints the worst leg's plan action, not "Worst roll verdict:
        ROLL" (vocabulary collision C1).
    - `verdict-diff-reporter` lists each move on an invented book holding each
      case.
    - Not chosen: *wait for the live roll.* This was the operator's decision.

11. **The format pass (PR 3).**
    - Percentage-point moves go through `format_pp`. The digest's "What
      changed" prints them as "%" today.
    - Instants print in `program.timezone`. Callers of `describe_stamp` pass
      the IPS zone, and `program_report`'s fixed New York zone goes.
    - **"days" stays calendar days by convention** (9e.2 decision 4). Every
      surface's legend says so once. Not chosen: *"calendar days" at every
      site* (thirteen sites, repeating the legend).
    - **The second percent formatters** (`convexity_band`, `carry` and
      `drawdown` display helpers) call `format_pct` for the sign and basis,
      keeping their #493 precision. This reverses 9e.4's "left on purpose", so
      that one function writes "%". Not chosen: *keep them as named
      exceptions* (two routes to "%" remain).
    - The remaining reader-facing bypasses go through `formatters/values.py`,
      with units on the five unitless sites. `/health`'s JSON keeps machine
      values, which is sanctioned.
    - `tests/test_reader_formats.py` gains a strict rule: no inline "%" or
      "days" literal beside a number outside the formatters. It starts at
      zero.
    - `format-auditor` runs before and after.

12. **The vocabulary registry (PR 4).**
    - Every status word prints through `say()`. The typed copies go: the
      queue's breach words, the "Decision needed" prefix, the origin panel's
      words, the header's quality word, and the efficiency verdict.
    - `ACT_OVERDUE` is rendered where an act-by date has passed.
      `UNGRADED` gets a word. Not chosen: *delete `ACT_OVERDUE`* (the registry
      would then not name a state the queue has).
    - **Collisions fixed:** LOST gets a second word for trades with no mark;
      ACTING and AMENDING get distinct words; `/health`'s UNAVAILABLE chain
      uses the feed alarm's word; "cached readings" in the decision matrix
      reads "old readings".
    - **Accepted, with the reason recorded:** "live book", Yes / Not yet,
      "Action", and "checked". Context tells each pair apart, and renaming
      them moves no reading. Not chosen: *fix all eleven collisions* (churns
      words a reader did not stop on).
    - **Synonyms: one word each.** "not measured" for a lot or a history
      nothing measures; "N sessions old" for a price's age; "not fully
      checked" for a missing reading; "outside policy" as FAIL's gloss,
      everywhere; FAIL for "over budget". The digest subject stays upper case,
      as an email subject. The two spread thresholds keep two glossed words.
    - The digest glossary gains the verdict and market words it prints.
      `/health`'s status words are glossed in RUNBOOK §12, its reader.
    - `vocabulary-auditor` runs before and after.
    - **As built (PR 4).** The registry's words are the only copies, and
      `tests/test_typed_words.py` fails a new one (its table of exceptions says
      why each stays). Where the plan said "a second word" the words are `NO
      MARK` (trades recorded, no weekly mark; `HistoryCondition.NO_MARK`),
      "act, as you decided" and "amend, as you decided", and "no limit set" for
      `UNGRADED` ("graded" is a word `test_level_registry` forbids a reader
      surface). `ACT_OVERDUE` prints as "past your act-by date" in the queue's
      decision note and the review form's line. The digest glossary is
      generated from the words that digest printed (`vocabulary.words_in`).
      `/health`'s `feed.chain` and `feed.rate` say `PRICING FEED DOWN` where
      nothing is cached. Deferred from #639 and done here: "Costs" (now
      "Trading cost now"), the two stale-quote phrasings, "Not graded yet",
      "weekly mark" glossed, "oldest series" in words. Accepted collisions and
      the ones the auditor found beyond decision 12's list are in
      `docs/part-x-coverage.md`, "The vocabulary registry". Not built: the
      digest's hedge-efficiency line (#640), which decision 12 does not name.

13. **The re-read, then the release.** The 9e.7 method runs on all four
    states, against the amended B10. If it is met, 9e.8 tags 5.0.0. If not,
    the fixes are listed and the release waits (superseded for 5.0.0: the operator released with B10 unmet).

### Checks per PR

- **All four PRs:** the gate, `dash-smoke-runner`, a CHANGELOG entry, and a
  field test in the PR body.
- **PR 1:** `false-green-auditor`, `vocabulary-auditor` on the changed words,
  `agreement-auditor` on the roll date's source, and `verdict-diff-reporter`
  showing nothing moved.
- **PR 2:** `consumer-tracer` before each removal; `boot-wiring-checker`;
  `policy-leak-checker`; `verdict-diff-reporter`; `golden-diff-reporter`;
  `ips_config --check` on both shipped files; `history-auditor` on the
  harness's rolled copy; `runbook-auditor` on §9.
- **PR 3:** `format-auditor` and `golden-diff-reporter`.
- **PR 4:** `vocabulary-auditor`.

---

## Batch 12 — the reading decisions

**Status: decided (D1, 2026-12-19), awaiting approval. Nothing is built.**
The sources are the pack's "The spec from the review" (the eight style rules,
`/monitor`'s five zones, the digest's four zones and `/design`'s order) and
the 12.0 orient. Every example below is an invented book.

What the orient found, so it is not re-derived:

- **The prose baseline.** Sentences over 30 words: `/monitor` 30, `/design`
  23, the digest 18. Repeated sentences: 29, 19 and 19.
- **Tier-1 is not the five headline numbers.** Tier-1 is Part X #1-5
  (`docs/part-x-coverage.md`'s Tier column). The five numbers are hedge gain,
  offset ratio, annual carry in dollars, realized cost and the next roll.
- **Tier-2 is not on `/monitor`.** It is `/design`'s Market environment
  panel, and the digest's §3 and "What changed".
- **The weekly snapshot stores carry and convexity as values.** It stores
  vega sufficiency and the net loss as pass or fail only, and stores no
  efficiency and no forward vol.
- **The VIX label cut is already policy.** The orient says the 25/75 cut is
  hardcoded. On `main` it has been `market_environment.vix_label_low_pct`
  and `_high_pct` since #553 (`market_environment.py:298`). That changes
  decision 4.
- **`health.compute_vol_regime` has no caller.** The true trailing rank is
  shown nowhere.

### The PRs

The PRs are the review 5 pack's; this section decides what they build.

| PR | Decisions | Issues | Moves a verdict |
| --- | --- | --- | --- |
| 12a.1 the standard | 1, 2 | #658, #664, #665, #670, #673 | no |
| 12a.2 formats and deletions | none here (9e decision 11's rules) | #628, #630, #631, #660 (format half), #629, #448 | no |
| 12r.1 verdict moves | 4, 9 | #633, #634, #635, #429, #660 (policy half) | **yes** (decision 9) |
| 12r.2 readings that mean one thing | 3 | #656, #657, #661, #662, #663, #666, #667, #668, #669, #671, #672, #674, #675, #677, #678 | no |
| 12b.1 `/monitor` re-layout | 5, 7 | #549, #476 (item 1) | no |
| 12b.2 digest and full report | 6 | #640, #637 | no |
| 12c.3 composer UI and `/design` order | 8 | D2 may revise it | recorded here, built there |

They land in that order. The registry exists before anyone writes a
template. The words and the readings are settled before the zones place
them. 12b.1 and 12b.2 build the Tier-1 and Tier-2 reading functions they
share (decision 5). 5.1.0 shipped (#683) before this batch, so the pack's
"5.1.0" release step after 12b is 5.2.0, and 12c.4's is 5.3.0.

### Decisions

#### 1. The standard (12a.1)

**`docs/style-guide.md` holds the eight rules**, as the spec states them.
Under each rule it gives what the rule means here, one invented before and
after, and how the rule is checked: a test, or `prose-auditor` only. It
also holds two tables: the rounding contexts and the slot kinds below.
`prose-auditor` grades against this file once it exists; its definition
already says so.

**Which rules are tests:**

| Rule | Checked by | How |
| --- | --- | --- |
| 1. Verdict first | test, registry | A template with a verdict slot (a status word with a level) puts the slot in its first three words. |
| 2. One idea, under 20 words | test, registry and render | A registered template's longest rendering is 30 words or fewer. Over 20 is `prose-auditor`'s WARN. A render ratchet over the four cold-read states keeps each surface's count over 30 at or below the baseline above. 12b.1 takes `/monitor` to zero, 12b.2 the digest and 12c `/design`. |
| 3. Say it once | test, render | REPEATED: a sentence of six words or more printed twice on one surface fails, over the four cold-read states. A table of allowed repeats says why each stays, as `test_typed_words.py` does. It starts as a ratchet at the baseline, and each 12b PR takes its surface to zero. |
| 4. Round to the decision | registry | The rounding is the formatter's, chosen by the slot's kind and its context (card or detail). No call site picks places. |
| 5. Tables for parallel facts | `prose-auditor` only | Judgement. |
| 6. Name by meaning | test | `test_typed_words.py` grows a scan: no `.value` of an enum printed on a render path. `legend.py:22` and `queue_block.py:236`, `:367` are its first fixes. Structure tags are printed through the structure's class name. |
| 7. Active, present, no double negatives | `prose-auditor` only | A regex count is not reliable (the orient's 162). |
| 8. Let silence speak | test, render | On the healthy state, an empty queue is one line, on `/monitor` and in the digest. Every other panel is `prose-auditor`'s. |

**A ruling on rule 7, so the auditor stops raising it.** A status word that
names an absence (GAP, LOSS UNCHECKED, INCOMPLETE, not measured) is not a
negative. "One that cannot be measured does not fire" is a double negative;
it reads "An unmeasured trigger stays silent".

**`say()` grows into a sentence registry**, in `analysis/vocabulary.py`
(or a sibling, `analysis/sentences.py`, if pylint's line limit says so):

```python
class Slot(StrEnum):  # what a slot holds, so what formats it
    WORD = "word"  # a status member: say()
    MONEY = "money"  # format_money
    PCT = "pct"  # format_pct (of= is part of the template)
    PP = "pp"  # format_pp
    MULTIPLE = "multiple"  # format_multiple
    DATE = "date"  # format_date
    SPAN = "span"  # format_days or "about N months"
    COUNT = "count"  # format_count (noun in the template)
    PHRASE = "phrase"  # a noun phrase built elsewhere; max words declared


class Context(StrEnum):
    CARD = "card"  # a card, a summary line, a one-line item
    DETAIL = "detail"  # a table cell, a disclosure body, the full report


@dataclass(frozen=True)
class Sentence:
    key: str
    text: str  # "{verdict}: carry is {carry} of notional."
    slots: Mapping[str, Slot]
    phrase_words: Mapping[str, int] = field(default_factory=dict)


SENTENCES: Final[dict[str, Sentence]]


def sentence(key: str, /, *, context: Context, **values: object) -> str: ...
def longest_rendering(entry: Sentence) -> int: ...  # in words
```

`sentence()` checks each value against its slot's kind and formats it. A
WORD slot takes a member, never a string. A missing or extra slot raises.
`longest_rendering` counts each slot at its longest: a WORD at its enum's
longest word, a DATE at three, a PHRASE at its declared maximum. So the
tests above lint every template without rendering a page.

**Rounding by context.**

| Kind | Card | Detail |
| --- | --- | --- |
| MONEY | compact (`$1.2M`) | full dollars |
| PCT | whole percent, except next to a band edge (below) | the #493 precision |
| SPAN | "about 9 months" from 60 days up, else days | days |
| COUNT, DATE | the same in both | the same in both |

A card's percentage is never rounded across the band edge it is graded
against: a FAIL at the floor shows the places that put it below (#436). The
edge rule is `format_pct_band`'s `edge_places`, reused.

**Migration is per template.** 12a.1 builds the registry, the tests and the
guide, and registers nothing outside them. Each later PR registers the
sentences it writes. The render ratchets cover what is not registered yet.

- Not chosen: *a length test over every f-string in the package* (it cannot
  see a slot's length, so it would pass "{reason}" whatever the reason says).
  *Registering every sentence in 12a.1* (one PR touches every surface before
  the zones decide which sentences survive).

#### 2. One glossary (12a.1)

**One table.** `TERMS` is the only glossary. `_TERMS`' two entries ("weekly
mark", "(Nth week)") become `Term`s and `_TERM_PATTERNS` goes. `word_key()`
reads its jargon rows from `TERMS`, so the word key and the digest footer
cannot gloss one word two ways.

**Narrow patterns.** Each `Term` gets a must-match and a must-not-match
example, in a test table.

- "Days and sessions" leaves `TERMS` for the legend. The legend says once
  what a day and a session are (9e decision 11), so the gloss no longer
  matches every "day".
- "Delta" does not match "delta-ratio", "Net delta" or "Delta drift".
- "Mid" does not match "mid-way".

**Synonyms: one word each (#658).**

| Said today | One word |
| --- | --- |
| "outside policy", "outside its band" | **outside policy** (FAIL's gloss, 9e decision 12) |
| "Due by <date>", "roll by <date>", "by <date>" | **by <date>**, in the item's date slot |
| "covering count", "covers the offset", "the count that covers the crash offset" | **covering count**, glossed |
| "weekly email", "weekly digest" | **weekly digest**: the name on the email and in the docs |
| an unmeasured hedge-cost verdict as "not measured" or "—" | **not measured**; "—" stays "nothing to show" |
| "may be longer than shown", "where the count may be short" | **may be longer than shown** |
| "Nothing needs you" in four spellings | `say(Level.NOTHING)` only. The b10-4 "Yes:" / "Nothing to do" answers read as the queue's own words |

**Collisions: one meaning each (#658).**

- **"due now".** A leg at ROLL NOW says "roll now". A Do-this decision with
  no date says "decide now" (decision 3, #677). A review never recorded says
  "no review recorded yet". The review form chooses its sentence from the
  item's state, never by searching the rendered string for "due now".
- **"as held".** It keeps the rolled structure's meaning. The composer's
  column reads "Current book".
- **Fetched and CACHED (#664).** The pages say a reading's origin
  (Fetched, Last good) and nothing else. The quality words (CACHED, LIVE,
  STALE) are `/health`'s alone. They leave the pages' word key and are
  glossed in RUNBOOK §12, beside `origin`, as different conditions: where
  the price came from, and how old the cache file is.
- **FAIR and PASS/FAIL.** The Tier-2 slot reads "Price of protection now:
  FAIR". FAIR's gloss says the reading is neither cheap nor expensive
  against the skew window. The carry budget keeps PASS/FAIL for what the
  book costs to hold.

**Orphans.** Each word #658 lists gets a registry entry with a gloss, or is
reworded away. Nothing printed is left without a source.

**#673.**

- Runway runs to **the nearest long put**, which is what the code measures
  (`calculate_convexity_cliff`, `queue_sources.py` "the nearest long put").
  The `Runway` gloss loses "longest".
- The delta trigger is **"Net delta vs target"** everywhere. The Delta drift
  note (`delta_drift.py:88`) cites it by that name; the IPS keys keep
  `delta_ratio_deviation_*`.

**#670.** Its words go into the same table: one `Term` each, or reworded
away.

**#665, the accepted-until date.** An acceptance lapses on `review_by`: the
review's due date plus `review.grace_days` (`quarterly_review.py:47`). That
is the one date, and it has one phrase everywhere: "accepted until
<date>". The checklist, the word key and the form all say it. The review's
own due date stays a separate fact: "review due <date>". The checklist
stops calling the lapse date "the last day the review can be on time".

**As built (12a.1).** Decisions 1 and 2 are built. Where building them
differed from the text above, so it is not re-litigated:

- **"Days and sessions" stays in `TERMS`, narrowed, rather than moving to the
  legend.** The legend is the three levels, and two tests pin the "a day is a
  calendar day" sentence in the glossary the page key and the footer share.
  Its pattern now matches a count ("3 sessions", "42 days"), not any "day".
- **LIVE, CACHED, STALE and STATIC stay glossed where they print.** The
  digest's market-readings line prints them, so they cannot leave the key.
  Each gloss now says it grades a *market reading*, a priced chain and rate
  have an origin (Fetched, Last good), and RUNBOOK section 12 says the two can
  differ for one price. This resolves #664 by stating the difference, which
  its fix allows ("a stated difference where the two are shown together").
- **The next roll due today reads "now"**, not "roll now": `NextRoll.due_now`
  also covers an expired lot to settle.
- **An acceptance is "accepted until <date>"**, the day the next review is
  overdue; the choice reads "Accept until the next review is overdue".
- **REPEATED is a ratchet with equality and no table of allowed repeats**
  (`tests/test_prose_standard.py`). A fall fails until the baseline is
  lowered. An allowed-repeats table waits for the first repeat worth
  allowing.
- **Seven sentences are registered** (the item date slot, the review's
  title and its accepted-until date); the rest wait for the PR that writes
  them. `queue_items` cannot import the registry, since `vocabulary` imports
  it, so its answer line uses `Level.NOTHING.value`.
- **The prose baselines the ratchet holds** are in the test. At 12a.1 a state
  repeats 3 to 12 sentences on `/monitor`, 30 to 44 on `/design`, and 6 to 9
  in the digest.

#### 3. The meanings (12r.2)

One decision each. All are words, except #674's preview and #668's total,
which are new figures from existing functions. None moves a verdict.

- **#661, the delta-ratio target: both, with the deviation on net.** The
  trigger measures **net** delta as a share of the equity's delta
  (`health.delta_deviation_from_target`); that does not change. A reader
  thinks of the hedge, though, so each surface says both ways round, once,
  in one registered sentence: "The book keeps <net> of the equity's delta
  (the hedge offsets <gross>); the target keeps <target>, so the deviation
  is <pp> from target." The word key's gloss for the target is: "the share
  of the equity's delta the book keeps after the hedge; the hedge offsets
  the rest". The sentence is the same in the word key, the trigger row, the
  queue item and the digest; a test pins that all four read one function.
  (Decided by the operator, 2026-12-21.)
  - Not chosen: *net only* (the first recommendation: one number, but a
    reader who thinks in hedge terms reads it backwards); *gross* (moves the
    trigger's reading, so a verdict, and changes the IPS key's meaning).
- **#671, past the outer line.** A rebalance trigger's outer line asks for
  a review. It is not a policy limit and it sets no urgency: only the
  queue's level does (9e decision 1). `TriggerStatus.ACTION`'s gloss and the
  panel both say so: "past its outer line: worth reviewing a rebalance; not
  a policy limit".
  - Not chosen: *Do this at the outer line* (moves a level).
- **#677 and #656 (2), "Due now" vs "by <date>".** A decision has two dates.
  It is due now, and its action has a date. A Do-this decision's date slot
  reads "decide now; act by <date>". The act-by date comes from the one
  function the next-roll date reads (9e decision 5). A How line is
  conditional: "If you choose Act, trim at the next roll, by <date>". Under
  AVOID it reads "If you wait for cheaper protection, …". No How line reads
  as an order to act now.
- **#666 and #678, a breach's start.** Every breach row gives its start
  date: "since <date>, <Nth> week". Today only the item's oldest row does.
  A run counts weekly digests, not the position history (`analysis/runs.py`).
  When the start is the oldest digest on record, it reads "since <date>,
  the first weekly digest on record". It may have begun earlier, and the
  existing "may be longer than shown" note says so.
- **#663, the feed-down limit.** The pages state it from the IPS. The
  Market data answer always says "Prices count as old after <n> sessions".
  The alarm banner, when it fires, says "No new close for <n> sessions; the
  policy allows <limit>. Run the refresh and restart the app (RUNBOOK §9)."
  The limit is `pricing_feed.feed_down_after_sessions`, an existing key.
- **#675, what `/health` grades.** `/health` grades files and freshness,
  not prices: it is the dead-man's switch's reader. Prices are the ledger's
  alarm. Each top-level `/health` object carries a one-line `grades`
  string, from one table. The cache manifest says "written after the app
  started; restart to price on it" when that is true. The history object
  says it checks the records, not the prices a mark used. The `grades` key
  is additive; `consumer-tracer` confirms nothing parses `/health` beyond
  `ok` and the status code before it lands.
  - Not chosen: *grade the prices on `/health`* (a second alarm beside the
    ledger's one).
- **#674, the repricing before Confirm.** When a review clears an override,
  the review step shows each breached row with and without it, before
  Confirm: "Clearing the override reprices the book: carry <a> → <b>,
  convexity <c> → <d>". The "without" figures come from the one grader
  (`compliance_sections_at_ips_anchor`) on a shadow state priced without
  the override. If nothing prices the book without it, the step says
  Confirm leaves the book unpriced.
- **#669, a reading's stamp.** A market reading is stamped by the close it
  is: "<date> close", never "<date>, 00:00". The fetch instant stays on
  `/health`.
- **#672, realized carry equal to model theta.** When both marks of a period
  were priced on the same close (`BookMark.priced_session`), only time moved
  between them. Realized carry then equals model theta by construction, and
  digest §4 says so beside the two figures: "Equal by construction: both
  marks are priced on the <date> close."
- **#668, a trade's cash.** A close or a roll's linked fills are totalled
  with their kind: "The roll on <date> cost <$> net (paid <$>, received <$>,
  fees <$>)", or "brought in <$> net". One function in
  `analysis/book_changes.py` does it, read by `/monitor`'s zone 4 cost
  block, `/design`'s Book changes panel and the digest's "What changed". An
  uncaptured fee makes the total unmeasured, never zero.
- **#662, what Act touches.** Act names the lots and the contract counts
  from the roll plan's own figures (`roll_planner.build_roll_plan`), never
  a second sizing. It says the trim reaches the lot the plan resizes, not
  every option lot. On the other rows it says "This page does not work out
  its effect on convexity, vega or the net loss" until 12c, where Act opens
  a Structure composer draft that does. In the override state the
  restructure choice says "cannot be costed: the candidates are not priced".

#### 4. #429 and the Tier-2 strip (12r.1)

**The strip shows a band read, with its basis:** "VIX <level> · below,
inside or above the IPS band <low>–<high>". It is the reading with a policy
behind it, and it names no cut the IPS does not state. The relative read is
the skew percentile beside it, which states its window. (Decided by the
operator, 2026-12-21: the band read, and the two label keys go in 12e.)

**The LOW / NORMAL / HIGH label goes.** `RegimeLabel` and `classify_vix_regime`'s
cut at `vix_label_low_pct` / `_high_pct` are replaced by a three-way read
against `vol_regime_low` / `_high`. 12r.1 builds that and nothing else:

- The two keys stay required and unread until 12e, which deletes them from
  `IpsMarketEnvironment`, both shipped IPS files and `ips_config --check`,
  and `upgrade_to_6` removes them from a live file (breaking). Until then
  `boot-wiring-checker` reports them ORPHAN, and 12r.1's PR says so.
- The reading is band position, never a percentile; the digest, snapshot and
  report print the three words, and a test pins that no surface calls a band
  position a percentile.
- **The label has three readers, so this moves verdicts, not only words**
  (found while building 12a.1; the first draft said one). `RegimeLabel` is
  read by: `market_environment._hedge_cost_verdict` (CHEAP needs the VIX in
  the lowest quarter of the band and EXPENSIVE the highest, with the skew
  label and the term shape); `monetization`'s vol-spike note (the label is
  HIGH); and the report, which prints it and stores it in the snapshot as
  `regime_label`. "Below the band" and "above the band" are higher bars than
  the quarters, so the protection verdict reads FAIR more often, and the
  spike note fires less. The skew label is a separate cut on the skew
  percentile (30/70), and stays. 12r.1 lists each case for
  `verdict-diff-reporter` before it builds (decision 9), and a week that
  crosses the change shows one snapshot crossing.

**`health.compute_vol_regime` and `VolRegimeBasis` are deleted.** Nothing
calls them. With one reading left, #429's "two readings, nothing compares
them" closes by having one. The decision is recorded in
`docs/part-x-coverage.md`, as #429's acceptance asks. The deletion also takes
#660's `VOL_REGIME_LOOKBACK_DAYS` item: its only reader goes.

- Not chosen: *keep the IPS label cut* (the first recommendation: no key
  change, but a label whose cut is not in the handbook and two keys that
  exist only to name it); *show the trailing rank too* (a VIX-history read
  and a lookback key: 12e at the earliest, and an ungraded number on a
  policy strip).

#### 5. `/monitor` in five zones (12b.1)

**Every builder, mapped:**

| Today | Builder | Zone |
| --- | --- | --- |
| Action queue | `queue_block` (`app/queue_block.py:403`) | 1: one line per item; today's full card in a disclosure under its line |
| Book-shape notice | `_build_shape_notice_panel` (`monitor.py:1015`) | 2: one footnote under the cards, when the book does not conform |
| Compliance strip | `compliance_strip` (`app/compliance.py:126`) | **deleted** (1 of 2): the cards carry its rows |
| Five numbers | `five_numbers` (`app/standing_block.py:30`) | **deleted** (2 of 2): its figures move to the zone summaries (below) |
| Tier-2 line | new | 2 |
| Scenario explorer: dials, curve, numbers | `_build_scenario_explorer_panel` (`monitor.py:1061`) | 3 |
| Headline scenario sentence | `_headline_sentence` (`monitor.py:665`) | 3, as the dials' reading under the curve |
| Cost panel | `_cost_panel` (`monitor.py:516`) | split: its three sentences go (below); annual carry in dollars goes to zone 4's cost block |
| Roll status, monetization | `_build_decisions_panel` (`monitor.py:1218`) | 4 |
| Position detail | `_build_position_detail_panel` (`monitor.py:1253`) | 4 |
| Cost since inception, a trade's cash (#668) | `reporting/program_cost.cost_lines`, decision 3 | 4: the cost block |
| Market data | `_market_data_section` (`monitor.py:1266`) | 5 |
| Word key | `word_key_block` (`app/legend.py:31`) | 5 |
| Footer | `_page_footer` | unchanged |

**The three buried sentences** are the efficiency sentence
(`_efficiency_sentence`, `monitor.py:383`), the cost panel's carry-vs-budget
line and its "doesn't change with the quantity dial" line. The first two
become the Efficiency and Carry cards. The third becomes the dials' one
footnote in zone 3.

**`reporting/headline_numbers.py` stays the source** of the figures the five
numbers printed. Hedge gain and offset ratio feed zone 3's summary, the
next roll feeds zone 4's, and annual carry and realized cost feed zone 4's
cost block. The deletion is the block, not the module. CLAUDE.md's "five
headline numbers" rule is reworded in 12b.1 to match.

**A queue item's line.** A registered sentence, card context:

```
<VERDICT> · <subject> · <date or cost> · <link>
```

- VERDICT is the level's word (`say(item.level)`).
- The subject is `item.what`, at most 12 words.
- The date slot is "by <date>", "decide now; act by <date>" (decision 3),
  or, with no date, the choice's cost now, compact.
- The link is `link_label(item)`.

Everything said today (why, the readings table, the choices, the run, How,
the price-age mark) sits in the disclosure under the line, unchanged. A
quiet queue is one line: `say(Level.NOTHING)` (rule 8).

**The five Tier-1 cards: one function per reading.** A card is name, value,
verdict and band, and nothing else. The precise term is a hover. The cards,
the compliance rows and the digest all read one call:

```python
# reporting/readings.py (new)
@dataclass(frozen=True)
class Reading:
    name: str
    value: float | None
    verdict: StrEnum | None        # None: not measured
    band: str                      # through formatters/values.py
def tier_one(sections: ComplianceSections, efficiency: HedgeEfficiency) -> tuple[Reading, ...]
def tier_two(environment: MarketEnvironment, policy: IpsMarketEnvironment) -> tuple[Reading, ...]
```

| Card | Source | Shared with |
| --- | --- | --- |
| Carry | cost section, `carry.carry_vs_budget` (`carry.py:109`) | compliance row; the digest |
| Convexity | protection section, `convexity_band.grade_convexity` (the one referee) | compliance row; the digest |
| Vega sufficiency | vega section, `calculate_vega_sufficiency_pct` (`health.py:286`) | compliance row; the digest |
| Efficiency | `hedge_efficiency` (`hedge_efficiency.py:119`) at `ips_anchor_dials` | the digest (#640); not a compliance row and not a queue item |
| Net loss at the IPS crash | loss section, `drawdown.grade_crash_loss` (`drawdown.py:102`) | compliance row; the digest |

The sections come from one `compliance_sections_at_ips_anchor` call, so a
card's verdict is its row's word by construction. A referee test says so on
the four states. A card reads "not measured" with the reason in its hover
when `unpriced_legs` is non-empty, as the rows do.

**The Tier-2 line:** VIX regime (decision 4), skew percentile
(`describe_skew_percentile`, with its window), forward vol (the term shape,
unbanded since N11), protection to buy now (`HedgeCostVerdict`), and the
timing verdict (`DecisionVerdict`). All of it comes from one assessed
environment (decision 7).

**Questions and answers.** Zones 1 and 2 are open; 3, 4 and 5 start closed.

| Zone | Question | Answer |
| --- | --- | --- |
| 1 | Does anything need doing? | the queue's count by level, or `say(Level.NOTHING)` |
| 2 | Where does the program stand? | "<n> of 5 readings inside their bands", naming any outside |
| 3 Crash scenario | What does the hedge do in the IPS crash? | "The hedge gains <$X> at <−25%>, offsetting <x>× of the loss" |
| 4 Positions and rolls | What is held, and what rolls next? | "<n> lots in <m> structures; <next roll>" |
| 5 Data and health | Where do the prices come from, and how old are they? | the inputs and their ages (`heading_answer`) |

Each answer keeps today's price-age mark when prices are old (9c.5).

#### 6. The digest in four zones (12b.2)

| Zone | Holds | From today's |
| --- | --- | --- |
| Header | subject (the queue's headline), as-of, the alarm, the backup warning | unchanged |
| 1. Does anything need doing? | the one-line items of decision 5, plain text; a quiet week is one sentence | `queue_markdown` |
| 2. The program at a glance | the five Tier-1 readings and the Tier-2 line, each with its week-over-week move | `_standing_markdown`, §1-§3, §6 |
| 3. What changed | genuine crossings, material moves zone 2 does not carry, and this week's trades (#668) | "What changed" |
| 4. Footer | as it is | `_footer_facts` |

The rest moves behind one link, "The full report for this week": §1-§7, the
roll table by leg and each item's full card. The target is four phone
screens. A browser test renders the HTML at 390 px wide on the four states
and holds it under four screen heights.

**Week-over-week sources.** The prior snapshot is `diff.prior_as_of`'s. No
snapshot key is added; new keys are 12e.

| Reading | Prior value from | Says |
| --- | --- | --- |
| Carry | `carry_pct_of_notional` | "Carry <x%>, was <y%>" |
| Convexity | `convexity_pct` | "Convexity <x%>, was <y%>" |
| Vega sufficiency | none (the row's pass/fail only) | "<x%>, <word>; no prior reading" |
| Efficiency | none (`payoff_vs_premium` is another quantity) | "no prior reading" |
| Net loss | none (the row's pass/fail only) | "no prior reading" |
| VIX regime | `vix`, `regime_label` | "<LABEL>, was <LABEL>" |
| Skew percentile | `skew_percentile` | "was <nth>" |
| Forward vol | none | "no prior reading" |
| Price of protection now | `hedge_cost_verdict` | "was <word>" |
| Timing verdict | `decision_verdict` | "was <word>" |

"No prior reading" is said once, as a footnote naming the readings it
covers, not on each line (rule 3). A prior verdict word is shown only where
its value is.

**"What changed" drops the STALE → STALE class.** A crossing prints only
when its two printed words differ: `_str_crossing` compares `_said()`
words, not stored values. A test covers every crossing. A material move of
a zone-2 reading is said in zone 2 alone.

**Where the full report is served.** The digest job writes
`exports/reports/weekly/report-<date>.html` beside `digest-<date>.html`,
from the same build as the email. The app serves it read-only at
`/report/weekly/<date>`. The link is built from `BIND_ADDR`, as
`_monitor_url` is. The app never rebuilds a report: it would price on its
own day and could disagree with the email. A missing file reads as a
sentence, not a traceback.

- Not chosen: *an attachment* (opens badly on a phone, and doubles the
  email); *the report inline below a fold* (the email still scrolls past the
  target);
  *a live page* (two answers for one week).

**#640.** Efficiency is zone 2's fourth Tier-1 reading, from
`tier_one`'s one function: "Efficiency <x>×, <word>, band <a>–<b>×; no
prior reading". It is not measured when `unpriced_legs` is non-empty.

**#637.** An unmeasured row is headed "Not measured — <metric>" by
`_action_lead`, for all three producers. That lands in the full report's
§6; the Tier-1 line says "not measured" in its verdict slot.

**As built (12b.2).** The digest is the header, the three zones and the
footer; sections, the roll table by leg and each item's card are the full
report, written by the same job from the same build to
`exports/reports/weekly/report-<date>.html`/`.md` and served read-only at
`/report/weekly/<date>`.

- Zone 2's lines are `reporting/digest_glance.py`, reading `readings.Reading`s
  (`Reading.edge` was added so a prior is shown beside the band it is graded
  against). Zone 3's moves drop any `SnapshotChange` whose `carried_by` names
  a zone-2 reading; its trades are `book_changes.trades_in_period`.
- The old digest golden's "What changed" figures (carry, convexity, VIX
  moves) are now zone 2's "was" figures, rounded by their kind. The VIX prior
  is its regime word, as decision 6 sources it from `regime_label`, so the old
  "18.00 → 22.00" level pair is no longer printed.
- Each zone is built through `_guarded`; a failing zone is a sentence. The
  core build stays unguarded (#364).
- Phone check: the four cold-read states are about two screens above the
  footer and 3.2 to 3.6 with it, at 390 px (`tests/test_app/test_digest_phone.py`
  holds them under four).

#### 7. #549: the per-request memo, in 12b.1

**Recommended: take the memo.** Zone 2's cards, the queue and the compliance
rows must agree. A memo makes that true by construction; a referee test
only proves it for the provider in the test. 12b.1 rewrites `/monitor`'s
composition anyway, and `render()` already memoises the queue and the
numbers with `@cache` closures.

- One `PageReadings` per request, built lazily: the assessed environment,
  the compliance sections at the anchor, the roll records, the trigger set
  and the monetization plan.
- `assemble_queue` takes those inputs rather than building its own. It
  stays the one route to a queue.
- Each part is computed inside the first guard that asks for it, so a
  raise costs the panels that need that part and nothing else (#363).
  `blast-radius-auditor` confirms no panel becomes PAGE-FATAL.
- The dial callbacks keep their own builds: the memo is per page load.
  `/design`'s callbacks are 12c's.
- The digest gets the same by building its zones from the report it already
  builds, not from a second call.
- Not chosen: *a referee test, memo deferred* (three readers of the same
  sections per load from 12b.1 on, agreeing by coincidence).

#### 8. `/design`'s order (built in 12c.3)

1. **Action queue, review form, compliance, market environment.**
2. **The Structure composer** (today's Ladder composer, renamed), with the
   strike-candidates table as its leg browser, and the Roll plan beside it.
   Act opens a composer draft here (decision 3, #662).
3. **Record:** the book, the trade forms, grouping, Book changes, and Market
   data (its override form records an input).
4. **Diagnostics, behind disclosures:** Roll status by tranche, position
   aging, hedge triggers, delta drift, skew beta, the convexity cliff,
   monetization, and the five exploration panels.

The spec does not place the Roll plan, Roll status by tranche, Book changes
or Market data. The placements above are D1's.

#### 9. What moves a verdict, and the IPS

**Only 12r.1 moves verdicts**, and it lists each move before it builds.
`verdict-diff-reporter` runs on invented books holding each case, and on a
copy of the live book in the session only.

- **#633.** A leg in rally REVIEW whose convexity is above the ceiling goes
  from ROLL NOW to CHECKED, and its Do-this roll item goes. The over-hedge
  stays queued, as the compliance breach.
- **#634.** A leg whose only fired trigger is the convexity shortfall goes
  from ROLL to HOLD in Roll status and in the snapshot's worst roll verdict.
  The plan action and the queue item do not change. The convexity column
  and the per-leg roll-up cost leave the Roll status table.
- **#635.** The right count of short puts is settled first. A count can
  then change on a book holding short puts.
- **#660, policy half.** `default=999`, the 15-minute TTL,
  `DEFAULT_MATURITY_BUCKETS` and the 365/12 month can move a reading at
  their edges. Each is fixed without a new required key; any that needs one
  is listed for 12e.
- **#429, the band read.** It moves two verdicts (decision 4): the
  protection verdict (CHEAP, FAIR, EXPENSIVE) and monetization's vol-spike
  note, both of which read the VIX label. 12r.1 lists an invented book for
  each, and the digest's one snapshot crossing, before it builds.

9e decision 10 recorded the first two as built in PR 2 (#641), yet #633 and
#634 are open. The 12.0 triager reads #633 as fixed by #641 and #634 as
partly done. 12r.1 starts by confirming each against `main`, and moves
only what is left.

**Everything else moves no verdict.** 12a, 12r.2 and 12b change words,
placement or rounding, or add a figure from an existing function (#674's
preview, #668's total, #640's line). `verdict-diff-reporter` reads SAME on
the four cold-read states for each of them. Two differences are expected,
and the PR says so:

- the digest gains an efficiency reading (#640): a new row, not a flip;
- a card's percentage rounds where the strip's did not. The grade is the
  same; only the places change.

**No required IPS key is added before 12e, and nothing is removed from
`ips.yaml` before it.** #663 reads `pricing_feed.feed_down_after_sessions`,
which exists. 12e removes `vix_label_low_pct` and `vix_label_high_pct`
(decision 4). No snapshot key is added:
decision 6 says "no prior reading" instead. The one new key anywhere is
`/health`'s `grades` (decision 3, #675), which is not policy.

### Checks per PR

- **All:** the gate, `dash-smoke-runner`, `prose-auditor` before and after
  on the surfaces touched, a CHANGELOG entry, and a field test in the PR
  body (or `no field test: <why>`).
- **12a.1:** the new tests start green at the baseline. `prose-auditor`
  grades against `docs/style-guide.md`. `vocabulary-auditor` before and
  after; `golden-diff-reporter` and `verdict-diff-reporter` read zero.
- **12a.2:** `format-auditor`; `consumer-tracer` before each deletion.
- **12r.1:** `verdict-diff-reporter` before coding, listing every move;
  `consumer-tracer` before deleting `compute_vol_regime`;
  `policy-leak-checker`; `golden-diff-reporter` lists the moves.
- **12r.2:** `verdict-diff-reporter`; `agreement-auditor` on the act-by date
  and on #668's total; `consumer-tracer` on `/health`'s readers;
  `history-auditor` on the harness's rolled copy for #668 and #672;
  `cold-reader` on the four states.
- **12b.1:** `verdict-diff-reporter`; `agreement-auditor` (cards vs rows vs
  queue); `blast-radius-auditor` (the memo); `reduction-auditor` (the
  one-line items); `format-auditor`; `cold-reader`.
- **12b.2:** `verdict-diff-reporter`; `false-green-auditor` on zone 2;
  `format-auditor`; `runbook-auditor` (the report route and the new file in
  `exports/`); `cold-reader` on the four states, digest first.

---

## Deferred — backlog, not in this plan

Only the first is genuinely blocked. The 2026-08-06 re-audit reclassified
the other two against the handbook's own definitions as surfacing gaps,
not data gaps — M2.7 didn't take them, but nothing was stopping them, and
M2.8 shipped both immediately after. Struck through below rather than
removed, so the reclassification stays legible next to what it led to;
only #12 and #9 are still actually deferred.

- **#12 Liquidity Risk** — **partial.** 8c gave it a hand-entered per-leg
  checklist; 9b fills it from the nightly option-chain fetch (bid, ask
  and open interest per held leg). Depth, volume and stress-time widening
  stay unmeasurable on the free feed.
- ~~**#13 Delta Drift** — a surfacing gap, not a data gap. Handbook §13
  defines it as `Δ(−5%) − Δ(0)` — two shocked deltas at one valuation date,
  not a series from position history. `analysis/scenarios.py` already prices
  `metric="net_delta"` at arbitrary shocked spots. Needs the scalar and a
  panel.~~ **Done in M2.8** (PR #232) —
  `analysis/scenarios.ScenariosMixin.calculate_delta_drift`, on `/design`'s
  PLANNING panel beside the hedge rebalance triggers. The caveat this
  bullet used to carry (don't confuse it with
  `health.delta_drift_from_target`) is itself now stale: 4.2 renamed that
  symbol to `delta_deviation_from_target` (#335) specifically to free the
  name "Delta drift" for this metric, which `/design` had been labelling
  identically to it — the actual bug #335 reported.
- ~~**#14 Vega Term Exposure** — a surfacing gap. Maturity-bucketed vega;
  `analysis/maturity.py`'s bucket logic (already used for theta carry)
  extends directly.~~ **Done in M2.8** (PR #232) —
  `analysis/maturity.MaturityMixin.calculate_vega_by_maturity`, reusing the
  same bucketing helper `carry.py` already applies to theta, on `/design`'s
  EXPLORATION panel.
- **#9 Skew Exposure / Beta** — **never built**, as distinct from lost. No
  `∂V/∂skew` scalar has ever existed here; the coverage table's PARTIAL rests
  on the `vega` heatmap metric, which is a related but different quantity.
  This one is a genuine feature — it needs a repricing pass at a perturbed
  skew, which `crash_repricing.crash_skew_vol` can express but nothing
  drives.

Opened during Phase 4 and deliberately not taken there:

- **#156 — options-chain feed (D2: Tier-4 liquidity, skew-aware pricing,
  backtesting).** 9b built the chain feed (`pricing_feed.chain_source`: per-leg bid, ask,
  open interest and IV). What remains for #156 is paid history, for
  backtesting and a realised vol surface.
- ~~**#70 — track hedge historical P&L.** The position-history layer. Also the
  blocker behind the **hedge-success gauge**, which M2.4 (finding M2)
  deliberately omitted and M4.1's gauge audit re-confirmed as omitted: it
  cannot compute a real value without this. The one Jupyter-era gauge with no
  Dash home for a reason.~~ **Closed as a duplicate of #313** (2026-11-09),
  whose 8e.1 built the history layer: `exports/history/`, fills and
  boundary marks, realized carry in digest §4. The hedge-success gauge is
  #313's named follow-on. See `docs/part-x-coverage.md`, "The
  position history (8e.1)".
- ~~**#262 — surface the session change log in the Dash app.**~~ **Built.**
  From M4.4's parity pass. The premise that `ProgramState` "still *records*
  the change log" was wrong: it constructs a `PortfolioLogger`, but no
  mutator ever called `log_portfolio_change`, so every export's
  `session_changelog` was empty, and it reset at each process start anyway.
  The panel instead renders the position history's `events.jsonl` (#313).
  See `docs/part-x-coverage.md`, "Book changes (#262)".
- **#264 — make the currency symbol configurable.** Raised out of #182 and
  explicitly not taken there: the hardcoded `$` is a design constraint rather
  than a defect, already centralized behind `formatters.values`, and for a
  single-currency SPX program the config surface would cost more than it
  buys. Filed so the decision is recorded rather than re-litigated.

Two more Phase 4 leftovers were tracked in their own issues rather than
listed here — **both now done.** **#279** (Stage 4.4, above) retired
`dashboard/` + `widgets/` as one batch, 21 modules with zero product
consumers; the second orphan set it found along the way — the matplotlib
half of `visualization/` (8 modules, ~2,760 lines, 51 tests) — was
deliberately kept out of #279 to keep that PR reviewable and was
**tracked as #312, since retired** — filed for exactly this, and the wording here
was corrected on 2026-09-01 after a review found this doc claiming no
issue existed for it when one already did. **#246** (PRs #289–#291) moved
the handbook to its own public repo —
[qwertytam/deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook),
published at <https://qwertytam.github.io/deltadewa-handbook/> — with
stable anchors instead of line-number citations.

---

## Finding → milestone index (coverage check)

| Finding | Milestone                                    | Finding     | Milestone                                    |
| ------- | -------------------------------------------- | ----------- | -------------------------------------------- |
| C1      | M1.2                                         | Mo5         | M2.5 (Dash; notebook version skipped)        |
| C2      | M1.1 (logic) + M2.5 (editor default)         | Mo6         | M1.5 + M2.1                                  |
| C3      | M1.1                                         | Mo7         | M2.5 (reactive UI; notebook version skipped) |
| C4      | M1.2                                         | Mi1         | M0.1 (`CLAUDE.md`) + Phase 3 (rest)          |
| M1      | M1.3                                         | Mi2         | Phase 3                                      |
| M2      | M2.4                                         | Mi3         | M0.2                                         |
| M3      | M1.3                                         | Mi4         | M1.4                                         |
| M4      | M1.1                                         | Mi5         | M1.3                                         |
| M5      | M2.2 (Dash-native)                           | Mi6         | M1.4                                         |
| M6      | M2.2 (Dash-native; notebook version skipped) | Negligibles | Phase 3 / batch with nearest touch           |
| M7      | Phase 3                                      | #12/#13/#14 | #12 data-blocked; #13/#14 → M2.8 (done)      |
| M8      | M2.6                                         |             |                                              |
| Mo1     | M1.2                                         |             |                                              |
| Mo2     | M1.4                                         |             |                                              |
| Mo3     | M1.4 (logic) + M2.5 (UI inputs)              |             |                                              |
| Mo4     | M1.3                                         |             |                                              |

### Phase 4 findings

None of these came from the 2026-07-15 review — every one was found after it,
most while doing something else. That is the point of the separate table: the
review's finding set was not the population of defects in this codebase, and
a future audit should not treat a closed index as coverage.

| Finding | Milestone                              | Finding | Milestone                                    |
| ------- | -------------------------------------- | ------- | -------------------------------------------- |
| #241    | M4.1 (PR #247)                         | #253    | M4.3 (PR #255) — found field-testing #243    |
| #242    | M4.4 (PR #263)                         | #258    | M4.8 (PR #285) — + `gamma_theta_delay` fix   |
| #243    | M4.0/M4.3 (PR #250)                    | #259    | M4.8 (PR #284; **#286 is an empty dup**)     |
| #244    | M4.3 (PRs #250, #254)                  | #260    | M4.8 (PR #283)                               |
| #245    | M4.0/M4.2 (PR #248); history → Stage 5 | #261    | M4.8 (PR #282)                               |
| #249    | M4.2 (PR #257) — the pass-2 miss       | #266    | M4.7 (PR #276)                               |
| #252    | M4.3 (PR #256) — found field-testing   | #267    | M4.6 (PR #269)                               |
| #170    | M4.6 (PR #268)                         | #271    | M4.7 (PR #281)                               |
| #179    | M4.6 (PR #268) + M4.7 (PR #278)        | #272    | M4.7 (PR #281)                               |
| #180    | M4.6 (docs) + M4.7 (PR #277, the bug)  | #273    | M4.7 (PR #280)                               |
| #182    | M4.5 (PR #265)                         | #274    | M4.7 (PR #278)                               |
| #185    | M4.6 (PR #268); items 4/7 → issue only | #279    | Stage 4.4 (DONE)                             |

Deferred, not closed: **#156** and **#264** — both in the backlog section
above (**#70** was closed as a duplicate of #313 in 8e.1, and **#262** was
built on its history layer). (**#279** and **#246**, both listed just above
this table as "tracked in their own issues," are now done — see the
paragraph there.)

### Batch 5 findings

Same caveat as the table above: none of these came from the 2026-07-15
review, and most did not come from Phase 4 either — #297/#384 came from
Stage 4.4's own follow-up archaeology, and #316/#326/#330/#334/#358 came
from the 2026-08-06 Part X re-audit and subsequent field-testing.

| Finding | PR                                            |
| ------- | ----------------------------------------------- |
| #297    | #389 — trigger, plus `from_ips`'s own mapping bug |
| #333    | #389                                             |
| #305    | #389                                             |
| #373    | #389                                             |
| #306    | #389                                             |
| #374    | #389                                             |
| #384    | #389                                             |
| #326    | #390                                             |
| #334    | #390                                             |
| #316    | #390                                             |
| #330    | #390                                             |
| #358    | decided in #390's body, built in Batch 7e.2      |

### Batch 9a findings

Review #4's findings, each with the PR that closed it (#480). The convexity
band has one grader since PR A, `analysis/convexity_band.grade_convexity`.

| Finding | PR                                                         |
| ------- | ---------------------------------------------------------- |
| #434    | #466 (PR A) — the referee itself                            |
| #431    | #466                                                        |
| #433    | #466                                                        |
| #436    | #466 — decided GROSS, see Batch 8d                          |
| #442    | #466 — `ips_anchor_dials`; no visible change                |
| #435    | #466 — `calculate_health_metrics` retired                   |
| #432    | #468 (PR B)                                                 |
| #461    | #468                                                        |
| #462    | #468                                                        |
| #463    | #468                                                        |
