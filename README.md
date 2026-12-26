# deltadewa

SPX tail-risk hedging system — a two-page Dash app, IPS-driven, QuantLib-priced.

## Overview

`deltadewa` is a hedging dashboard for a single-name **SPX tail-risk /
downside-protection** program. One Dash app (`deltadewa/app/`) serves two pages off a
shared server-side `ProgramState`, each targeting a different audience:

- **`/monitor` — Monitor & Report**: read-mostly view of the current book for routine
  checks and IC/board reporting, led by the crash scenario.
- **`/design` — Hedge Design**: the analyst's workbench — position editor, roll table,
  sizing workbench, strike candidate browser, ladder composer, monetization planner, and decision matrix.

The program policy lives in `config/ips.yaml` (carry budget, convexity targets, drawdown
tolerance, roll and monetization triggers). Methodology is drawn from the
[deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook) repo and
published at <https://qwertytam.github.io/deltadewa-handbook/>, extracted out of
this repo's `docs/` so it can be read and reused on its own.

**The book is priced on a feed**: spot and each option's implied volatility
from a licensed option chain, and the risk-free rate from FRED (see
`docs/market-data.md`, "Pricing inputs: the feed"). The dividend yield is the
one pricing input you type. The app itself never fetches: a nightly refresh
job does, and when it fails the app prices on the last good close and says so.

## Features

- **Crash convexity & payoff-vs-premium multiple** — hedge P&L at the IPS crash scenario
  (`convexity.crash_scenario_pct`); realised payoff vs. cumulative carry paid
- **Net carry** — annualized theta as % of notional; tracked against the IPS carry budget
- **Market-environment tiers** — VIX term structure (contango / flat / backwardation),
  SKEW-index percentile, vol-regime percentile
- **Roll Status** — per-position moneyness drift, time decay, and roll-up cost ladder
- **Vega sufficiency, delta drift, convexity cliff** — banded against IPS policy on
  `/design`
- **Ladder composer, strike candidate browser, monetization planner** — drive the
  `/design` page's PLANNING zone
- **Decision matrix** — structured roll / monetization / re-risk checklist
- **Program report** — IC/board format: the full weekly report, linked from the emailed digest
- **IPS policy contract** — carry budget, convexity and drawdown targets, roll/rally/
  monetization triggers (`config/ips.yaml`)
- **Live market data (CBOE/FRED; MarketData.app for the option chain)** (optional; disk-cached with a policy-driven TTL
  — `market_environment.data_ttl_minutes` in `config/ips.yaml`; automatic offline
  fallback)

## Pricing

### SPX — European (default)

SPX options are **cash-settled European** with no early-exercise value. Price them with
the analytic Black-Scholes engine by setting `exercise_style: "EUROPEAN"` on each
position (see `examples/portfolios/spx_protective_put.yaml`). The American approximation
**overstates put values** for SPX and must not be used.

### SPY / single-name equities — American (secondary)

For underlyings with potential early exercise (dividends, physically-settled single-stock
options), omit `exercise_style` or set it to `"AMERICAN"`. This selects the
**Bjerksund-Stensland** analytical approximation via QuantLib.

#### Bjerksund-Stensland Model

The Bjerksund-Stensland model provides fast, closed-form American option pricing that:

- Handles early-exercise features for dividend-paying underlyings
- Works for both calls and puts
- Delivers near-instantaneous Greeks without lattice or PDE overhead

Both engines share the same `OptionValuation` interface in `deltadewa/valuation.py`;
exercise style is selected per-position in the portfolio YAML.

## Installation

### Prerequisites

- Python 3.11. CI and the Docker image test only 3.11; `pyproject.toml`
  allows `>=3.11,<4.0`, and `poetry env use 3.11` selects the interpreter
  when more than one is installed.
- Poetry 2 (for dependency management), installed with `pipx`, as CI does.
- `age`, only to run the backup tests (see
  [CONTRIBUTING.md](CONTRIBUTING.md#setup)): without it that whole suite is
  skipped, not failed.

### Setup

1. Clone the repository:

```bash
git clone https://github.com/qwertytam/deltadewa.git
cd deltadewa
```

<!-- markdownlint-disable-next-line -->
2. Install Poetry (if not already installed):

```bash
pipx install "poetry>=2.0,<3"
poetry --version   # must print 2.x; if "poetry" is not found, run `pipx ensurepath`
```

   Optional: `poetry config virtualenvs.in-project true` puts the
   environment in `.venv/`, where an editor finds it (CI sets it too).
   `poetry run` works without it.

<!-- markdownlint-disable-next-line -->
3. Install dependencies, the browser the app tests drive, and the commit
   hooks:

```bash
poetry install
poetry run playwright install chromium   # tests/test_app needs it
poetry run pre-commit install            # once per clone
```

   `poetry install` installs the Playwright package but not Chromium; without
   the second command the app tests error on a fresh clone.

<!-- markdownlint-disable-next-line -->
4. Copy the config templates and fill in your own program's policy (they
   hold real values and are gitignored — see [Configuration](#configuration)):

```bash
cp config/ips.example.yaml config/ips.yaml
```

   A line that ends in a `# EXAMPLE VALUE` comment is a policy choice that is
   yours to make: set the value to your program's own, then delete the
   comment. (The unmarked required keys are reasoned starting points, which
   the template's header explains.) The app runs on the template but says so, in every page's
   header and in `/health`, until the last marker is gone.

<!-- markdownlint-disable-next-line -->
5. Run everything through `poetry run` (for example
   `poetry run python -m deltadewa.app` or `poetry run pytest`); it needs no
   activation step. (Poetry 2 removed `poetry shell`.)

## Dashboard Organization

The Dash app serves two pages off one shared server-side `ProgramState`, each with
its own audience and purpose.

### 📋 `/monitor` — Monitor & Report

Read-mostly view of the current book, for routine checks and IC/board reporting.

Five zones. Two are open by default: the action queue (one line per item,
the whole card under it) and **Where the program stands** (five cards: carry,
convexity, vega sufficiency, hedge efficiency and the net loss in the IPS
crash, with the market read under them). The other three are closed, with
their question and answer on the line that opens each:

- Crash scenario — spot/vol/quantity dials, payoff curve and scenario numbers
- Positions and rolls — each lot's roll action, the position ledger, the
  monetization schedule and the cost since inception
- Data and health — what prices the book and how old the prices are, and the
  word key

### 🛠️ `/design` — Hedge Design

Workbench mode: load a book and design changes to it. Three zones:

- **BOOK** — position editor, underlying quantity with net-delta readout,
  guarded import/export
- **PLANNING** — market data (what prices each lot, with the emergency
  override), market environment, sizing (with vega sufficiency), strike
  candidates, ladder composer, roll table, hedge rebalance triggers, delta
  drift, convexity cliff, monetization
- **EXPLORATION** — spot × vol and time × price heatmaps, Monte Carlo
  distribution, vega term exposure

Plus the **weekly digest** (`deltadewa/reporting/weekly_report.py`) — an emailed
four-zone digest (does anything need doing, the program at a glance, what changed)
linking to the full report, which carries the Part VII board/IC format, the decision
matrix and market context.

### Launch the dashboard

```bash
poetry run python -m deltadewa.app
```

Then open <http://127.0.0.1:8050/monitor> or `/design`. With no cached feed
the pages show only the Market data panel and say what to do (see
[QUICKSTART](QUICKSTART.md), Example 4).

## Quick Start

The canonical SPX tail-hedge book is in `examples/portfolios/spx_protective_put.yaml` —
two tranches of OTM long puts against a 1,000-unit SPX notional, with European exercise
style, entry tracking, and realistic implied-vol skew. Import it via the
**Import portfolio** control in `/design`'s BOOK zone.

### Per-position volatility

A portfolio file carries **no market input**: you never type a volatility.
Each held option's implied volatility is solved from its own quote on the
chain, so the book carries the market's skew. See
[yaml-config-guide.md](docs/yaml-config-guide.md#portfolios) for the file's
shape.

Scenario grids (stress tests) preserve that skew by scaling each position's
vol proportionally to a vega-weighted portfolio average. Use
`get_volatility_stats` to inspect it on a priced portfolio:

```python
from deltadewa.analysis import get_volatility_stats

stats = get_volatility_stats(portfolio)
print(f"Vega-weighted avg: {stats['avg_volatility']:.2%}")
print(
    f"Vol range:         {stats['min_volatility']:.2%} – {stats['max_volatility']:.2%}"
)
```

## Configuration

`config/ips.yaml` holds this program's real policy values — it is gitignored,
not shipped (#245), mirroring the repo's `.env` / `.env.example` split. Copy the
tracked template and fill in your own numbers before running anything:

```bash
cp config/ips.example.yaml config/ips.yaml
```

| File | Purpose | Guide |
|---|---|---|
| `config/ips.yaml` | Program policy — carry budget, convexity targets, drawdown tolerance, roll/monetization triggers | [yaml-config-guide.md](docs/yaml-config-guide.md) |

**The IPS is the only config the app loads.** There was a second,
presentation-only `config/dashboard.yaml` carrying gauge geometry; it lost its
last reader in Stage 4.3 and its last loader in #279, which retired the file,
its template, the `examples/dashboard/` presets and their guide. Its policy
content had already migrated into the IPS — see `docs/part-x-coverage.md`,
"`config/dashboard.yaml` had no reader — and then no loader (#279)".

A missing `config/ips.yaml` is different: the loader
raises, and every consumer degrades *visibly* rather than silently (`/monitor`
and `/design` render an explicit "No IPS policy is loaded" screen; the weekly
digest refuses to build). Copy the example rather than relying on that
fallback — it means the app is running without your program's real policy.

For the IPS, start from `config/ips.example.yaml` above (its `EXAMPLE VALUE`
markers are cleared one line at a time, as you set each value);
`examples/ips/ips_default.yaml` illustrates the same schema with the same
placeholder numbers. Nothing under `examples/` is this
program's real policy (#249).

## Project Structure

```ini
deltadewa/
├── deltadewa/
│   ├── analysis/          # metrics: carry, health, hedge triggers, market env, roll status, vol
│   ├── app/               # the Dash app: factory.py, chrome.py, pages/{monitor.py,design/}
│   ├── marketdata/        # CboeFredProvider, StaticProvider, provider interface
│   ├── portfolio/         # domain model: position.py, core.py, Monte Carlo, risk, factory
│   ├── reporting/         # weekly digest, program report, ConsoleReporter
│   ├── visualization/     # chart builders
│   ├── constants.py       # ExerciseStyle enum and shared constants
│   ├── ips_config.py      # IPS policy schema and loader
│   ├── persistence.py     # PortfolioSerializer (YAML/JSON round-trip)
│   ├── state.py           # ProgramState — the shared server-side book + IPS state
│   └── valuation.py       # OptionValuation (QuantLib pricing engine)
├── config/
│   ├── ips.example.yaml   # template — copy to ips.yaml and fill in
│   └── ips.yaml           # program policy (gitignored — real values, #245)
├── examples/
│   ├── portfolios/        # spx_protective_put.yaml, spy_collar.yaml, …
│   └── ips/               # policy presets
├── docs/
│   ├── market-data.md     # what prices the book and how old it is; read before trusting a number
│   ├── part-x-coverage.md # handbook-item → surface map; read before moving a panel
│   ├── RELEASING.md       # how a version is cut and tagged; keeps CHANGELOG.md current
│   └── yaml-config-guide.md
├── pyproject.toml
└── tests/
```

## Dependencies

- **QuantLib-Python**: Quantitative finance library for option pricing
- **Dash**: the web UI (`/monitor`, `/design`)
- **pandas**: Data manipulation and analysis
- **numpy**: Numerical computing
- **plotly**: Interactive charts
- **gunicorn**: production WSGI server

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for the
gate a change must pass and the project's actual workflow.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and this
repo's standing rule on operational values.

## License

See [LICENSE](LICENSE) file for details. See
[CHANGELOG.md](CHANGELOG.md) for release history.

## References

- [deltadewa-handbook](https://github.com/qwertytam/deltadewa-handbook) —
  methodology source of truth for the hedging program
- [QuantLib Documentation](https://www.quantlib.org/)
- Bjerksund, P., and Stensland, G. (1993). "Closed-Form Approximation of American
  Options"
- Hull, J. C. "Options, Futures, and Other Derivatives"
