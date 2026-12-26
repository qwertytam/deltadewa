# CLAUDE.md

Project memory for Claude Code. Read this before making changes.

## What this is

`deltadewa` is an options hedging dashboard for a single-name **SPX** tail-hedge
program. Pricing is done with **QuantLib**; the UI is a **Dash app**
(`deltadewa/app/`) with two pages — `/monitor` (read-mostly book review, for
routine checks and IC/board reporting) and `/design` (the workbench: position
editor, roll planning, stress testing) — plus an emailed weekly digest
(`deltadewa/reporting/weekly_report.py`). Pages are a thin orchestration
layer — all real logic lives in the package.

**There are no notebooks, and no Jupyter layer.** Stage 4.3 retired
`monitor_dashboard.ipynb` and `hedge_design.ipynb` once `/monitor` and
`/design` covered them; see `docs/part-x-coverage.md`, "Stage 4.3", for the
parity record and what was deliberately dropped. #279 then deleted the layer
they drove — `deltadewa/widgets/`, `deltadewa/dashboard/`, `deltadewa/config.py`
and the whole ipywidgets/Jupyter dependency stack. Do not re-add any of it; see
`docs/part-x-coverage.md`, "The Jupyter layer itself — retired (#279)".

## Environment & commands

Python `>=3.11,<4.0`, managed with **Poetry**. Run everything through `poetry run`.

- Install: `poetry install`
- Pre-commit hooks: `poetry run pre-commit install` (once per clone; installs the `.pre-commit-config.yaml` hooks)
- Tests: `poetry run pytest`
- Type-check: `poetry run mypy deltadewa` — **strict mode** (`strict = true` in `[tool.mypy]` in
  `pyproject.toml`); custom stubs live in `typings/`; `pandas-stubs` installed; tests/ and
  typings/ are excluded from strict checking via per-module overrides.
- Lint: `poetry run ruff check .`
- Design/refactor smells: `poetry run pylint deltadewa` — covers duplicate-code, cyclic-import, and
  complexity limits; `tests/` is intentionally out of scope for now
- Format: `poetry run ruff format .` — **line length is 80**
- Clock-shift determinism probe: `make test-clockshift` — runs the suite under a +0/+90/+1000/+3000
  day clock to catch tests that assert wall-clock-dependent values. **Not part of the gate**: it
  swaps `datetime.datetime` for a subclass that C extensions hold pointers to, so a dependency bump
  can segfault it — that must never block a merge. Cost is not the reason (the suite is ~8s, so the
  matrix is ~30s). CI runs it twice: the full matrix nightly against `main`
  (`.github/workflows/clockshift.yml`, the authoritative run) and an advisory `+0/+1000` job on
  every PR (`clockshift-advisory` in `ci.yml`, `continue-on-error`).

Before considering any change done: `poetry run pytest` and `poetry run mypy deltadewa` must both be
green, `poetry run ruff check .` must be clean, and `poetry run pylint deltadewa` must exit 0.

## Architecture (keep UI thin)

The package is layered. Put logic in the lower layers; keep the UI dumb.

- `portfolio/` — domain model and pricing. `position.py` (`OptionPosition`),
  `core.py` (`OptionPortfolio`), Monte Carlo, risk, factory.
- `valuation.py` — `OptionValuation`, the QuantLib pricing engine. Supports
  **both** `ExerciseStyle.AMERICAN` (Bjerksund–Stensland / finite-difference) and
  `ExerciseStyle.EUROPEAN` (analytic Black–Scholes). Enum is in `constants.py`.
- `analysis/` — metrics and decision logic: `health.py`, `hedge_triggers.py`,
  `carry.py`, `volatility.py`. **New metric/decision code goes here, UI-free.**
  `convexity_band.grade_convexity` is the **one** place crash convexity is
  graded against the IPS band (9a): every surface reads its result, and
  `TestOneComparisonSite` fails an inline comparison.
- `app/` — the Dash app (Phase 2 rebuild). `factory.py` builds the two-page
  (`/monitor`, `/design`) app over the shared `state.ProgramState`; `chrome.py`
  is the freshness header shared by both pages; `pages/` holds page layouts.
- `state.py` — `ProgramState`, the single shared server-side portfolio + IPS
  state backing the Dash app (dirty-flag autosave to `exports/`, confirm-gated
  destructive ops/import). Not per-session — one hedge program, one instance.
  It holds the **saved record** (`portfolio/book_record.py`: contracts,
  trades, the dividend yield and any override; **no market input**; the only
  thing saved) and the **priced book** every reader sees (`state.portfolio`,
  built from the record and the feed by `analysis/pricing_resolution.py` and
  `analysis/priced_book.py`, read once at start, rebuilt on each edit, never
  saved; `UnpricedBookError` when nothing prices it, see `state.priced`).
  See its module docstring and `docs/market-data.md`, "Pricing inputs".
- `visualization/` — chart builders.
- `persistence.py` — portfolio load/save (YAML/JSON). Round-trip new fields here.
- Position history (#313) — `portfolio/history.py` (records: `Fill`,
  `BookEdit`, `BookMark`; pure), `history_store.py` (append-only
  `exports/history/*.jsonl`), `analysis/realized_carry.py` (the identity),
  `history_cli.py` (`init`/`mark`/`status`/`check`). Every `ProgramState`
  mutator that changes what is held journals to it; **a new one must too**.
  Overrides and the dividend yield move the marks, not the book, and are
  not journaled. **Only `init` writes an opening mark** (9d.3): a routine
  mark with no marks refuses, so a lost file never restarts the history.
  Its health is `analysis/history_health.py`'s alone, read by `/health`,
  the queue and the backup's `check`.
- Action queue (9c.4) — `analysis/queue_items.py` (types and the headline),
  `queue_sources.py` (one function per source, and B2's `combine_verdict`),
  `action_queue.py` (`build_action_queue`: dedup, rank) and `runs.py` (how
  long each item has stood). `reporting/queue_inputs.py`'s `assemble_queue` is
  the **one** route to a queue: `/monitor`, `/design` and the digest all call
  it, so a new surface calls it too and never builds its own. **Nothing else
  says "do this"**; the digest subject is the queue's headline, and a
  page's answer counts its items (9e.3). A table points at the item
  (`queue_pointer`), never grades urgency again, and a breach is worded by
  `analysis/breach_text.py` alone.
- `reporting/` — console/text output.

Rule of thumb: if it has a number in it, it belongs in `analysis/` or `portfolio/`
with a test — not in a page callback.

## Domain rules that matter

- **SPX options are European-exercise and cash-settled** — price them with
  `ExerciseStyle.EUROPEAN` (analytic engine), not the American approximation.
  American is correct only for SPY/single stocks. Do not change `OptionValuation`'s
  own default; select the style upstream (config / portfolio).
- Program thresholds (carry budget, convexity targets, drawdown tolerance, roll and
  monetization triggers) are policy — they belong in `ips.yaml`, not hardcoded.
- **The feed prices the book (9c.3).** Spot, the rate and every held option's
  IV come from the feed and nowhere else: **never add a typed one, or a
  fallback to one.** The dividend yield is the only typed pricing input; an
  override is an emergency tool. A value nothing can supply is unmeasured,
  never a stand-in (the one proxy is VIX in the exploration-only Monte Carlo,
  labelled).
- **The program's day comes from `deltadewa/clock.py`, never from `datetime.now()`.**
  `program_trading_date()` is midnight in `ips.yaml`'s `program.timezone`
  (default `America/New_York`) and seeds every default valuation date;
  `days_between()` is the only day count, because QuantLib prices on calendar
  dates and subtracting timestamps floors the result a day low. Both were #182:
  a UTC clock repriced the book a day forward at 20:00 ET, and the floored count
  crossed the expiry triggers a day early. New code that needs "today" or "days
  to expiry" calls these, not the stdlib. **This rule binds test fixtures too**
  (#321/#343): a fixture that seeds a maturity from `datetime.now(tz=UTC)`
  disagrees with a portfolio's `program_trading_date()`-derived valuation date
  for up to four hours a night, which turns an exact day-count assertion into
  an intermittent failure. Seed fixture dates through `tests/clock_helpers.py`
  (`program_date`, `days_from_today`) instead — a wall-clock-shift test run
  cannot catch this class, since it moves both sides together; see the note in
  `tests/clockshift_plugin.py`.
- `ips.yaml` is the only config the app loads. The `dashboard_config_*.yaml`
  gauge-presentation surface was retired in #279 — its policy had already
  migrated into the IPS and its last loader went with the Jupyter layer.
  Do not reintroduce a second config file without a reader.

## Code conventions (ruff is strict — preview mode, large rule set)

- **No backwards compatibility, for now.** The program has one operator, so
  keep the codebase pruned: replace and delete. No alias, fallback reader,
  retained option, or default that exists only so an older file loads. A key whose meaning changes gets a new,
  **required** name. A saved record is never just discarded: back it up and
  convert it once. What counts as breaking, and the version number it takes,
  is in `docs/RELEASING.md`. #527 removed the compatibility code there was.
  The one-time converters for 1.x and 2.x files are deleted too, now that the
  host is converted; the tags `v2.0.1` and `v3.0.0` still hold them
  (RUNBOOK §7), and `v4.0.0` holds the 3.x one. A 4.x `ips.yaml` is converted
  once by `deltadewa/upgrade_to_5.py` (RUNBOOK §9); delete it when the host
  is converted.
- **A date or a figure a person reads goes through
  `deltadewa/formatters/values.py`** (#594, #584): `format_date` ("6 Dec 2026"),
  `format_money`, `format_pct(..., of=)`, `format_count`, `format_multiple` and
  the rest. No `strftime`, `isoformat` or numeric f-string spec in a page,
  panel, digest line or message. Stored values, form inputs, keys, filenames
  and `/health`'s JSON keep ISO. `tests/test_reader_formats.py` fails a new
  site, and its tables of exceptions each say why. **One function writes
  "%"** (`format_pct`; a move between percentages is `format_pp`, a band is
  `format_pct_band`, a policy edge is `places=None`), and the graded helpers
  in `convexity_band`, `carry` and `drawdown` call it. **No unit is typed
  beside a number** (rule D: no `{x}%`, `{x} pp`, `{n} days`, `{n}d`, `vol
  points` or `years`). An instant is shown in the program's zone:
  `describe_stamp` has no default zone, so a caller passes the IPS's
  (`ProgramState.program_timezone` where a state is at hand). Days are
  calendar days and sessions are trading sessions; each surface's legend
  says so once.
- **Reader-facing text follows `docs/style-guide.md`** (12a.1): the eight
  rules, one word for one thing, and one glossary (`TERMS` in
  `analysis/vocabulary.py`). A new sentence is a template in
  `analysis/sentences.py` with typed blanks, so its length and its order are
  tested without rendering; a figure rounds by its kind and context
  (`Context.CARD` or `DETAIL`), never at the call site. A status word is
  `say(member)`, and a new term of jargon is a `Term` with a phrase it
  matches and one it must not (`tests/test_glossary.py`).
  `tests/test_prose_standard.py` fails a sentence a surface says twice and a
  retired word; run `prose-auditor` on every surface a PR touches.
- **Line length 80**, target `py311`.
- **Docstrings required** (`pydocstyle`/`D`) on modules, classes, and public functions.
- **Type annotations required** (`ANN`) on all new code; keep `mypy` clean.
- **Use `pathlib`**, not `os.path` (`PTH`).
- Bandit security checks are on (`S`): no hardcoded secrets, no bare `assert` in
  library code, be careful with `subprocess`/`requests`.
- Also enforced: isort import order (`I`), trailing commas (`COM`), pep8 naming
  (`N`), bugbear (`B`), comprehensions (`C4`), simplify (`SIM`), no commented-out
  code (`ERA`). Run `ruff check` early and often.

## Testing

- Tests live in `tests/`, mirroring the package (`tests/test_portfolio/`,
  `tests/test_app/`, `tests/test_visualization/`). For the current size run
  `poetry run pytest --co -q | tail -1` — don't write the number down here. A
  literal has rotted twice already (M0.1 corrected it once, to a figure that was
  wrong again within the phase) and nothing in the gate can catch it.
- Add or extend tests for every behaviour change. Pricing/metric logic must have
  unit tests with crafted inputs; Dash pages get lighter smoke tests.
- Prefer deterministic tests — no live network calls (mock HTTP; use static/offline
  providers for any market-data code).

## Notebooks

There are none, and none should be added. Stage 4.3 deleted both notebooks and
the whole `nbstripout` / `nbqa` / `jupytext` toolchain with them — there is no
output filter, no notebook lint step, and no `.gitattributes`. #279 then removed
the runtime side: no `ipywidgets`, `ipyfilechooser`, `jupyter`, `jupyterlab`,
`notebook`, `jupyter-server` or `nbconvert` in any dependency group, and
**IPython is not installed at all**. Two product modules degrade gracefully
without it and are tested for it (`formatters/dataframes.py`'s
`IPYTHON_AVAILABLE` fallback and `ConsoleReporter.clear_and_print`'s labelled
`ImportError`) — keep that property. New UI goes on a Dash page under
`deltadewa/app/pages/`.

## Work in progress

The foundation is done and the handbook's Part X panels are built: a
`marketdata/` provider interface (CBOE/FRED and MarketData.app backends), an `ips.yaml` program
config, and a Roll Status panel. The **sizing workbench, strike-candidate
browser, and monetization planner are also done, tested, and wired** (the workbench is now
one rung of the Ladder composer, 9c.5) — each is its own
`analysis/`-layer module (`sizing.py`, `strike_ladder.py`, `monetization.py`)
driving a panel in the Dash `/design` page's PLANNING zone since M2.5.
`roll_planner.py` was the exception until #258 wired it: `/design` now has a
**Roll plan** panel (the `ROLL_NOW`/`ROLL_BY`/`DELAY`/`CHECKED`/`HOLD` action, target strike and
roll-up cost, from `roll_planner.build_roll_plan`) *and* a **Roll status by
tranche** panel (the per-trigger table, from `roll_status.evaluate_roll_status`)
— the old "Roll planner" title named the table, which is what made the coverage
row a false PRESENT. Keep the two titles distinct. #258 also corrected
`gamma_theta_delay`, which was missing the handbook's "put has moved nearer the
money" condition and so would defer a roll on a *rally* trigger; see
`docs/part-x-coverage.md`, "The roll plan is restored (#258)".
See `docs/part-x-coverage.md` for the full
handbook-item → implementation map and the
[deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook) repo,
published at <https://qwertytam.github.io/deltadewa-handbook/> (#246), for the
cited sections — the handbook was extracted
out of this repo's `docs/` into its own public repo so it can be read and
cited without pulling in the hedge-program internals; see `docs/part-x-coverage.md`'s
intro for how citations into it are anchored.

The engine-correctness fixes and the Dash migration of both notebooks are done:
`/monitor` (M2.4, the crash-led read-mostly review) and `/design` (M2.5, the
editor/planning/exploration workbench) are both live on the deployed app.
**M2.6 — the headless report, cron, and backup heartbeat — has shipped**,
closing Phase 2: the weekly digest (`reporting/weekly_report.py`,
provider-agnostic SMTP delivery), the market-data refresh job, the offsite
`exports/` backup, and a
two-check dead-man's-switch are all built, tested, and documented (RUNBOOK
§9–13). The notebook-execution and `nbqa` CI steps were retired here — the app
and report test suites cover both surfaces the notebooks used to (see the
M2.6 close-out in `docs/implementation-plan.md` for the coverage mapping).
**Stage 4.3 then deleted the notebooks themselves**, along with `example.py`,
`setup_nbstripout.sh` and the `nbstripout`/`nbqa`/`jupytext` toolchain; the
parity record and the six items it disposed of are in
`docs/part-x-coverage.md`, "Stage 4.3". Jupyter/notebook and Playwright moved out of the main
Poetry dependency group into `dev`/`test`, shrinking the production image
from 1.32 GB to 758 MB (**#279 has since deleted the Jupyter half of that
`dev` group outright** — see below). The droplet deploy of this milestone was verified live
on 2026-08-09 — see `docs/implementation-plan.md`'s M2.6 section. **Phase 3 (docs/handbook) and
Phase 4 (exposure, ops correctness, the notebook retirement) have both since
shipped** — see those sections of `docs/implementation-plan.md`, which stays
the source of truth for what to build next.

**M2.7 has shipped**, closing the five Part X coverage regressions the
2026-08-06 re-audit found. All of them were surfacing gaps, not engine gaps:
**#4 Vega Sufficiency** and **#10**'s net-delta scalar are on `/design`;
**#6**/**#7**/**#8** are a new `/design` market-environment panel carrying
the decision matrix and entry-timing tree in full for the first time — the
digest had only used `decision_matrix` for a bare verdict string since M2.6,
and never called `entry_timing_tree` at all until Batch 3b's #307 added a
real decision section there too (see `docs/part-x-coverage.md`); **#5**/**#15** — the
convexity÷carry ratio, which existed nowhere in the codebase — is a new
`analysis/hedge_efficiency.py` surfaced in `/monitor`'s cost panel. M2.7 also
gave `analysis/hedge_triggers.py` its first product consumer, by extracting a
pure `evaluate_hedge_trigger_set` from the console-printing
`evaluate_hedge_triggers` and adding a `/design` panel for it (12a.2 then
deleted the console function: no product caller).

Two new IPS sections came out of that: `convexity.efficiency_min_ratio` /
`_max_ratio` (the handbook's 3/6 hedge-efficiency band) and a `vega:` section
for the sufficiency band. Both are policy, not presentation — see
`docs/part-x-coverage.md`'s "Where the vega band went" for why the band moved
out of `dashboard.yaml`.

**M2.8 has shipped**, closing the two Part X items M2.7 left as surfacing
gaps rather than data gaps, plus a policy leak M2.7 exposed by putting the
entry-timing tree on a page for the first time. **§13 Delta Drift** is
`analysis/scenarios.ScenariosMixin.calculate_delta_drift` — the handbook's
`Δ(−5%) − Δ(0)`, hedge-only and signed — on `/design`'s PLANNING panel
beside the hedge rebalance triggers. **§14 Vega Term Exposure** is
`analysis/maturity.MaturityMixin.calculate_vega_by_maturity`, reusing the
same maturity-bucketing helper `carry.py` already applies to theta, on
`/design`'s EXPLORATION panel. The policy leak: `entry_timing_tree`'s VIX
thresholds were Python defaults, invisible to `ips.yaml`; they moved to
`IpsMarketEnvironment`'s `market_environment:` section as required
keyword-only params with no default, so the function can no longer be
called without them.

**#279 has shipped**, retiring the leftover Jupyter layer: `dashboard/` (12
modules), `widgets/` (11), `config.py`, their 253 tests, the symbols they were
the last caller of (`formatters/gradients.py` and `formatters/html.py` whole,
plus five individual functions), the `dashboard_config_*.yaml` presentation
surface, and the entire ipywidgets/Jupyter dependency stack (`poetry.lock`
166 → 80 packages). Orphaning was verified **import-path-qualified**, because
three retired modules shared a bare name with a live `analysis/` module —
`roll_status.py`, `position_aging.py`, `stress.py`. Symbols that lost their
last caller but were kept are annotated at the function; four sweep candidates
were false positives and are recorded as such. See
`docs/part-x-coverage.md`, "The Jupyter layer itself — retired (#279)".

Two follow-ups came out of it, both now resolved:

- ~~**`triggers.rally_rebalance_pct` is validated but read by nothing**~~ —
  **built in 5a (#297)**, and replaced rather than wired: the single scalar
  became the handbook's four named Rule 2 bands (`rally_monitor_pct` /
  `_review_pct` / `_action_pct` / `_urgent_pct` = 5/10/15/20), graded per
  tranche by `roll_status` and book-level by `hedge_triggers`. **Breaking
  change for a live `config/ips.yaml`.** The same archaeology filed **#384**:
  `strike_drift_max_otm_pct` was transcribed from the handbook as a 45% OTM
  *level* and implemented as a 40 pp *change since entry*, so it cannot fire
  (a 15%-OTM put needs a ~89% rally). Its rule has since been deleted from the
  handbook entirely — the rally trigger supersedes it.
- ~~**Retiring the two `strike_drift_*` keys is #384's job, deliberately not
  5a's.**~~ **Done** (fix/roll-and-exposure): `strike_drift_max_otm_pct` /
  `strike_drift_review_fraction` are removed from `IpsTriggers` and both
  shipped IPS files (**breaking change for a live `config/ips.yaml`**);
  `RollStatusRecord.drift_trigger` and the `suppressed` MONITOR-demotion it
  fed are removed from `roll_status.py` — the demotion existed only to
  catch an over-eager `ROLL` sourced from the drift trigger, which cannot
  happen once drift no longer contributes to the verdict, so it was dead
  code, not a feature, once the trigger went. `roll_planner.gamma_theta_delay`
  / `RollAction.DELAY` is a separate, general mechanism (fires on any
  verdict source, not drift-specific) and is untouched.
  `MoneynessDrift`/`drift_pct` — the underlying entry-vs-now %OTM reading —
  also stays, still feeding the "OTM entry / now" column and
  `gamma_theta_delay`'s nearer-the-money check.
- ~~**A second orphan set: the matplotlib half of `visualization/`.**~~
  **Retired in #312.** `base.py` (`OptionCharts`), its five mixins,
  `convenience.py` and `_protocols.py` (8 modules, 51 tests) are gone, and
  `matplotlib`, `pillow` and their five transitives left `poetry.lock`
  (78 → 71 packages). `visualization/` is now the three `*_plotly`
  modules, independent leaves with no re-exports. **Do not re-add a
  matplotlib chart or a `Styler.background_gradient` call**: neither
  dependency is installed any more, and pandas imports matplotlib lazily,
  so a gradient colouring fails at call time rather than at import. The
  production image was never affected: both packages were `dev`-group.
  See `docs/part-x-coverage.md`, "The matplotlib half of `visualization/` —
  retired (#312)".

**#12 Liquidity Risk** is each held lot's close quote, graded against
the IPS, on the Market data panel (depth and stress-time widening stay
unmeasurable on the free feed). 8c's hand-entered broker quote was retired
in 9c.3. **#9**'s skew-beta scalar, never built before, was built in 8c.

**8c has shipped** (#317, N5/#411, N9/#415, N10/#416, N11/#417), from
review #3's market-environment and Part X findings:

- **#317 — the skew-percentile window is IPS policy.**
  `market_environment.skew_lookback_days` (default **1260**, the
  handbook's trailing five years; was four unsourced 252 literals) is the
  only source of the window, `get_skew_percentile`'s `lookback_days` is
  required, a series shorter than the window raises rather than ranking a
  truncated sample, and every surface states the window
  (`describe_skew_percentile`: "88th percentile (trailing 5 years)") — the
  handbook's condition for any window. **Breaking for a live
  `config/ips.yaml`**: set the key explicitly. Moving 252 → 1260 did not
  flip the 2026-11-06 verdict (90.5 → 87.6, both above 70) but reads LOW
  far less often; see `docs/market-data.md`.
- **N5 — `/design`'s market-environment panel renders words, not
  internals.** Entry-timing steps go through `format_timing_step`
  (`market_env.py`), `decision_matrix`'s `data_quality_note` strings are
  operator prose at the source, and `MarketEnvironment.regime_percentile`
  is renamed **`regime_band_position_pct`**: it was #175's "not a
  percentile" mislabel on a path #175's fix never reached (VIX 25.64
  rendered "regime percentile 53" against a true trailing-year rank of
  95). `health.compute_vol_regime` remains the true-rank figure; nothing
  compares the two (a candidate agreement-auditor finding).
- **N9 — skew beta** (`analysis/skew_beta.py`): ∂V/∂Skew by composition
  of `hedge_value` and `crash_skew_vol` at +1 vol point on the IPS wing,
  on its own `/design` panel. **Ungraded** — the handbook gives no band.
- **N10 — Part X #12 as a checklist** of operator-recorded quotes.
  **Retired in 9c.3**: quotes now come from the chain alone; the optional
  `liquidity:` section (no code defaults) still grades them
  (`analysis/liquidity.py`).
- **N11 — forward variance stays unbanded** and now says exactly what
  stands in: the term shape, which is what the hedge-cost verdict
  actually reads.

**Batch 3d** (#367/#368) built a two-channel provenance model, grading
fetched readings and hand-entered inputs side by side. **9c.3 replaced it**
with one channel and one alarm (below): there are no hand-entered pricing
inputs left to grade. What survives is `analysis/provenance.py`'s ledger and
`MarketEnvironment`'s per-series provenance. #377/#378 (the refresh job's
read-back and `app`/`jobs` resolving one `DELTADEWA_CACHE_DIR`) came from the
same review and are built.

**4.2 (`chore/one-canon`) has shipped**, closing the handbook staleness
sweep's two live-code items (#294): the handbook settled crash-convexity
canon at **+10%…+20% at −25% SPX** (was +15%…+25%) and skew-percentile
canon at **30/70** (was 25/75). The code's skew defaults moved to 30/70 to
match (2.0.0 removed those defaults: the band is set in `ips.yaml` only,
#527); the shipped
`config/ips.example.yaml`/`examples/ips/ips_default.yaml` convexity band
was already 10–20 since #248, so that side needed no code change — only the
live, gitignored `config/ips.yaml` is an operator's own edit. The §4 golden
book (`spx_tail_20m.yaml`, `docs/repricing-methodology.md` §4 —
`+24.64%`/`$297,715`/`$5,226,004`) is unchanged and now documented as
reading *above* the canonical band by design, not in-band — it stays the
engine's crash-repricing regression anchor, not a policy-conformant demo
book (precedent: M1.6 refined the crash shock rather than re-size this book
when the model was wrong; the band moved this time instead, same
instinct). Its own local check band lives as `_ANCHOR_BAND_MIN`/`_MAX` in
`tests/test_analysis/test_crash_repricing.py`, explicitly decoupled from
live policy. The canonical golden (`spx_protective_put.yaml`, `+16.1%`) is
unaffected — it sits inside both the old and the new band.

4.2 also closed three related naming issues found in the same sweep
(#303/#335/#338), one name per collision, handbook term winning where the
handbook has one: `triggers.roll_time_months` → `roll_at_months_remaining`
(the old name didn't say whether it meant maturity remaining or time
elapsed); `triggers.delta_drift_warn_pct`/`_action_pct` →
`delta_ratio_deviation_warn_pct`/`_action_pct` and
`health.delta_drift_from_target`/`calculate_delta_drift_pct` →
`delta_deviation_from_target`/`calculate_delta_ratio_deviation_pct` (freeing
"Delta drift" for the handbook's own Part X §13 metric,
`scenarios.calculate_delta_drift`, which `/design` was labelling
identically to this unrelated net-delta-vs-target figure — the actual bug
#335 reported); and `analysis/crash_payoff.crash_payoff_ratio`/
`payoff_ratio` → `payoff_vs_premium_multiple`/`payoff_vs_premium` (the
handbook's Ratio Disambiguation page names this the "Payoff-vs-Premium
Multiple" and reserves "Crash Payoff Ratio" for a different figure — this
repo's `offset_ratio`, whose name stays since the handbook blesses "offset
ratio" as a synonym for it). The first two are breaking changes for a live
`config/ips.yaml`; the third is a pure code/API rename. (The weekly
snapshot's on-disk key kept the old name until 2.0.0, which renamed it to
`payoff_vs_premium` and converts saved files once, #527.)
`config/ips.example.yaml`'s `cliff_threshold_days`
also moved 180 → 150 (#338), decoupling it from
`roll_at_months_remaining`'s numeric coincidence (6.0 × 30 ≈ 180).

**#308 has shipped**, splitting `app/pages/design.py` (3,812 lines) into
`app/pages/design/` — the last issue before 1.0.0. `page.py` is now the
composition layer (`render()`, `register_callbacks()`, the page-level
`_no_ips_layout`/`_page_footer`, and the multi-reader basis-chip
constants); `book.py` is the BOOK zone; `planning/` and `exploration/`
hold one module per PLANNING/EXPLORATION panel, each exposing exactly
`layout(...)` and `register(app)`. seam-finder's coupling data settled
the seam: the by-zone/per-panel cut crosses 3 element ids
(`book-version`, `mutation-status`, both owned by `book.py` and
imported by name — never a bare literal — everywhere else); the
layout/callbacks cut would have crossed all ~56, since Dash couples
through id strings with no import to show for it, so `page.py` stays
the only module both a panel's markup and its callback ever share.
`tests/test_app/test_design_ids.py` pins that rule mechanically now: no
id string may be created in one module and referenced as a literal in
another. Two follow-ups came out of the split, filed rather than fixed
under the "no behaviour change" acceptance criterion:
`market_env.py`/`monetization.py` reproduce, not correct, the pre-#308
asymmetry where `render()` shares one `assess_market_environment()`
snapshot between the two panels but each panel's own callback
re-assesses independently; and `reporting/program_report.py`'s line
count in `pyproject.toml`'s `too-many-lines` disable comment was found
stale (actual ~1,329, comment said ~1,000) but is unrelated to this
split and was left alone.

**Batch 7e has shipped**, closing #323/#357 (navigation), #358 (sortable
columns), #388 (print), and — in the same batch — #315 (headline tooltips)
and #320 (encrypted offsite backup); #314 was closed as already satisfied
by existing code, no change needed. Cross-page nav (`chrome.py`'s
`build_page_nav`/`nav_items`) sits beside `safe_chrome`'s guarded provenance
banner in a new `.chrome-shell`, not inside it — it has no data dependency
and must survive a banner failure, the same isolation `safe_chrome` itself
argues for one layer down. In-page navigation is a derived "jump to" TOC
(new module `deltadewa/app/section_nav.py`), not a scroll-tracking rail —
a scroll-spy needs either a real `assets/*.js` file (the one class of
product code this repo's gate cannot see at all) or constant `dcc.Interval`
polling, and #358 already declined client-side machinery for the same
reason. Every panel under `pages/design/` carries a `SECTION: SectionSpec`
constant driving both its own heading and its TOC entry, so the TOC cannot
drift from the rendered page without a test catching it
(`test_design_sections.py`'s document-order check, an anchor-uniqueness
scan in `test_design_ids.py`); `/monitor`'s anchors wrap each panel's
already-built output from *outside* its `safe_render` closure, since a
panel built inside one loses its whole markup, heading included, on a
degrade. The strike ladder's ten columns are click-to-sort
(`ladder.py`'s `_sort_rungs`/`_toggle_sort_state`) — a small server-side
sort over the domain objects the way #390 decided, not a `DataTable`
migration, scoped to the strike ladder only. The `@media print` block
added for #388 is verified working for its actual acceptance criteria (no
split table row, no orphaned panel header) but its `table-header-group`
repeat does **not** work under Chromium's headless print-to-PDF path — a
confirmed engine limitation (reproduced in an isolated, app-independent
HTML file), recorded as #404 rather than reopening #388. The offsite
backup (`ops/backup-exports.sh`) is now `age`-encrypted to two independent
recipients (#320) — the operator's own key and a second key escrowed for
the continuity scenario (`docs/continuity-annex.md`); either alone
decrypts a backup. What's tracked in the nested `exports/.git` repo
changed shape from raw files to one encrypted archive rebuilt only when
content actually changes (`age`'s ciphertext is non-deterministic even for
identical input, so a naive diff-the-ciphertext check would re-commit
every night regardless) — `SECURITY.md`, `docs/RUNBOOK.md` (§1/§7/§7.1/§8/
§9/§10/§14), and `docs/continuity-annex.md` were all updated in the same
change, per that file's own "Void if `age` lands" clause. `.env` still
never rides this channel, encrypted or not — that exclusion was always
architectural (host-only, never through a container's `env_file`), not a
plaintext-vs-encrypted trade this batch could relax.

**8d (#410, N4) has shipped**: a ladder, as an object. The old "Strike
ladder" panel was always a grid of standalone single-strike candidates, each
sized to meet the whole crash offset alone; it is now **Strike candidates**
(`build_candidate_grid`, `GridCell`, columns marked "(alone)"), and a new
`/design` **Ladder composer** (`analysis/ladder.py`, `planning/ladder_composer.py`)
composes rungs and weights, sizes them as one ladder, and scores the blend beside
the live book. The decisions, so they are not re-litigated: weights are shares of
**contract count** (the §4 golden book's basis; the handbook is silent); sizing
reuses the sizing workbench's own target via `sizing.sizing_basis` (one-rung
ladder == `size_hedge`); grading is `app/compliance.scorecard` (the strip's rows
plus `build_scenario`'s hedge efficiency) on a **shadow book**
(`materialize_ladder`), so there is no second grader and no convexity formula in
the composer; only the IPS depth is compared with the band (the handbook states it
at one depth). New optional IPS section **`strike_ladder:`** (rungs of
`{pct_otm, weight_pct[, maturity_years]}`, weights sum to 100, **no code
defaults**, not breaking); templates in both shipped IPS files, listed by
`ips_config --check` under "no code defaults". PR 1 of 8d made sizing's and the
grid's "achieved convexity" the strip's own gauge (`crash_convexity_pct(positions=)`,
gain over unadjusted book notional): **readings moved** by about premium/notional.
Decided GROSS (#436, 2026-11-13): sizing covers the offset on *gross* payoff while
convexity is *net of premium*, so an offset-sized ladder lands just under
`|crash| - tolerance` and PASS/FAIL can flip on 0.1pp at the band floor (said
beside every "covers the offset" by `sizing.GROSS_SIZING_NOTE`); "Current
book" and "This ladder" are not like-for-like when the book holds shorts/calls or
per-leg vols (the panel says so). Filed from the same audits: #431-#435. See
`docs/part-x-coverage.md`, "The ladder, as an object (8d)".

**Batch 8b** (#398) made the digest alarm on the same two-channel rule as
`/health`. **9c.3 replaced that rule** with the one feed alarm, which every
surface reads from the ledger (`ProvenanceLedger.alarm`), never re-derived.
#399's digest footer (the `/monitor` link, the dead-man's-switch line, the
glossary) shipped in #396.

**8e.1 has shipped** (#313, absorbing #70, closed as its duplicate): the
position history, and digest §4 without `PENDING`. The handbook's
[Realized Carry Methodology](https://qwertytam.github.io/deltadewa-handbook/part-7/realized-carry-methodology/)
dictated the record shape. There are **fills** (OPEN/CLOSE/SETTLE, price and
fees, a roll as two linked fills, CLOSE carrying a ROUTINE/MONETIZATION
reason) and **boundary marks** (one per program date, weekly, taken by the
digest job before it builds and isolated from it both ways). Nothing a period
figure could be derived from is stored.

The rules:
- **Unknown is not zero.** An uncaptured fee is `None` and a named break.
- **Edits without a fill are journaled as `BookEdit`, not forbidden.** That is
  what `/design`'s Remove writes: a removal, never a trade. Trades go through
  the Close, Settle and Roll forms (#446).
- **The history starts at an opening mark.** Legs already held enter at V0,
  never as synthetic opens, and every surface says "No position history
  before <date>".
- **Mutate, then journal, then save.**

The audit that motivated it also found that `ProgramState`'s change log was
never written: no mutator called `log_portfolio_change`, which corrects #262's
premise: **#262 is built** on the history (a `/design` Book changes panel,
`analysis/book_changes.py`), not on that logger, which 12a.2 deleted. **9d.1 (#446) built the `/design` trade forms**: Close, Settle
and Roll (review, then confirm; a spread rolls as one atomic action, two linked
fills per leg), the unsettled-expiry prompt, and fees on Add (premium and fees
both required; `0` is a recorded zero, blank is refused). The logic is
`deltadewa/app/trade_entry.py` (no Dash import); the page is
`app/pages/design/trades.py`. A recorded fill is corrected only by
`ProgramState.correct_fill` (a superseding fill; nothing is edited in place,
#487), and held lots are tagged only by `group_structure` (a `GROUP` edit that
moves nothing, never Remove and re-add, #565). **9d.4 built the cost since
inception** (#447, #488, #566): `analysis/realized_carry.cost_since_inception`
is the one function (it sums the periods; a change of `MarkBasis` starts the
span again), `reporting/program_cost.cost_lines` is the one wording, and the
`/monitor` headline, digest §1 and §4 read it and compose nothing of their
own. **A re-pricing (a lot's IV changed source) is not a reconciliation
break**: it is named in `RealizedCarry.repricings`, and `breaks` is typed
(`Break(kind, text)`). The gauge is that figure beside `budget.annual_carry_pct`,
ungraded until the span covers a year, never a compliance row or a queue item;
`calculate_hedge_success_pct` is deleted. See
`docs/part-x-coverage.md`, "The position history (8e.1)", and RUNBOOK §5.1
(run `history_cli init` once) and §6.1 (recording a roll).

**9b** (1.0.0) priced the book on a nightly feed with typed values as the
override and the fallback. **9c.3 made it feed-only** (merged for 3.0.0, which
is tagged only after 9c.6; design in `docs/quarterly-operator.md`, whose
"As built" notes record where the build differs). The rules:
- **One ladder per input** (`analysis/pricing_resolution.py`): OVERRIDE,
  FETCHED, LAST_GOOD (from `exports/chain-history/`, which is backed up and
  also records the rate), FILL (a never-quoted lot, solved from its opening
  fill), EXPIRED, else UNMEASURED. With no spot or no rate the book is
  unpriced and every page and the digest say so.
- **A lot nothing prices is left out of the priced book and every whole-book
  verdict reads unmeasured.** A reading that needs only a contract's terms
  (expiry, rally since entry, the convexity cliff) counts it, and a panel
  that lists lots names it (`app/unpriced.py`; a `/design` panel of totals
  takes `@names_unpriced_in_totals`, while `/monitor` and the digest show no
  whole-book figure at all). **A new book-level reading
  must handle `unpriced_legs`**: built from `positions` alone it grades part
  of the book as the whole. Candidates the chain cannot price are
  unmeasured, a roll's cost included.
- **Say an age as of the reader's instant.** The feed is read once, so no
  label fixed at start may state one.
- **One alarm, PRICING FEED DOWN** (`feed_alarm`), graded when asked, past
  `pricing_feed.feed_down_after_sessions`, with no chain close at all, or
  with nothing priced. The book is still priced on the last good close. Stale market readings, an active
  override and a due dividend are said, never alarmed. **One lot on a quote
  or fill past the limit, among newer prices, is its own warning**
  (`old_quotes`): header, the verdict marks and digest §3, and counted in
  `/health`, which stays `ok`.
- Prices are read **once, at start**: the 15:00 UTC refresh is followed by
  `docker compose restart app` (RUNBOOK §9). Only the *date* moves on its own:
  past midnight in the program's zone the book is priced on the new day, so
  every surface judges expiry on the queue's day (#578). The chain is MarketData.app
  (`MARKETDATA_TOKEN`, read by the refresh job alone; one IP at a time, so
  never fetch it on a dev machine). Cboe's delayed-quote chain is retired
  (#523).
- **An override says why** (CU-5): `Override.reason` is required, and every
  place that lists an override says it. `/health` does not.

**9c.4 (the action queue) has shipped** (#483, #492, #494; design in
`docs/quarterly-operator.md`, "As built (9c.4)"). The rules:
- **A new source is a function in `queue_sources.py` returning `ActionItem`s,
  and a test per level it can produce.** It reads a grade that was made
  elsewhere (a compliance row's `passes`, a roll's action); it never compares
  a number to a band, so there is still one definition of "in policy".
- **A new book-level reading must handle `unpriced_legs`** (as above): with a
  lot unpriced the queue holds the feed item and every row reads unmeasured.
- **B2 lives in the queue, not in `decision_matrix`**, which stays the
  handbook's Part X.2 table and takes no compliance. A breached row carries a
  `direction` (`ADD` or `REDUCE`) set where its `passes` is decided; rows
  pointing opposite ways are one "Decision needed" item. MONETIZE is Worth a
  look, never Do this. `NO ACTION` is not a word the program says.
- **A raise in the queue never costs the page or the digest.** `assemble_queue`
  returns a `QueueUnavailable` (rendered as a named line, never as "nothing
  needs you"); the digest is still built, sent and its heartbeat pinged.
- **The convexity trigger queues no leg** (#564): it resolves to `ON_BREACH`,
  and the one item is the compliance breach. A leg's item comes from its own
  time and rally triggers.
- **The refresh heartbeat means usable prices arrived** (#541, #542): no
  policy, no chain, no rate or no held contract on the chain exits non-zero
  and does not ping.
- **Runs are per item key** (`roll:<structure tag, else the leg's id>`,
  `breach:<metric>`), never per label. The weekly snapshot's
  `roll_now_keys` feeds them; an item's weeks are the longest run, never the
  shortest.

**9c.6 (the ladder and the review) has shipped** (#474; design in
`docs/quarterly-operator.md`, "As built (9c.6)"; the operator's steps in
`docs/quarterly-review.md`). The rules:
- **A decision never changes a grade.** An accepted breach still reads FAIL;
  surfaces say "accepted <date>" beside it, from the queue's
  `accepted_on()`, never from their own reading of the record.
- **Where a breach stands is `analysis/breach_escalation.py`'s alone**, on
  the week count of `analysis/runs.py`. Re-arm rules 3 and 4 read weekly
  snapshots; the digest alone passes `this_week=True`, which adds the
  snapshot it is about to write, so it counts as a page will.
- **Reviews and decisions are written only by
  `ProgramState.record_review`** (confirm, mutate, journal, save), to
  `exports/history/decisions.jsonl`. A record that cannot be read accepts
  nothing and is said.
- **An `ips.yaml` key has no code default** unless it is a documented
  presentation constant.

**9c.5 (verdict first) has shipped** (#440, #473, #493, #495, #505, #515;
design in `docs/quarterly-operator.md`, "As built (9c.5)"). The rules:
- **A status word comes from `analysis/vocabulary.py`.** Print it with
  `say(member)`, never `.value`; give a new member a word, a level (or none,
  for a detail) and a gloss. A typed copy of one fails
  `tests/test_typed_words.py`, whose table of exceptions says why each stays. A new `StrEnum` is classified there or listed in
  `NOT_STATUS`. "—" is nothing to show; "not measured" is could not.
- **A panel's first line is its question, then the answer**
  (`app/panel_head.py`), read from what the panel goes on to detail, never
  worked out again. An answer never reads quieter than its data: a lot
  unpriced or a queue unbuilt is never "No", and old prices are said.
- **A new `/design` section goes in one of `page.py`'s two price-age
  tuples** (#554): its heading carries the old-prices mark, or it says why it
  needs none.
- **`/monitor` and `/design` start closed** below the queue and "Where the
  program stands". A browser test opens a section before reading it
  (`tests/test_app/conftest.py`'s `open_sections`).
- **The figures behind the pages** are `reporting/headline_numbers.py`'s alone
  (hedge gain, offset ratio, annual carry, realized cost, next roll). Since
  12b.1 `/monitor` shows them in zones 3 and 4, not as a strip of five.
- **`/monitor` is five zones** (12b.1): the queue, one line per item; five
  Tier-1 cards (`reporting/readings.tier_one`, each graded by its compliance
  row and never again) with a Tier-2 line; then Crash scenario, Positions and
  rolls and Data and health as closed disclosures with their answer showing.
  Every reading is read through one `reporting/page_readings.PageReadings`
  per request (#549), which `assemble_queue` and `build_headline_numbers`
  take; a new reading is a lazy method on it, never a second build.
- The **Sizing workbench is gone**: one rung of the Ladder composer.

**12b.2 (the digest in four zones) has shipped.** The rules:
- **The email is four zones; the rest is `reporting/weekly_report.py`'s
  `render_weekly_report_*`.** Zone 1 is the queue's one-line items
  (`queue_render.queue_lines_*`, built from `queue_line`, which `/monitor`
  calls too); zone 2 is `reporting/digest_glance.py`, reading the same
  `Reading`s as `/monitor`'s cards, so a digest line is never graded again;
  zone 3 is crossings, the material moves zone 2 does not carry
  (`SnapshotChange.carried_by` marks the ones it does) and the week's trades
  (`analysis/book_changes.trades_in_period`).
- **Week-over-week comes from the snapshot, with no new key.** A reading
  with no prior field is named once in a footnote ("No prior reading").
- **The job writes `exports/reports/weekly/report-<date>.html`/`.md` from the
  same build as the email**; the app serves it read-only at
  `/report/weekly/<date>` (`app/weekly_report_page.py`, name parsing in
  `reporting/report_files.py`) and never rebuilds one.
- **A zone that fails to build is a sentence, never a missed send or
  heartbeat** (`_guarded`). The core build (`build_program_report`, the crash
  reprice) is still unguarded on purpose (#364): a bad build writes nothing.
- **Four phone screens is a tested bound** (`tests/test_app/test_digest_phone.py`,
  390 px wide, the four cold-read states).

**B10 close-out PR 5 (the re-read's fixes) has shipped** (#644-#655, #616).
The rules:
- **There is no 30-day month and no stand-in policy.** The roll window is
  `roll_at_months_remaining` calendar months before each leg's own expiry
  (`clock.days_in_months_before`/`months_before`), and `NO_POLICY_MARKET_ENVIRONMENT`
  is deleted: with no `ips.yaml`, `assess_market_environment` reads nothing and
  the refresh job exits (4) before any fetch.
- **"Under N" is strict; an outer line reached is past.** Expiry, delta and
  gamma edges in `hedge_triggers` read the same in the reasons and the action
  list.
- **A Do-this item with no date says "Do now."** (a decision, "Decide now.";
  `by` stays `None`), and a run that began after the last weekly snapshot is
  "new since the last weekly digest".
- **`/health` names a fault by its exception type only** (the log has the text),
  and says `NOTHING CACHED` for an empty feed series: not the alarm's word.
- **The stored worst-roll word is one per reason** ("no positions", "all legs
  expired", "nothing priced"), never "N/A".
- **Jargon is glossed once**, in `analysis/vocabulary.TERMS`, which the digest
  footer and the pages' word key both read.

**Read `docs/part-x-coverage.md` before adding or moving a dashboard panel**
— it is the current handbook-item → surface map (mapping into the public
[deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook) repo,
by anchor rather than line number), and its "Conscious retirements" section
records what must *not* be re-added.

## Workflow expectations

- Use plan mode for non-trivial changes: propose file/function signatures and a plan
  before editing, and wait for approval.
- Make small, reviewable commits with conventional-commit messages.
- Read the relevant existing module before adding a sibling — match its style.
- Always create/checkout a feature branch before making changes; never commit directly to `main`
- **Keep `CHANGELOG.md` current**: a PR with a user- or operator-visible effect adds
  its entry under `## [Unreleased]` in the same PR, or says "no changelog entry: <why>"
  in the PR body. Never bump `pyproject.toml`'s version in an ordinary PR. A release is
  its own PR (rename `[Unreleased]`, bump the version, fix the links) followed by an
  annotated tag from `main` *before* any deploy — `docs/RELEASING.md` has the steps and
  `tests/test_changelog.py` fails if the newest heading and `pyproject.toml` disagree.
- **A change that needs a person to try it on real data carries its field test
  in the PR description**, under `## Field test`: a checklist, setup first, then
  one step per check saying what a pass looks like. It never goes in `docs/`: a
  per-change check is spent when the PR merges, and `docs/` is for what outlives
  one. (A check repeated on a schedule is a document in `docs/`: the recovery
  check in `docs/RUNBOOK.md` §14, the hedge review in
  `docs/quarterly-review.md`.) Run it on a scratch
  copy, never the live files. Results are recorded privately, in words, and never
  as a figure from the book (`SECURITY.md`), so the PR carries the steps and no
  results. A PR with nothing to field-test says `no field test: <why>`.
- Never push to a PR branch after it has merged: a squash-merge does not include late
  commits and the push recreates the branch on the remote (hit twice, #444 and #449).
  Check `gh pr view <n> --json state` immediately before pushing.

## Model & sub-agent usage

Match the model to the *step*, not the milestone — every task mixes cheap and
expensive work, so routing the whole task to one tier wastes the most on the parts
that need it least.

- **Haiku** — read-only and mechanical steps: the orient/inventory opener ("read X,
  report, wait"), verification, doc sweeps. Delegate these to the sub-agents below so
  raw file contents and command output stay out of the main thread's context.
- **Opus** — the judgment: plan-mode design decisions, API and UX shape, the session
  model. In Phase 2 the reasoning concentrates in **M2.1's compute-API design** and
  **M2.4 (the monitor)** — spend Opus there. **M2.3 (deploy)** and the cron/backup
  parts of **M2.6** are cheap; don't run Opus on them.
- **Sonnet** — well-specified implementation once the design is approved.

Sub-agents live in `.claude/agents/` — all Haiku, all read-only (they report, they
don't fix):

- **fast-processor** — quick lookups, symbol searches, module summaries. Use for the
  "orient" step so file contents don't fill the main context.
- **gate-runner** — the code gate: ruff, format, mypy, pytest, pylint. Use after an
  implementation step.
- **clockshift-runner** — runs the clock-shift determinism probe (the day-shift
  matrix plus the canary) and reports whether the run covered the ET-evening
  boundary window. Separate from gate-runner: the matrix is deliberately out of
  the commit gate (see the Makefile note) and runs the whole suite once per shift.
- **dash-smoke-runner** — the app/integration gate: brings the Dash app up headless
  and runs the app-level smoke / Playwright suite. Use after a UI step. Distinct from
  gate-runner — a green code gate does not imply the live app renders.
- **doc-sync-checker** — audits CLAUDE.md / README / `docs/implementation-plan.md`
  against the repo and flags drift (test counts, version, milestone status, dead
  references). Run before a milestone and after a merge.
- **secret-scanner** — scans the working tree for operational values that must not
  land in this public repo (see SECURITY.md's standing rule), and reads the branch's
  commit messages and the draft PR body too (#475). Run before any commit that
  touches config, ops scripts, or RUNBOOK/docs. The pattern-checkable half of the
  rule is `tests/test_public_repo_hygiene.py`, in the gate; the scanner is the half
  that needs judgment.
- **consumer-tracer** — maps every consumer of a symbol, config key, or file as a
  file:line inventory with a risk note per consumer. Use before any config-key
  removal, rename, or module retirement.
- **boot-wiring-checker** — traces a config key from its schema to the object
  that must hold it at runtime and reports WIRED / UNWIRED / ORPHAN /
  READ-ONLY-CONSUMER / DEFAULT-MASKED. Separate from consumer-tracer:
  consumer-tracer maps who *reads* a symbol, this asks who *sets* it during
  boot — #295 was a key with readers and no writer, which a consumer map alone
  makes look healthy. Run before shipping a new config key, and whenever a
  deployed surface is dead while its unit tests pass.
- **clock-fixture-auditor** — inventories every wall-clock seed in `tests/` and the
  package and classifies each as DRIFT / BOUNDARY-ONLY / INSTANT / PINNED-BOMB.
  Separate from consumer-tracer: it classifies ~330 sites by date-sensitivity, not
  by the removability of one symbol. Use before #321/#343-class fixture work.
- **policy-leak-checker** — after a panel or analysis change, confirms no threshold
  or decision boundary is hardcoded in view/analysis code instead of read from the
  IPS. Reports the literal and the IPS key that should own it.
- **blast-radius-auditor** — maps each rendering or sending surface (a page
  callback, panel builder, email job, health endpoint, cron entry point) to
  the builders it calls, checks whether each call is guarded, and reports
  ISOLATED / PAGE-FATAL / SEND-FATAL / SILENT — plus, critically, whether the
  failure also disables the thing that would have reported it: #364's digest
  raised while building its body and so never reached the send *or* the
  heartbeat ping, a dead-man's-switch that died with the program. Run before
  adding a panel, before shipping an error boundary, and whenever one defect
  took down more than one surface (#362–#364).
- **ci-run-inspector** — reads what a GitHub Actions run actually did without
  pulling its log into the main thread: per-step outcome and duration, the step
  that failed or hung, and whether the cause is the code or the infrastructure.
  Use for every CI check-status read.
- **reduction-auditor** — checks aggregations for information that gets
  destroyed or invented on the way to the reader: every `sum`, `max`/`min`,
  bucket assignment, group-by and scalar broadcast on a rendering or
  reporting path, reported LOSSY / INVALID / BROADCAST / DEGENERATE /
  FAITHFUL — e.g. #374's `_worst_roll_verdict` collapsing every
  `RollStatusRecord` to one severity word with no way back to which leg or
  why. Run before changing a table, a bucket scheme, a headline reduction,
  or any panel that shows one number standing for many.
- **runbook-auditor** — checks that the ops docs (`docs/RUNBOOK.md`, and the
  deploy, recovery, **install and setup** blocks in `README.md`/`QUICKSTART.md`/
  `CONTRIBUTING.md`) still describe the system that exists: every command,
  path, service name, env var and file reference resolved against the repo,
  the Dockerfile, `compose.yaml`, `pyproject.toml` and what CI runs (8f/W2:
  `poetry shell` and `--with dev` sat in the install blocks after Poetry 2,
  outside the old "deploy and recovery" brief),
  reported EXECUTABLE / STALE / NO-OP / MISSING-STEP / VERIFICATION-BLIND /
  UNVERIFIABLE — e.g. #386's `git pull` on a gitignored `config/ips.yaml`
  (a no-op) and a bare `curl .../health` that can't catch a config that
  failed to load (verification-blind). Run before a release, after any
  change to compose, the Dockerfile, a required config key, or a cron
  entry — and after any incident where an operator followed the docs and
  still got a broken system.
- **false-green-auditor** — checks whether a rendered verdict tells the
  truth about the number behind it: traces every status line, headline,
  badge or prose sentence on a surface that grades something for a reader
  back to the value it describes, reported FAITHFUL / MISLABELLED /
  OMITTED / UNGRADED / STALE-BLIND — e.g. #304's "attractive against the
  IPS 3-6x band" rendered for a reading several times its ceiling, where
  `policy-leak-checker` would have passed the same code because the band
  itself was read
  correctly. Use on any dashboard panel, digest, or health endpoint, and
  before closing any issue whose complaint is "the screen says fine and it
  isn't".
- **seam-finder** — maps intra-module coupling before a split: who calls
  whom, what shares module-level state, what clusters — and reports
  candidate seams with the cut cost of each (names crossing, how many
  private) and whether the cut would be CLEAN or CYCLIC. Answers "where
  does this file actually come apart?" rather than "where is the middle?";
  refuses to propose a `utils`/`helpers` grab-bag for what doesn't cluster.
  Run before splitting a large module, retiring half a package, or
  extracting a layer not yet split out — e.g. #312 (the matplotlib half of
  `visualization/`, now retired: the halves had zero import edges, so the
  answer was "nothing straddles"), #313 (a position-history layer). #308
  (`pages/design.py` → `pages/design/`) is the precedent: a per-panel
  seam, not the layout/callbacks one, because every id in the file is
  created by layout and referenced by a callback — see its close-out
  below.
- **agreement-auditor** — finds quantities the program computes more than
  once by different routes, with nothing asserting the answers match.
  Traces each quantity (a leg's value today, a verdict, an as-of date, a
  total) to every producer and reports SINGLE-SOURCE / DERIVED /
  PARALLEL-UNCHECKED / DIVERGENT / CONTRACT-ONLY. Different from
  `false-green-auditor` (grades a rendered sentence against the value
  behind it) and `reduction-auditor` (grades an aggregation's inputs and
  outputs) — this one grades the existence of a second code path and the
  absence of a referee between them. Run it whenever two surfaces show the
  same thing, before adding a second way to compute something that already
  exists, and whenever a bug report starts "same book, same instant, two
  answers" — e.g. Batch 8a.1's N1, where `/design`'s today-marks path and
  `/monitor`'s position detail priced the same tranche to zero and to a
  positive value respectively, with nothing comparing them.
- **pr-preflight** — checks a branch against the PR *process* rules this file
  and `docs/RELEASING.md` state, reporting PASS / FIX per line: not on `main`,
  PR not already merged (#444/#449), changelog entry or `no changelog entry:
  <why>`, close keywords matching the in-scope issue list exactly (a negated "Closes
  #n" still closes it), version untouched outside
  `release/*`, tests added versus pinned tests edited. Separate from
  `doc-sync-checker`: that audits whether the *docs* still describe the repo;
  this audits whether the *branch* followed the rules, a field test in the
  PR body and not in `docs/` among them. Run before opening a PR
  and before any push to a branch that has had one.
- **release-checker** — given `X.Y.Z`, walks `docs/RELEASING.md` "Cutting a
  release" and reports DONE / TODO / BLOCKED per step: changelog heading and
  links, version bump, `test_changelog`, the digest golden's `Running v…` line,
  merge, CI on the merge commit, annotated tag. Separate from
  `runbook-auditor`: that checks the ops docs are executable as written; this
  checks one release has actually been carried out, step by step. Run when
  cutting a release and before any deploy.
- **golden-diff-reporter** — runs a given pytest selection and reports each
  failing expectation as test · quantity · expected -> actual, no tracebacks,
  flagging separately any diff on a canonical book's *position* (strike,
  quantity, maturity, legs) as opposed to a sizing *output*. Separate from
  `gate-runner`: that runs the whole gate and reports pass/fail with the failing
  output; this runs a chosen selection and turns the failures into a diff. Run
  when a sizing, pricing or policy change is expected to move golden values
  (#436's accepted 0.1pp flip at the band floor is the standing example).
- **chain-match-reporter** — given a cached vendor option-chain payload (it
  never fetches) and a book copy, one row per leg: the matched symbol and root,
  bid/ask/mid, the
  vendor's iv beside the iv solved from the mid with this repo's own European
  engine at the book's rate and dividend yield, open interest, quote time, and
  flags (ZERO-BID, IV-ZERO, ABSENT, AMBIGUOUS). Never prints the payload.
  Separate from `agreement-auditor`: that finds two *code paths* computing one
  quantity; this compares two *numbers* for one contract (the vendor's and the
  engine's) on real data. Run it before building a feed on a vendor's chain and
  whenever a fetched quote and a hand-entered input might disagree (9b).
- **verdict-diff-reporter** — builds the program report for one book under two
  input sets or two IPS files, on a temporary copy, and tabulates only what
  changed (compliance rows and the overall, convexity and vega value and grade,
  each leg's roll action and date, the decision verdict, the digest headline) as
  FLIPPED / MOVED / SAME. Separate from `golden-diff-reporter`: that turns
  failing *test* expectations into a diff; this diffs the *verdicts an operator
  reads* across a change of input or policy, with no test involved. Run it before
  adopting a new source for a pricing input and before moving an IPS band.
- **vocabulary-auditor** — inventories every status word, badge, origin label
  and verdict on `/monitor`, `/design`, the digest and `/health`: its source
  enum or constant, the gloss a reader is given, and the level it is rolled up
  to; flags COLLISION (one word, two meanings) / SYNONYM (two words, one
  meaning) / ORPHAN (no source, no gloss, or never rendered). Nearest sibling
  is `false-green-auditor`: that grades whether one rendered verdict is true of
  the number behind it; this grades whether the words, taken together, can be
  told apart. Run before adding or renaming a status word or removing a state.
- **cold-reader** — reads **only** rendered page text (a headless dump of an
  invented book, or supplied PDFs), never source, works through a supplied
  checklist, and reports ANSWERED / GUESSED (why) / STUCK per step plus
  contradictions between surfaces. Nearest sibling is `vocabulary-auditor`:
  that reads source and can say why two words collide; this cannot, and
  reports only where a reader gets lost. It has no memory, on purpose. Run
  before shipping a wording or layout change and before a field test.
- **history-auditor** — given a **copy** of `exports/` (never the live one),
  replays V0 + P − R − V1 per period from the raw records and runs
  `reconcile_book` per lot: periods are RECONCILABLE / NOT / BASIS-CHANGE /
  GAP / DUPLICATE, lots MATCHED / ORPHAN FILL / UNSETTLED EXPIRY /
  SUPERSEDED. Nearest sibling is `agreement-auditor`: that reads code for two
  routes to one quantity; this reads records, and is one such referee on one
  history. It never writes and has no memory, since the copy is the live
  book: it reports in the session only. Run after recording or correcting a
  trade, after a conversion or restore, and before changing how realized
  carry is computed.
- **issue-triager** — given issue numbers, reads each body and checks `main` for
  the cited symbol, file or behaviour, reporting one line per issue: STILL-PRESENT
  (file:line) / FIXED-BY (commit or PR) / DUPLICATE-OF (#) / PARTLY-DONE / CAN'T-TELL.
  Use it before triage, before closing a batch, and when an issue names code that
  may have moved. Read-only on GitHub: it never comments, closes, edits or
  reopens; the operator decides what to close, on the evidence it reports. Read
  `main`, not the checkout, since the checkout may be on a feature branch.
- **format-auditor** — inventories every date, number and unit a reader meets on a
  rendering path (pages, panels, the digest, `/health` text) and reports each site
  THROUGH-FUNCTION / BYPASS / UNITLESS / AMBIGUOUS with file:line. Use it before
  adding a panel or digest line that shows a date or a figure, after changing a
  formatter, and when a reader cannot tell what a figure is a percentage of or as
  of when. Nearest sibling is `vocabulary-auditor`: that grades the words; this
  grades the units and the dates under them.
- **prose-auditor** — renders `tests/cold_read.py`'s four invented-book states
  and grades the sentences a reader meets on `/monitor`, `/design` and the digest
  against the eight style rules (or `docs/style-guide.md`, once it exists). Six
  rules are countable as classes: LONG (over 20 words; FAIL over 30) / REPEATED /
  UNROUNDED / BURIED-VERDICT / DOUBLE-NEGATIVE / COMPUTED-NAME; rules 5, 7 and 8
  get their own columns. Each hit carries the `file:line` that wrote it, as
  counts per surface and the worst lines. Use it before and after any wording or
  layout change and on every surface a PR touches. Nearest sibling is
  `format-auditor`: that grades whether a figure or date reaches the reader
  through the shared formatter with its unit; this grades the sentence around
  it, and how many digits the reader is given.

Since #349, `.gitignore` excludes `.claude/*` but un-ignores `!.claude/agents/`,
so the agent *definition files* are tracked and public — only `agent-memory/`
and `settings.local.json` stay gitignored, local-only state. **This section
stays the prose record of when to reach for which agent** — that's still worth
keeping current even though the files themselves are now versioned, because a
directory listing doesn't tell you which agent to run for which situation.
Keep it current if the agents change.
  