# Changelog

All notable changes to this project are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project uses [Semantic Versioning](https://semver.org/).

Entries are grouped by the milestone they actually shipped under
(`docs/implementation-plan.md`'s `M1.x`/`M2.x` numbering), not just by
conventional-commit type, since that's how the work happened and how a
milestone-level "what changed" question gets answered fastest. Each entry
cites the PR(s) it shipped in. Reconstructed from `git log` against the
`v0.4.0`–`v0.7.0` tags and `docs/implementation-plan.md`; pre-`v0.4.0`
history (`v0.3.0-correctness` and earlier — most of Phase 1, `M1.1`–`M1.5`)
predates this file and is not backfilled, to avoid a reconstruction that
drifts from what actually happened. See the `v*` git tags and their PR
history for that record instead.

## [Unreleased]

### Changed

- **The digest is four zones, and the rest is one link away (12b.2).** The
  email now holds the subject, "Does anything need doing?" (one line per
  item; a quiet week is one sentence), "The program at a glance" (the five
  readings and the market line, each with last week's reading beside it) and
  "What changed" (threshold crossings, material moves the glance does not
  carry, and the week's trades), then the footer. The glance reads the same
  functions as `/monitor`, so a card and its digest line cannot disagree. A
  reading the snapshot has no prior for says so once, in a footnote. On a
  phone the four zones are about two screens, and a browser test holds each
  state under four. Everything else (the sections, the roll table by leg, each
  item's full card) is the full report: the job writes
  `exports/reports/weekly/report-<date>.html` (and `.md`) from the same build
  as the email, and the app serves it read-only at `/report/weekly/<date>`.
  The link is built from `BIND_ADDR`, as the `/monitor` one is; with it unset
  the email names the file. The app never rebuilds a report, and a missing or
  unreadable file reads as a sentence. A zone that fails to build is replaced
  by a line saying so; the digest is still sent and its heartbeat pinged.
  The two new files ride the existing backup of `exports/`.
- **An efficiency that cannot be expressed is "not measured" (#640)**, and is
  written through `format_multiple`.
- **A row that could not be measured is headed "Not measured — <metric>"
  (#637)** in the program report, the digest and the full report, not
  "Recommended action".

- **`/monitor` is five zones (12b.1).** The action queue is one line per
  item (verdict, subject, date or cost, link), with the full card a click
  away. "Where the program stands" is five cards (carry, convexity, vega
  sufficiency, efficiency, net loss), each graded by its compliance row
  and by nothing else, and one line of market readings (VIX regime, skew,
  forward vol, price of protection, timing). Crash scenario, Positions and
  rolls (which holds the cost block) and Data and health (which holds the
  word key) are closed disclosures that say their answer first. The
  compliance strip and the five-number strip on `/monitor` are deleted;
  `/design` keeps its compliance panel. The wording of every panel moved
  was rewritten to `docs/style-guide.md`: long sentences are split and the
  repeats on `/monitor` are gone. A percentage under 10 now rounds to one
  place, so a 0.46% carry no longer reads "0%".
  A ratio or percentage is never shown rounded onto the edge it is graded
  against (an efficiency of 2.96 reads 2.96, not 3.0). The efficiency card
  says which side of its band it is on, and when a high ratio comes from a
  book short of convexity or vega it says so. "Efficiency" joins the word
  key. "n of m inside" counts only the readings graded; the rest are named
  as not measured.
- **One reading per request (#549).** `reporting/page_readings.PageReadings`
  builds the policy, compliance rows, roll records, hedge triggers,
  monetization plan, decision and scenario once, lazily, and the queue, the
  cards and the figures read it. `assemble_queue` and
  `build_headline_numbers` take it; the digest builds one too.

### Added

- **A style guide, and a registry for sentences (12a.1).**
  `docs/style-guide.md` holds the eight rules every page and the digest
  follow. `analysis/sentences.py` registers a sentence as a template whose
  blanks are typed (a status word, a sum of money, a date), so its length and
  its verdict-first order are tested without rendering a page, and a figure
  rounds by its kind and where it is read, never at the call site.
  `tests/test_prose_standard.py` counts the sentences each surface says
  twice, over the four cold-read states, and can only fall.

### Changed

**Not breaking:** words only. No grade, verdict, figure or file moves.

- **One glossary (#658).** The pages' word key and the digest's footer read
  one table, `TERMS`. "Days and sessions", "Delta" and "Mid" no longer match
  ordinary prose. New glosses: tenor, tranche, rung, gross, pp, net loss,
  vol shock, crash-skew basis, payoff-vs-premium multiple, GBM, VaR, CVaR,
  VIXCLS and DGS1 (#670), and "new this week" (#658).
- **One word for one thing (#658).** "outside policy" for a breach;
  "By <date>" for a date an item is due; "covering count"; "weekly digest";
  "Nothing needs you" in one spelling; "not measured" for a protection
  verdict nothing could read; "may be longer than shown". An undated Do-this
  item says "Decide now." (a decision) or "Do now." (a task), not "Due now.",
  which also named a leg at ROLL NOW and a review never held. A next roll
  that is due now (a leg at ROLL NOW, or an expired lot to settle) reads
  "now". The review form no longer reads the rendered string
  to decide whether a roll is due.
- **FAIR, CHEAP and EXPENSIVE say what they mean** beside "Price of
  protection now" (12a.1; the row's label settled in 12a.2, below).
- **One date for an acceptance (#665).** An accepted breach is "accepted
  until <date>": the day the next review is overdue. The checklist, the word
  key and the review form say it the same way.
- **Runway measures the nearest long put (#673)**, as the cliff panel does,
  and the Delta drift note names the trigger "Net delta vs target", as its
  row does.
- **LIVE, CACHED, STALE and STATIC say what they grade (#664):** a market
  reading. A priced chain's origin is Fetched or Last good. RUNBOOK section
  12 says the two can differ for one price.

### Changed (12r.2, readings that mean one thing)

**Not breaking:** words and one added `/health` key. No grade, verdict or file
moves; no `ips.yaml` key changes.

- **The delta-ratio target means one thing (#661).** One registered sentence
  says the share of the equity's delta the book keeps and the share the hedge
  offsets, and the deviation from target; the trigger reason, the queue and the
  glossary read it.
- **An outer line is not a policy limit (#671).** The trigger word's gloss,
  the panel and the queue item say a line reached is worth reviewing a
  rebalance, not a breach.
- **A decision says when to act (#677).** "Decide now; act by <date>." and a
  How line that is conditional on the choice, so no line reads as an order.
  The forecast roll date of a book that only holds is the same date on the
  Roll plan, the queue and the digest (#656).
- **Each breach row gives its start (#666, #678).** "since <date>, <Nth>
  week"; "new since the last weekly digest" or "new, no weekly digest yet"
  where that is what it is; "the first weekly digest on record" where the
  start is the oldest digest.
- **The pages state the feed-down limit (#663)**, and the Market data answer
  says when prices count as old. A market reading is stamped by its close
  (#669).
- **Act names the lots it trims (#662).** The trim lists each option lot and
  the contracts that come off it, and says the page does not work out its
  effect on convexity, vega or the net loss. A restructure says it cannot be
  costed when the chain prices no candidate.
- **The review shows what clearing an override does before Confirm (#674):**
  carry and convexity before and after, on a book priced without the override
  by the one grader, or that Confirm leaves the book unpriced. After Confirm
  the status no longer says the feed prices the book when it cannot.
- **Realized carry against model theta (#672):** where both marks are priced
  on one close and nothing was traded, the note says they should agree and why.
- **A roll's cash is totalled (#668):** paid, received and fees, and whether
  it was a cost; an uncaptured fee makes the total unmeasured. Shown in the
  cost lines, the digest's notes and the Book changes panel.
- **Referee tests (#657):** the digest's priced-close line and the feed alarm
  name their own ages; a lot's old-quote flag is read at render time with the
  same limit the count uses (a lot that crossed the limit after start now
  shows it); the page and the digest print one valuation-day line.
- **`/health` says what it grades (#675).** Each object carries a one-line
  `grades` string (`boot_wiring`'s is the sibling `boot_wiring_grades`, since
  that object is keyed by check name). The cache manifest says when it was
  written after the app started and a restart is needed to price on it. Nothing
  in the repo reads `/health` beyond `ok`, the status code and the `state` keys.
- **The cold-read brief records the override decision (#667)**, so the
  later reading checks can see which override was cleared.

### Changed (12a.2, formats)

**Not breaking:** wording and chart text only. No grade, verdict or file moves.

- **Chart ticks and hovers say their figures in words (#630).** Axes and
  hovers on the crash, distribution and stress charts read "$1.2M", "12%" and
  "3.0x", built server-side from the same formatters as the pages
  (`formatters/chart_text.py`); no chart carries a d3 `tickformat`.
- **Units come from the formatters (#628).** Trigger actions, the roll
  window, the VIX and percentile bands, the IV bounds, the position-aging
  windows and "net gain" no longer type a unit beside a number. The aging
  windows are calendar days to expiry, said so in the header.
- **One plural phrase (#631).** `plural_phrase` writes "1 lot", "2 lots" at
  every site that used "lot(s)". The format guard's storage list is two files.
- **"Price of protection now" keeps its name.** 12a.1 had renamed the
  row "Protection to buy now", which reads as an instruction beside
  "Market timing: BUY". The row says what protection costs; Market timing is
  the only answer to whether to buy. The old spelling is a retired word.
- **Format leftovers (#660):** an unmeasured carry share reads "not
  measured", not "0.00%"; the carry budget names its period; the skew window says "of 252 sessions".

### Removed (12a.2)

- **Console code with no product caller (#629, #448).** `SummaryMixin`,
  `OptionPortfolio.summary`, `evaluate_hedge_triggers`, `reporting/audit.py`,
  `PortfolioAction` and the unused colour and dataframe helpers. See
  `docs/part-x-coverage.md`.
- **The Monte Carlo cache (#448).** `OptionPortfolio.monte_carlo_results`,
  its three staleness fields and `run_monte_carlo_simulation`'s
  `persist_cache` parameter had no reader. A run returns its result and
  stores nothing. A Python API change; no saved file or page moves.

### Changed (12r.1, verdict moves)

**Not breaking:** no file, key or required name moves. **Two verdicts move**
(below), and each is said before it is built.

- **The VIX is read against the IPS band (#429).** "LOW / NORMAL / HIGH" cut
  the band at its quarters (VIX 20 and 30 on a 15-35 band), a cut neither the
  IPS nor the handbook states. The VIX now reads below, inside or above
  `vol_regime_low` to `vol_regime_high` themselves. **Two verdicts move:** the
  price of protection reads CHEAP only with the VIX below the band and
  EXPENSIVE only above it, so it reads FAIR more often (a VIX from 15 to 20 or
  from 30 to 35 on a 15-35 band moves); and the monetization vol-spike note
  fires only above the band. A snapshot written before this holds the old
  word, so the week that crosses it shows one crossing. The skew percentile
  keeps its own 30/70 cut.
- **The expired-leg note names every lot convexity leaves out (#635).** It
  named expired long puts only, though convexity prices the whole book, so an
  expired short put or call was out of the figure and out of the note.
- **Two readings that said a falsehood at an edge.** A book with no option lot
  says "no expiry to read" instead of a 999-day runway, and Position aging
  says "none" for the roll window only when no calendar month could fill it
  (#660).
- **One count of legs, in the roll plan and the ladder note (#635).** A
  structure's group header and its "Rolls as one structure with N other
  legs" now count the same legs (live, priced or not); the header left out a
  leg the chain cannot price. The ladder composer's "legs not live long puts"
  note counts the live book alone, not the larger of it and a ladder read
  earlier. `ProposedLadder.excluded_leg_count`, which only fed that
  comparison, is deleted.
- **Roll status carries no per-leg roll cost.** `estimated_roll_up_cost` and
  `roll_cost_gap` were computed for every leg and shown nowhere; the plan's
  target line is the one roll cost. The convexity column stays. #633 and #634
  were built in 5.0.0 and are pinned: a rally REVIEW over the convexity
  ceiling asks no roll, and a leg's verdict (and the snapshot's worst roll)
  is its time and rally triggers only.

### Removed (12r.1)

- `health.compute_vol_regime`, `VolRegime`, `VolRegimeBasis` and
  `VOL_REGIME_LOOKBACK_DAYS`: nothing called them. There is one VIX reading.
  `market_environment.vix_label_low_pct` and `_high_pct` stay required and are
  read by nothing until 12e deletes them.

## [5.1.0] - 2026-12-18

### Added

- **A policy still carrying the template's placeholders now says so
  (#459).** A `config/ips.yaml` copied from `config/ips.example.yaml` loaded
  without a word. Now, while any line of it still ends in a
  `# EXAMPLE VALUE` comment, every page's header and `/health`'s
  `boot_wiring.ips_loaded.detail` read "still carries EXAMPLE VALUE
  placeholders on N lines", with the count in `value.example_value_lines`, and
  `python -m deltadewa.ips_config --check` prints the same sentence. It is
  said, not alarmed: `status` stays `ok` and `--check` still exits 0. A
  file that is the template with only its name changed will show the line on
  every page until each value is confirmed and its comment deleted; the
  RUNBOOK (section 1) says how. No new IPS key.

### Changed

**Not breaking:** no file under `config/` or `exports/` needs converting, and
the only thing to expect after deploying is the line above.

- **RUNBOOK and install docs corrected (#456, #457, #458, #478, #498, #580).**
  Fill `.env`'s six email values before the first build: Compose checks them
  when it loads `compose.yaml`, for every command (§1, §7;
  `docker compose config -q` is the check). The manual backup run, §12's
  freshness check and the recipients file now have checks that fail when the
  step did nothing. §2 says what a healthy `exports/` is (owner `root`, mode
  `1775`; never `chown` it), root's crontab carries `PATH=`, and §4.1 names
  the origins a healthy first run can show. README, QUICKSTART and
  CONTRIBUTING install blocks match CI. Nothing in the app changed.

## [5.0.0] - 2026-12-10

**This is a major release.** It carries breaking changes, listed here so they
are read before deploying:

- **`config/ips.yaml` must be converted first** (#596, #587, #618; under
  "Changed"). **Before deploying, run `python -m deltadewa.upgrade_to_5` on
  `config/ips.yaml`** (RUNBOOK §9): without it the app will not start.
- **The position history takes only real numbers** (#596): a line with a
  number written as text, as true/false, or as a fraction where a whole
  number belongs is now unreadable, where 4.0.0 read it as a number. Run
  `history_cli check` before starting the app.
- **Four verdicts move** (#587), and **roll dates move by up to about four
  days** because the roll window now counts calendar months (#651). A leg can
  read ROLL BY or ROLL NOW a day or two earlier or later than on 4.x; nothing
  else about the verdict changes. Expect this on the first Monday email.
- **`/health` changed shape** (#647, #653, #655). A fault is named by its
  exception type only, not its message (a watcher that parses the message
  breaks); `feed.chain` and `feed.rate` gain `origin`; an empty cache reads
  `NOTHING CACHED`. The log keeps every message and traceback.
- **The refresh job exits (4) before fetching** when `ips.yaml` does not load
  (#651), where 4.x fell back to a stand-in policy.
- **The first weekly digest after deploy can show one extra "crossing" line**,
  because the stored worst-roll word is now one word per reason (#653).

**B10 is not met.** The cold re-read after close-out PR 5 left five checklist
steps guessed and several contradictions between surfaces. The operator chose
to release with those known and open: #661-#678, against #558; the record is
in `docs/implementation-plan.md`, "Cold read (B10 close-out re-read,
2026-12-10)".

### Added

- **`history_cli check` says when a period does not reconcile** (#603): a
  `PERIOD NOT RECONCILED` finding with the count and the first three periods,
  also on `/health`. It does not degrade anything or change an exit code.
  `history_cli status` now lists every such period, not only the latest.
- **A decision in the action queue is laid out as readings and choices**
  (#593): each broken limit as a row (reading, now, policy, needs), what each
  choice costs, and what happens if you choose none. The Quarterly review form
  lists every breach a decision names.
- **A time roll now has figures for the later expiry** (#585). When a tranche's
  time trigger has flagged it, the Roll plan, the action queue and the digest
  give the expiry it would move to (a listed standard monthly near the IPS
  entry tenor), the new strikes, the cost as held and at the count that covers
  the crash offset, and where the price came from. A figure that cannot be
  priced says why. Nothing extra is fetched and `ips.yaml` needs no new key.
  The Roll form names the later expiry beside **New maturity**.

### Changed

- **The re-read's fixes: every "Do this" says when, and the pages say what they
  mean** (#644-#655, #616; B10). Words, dates and one policy edge.
  - **"Due now."** An action-queue item that needs you and has no date says so
    (the decision, an unrecorded review, the restore-the-feed item). A run that
    began after the last weekly email reads "new since the last weekly email".
  - **One next roll.** The headline, the digest, the queue, the review form and
    the Roll plan name the same date and the same legs, and say so when two
    legs open their windows on one day. A leg is dated only by a window.
  - **The roll window is counted in calendar months** before each leg's own
    expiry, not 30 days a month. **A roll date moves by up to about four
    days**, so a leg can read ROLL BY a day or two earlier or later than on
    4.x. The aging panel states the windows in months.
  - **The exact edge is settled** (#616): "under N" days is strict for expiry,
    and a delta or gamma reading on its outer line counts as past it, in the
    reasons and in the action list.
  - **The digest and the pages agree**: the standing sentence names the rows
    that pass beside a FAIL; the first week's theta starts where the history
    does (the model theta figure moves for a history younger than a week);
    both say "Priced on the <session> close; counted from <day>"; a roll's cost
    is "as held", with the covering count named as a resize; the realized cost
    says how many changes to the book came after its mark; and a feed that is down says
    "the whole feed is N sessions old" in place of a per-lot "past the limit".
  - **A glossary on the pages**: `/monitor` and `/design`'s word key lists
    theta, vega, gamma, convexity, IV, chain, OTM, DTE and the rest beside the
    status words; the digest's footer reads the same table.
  - **Words**: `/health` says `NOTHING CACHED` for an empty feed series and
    carries each series' `origin`; a what-if reads "would pass" or "would
    fail"; "Price of protection now" names the market's price, apart from the
    carry budget; the digest stores a worst-roll word per reason instead of
    "N/A" (**a saved snapshot holding "N/A" costs the first digest after
    deploy one extra crossing line**); "trailing 5 years" replaces "trailing
    5y"; a loss reads "loses $X".
  - **`/health` names a fault by its exception type only** (`OSError`), not its
    message; the log keeps the message and the traceback. **Breaking for a
    watcher that parses the message.**
  - **No stand-in policy**: with no `ips.yaml` the refresh job exits (4) before
    fetching anything, and the pages grade no market reading.
  - **The cold-read harness** pins one instant, dates the published yield and
    writes the operator's brief; the browser tests wait on the page, not the
    clock (#645, #654).

- **The vocabulary registry: a status word is printed once, through `say()`**
  (decision 12 of the B10 close-out; #558). No verdict, grade or level moves;
  the words do, and one `/health` value (below) with them. The queue's breach
  words ("Decision needed", "outside policy", "accepted"), the Market data panel's origins, the header's and digest's
  quality words, the efficiency verdict, PASS / FAIL / INCOMPLETE and the
  digest's regime, term-shape and hedge-cost words now come from
  `analysis/vocabulary.py`, and `tests/test_typed_words.py` fails a new typed
  copy. What a reader will notice:
  - **A breach past its act-by date says so**: "past your act-by date" on the
    queue's decision note and the review form (it had never printed). The
    "act" and "amend" states now read differently ("act, as you decided" and
    "amend, as you decided"; both had read "as you decided").
  - **`NO MARK`** is its own history condition (trades recorded and no weekly
    mark at all); `LOST` keeps meaning a file with fewer records than the last
    digest counted. Both degrade `/health` and queue a Do this item, as before;
    RUNBOOK §12 says the remedy for each.
  - **"no limit set"** beside a spread or open interest when `ips.yaml` has no
    liquidity line (the cell was blank).
  - **One word each:** "not measured" for a lot's label (was "not priced" in
    the positions table and the Book panel); "N sessions old" for a price's age
    (the header and the alarm said "behind"); "not fully checked" for a
    reading that could not be read; "outside policy" (was "out of policy");
    PASS and FAIL for the carry budget (was "within budget" and "over budget");
    one phrase for a stale quote ("a quote 7 sessions old, past the limit of
    5"); "old readings" for market data past its time; "Trading cost now" for
    what acting costs (was "Costs"); "Not checked yet" for a record shorter than
    a year (was "Not graded yet", a word the registry's own test forbids).
  - **The digest's footer glossary** lists each status word that digest
    printed, with the registry's gloss, so it cannot fall behind. RUNBOOK §12
    glosses `/health`'s words.
  - **`/health`'s `feed.chain` and `feed.rate`** say `PRICING FEED DOWN` where
    nothing is cached (they said `UNAVAILABLE`); `market_data.series` keeps its
    market-quality words.
  - "oldest series: vix_term_structure" names the reading in words.
- **The format pass: one route to "%", "pp" and "days", and the program's
  zone for every instant** (decision 11 of the B10 close-out; #558). Words and
  units only: no verdict, grade or figure moves. A move between two
  percentages reads "pp" (the digest's "What changed" had printed "%": crash
  convexity and rally since entry, the SKEW percentile with its window), the
  VIX move says vol points, and the delta-ratio and nearer-the-money lines say
  pp. One function writes "%" (`format_pct`); the convexity, carry and
  net-loss readings keep their precision and call it, and a roll or recheck
  sentence now says what a convexity figure is of ("of book"). One band form
  reads "10–20% of book" on the convexity and vega rows alike (the vega row had
  read "1.5%–4.0%"). The roll window reads "inside the roll window (opens at
  180 days)". Every instant in the header, `/health`, the book picker, the
  digest's backup caveat and the priced-close line is in `program.timezone`,
  where each had used New York; `describe_stamp` has no default zone. Days,
  years, vol points, hours and plurals (legs, lots, sessions, cache entries)
  come from the formatters; the ladder's efficiency multiple reads to two
  places as `/monitor`'s does. `tests/test_reader_formats.py` gains rule D (no
  unit typed beside a number), which starts at zero.
- **One format for every date and figure a reader meets** (#594, #584). A date
  reads "6 Dec 2026" on `/monitor`, `/design`, the digest, `/health`'s text and
  the history command's output; a percentage says what it is a percentage of
  ("2.8% of notional"); money leads with its sign ("-$1,234") and says what it
  is per ("$12,300 a year", "$ per vol point"); an index level has no dollar
  mark; "days" are calendar days and "sessions" trading days (the legend says
  so once). Hedge efficiency reads as a multiple ("8.1×"), never as dollars,
  and the digest's "Payoff ratio at crash" is now named the payoff-vs-premium
  multiple, so the three ratios each have one name. A position's value is
  labelled "Model value", with a note that it is the engine's price and not
  mid × 100 × contracts. A decision that "holds until" a review says the due
  date and the grace period that follows it. The digest's figure sections each
  say the close they are priced on. Stored values, form inputs, filenames and
  `/health`'s JSON keep ISO. No verdict, grade or figure moves.
  `tests/test_reader_formats.py` keeps a new site from going round the
  formatters. `deltadewa/app/format.py` is gone.
- **Only the action queue says how urgent anything is** (#583). Roll status,
  Hedge rebalance triggers, `/monitor`'s Decisions and the digest's roll table
  no longer show their own verdict badges or action lists: a leg shows the
  roll plan's action, and a trigger row shows its reading, its band and the
  queue item that acts on it. Roll status dropped its book-level convexity and
  roll-cost columns (the Compliance row and the Roll plan say those), and the
  trigger panel its Expiry row. No verdict, grade or figure moves. The theta
  row no longer shows its two `triggers.theta_cost_*` lines; the carry budget
  is the line it is read against.
- **ON BREACH now reads ROLL IF ADDING** (#592), with the shortfall, its
  `ips.yaml` key and the queue item whose decision it waits on.
- **A page's answer counts the queue's items** (#593), such as "Yes: 1
  decision and 2 tasks". The digest subject still names the top item.
- **Item titles say what is wrong with the hedge** ("costs more than the
  budget allows") and no longer carry a week count; "1st week" reads "new this
  week".
- **Breaking: the position history takes only real numbers** (#596). A fill,
  edit or mark with a number written as text or as true/false, or a fraction
  where a whole number belongs, is now an unreadable line. 4.0.0 read it as a
  number. The program never wrote one, and a record the reader would refuse
  is no longer written. **Before deploying:** build the new image, run
  `history_cli check`, and do not start the app if it names an unreadable
  line. The one-time converter is not written yet (#618).
- **Breaking: eleven `ips.yaml` keys have no code default, and the theta
  bands are gone** (#587). Required now, by name, under `convexity:`:
  `crash_vol_shock`, `skew_steepening`, `skew_reference_delta`,
  `crash_floor_reported` (a real true/false), `efficiency_min_ratio` and
  `efficiency_max_ratio` (above zero); and under `triggers:`:
  `target_delta_ratio_pct`, `expiry_urgent_days`, `expiry_soon_days`,
  `gamma_drift_moderate_pct` and `gamma_drift_high_pct`. A file missing one is
  refused, naming it; `ips_config --check` lists every missing one at once.
  `triggers.theta_cost_excellent_pct` and `theta_cost_acceptable_pct` are
  removed (the file is refused while it carries them): they fed a status no
  page printed, and the carry budget is the only theta policy. The theta row
  on `/design` keeps its figure; it says "not measured" when the book cannot
  express it. `HedgeTriggerThresholds` takes every value from the IPS, and
  `default_crash_shock()` is deleted, so the crash scenario table prices
  nothing without an IPS. **`python -m deltadewa.upgrade_to_5`** (a dry run
  until `--write`) adds each missing key with the value 4.x was running on,
  so nothing moves, removes the two theta lines, backs the file up first and
  loads the result; it prints key names and counts, never a value. The shipped
  `ips.example.yaml` carries `skew_steepening` at a value that is not the one
  4.x ran on when the key was omitted; the converter writes the old value.
  `deltadewa/upgrade_to_4.py` is deleted (the `v4.0.0` tag holds it).
- **Breaking: four verdicts move** (#587, decision 10 of 9e). Nothing else
  that a reader sees changes meaning, but a leg, a count or a digest line you
  read last week can read differently:
  - **A rally review rolls strikes up only below the convexity floor.** With
    crash convexity over the band's ceiling the target is not short, so the
    leg gets no roll action from the rally trigger and says why; the excess is
    a compliance breach, which the action queue asks about.
  - **A leg's verdict no longer takes the book's convexity trigger.** A
    shortfall alone reads HOLD for every leg (it read ROLL, and over the
    ceiling MONITOR). The shortfall is still decided once, as the one
    breach, and still shows in the status table.
  - **Roll status no longer counts a short put that only the shortfall
    graded.** A short put graded by its own time or rally trigger is still
    counted.
  - **The digest prints the worst leg's plan action.** "Worst roll verdict:
    MONITOR → ROLL" is now "Worst leg's plan action: HOLD → ROLL NOW (leg,
    reason)", and "no plan action" for a leg the plan makes no
    recommendation for. The first digest after the upgrade may show one
    crossing for a leg whose verdict changed under the move above. The stored
    snapshot fields are unchanged.
- **`ips_config --check` no longer calls a key the app reads "ignored"**
  (#543). A key the loader reads is known whether or not the shipped example
  carries it uncommented; a key nothing reads still warns.

### Fixed

- **Cold-read fixes: the pages say what they mean, and no number or grade
  moves** (#558). Words and the test harness only.
  - "At the next roll" names the roll and its date, from the same source as
    the headline's next-roll countdown (`find_next_roll`), and the review
    form's Act-by help gives that date.
  - A grouped breach says how long it has stood once: "both readings have
    stood since <date>", or, where the rows differ, which is the oldest.
  - An Act choice leads with what it costs now; a trigger's How reads "If you
    rebalance, ...", still Worth a look.
  - `/health`'s manifest age, the saved book's `exported_at` and the
    manifest's `written_at` come from `clock.program_now`, the program's one
    clock (stored format unchanged).
  - A stale quote on a lot says its age against the limit ("quote 8 sessions
    old (limit 3)"); RUNBOOK §12 says what `lots_on_old_quotes` counts.
  - The realized cost names its basis (value lost between weekly marks, with
    trades recorded, before monetization). "Not graded yet" leads its
    sentence. FAIL's gloss says "once accepted, listed quietly".
  - Confirming a review says each override cleared and that the feed prices
    the book again. The form glosses Keep, Leave it (not renewed), Decide
    later and Revisit if. PRICING FEED DOWN has a row in the word key. The
    header's market line gives the as-of date and the refresh, not a quality
    word.
  - `tests/cold_read.py` writes each state's `published-yield.txt` and types
    the next roll's date for Act.

- **After midnight New York, an expiry-day lot reads the same everywhere
  without a restart** (#578). A process that outlives midnight now prices the
  book on the new program day (the prices are still the ones read at start),
  so the roll records, the Roll plan, `/monitor`'s Decisions, aging, the
  next-roll headline and the cliff all judge expiry on the day the queue
  does. Before, the queue said Settle while those said ROLL NOW until the
  nightly restart.
- **A page and the digest count a breach's weeks the same, whatever days the
  history was written on** (#581). The live reading is counted at the
  reader's day and nothing else, so a snapshot from a digest run by hand or
  with `--as-of` cannot make a page keep one set of snapshots and the digest
  another. A pass a few days before a newer snapshot is no longer skipped on
  a page, so a breach it had ended is no longer counted as longer than it is.
- **Sizing and the net-loss row ask for the same hedge at any beta** (#582).
  The drawdown tolerance is a share of the book's actual value, as the row
  reads it, so the crash offset sizing covers is `book * (beta * crash -
  tolerance)`, not `beta * book * (crash - tolerance)`. At beta 1 nothing
  moves; at another beta the Strike candidates, the Ladder composer and the
  roll target ask for more hedge above 1 and less below it (and none where
  the beta-scaled crash is already inside the tolerance). The gross-payoff
  basis (#436) still leaves a ladder sized exactly to the offset just under it
  net of premium.
- **With no underlying, the crash explorer says the net is not measured**
  (#591), as the net-loss row does. It used to show the hedge's gain alone as
  "net", described as hedge and underlying together. The headline still says
  what the hedge gains; the net figure and the chart's net line are blank.
- **The spot/vol grid leaves out expired lots, as the crash figures do**
  (#590). A put that expired before the fall no longer adds a gain it can no
  longer pay to the grid's P&L, and its value is out of the baseline too. The
  panel names the lots it left out. A lot that expires between today and the
  days-forward date is still priced: it is held until then.
- **Monetization says there is no long put, not that an entry price is
  missing** (#589). A book holding no long put now has its own basis and its
  own sentence on `/monitor`, `/design` and the digest; a long put without an
  entry price still says so.
- **A book that earns theta no longer reads FAIL on carry** (#588). The budget
  is written against net carry, short legs included, so a net gain spends
  nothing: the row passes, says it earns the figure, asks for no trim and
  queues nothing. The digest says how the net came about (what the long legs
  cost and the short legs earn). `CarryTrim`'s gain branch is gone.
  The digest's carry figures follow: a week that earned theta adds nothing
  to "Carry cost this period" or the running total, the annual drag reads
  `0.00% of notional a year` (never a minus sign on nothing) or not measured
  with no underlying, the row says `earns <x> a year, spends nothing`, and
  the rows say "a year". The hedge-efficiency ratio is not measured for a
  book that spends nothing, where it used to grade the gain as a cost.
- **One carry denominator, and zero notional is not measured** (#607). The
  theta row and the realized-cost gauge are both a share of notional a year
  (the underlying's size times spot), said in those words beside each figure;
  the gauge's rate is taken on each period's own starting notional. A book
  with no underlying read 0.00% and within budget on the row: it now reads
  not measured, and the section cannot read PASS. The two shipped IPS files
  say what the budget is a share of.
- **An unmeasured row in the Ladder composer's scorecard says why in text**
  (#533), under the table, and not only in a badge's hover title, which a
  touch screen and a printout lose.
- **A jump to a section lands clear of the sticky header** (#609): every
  anchor carries a `scroll-margin-top` sized to the header, which grows with
  its notices. CSS only.
- **Realized cost says how old its marks' prices were, in sessions** (#572).
  `/monitor` now says it, and the digest says it of the start mark as well as
  the end. A mark past `pricing_feed.feed_down_after_sessions` is said beside
  the figure, and a mark that recorded no age says so.
- **A re-pricing across a mark that could not price the lot is named** (#606).
  Each lot is compared with the last earlier mark that priced it, not only
  the one just before.
- **Cost since inception is shown when its two end marks price every lot**
  (#605). A lot unpriced at a mark between them no longer reads the whole span
  as not measured: the figure is exact, and `/monitor` and the digest say
  which mark has the gap and that the periods either side of it are not
  measured.
- **A structure's roll cost says when it is not the whole structure** (#570).
  With a leg nothing prices, no netted cost is shown and the leg is named. An
  expired leg is neither the one the roll is built around nor part of the cost,
  and the Roll plan says to settle it first. Each long leg's row shows its own
  target strike.
- **The queue's convexity runway belongs to a named put** (#576). It folds
  into a roll item only when that item holds the put it was measured from, and
  otherwise stands alone and names it. A put that has expired and not been
  settled is no longer measured from.
- **"Do any legs need rolling?" is never "No." with crash convexity
  unmeasured** (#577). With no underlying holding recorded, `/monitor` and the
  Roll plan say convexity was not measured, and why.
- **A trade form whose save fails redraws and says what was written** (#573).
  Close, Settle, Roll, Group, Ungroup and Correct show the book as it now
  stands, and say the change was not saved and whether the history records it,
  so it is not entered twice.
- **A roll item's week count follows its lots** (#571). Grouping, ungrouping
  or retagging no longer restarts it, and a recorded roll ends it: the new
  lots start their own. A week saved by an earlier release holds only the tag,
  so after a later ungroup or retag the item says its count may be longer.
- **`history_cli status` names a damaged history line instead of ending in a
  traceback** (#598). It prints the file and line, says to restore from the
  backup, and exits `20`.
- **`/health` no longer fails on a refresh manifest whose time has no
  offset** (#597). It is read as UTC.
- **"Correct a recorded trade" says when it cannot list the trades** (#595).
  With a history file that does not read, it names the file instead of
  showing an empty list.
- **The history check no longer reads in the middle of a write** (#599).
  `/health`, `history_cli check` and the backup's check wait for an append
  to finish, so a healthy history does not read as damaged.
- **A check for lost history records that could not run now says so** (#602).
  With no weekly snapshot to compare with, `/health`, `history_cli check`
  and the line beside the queue say "cannot check for lost records". No
  grade moves and the backup still runs.
- **`history_cli status` and `check` agree** (#608). `status` ends with
  `check`'s findings and exit code. It and the digest say the lots reconcile
  only when the history is whole: no file damaged, lost records checked for,
  and every lot explained. `status` used to exit `0` whatever it found; it
  now exits `10` or `20` where `check` does.
- **Position aging and roll status turn on the same day** (#579). With a roll
  window that is not a whole number of days, aging could read "inside the
  roll window" a day after the roll table stopped saying ROLL.
- **A roll window or review edge that falls on a whole day includes that day**
  (#579). With some `ips.yaml` values, floating-point error graded the leg on
  the edge a day late.
- **RUNBOOK: the deploy checks the position history before cutover**
  (#596). §4 runs `history_cli check` on the new image before `up -d`.
  §6.1 says what to do when a trade form says "Not saved", and how the
  later expiry is chosen. The check's exit codes are corrected: `0` can
  still print a finding, and `10` includes a lot the history does not
  explain.

## [4.0.0] - 2026-12-06

Roll readiness: a spread already held can be recorded as a spread, and a
mistyped trade can be fixed.

**Breaking: saved books and weekly snapshots are converted once**, with
`python -m deltadewa.upgrade_to_4 --write` (RUNBOOK §9, "Upgrading 3.x to
4.0.0"; without `--write` it is a dry run that changes nothing), before the
first digest. **`ips.yaml` needs a new `history:` section** with
`mark_late_after_days` (RUNBOOK §9, step 1a); it does not load without it.
**Going back to 3.0.0**
is in the same section, and is safe only before the first change under 4.0.0
(a trade, an override, a grouping or correction, a review or a weekly mark):
3.0.0 cannot read a position history that holds a grouping, or a correction
of a strike, expiry or quantity.

A convexity shortfall is one thing to do, and the refresh job fails when it
brought no usable prices.

The drawdown tolerance is graded, an override says why, and the wording a
first-time reader stumbled on is fixed.

**Before deploying:** the first digest and `/monitor` grade a fourth compliance
row, which can add a breach to decide at the next review.

**Before deploying:** the refresh heartbeat can now go overdue where it stayed
green. A night with no chain or no rate, a missing `MARKETDATA_TOKEN`, or an
`ips.yaml` that does not load exits `4` without a ping, and a chain listing
none of the held contracts exits `5` (RUNBOOK §11, §13). The crontab line
needs no change, but root's crontab must set `PATH` so that it reaches
`docker`: the nightly backup now runs its history check in the `jobs`
container (RUNBOOK §9, §13).

### Added

- **A fourth compliance row: the book's net loss in the IPS crash**, against
  `drawdown.max_tolerance_pct`, the key sizing already targets. The underlying's
  loss times beta, less the hedge's gain, as a share of the book. It is on the
  strip, in the digest, the queue, the breach ladder and the review. A book
  over it is asked to add to the hedge. No new policy key (#547).
- **The position history is graded** (#445). `/health`, the action queue
  and so the digest's subject say when a history file is unreadable, has
  lost records, holds one twice, cannot explain a lot, or has missed its
  weekly mark; a past gap and a history not yet started are said and do not
  alarm. The weekly snapshot counts the records it saw, so a lost record is
  seen. `history_cli check` grades it from the command line.
- **The nightly backup checks the position history first** (#445). A
  damaged history, or a check that could not run, keeps the last good
  archive and does not ping the backup heartbeat. `history_cli check` exits
  `0` whole, `10` whole but something is said, `20` damaged; any other code
  counts as unchecked, so a crash never passes for whole. Root's crontab
  line needs no change, but root's `PATH` must reach `docker`; the check runs
  in the `jobs` container (RUNBOOK §9, §13).
- **A missing week is counted and said** (#548): "5th week, 1 not
  recorded", where a skipped digest used to restart or shorten a count.
  "What changed" says how many weeks back it compares when that is more than
  one. A weekly snapshot that cannot be read is named beside the queue, on
  both pages and in the digest, and in `/health` (said, not alarmed): before,
  it was only a line in the log. The snapshot's record counts are a
  high-water mark, so a lost file is named every week and not once.
- **What the program has cost since inception, said once** (#447, #566).
  `/monitor`'s "Realized cost since inception", digest section 1 and
  section 4 read one function: gross realized carry from the opening mark to
  the latest, on model marks, which reads no price today, so a lot unpriced
  now no longer hides it. Every change of pricing source anywhere in the
  span is named beside the figure (lot, from, to, which mark), including a
  flip and back and a lot opened mid-span, where before only the two end
  marks were compared. A change of mark basis starts the figure again from
  that date and says so. Under it, `/monitor` and the digest print the figure
  against the carry budget: ungraded, and saying so, until the record covers a
  year; never a second compliance row or a queue item.
- **Digest section 4 says what the history knows** (#488). Every reason a
  span cannot be reconciled is listed, grouped by kind, where five were
  listed and the rest counted. A lot the history cannot explain against the
  saved book is named, from the same check as `/health`. A closing mark on a
  close from an earlier session says how old. A span that ties says so, once,
  and only when the check ran and found nothing.
- **A carry breach says how big a trim**: the theta a year above budget, and
  the equal cut to every option lot that would clear it; its effect on
  convexity, vega and net loss is said to be not worked out (#556).

- **Group lots into a structure** on `/design`'s Positions table, and ungroup
  them, with no cash recorded. The Roll form then offers the spread as one
  structure and the Roll plan nets its cost; before this, two untagged legs
  were two single lots (#565).
- **Correct a recorded trade** under Book changes: price, fees, date, note and a
  close's reason, plus an opening trade's strike, expiry and quantity until the
  next weekly mark. The original stays, shown as superseded, and realized carry
  uses the correction. The review names each period that would stop reconciling
  or whose figures would change. A lot removed with Remove still cannot be turned into a
  close (#487).

### Changed

- **Breaking: a new required policy key, `history.mark_late_after_days`**:
  how old the newest weekly mark may be before it is late (#445).
- **A change of pricing source is not a reconciliation break.** A lot priced
  from its fill price at one mark and from the feed at the next is named as a
  re-pricing, with part of the figure being that and not carry, but the period
  still reads as reconciled when every fill and fee ties. It was counted as a
  reason it "cannot be reconciled", which a reader could not tell from a
  missing fee (#566).
- **Only `history_cli init` starts the position history** (#445). The
  weekly digest and `history_cli mark` used to start one when they found no
  marks, so a lost `marks.jsonl` silently restarted the history; they now
  take no mark and say to run `init`.
- **Breaking: an override needs a reason.** The `/design` form asks for it,
  and the header, Market data row, digest and Quarterly review say it.
  `/health` does not. An override saved before gets "not recorded"; a YAML
  export that holds an override is not converted and will not import until you
  add a `reason:` line to it by hand (RUNBOOK §9).
- **Breaking: the weekly snapshot's `first_as_of` is now `carry_since`**, the
  day the carry total starts. The digest's "Cumulative carry cost since" date
  was the first run's, although the total covered the days before it (#555).
- Where market timing and entry timing differ, one line says which governs:
  market timing says whether to buy, entry timing only how. It replaces the
  digest's "Entry-timing recommendation" and the two answers on `/design`.
- Wording from the cold read (#557): the delta rebalance says buy or sell;
  the current hedge gain and payoff ratio say long puts only; the VIX and term
  steps are in plain words and say they change no dated roll; the "Jump to"
  lists link the action queue and the Quarterly review; the review says where
  the dividend yield is published; a session age says what it counts to.
- A roll window that opens on a closed day now reads "ROLL BY" the last session
  before it, the date the queue is due by, and says the opening day is closed.
  The label no longer names the first trading day after.
- Wording from the second cold read: a breach item holding several rows says
  which way they all go and which row's week count may be short; the roll
  panels say keeping the expiry does not answer a time trigger; the word key
  explains the week count and PRICING FEED DOWN; "Theta cost is high" replaces
  "Hedge cost is high"; the hedge-value tooltip no longer says long puts only.

- **A book-level crash-convexity shortfall is one queue item**, the breach
  decision, which points to the Roll plan. It is no longer a ROLL NOW on every
  long put (#564). A leg that only the shortfall asks about reads the new
  action **ON BREACH** on the Roll plan, the Roll status table, `/monitor` and
  the digest, and does not make the next roll date "due now". Trigger
  readings, targets, costs and compliance grades are unchanged.
- A leg's own queue item comes from its own time and rally triggers: a leg in
  the review buffer reads ROLL BY its date even with convexity below the band.
  A rally in its review band with convexity below still reads ROLL NOW, which
  is that rule's own condition (#567).
- A roll window opening on a weekend or holiday reads ROLL BY until its first
  trading day, then ROLL NOW (#567).
- A short leg is queued only for its own time or rally trigger.
- `/monitor` and the Roll plan answer "Do any legs need rolling?" the same way
  when only the convexity shortfall asks, instead of `/monitor` saying "No".
- Import takes the file chosen last, shows its name, refuses an unsupported
  type when chosen, and reports which file it read and how many lots (#502).
- The Roll plan says which expiry and how many contracts its target strike and
  roll-up cost assume, each leg's new strike in a structure, and that a later
  expiry's cost is not worked out; the Roll status table says the same (#556, in
  part). A structure with no long put no longer says a netted cost covers it.
- The Roll form shows the plan's target strike beside each new-strike field,
  which stays empty (#491).
- Close, Settle, Roll and Import report beside their own buttons (#499, #503).
  "Whole lot" with no lot chosen says so, and an import failure names the file,
  never a server path.
- Close's field is labelled "Closing price per share", and a roll review's
  package net says it is not saved and that + is cash received (#500).

### Fixed

- `/monitor`'s cost panel prints carry at the compliance strip's two decimals
  (#545), and the crash chart's legend no longer covers the offset-ratio axis
  (#552). The Decisions bars' labels no longer overlap, now checked in a
  browser (#546).
- The clock-shift probe no longer fails inside a daylight-saving window (#528).
- A weekly snapshot with a field of the wrong type is skipped, as an
  unreadable one is, instead of failing the digest (#548); a comparison
  that fails is said, not read as a quiet week.
- The daily chain record writes nothing for a session with no rows, where it
  could write a lone newline (#534).
- `history_cli init` refuses when the last weekly snapshot counted marks that
  `marks.jsonl` no longer holds, so a lost file cannot be restarted by
  running it again (#445). A weekly digest whose history directory cannot be
  read is still sent.

- The refresh job no longer reports success, or pings its heartbeat, when
  `ips.yaml` did not load or the chain or rate was not fetched (exit `4`,
  #541), or when the chain it fetched lists none of the held, unexpired
  contracts (exit `5`, #542). Some missing is a warning with the count.
- Import no longer re-reads an earlier upload after a server file is chosen
  (#501).
- Realized carry: a trade whose date puts its cash and its lot on different
  sides of a weekly mark now marks the periods on both sides as not
  reconcilable; one side could read clean (#487).

### Removed

- **`calculate_hedge_success_pct`**, the crash-payoff proxy for the hedge-success
  gauge, which nothing used. Part IX judges a program on its budget, its
  convexity and its rules, never on a modelled crash P&L against carry; the
  realized figure against the carry budget replaces it (#447).
- **The one-time 2.x converter, `deltadewa.upgrade_to_3`.** The host is
  converted. The `v3.0.0` tag holds it; a 2.x backup is converted with that
  tag first (RUNBOOK §9).

- `ProgramState.roll_position`, which nothing called (#490).

## [3.0.0] - 2026-12-04

**Breaking:** `config/ips.yaml` has to be edited and the saved files
converted before this version is deployed: RUNBOOK §9, "Upgrading 2.x to
3.0.0".

Part A of the quarterly-operator design (`docs/quarterly-operator.md`): the
pricing feed prices the program. Part B's first step, 9c.4: one action queue
says what needs doing, on both pages and in the digest, and its headline is
the digest's subject. Its second, 9c.5: verdict first, one set of words, and
quieter default pages. Its third, 9c.6: a standing breach asks for a recorded
decision, a quarterly review records it, and the last policy values move into
`ips.yaml`. 9c.7 corrects the review's checklist.

### Old prices said where they are read (#554)

- With old prices (the feed down, or a lot on an old quote or fill), every
  `/design` section worked out on them now says so beside its heading, and
  `/monitor`'s "Do any legs need rolling?" and "What is held?" answers say it
  too. Before, only the header, the queue and the graded verdicts did. No
  figure or verdict changed.

### The quarterly checklist after a cold read (9c.7)

- `docs/quarterly-review.md` now says what to do with an item that has no
  date, what "(3rd week)" means, what to type for a breach, what to do when
  the published dividend yield cannot be found or realized cost is not yet
  measurable, and what stays in the queue after the confirm.
- The Roll plan's heading over a spread no longer reads as a roll being asked
  for: it says the legs roll together and gives the target and net cost "if
  rolled today". No figure or verdict changed.

### Breach decisions, the quarterly review, policy without code defaults (9c.6)

- **A standing breach asks for a decision.** After
  `breach_escalation.decision_needed_after_weeks` weekly digests (at once for
  two breaches pulling opposite ways) the queue says "Decision needed" and
  offers three choices: act by a date, amend the band, or accept it. An
  accepted breach is one quiet line and still reads **FAIL**, with the date it
  was accepted beside it. It asks again when the review date passes, the band
  changes, it breaks the other edge, or it gets materially worse.
- **The quarterly review is one form with one confirm**, on `/design` under
  the queue: the dividend yield, every active override, and the breaches.
  Reviews and decisions are appended to `exports/history/decisions.jsonl`.
  The steps are `docs/quarterly-review.md`. The Market data panel's "Confirm
  dividend yield" button is gone; typing a new yield there stays.
- **New queue items:** the quarterly review (Do this until the first one is
  recorded), an override past its age (Do this), and a dividend yield coming
  due (Worth a look).
- **A roll verdict says when part of it could not be measured** ("HOLD, not
  all measured"), and a leg's note says that convexity over its band asks no
  roll: the compliance breach is what the queue asks about.
- **Breaking: new required keys in `ips.yaml`**, with no code defaults:
  `review.interval_days`, `review.grace_days`,
  `review.override_max_age_days`, and the `breach_escalation` section
  (`decision_needed_after_weeks`, `rearm_worsening_pct_of_edge`).
- **Breaking: keys that had code defaults are now required** (#474):
  `convexity.cliff_threshold_days` (was 180 when unset),
  `convexity.cliff_review_days` (90), `convexity.cliff_urgent_days` (30),
  `triggers.roll_review_buffer` (1.5), and the new
  `market_environment.vix_label_low_pct` / `vix_label_high_pct` (fixed at 25
  and 75). `ips_config --check` names every missing one at once. The digest's
  "material move" thresholds stay in code, documented as presentation.
- Weekly snapshots record how far each breached row stood outside its band.
  The 3.0.0 converter adds the field, empty, to earlier ones.

### Verdict first, one set of words, quieter pages (9c.5)

- **Every status word has one level and one meaning.** Words roll up to Do
  this, Worth a look or Nothing needs you; one legend says what each level
  asks, under the queue and in the digest footer, and "What each word means"
  at the foot of both pages lists every word. Collisions are gone: aging
  buckets print plain phrases, the convexity cliff prints its runway and
  level, trigger actions drop their URGENT, SOON and REVIEW tags, an unread
  figure says "not measured" and an empty one "—", HOLD is not printed as an
  action, `/monitor`'s "Decisions" is **Roll status**, and the digest's
  "Data quality" row is **Prices**.
- **`/monitor` opens on the queue and "Where the program stands"**: the
  compliance strip, which replaces the Compliance panel, and five numbers
  (hedge gain and offset ratio in the IPS crash, annual carry, realized cost
  since inception, days to the next roll date). Crash scenario, Roll status,
  Position detail and Market data are closed, each with its question and
  answer on the line that opens it. The digest prints the same five and the
  same strip sentence under the queue. On old prices all of them say so, and
  a week with no changes is no longer called quiet.
- **`/design`'s Book, Planning and Exploration zones are closed**, except a
  zone a queue item points into. Each panel that passes or fails something
  opens with its question and answer; a view says nothing in it does. A link into a closed
  section opens it. A printout shows every section (checked in Chromium
  only, as are the links).
- **Breaking: the Sizing workbench is folded into the Ladder composer**
  (#440). One rung sizes a single strike. The composer carries what the
  workbench showed (the beta-adjusted target, each rung's crash payoff, carry
  and intrinsic floor per contract, budget headroom and affordable count),
  with vega sufficiency under it.
- **Readings no longer round onto the edge they failed** (#493): carry, the
  rally bands and the DELAY rationale. The book-level rally reading names the
  handbook band it is in, vega names its denominator, and a missing convexity
  policy is no longer called a data-quality withholding.
- **A leg graded ROLL or REVIEW that the roll plan does not price says so**
  on `/monitor`, `/design`'s status table and the digest (#495), in the
  plan's own words.
- **Roll wording** (#473): the plan no longer says the two tables never
  disagree, a rally review that lost names the deciding trigger, the
  convexity bar says it is the book's, bar labels no longer collide, and a
  negative amount leads with its sign with no negative zero.
- **`/design` small items** (#505, #515): the trade forms' Reason hint has
  its own line, Book changes times are in the program's zone, Positions shows
  the structure tag, the Monte Carlo percentile's ordinal is right, and the
  Ladder composer says how an IV was decided in words.
- **Roll answers and dates agree.** Days to the next roll date count to the
  queue's own "Due by", which says why it is the session before the window
  opens when the window opens on a closed day.

### The action queue (9c.4)

- **A link to a section on another page lands on it.** "Open on /design" from
  `/monitor` stopped at the top of `/design`, because the panels are not there
  when the browser looks for the anchor. A short inline script now scrolls to
  the section once the page content arrives, and stops at the reader's first
  scroll, key or click.
- **One queue says "do this", in three levels: Do this, Worth a look, Nothing
  needs you.** `/monitor` and `/design` open with it, and the digest has it
  as its first section; all three read the one queue, built by one function
  from one set of inputs, and a referee test pins that they render the same
  items in the same order. Its sources are the feed alarm and what is off the
  feed (a lot nothing prices, a lot on an old quote, a pricing fault), an
  active override, a due dividend, stale market readings, each breached or
  unmeasured IPS row, each structure's roll, each expiry still to settle, a
  short convexity runway, and the delta and gamma triggers. Closes #483.
- **The digest subject is the queue's headline** (`DO THIS: ...`, `WORTH A
  LOOK: ...`, `NOTHING NEEDS YOU`, with `PRICING FEED DOWN (n sessions) — `
  in front when the alarm stands). `NO ACTION` is gone. A digest whose §7
  reads MONETIZE can no longer carry a subject that says nothing needs doing:
  MONETIZE is Worth a look, never Do this (#494). Two breaches of different
  ages are one item that names each with its own week and is dated by the
  longest, so an old breach beside a new one is never read as new (#492).
  Threshold crossings are no longer in the subject; they are the "What
  changed" section under the queue.
- **A failing banded row can no longer sit beside a bare MAINTAIN** (#483,
  option 3). The compliance rows and the market-timing verdict are read
  together: rows that all point one way become one Do-this item (convexity or
  vega below its floor wants more hedge; above its ceiling, or carry over
  budget, wants less), and rows that pull opposite ways become one
  "Decision needed" item at once, with no precedence choosing silently. The
  verdict supplies the *how* ("trim at the next roll", "sell into strength",
  "wait for cheaper protection"). An unmeasured row never votes. §7 is now
  "Market timing (convexity × cost × gains)" and says it is the timing answer
  only; the "Not covered by this verdict" machinery (#465) is removed.
- **A queue that cannot be built says so.** A raise while building it becomes
  "ACTION QUEUE NOT BUILT: <cause>" on each page and as the digest subject,
  never a blank page and never "nothing needs you"; the digest is still built,
  sent and its heartbeat pinged. With nothing priced, the queue is the feed
  item, the overrides and the dividend, on the pages and in the digest notice.
- **Roll runs are counted per lot or structure, not per label.** Two expiries
  at one strike no longer share a ROLL NOW count. **Breaking:** the weekly
  snapshot's `roll_now_legs` (labels) is replaced by the required
  `roll_now_keys`. `python -m deltadewa.upgrade_to_3` converts snapshots: a
  week with none at ROLL NOW stays none; a week with any becomes "not
  recorded", which ends a run (a week that cannot name a lot is never counted
  for another's) and says the run may be longer. A breach's count says so too
  when it stops at a week the row was unmeasured or not tracked, or a lot was
  unpriced. Two snapshots under a week apart are one week, so a digest run
  again by hand does not add one, and a page read mid-week counts the same
  week as the Monday digest.
- **The queue follows what the pages follow.** `/design`'s queue is redrawn
  after an edit, so a settled lot is no longer offered for settlement until
  the page is reloaded. An expired lot is judged on the program's day, the
  boundary the Settle form uses, so an app left running past midnight agrees
  with it. A ROLL BY item is due the session before the window opens when it
  opens on a day nothing trades. Items resting on a lot's old quote carry the
  same mark as the compliance strip and §6. The feed alarm no longer hides the
  stale-readings or unmeasured-row items it does not explain.
- **Wording that contradicted the queue.** §7's rationales no longer say
  "maintain program" or "hold" as if program-level, §6's over-hedged action no
  longer says "consider monetizing or trimming" beside a queue that says
  which, and the week-over-week "Decision verdict" crossing is "Market timing
  verdict". A structure's item names each leg's side, takes the earlier of its
  legs' ROLL BY dates, and names a short leg graded for a roll beside it.

### Changed

- **Breaking: the feed is the only source of spot, the rate and every held
  option's IV** (#525). No spot, rate or volatility is typed any more, and
  nothing falls back to a typed one. Each lot is priced from the newest close
  that quotes it, else from the backed-up chain history, else, for a contract
  never quoted, from its own opening fill; otherwise it is **not priced** and
  every whole-book verdict reads unmeasured. The dividend yield is the one
  pricing input still typed. An override of spot or one option's IV remains,
  as an emergency tool in a closed disclosure.
- **Breaking: the saved files change format.** A saved or hand-written book
  now has a `book:` section and no market input, and is refused if it names
  one. Position history records and weekly snapshots change too. **Before the new
  version is started:** run `python -m deltadewa.upgrade_to_3` (dry run), then with
  `--write`, which backs the files up and checks each one loads (RUNBOOK §9).
- **Breaking: `ips.yaml` keys.** Removed: `pricing_inputs`,
  `pricing_feed.adopt`, `pricing_feed.chain_source` and
  `liquidity.observation_max_age_days`. Renamed:
  `pricing_feed.max_quote_age_sessions` to `feed_down_after_sessions`, and
  `market_environment.spot_divergence_warn_pct` to
  `index_spot_divergence_warn_pct`. New and required:
  `review.dividend_yield_max_age_days`. `pricing_feed` is now required. Each
  old key is refused by name. **Before deploying:** edit the host's
  `config/ips.yaml`; the upgrade's dry run prints the list.
- **With one lot not priced, nothing grades the rest as the whole book.**
  Besides the compliance rows: the net delta, theta and gamma triggers and
  the monetization schedule (both pages and the digest) read unmeasured.
  Expiry, rally since entry and the convexity cliff need no price, so they
  count the lot. The roll plan, roll status and position aging name it with
  its days to expiry. The hedge triggers panel no longer says every trigger
  is inside its band when one could not be read. Week over week, a change
  in the worst roll verdict says when either week left a lot out, and a ROLL
  NOW count that stops at such a week says it may be longer.
- **With one lot not priced, `/monitor` and the digest show no whole-book
  figure.** `/monitor`'s crash scenario and carry, and its position total, and
  the digest's cost, protection and return figures, realized carry measured
  to or from such a week included, read "not measured". Lot-by-lot rows stay.
  `/design` keeps totals over the priced lots, and each panel names what it
  leaves out. The running carry total starts again after such a week.
- **One freshness alarm: PRICING FEED DOWN.** It fires when the prices are
  more than `feed_down_after_sessions` sessions old, there is no chain close
  at all, or nothing is priced. It
  is worked out when a page or `/health` is asked, so a refresh that stops
  shows without a restart. Past the limit the book is still priced on the
  last good close, verdicts say how old it is, and the digest headline starts
  with it. Stale market readings, an active override and a due dividend are
  said and no longer set `/health` to `degraded`. `/health` has a `pricing`
  block in place of `pricing_inputs` and `market_data.resolution`.
- **A lot on an old quote is said, apart from the alarm.** A contract the
  chain stops quoting is priced on its last good quote, or its opening fill,
  however old. Past `feed_down_after_sessions`, and older than the other
  prices, the header and digest §3 say so, the compliance strip and digest §6
  and §7 are marked ("1 lot on a quote n sessions old"), and `/health` counts
  it in `pricing.lots_on_old_quotes` with `status` unchanged.
- **With nothing priced, the program says so.** Both pages show the action
  queue and the Market data panel, and the digest sends a short notice (the
  queue), pings its heartbeat and writes no snapshot.
- **A roll's cost is not measured where the chain cannot price the new
  strike.** It was estimated on the held lot's own IV, unlabelled, which on a
  skewed chain misstates it badly. Both roll panels now say why, where the
  figure would be. There is no stand-in for a roll's target strike either.
- **One spot everywhere.** Pages show the index level the chain was struck at.
  The CBOE index close is only a cross-check, on `/health`.
- **Candidates the chain cannot price are unmeasured.** There is no flat book
  volatility to fall back on. Monte Carlo diffuses at the chain's
  at-the-money IV, or at VIX as a labelled proxy.
- **`/monitor`'s collapsed Market data section says what the book is priced
  on** in its summary line.
- **Wording.** With no compliance row measured, the strip says nothing could
  be checked, not that nothing is out of policy. A withheld timing verdict
  says "market readings" (VIX, term structure, SKEW), so "market data" means
  only what prices the book.

### Added

- **A Market data panel** on `/design`, read-only on `/monitor`: each lot's
  IV, where it came from, and the quote behind it with its spread, open
  interest, volume and what is wrong with it, in words.
- **The daily chain history records the rate**, so it can price the book
  after a restore.

### Fixed

- **A change whose save failed is now shown as made.** The saved record kept
  it and the pages did not.
- **A digest with no sections no longer explains section numbers**: the
  build-failure alert's footer pointed readers at sections it did not have.
- **The header follows an edit on `/design`.** It is redrawn after a change,
  so a new override, an unpriced lot or a confirmed dividend shows without a
  page load. A change that makes the book priced or unpriced loads the page
  again, and so does moving a `/monitor` dial on a page opened before a lot
  stopped pricing.

### Removed

- The **Pricing inputs**, **Pricing input provenance** and **Liquidity check**
  panels, the hand-entered broker quote, **Mark pricing inputs reviewed** and
  its stamps, the BOOK zone's spot box and volatility field, the sizing
  workbench's volatility override, `/monitor`'s book-versus-observed spot
  line, and the CSV export.

- **The one-time 1.x converter, `deltadewa.upgrade_to_2`** (#527). The host
  is converted. Its steps, RUNBOOK §9 "Upgrading 1.x to 2.0.0", go with it.
  The 2.0.0 entry below names both, and the `v2.0.1` tag still holds them.
  To convert a 1.x backup, run the script from that tag (RUNBOOK §7); the
  message that refuses a 1.x book now says so.

## [2.0.1] - 2026-11-30

No config or saved-file change since 2.0.0: deploy as usual (RUNBOOK §4).

### Fixed

- **One error no longer blanks `/design`** (#489). Several things the page
  worked out outside any panel's guard could each leave it empty below the
  banner: the market reading, the book-shape notice, the spot box, the
  position table, the list of files to import, and one control each on the
  liquidity, spot x vol and vega term panels. Each now costs only what it
  feeds, and a notice appears there. A spot box that cannot be read is
  disabled, not blank.
- **A panel that cannot refresh after an edit now says so** (#489). Before, it
  kept showing the earlier reading. This matters most for the position table:
  its Remove buttons go by row, so a button on an old row could have removed a
  different leg.
- **A page that cannot be built says so** (#489), on `/design` and `/monitor`,
  instead of staying blank.
- **Two writers can no longer leave a position history that will not load**
  (#496). If the weekly job and `history_cli` marked one day at the same
  moment, both could write. Each append now holds a lock file,
  `exports/history/.lock`, across its check and its write. A writer that
  cannot get it within 30 seconds fails and writes nothing. This adds the
  `filelock` dependency, which the usual rebuild installs.

## [2.0.0] - 2026-11-29

Upgrading from 1.x? RUNBOOK §9, "Upgrading 1.x to 2.0.0", puts every host step
below in order.

### Changed

- **Breaking: six `ips.yaml` sections are required, with every key (#527).**
  `market_environment`, `sizing`, `vega`, `pricing_inputs`, `maturity_buckets`
  and `maturity_selection` no longer run on code defaults when a section or a
  key is missing: the file fails to load, naming every missing key. With no
  `ips.yaml` loaded at all, the app and the refresh job still grade on built-in
  values, as before.
  **Before deploying:** add every missing key to the host's `config/ips.yaml`
  (`ips_config --check` names them). The templates' values are the numbers a
  missing key ran on, except `data_ttl_minutes`, which ran on 15 minutes.
- **Breaking: weekly snapshots and saved books load only in the 2.0.0 format
  (#527).** No reader is kept for an older file. A snapshot's `payoff_ratio`
  key is now `payoff_vs_premium`, and every snapshot key is required. A book
  (`program_state.json`, or a book imported on `/design`) must carry every key
  this version writes, and a missing one is named; `exercise_style` stays
  optional.
  **After building and before starting 2.0.0:** run `python -m
  deltadewa.upgrade_to_2` in the `jobs` container, then again with `--write`.
  It backs up the files it changes, converts each so it reads as 1.x read it,
  and checks that every one loads.
- **Breaking: a fetched value's age is counted in sessions, not calendar days
  (#519).** `pricing_feed.max_quote_age_days` is replaced by the required
  `pricing_feed.max_quote_age_sessions`. A value's age is now the number of
  sessions after its own date that its source could already have released:
  NYSE sessions from 09:30 New York the next trading day for the option chain
  and the index close, and bond-market days from 17:00 New York the next
  Federal Reserve business day for the FRED yield. A weekend, a holiday and
  the hours before a release add nothing. The banner, the provenance panel,
  the `/design` liquidity and Pricing inputs panels and the resolver's reasons
  say "N sessions behind", and `/health` adds `sessions_behind` to each feed
  series.
  **Before deploying:** in the host's `config/ips.yaml`, replace
  `max_quote_age_days` with `max_quote_age_sessions`. The templates carry 3 as
  an example value. A file with only the old key does not load.
- **The weekly digest moves to Monday 15:30 UTC (#520).** On an ordinary
  Monday it prices Friday's close (the Sunday run always priced Thursday's).
  On a Monday market holiday it prices Thursday's and says so, naming both
  days; after a late or failed refresh it says how many sessions behind the
  close is. The weekly mark moves with it, so **the first period after the
  move is 8 days**.
  **Deploy step:** change the digest's crontab line and the digest check's
  schedule at the heartbeat service, after the Monday 15:30 UTC that follows a
  Sunday digest and before the next Sunday 03:00 UTC (RUNBOOK §9).

- **The refresh job no longer re-downloads a chain it already holds (#524).**
  When the newest released session is cached (a weekend, a holiday, a second
  run the same day) it makes no chain request, logs that, brings the entry's
  `fetched_at` up to now and counts the chain as refreshed, so the exit code,
  the heartbeat and every freshness grade match a successful fetch.
  `--refetch-chain` asks anyway.
- **A roll window that opens on a closed day is no longer given as the day to
  roll by (#522).** The action then reads `ROLL BY: window opens <date>; first
  trading day <date>`, and the Roll plan's reasoning says the same, on
  `/design`, `/monitor` and the digest. On a trading day it reads `ROLL BY
  <date>` as before. The time trigger's own edge has not moved.
- **A candidate past the chain's last listed expiry is unmeasured (#521).**
  It was priced on the book's typed flat volatility, which nothing grades, so
  it could look cheapest for that reason alone. The strike candidates, the
  sizing workbench and the ladder composer now say `UNMEASURED` with the two
  expiries and print no figure or verdict; a ladder with one such rung shows no
  contract counts, totals or scorecard. A roll's delta-based target past the
  chain is solved on the held leg's own volatility, as its cost already was.
  Unchanged: other gaps in the chain (still the book's flat volatility,
  labelled), a volatility you type, and running with no fetched chain.
- **A reading's date is no longer printed as the evening before (#506).** The
  banner, `/monitor`'s observed-spot line and the provenance panel converted a
  date-only observation as if it were an instant, so it showed one day early
  with an invented 19:00 (20:00 in summer). It is now just the date. Real
  instants, such as when the data was fetched or when you confirmed an input,
  show in the program's timezone with the zone, in the provenance panel too.
  `/health` is unchanged, and no freshness grade depended on this.

### Removed

- **`/health`'s `ips_sections_configured` check and `ips_config --check`'s
  defaulted-section warning (#527).** No section can run on code defaults any
  more, so there is nothing for them to report.
- **Breaking, only for a policy that names it: `pricing_feed.chain_source:
  cboe` (#523).** Cboe's delayed-quote chain is retired: Cboe prohibits
  automated extraction, and nothing fetches it any more. `cboe` is now an
  ordinary invalid value, and the error lists `none` and `marketdata`. The six
  readings from Cboe's index history files are unchanged.
  `docs/market-data.md` gains "Data sources and terms".
  **Before deploying:** if the host's `config/ips.yaml` says `cboe`, change it.
  Any `cache/chain_SPX.json` and `chain_SPX.prev.json` left on the host are
  read by nothing and can be deleted.

### Fixed

- **A trade or edit dated on a weekly mark's own date now falls on the side of
  the mark it was recorded on (#520).** Periods were assigned by date alone,
  which assumed no trade could share a mark's date. With the digest moving to a
  Monday, a roll recorded after it would have made two periods not
  reconcilable, and a Remove would have flagged the period already reported
  while the period that lost the lot read reconcilable. `/design` no longer
  warns about back-dating for a trade dated on the latest mark's date. No saved
  record changes.

## [1.0.0] - 2026-11-22

### Added

- **9b — the book is priced on a nightly feed instead of on numbers you
  type (#413, #510).** With a `pricing_feed:` section in `ips.yaml` the
  nightly refresh fetches the SPX option chain (from the source
  `pricing_feed.chain_source` names) and a FRED Treasury
  yield, and whatever the section's `adopt` list names is priced on them:
  `spot` is the chain's own index level (the nightly index close is the
  backup), `risk_free_rate` is the one FRED series you name, and `volatility`
  is, for every option you hold, the IV this program's own engine solves from
  the close mid at the book's effective rate and dividend yield, so each leg
  reprices to the market's mid. The dividend yield is never fetched (put-call
  parity cannot isolate it) and stays yours. With no section, or
  `adopt: []`, nothing changes: the book is priced on exactly what you typed.
  Every key is required when the section is present and there are no code
  defaults; both shipped templates carry it with `adopt: []`, and
  `ips_config --check` lists an absent section under "NO code defaults".
  **Your typed values stay in `program_state.json` untouched, as the override
  and the fallback; a fetched number is never written to it, stamped as
  confirmed, or journaled as a trade.**
- **`pricing_feed.chain_source` (`none`, `marketdata` or `cboe`) — breaking for a live
  `config/ips.yaml` that has a `pricing_feed:` section: add the key.** Cboe
  has refused its delayed-quote file to automated clients since about
  2026-11-19, and its pages prohibit automated extraction of it. With
  `chain_source: none` the refresh never calls the chain host, a chain left
  in the cache is never read, the rate can still be adopted and spot comes
  from the index close; `volatility` in `adopt` is then a validation error.
  Both shipped templates carry `none`. The Cboe code stays, selectable.
- **`chain_source: marketdata` — the option chain from MarketData.app**, a
  paid API licensed for internal use. One request a run fetches the whole
  SPX chain of the **last fully closed session** (served from 09:30 New
  York the next trading day), so the book is priced on the previous
  session's close; with this source, move the refresh-and-restart cron line
  to the morning (`0 15 * * *`, RUNBOOK §9). Put the token in the host's
  `.env` as `MARKETDATA_TOKEN` (the refresh job alone reads it; it is never
  logged). A missing or rejected token fails the chain series alone. The
  refresh log now names
  the cause whenever a series cannot be fetched (it said only "could not
  fetch"). The Pricing inputs panel's "Cboe IV" column is now "Vendor IV".
- **The app reads new prices only when it restarts.** It resolves the feed
  once, when it starts; refreshing a page does not update the prices. Both
  pages say so in the header ("Prices read at <time> from the <date> close...
  refreshing this page does not update them"), and the Pricing inputs panel
  says when a newer chain is cached that only a restart would adopt.
- **`/design`'s Fetched inputs panel becomes Pricing inputs.** For the index
  level, the rate, the dividend yield and every option's IV it shows what
  prices the book, where it came from (fetched, last good, your override,
  fallback to your value, or your value), what you typed and how old it is,
  and what the feed says now, plus every held option's matched contract,
  quote and flags and every `strike_ladder` rung. It carries the controls:
  **override** spot or one option's IV (your value prices the book until you
  clear it), **clear** an override, and **edit the dividend yield**. Each is
  review then confirm, and the review warns when your number is further from
  the feed's than `market_environment.spot_divergence_warn_pct` (spot) or
  `pricing_feed.override_warn_vol_points` (an IV). Every active override is
  listed on `/monitor` and in the weekly digest with its age and the feed's
  figure beside it, so it cannot be forgotten.
- **When the feed fails, each input says what it fell back to.** A night's
  download that failed prices on the last good value, labelled with its date
  (`STALE` once the cache is past `data_ttl_minutes`); a value older than
  `pricing_feed.max_quote_age_days` falls back to yours, and the banner reads
  "PRICING FEED DOWN — feed down since <date>; pricing on your value from
  <date>"; one option whose quote has no bid or ask, is too wide or cannot be
  solved falls back alone. `/health` counts an adopted series toward `status`
  (one that nothing adopts is only listed), and gains
  `market_data.resolution` (what each input was priced on, when the prices
  were read, a newer cached session) and `resolution_error`. A fault in the
  resolving code leaves the book on your typed values; the app still boots
  and the weekly email still sends and pings.
- **Candidate options are priced on the fetched smile.** A strike the book
  does not hold (the strike grid, the sizing workbench, the ladder composer,
  the new strike a roll moves to) used to be priced at the book's one flat
  IV. It is now the listed contract's own IV, else linear in strike between
  listed neighbours, else total variance between the two listed expiries
  either side, else the book's flat vol, labelled: nothing is extrapolated.
  A candidate at a held strike and expiry gets exactly the held leg's IV.
  The panels say what their candidates were priced on, and the composer
  shows each rung's IV and basis. The N7 "every leg at one IV" nudge looks
  only at IVs you typed.
- **Realized carry names an option whose IV changed source.** Each weekly
  mark records where every option's IV came from; a period whose two marks
  disagree on whether it was the feed's number or a typed one (the feed
  failed, came back, or this is the first week after adoption) says part of
  that figure is a re-pricing, not carry. The figure is still printed.
- **The nightly refresh can fetch Cboe's delayed SPX option chain and a FRED
  Treasury yield** (the first half of 9b). `/design` shows the index level
  and rate fetched against typed, and for every held option and every
  `strike_ladder` rung the matched contract, its close bid and ask, Cboe's
  IV, and the IV this program's own engine solves from the mid at the book's
  rate and dividend yield. `/health` gains `market_data.feed` (the chain and
  the rate).
- **The Liquidity check fills from the chain.** Each held leg gets the last
  close's bid, ask and open interest beside any quote you recorded; the later
  of the two is graded and the other is shown. A fetched quote is derived at
  read time and never stored, so it cannot overwrite yours or write to the
  book each night. The panel gains a **Source** column, and is now titled
  "Liquidity check".
- **The refresh job keeps a small daily record of the chain** under
  `exports/chain-history/` (each held option's close quote and about 120
  fixed market points, about 9 MB a year), the start of this program's own IV
  history: the free feed has none.

### Changed

- **Deploy step: add `; docker compose restart app` after the refresh line in
  the crontab** (RUNBOOK §9, §4.1). The app reads the feed once, when it
  starts, so the nightly restart is how it picks up each night's prices and
  rolls its date forward; it is down for a few seconds, a minute after the
  refresh. To turn adoption on, set `pricing_feed.adopt` in `config/ips.yaml`,
  rebuild, run the refresh once by hand and restart. To turn it off, remove
  the section or set `adopt: []`.
- `/monitor`'s spot cross-check warns only on same-session figures: a spot
  fetched from the chain is struck at its own session's close, and the
  observed figure (the index history) is one session behind it after hours,
  so across sessions it says "not compared".
- **Deploy step: the market-data cache moves out of `exports/`.** The raw
  option-chain payload is about 13 MB of vendor data and must not ride the
  offsite backup, so `DELTADEWA_CACHE_DIR` is now `/app/cache`, a `./cache`
  bind mount on the host for both containers. After deploying, run the refresh
  once by hand (RUNBOOK §11) so `/health` reads `CACHED`, then remove the old
  `exports/marketdata-cache`. A restore now starts without a cache; one
  refresh rebuilds it (RUNBOOK §7 step 4). The disk-cache write is atomic.
- The refresh job keys the spot (and the chain) on `ips.yaml`'s
  `program.instrument`, not a CLI default of `SPX`; `--symbol` still
  overrides it.

### Fixed

- **A rate or dividend-yield change dropped every leg's recorded liquidity
  quote.** The rebuild that re-prices each leg at a new rate built a fresh
  position without the quote you had recorded (and ran even when the rate
  was repeated). It now carries everything a leg holds.
- **The option-chain cache's `.prev` copy is the previous *session*,** not
  whatever the previous fetch was (two runs in one evening left it equal to
  tonight's).
- **#509 — `/monitor` read the observed spot under the book's own symbol,
  which defaults to `UNKNOWN`,** while the refresh job warms the instrument's
  key, so a book that never set a symbol showed the cross-check as
  unavailable beside a warm, fresh cache. Both now use `program.instrument`.

## [0.11.0] - 2026-11-16

**A trade is now recorded as fills from `/design`, and the verdicts an operator
reads say what they did not check.** Close, settle and roll are forms in the
BOOK zone, and a digest headline, a decision verdict and a vega figure each
used to say less, or more, than the number behind them. No 0.10.1 was cut: the
verdict changes below were never released on their own, and ship here.

### Added

- **#446 — close, settle and roll on `/design`, so a trade is recorded as
  fills.** Until now the only way to take a lot out of the book was Remove,
  which journals a deletion with no cash and made any period holding a close
  unreconcilable in digest §4. A **Record a trade** block in the BOOK zone
  records a **Close** (all or part of a lot), a **Settle** (a lot at or past
  expiry; SPX is cash-settled, so every expiry is a settlement and a worthless
  one is `0`) and a **Roll**, each with its price, fees and reason. A spread
  rolls as **one action**: pick the structure and enter each leg's close and
  replacement; every leg is recorded together or none are, and each leg is
  still two linked fills at its own price and fees, never a net figure. Each
  form is review, then confirm: the review states the fills and their cash and
  writes nothing, and the confirm records exactly what was reviewed (the
  button locks on click, so a double click cannot record twice). A blank fee,
  price or settlement value is refused and `0` is accepted. A trade dated in
  the future is refused; one dated on or before the latest weekly mark is
  recorded with a warning that the mark was taken without it, so realized
  carry will not tie for that stretch (Add, which has no review, shows the
  warning beside "Added."). A new maturity on or before the program's day is
  refused on Add and on each roll leg. Remove stays, for taking out a lot that
  should never have been in the book, and says what it does not undo.
- **An unsettled-expiry prompt.** A lot at or past expiry that is still in the
  book is listed above the forms, with a link to Settle. It uses the same
  expiry test the weekly mark does, on the program's day, so it appears when
  the next mark would carry the break.
- RUNBOOK §6.1, "How to record a roll, a close and an expiry", including what
  a back-dated trade does and why a lot removed with Remove cannot later be
  turned into a close (a deletion is a book edit, only a fill can be corrected,
  and the lot is gone).

### Changed

- **#472 — a leg standing at ROLL NOW sets the digest headline.** The headline
  read `NO ACTION` unless something *changed*, so a leg that had stood at ROLL
  NOW for weeks, and so never crossed anything, sat under `NO ACTION` above a
  table that said ROLL NOW. It now takes the form `ACTION: [leg] ROLL NOW (Nth
  week)`, or `ACTION: 2 legs at ROLL NOW (Nth week)`, and so does the email
  subject. Only the **action** counts: ROLL BY (due, not overdue), DELAY (a
  deliberate deferral) and CHECKED (a cleared review) never set it. The week
  count is consecutive snapshots, as breaches are counted, and it counts what
  the headline names: the named leg's own run when one leg is at ROLL NOW, the
  book's when it says "legs". A breach or an unmeasured metric still outranks
  it; it outranks a crossing. The weekly snapshot gains an optional
  `roll_now_legs` (every leg at ROLL NOW), because the worst leg it already
  kept is chosen by verdict first and so can be a short leg graded ROLL, which
  has no action, hiding a long put at ROLL NOW from the headline. Snapshot
  files from before this load unchanged. A 0.10.0 file holds only its worst
  leg's action, so it counts for that leg. A file from before 0.10.0 has no
  action at all: it counts a ROLL verdict as a ROLL NOW week, and a
  REVIEW-driven ROLL NOW is invisible in it, so for the first weeks the count
  can be short; the digest says so under the roll table when it applies.
- **#471 — a rally REVIEW with unmeasured convexity gives no roll action.**
  This reverses 0.10.0, where such a leg read ROLL NOW. The REVIEW band says
  "roll strikes up if the convexity target is no longer met"; with crash
  convexity unmeasured (a book with no underlying) the condition has no answer,
  and an unmeasured reading no longer produces the most urgent action while the
  strip reads INCOMPLETE ("not breaching"). The leg's action is HOLD, or
  whatever its other triggers decide, so a time trigger that fired still reads
  ROLL NOW. It is never CHECKED. The verdict stays REVIEW, and the rally
  trigger's reason says the condition could not be checked and gives no roll
  action, on the roll plan, the status table, `/monitor` and the digest. A book
  with an underlying is unaffected.
- **#465 — the decision verdict says what it did not grade.** The verdict is
  graded on crash convexity against the IPS band and nothing else, but
  `MAINTAIN` in section 7 sat beside a vega breach. The
  verdict's logic is unchanged. The failing or unmeasured IPS rows it did not
  grade, read from the same compliance rows as section 6 and `/monitor`'s
  strip, now sit beside it: "Not covered by this verdict: Vega sufficiency
  FAIL (1.1% vs 1.5%–4.0% per +10 vol pts, 3rd week) — see §6." (Figures here
  are invented.) In the
  digest's section 7 (markdown and HTML) and on `/design`'s market-environment
  panel. Carry over budget is listed the same way. `/monitor`'s Decisions panel
  shows roll verdicts, not this verdict, so it needed nothing. Feeding
  compliance into the verdict is the decided target and is tracked separately.

- **Add position now records a trade, so it asks for the premium and the
  fees.** Both are required (enter `0` for no fees; a blank is refused, because
  "not captured" and "zero" are different things in the history), and the lot
  is written as an opening fill with its fees. The premium used to be
  optional. A lot you already hold is not a trade: it comes in through the
  importer, which starts the history at an opening mark. A new optional Trade
  date defaults to today's program date.

### Fixed

- **#467 — a book with no value no longer reads 0.0% vega sufficiency.** The
  ratio is undefined with no underlying and no options; the literal `0.0` was
  graded as a below-floor FAIL, and that FAIL hid the INCOMPLETE state for the
  same book's unmeasured convexity. It is now unmeasured, so the strip reads
  INCOMPLETE and the vega row reads "—". A put with no underlying has a value
  and keeps its real reading.
- **#469 — the vega figure never prints onto its band edge.** A reading of 1.46
  against the 1.5% floor printed "1.5%" beside FAIL. The vega row, and
  `/design`'s vega panel, now use the rule crash convexity already used
  (one implementation): grade on the unrounded value, and print a second
  decimal, or a strict "<1.50%", rather than a figure on the edge. A band edge
  is no longer rounded either: a 1.45 floor reads "1.45%".
- **#470 — trigger sentences print the edge the trigger compares.** The rally
  bands and the DELAY window were printed at zero decimals while the trigger
  compares the exact value: a 7.5% review band read "REVIEW band (8-...)" and
  a 4.5-month window read "5 mo roll window". They print as set. The window is
  carried as the float the trigger compares. The shipped IPS is all whole
  numbers, so nothing changes on it, and a leg in the review buffer
  still reads the same ROLL BY date.
- **Adding two lots with the same quantity in a row no longer fails.** The add
  form blanked its inputs from the server, and a `dcc.Input` blanked that way
  keeps the last value typed and ignores the next entry if it is the same, so a
  second lot with the same quantity was refused as "quantity is required". Found
  while adding required fees (`0` every time would have failed every second
  add). The add form, and the new trade forms, now rebuild their fields on
  success instead of blanking them.
- **A carry breach now counts, and an in-policy book no longer reads
  `BREACH`.** Not one of the issues above: found by a test for #465. The carry
  row's pass flag was a numpy boolean, which the compliance table's `is True` /
  `is False` checks miss. So a breached carry row was left out of the failing
  list (the digest headline counted one metric fewer than section 6 showed
  failing), and with every row in policy the overall flag was False, so a clean
  book's headline read "BREACH: 0 IPS metrics out of policy". The snapshot's
  per-metric flags were right (they were coerced for JSON); its overall flag
  and the report section's failing list were not. The digest and the strip
  will now show a carry breach they had been omitting.

## [0.10.0] - 2026-11-14

**Every convexity PASS/FAIL now comes from one referee and agrees across
`/design`, `/monitor`, the digest and the roll plan.**

### Added

- **#461 — a dated roll action: `ROLL BY <date>`.** A leg in Rule 1's review
  buffer (outside the roll window, inside the 1.5x review band) is due, not
  overdue, so the roll plan no longer tells you to act today: it reads
  `ROLL BY` the date the window opens, and says why. `ROLL NOW` is kept for a
  trigger that has reached ROLL. `CHECKED`, `DELAY` and the in-window
  `ROLL NOW` are unchanged. The action and its date now appear wherever a
  leg's verdict does, from one function so they cannot differ:
  `/design`'s roll plan, the roll status table (under the verdict badge),
  `/monitor`'s Decisions rows, the digest's per-leg table (a new Action
  column) and its worst-roll crossing. The digest still reduces the verdict,
  so a `ROLL BY` leg beside a ROLL leg reports the ROLL. Existing weekly
  snapshot files load unchanged. Named `ROLL BY`, not `ROLL DUE`, because the
  position-aging panel already labels a leg inside the window `ROLL DUE`.

- **N7 — a "really?" note when every leg is marked at one IV.** The
  provenance panel (`/monitor`, `/design`) now says so when a book's legs
  sit at two or more distinct strike/maturity points but share one IV to
  the displayed 0.01% — the flat surface that *Mark pricing inputs
  reviewed* would otherwise confirm green. A nudge only: it changes no
  value and does not move the banner, `/health` or the digest. The weekly
  CONFIRM-vs-RE-MARK procedure is in `docs/continuity-annex.md`.

- **#451 — a written release procedure, and a test that holds it.**
  `docs/RELEASING.md` says when a version is bumped, how a release PR cuts
  `[Unreleased]` into a dated heading, that the annotated tag is pushed from
  `main` before any deploy, and that an ordinary PR adds its own entry under
  `[Unreleased]`. `tests/test_changelog.py` fails if the newest versioned
  heading and `pyproject.toml`'s version disagree, if `[Unreleased]` is not
  first, or if a heading has no link reference. A PR template carries the
  changelog and no-version-bump checklist lines.

### Changed

- **#442 — the efficiency sentence at load equals the composer's "Current
  book" figure by construction.** `/monitor`'s opening dials and the
  compliance scorecard now read one helper, `ips_anchor_dials`
  (`analysis/monitor_scenario.py`), instead of three fields read twice.
  Nothing an operator sees changed.

- **#463 — the time trigger's reason states the rule.** "NNNd to maturity,
  180d roll window" read as though a leg in the buffer were already past the
  window; it was graded REVIEW for being in the buffer. The reason now says
  which side of the window the leg is on and where both edges are:
  "approaching the roll window (opens at 180d; review starts at 270d)",
  "inside the 180d roll window", or "not near the roll window (...)". Both
  numbers are read from the IPS. It shows in the roll status table,
  `/monitor`, the digest and the roll plan's reasoning.
- **#434, #431 — one referee for "is crash convexity inside the IPS band?"**
  The roll status table, the roll plan, the decision matrix, the compliance
  strip, the digest's protection table and compliance row, `/monitor`'s
  efficiency sentence and band bars, and `/design`'s sizing panel, candidate
  table and ladder composer all read one grade
  (`analysis/convexity_band.grade_convexity`) instead of thirteen separate
  comparisons. Bounds are inclusive at both ends, as before, so no verdict
  moves for a measured reading. What an operator will notice: a reading just
  under a band edge is printed with a second decimal ("9.96%", or "<10.00%")
  instead of rounding onto the edge beside its FAIL, and the ladder
  composer's IPS-depth cell now shows the strip's own figure (it printed
  "5.0%" beside a FAIL for a 4.99% reading). Only the crash depth the band is
  stated at is graded; the scenario table's other depths are no longer
  graded, so none can read "outside band".
- **#433 — a book with no underlying is "unmeasured", not a 0.0% breach.**
  Crash convexity has no protected notional to be a percentage of on such a
  book, so it is now unmeasured instead of `0.0`, which every grader read as a
  below-band miss: the roll status table marked every leg ROLL, the decision
  matrix said under-hedged, and the strip said FAIL. Now the roll trigger
  holds with "not measured", the decision is withheld, and the compliance row
  reads "—" with "Unmeasured, not breaching". The IPS compliance verdict has
  a third state, **INCOMPLETE** (nothing breached, but a metric could not be
  measured), in the `/monitor` and `/design` strip, the digest's Overall line
  and its headline (`INCOMPLETE: <metric> could not be measured`, ranked below
  a breach and above a crossing). Vega sufficiency's unmeasured row now reads
  the same way instead of FAIL. A standing-breach count is not started or
  extended by an unmeasured week. Existing weekly snapshot files load
  unchanged.
- **#436 — gross sizing is kept, and said so.** Sizing covers the crash offset
  on gross payoff while convexity is the gain over the hedge's value today,
  so a hedge sized
  exactly to the offset can land 0.1pp under the band floor. The decision is
  gross; no contract count changes. The sizing panel, the strike-candidate
  table and the ladder composer now say it beside "covers the offset", and a
  candidate that needs no contracts no longer reads "below target".

### Removed

- **#435 — `HealthMixin.calculate_health_metrics`.** An aggregator of nine
  "health" gauges that nothing had called since the Jupyter gauge wall went
  in Stage 4.3 (#279), kept only by its tests. It reported a crash convexity of
  `0.0` for a book with no underlying, the figure #433 retired. Nothing an
  operator sees changes. The individual methods it called stay (the live
  convexity gauge, `calculate_crash_convexity_pct`, is read by roll status,
  `/monitor`, `/design` and the digest); the tests that exercised the
  dictionary now call them directly.

### Fixed

- **#461 — the roll plan no longer shows `ROLL NOW` beside "no roll".** A leg
  in the review buffer (time REVIEW, rally REVIEW, convexity in band) showed
  `ROLL NOW` with the rally trigger's "calls for no roll" as its reason, because two
  REVIEWs compared equal and the rationale quoted whichever it tested first.
  A leg's action is now the most urgent of what each trigger resolves to, and
  the reasoning names the trigger that produced it (ties: time, then
  convexity, then rally, the order the roll status table's reason uses).
- **#432 — the report's convexity row is labelled for what it measures.** The
  protection table, and so the weekly digest that embeds it, read "Convexity
  (net P&L % of book)". The figure is the hedge's own gain, which leaves out
  the underlying's loss; "net" means hedge plus underlying everywhere else.
  It now reads "Crash convexity (hedge gain % of book)".
- **#462 — the digest's data-quality line names the alarm.** It could read
  "STALE -> STALE", printing the merged grade on both sides of an alarm that
  flipped. It now says what crossed, "alarm raised (data quality STALE)", and
  shows the grade as an arrow only when it moved.
- **N8a — "Pricing input provenance" no longer renders as a duplicated
  heading pair.** The panel's collapsible `<summary>` repeated the
  section title; it now reads "Show all N inputs", and `/monitor` carries
  the section heading itself (outside the panel's error boundary).
- **W2/W3 — install docs match Poetry 2.** `QUICKSTART.md` and `README.md`
  no longer tell readers to run `poetry shell` (removed in Poetry 2.0), and
  `QUICKSTART.md` uses plain `poetry install` instead of Poetry-1's
  `--with dev`; both point at `poetry run`.


## [0.9.3] - 2026-11-10

> **One block, not one release.** This section is everything since `v0.7.0`.
> Versioned headings stopped at 0.7.0, so the tags `v0.8.0`–`v0.8.6`,
> `v0.9.0` and `v0.9.1` never got entries and `0.9.2` was never tagged.
> Entries were grouped by kind (Added/Changed/Removed/Fixed), not by
> release, and are not split back out here: use the PR numbers and the
> `v*` tags to place an entry. From this point each release gets its own
> heading, cut as `docs/RELEASING.md` describes. `v0.9.3` is tagged on `main`
> at the commit that merged #452.

### Added

- **#262 — `/design` Book changes panel.** A readable log of every change to
  the book, newest first: trades with their cash (fees shown as "not
  captured", never zero when unknown), edits that moved no cash, and
  corrections beside the fills they supersede. The headline counts changes
  since the latest boundary mark, and the panel names any lot the history
  cannot explain. It reads the position history (#313) rather than
  `ProgramState`'s change log, which was never written. New
  `analysis/book_changes.py`.

- **#313/#70 — the position history, and digest §4 without `PENDING`.**
  `exports/history/` records fills and boundary marks; digest §4 now reports
  realized carry (gross and net of monetization), the latest period and
  before/after-hedge return, and names every reason a period cannot be
  reconciled. `python -m deltadewa.history_cli init|mark|status`. Run
  `init` once after deploy (RUNBOOK §5.1). See `docs/part-x-coverage.md`,
  "The position history (8e.1)".

- **8d.2 (#410) — a ladder, as an object: the `/design` Ladder composer.**
  Compose strikes and weights (35/40/25 across 20/30/40% OTM is the
  handbook's example), size them as one ladder on the sizing workbench's own
  target, and score the blend beside the live book: carry vs budget, crash
  convexity at the IPS depth vs band, vega sufficiency, hedge efficiency, and
  crash gain by depth per rung and combined (-10/-20/-30/-40 plus the IPS
  depth; only the IPS depth is compared with the band). Seeds from the IPS
  ladder, else the book's own shape; "Add" buttons on the Strike candidates
  table feed it. New `analysis/ladder.py`; grading is
  `app/compliance.scorecard` (the strip's rows plus hedge efficiency), on a
  shadow book, so there is no second grader.
  **Operator note: new optional IPS section `strike_ladder:`** (`rungs:` of
  `{pct_otm, weight_pct[, maturity_years]}`, weights sum to 100, no code
  defaults, **not** a breaking change). Template entries with the handbook's
  example are in `config/ips.example.yaml` and `examples/ips/ips_default.yaml`;
  the live, gitignored `config/ips.yaml` needs an edit only to opt in. Run
  `python -m deltadewa.ips_config --check` to see it listed as unset.
- **N9 (8c, #415) — skew beta, Part X #9.** `analysis/skew_beta.py`
  measures the book's ∂V/∂Skew by repricing with one vol point of extra
  downside skew at the IPS wing anchor (the crash machinery's
  `crash_skew_vol`, no spot move, no flat bump) against today's value.
  `/design` gains a **Skew exposure (skew beta)** panel: one number, one
  chip. Ungraded — the handbook gives no band, and the panel says so.
- **N10 (8c, #416) — a hand-entered liquidity checklist, Part X #12.** The
  operator can record a bid/ask (and open interest) per held leg on
  `/design`'s new **Liquidity check (hand-entered)** panel. Spreads are
  graded against an optional `liquidity:` section in `ips.yaml`; each
  quote's age by the same rule as other hand-entered inputs; legs in a
  roll window are flagged for a fresh quote. Not a liquidity feed, and the
  panel says what #156's chain would add. Kept off the banner, the digest
  and `/health` deliberately.

  **Operator action (optional):** add a `liquidity:` section to the live
  `config/ips.yaml` to grade quotes — see `config/ips.example.yaml`. The
  handbook gives no number for a wide spread or low open interest, so
  there are no code defaults; without the section, quotes are recorded and
  shown ungraded.

### Fixed

- **#450 — the restore drill could name a version that was never tagged.**
  `config-backup/MANIFEST.json` recorded only `pyproject.toml`'s version,
  and RUNBOOK §7 does `git checkout v<app_version>`; `0.9.2` was deployed
  from `main` and never tagged, so that checkout had nothing to resolve.
  The manifest now also records `git_commit`, read out of the app
  checkout's `.git` as plain files (never by running git there, per #237),
  and `unknown` when it cannot be resolved. RUNBOOK §7 / §7.1 / §7.2
  prefer the commit and fall back to the tag. Manifests written before
  this change have no `git_commit` and use the tag path as before.

- **N5 (8c, #411) — `/design`'s market-environment panel leaked
  internals.** Entry-timing step 2 read `skew_percentile:
  0.876984126984127`; it now reads "2. Skew: 88th percentile (trailing
  5y) — …". Data-quality notes are operator prose ("Market data is STATIC:
  these are fixed reference values…") instead of
  `MarketEnvironment.vix is None with LIVE data_quality`; verdicts read
  "INSUFFICIENT DATA"; the skew row's "22th" is "22nd".
- **N5 (8c) — the "regime percentile" was not a percentile.** It is VIX's
  clamped position inside the IPS 15–35 band, not a rank against history
  — #175's mislabel on a path #175's fix never reached. It read "0" on
  days VIX ranked 7.5th over the trailing year and "53" on a day it ranked
  95th. Renamed `regime_band_position_pct`; the panel says "53% of the way
  up the band" or names the band edge it is past. No verdict changes.
- **N11 (8c, #417) — forward variance said "read against the hedge-cost
  verdict", which never reads it.** The row now states that the handbook
  gives no band and that the term-structure shape — what the verdict
  actually uses — stands in for one.

### Changed

- **#410 (8d.1) — one convexity, honest names.** The sizing workbench's
  and the candidate grid's "achieved convexity" is now the compliance
  strip's figure: crash **gain** (`V_crash - V_today`) over the
  *unadjusted* book notional, via `crash_convexity_pct` (which gains a
  `positions=` argument) and a new `CandidateMetrics.per_contract_convexity_pct`.
  It was `contracts x gross payoff / beta-adjusted notional`, graded
  against the same IPS band as the strip with nothing asserting the two
  matched. **Readings move**: lower by about premium / notional on every
  book, and no longer divided by beta when beta is not 1.0. Contracts
  sized, carry and the offset are unchanged. Pinned by
  `tests/test_analysis/test_convexity_agreement.py`.
- **#410 — `/design`'s "Strike ladder" panel is now "Strike candidates".**
  Each row was always a standalone single-strike candidate, sized to meet
  the whole crash offset alone, not a share of a ladder; its sizing
  columns now read "(alone)". `build_strike_ladder` / `LadderRung` /
  `StrikeLadderResult` / `StrikeLadder` are now `build_candidate_grid` /
  `GridCell` / `CandidateGridResult` / `CandidateGrid`, and the result's
  `.rungs` is `.cells`. The panel's anchor id (`section-strike-ladder`)
  is unchanged. The handbook's weighted ladder is the next piece (8d).
- **#410 — the sizing panel names which side of the band it is on.** A
  below-band convexity reading used to render "over target"; it now reads
  "below target" (or "above target").
- **#317 (8c) — the skew percentile is ranked over the handbook's trailing
  five years (1260 sessions), not an unsourced 252.** The window is now IPS
  policy, `market_environment.skew_lookback_days`, and is stated beside
  every skew percentile the program quotes ("88th percentile (trailing
  5y)") — the handbook's condition for ranking over any window at all.
  **This moves every reported skew percentile.** On 2026-11-06 the reading
  was 90.5 on 252 sessions and 87.6 on 1260: both above the 70 cut, so that
  day's "defer — skew expensive" verdict did not move. But over the
  preceding year the two windows labelled 84 of 252 sessions differently,
  and always in the same direction — the five-year window read LOW
  (accumulate) on 5 sessions where the one-year window read LOW on 70, a
  consequence of SKEW's upward drift since 2021. Expect fewer "accumulate
  aggressively" readings. Cboe's SKEW history runs back to 1990, so the
  window is fully covered; a series shorter than the window now raises
  rather than silently ranking a truncated sample, and the refresh job
  logs it.

  **Operator action:** the live, gitignored `config/ips.yaml` inherits the
  new 1260 default unless it says otherwise. Add
  `skew_lookback_days: 1260` under `market_environment:` to take the
  handbook window deliberately, or `252` to keep the old one (the handbook
  permits it, provided the window is stated — which every surface now
  does). `python -m deltadewa.ips_config --check` lists the key as missing
  until then. The first weekly digest after the switch reports the window
  change instead of a SKEW-percentile move.

### Removed

- **#312** — the matplotlib half of `deltadewa/visualization/` is retired:
  `base.py` (`OptionCharts`), its five mixins (`crash_charts`,
  `greeks_charts`, `pnl_charts`, `scenarios`, `theta_charts`),
  `convenience.py` and `_protocols.py`, with the 7 test files that exercised
  only them (51 tests; the suite goes 2774 → 2723, no surviving test edited).
  Also removed: the five `Styler.background_gradient` functions in
  `formatters/dataframes.py` (they imported matplotlib lazily, had no caller
  and no test) and the matplotlib axis-formatter factories in
  `formatters/values.py`. `matplotlib`, `pillow` and their five transitives
  leave `poetry.lock` (78 → 71 packages).

  The two halves had zero import edges between them, verified before
  anything was deleted. The production image is unchanged: both packages
  were `dev`-group only. Recorded rather than acted on: nothing reads
  `OptionPortfolio.monte_carlo_results` back any more. See
  `docs/part-x-coverage.md`.

- **#279** — the leftover Jupyter layer is retired: `deltadewa/dashboard/`
  (12 modules), `deltadewa/widgets/` (11), `deltadewa/config.py`, their 253
  tests, the symbols they were the last caller of
  (`formatters/gradients.py` and `formatters/html.py` whole, plus
  `create_diverging_style`, `apply_table_preset`, `update_export_dir`,
  `create_default_portfolio`, `get_days_to_furthest_maturity` and
  `StaticProvider.from_assumptions`), the unread
  `dashboard_config_*.yaml` presentation surface (template, four
  `examples/dashboard/` presets, and `docs/dashboard-config-guide.md`), and
  the entire ipywidgets/Jupyter dependency stack — `poetry.lock` drops from
  166 to 80 packages and IPython is no longer installed at all.

  Stage 4.3 had deleted the notebooks that were this layer's only product
  consumer but deliberately left the layer itself; this closes that. The
  orphaning was verified **import-path-qualified**, because three retired
  modules shared a bare name with a live `analysis/` module
  (`roll_status.py`, `position_aging.py`, `stress.py`). Symbols that lost
  their last caller but were kept are annotated at the function.

  Two findings are recorded rather than acted on: `triggers.rally_rebalance_pct`
  is validated and documented but read by nothing (the handbook's ["Rule 2 —
  Market Rally Rebalance
  Trigger"](https://qwertytam.github.io/deltadewa-handbook/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger)
  was never built), and the matplotlib half
  of `deltadewa/visualization/` is a second orphan set of the same shape.
  See `docs/part-x-coverage.md`.

  *[Link repointed 2026-08-19: this entry originally cited an anchor inside the
  handbook's `HANDBOOK.md`, which became a stub when the handbook was extracted
  to its own repo (#246). It now points at the same section on the published
  site. The finding recorded above is unchanged.]*

### Fixed

- **#326** — the strike ladder had three distinct dead ends and one
  undifferentiated paragraph for all of them, so a panel showing only its
  own inputs could mean "you typed something unparseable", "the book has
  no underlying to size against", or "every rung you asked for is
  unsolvable". Each now renders as its own notice, via a new
  `app/panel_guard.panel_notice` with a `NoticeKind` of `INPUT` /
  `BLOCKED` / `EMPTY` / `ERROR`. A panel that *raised* remains
  `safe_render`'s job — unchanged; a panel that *returned an empty
  result* is a different failure and gets the new `EMPTY` state, which
  names every unsolvable rung and its reason and draws no table at all. A
  partial solve keeps its table and lists the rest under "Unsolvable".
  `safe_render` also takes a `blocked_hint`, so the sizing and ladder
  panels can say which zone to go fix.

- **#334** — the expiration calendar and position-aging tables netted a
  long and a short leg in the same row to one figure, so a real offsetting
  pair rendered as `$0`/`$0` — indistinguishable from an empty row. The net
  is still the headline (it is what unwinding the row realises today), but
  a new frozen `analysis.position_aging.SignedTotals` now carries the long
  and short sides separately, `contracts`/`position_value`/`position_theta`
  delegate to it as properties so there is one source of truth for net
  vs gross, and a row mixing sides renders an `L … · S …` line beneath the
  net. A row that both offsets *and* nets to ~zero is flagged amber, so the
  one case the issue was about is the one case that draws the eye.

- **#316** — the sizing workbench and strike ladder seeded their maturity
  dials from a hardcoded `0.5`/`0.5, 1.0, 2.0` rather than from policy, so
  a program that buys 18-month protection opened both panels on tenors it
  does not trade. A new optional `maturity_selection:` IPS section
  (`entry_tenor_years` / `maintain_min_years` / `maintain_max_years`,
  validated `0 < min <= entry <= max`) now owns them. **Additive and
  non-breaking** — omit the section and the built-in 1.5/1.0/2.0 defaults
  apply. The dials stay user-editable; the IPS only decides where they
  start.

- **#330** — the time-x-price stress heatmap sorted its price index
  descending, which on Plotly's bottom-to-top categorical axis put the
  lowest spot at the top, inverted relative to the spot-x-vol heatmap
  beside it. Sorted ascending. Confirmed to be an axis-orientation fix
  only: `matrix`, `text` and `y_labels` all derive from the same
  `pivot.index`, so no cell can be mispaired with its label.

- **#364** — the weekly digest's body build (market-data read through
  rendering the markdown/html strings, `weekly_report.build_and_render`)
  is now guarded: a raise from an input this module doesn't control (a
  provider outage, a repricing edge case) used to take the whole cron job
  down unhandled. `main()` now writes no files at all on a build failure —
  not even a partial one, so next week's digest still compares against
  last week's real snapshot — logs and prints the failure, sends a
  best-effort plain-language alert email when `--send-email` was
  requested, and exits `3` (new, alongside the existing `0`/`1`/`2`). The
  digest heartbeat contract stays exact: `DIGEST_HEARTBEAT_URL` is pinged
  only on a confirmed send of a real digest (outcome `0`) — refused,
  delivery-failed, and build-failed all leave it un-pinged, on purpose.
- **#375** — the crash-convexity figure and the digest's §2 Protection
  section now name any long-put leg they silently excluded for being
  already expired (#362's fix), instead of the exclusion being invisible.
  `CrashConvexityResult.excluded_expired` and
  `ProtectionSection.excluded_expired_legs` carry the dropped legs
  hedge-only — a short leg or expired call was never in the figure and
  never appears in the caveat. Rendered as a caveat line on `/monitor`'s
  compliance strip and as a note block after the digest's §2 table.
- **#365** — `OptionPortfolio.add_position` refuses to add a maturity that
  is already at or before the book's valuation date by default
  (`reject_expired=True`), naming both dates in the error. Restore paths
  (`persistence.py`'s JSON/YAML importers) opt out explicitly — a real
  historical or autosaved book can legitimately hold a leg that expired
  after being added, and refusing the whole file over one such leg is the
  wrong failure mode. The importer CLI and `/design`'s import button both
  surface an advisory naming any already-expired legs found on import.
  `analysis/position_aging.py` gains an `EXPIRED` bucket (sorting ahead of
  `URGENT`) for `days_to_expiry <= 0`, matching the same boundary.
- **#377** — the market-data refresh job's own `LIVE` tally only proved a
  write happened *in that process*; nothing confirmed the app could
  actually read it back, which was #300's original acceptance criterion
  for this job. `refresh_all()` now returns `(live, total)` — `live`
  maps each series that fetched live to the `fetched_at` its write
  recorded — and a new `verify_read_back()` re-reads each of those
  series through a **separate, read-only** `CboeFredProvider` over the
  same resolved `cache_dir`, rather than trusting the writer's own
  tally. A series verifies iff the re-read doesn't raise and its
  `fetched_at` is `>=` (not `==`) what was recorded: `vix`/`vix_history`
  share one on-disk cache key, so the second write legitimately
  overwrites the first's `fetched_at` on every healthy run, and an
  exact-equality check would falsely flag that pair as a
  write-readability failure every time. `main()` gains exit code `3`
  (fetched live, but none of it read back — distinct from exit `2`,
  nothing fetched live at all); exits `2` and `3` both withhold the
  heartbeat ping, same as before.
- **#378** — nothing verified that the read-only Dash app and the
  refresh job actually resolve `DELTADEWA_CACHE_DIR` to the same
  directory at runtime; `default_cache_dir()`'s docstring had overclaimed
  they "agree by construction," true only of the *resolution logic*, not
  of the two `compose.yaml` literals that actually feed it. The refresh
  job now writes a small manifest (`write_cache_manifest`, `_policy.py`)
  into its resolved `cache_dir` on every run, recording that path,
  when it ran, and each series' `fetched_at`, independent of whether
  #377's read-back check passes. A new `/health` boot-wiring check,
  `cache_manifest_matches`, reads that manifest (`read_cache_manifest`)
  and compares its recorded `cache_dir` against what the app process
  itself resolved — a missing or mismatched manifest degrades `status`
  (HTTP stays 200, per #309). `compose.yaml` hardcodes both services'
  `DELTADEWA_CACHE_DIR` identically today, so this is a detector for
  future drift (#378 is scoped P2), not evidence of a divergence
  happening now.

- **#386** — RUNBOOK §4's routine deploy steps rebuilt the image and cut
  over in the same breath, so a breaking IPS schema change (config baked
  in at build time) only surfaced as a live 500 after cutover, with no
  step in between to catch it. §4 now runs
  `docker compose run --rm app python -c "..."` against the freshly built
  image before cutover — `run --rm` reaches the new image in a throwaway
  container; `exec` would only reach the old one still running — and
  states the "config is baked in at build time" fact once, in §4, instead
  of only in §5. §5's own policy-edit procedure had the same gap (a single
  rebuild instruction with no explicit cutover step) plus a verify `curl`
  that didn't mention `boot_wiring.ips_loaded`; `/health` is 200 even when
  degraded by design (#309), so a bare 200 there doesn't catch a policy
  that failed to load or a rebuild that was never cut over. Both fixed the
  same way: an explicit rebuild-then-cutover pair, and a verify step that
  names the boot-wiring check to look at instead of just the status code.

- **#381** — `_serve_layout()`'s chrome build and the `/health` route both
  called `assess_market_environment`/`build_provenance_ledger` outside any
  guard; `panel_guard.safe_render` (#363) covers every panel below them,
  but a raise one layer up took the whole page, or the endpoint the
  dead-man's-switch reads, with it. A new `panel_guard.safe_chrome`
  (reusing the existing `NoticeKind` vocabulary rather than a second
  notice idiom) now wraps the chrome build, degrading to a banner louder
  than any real freshness warning — silence there would otherwise read as
  "all inputs fresh." `/health` gets its own independent try/except around
  a freshly-called `_assess_provenance()`, never a value shared with the
  page render (the isolation `panel_guard`'s own docstring warns a shared
  precomputed value would defeat, #376), and reports `status: "degraded"`
  plus a named `provenance_error` at HTTP 200 rather than a 500 — so the
  dead-man's-switch stays alive and diagnosable instead of dying with the
  fault it exists to report (#364's shape, one layer up).

- **#385** — an unloadable `ips.yaml` was logged and dropped
  (`state.py`'s `except IpsConfigError`), so both `/monitor` and `/design`
  could only say "see the server log at startup" for a message that was
  one `str(exc)` away. `ProgramState.ips_load_error`/`ips_path` now carry
  the parse error and the attempted path forward from `load()`'s except
  block; a new `app/ips_notice.build_no_ips_layout` renders the exact
  message on both pages, plus the container-vs-host caveat — the file
  named is the one baked into the running container at its last build,
  not necessarily the host's current copy, which is #386's subject and
  exactly where the two can differ.

- **#323/#357** — there was no in-app navigation at all: switching pages
  meant editing the URL by hand, and a long single-scroll `/design` had
  no way to jump to a section. Cross-page nav (`chrome.py`'s
  `build_page_nav`/`nav_items`) sits in the shared chrome as a sibling of
  `safe_chrome`'s guarded provenance banner, not inside it — nav has no
  data dependency and must survive a banner failure. In-page nav is a
  derived "jump to" TOC (new module `app/section_nav.py`), not a
  scroll-tracking rail — a scroll-spy needs either a real `assets/*.js`
  file (the one class of product code this repo's gate cannot see) or
  constant `dcc.Interval` polling, and #358 had already declined
  client-side machinery for the same reason. Every panel under
  `pages/design/` gets one `SECTION: SectionSpec` constant driving both
  its heading and its TOC entry, so the TOC cannot drift from the
  rendered page without a test catching it.

- **#358** — the strike ladder's results table had no way to sort by any
  column (e.g. cheapest by Premium, highest Achieved convexity). A small
  server-side sort over the domain objects (`ladder.py`'s
  `_sort_rungs`/`_toggle_sort_state`), per #390's decision — not a
  `dash_table.DataTable` migration, since DataTable cells are data, not
  the `verdict-badge` components this table renders. Every comparator
  normalizes to `float` so there's one numeric ordering, not a mixed
  `float | int | bool` union; the sort is stable, so tied rows keep their
  original order across re-renders.

- **#388** — no `@media print` block existed at all, so a Chromium
  print-to-PDF of either page split table rows and panel headers across
  page boundaries wherever the page height happened to land.
  `break-inside: avoid` (plus the legacy `page-break-inside` fallback) on
  `/design`'s `.panel` wrapper and `/monitor`'s five per-section wrappers,
  and on every `<tr>` across all four table classes in the app; no
  on-screen change, since every rule is scoped inside `@media print`.
  `table-header-group` on `<thead>` (so a table spanning a break repeats
  its header) does not actually take effect under Chromium's headless
  print-to-PDF path — a confirmed engine limitation, not an app defect —
  recorded separately as #404 rather than reopening this issue.

- **#315** — the five scenario-numbers headline figures on `/monitor`
  (Hedge value shocked, Hedge gain, Underlying loss, Net, Offset ratio)
  had no hover definition, unlike Offset ratio's own pre-existing one; a
  returning operator or partner had to re-derive what each meant from
  memory. Each label now carries a native `title=` tooltip naming the
  exact field it reads (`monitor_scenario.ScenarioResult`'s own
  docstring), so the tooltip can't drift from the engine; Hedge gain's
  also names the roll plan, not the number itself, as what decides
  whether a large loss away from the crash scenario is worth acting on.

- **#320** — the nightly offsite backup (`ops/backup-exports.sh`) was
  unencrypted, plaintext at the remote and in every clone of it. The push
  is now `age`-encrypted to two independent recipients — the operator's
  own key and a second key deliberately escrowed for the continuity
  scenario (`docs/continuity-annex.md`); either alone decrypts a backup.
  What the nested `exports/.git` repo tracks changed shape from the raw
  files directly to a single encrypted archive, rebuilt only when content
  actually changes — `age`'s ciphertext is non-deterministic even for
  identical input, so a naive diff-the-ciphertext check would re-commit
  every single night regardless of whether anything did.
  `SECURITY.md`/`docs/RUNBOOK.md`/`docs/continuity-annex.md` were all
  updated in the same change. `.env` still never rides this channel,
  encrypted or not — that exclusion was always architectural (host-only,
  never through a container's `env_file`), not a plaintext-vs-encrypted
  trade this closes.

## [0.7.0] - 2026-08-11

Phase 3 close-out work merged since `v0.6.0` — clock/day-count
correctness, the notebook retirement, and the defect-driven docs pass:

- **#182** — `deltadewa/clock.py`, a single program trading-day source
  (`program_trading_date`, `days_between`) replacing ad hoc
  `datetime.now()`/timestamp-subtraction day counts across the package —
  fixes a day-count floor that crossed roll/expiry triggers a day early
  and a UTC clock that rolled the book's valuation date at 20:00 ET (#265).
- **Stage 4.3** — both Jupyter notebooks, `example.py`,
  `deltadewa/widgets/health_dashboard.py` (the gauge wall), and the
  `nbstripout`/`nbqa`/`jupytext` toolchain retired — `/monitor` and
  `/design` cover what they used to (#242, #263).
- **#247** — convexity-cliff panel ported to `/design`.
- **#245/#249** — `config/ips.yaml` and `config/dashboard.yaml` gitignored
  in favor of tracked `.example.yaml` templates (#248);
  `examples/ips/ips_default.yaml` sanitized of the live-looking values it
  had mirrored since the first IPS commit, closing the gap #245's own
  audit missed (#257). #245 itself stays open — the current-state fix is
  complete, but the exposed git history still needs a remediation
  decision; see `SECURITY.md`.
- **#243/#244** — ops hardening: `BACKUP_REMOTE` required with no
  hardcoded fallback and self-healing on every run (not just first init),
  log rotation for the deploy-owned log stanza, `docs/RUNBOOK.md` scrubbed
  of the real backup-repo host/alias and SMTP provider specifics (#250).
  Follow-up hardening: `su` directive fix for the logrotate deploy stanza
  (#254), environment beating `backup.env` for `BACKUP_REMOTE`/
  `HEARTBEAT_URL` precedence (#255), and verifying the remote before
  pinging the heartbeat on a clean-tree backup run (#256).
- **Stage 4.5 — Phase 3 defect-driven docs** (#170, #179, #180, #185, #268)
  — `QUICKSTART.md`'s examples rewritten against the real API (every one
  crashed on import; #170); stale American-only/notebook-era references
  corrected in `valuation.py`, `OptionPortfolio`, and the dead `dashboard/`
  layer (#179); `BatchPricer`'s false thread-safety claim corrected — safe
  today because concurrent workers share one valuation date, not because
  the global `evaluationDate` goes untouched, and `OptionValuation`'s
  numeric theta fallback additionally mutating it mid-computation was
  flagged, not fixed (#180, tracked separately as #266); four `#185`
  negligible-nits items (cache-key collision between VIX and SKEW spot
  reads, a relative rather than absolute spot bump, a proof the
  double-fallback-returns-0 gamma path is unreachable) plus the flaky
  `test_monitor.py` DTE assertion found by `gate-runner` mid-verification
  (#267, now closed).
- `CHANGELOG.md` (this file), `CONTRIBUTING.md`, `SECURITY.md` added —
  none existed before (#185 item 5, #269). `SECURITY.md` names #245 as
  the still-open git-history remediation decision rather than presupposing
  it resolved.

## [0.6.0] - 2026-08-10

Bug fixes on top of the `M2.6`/`M2.7`/`M2.8` work below — no new milestone
content, just loose ends (#234–#239):

- `reporting/weekly_report.py`: stop the report contradicting the digest
  it's embedded in (#234).
- Docker: non-root container user with self-healing `exports/` ownership
  (#235), and the entrypoint ownership + backup dead-man's-switch fix
  (#237/#238).
- Market-data refresh job: always fetch live and stop counting cache hits
  as refreshes (#239).

## [0.5.0] - 2026-08-07

- **M2.5 — The design workbench** (#223, #226) — the `/design` page:
  position editor, roll planning, stress testing, exploration panels.
  Pinned the planning zone's crash basis against the engine (#225).
- **M2.6 — Headless report, cron, and backup (the heartbeat)** (#227) —
  the weekly digest, market-data refresh job, offsite `exports/` backup,
  and a two-check dead-man's-switch; closes Phase 2. Refactored the
  digest's email delivery to a provider-agnostic SMTP transport (#229).
- **M2.7 — Restore the Part X coverage the Dash rebuild dropped** (#231)
  — five surfacing-gap regressions found by a Part X re-audit (#230):
  Vega Sufficiency, the net-delta scalar, a new `/design`
  market-environment panel (carrying the decision matrix), and the
  convexity÷carry ratio (`analysis/hedge_efficiency.py`, new).
- **M2.8 — Delta Drift, Vega Term Exposure, and the entry-timing VIX
  policy leak** (#232).

## [0.4.2] - 2026-08-04

- Monitor scenario curve panel (#221).

## [0.4.1] - 2026-08-04

- **M2.3 — Deploy the thin app** (#216) — close-out; the Dash skeleton
  verified live.
- **M2.4 — The monitor (lead with the crash)** (#217) — the crash-led
  `/monitor` page: book review, IC/board reporting. `docs/RUNBOOK.md` §5
  updated for the now-live monitor (#219).
- CLI portfolio import (#218).

## [0.4.0] - 2026-08-03

Phase 1 close-out and the start of Phase 2, tagged together:

- **M1.6 — Skew-aware crash shock** (#199, #200).
- **M1.7 — Unify the crash-shock skew across book and candidate
  surfaces** (#201, #203).
- **M1.8 — `CrashShock`: thread the crash pricing basis as one value
  object** (#204, #205).
- **M1.11 — Clock-shift determinism probe** (#206–#208) — the
  `make test-clockshift` matrix; see `CLAUDE.md`'s "Environment &
  commands" for why it's advisory, not gating.
- Security dependency updates (#202).
- **M2.1 — Extract the compute layer** (#210, #211) — a shock-driven
  pricing primitive with a pluggable vol mapping, behind the widgets.
- **M2.2 — Dash skeleton + shared layer** (#212) — the two-page app
  scaffold and `state.ProgramState`. Observation provenance (#213).

[Unreleased]: https://github.com/qwertytam/deltadewa/compare/v5.1.0...HEAD
[5.1.0]: https://github.com/qwertytam/deltadewa/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/qwertytam/deltadewa/compare/v4.0.0...v5.0.0
[4.0.0]: https://github.com/qwertytam/deltadewa/compare/v3.0.0...v4.0.0
[3.0.0]: https://github.com/qwertytam/deltadewa/compare/v2.0.1...v3.0.0
[2.0.1]: https://github.com/qwertytam/deltadewa/compare/v2.0.0...v2.0.1
[2.0.0]: https://github.com/qwertytam/deltadewa/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/qwertytam/deltadewa/compare/v0.11.0...v1.0.0
[0.11.0]: https://github.com/qwertytam/deltadewa/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/qwertytam/deltadewa/compare/v0.9.3...v0.10.0
[0.9.3]: https://github.com/qwertytam/deltadewa/compare/v0.7.0...v0.9.3
[0.7.0]: https://github.com/qwertytam/deltadewa/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/qwertytam/deltadewa/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/qwertytam/deltadewa/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/qwertytam/deltadewa/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/qwertytam/deltadewa/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/qwertytam/deltadewa/releases/tag/v0.4.0
