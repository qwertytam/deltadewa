# YAML Configuration Guide

> **Navigation:** [README](../README.md) · [part-x-coverage.md](part-x-coverage.md) · [deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook)

`deltadewa` uses YAML in two unrelated ways. Keeping them straight matters:

- **`config/`** — the live file the app reads automatically at startup
  (`config/ips.yaml`). Edit it in place to change behaviour. It holds this
  program's *real* policy values and is gitignored, not shipped (#245) —
  before it exists, copy the tracked template:

  ```bash
  cp config/ips.example.yaml config/ips.yaml
  ```

  A missing `config/ips.yaml` isn't silently patched over with the example's
  placeholder numbers — `load_ips_config` raises, naming the file and
  pointing at the `.example`, and every consumer degrades visibly from
  there (see the README's Configuration section).
- **`examples/`** — sample files (`examples/portfolios/`, `examples/ips/`).
  Nothing reads these automatically. Portfolios are loaded by importing the
  file through `/design`; IPS presets are loaded by copying them over
  `config/ips.yaml`. Distinct from `config/ips.example.yaml`, which is the
  canonical one-time bootstrap template: `examples/ips/ips_default.yaml` is
  an illustration of the IPS schema carrying the *same* placeholder numbers
  as `config/ips.example.yaml`.

  **Nothing under `examples/` is this program's policy.** It used to be:
  `ips_default.yaml` shipped a byte-for-byte copy of the live
  `config/ips.yaml` until #249. Do not re-sync it against the live file —
  the repo deliberately carries one set of example policy numbers, not
  two that can drift back together.

## Portfolios

A portfolio YAML file has two top-level sections. It records what a person
knows and **no market input**: the pricing feed supplies spot, the
risk-free rate and every option's implied volatility, and a file that names
one is refused by name.

```yaml
book:
  dividend_yield:                # the one typed pricing input
    value: 0.015
    confirmed_at: null           # or an ISO timestamp with a timezone
  underlying_quantity: 5000.0    # optional, default 0.0
  symbol: "SPY"                  # optional, default "UNKNOWN"
  contract_size: 100             # optional, default 100

positions:
  - option_type: "put"
    strike_price: 95.0
    maturity_days: 30            # or: maturity_date: "2026-07-20"
    quantity: 50                 # positive = long, negative = short

  - option_type: "call"
    strike_price: 105.0
    maturity_days: 30
    quantity: -50
    exercise_style: "EUROPEAN"   # see below
    entry_spot: 100.0            # optional: spot at entry (roll-status drift)
    entry_premium: 3.50          # optional: cost basis (payoff ratio)
```

This is the shape `PortfolioSerializer.import_from_yaml()`
(`deltadewa/persistence.py`) parses — see
`examples/portfolios/spx_protective_put.yaml` for the canonical SPX
tail-hedge example, or `examples/portfolios/spy_collar.yaml` for a
multi-leg collar. A 2.x book (a `market_parameters:` section) does not load;
convert it with the script in tag `v3.0.0` (RUNBOOK §9).

An override, if a file carries one, is a mapping of `value`, `set_at`,
`reason` (why it was set; required) and, optionally, `reviewed_at`.

**`book`**: `dividend_yield` (a mapping with a `value`) is required.

**Each position** needs `option_type` ("call" or "put"), `strike_price`,
`quantity`, and **either** `maturity_date` (an ISO date string) **or**
`maturity_days` (an integer, relative to today).

Optional per-position fields:

- `entry_spot` and `entry_date` record the spot price and date the position
  was opened. They round-trip through export/import but aren't required to
  author a file by hand. Without them, Roll Status's moneyness-drift column
  shows `n/a` and the monetisation panel cannot compute an unrealised gain.
- `entry_premium` records the premium paid (or received) per index unit.
  Without it, the payoff-ratio column also shows `n/a`. It is not a recorded
  fill: an imported lot the chain does not quote is not priced.
- `structure_id` groups lots that trade as one structure.
- `exercise_style` sets the pricing engine for that position: `"EUROPEAN"`
  uses the analytic Black–Scholes engine, `"AMERICAN"` the American
  approximation. Omitted, it is taken from `ips.yaml`'s
  `pricing.exercise_style`. **SPX positions are `EUROPEAN`** — SPX options
  are cash-settled European and the American approximation overstates put
  values.

See `examples/portfolios/spx_protective_put.yaml` for a canonical SPX
tail-hedge example with the entry fields populated so every analytics panel
— roll status, payoff ratio, crash convexity and monetisation — produces
non-degenerate output once the feed prices it.

A JSON file the app exports carries every field it saves, plus a `metadata`
block, and is read back only with all of them present.

There's no per-position `symbol` override — every position uses
`book.symbol`.

### Loading a portfolio

`/design`'s BOOK zone has a guarded **Import portfolio** control
(`deltadewa/app/import_portfolio.py`). This is the only way a portfolio
YAML/JSON file gets into the app — nothing is auto-detected at startup.
The import is confirm-gated, because it replaces the shared `ProgramState`
book rather than opening a private session copy.

The filename field accepts a path, not just a bare name — e.g.
`examples/portfolios/spy_collar.yaml` loads that example directly, relative
to the process working directory, without copying it into the export
directory first. A bare name like `portfolio_book.json` still resolves
against the export directory.

## IPS policy (`config/ips.yaml`)

The Dash app loads `config/ips.yaml` at startup. If the file is missing or
fails validation the loader **raises**, and every consumer degrades visibly
rather than silently: `/monitor` and `/design` render an explicit "No IPS
policy is loaded" screen and the weekly digest refuses to build.

### `program.timezone` — the trading calendar

`program.timezone` (default `America/New_York`) is the market calendar the
program's day follows. It is **policy, not presentation**: QuantLib takes its
valuation date from the calendar fields of a timezone-aware datetime, so this
setting decides which day's close every position is priced against.

Before #182 the program's day was implicitly UTC, which rolled the whole book
forward at 20:00 New York — a US desk reviewing the book after dinner saw a
21-day SPX put drop 7.3% in value from the clock alone, with no market move
behind it. Set this to the exchange your program actually trades on.

An unrecognised zone is a load error, not a silent fallback: pricing the book
on a calendar the policy did not ask for is exactly the quiet wrongness the
loader exists to prevent.

To bootstrap the file, copy the canonical template —
`cp config/ips.example.yaml config/ips.yaml` — then edit every field it
marks `EXAMPLE VALUE`. `examples/ips/ips_default.yaml` is a second copy of
those same placeholder numbers, kept as a standalone illustration of the
schema; it is not a distinct posture and is not this program's policy
(#249). The schema (program identity, pricing style,
budget, convexity targets, drawdown tolerance, roll/rally/monetization
triggers) is defined and validated in `deltadewa/ips_config.py` — see that
module for the authoritative field list and validation rules rather than a
duplicate copy here.

## Dashboard config (`config/dashboard.yaml`) — retired

There is no second config file. `config/dashboard.yaml` held gauge
presentation geometry for `HedgeHealthDashboard`
(`widgets/health_dashboard.py`), the Jupyter gauge wall; that widget went in
Stage 4.3, its loader went in #279, and #279 retired the file, its
`.example` template, the `examples/dashboard/` presets and their guide.

The gauge *bands* that turned out to be policy had already been promoted
into `ips.yaml` (#241 and M2.7): the vega sufficiency band and the
convexity-cliff lines. Only geometry was lost, and #259/#260 both declined
to bring it back. See `part-x-coverage.md`,
"`config/dashboard.yaml` had no reader — and then no loader (#279)", and
"Where the vega band went", before adding a second config file.

## Live market data

This section covers the *configuration* surface. For the reading-by-reading
map — which series are observed, from which source, on what cadence, and
how the book is priced on them — see [market-data.md](market-data.md).

The deployed app always constructs a `CboeFredProvider` in **read-only**
mode (`deltadewa/app/wsgi.py`): it serves the shared disk cache described
below and never makes a network call of its own. `create_app` enforces
that structurally, rejecting a fetch-capable provider. The market-data
refresh cron is the only process permitted to fetch — see the RUNBOOK for
its crontab line.

`StaticProvider` is a synthetic no-I/O provider for tests and offline
runs. It is not constructed by the deployed app.

### Endpoints

Two public endpoints are used — no API key required:

| Source | Host | Data |
| --- | --- | --- |
| CBOE CDN | `cdn.cboe.com` | SPX, VIX9D/VIX/VIX3M/VIX6M/VIX1Y, SKEW (daily CSV) |
| FRED | `fred.stlouisfed.org` | VIXCLS, and the `pricing_feed.rate_series` Treasury series (daily CSV) |

The refresh job also calls `api.marketdata.app` for the SPX option chain,
with a token (RUNBOOK §4.1).

Data is delayed/end-of-day, not real-time. Check CBOE's and FRED's own
terms before redistributing pulled values outside this session.

### Disk cache and TTL

`CboeFredProvider` caches each successful response to disk (by default
`~/.cache/deltadewa/marketdata/`, or `DELTADEWA_CACHE_DIR` if set — the
deployed app and its refresh cron both point this at the `./cache` bind
mount, outside `exports/`, so they share one cache that never rides the
offsite backup) with a TTL per endpoint. A fresh entry within that window
is served from cache with no HTTP request. On network failure the provider
falls back to the last cached value (regardless of TTL); if no cached value
exists and the network is unreachable, a `MarketDataError` is raised.

The TTL is policy, not a provider constant: it comes from
`market_environment.data_ttl_minutes` in `ips.yaml` — the CACHED/STALE
boundary is "how old may data be before a decision shouldn't rely on it,"
which is a program decision. The provider's own constructor default
(15 minutes) only applies when no `ips.yaml` is available. Set it to
roughly 1.5x your own refresh cadence — a deployment on M2.6's daily
market-data cron wants a TTL comfortably past 24h, so ordinary cron
jitter doesn't flap the banner while one fully-missed refresh still reads
STALE. `config/ips.example.yaml` ships an illustrative value; your own
`config/ips.yaml` is gitignored and not shipped (#245).

### When a reading is missing

The app never falls back to synthetic data. A cache entry past the TTL is
served as `STALE`; a cache key with no entry at all raises, and the
affected surface reports `UNAVAILABLE`. Both states are shown in the
provenance banner rather than silently substituted. See
[market-data.md](market-data.md#how-freshness-is-graded) for the grades
and what each one means.

### The quarterly review (`review`)

Required, every key, with **no code defaults**. The steps of the review are in
[quarterly-review.md](quarterly-review.md).

| Key | Meaning |
| --- | --- |
| `interval_days` | The review falls due this many days after the last one (integer > 0) |
| `grace_days` | Worth a look for this long after that, then Do this. A breach decision lapses on the same day (integer >= 0) |
| `override_max_age_days` | Do this once an override has stood this long since it was set or last kept (integer > 0) |
| `dividend_yield_max_age_days` | The longest the typed dividend yield may go unconfirmed (integer > 0). Past it, the header and the digest say it is due. It does not degrade `/health` |

### Breach escalation (`breach_escalation`)

Required, both keys, with **no code defaults**. They apply to the three
compliance rows: carry budget, crash convexity and vega sufficiency.

| Key | Meaning |
| --- | --- |
| `decision_needed_after_weeks` | A breach standing this many weekly digests asks for a decision: act, amend or accept (integer >= 1) |
| `rearm_worsening_pct_of_edge` | An accepted breach asks again once the reading is further outside than when accepted by more than this percent of the band edge (> 0) |

### Keys that once had code defaults (#474)

`convexity.cliff_threshold_days`, `cliff_review_days`, `cliff_urgent_days`,
`triggers.roll_review_buffer` and `market_environment.vix_label_low_pct` /
`vix_label_high_pct` are required (the two `vix_label_*` keys are read by
nothing since #429 and go in 12e). `python -m deltadewa.ips_config --check`
names every missing one at once.

### The pricing feed (`pricing_feed`)

Required, every key, with **no code defaults**: the feed is the only source
of spot, the rate and each option's IV.

| Key | Meaning |
| --- | --- |
| `rate_series` | The FRED constant-maturity series standing for the book's one rate: `DGS1MO`, `DGS3MO`, `DGS6MO`, `DGS1`, `DGS2`, `DGS3`, `DGS5`, `DGS7`, `DGS10`, `DGS20` or `DGS30`. `DGS1` suits 6-18 month options |
| `feed_down_after_sessions` | How many sessions behind the newest one its source could have released the priced close (and the rate) may be before the program says PRICING FEED DOWN (integer > 0). The book is **still priced** on the last good close. Weekends, holidays and the hours before a release count for nothing. See `docs/market-data.md`, "Age in sessions" |
| `max_spread_pct` | Percent of mid. A quote wider than this yields no IV. The strikes a hedge ladder uses quoted 2-5% wide at the close in the spike |
| `override_warn_vol_points` | Vol points. The emergency override's review warns when an IV you type differs from the fetched one by more than this |

`market_environment.index_spot_divergence_warn_pct` (required) is how far the
CBOE index close may sit from the chain's own index level before `/health`
flags it, and before a spot override's review warns. `liquidity:` is
optional (`spread_warn_pct`, and optionally `open_interest_min`): without it
every held lot's quote is shown ungraded.

**Keys 3.0.0 removed or renamed** are refused by name, with what to do:
`pricing_inputs`, `pricing_feed.adopt`, `pricing_feed.chain_source`,
`pricing_feed.max_quote_age_sessions` (now `feed_down_after_sessions`),
`liquidity.observation_max_age_days` and
`market_environment.spot_divergence_warn_pct` (now
`index_spot_divergence_warn_pct`).

See [market-data.md](market-data.md#pricing-inputs-the-feed-9b-9c3) for the
rules these keys feed.
