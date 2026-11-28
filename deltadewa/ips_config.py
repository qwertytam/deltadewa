"""Typed loader for the hedge program policy file (``ips.yaml``).

The IPS ("Investment Policy Statement") config is the single source of
truth for hedge program thresholds and the pricing-engine default exercise
style — distinct from ``dashboard_config_*.yaml``, which is
presentation-only (gauge ranges).

``dashboard_config_*.yaml`` has neither a reader nor a loader: its only
consumer was ``widgets/health_dashboard.py``, deleted in Stage 4.3 with the
notebooks, and #279 deleted the Jupyter session loader that still parsed it.
The IPS is the sole config the shipping Dash app loads.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from itertools import pairwise
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from deltadewa.clock import DEFAULT_PROGRAM_TIMEZONE
from deltadewa.constants import ExerciseStyle

# The shipped template (#245) — the canonical key set an ips.yaml is
# checked against by `--check` below. Resolved from this module's own
# location, not the process cwd, so `python -m deltadewa.ips_config
# --check <path>` finds it regardless of where it's invoked from (a
# restore drill's scratch directory included) — the same reasoning
# _DEFAULT_IPS_PATH-style module constants elsewhere (weekly_report.py,
# refresh.py, import_portfolio.py) don't need, since they read
# config/ips.yaml itself, always relative to the container's own
# WORKDIR, never a path a caller hands in.
_EXAMPLE_IPS_PATH: Final[Path] = (
    Path(__file__).resolve().parent.parent / "config" / "ips.example.yaml"
)

# Optional sections whose absence means "this grading is off", not "this
# runs on built-in defaults" — the handbook gives no number to default to
# (8c / N10). --check reports them on their own line rather than under the
# "these have code defaults" message, which would be false for them.
_SECTIONS_WITHOUT_CODE_DEFAULTS: Final[frozenset[str]] = frozenset(
    {"liquidity", "strike_ladder", "pricing_feed"},
)

# CLI-only default (see main() below) — matches the cwd-relative default
# every other entry point (weekly_report.py, refresh.py,
# import_portfolio.py) uses for the live file, since --check with no
# argument is meant to answer "does the file this process would actually
# load still load."
_DEFAULT_IPS_PATH: Final[Path] = Path("config/ips.yaml")

# Defaults for the crash-repricing knobs that live alongside
# ``crash_scenario_pct`` in the ``convexity`` section. The crash *move* itself
# is single-sourced from ``crash_scenario_pct`` (never duplicated here); these
# knobs are the flat vol-bump magnitude, the deep-OTM skew steepening and the
# put-delta wing it is anchored to (M1.6/M1.7), and the intrinsic-floor toggle
# used by the M1.2 crash-repricing metric.
_DEFAULT_CRASH_VOL_SHOCK: Final[float] = 0.15
_DEFAULT_SKEW_STEEPENING: Final[float] = 0.0
_DEFAULT_SKEW_REFERENCE_DELTA: Final[float] = 0.10
_DEFAULT_CRASH_FLOOR_REPORTED: Final[bool] = True

# Hedge-efficiency band: crash payoff per dollar of annual carry, read against
# the handbook's own Interpretation of the Ratio table
# (https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/hedge-efficiency-ratio/#interpretation-of-the-ratio
# — "< 3 poor / 3 to 6 acceptable / > 6 attractive"). Policy rather than
# presentation because it answers a mandate question ("is this hedge worth the
# money"), the same class as the convexity band it sits beside.
#
# The link is pinned to handbook version 0.1, not the moving root: the two
# defaults below are transcribed from that table, so the citation has to keep
# naming the table they were transcribed from. A band revised upstream should
# show up as a decision to make here, not as a comment that quietly stops
# describing the constants under it. Drop the /0.1/ segment for the current
# page.
_DEFAULT_EFFICIENCY_MIN_RATIO: Final[float] = 3.0
_DEFAULT_EFFICIENCY_MAX_RATIO: Final[float] = 6.0

# Default for the target-delta-ratio that lives alongside the
# delta_ratio_deviation thresholds (4.2: renamed from delta_drift, #335 —
# "delta drift" is the handbook's name for a different metric, Part X §13's
# scenarios.calculate_delta_drift) in the ``triggers`` section. A tail-hedged
# book is deliberately net long (deep-OTM puts offset only a sliver of equity
# delta), so deviation is measured from this stated net-delta-to-equity ratio
# rather than distance from full delta-neutrality.
_DEFAULT_TARGET_DELTA_RATIO_PCT: Final[float] = 90.0

# Defaults for the expiry / theta trigger thresholds that
# ``HedgeTriggerThresholds`` previously hardcoded. Sourced here so ``from_ips``
# can map every threshold and no policy value stays on a dataclass literal.
_DEFAULT_EXPIRY_URGENT_DAYS: Final[int] = 7
_DEFAULT_EXPIRY_SOON_DAYS: Final[int] = 21
_DEFAULT_THETA_COST_EXCELLENT_PCT: Final[float] = 1.0

# Gamma-drift bands, in % of the hedged equity that net delta shifts per 1% spot
# move (``|gamma| * spot / |underlying_quantity|`` — book-size-independent).
# A tail hedge is deliberately gamma-light: the canonical SPX book reads ~1.3%.
_DEFAULT_GAMMA_DRIFT_MODERATE_PCT: Final[float] = 2.0
_DEFAULT_GAMMA_DRIFT_HIGH_PCT: Final[float] = 5.0

# Default portfolio beta vs SPX for hedge sizing (see ``IpsSizing``). 1.0 means
# the protected book is assumed to move 1:1 with the index — the same implicit
# assumption the sizing framework carried before beta-adjustment, so a config
# without a ``sizing`` section reproduces the pre-beta sizing exactly.
_DEFAULT_PORTFOLIO_BETA: Final[float] = 1.0

# Vega sufficiency band, in % portfolio value change per +10 vol points (see
# ``IpsVega``). The handbook gives this metric no numeric band — only a
# Low<->High gauge — so it has to be calibrated to the scale the metric
# actually produces.
#
# M2.7 seeded it from ``config/dashboard.yaml``'s ``vega_sufficiency`` gauge
# (``max_val: 20`` and ``end: 50``) on the assumption that the gauge's numbers
# were a band. They were not: that gauge is a *signed, symmetric* display axis
# (-50..+50, green above +20, nothing bad above it), so ``end: 50`` was an axis
# bound rather than a ceiling. The resulting 20-50 band was unreachable — the
# shipped example books price at +1.8% to +2.7%, and no denominator brings them
# near 20 (option-book-relative they are ~1200-1800%), so ``/design`` read
# "outside band" on every book in the repo (#241).
#
# These values are calibrated instead to the metric as implemented, normalizing
# by total portfolio value (options **plus** underlying): ``spx_tail_20m``, the
# canonical SPX book, reads +2.70%, and ``spx_protective_put`` +2.29%. The band
# brackets that with room either side. Still a starting point to be set
# deliberately per program, not a derived constant — but one a real book can sit
# inside.
_DEFAULT_VEGA_SUFFICIENCY_MIN_PCT: Final[float] = 1.5
_DEFAULT_VEGA_SUFFICIENCY_MAX_PCT: Final[float] = 4.0

# Convexity-cliff thresholds, in days (see ``IpsConvexity``). Seeded verbatim
# from what ``config/dashboard.yaml`` carried for the Jupyter-only gauge before
# #241 removed it — ``parameters.convexity_cliff_days: 180`` became the region
# boundary, and the ``convexity_cliff`` gauge's ``mid_val: 90`` / ``min_val:
# 30`` became the REVIEW and URGENT lines — so promoting the metric to a policy
# surface did not silently change what a reading means. Unlike the vega band
# above, those three genuinely were grading lines, so the carry-over was sound;
# "when does decaying convexity force a decision" is a mandate question, not a
# display choice.
# Stays 180, not 150 (docs/canon-tail, #338 loose end). Both shipped
# templates decoupled their example ``cliff_threshold_days`` to 150
# specifically to break the numeric coincidence with
# ``triggers.roll_at_months_remaining * 30`` (6.0 * 30 == 180) — a
# pedagogical EXAMPLE VALUE, not a claim that 150 is a better module
# default. This constant is the sourced number (the migrated dashboard
# gauge boundary, above); 150 is not sourced to anything and would trade
# a real citation for an unsourced one just to kill a coincidence that
# only exists in the example file. A config omitting
# ``convexity.cliff_threshold_days`` gets this value, independent of
# whatever ``triggers.roll_at_months_remaining`` it carries — the two
# keys are read by different code paths and neither derives from the
# other.
_DEFAULT_CLIFF_THRESHOLD_DAYS: Final[int] = 180
_DEFAULT_CLIFF_REVIEW_DAYS: Final[int] = 90
_DEFAULT_CLIFF_URGENT_DAYS: Final[int] = 30

# Single source for the market-environment policy bands (see
# ``IpsMarketEnvironment``). Public because they are consumed across
# ``analysis.market_environment``, ``analysis.health``,
# and ``analysis.decision_matrix`` — no consumer
# redefines a band literal. The vol-regime band is decimal implied vol; the skew
# band is a percentile on 0-100 (converted to a 0-1 fraction at the consumer
# edge); the term tolerance is in VIX points.
DEFAULT_VOL_REGIME_LOW: Final[float] = 0.15
DEFAULT_VOL_REGIME_HIGH: Final[float] = 0.35
# 30/70, not the pre-4.2 25/75: the handbook settled its skew-percentile
# band at accumulate-below-30 / neutral / avoid-above-70
# (part-3/volatility-skew), and entry_timing_tree's Step 2 is a near-verbatim
# port of the handbook's decision-matrix table, which uses 30/70 — so this
# now matches the table the logic came from (#344).
DEFAULT_SKEW_LOW_PCTILE: Final[float] = 30.0
DEFAULT_SKEW_HIGH_PCTILE: Final[float] = 70.0
DEFAULT_TERM_CONTANGO_TOLERANCE: Final[float] = 0.5
# The trailing window, in trading sessions, the SKEW index is ranked over
# to produce the skew percentile (#317). The handbook ranks over a
# trailing five years "by editorial convention" and permits any other
# window "provided it states the window every time it quotes a percentile"
# (part-3/volatility-skew/#the-lookback-window) — which is why every
# surface quoting a skew percentile renders this window beside it.
# 1260 sessions ~= five years — the handbook's own window. Before #317 this
# was an unsourced 252 (~one year) spread across four call sites; the
# 2026-11-06 reading was 90.5 on 252 sessions and 87.6 on 1260 (both above
# the 70 cut, so that day's verdict did not move — but over the prior year
# the two windows labelled a third of sessions differently, the five-year
# window always the more expensive; see docs/market-data.md).
DEFAULT_SKEW_LOOKBACK_DAYS: Final[int] = 1260
# A percentile needs a distribution: fewer than two observations ranks the
# current reading only against itself (always the 100th percentile).
_MIN_SKEW_LOOKBACK_DAYS: Final[int] = 2

# Defaults for the entry-timing VIX thresholds (M2.8). Seeded from the
# values ``decision_matrix.entry_timing_tree`` used to hardcode as Python
# defaults, so moving them onto this policy surface does not silently
# change what a given VIX reading means. Private (unlike the bands above):
# entry_timing_tree's vix_* parameters are no longer defaulted at all — a
# caller must pass them explicitly (the M1.4/M1.5 fail-loud pattern) — so
# these are consulted only when loading ips.yaml, never as a function
# default elsewhere.
_DEFAULT_VIX_VERY_HIGH: Final[float] = 40.0
_DEFAULT_VIX_CAUTION: Final[float] = 25.0
_DEFAULT_VIX_LOW: Final[float] = 15.0

# How long a fetched market data value stays trustworthy. This is the boundary
# between a CACHED reading (good enough for a verdict) and a STALE one (not),
# so it is policy, not a provider implementation detail.
#
# This is also what a config that omits `data_ttl_minutes` silently gets
# (see IpsMarketEnvironment's dataclass default and resolve_data_ttl's
# ips_config=None fallback, both of which resolve here) — 15 minutes suits
# fetch-on-demand local use, but a deployment refreshed by cron needs a TTL
# exceeding its refresh interval (roughly 1.5x it — a daily refresh wants
# something past 24h), or every read will be STALE. A missing/unreadable
# ips.yaml on a cron-refreshed deployment hits this fallback, not a loud
# error, so it fails as silent permanent-STALE rather than a config error.
DEFAULT_DATA_TTL_MINUTES: Final[float] = 15.0

# How far the observed market spot may diverge from the book's hand-entered
# spot before /monitor's cross-check (analysis.spot_reading, #336) flags it.
# A display threshold, not a pricing one — nothing here feeds a calculation.
DEFAULT_SPOT_DIVERGENCE_WARN_PCT: Final[float] = 2.0

# How long a hand-entered pricing input may go unconfirmed before Batch 3d's
# provenance ledger (analysis.provenance) grades it AGING rather than FRESH.
# A review cadence, not a market fact: there is no feed to compare a
# hand-entered rate or IV against, so "stale" here means "nobody has
# re-confirmed this number in a while," and how long is acceptable
# genuinely differs by input — spot moves every session, a dividend
# assumption does not. See #367 and docs/market-data.md.
_DEFAULT_SPOT_MAX_AGE_DAYS: Final[int] = 1
_DEFAULT_VOLATILITY_MAX_AGE_DAYS: Final[int] = 7
_DEFAULT_RISK_FREE_RATE_MAX_AGE_DAYS: Final[int] = 30
_DEFAULT_DIVIDEND_YIELD_MAX_AGE_DAYS: Final[int] = 90

try:
    import yaml

    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


class IpsConfigError(ValueError):
    """Raised when an ips.yaml file is missing, malformed, or out of range."""


@dataclass(frozen=True)
class IpsProgram:
    """Identifies the hedge program, its instrument, and its trading day.

    ``timezone`` is policy rather than presentation: it decides which day's
    close a position is priced against, so it changes numbers, not just
    labels. Before #182 the program's day was implicitly UTC, which rolled
    the whole book forward at 20:00 America/New_York. See ``deltadewa.clock``.
    """

    name: str
    instrument: str
    timezone: ZoneInfo = DEFAULT_PROGRAM_TIMEZONE


@dataclass(frozen=True)
class IpsPricing:
    """Pricing-engine defaults for the program's instrument."""

    exercise_style: ExerciseStyle


@dataclass(frozen=True)
class IpsMarketEnvironment:
    """Policy bands that classify the market's hedge-cost environment.

    These drive the ``hedge_cost_verdict`` decision (CHEAP/FAIR/EXPENSIVE) and
    the vol-regime gauge, so they are policy, not presentation. This is the
    single source every consumer reads; no module redefines a band literal.

    Units:
        ``vol_regime_low``/``vol_regime_high`` are decimal implied vol
        (``0.15`` = 15%), compared against ``VIX / 100``.
        ``skew_low_pctile``/``skew_high_pctile`` are SKEW percentiles on 0-100,
        converted to the 0-1 fraction ``get_skew_percentile`` returns once at
        the ``assess_market_environment`` edge.
        ``term_contango_tolerance`` is in VIX points; slopes below it read FLAT.
        ``data_ttl_minutes`` is how long a fetched value stays trustworthy —
        the CACHED/STALE boundary, and so a policy decision about how old data
        may be before it stops supporting a verdict.
        ``vix_very_high``/``vix_caution``/``vix_low`` are VIX levels (vol
        points, e.g. ``40.0``), the entry-timing tree's three stops (M2.8) —
        see :func:`~deltadewa.analysis.decision_matrix.entry_timing_tree`.
        ``skew_lookback_days`` is the SKEW-percentile rank window in trading
        sessions (``252`` ≈ one year, ``1260`` ≈ five) — the denominator of
        the skew percentile the 30/70 band above is applied to, so it is
        policy, not a provider detail (#317).
        ``spot_divergence_warn_pct`` is a percent (e.g. ``2.0`` for 2%): how
        far the observed market spot may diverge from the book's
        hand-entered spot before ``/monitor``'s cross-check flags it — see
        :func:`~deltadewa.analysis.spot_reading.observe_spot` (#336). Display
        policy only; the observed reading never feeds a calculation.
    """

    vol_regime_low: float = DEFAULT_VOL_REGIME_LOW
    vol_regime_high: float = DEFAULT_VOL_REGIME_HIGH
    skew_low_pctile: float = DEFAULT_SKEW_LOW_PCTILE
    skew_high_pctile: float = DEFAULT_SKEW_HIGH_PCTILE
    term_contango_tolerance: float = DEFAULT_TERM_CONTANGO_TOLERANCE
    data_ttl_minutes: float = DEFAULT_DATA_TTL_MINUTES
    vix_very_high: float = _DEFAULT_VIX_VERY_HIGH
    vix_caution: float = _DEFAULT_VIX_CAUTION
    vix_low: float = _DEFAULT_VIX_LOW
    spot_divergence_warn_pct: float = DEFAULT_SPOT_DIVERGENCE_WARN_PCT
    skew_lookback_days: int = DEFAULT_SKEW_LOOKBACK_DAYS


@dataclass(frozen=True)
class IpsBudget:
    """Premium budget for the hedge program."""

    annual_carry_pct: float


@dataclass(frozen=True)
class IpsConvexity:
    """Target convexity (hedge payoff) range under a crash scenario.

    ``crash_scenario_pct`` is the single source of truth for the crash *move*
    (a signed percent, e.g. ``-25.0``) across every panel. ``target_min_pct``
    / ``target_max_pct`` are the required convexity band *at that depth* —
    the scenario is part of the band, not an independent dial: a convexity
    figure quoted at a different crash depth is a different number, not a
    looser or tighter reading of the same one. The handbook's own canon
    (`Typical Hedge Program Targets
    <https://qwertytam.github.io/deltadewa-handbook/part-7/typical-hedge-program-targets/>`_)
    states the pair together as +10%..+20% convexity **at -25% SPX** (4.2,
    #294/#344) — quoting the band without the depth it was measured at is
    what let the shipped example drift to -20% while the band stayed
    10-20% (#344; fixed docs/canon-tail).

    ``crash_vol_shock``, ``skew_steepening``, ``skew_reference_delta`` and
    ``crash_floor_reported`` are the crash-repricing knobs co-located here
    (see
    ``docs/repricing-methodology.md`` §5): the flat additive volatility bump
    applied at the crash spot, an optional deep-OTM skew steepening added on top
    of that bump and capped at each leg's own ~10-delta wing (M1.6/M1.7; ``0.0``
    keeps the flat bump), the put-delta magnitude of that wing (the anchor the
    steepening is calibrated to, e.g. ``0.10``), and whether the intrinsic-floor
    column is surfaced. ``crash_floor_reported`` is presentation policy and so
    stays off ``CrashShock``; ``False`` drops the floor from ``/design``'s
    sizing panel, the only live surface that reports it (#273).

    ``efficiency_min_ratio`` / ``efficiency_max_ratio`` band the hedge
    efficiency ratio (crash payoff per dollar of annual carry — see
    ``analysis.hedge_efficiency``). They live here rather than in ``budget``
    because the ratio is the convexity/carry trade-off itself, and because this
    section already carries a min/max band pair every consumer reads the same
    way.

    ``cliff_threshold_days`` / ``cliff_review_days`` / ``cliff_urgent_days``
    are the convexity-cliff policy (handbook Part X, "Time to Convexity
    Cliff"; ``HealthMixin.calculate_convexity_cliff_days``). The first is the
    *region boundary* — the remaining maturity at which a long put is treated
    as having entered the high-gamma zone where convexity decays quickly — and
    it is the value the metric is computed against. The other two band the
    resulting runway: at or below ``cliff_review_days`` the cliff is close
    enough to plan a roll, at or below ``cliff_urgent_days`` it is imminent.

    Unlike every other band in this class these are **one-sided**: more runway
    is unambiguously better, so there is no upper bound above which a reading
    turns bad. Consumers must not render them as a two-sided good-zone band.
    """

    crash_scenario_pct: float
    target_min_pct: float
    target_max_pct: float
    crash_vol_shock: float = _DEFAULT_CRASH_VOL_SHOCK
    skew_steepening: float = _DEFAULT_SKEW_STEEPENING
    skew_reference_delta: float = _DEFAULT_SKEW_REFERENCE_DELTA
    crash_floor_reported: bool = _DEFAULT_CRASH_FLOOR_REPORTED
    efficiency_min_ratio: float = _DEFAULT_EFFICIENCY_MIN_RATIO
    efficiency_max_ratio: float = _DEFAULT_EFFICIENCY_MAX_RATIO
    cliff_threshold_days: int = _DEFAULT_CLIFF_THRESHOLD_DAYS
    cliff_review_days: int = _DEFAULT_CLIFF_REVIEW_DAYS
    cliff_urgent_days: int = _DEFAULT_CLIFF_URGENT_DAYS


@dataclass(frozen=True)
class IpsDrawdown:
    """Maximum tolerated portfolio drawdown."""

    max_tolerance_pct: float


@dataclass(frozen=True)
class IpsSizing:
    """Hedge-sizing policy inputs.

    Handbook `Beta-Adjusted Hedge Sizing
    <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_.

    ``portfolio_beta`` is the protected book's beta versus SPX. The hedge
    notional the sizing framework works against is
    ``book_value * portfolio_beta`` (the SPX-equivalent market exposure), so a
    beta below 1.0 sizes down the hedge and a beta above 1.0 sizes it up,
    proportionally.

    ``portfolio_beta`` is a **user input, not estimated** here: the investor
    recalculates it (handbook: at least annually, or on a >10% position change)
    and sets it in policy. SPX puts hedge only the systematic (market-beta)
    component of the book, so they **under-protect idiosyncratic risk** — a
    concentrated single-name book carries crash exposure this multiplier does
    not capture (see ``docs/implementation-plan.md``, Phase 3).
    """

    portfolio_beta: float = _DEFAULT_PORTFOLIO_BETA


_DEFAULT_MATURITY_BUCKET_EDGES_DAYS: Final[tuple[int, ...]] = (
    30,
    90,
    180,
    365,
    730,
)
"""Tail-hedge term-structure edges: 1M / 3M / 6M / 1Y / 2Y / 2Y+.

The shipped default is sized for the program this package exists for. The
previous scheme (0-7 / 8-30 / 31-60 / 61-90 / 90+) was sized for weekly
options and put an entire 18-month ladder in one terminal bucket (#305).
"""


@dataclass(frozen=True)
class IpsMaturityBuckets:
    """Where the maturity term structure is cut, for vega and theta (#305).

    These edges are **policy, not presentation**: they decide what
    "long-dated" means for a given program, which is a mandate question of
    the same class as the convexity band. A fund running 3-month rolls and
    one running an 18-month ladder want genuinely different cuts, and the
    same edges must drive both the vega term-exposure panel and the carry
    panel's theta-by-bucket so the two can never disagree on a boundary.

    Labels are derived from these edges rather than configured beside them
    (see :class:`~deltadewa.analysis.maturity.MaturityBuckets`), so a label
    cannot drift from the boundary it names.

    Attributes:
        edges_days: Strictly increasing, positive, inclusive upper bounds.
            ``n`` edges yield ``n + 1`` buckets — an open-ended final bucket
            above the last edge is always present.

    """

    edges_days: tuple[int, ...] = _DEFAULT_MATURITY_BUCKET_EDGES_DAYS


# Handbook `Maturity Selection
# <https://qwertytam.github.io/deltadewa-handbook/part-7/maturity-selection/>`_:
# buy around 18 months, maintain a 12-24 month ladder. #316: the sizing
# workbench and strike ladder used to default to 0.5y with no IPS section
# backing that number, teaching an operator the wrong tenor. Distinct from
# both IpsMaturityBuckets above (which only cuts the term structure for
# REPORTING, not what to buy) and triggers.roll_at_months_remaining (which
# says when to roll OUT of a tenor, not what tenor to enter) -- the #338
# sweep already separated "reporting cut" from "roll trigger" by number;
# this is a third, distinct question ("what to buy") that had no home at
# all until now.
_DEFAULT_ENTRY_TENOR_YEARS: Final[float] = 1.5
_DEFAULT_MAINTAIN_MIN_YEARS: Final[float] = 1.0
_DEFAULT_MAINTAIN_MAX_YEARS: Final[float] = 2.0


@dataclass(frozen=True)
class IpsMaturitySelection:
    """Which tenors this program buys and holds (#316).

    Handbook `Maturity Selection
    <https://qwertytam.github.io/deltadewa-handbook/part-7/maturity-selection/>`_
    guidance: buy around 18 months out, maintain a 12-24 month ladder.
    Policy, not presentation -- a planner's default *teaches* an operator
    a tenor, and a hardcoded 0.5y taught the wrong one.

    Attributes:
        entry_tenor_years: The tenor a new tranche is bought at.
        maintain_min_years: The shortest tenor this program holds before
            a leg is due to roll.
        maintain_max_years: The longest tenor this program ladders out to.

    """

    entry_tenor_years: float = _DEFAULT_ENTRY_TENOR_YEARS
    maintain_min_years: float = _DEFAULT_MAINTAIN_MIN_YEARS
    maintain_max_years: float = _DEFAULT_MAINTAIN_MAX_YEARS

    @property
    def ladder_maturities_years(self) -> tuple[float, float, float]:
        """The strike ladder's default maturity rungs.

        The maintain range's two ends with the entry tenor between them
        -- derived, so a fourth literal (the old ``"0.25, 0.5, 1.0"``
        dial default) cannot drift from the three fields above it.
        """
        return (
            self.maintain_min_years,
            self.entry_tenor_years,
            self.maintain_max_years,
        )


@dataclass(frozen=True)
class IpsVega:
    """Vega sufficiency band — "is the book big enough to answer a vol spike".

    Handbook Part X #4. The metric is the portfolio's percentage value change
    per +10 vol points (``HealthMixin.calculate_vega_sufficiency_pct``);
    ``sufficiency_min_pct`` is the floor below which the book will barely
    respond to a volatility spike, and ``sufficiency_max_pct`` the ceiling
    above which it is vega-dominated rather than convexity-driven.

    Read the band's scale off ``_DEFAULT_VEGA_SUFFICIENCY_MIN_PCT`` before
    setting it: the metric divides by total portfolio value (options *plus*
    underlying), which on a tail hedge is dominated by the equity leg, so real
    readings are low single-digit percentages. A band in the tens cannot be hit.

    This is policy, not presentation, and since #241 it lives here **only**.
    "Is the hedge big enough" is a mandate question of the same class as the
    convexity band. ``dashboard_config_*.yaml``'s ``vega_sufficiency`` block is
    display geometry for the Jupyter gauge and never was this band — see the
    constants above for why conflating the two produced an unreachable one.
    """

    sufficiency_min_pct: float = _DEFAULT_VEGA_SUFFICIENCY_MIN_PCT
    sufficiency_max_pct: float = _DEFAULT_VEGA_SUFFICIENCY_MAX_PCT


@dataclass(frozen=True)
class IpsPricingInputs:
    """Review-cadence policy for hand-entered pricing inputs.

    The four inputs a book is actually priced on that the program never
    fetches — per-leg implied volatility, spot, the risk-free rate, and
    the dividend yield (#367) — have no ``as_of`` unless a human confirms
    one at entry, and no feed to grade staleness against. So "stale" here
    is a maximum unconfirmed age, in days, one per input class because
    the honest review cadence genuinely differs: spot should be re-eyed
    every session, a dividend-yield assumption not nearly as often.

    Each field is compared against ``clock.days_between(as_of, stamp)``,
    never wall-clock subtraction, per ``deltadewa/clock.py``'s rule.
    ``analysis.provenance.build_provenance_ledger`` is the only consumer.
    """

    spot_max_age_days: int = _DEFAULT_SPOT_MAX_AGE_DAYS
    volatility_max_age_days: int = _DEFAULT_VOLATILITY_MAX_AGE_DAYS
    risk_free_rate_max_age_days: int = _DEFAULT_RISK_FREE_RATE_MAX_AGE_DAYS
    dividend_yield_max_age_days: int = _DEFAULT_DIVIDEND_YIELD_MAX_AGE_DAYS


@dataclass(frozen=True)
class IpsLiquidity:
    """Policy for grading hand-entered liquidity quotes (8c, N10).

    Optional, and deliberately **without code defaults**: the handbook
    names "wide bid-ask spreads" and "low open interest" as warning signs
    (Part X §12) but gives no number for either, so a built-in default
    would be invented policy. When the ``liquidity:`` section is absent,
    ``IpsConfig.liquidity`` is ``None`` and recorded quotes render
    ungraded. When it is present, ``spread_warn_pct`` and
    ``observation_max_age_days`` are required.

    Units:
        ``spread_warn_pct`` is a percent of mid (``10.0`` = 10%) — the
        handbook's ``Spread % = (Ask - Bid) / Mid``; a recorded spread
        above it grades WIDE.
        ``observation_max_age_days`` is the review cadence for a recorded
        quote, graded by the same rule as every other hand-entered input
        (``analysis.provenance.grade_hand_entered``, #367).
        ``open_interest_min`` is contracts; ``None`` records open interest
        without grading it.
    """

    spread_warn_pct: float
    observation_max_age_days: int
    open_interest_min: int | None = None


class ChainSource(StrEnum):
    """Where the nightly refresh fetches the option chain from (9b).

    ``none`` fetches no chain: the rate can still be adopted, and spot from
    the index close, but no option is priced on a fetched IV.
    ``marketdata`` is MarketData.app's option-chain API (a licensed,
    paid-for source; ``MARKETDATA_TOKEN`` in the jobs container's ``.env``),
    fetched for the last fully closed session. ``cboe`` is Cboe's
    delayed-quote file, which Cboe has blocked to automated clients since
    November 2026 (``docs/market-data.md``); it stays selectable so a
    restored or licensed route needs no code change.
    """

    NONE = "none"
    MARKETDATA = "marketdata"
    CBOE = "cboe"


@dataclass(frozen=True)
class IpsPricingFeed:
    """Policy for pricing the book from fetched market data (9b).

    Optional, and deliberately **without code defaults** (#474): which
    inputs a program lets a feed price, which Treasury series stands for
    its one book rate, and how wide a spread or how old a quote it will
    trust are program decisions. Absent, ``IpsConfig.pricing_feed`` is
    ``None``: nothing is fetched and every pricing input stays hand-entered
    exactly as before. Present, every key is required.

    Units:
        ``adopt`` names the inputs a feed may price: any of ``spot``,
        ``risk_free_rate``, ``volatility``. ``dividend_yield`` is refused:
        put-call parity measures the dividend, funding and timing together
        and cannot isolate the yield (9b.0, ``docs/market-data.md``).
        ``rate_series`` is the FRED constant-maturity series whose yield is
        the book's single rate.
        ``chain_source`` is where the option chain comes from, or ``none``
        for no chain at all (then ``volatility`` cannot be adopted, and an
        adopted spot is the index close).
        ``max_quote_age_sessions`` is how many sessions behind the newest
        one its source could have released a fetched value may be and still
        price the book: the option chain, the index close and the rate
        alike (``deltadewa.marketdata.releases``). A weekend, a holiday and
        the hours before a release add nothing.
        ``max_spread_pct`` is a percent of mid; a quote wider than this
        yields no IV.
        ``override_warn_vol_points`` is the gap, in vol points, between an
        overridden IV and the fetched one past which ``/design`` warns.
    """

    adopt: tuple[str, ...]
    rate_series: str
    chain_source: ChainSource
    max_quote_age_sessions: int
    max_spread_pct: float
    override_warn_vol_points: float

    @property
    def fetches_chain(self) -> bool:
        """Whether a chain source is configured, so a chain is read at all."""
        return self.chain_source is not ChainSource.NONE


@dataclass(frozen=True)
class IpsLadderRung:
    """One rung of the program's intended strike ladder (8d, #410).

    Attributes:
        pct_otm: Strike distance below spot, percent (``20.0`` = 20% OTM).
            Stored as moneyness, not delta: the handbook allocates in %OTM
            and warns the delta-to-moneyness mapping shifts with the vol
            regime.
        weight_pct: This rung's share of the ladder's contract count,
            percent. The rungs' weights sum to 100.
        maturity_years: This rung's tenor; ``None`` means the program's
            ``maturity_selection.entry_tenor_years``.

    """

    pct_otm: float
    weight_pct: float
    maturity_years: float | None = None


@dataclass(frozen=True)
class IpsStrikeLadder:
    """The strike ladder this program intends to hold (8d, #410).

    Handbook `Strike Selection
    <https://qwertytam.github.io/deltadewa-handbook/part-7/strike-selection/>`_
    gives 35/40/25 across 20/30/40% OTM as an *example* allocation, and the
    implementation checklist lists "strike ladder selected (strikes,
    allocation weights, maturities)" as a decision the program makes. It is
    therefore policy -- and, like :class:`IpsLiquidity`, **without code
    defaults**: a built-in 35/40/25 would be invented policy. Absent,
    ``IpsConfig.strike_ladder`` is ``None`` and the composer seeds from the
    live book instead.

    Weights are shares of **contract count**, the basis the worked §4 book
    uses (23/26/16 contracts ~ 35/40/25). The handbook does not say what
    "allocation" is measured in; premium weights would put ~5x the contracts
    on the deepest rung and contradict "weight toward the middle strike".

    Attributes:
        rungs: At least one rung; weights sum to 100; no two rungs share a
            (``pct_otm``, tenor) pair.

    """

    rungs: tuple[IpsLadderRung, ...]


@dataclass(frozen=True)
class IpsTriggers:
    """Thresholds that trigger a hedge review or rebalance.

    ``target_delta_ratio_pct`` is the intended net-delta-to-equity ratio (%)
    the book is run at; the ``delta_ratio_deviation_*`` fields band how far
    net delta may deviate from it (in percentage points). Renamed from
    ``delta_drift_*`` (4.2, #335): "Delta Drift" is the handbook's own name
    for a different figure — Part X §13's Δ(spot -5%) - Δ(spot now)
    (``scenarios.calculate_delta_drift``, ``/design``'s "Delta drift" panel)
    — and the two sharing a label on that page (this deviation-from-target
    figure vs. the handbook's gamma-flavoured metric) was exactly the
    confusion #335 reported. Distinct from ``recommendations``'s
    ``target_hedge_ratio`` (the complement, option-offset framing).

    ``expiry_urgent_days`` / ``expiry_soon_days`` bound the URGENT / SOON
    expiration windows and ``theta_cost_excellent_pct`` is the EXCELLENT theta
    cutoff; ``HedgeTriggerThresholds.from_ips`` maps them all so no trigger
    threshold stays hardcoded.

    ``gamma_drift_moderate_pct`` / ``gamma_drift_high_pct`` band the gamma
    trigger. It fires on gamma *drift* — the % of the hedged equity that net
    delta shifts per 1% spot move — not raw gamma, which scales with book size.

    ``rally_monitor_pct`` / ``rally_review_pct`` / ``rally_action_pct`` /
    ``rally_urgent_pct`` are the four bands of the handbook's `Rule 2 — Market
    Rally Rebalance Trigger
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger>`_,
    measured as the rally in spot **since a tranche's own entry**
    (``OptionPosition.entry_spot``), and each carrying its own recommended
    action: monitor and recompute convexity at current spot; review and roll
    strikes up if the convexity target is no longer met; act, because strikes
    are likely too deep OTM; or rebalance urgently, because the original
    strikes may provide negligible protection.

    They replace ``rally_rebalance_pct`` (#297), a single scalar that was
    validated and read by nothing for two and a half months. Its name did not
    say *which* of the handbook's four boundaries it was, and its shipped
    value (12.0) sat on none of them — the same ambiguity 4.2 renamed
    ``roll_time_months`` and ``delta_drift_*`` to remove. Its original value
    (15.0, before #245's sanitization made it an example) *was* a handbook
    band edge; restating all four restores the provenance that sanitization
    erased. Required with no default, like ``entry_timing_tree``'s VIX
    thresholds after M2.8: a band nobody stated is a band nobody chose.

    They also retire (#384) a second, unrelated pair of fields that once
    lived here: ``strike_drift_max_otm_pct`` / ``strike_drift_review_fraction``
    implemented a handbook rule that has since been deleted from the
    handbook entirely, and banded ``MoneynessDrift.drift_pct`` directly
    against a flat threshold in a way that, by the scale relationship in
    ``roll_status.rally_from_entry_pct``'s docstring, could not fire in the
    direction the rule cared about. These four rally bands are what that
    rule's replacement actually looks like.

    ``roll_at_months_remaining`` is maturity remaining, by name (4.2 renamed
    it from ``roll_time_months`` — that name alone did not say which referent
    was meant, and the two are not interchangeable: an 18-month put rolled on
    an *elapsed* reading instead lands in the 6-9 month theta-acceleration
    zone the handbook warns against). ``roll_status.evaluate_roll_status``
    compares ``days_to_maturity``, which ``clock.days_between`` computes as
    ``maturity_date - as_of``. See the handbook's `Typical Hedge Program
    Targets
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/typical-hedge-program-targets/>`_,
    which owns the roll-interval band. Pinned to handbook version 0.1 because
    this field's meaning was settled against that page stating the band as
    maturity *remaining*. Drop the ``/0.1/`` segment for the current band.
    """

    delta_ratio_deviation_warn_pct: float
    delta_ratio_deviation_action_pct: float
    theta_cost_acceptable_pct: float
    roll_at_months_remaining: float
    rally_monitor_pct: float
    rally_review_pct: float
    rally_action_pct: float
    rally_urgent_pct: float
    target_delta_ratio_pct: float = _DEFAULT_TARGET_DELTA_RATIO_PCT
    roll_review_buffer: float = 1.5
    expiry_urgent_days: int = _DEFAULT_EXPIRY_URGENT_DAYS
    expiry_soon_days: int = _DEFAULT_EXPIRY_SOON_DAYS
    theta_cost_excellent_pct: float = _DEFAULT_THETA_COST_EXCELLENT_PCT
    gamma_drift_moderate_pct: float = _DEFAULT_GAMMA_DRIFT_MODERATE_PCT
    gamma_drift_high_pct: float = _DEFAULT_GAMMA_DRIFT_HIGH_PCT


@dataclass(frozen=True)
class IpsMonetizationStep:
    """One step of a hedge-gain monetization schedule."""

    gain_pct: float
    sell_pct: float


@dataclass(frozen=True)
class IpsMonetization:
    """Schedule for monetizing hedge gains as the hedge appreciates."""

    schedule: tuple[IpsMonetizationStep, ...]


@dataclass(frozen=True)
class IpsConfig:
    """Fully validated hedge program policy."""

    program: IpsProgram
    pricing: IpsPricing
    budget: IpsBudget
    convexity: IpsConvexity
    drawdown: IpsDrawdown
    triggers: IpsTriggers
    monetization: IpsMonetization
    market_environment: IpsMarketEnvironment = dataclass_field(
        default_factory=IpsMarketEnvironment,
    )
    sizing: IpsSizing = dataclass_field(default_factory=IpsSizing)
    vega: IpsVega = dataclass_field(default_factory=IpsVega)
    maturity_buckets: IpsMaturityBuckets = dataclass_field(
        default_factory=IpsMaturityBuckets,
    )
    pricing_inputs: IpsPricingInputs = dataclass_field(
        default_factory=IpsPricingInputs,
    )
    maturity_selection: IpsMaturitySelection = dataclass_field(
        default_factory=IpsMaturitySelection,
    )
    # 8c / N10: None when ips.yaml has no `liquidity:` section — recorded
    # quotes then render ungraded. Not in defaulted_sections below: that
    # set means "running on code defaults", and this section has none.
    liquidity: IpsLiquidity | None = None
    # 8d / #410: None when ips.yaml has no `strike_ladder:` section -- the
    # ladder composer then seeds from the live book. Like `liquidity`, not
    # in defaulted_sections: there is no code default to be running on.
    strike_ladder: IpsStrikeLadder | None = None
    # 9b: None when ips.yaml has no `pricing_feed:` section -- nothing is
    # fetched and every pricing input stays hand-entered. No code default.
    pricing_feed: IpsPricingFeed | None = None
    # #309: which of the optional sections above (market_environment,
    # sizing, vega, pricing_inputs, maturity_selection) were absent from
    # the loaded ips.yaml and are running on their DEFAULT_* module
    # constants instead of the operator's own numbers. Populated once, in
    # load_ips_config, from the raw parsed YAML — never recomputed from
    # this object's own field values, since a field that happens to equal
    # its default (an operator who typed the same number back in) is not
    # the same condition as a section that was never written at all.
    defaulted_sections: frozenset[str] = dataclass_field(
        default_factory=frozenset,
    )


def _require_section(config: dict[str, Any], name: str) -> dict[str, Any]:
    if name not in config or not isinstance(config[name], dict):
        raise IpsConfigError(f"ips.yaml must contain a '{name}' section")
    return dict(config[name])


def _require_field(
    section: dict[str, Any],
    section_name: str,
    field: str,
) -> Any:  # ruff: ignore[any-type]  # YAML field is polymorphic (str | int | float | bool | list | dict)
    if field not in section:
        raise IpsConfigError(
            f"ips.yaml '{section_name}' section missing required field "
            f"'{field}'",
        )
    return section[field]


def _require_non_negative(value: float, label: str) -> None:
    if value < 0:
        raise IpsConfigError(f"{label} must be >= 0, got {value}")


def _parse_program(config: dict[str, Any]) -> IpsProgram:
    section = _require_section(config, "program")
    raw_tz = section.get("timezone")
    if raw_tz is None:
        timezone = DEFAULT_PROGRAM_TIMEZONE
    else:
        try:
            timezone = ZoneInfo(str(raw_tz))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise IpsConfigError(
                f"program.timezone must be an IANA timezone name (e.g. "
                f"'America/New_York'), got '{raw_tz}'",
            ) from exc
    return IpsProgram(
        name=_require_field(section, "program", "name"),
        instrument=_require_field(section, "program", "instrument"),
        timezone=timezone,
    )


def _parse_pricing(config: dict[str, Any]) -> IpsPricing:
    section = _require_section(config, "pricing")
    raw_style = _require_field(section, "pricing", "exercise_style")
    try:
        exercise_style = ExerciseStyle(raw_style)
    except ValueError as exc:
        raise IpsConfigError(
            f"pricing.exercise_style must be one of "
            f"{[s.value for s in ExerciseStyle]}, got '{raw_style}'",
        ) from exc
    return IpsPricing(exercise_style=exercise_style)


def _parse_budget(config: dict[str, Any]) -> IpsBudget:
    section = _require_section(config, "budget")
    annual_carry_pct = _require_field(section, "budget", "annual_carry_pct")
    _require_non_negative(annual_carry_pct, "budget.annual_carry_pct")
    return IpsBudget(annual_carry_pct=annual_carry_pct)


def _parse_convexity(config: dict[str, Any]) -> IpsConvexity:
    section = _require_section(config, "convexity")
    crash_scenario_pct = _require_field(
        section,
        "convexity",
        "crash_scenario_pct",
    )
    target_min_pct = _require_field(section, "convexity", "target_min_pct")
    target_max_pct = _require_field(section, "convexity", "target_max_pct")

    if crash_scenario_pct >= 0:
        raise IpsConfigError(
            "convexity.crash_scenario_pct must be negative (a decline), "
            f"got {crash_scenario_pct}",
        )
    _require_non_negative(target_min_pct, "convexity.target_min_pct")
    _require_non_negative(target_max_pct, "convexity.target_max_pct")
    if target_min_pct > target_max_pct:
        raise IpsConfigError(
            "convexity.target_min_pct must be <= target_max_pct, got "
            f"{target_min_pct} > {target_max_pct}",
        )

    crash_vol_shock = section.get(
        "crash_vol_shock",
        _DEFAULT_CRASH_VOL_SHOCK,
    )
    _require_non_negative(crash_vol_shock, "convexity.crash_vol_shock")
    skew_steepening = section.get(
        "skew_steepening",
        _DEFAULT_SKEW_STEEPENING,
    )
    _require_non_negative(skew_steepening, "convexity.skew_steepening")
    skew_reference_delta = section.get(
        "skew_reference_delta",
        _DEFAULT_SKEW_REFERENCE_DELTA,
    )
    if not 0 < skew_reference_delta < 0.5:
        raise IpsConfigError(
            "convexity.skew_reference_delta must be in (0, 0.5), got "
            f"{skew_reference_delta}",
        )
    crash_floor_reported = bool(
        section.get("crash_floor_reported", _DEFAULT_CRASH_FLOOR_REPORTED),
    )

    efficiency_min_ratio = section.get(
        "efficiency_min_ratio",
        _DEFAULT_EFFICIENCY_MIN_RATIO,
    )
    efficiency_max_ratio = section.get(
        "efficiency_max_ratio",
        _DEFAULT_EFFICIENCY_MAX_RATIO,
    )
    _require_non_negative(
        efficiency_min_ratio,
        "convexity.efficiency_min_ratio",
    )
    if efficiency_min_ratio > efficiency_max_ratio:
        raise IpsConfigError(
            "convexity.efficiency_min_ratio must be <= efficiency_max_ratio, "
            f"got {efficiency_min_ratio} > {efficiency_max_ratio}",
        )

    cliff_threshold_days = int(
        section.get("cliff_threshold_days", _DEFAULT_CLIFF_THRESHOLD_DAYS),
    )
    cliff_review_days = int(
        section.get("cliff_review_days", _DEFAULT_CLIFF_REVIEW_DAYS),
    )
    cliff_urgent_days = int(
        section.get("cliff_urgent_days", _DEFAULT_CLIFF_URGENT_DAYS),
    )
    _require_non_negative(
        cliff_threshold_days, "convexity.cliff_threshold_days"
    )
    _require_non_negative(cliff_review_days, "convexity.cliff_review_days")
    _require_non_negative(cliff_urgent_days, "convexity.cliff_urgent_days")
    if cliff_urgent_days > cliff_review_days:
        raise IpsConfigError(
            "convexity.cliff_urgent_days must be <= cliff_review_days, got "
            f"{cliff_urgent_days} > {cliff_review_days}",
        )

    return IpsConvexity(
        crash_scenario_pct=crash_scenario_pct,
        target_min_pct=target_min_pct,
        target_max_pct=target_max_pct,
        crash_vol_shock=crash_vol_shock,
        skew_steepening=skew_steepening,
        skew_reference_delta=skew_reference_delta,
        crash_floor_reported=crash_floor_reported,
        efficiency_min_ratio=efficiency_min_ratio,
        efficiency_max_ratio=efficiency_max_ratio,
        cliff_threshold_days=cliff_threshold_days,
        cliff_review_days=cliff_review_days,
        cliff_urgent_days=cliff_urgent_days,
    )


def _parse_drawdown(config: dict[str, Any]) -> IpsDrawdown:
    section = _require_section(config, "drawdown")
    max_tolerance_pct = _require_field(
        section,
        "drawdown",
        "max_tolerance_pct",
    )
    _require_non_negative(max_tolerance_pct, "drawdown.max_tolerance_pct")
    return IpsDrawdown(max_tolerance_pct=max_tolerance_pct)


def _parse_triggers(config: dict[str, Any]) -> IpsTriggers:
    section = _require_section(config, "triggers")
    fields = {
        key: _require_field(section, "triggers", key)
        for key in (
            "delta_ratio_deviation_warn_pct",
            "delta_ratio_deviation_action_pct",
            "theta_cost_acceptable_pct",
            "roll_at_months_remaining",
            "rally_monitor_pct",
            "rally_review_pct",
            "rally_action_pct",
            "rally_urgent_pct",
        )
    }
    for key, value in fields.items():
        _require_non_negative(value, f"triggers.{key}")
    if (
        fields["delta_ratio_deviation_warn_pct"]
        >= fields["delta_ratio_deviation_action_pct"]
    ):
        raise IpsConfigError(
            "triggers.delta_ratio_deviation_warn_pct must be < "
            "delta_ratio_deviation_action_pct, got "
            f"{fields['delta_ratio_deviation_warn_pct']} >= "
            f"{fields['delta_ratio_deviation_action_pct']}",
        )
    if fields["roll_at_months_remaining"] <= 0:
        raise IpsConfigError(
            f"triggers.roll_at_months_remaining must be > 0, got "
            f"{fields['roll_at_months_remaining']}",
        )
    _validate_rally_bands(fields)

    roll_review_buffer = section.get("roll_review_buffer", 1.5)
    if roll_review_buffer <= 1.0:
        raise IpsConfigError(
            "triggers.roll_review_buffer must be > 1.0, got "
            f"{roll_review_buffer}",
        )

    target_delta_ratio_pct = section.get(
        "target_delta_ratio_pct",
        _DEFAULT_TARGET_DELTA_RATIO_PCT,
    )
    _require_non_negative(
        target_delta_ratio_pct,
        "triggers.target_delta_ratio_pct",
    )

    expiry_urgent_days = section.get(
        "expiry_urgent_days",
        _DEFAULT_EXPIRY_URGENT_DAYS,
    )
    expiry_soon_days = section.get(
        "expiry_soon_days",
        _DEFAULT_EXPIRY_SOON_DAYS,
    )
    _require_non_negative(expiry_urgent_days, "triggers.expiry_urgent_days")
    _require_non_negative(expiry_soon_days, "triggers.expiry_soon_days")
    if expiry_urgent_days >= expiry_soon_days:
        raise IpsConfigError(
            "triggers.expiry_urgent_days must be < expiry_soon_days, got "
            f"{expiry_urgent_days} >= {expiry_soon_days}",
        )

    theta_cost_excellent_pct = section.get(
        "theta_cost_excellent_pct",
        _DEFAULT_THETA_COST_EXCELLENT_PCT,
    )
    _require_non_negative(
        theta_cost_excellent_pct,
        "triggers.theta_cost_excellent_pct",
    )
    if theta_cost_excellent_pct >= fields["theta_cost_acceptable_pct"]:
        raise IpsConfigError(
            "triggers.theta_cost_excellent_pct must be < "
            "theta_cost_acceptable_pct, got "
            f"{theta_cost_excellent_pct} >= "
            f"{fields['theta_cost_acceptable_pct']}",
        )

    gamma_drift_moderate_pct = section.get(
        "gamma_drift_moderate_pct",
        _DEFAULT_GAMMA_DRIFT_MODERATE_PCT,
    )
    gamma_drift_high_pct = section.get(
        "gamma_drift_high_pct",
        _DEFAULT_GAMMA_DRIFT_HIGH_PCT,
    )
    _require_non_negative(
        gamma_drift_moderate_pct,
        "triggers.gamma_drift_moderate_pct",
    )
    if gamma_drift_moderate_pct >= gamma_drift_high_pct:
        raise IpsConfigError(
            "triggers.gamma_drift_moderate_pct must be < gamma_drift_high_pct, "
            f"got {gamma_drift_moderate_pct} >= {gamma_drift_high_pct}",
        )

    return IpsTriggers(
        **fields,
        target_delta_ratio_pct=target_delta_ratio_pct,
        roll_review_buffer=roll_review_buffer,
        expiry_urgent_days=expiry_urgent_days,
        expiry_soon_days=expiry_soon_days,
        theta_cost_excellent_pct=theta_cost_excellent_pct,
        gamma_drift_moderate_pct=gamma_drift_moderate_pct,
        gamma_drift_high_pct=gamma_drift_high_pct,
    )


def _parse_market_environment(config: dict[str, Any]) -> IpsMarketEnvironment:
    """Parse the optional ``market_environment`` policy section.

    The section is optional: a missing section (or any missing field) falls back
    to the ``DEFAULT_*`` module constants — the same single source the dataclass
    defaults use — so an older ips.yaml keeps working.
    """
    section = config.get("market_environment", {})
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'market_environment' section must be a mapping",
        )

    vol_low = section.get("vol_regime_low", DEFAULT_VOL_REGIME_LOW)
    vol_high = section.get("vol_regime_high", DEFAULT_VOL_REGIME_HIGH)
    skew_low = section.get("skew_low_pctile", DEFAULT_SKEW_LOW_PCTILE)
    skew_high = section.get("skew_high_pctile", DEFAULT_SKEW_HIGH_PCTILE)
    term_tol = section.get(
        "term_contango_tolerance",
        DEFAULT_TERM_CONTANGO_TOLERANCE,
    )
    data_ttl = section.get("data_ttl_minutes", DEFAULT_DATA_TTL_MINUTES)
    vix_very_high = section.get("vix_very_high", _DEFAULT_VIX_VERY_HIGH)
    vix_caution = section.get("vix_caution", _DEFAULT_VIX_CAUTION)
    vix_low = section.get("vix_low", _DEFAULT_VIX_LOW)
    spot_divergence_warn_pct = section.get(
        "spot_divergence_warn_pct",
        DEFAULT_SPOT_DIVERGENCE_WARN_PCT,
    )
    skew_lookback_days = section.get(
        "skew_lookback_days",
        DEFAULT_SKEW_LOOKBACK_DAYS,
    )

    if vol_low >= vol_high:
        raise IpsConfigError(
            "market_environment.vol_regime_low must be < vol_regime_high, got "
            f"{vol_low} >= {vol_high}",
        )
    if not 0 <= skew_low < skew_high <= 100:
        raise IpsConfigError(
            "market_environment skew percentiles must satisfy 0 <= "
            "skew_low_pctile < skew_high_pctile <= 100, got "
            f"{skew_low}, {skew_high}",
        )
    _require_non_negative(
        term_tol,
        "market_environment.term_contango_tolerance",
    )
    if data_ttl <= 0:
        raise IpsConfigError(
            "market_environment.data_ttl_minutes must be > 0, got "
            f"{data_ttl} — a zero TTL would mark every cache hit STALE",
        )
    if not vix_low < vix_caution < vix_very_high:
        raise IpsConfigError(
            "market_environment VIX thresholds must satisfy vix_low < "
            "vix_caution < vix_very_high, got "
            f"{vix_low}, {vix_caution}, {vix_very_high}",
        )
    _require_non_negative(
        spot_divergence_warn_pct,
        "market_environment.spot_divergence_warn_pct",
    )
    # bool is an int subclass; a YAML `true` is not a window.
    if (
        isinstance(skew_lookback_days, bool)
        or not isinstance(skew_lookback_days, int)
        or skew_lookback_days < _MIN_SKEW_LOOKBACK_DAYS
    ):
        raise IpsConfigError(
            "market_environment.skew_lookback_days must be an integer >= "
            f"{_MIN_SKEW_LOOKBACK_DAYS} (trading sessions), got "
            f"{skew_lookback_days!r}",
        )

    return IpsMarketEnvironment(
        vol_regime_low=vol_low,
        vol_regime_high=vol_high,
        skew_low_pctile=skew_low,
        skew_high_pctile=skew_high,
        term_contango_tolerance=term_tol,
        data_ttl_minutes=data_ttl,
        vix_very_high=vix_very_high,
        vix_caution=vix_caution,
        vix_low=vix_low,
        spot_divergence_warn_pct=spot_divergence_warn_pct,
        skew_lookback_days=skew_lookback_days,
    )


def _parse_sizing(config: dict[str, Any]) -> IpsSizing:
    """Parse the optional ``sizing`` policy section.

    The section is optional: a missing section (or a missing
    ``portfolio_beta``) falls back to ``_DEFAULT_PORTFOLIO_BETA`` (1.0) — the
    same value the dataclass default uses — so an older ips.yaml keeps the
    pre-beta sizing behaviour.
    """
    section = config.get("sizing", {})
    if not isinstance(section, dict):
        raise IpsConfigError("ips.yaml 'sizing' section must be a mapping")

    portfolio_beta = section.get("portfolio_beta", _DEFAULT_PORTFOLIO_BETA)
    if portfolio_beta <= 0:
        raise IpsConfigError(
            f"sizing.portfolio_beta must be > 0, got {portfolio_beta}",
        )

    return IpsSizing(portfolio_beta=portfolio_beta)


def _validate_rally_bands(fields: dict[str, Any]) -> None:
    """Reject a rally ladder that is not strictly increasing (#297).

    The four bands are read as half-open intervals, so a non-increasing
    ladder would make one of them unreachable — a policy an operator wrote
    and the program silently never applies.
    """
    names = (
        "rally_monitor_pct",
        "rally_review_pct",
        "rally_action_pct",
        "rally_urgent_pct",
    )
    values = [fields[name] for name in names]
    if values[0] <= 0:
        raise IpsConfigError(
            f"triggers.rally_monitor_pct must be > 0, got {values[0]}",
        )
    for (lower_name, lower), (upper_name, upper) in pairwise(
        zip(names, values, strict=True),
    ):
        if lower >= upper:
            raise IpsConfigError(
                f"triggers.{lower_name} must be < {upper_name}, got "
                f"{lower} >= {upper}",
            )


def _parse_maturity_buckets(config: dict[str, Any]) -> IpsMaturityBuckets:
    """Parse the optional ``maturity_buckets`` policy section (#305).

    Optional, like ``vega`` and ``sizing``: a missing section falls back to
    ``_DEFAULT_MATURITY_BUCKET_EDGES_DAYS``, so every ips.yaml written before
    this section existed keeps loading. Absence is reported through
    ``IpsConfig.defaulted_sections`` rather than passing silently.
    """
    section = config.get("maturity_buckets", {})
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'maturity_buckets' section must be a mapping",
        )

    raw = section.get("edges_days", _DEFAULT_MATURITY_BUCKET_EDGES_DAYS)
    if not isinstance(raw, (list, tuple)) or not raw:
        raise IpsConfigError(
            "maturity_buckets.edges_days must be a non-empty list of days, "
            f"got {raw!r}",
        )
    try:
        edges = tuple(int(value) for value in raw)
    except (TypeError, ValueError) as exc:
        raise IpsConfigError(
            f"maturity_buckets.edges_days must be whole days, got {raw!r}",
        ) from exc

    if edges[0] <= 0:
        raise IpsConfigError(
            f"maturity_buckets.edges_days must be positive, got {edges[0]}",
        )
    if any(lower >= upper for lower, upper in pairwise(edges)):
        raise IpsConfigError(
            "maturity_buckets.edges_days must be strictly increasing, got "
            f"{list(edges)}",
        )

    return IpsMaturityBuckets(edges_days=edges)


def _parse_maturity_selection(config: dict[str, Any]) -> IpsMaturitySelection:
    """Parse the optional ``maturity_selection`` policy section (#316).

    Optional, like ``sizing`` and ``vega``: a missing section (or a
    missing field) falls back to the ``_DEFAULT_ENTRY_TENOR_YEARS`` /
    ``_DEFAULT_MAINTAIN_MIN_YEARS`` / ``_DEFAULT_MAINTAIN_MAX_YEARS``
    constants, so every ips.yaml written before this section existed
    keeps loading.
    """
    section = config.get("maturity_selection", {})
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'maturity_selection' section must be a mapping",
        )

    entry_tenor_years = section.get(
        "entry_tenor_years",
        _DEFAULT_ENTRY_TENOR_YEARS,
    )
    maintain_min_years = section.get(
        "maintain_min_years",
        _DEFAULT_MAINTAIN_MIN_YEARS,
    )
    maintain_max_years = section.get(
        "maintain_max_years",
        _DEFAULT_MAINTAIN_MAX_YEARS,
    )
    if not (
        0.0 < maintain_min_years <= entry_tenor_years <= maintain_max_years
    ):
        raise IpsConfigError(
            "maturity_selection must satisfy 0 < maintain_min_years <= "
            "entry_tenor_years <= maintain_max_years, got "
            f"maintain_min_years={maintain_min_years}, "
            f"entry_tenor_years={entry_tenor_years}, "
            f"maintain_max_years={maintain_max_years}",
        )

    return IpsMaturitySelection(
        entry_tenor_years=entry_tenor_years,
        maintain_min_years=maintain_min_years,
        maintain_max_years=maintain_max_years,
    )


def _parse_vega(config: dict[str, Any]) -> IpsVega:
    """Parse the optional ``vega`` policy section.

    Optional, like ``sizing`` and ``market_environment``: a missing section
    (or a missing field) falls back to the ``_DEFAULT_VEGA_*`` constants, so
    every ips.yaml written before this section existed keeps loading.
    """
    section = config.get("vega", {})
    if not isinstance(section, dict):
        raise IpsConfigError("ips.yaml 'vega' section must be a mapping")

    min_pct = section.get(
        "sufficiency_min_pct",
        _DEFAULT_VEGA_SUFFICIENCY_MIN_PCT,
    )
    max_pct = section.get(
        "sufficiency_max_pct",
        _DEFAULT_VEGA_SUFFICIENCY_MAX_PCT,
    )
    if min_pct >= max_pct:
        raise IpsConfigError(
            "vega.sufficiency_min_pct must be < sufficiency_max_pct, got "
            f"{min_pct} >= {max_pct}",
        )

    return IpsVega(
        sufficiency_min_pct=min_pct,
        sufficiency_max_pct=max_pct,
    )


def _parse_pricing_inputs(config: dict[str, Any]) -> IpsPricingInputs:
    """Parse the optional ``pricing_inputs`` policy section.

    Optional, like ``sizing`` and ``vega``: a missing section (or a
    missing field) falls back to the ``_DEFAULT_*_MAX_AGE_DAYS``
    constants, so an ips.yaml written before #367 keeps loading — with
    every hand-entered input graded against the same review cadence a
    freshly written one gets.
    """
    section = config.get("pricing_inputs", {})
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'pricing_inputs' section must be a mapping",
        )

    fields = {
        "spot_max_age_days": _DEFAULT_SPOT_MAX_AGE_DAYS,
        "volatility_max_age_days": _DEFAULT_VOLATILITY_MAX_AGE_DAYS,
        "risk_free_rate_max_age_days": (_DEFAULT_RISK_FREE_RATE_MAX_AGE_DAYS),
        "dividend_yield_max_age_days": (_DEFAULT_DIVIDEND_YIELD_MAX_AGE_DAYS),
    }
    resolved: dict[str, int] = {}
    for name, default in fields.items():
        value = section.get(name, default)
        if value <= 0:
            raise IpsConfigError(
                f"pricing_inputs.{name} must be > 0, got {value}",
            )
        resolved[name] = value

    return IpsPricingInputs(**resolved)


def _is_int(value: object) -> bool:
    """Return whether *value* is an int and not a bool (YAML ``true``)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_liquidity(config: dict[str, Any]) -> IpsLiquidity | None:
    """Parse the optional ``liquidity`` policy section (8c, N10).

    Absent → ``None`` (recorded quotes render ungraded). Present → its
    two grading keys are required: there is no handbook number to fall
    back to, so a partial section is an error rather than a silent
    default.
    """
    if "liquidity" not in config:
        return None
    section = config["liquidity"]
    if not isinstance(section, dict):
        raise IpsConfigError("ips.yaml 'liquidity' section must be a mapping")

    spread_warn_pct = _require_field(section, "liquidity", "spread_warn_pct")
    if (
        isinstance(spread_warn_pct, bool)
        or not isinstance(spread_warn_pct, (int, float))
        or spread_warn_pct <= 0
    ):
        raise IpsConfigError(
            "liquidity.spread_warn_pct must be a number > 0 (percent of "
            f"mid), got {spread_warn_pct!r}",
        )
    max_age = _require_field(section, "liquidity", "observation_max_age_days")
    if not _is_int(max_age) or max_age <= 0:
        raise IpsConfigError(
            "liquidity.observation_max_age_days must be an integer > 0, "
            f"got {max_age!r}",
        )
    open_interest_min = section.get("open_interest_min")
    if open_interest_min is not None and (
        not _is_int(open_interest_min) or open_interest_min < 0
    ):
        raise IpsConfigError(
            "liquidity.open_interest_min must be an integer >= 0 or "
            f"absent, got {open_interest_min!r}",
        )

    return IpsLiquidity(
        spread_warn_pct=float(spread_warn_pct),
        observation_max_age_days=max_age,
        open_interest_min=open_interest_min,
    )


#: Pricing inputs a feed may price. ``dividend_yield`` is absent on purpose.
_ADOPTABLE_INPUTS: Final[tuple[str, ...]] = (
    "spot",
    "risk_free_rate",
    "volatility",
)

#: FRED constant-maturity series that exist (9b.0 measured them).
_FRED_RATE_SERIES: Final[frozenset[str]] = frozenset(
    {
        "DGS1MO",
        "DGS3MO",
        "DGS6MO",
        "DGS1",
        "DGS2",
        "DGS3",
        "DGS5",
        "DGS7",
        "DGS10",
        "DGS20",
        "DGS30",
    },
)


def _positive_number(section: dict[str, Any], key: str) -> float:
    """Return ``pricing_feed.<key>`` as a float > 0, or raise."""
    value = _require_field(section, "pricing_feed", key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value <= 0
    ):
        raise IpsConfigError(
            f"pricing_feed.{key} must be a number > 0, got {value!r}",
        )
    return float(value)


def _parse_pricing_feed(config: dict[str, Any]) -> IpsPricingFeed | None:
    """Parse the optional ``pricing_feed`` policy section (9b).

    Absent -> ``None`` (nothing is fetched; every input stays hand-entered).
    Present -> every key is required: there is no handbook number to fall
    back to, so a partial section is an error rather than a silent default.
    """
    if "pricing_feed" not in config:
        return None
    section = config["pricing_feed"]
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'pricing_feed' section must be a mapping",
        )
    raw_adopt = _require_field(section, "pricing_feed", "adopt")
    if not isinstance(raw_adopt, list):
        raise IpsConfigError(
            "pricing_feed.adopt must be a list (possibly empty) drawn from "
            f"{list(_ADOPTABLE_INPUTS)}, got {raw_adopt!r}",
        )
    if "dividend_yield" in raw_adopt:
        raise IpsConfigError(
            "pricing_feed.adopt cannot name dividend_yield: put-call parity "
            "measures the dividend, funding and timing together and cannot "
            "isolate the yield (9b.0, docs/market-data.md, 2d). Keep it "
            "hand-entered and confirm it quarterly.",
        )
    unknown = [name for name in raw_adopt if name not in _ADOPTABLE_INPUTS]
    if unknown or len(set(raw_adopt)) != len(raw_adopt):
        raise IpsConfigError(
            "pricing_feed.adopt must list each of "
            f"{list(_ADOPTABLE_INPUTS)} at most once, got {raw_adopt!r}",
        )
    series = _require_field(section, "pricing_feed", "rate_series")
    if series not in _FRED_RATE_SERIES:
        raise IpsConfigError(
            "pricing_feed.rate_series must be one of "
            f"{sorted(_FRED_RATE_SERIES)}, got {series!r}",
        )
    raw_source = _require_field(section, "pricing_feed", "chain_source")
    try:
        source = ChainSource(raw_source)
    except ValueError:
        raise IpsConfigError(
            "pricing_feed.chain_source must be one of "
            f"{[s.value for s in ChainSource]}, got {raw_source!r}",
        ) from None
    if source is ChainSource.NONE and "volatility" in raw_adopt:
        raise IpsConfigError(
            "pricing_feed.adopt names volatility but chain_source is none: "
            "an option's IV is solved from the fetched chain, so with no "
            "chain there is nothing to adopt. Set a chain_source or take "
            "volatility out of adopt.",
        )
    max_age = _require_field(section, "pricing_feed", "max_quote_age_sessions")
    if not _is_int(max_age) or max_age <= 0:
        raise IpsConfigError(
            "pricing_feed.max_quote_age_sessions must be an integer > 0, "
            f"got {max_age!r}",
        )
    return IpsPricingFeed(
        adopt=tuple(raw_adopt),
        rate_series=series,
        chain_source=source,
        max_quote_age_sessions=max_age,
        max_spread_pct=_positive_number(section, "max_spread_pct"),
        override_warn_vol_points=_positive_number(
            section,
            "override_warn_vol_points",
        ),
    )


_LADDER_WEIGHT_SUM_TOLERANCE: Final[float] = 1e-6


def _ladder_number(
    rung: dict[str, Any],
    index: int,
    key: str,
) -> float | None:
    """Return ``rung[key]`` as a float (``None`` if absent)."""
    if key not in rung:
        return None
    value = rung[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}].{key} must be a number, "
            f"got {value!r}",
        )
    return float(value)


def _parse_ladder_rung(raw: object, index: int) -> IpsLadderRung:
    """Validate one ``strike_ladder.rungs`` entry."""
    if not isinstance(raw, dict):
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}] must be a mapping, got {raw!r}",
        )
    pct_otm = _ladder_number(raw, index, "pct_otm")
    weight_pct = _ladder_number(raw, index, "weight_pct")
    maturity_years = _ladder_number(raw, index, "maturity_years")
    if pct_otm is None or weight_pct is None:
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}] requires both 'pct_otm' and "
            "'weight_pct'",
        )
    if not 0.0 <= pct_otm < 100.0:
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}].pct_otm must be in [0, 100), "
            f"got {pct_otm!r}",
        )
    if weight_pct <= 0.0:
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}].weight_pct must be > 0, "
            f"got {weight_pct!r}",
        )
    if maturity_years is not None and maturity_years <= 0.0:
        raise IpsConfigError(
            f"strike_ladder.rungs[{index}].maturity_years must be > 0 or "
            f"absent, got {maturity_years!r}",
        )
    return IpsLadderRung(
        pct_otm=pct_otm,
        weight_pct=weight_pct,
        maturity_years=maturity_years,
    )


def _parse_strike_ladder(
    config: dict[str, Any],
    entry_tenor_years: float,
) -> IpsStrikeLadder | None:
    """Parse the optional ``strike_ladder`` policy section (8d, #410).

    Absent -> ``None`` (the composer seeds from the live book). Present ->
    ``rungs`` is required, non-empty, weights sum to 100 and no two rungs
    repeat a (strike, tenor) pair, **after** an omitted tenor is resolved to
    *entry_tenor_years* -- ``{20}`` and ``{20, maturity_years: 1.5}`` are the
    same rung when the entry tenor is 1.5, and the ladder object rejects
    them as one, so the loader must too. A partial or mis-weighted ladder
    is an error rather than a silent renormalisation: the weights *are* the
    policy being stated.
    """
    if "strike_ladder" not in config:
        return None
    section = config["strike_ladder"]
    if not isinstance(section, dict):
        raise IpsConfigError(
            "ips.yaml 'strike_ladder' section must be a mapping",
        )
    raw_rungs = _require_field(section, "strike_ladder", "rungs")
    if not isinstance(raw_rungs, list) or not raw_rungs:
        raise IpsConfigError(
            "strike_ladder.rungs must be a non-empty list of "
            "{pct_otm, weight_pct[, maturity_years]} mappings",
        )
    rungs = tuple(
        _parse_ladder_rung(raw, index) for index, raw in enumerate(raw_rungs)
    )
    total = sum(rung.weight_pct for rung in rungs)
    if abs(total - 100.0) > _LADDER_WEIGHT_SUM_TOLERANCE:
        raise IpsConfigError(
            f"strike_ladder.rungs weight_pct must sum to 100, got {total!r}",
        )
    keys = [
        (
            rung.pct_otm,
            rung.maturity_years
            if rung.maturity_years is not None
            else entry_tenor_years,
        )
        for rung in rungs
    ]
    if len(set(keys)) != len(keys):
        raise IpsConfigError(
            "strike_ladder.rungs repeats a (pct_otm, maturity_years) pair; "
            "merge the weights into one rung",
        )
    return IpsStrikeLadder(rungs=rungs)


def _parse_monetization(config: dict[str, Any]) -> IpsMonetization:
    section = _require_section(config, "monetization")
    raw_schedule = _require_field(section, "monetization", "schedule")
    if not isinstance(raw_schedule, list) or not raw_schedule:
        raise IpsConfigError(
            "monetization.schedule must be a non-empty list",
        )

    steps = []
    total_sell_pct = 0.0
    for i, raw_step in enumerate(raw_schedule):
        step_label = f"monetization.schedule[{i}]"
        gain_pct = _require_field(raw_step, step_label, "gain_pct")
        sell_pct = _require_field(raw_step, step_label, "sell_pct")
        if gain_pct <= 0:
            raise IpsConfigError(
                f"monetization.schedule[{i}].gain_pct must be > 0, got "
                f"{gain_pct}",
            )
        if not 0 < sell_pct <= 100:
            raise IpsConfigError(
                f"monetization.schedule[{i}].sell_pct must be in "
                f"(0, 100], got {sell_pct}",
            )
        total_sell_pct += sell_pct
        steps.append(IpsMonetizationStep(gain_pct=gain_pct, sell_pct=sell_pct))

    if total_sell_pct > 100:
        raise IpsConfigError(
            "monetization.schedule sell_pct values must sum to <= 100, "
            f"got {total_sell_pct}",
        )
    return IpsMonetization(schedule=tuple(steps))


def load_ips_config(path: str | Path) -> IpsConfig:
    """Load and validate a hedge program policy file into an ``IpsConfig``.

    Args:
        path: Path to the ``ips.yaml`` file. A ``str`` is accepted and
            normalized to a ``Path`` on entry — the annotation states what
            the function takes rather than leaving a ``str`` caller to
            discover ``AttributeError: 'str' object has no attribute
            'exists'`` at the first filesystem call (#182). This matches
            ``PortfolioSerializer``'s loaders, which already accept both.

    Returns:
        Fully validated ``IpsConfig``.

    Raises:
        IpsConfigError: If the file is missing, the YAML is malformed, a
            required field is missing, or any value fails validation.

    """
    if not YAML_AVAILABLE:
        raise IpsConfigError("PyYAML is not installed; cannot load ips.yaml")

    # Normalized once, at the boundary, so every use below — including the
    # error messages, which name the file — sees the same Path.
    path = Path(path)

    if not path.exists():
        raise IpsConfigError(
            f"ips.yaml not found at {path} — this file holds your program's "
            "real policy and is gitignored (#245), so it's never shipped. "
            "Copy config/ips.example.yaml to "
            f"{path} and fill in your own program's values.",
        )

    try:
        with Path.open(path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise IpsConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(config, dict):
        raise IpsConfigError("ips.yaml root must be a mapping/object")

    # #309: computed from the raw YAML's own top-level keys, not from
    # comparing parsed values to defaults — see IpsConfig.defaulted_sections.
    defaulted_sections = frozenset(
        name
        for name in (
            "market_environment",
            "sizing",
            "vega",
            "pricing_inputs",
            "maturity_buckets",
            "maturity_selection",
        )
        if name not in config
    )
    # Parsed ahead of the IpsConfig(...) call: the strike ladder resolves an
    # omitted rung tenor against it.
    maturity_selection = _parse_maturity_selection(config)

    return IpsConfig(
        program=_parse_program(config),
        pricing=_parse_pricing(config),
        budget=_parse_budget(config),
        convexity=_parse_convexity(config),
        drawdown=_parse_drawdown(config),
        triggers=_parse_triggers(config),
        monetization=_parse_monetization(config),
        market_environment=_parse_market_environment(config),
        sizing=_parse_sizing(config),
        vega=_parse_vega(config),
        maturity_buckets=_parse_maturity_buckets(config),
        pricing_inputs=_parse_pricing_inputs(config),
        maturity_selection=maturity_selection,
        liquidity=_parse_liquidity(config),
        strike_ladder=_parse_strike_ladder(
            config,
            maturity_selection.entry_tenor_years,
        ),
        pricing_feed=_parse_pricing_feed(config),
        defaulted_sections=defaulted_sections,
    )


def _load_raw_mapping(path: Path) -> dict[str, Any]:
    """Parse ``path`` into a plain dict, or ``{}`` on any read/parse issue.

    Used only for the ``--check`` key-diff below, never for the real load
    path (``load_ips_config`` above owns validation) — a read failure
    here degrades the diff, it does not hide a load error the caller
    already surfaced.
    """
    try:
        with Path.open(path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _flatten_keys(mapping: dict[str, Any], prefix: str = "") -> set[str]:
    """Every dot-path key in a nested mapping.

    E.g. ``triggers.rally_monitor_pct``. Descends into dict values only —
    a list value (``monetization.schedule``)
    is a leaf, since its entries are data, not named policy fields, and
    recursing into list indices would make the diff noisy and
    length-dependent rather than a stable key-set comparison.
    """
    keys: set[str] = set()
    for key, value in mapping.items():
        path = f"{prefix}{key}"
        keys.add(path)
        if isinstance(value, dict):
            keys |= _flatten_keys(value, prefix=f"{path}.")
    return keys


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse CLI arguments for ``python -m deltadewa.ips_config``."""
    parser = argparse.ArgumentParser(
        description=(
            "Validate an ips.yaml file without starting the app — the "
            "same load_ips_config() the app itself calls, plus a report "
            "of sections silently running on this code's built-in "
            "defaults and keys this loader does not recognise. Intended "
            "for a deploy pre-flight (RUNBOOK §4) and a restore drill "
            "(RUNBOOK §7)."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        required=True,
        help=(
            "Required flag naming the mode explicitly — currently the "
            "only one this CLI has."
        ),
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Exit 2 (not just 0) when the file loads but with a "
            "warning: a defaulted section or an unrecognised key. Use "
            "this in a restore drill, where a silently-defaulted or "
            "silently-ignored policy value is exactly what must not "
            "pass unnoticed; leave it off for a routine deploy "
            "pre-flight, where an operator legitimately omitting an "
            "optional section is not a failed deploy."
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=_DEFAULT_IPS_PATH,
        help=f"ips.yaml file to check (default: {_DEFAULT_IPS_PATH})",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: validate an ips.yaml file (#301, ``--check``).

    Reports three distinct outcomes a restore or a deploy can hit, only
    the first of which is loud on its own:

    - The file fails to load at all (a required field is missing or a
      constraint fails) — ``load_ips_config``'s own message already
      names the one field; exit 1.
    - The file loads, but an entire optional section is absent and the
      program is silently running on this code's built-in defaults
      rather than the operator's own numbers (``IpsConfig.defaulted_sections``).
    - The file loads, and carries a key this loader does not recognise
      at all — e.g. a key retired from the schema (#384's
      ``strike_drift_max_otm_pct``) that reads as policy in the file but
      does nothing.

    The latter two are warnings, not load failures: pass ``--strict`` to
    turn either into a non-zero exit (2).

    Returns:
        0 -- loaded cleanly, or loaded with a warning and ``--strict``
            was not passed.
        1 -- the file did not load at all.
        2 -- ``--strict`` was passed and the file loaded with a warning.

    """
    args = _parse_args(argv)
    path: Path = args.path

    try:
        config = load_ips_config(path)
    except IpsConfigError as exc:
        print(
            f"ips_config --check: {path} did not load: {exc}", file=sys.stderr
        )
        return 1

    print(f"ips_config --check: {path} loaded successfully")

    warnings: list[str] = [
        f"section '{name}' is absent from the file — running on this "
        "code's built-in defaults, not your own policy"
        for name in sorted(config.defaulted_sections)
    ]

    if _EXAMPLE_IPS_PATH.exists():
        file_keys = _flatten_keys(_load_raw_mapping(path))
        example_keys = _flatten_keys(_load_raw_mapping(_EXAMPLE_IPS_PATH))
        unrecognised = sorted(file_keys - example_keys)
        missing_optional = sorted(example_keys - file_keys)
        warnings.extend(
            f"'{key}' is not a key this loader (or "
            f"{_EXAMPLE_IPS_PATH.name}) recognises — it is silently "
            "ignored, not applied; a retired key (see #384) reads as "
            "policy in the file and does nothing"
            for key in unrecognised
        )
        # 8c: a section with no code defaults is not "defaulted" when it
        # is absent — it is off. Saying "these have code defaults" about
        # `liquidity` would be false, so it gets its own line.
        absent_no_default = sorted(
            {key.split(".")[0] for key in missing_optional}
            & _SECTIONS_WITHOUT_CODE_DEFAULTS,
        )
        missing_optional = [
            key
            for key in missing_optional
            if key.split(".")[0] not in _SECTIONS_WITHOUT_CODE_DEFAULTS
        ]
        if missing_optional:
            print(
                f"ips_config --check: present in {_EXAMPLE_IPS_PATH.name} "
                "but not in this file (fine if intentionally omitted — "
                f"these have code defaults): {', '.join(missing_optional)}",
            )
        if absent_no_default:
            print(
                "ips_config --check: optional sections absent from this "
                "file that have NO code defaults — the feature they drive "
                "runs ungraded (or unseeded) until you add them: "
                f"{', '.join(absent_no_default)}",
            )
    else:
        print(
            f"ips_config --check: could not find {_EXAMPLE_IPS_PATH} to "
            "diff keys against — skipping the defaulted/unrecognised-key "
            "comparison",
            file=sys.stderr,
        )

    if warnings:
        print("ips_config --check: warnings:")
        for warning in warnings:
            print(f"  - {warning}")
        if args.strict:
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
