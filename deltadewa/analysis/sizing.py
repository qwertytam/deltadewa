"""Risk-budget hedge sizing for the deltadewa hedge program.

Implements the 5-step IPS-driven sizing framework:

0. ``beta_adjusted_notional`` — the book's SPX-equivalent exposure
   (``book_notional * portfolio_beta``, handbook `Beta-Adjusted Hedge Sizing
   <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_).
   It is the SPX exposure the book carries. The offset itself is the net-loss
   row's: ``book * (beta * crash - tolerance)``, the tolerance being a share
   of the book's actual value (#582), so beta ≠ 1 sizes the hedge up/down
   and a hedge sized to the offset reads inside the tolerance on the
   compliance strip. The achieved convexity is reported on the compliance
   strip's basis instead (#410), so beta does not move the yardstick.
1. ``required_crash_offset`` — dollars the hedge must recover beyond the
   acceptable drawdown.
2. Per-contract payoff: the candidate **repriced** at the IPS crash state
   (crash spot + vol shock) via
   :func:`~deltadewa.analysis.candidate.evaluate_candidate` — full option
   value, with intrinsic value kept only as a labelled floor.
3. Per-contract carry: annualised theta cost (positive), matching
   ``carry.py``'s 365-day convention.
4. ``size_from_unit`` — pure scalar sizing: contracts needed, carry check,
   max affordable.
5. Achieved convexity vs IPS target band.

**Sizing basis (#436, decided 2026-11-13): gross.** Contracts are the
minimum whose *gross* repriced crash value covers the offset; the convexity
the strip grades (``crash_repricing.crash_convexity_pct``) is the *net*
gain, after premium already paid. So a hedge sized exactly to the offset
reads a little under ``offset / book`` and an offset-sized ladder
can land just under the band floor (0.1pp at the margin flips PASS/FAIL).
That is accepted, not a defect: premium is sunk but the offset is what must
be recovered in the crash, and netting it would change contract counts
everywhere. :data:`GROSS_SIZING_NOTE` states it wherever a sizing surface
says "covers the offset" beside a convexity verdict, and
``test_ladder.py::test_covering_the_offset_reads_below_it_net_of_premium``
pins it. Changing the basis reopens #436.

``required_crash_offset`` and ``size_from_unit`` work on plain scalars
and are independently unit-testable without any pricing dependency.
``size_hedge`` wraps them via
:func:`~deltadewa.analysis.candidate.evaluate_candidate`.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.candidate import evaluate_candidate
from deltadewa.analysis.convexity_band import grade_convexity
from deltadewa.analysis.crash_repricing import CrashShock

if TYPE_CHECKING:
    from deltadewa.analysis.convexity_band import ConvexityGrading
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.vol_quote import VolQuote

# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HedgeSizingResult:
    """Result of the 5-step risk-budget hedge sizing calculation.

    Attributes:
        candidate_pct_otm: Put strike expressed as percent out-of-the-money
            (e.g. 5.0 → strike = spot * 0.95).
        candidate_maturity_years: Time to expiry of the candidate put in years.
        book_notional: ``abs(underlying_quantity) * spot_price`` in dollars.
        portfolio_beta: Book beta versus SPX used to size the hedge
            (``IpsSizing.portfolio_beta``); a user input, not estimated.
        beta_adjusted_notional: SPX-equivalent exposure
            (``book_notional * portfolio_beta``); the notional the crash offset
            is measured against (the convexity reading is on the book
            notional, #410). Equals ``book_notional`` at
            beta 1.0.
        carry_budget: Annual premium budget in dollars
            (``annual_carry_pct / 100 * book_notional`` — on the true book
            value, not beta-adjusted: the premium budget is a fraction of actual
            wealth).
        required_crash_offset: Dollars of crash loss beyond the drawdown
            tolerance that the hedge must offset: ``book_notional * (beta *
            crash - tolerance)``, the net-loss row's own requirement (#582).
        per_contract_payoff: One contract **repriced** at the IPS crash state
            (crash spot + vol shock), in dollars — the full hedge-only option
            value, not intrinsic.
        per_contract_intrinsic_floor: One contract's intrinsic value at the
            crash spot (``max(0, strike - crash_spot) * 100``), in dollars — a
            conservative labelled floor, always ``<= per_contract_payoff``.
        per_contract_carry: Annualised theta cost of one contract as a
            positive dollar amount (``|theta/day| * 365 * 100``).
        contracts_needed: Minimum whole contracts to cover
            ``required_crash_offset`` (ceiling division); 0 when
            ``per_contract_payoff`` is zero.
        implied_annual_carry: ``contracts_needed * per_contract_carry``.
        within_budget: True when ``implied_annual_carry <= carry_budget``.
        carry_headroom: ``carry_budget - implied_annual_carry``; negative
            means over-budget.
        max_affordable_contracts: Most contracts the carry budget can support
            (floor division); ``sys.maxsize`` when ``per_contract_carry`` is
            zero (practically unlimited).
        achieved_convexity_pct: ``contracts_needed *
            per_contract_convexity_pct`` — the crash **gain**
            (``V_crash - V_today``) of the sized contracts as a percent of
            the unadjusted book notional, read through
            :func:`~deltadewa.analysis.crash_repricing.crash_convexity_pct`,
            the same gauge the compliance strip uses (#410). Not the gross
            payoff, and not divided by the beta-adjusted notional: both
            made this figure disagree with the strip on the same legs.
            0.0 when the portfolio has no underlying position.
        achieved_convexity: The referee's grading of
            ``achieved_convexity_pct`` against the IPS band
            (:func:`~deltadewa.analysis.convexity_band.grade_convexity`),
            inclusive at both ends.
        meets_convexity_target: Derived from ``achieved_convexity``:
            True when the figure lies within the band.
        vol_quote: The volatility the candidate was priced at and where it
            came from (9b, D3); ``None`` only for a hand-built result.

    """

    # Candidate specification
    candidate_pct_otm: float
    candidate_maturity_years: float

    # Notional & budget
    book_notional: float
    portfolio_beta: float
    beta_adjusted_notional: float
    carry_budget: float

    # Step 1 — drawdown offset
    required_crash_offset: float

    # Per-contract economics
    per_contract_payoff: float
    per_contract_intrinsic_floor: float
    per_contract_carry: float

    # Steps 2-3 - sizing & carry check
    contracts_needed: int
    implied_annual_carry: float
    within_budget: bool
    carry_headroom: float
    max_affordable_contracts: int

    # Steps 4-5 - convexity check
    achieved_convexity_pct: float
    achieved_convexity: ConvexityGrading

    # The volatility the candidate was priced at, and where it came from
    # (9b, D3). ``None`` only for a hand-built result.
    vol_quote: VolQuote | None = None

    @property
    def meets_convexity_target(self) -> bool | None:
        """Derived from the grading; ``None`` only if it was unmeasured."""
        return self.achieved_convexity.meets


GROSS_SIZING_NOTE: Final[str] = (
    "Sized so the hedge's gross crash value covers the offset; convexity is "
    "measured on the hedge's gain over what it is worth today (its cost, for a "
    "new hedge), so a hedge sized exactly to the offset reads a little under "
    "it, and the book's net loss a little over the drawdown tolerance (gross "
    "sizing kept, #436)."
)
"""The one sentence every surface shows beside "covers the offset" (#436)."""


@dataclass(frozen=True)
class SizingBasis:
    """What every sizing surface sizes *against*, built once (#410).

    The workbench (:func:`size_hedge`), the candidate grid and the ladder
    composer all size a hedge to the same target: cover the crash loss
    beyond the drawdown tolerance (the net-loss row's requirement at the
    book's beta), inside the carry budget on the true notional, priced at
    the IPS crash basis.
    Each used to assemble these five values inline; one builder means they
    cannot disagree about the target, which is what makes a ladder
    comparable with a single candidate.

    Attributes:
        book_notional: ``abs(underlying_quantity) * spot_price``.
        portfolio_beta: ``IpsSizing.portfolio_beta``.
        beta_adjusted_notional: ``book_notional * portfolio_beta``.
        carry_budget: Annual premium budget in dollars, on the true
            ``book_notional`` (not beta-adjusted).
        required_crash_offset: Dollars of crash loss beyond tolerance, as
            the net-loss row reads it: ``book * (beta * crash - tolerance)``.
        shock: The IPS crash basis candidates are repriced at.

    """

    book_notional: float
    portfolio_beta: float
    beta_adjusted_notional: float
    carry_budget: float
    required_crash_offset: float
    shock: CrashShock


@dataclass(frozen=True)
class UnitSizingResult:
    """Return value of :func:`size_from_unit`.

    Attributes:
        contracts_needed: Minimum whole contracts to cover the required offset;
            0 when ``per_contract_payoff`` is zero.
        implied_annual_carry: ``contracts_needed * per_contract_carry``.
        within_budget: ``True`` when ``implied_annual_carry <= carry_budget``.
        carry_headroom: ``carry_budget - implied_annual_carry``; negative
            means over-budget.
        max_affordable_contracts: Most contracts the budget can support
            (floor division); ``sys.maxsize`` when ``per_contract_carry``
            is zero.

    """

    contracts_needed: int
    implied_annual_carry: float
    within_budget: bool
    carry_headroom: float
    max_affordable_contracts: int


# ---------------------------------------------------------------------------
# Pure-math core
# ---------------------------------------------------------------------------


def beta_adjusted_notional(
    book_notional: float,
    portfolio_beta: float,
) -> float:
    """SPX-equivalent market exposure of the book.

    Handbook `Beta-Adjusted Hedge Sizing
    <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_.

    The sizing framework protects the book's *systematic* exposure, which is
    ``book_notional * portfolio_beta`` — the notional of SPX the book behaves
    like. A beta below 1.0 sizes the hedge down; above 1.0 sizes it up,
    proportionally. At ``portfolio_beta == 1.0`` this is the book notional
    unchanged, reproducing the pre-beta sizing exactly.

    Args:
        book_notional: ``abs(underlying_quantity) * spot_price`` in dollars.
        portfolio_beta: Book beta versus SPX. A **user input, not estimated** —
            the investor sets it in the IPS (``IpsSizing.portfolio_beta``).

    Returns:
        Beta-adjusted (SPX-equivalent) notional in dollars.

    Note:
        SPX puts hedge only the market-beta component, so this multiplier
        **under-protects idiosyncratic risk**: a concentrated single-name book
        carries crash exposure beta alone does not capture.

    """
    return book_notional * portfolio_beta


def required_crash_offset(
    book_notional: float,
    crash_pct: float,
    drawdown_tolerance_pct: float,
    *,
    portfolio_beta: float,
) -> float:
    """Crash loss beyond the drawdown tolerance the hedge must offset.

    The underlying loses ``portfolio_beta`` times the crash, and the
    tolerance is a share of the book's *actual* value, which beta does not
    scale. So the offset is ``book * (beta * crash - tolerance)``: exactly
    what the net-loss compliance row asks for, so a hedge sized to it reads
    inside the tolerance there (#582). At beta 1 this is the plain excess of
    the crash over the tolerance.

    Args:
        book_notional: ``abs(underlying_quantity) * spot_price`` in dollars,
            the book's own value (not beta-adjusted).
        crash_pct: Signed crash scenario percent (e.g. ``-25.0`` for a 25 %
            decline), as stored in ``IpsConvexity.crash_scenario_pct``.
        drawdown_tolerance_pct: Maximum acceptable portfolio decline in percent
            (non-negative), from ``IpsDrawdown.max_tolerance_pct``.
        portfolio_beta: Book beta versus SPX (``IpsSizing.portfolio_beta``).

    Returns:
        Required offset in dollars; 0.0 when the beta-scaled crash is within
        the tolerance or ``book_notional`` is zero.

    """
    if book_notional <= 0.0:
        return 0.0
    excess = (
        portfolio_beta * abs(crash_pct) / 100.0 - drawdown_tolerance_pct / 100.0
    )
    return max(0.0, book_notional * excess)


def size_from_unit(
    required_offset: float,
    per_contract_payoff: float,
    per_contract_carry: float,
    carry_budget: float,
) -> UnitSizingResult:
    """Pure scalar sizing math — no pricing, no portfolio.

    Sizes on the **gross** payoff (#436): the minimum contracts whose
    ``per_contract_payoff`` covers *required_offset*, with no premium netted
    off. See the module docstring.

    Args:
        required_offset: Dollar crash loss the hedge must cover.
        per_contract_payoff: Intrinsic payoff of one contract at the crash
            spot in dollars (positive).  If zero or negative,
            ``contracts_needed`` is returned as 0.
        per_contract_carry: Annualised carry cost of one contract in dollars
            (positive).  If zero, ``max_affordable_contracts`` is
            ``sys.maxsize``.
        carry_budget: Total annual carry dollars available.

    Returns:
        ``(contracts_needed, implied_annual_carry, within_budget,
        carry_headroom, max_affordable_contracts)``.

    """
    if per_contract_payoff > 0.0:
        contracts_needed = math.ceil(required_offset / per_contract_payoff)
    else:
        contracts_needed = 0

    implied_annual_carry = contracts_needed * per_contract_carry
    within_budget = implied_annual_carry <= carry_budget
    carry_headroom = carry_budget - implied_annual_carry
    max_affordable = (
        math.floor(carry_budget / per_contract_carry)
        if per_contract_carry > 0.0
        else sys.maxsize
    )

    return UnitSizingResult(
        contracts_needed=contracts_needed,
        implied_annual_carry=implied_annual_carry,
        within_budget=within_budget,
        carry_headroom=carry_headroom,
        max_affordable_contracts=max_affordable,
    )


def sizing_basis(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    purpose: str,
) -> SizingBasis:
    """Build the :class:`SizingBasis` every sizing surface shares.

    The offset it carries is covered on **gross** payoff (#436, decided
    2026-11-13); see the module docstring.

    Args:
        portfolio: Live portfolio supplying the underlying position.
        ips_config: Policy (carry budget, drawdown tolerance, crash basis,
            beta).
        purpose: Names the caller in the error ("hedge sizing",
            "strike-ladder sizing", ...).

    Returns:
        The shared sizing target.

    Raises:
        ValueError: When the book notional is 0 (no underlying position);
            sizing is undefined and never returns a fabricated zero result.

    """
    book_notional = abs(portfolio.underlying_quantity) * portfolio.spot_price
    if book_notional <= 0.0:
        msg = (
            f"{purpose} requires an underlying position; "
            "underlying_quantity is unset (book notional is 0)"
        )
        raise ValueError(msg)
    portfolio_beta = ips_config.sizing.portfolio_beta
    beta_adj_notional = beta_adjusted_notional(book_notional, portfolio_beta)
    # One crash basis, built the same way the book surfaces build theirs --
    # the depth is read back off it so the drawdown maths and the repricing
    # cannot drift apart.
    shock = CrashShock.from_ips(ips_config.convexity)
    return SizingBasis(
        book_notional=book_notional,
        portfolio_beta=portfolio_beta,
        beta_adjusted_notional=beta_adj_notional,
        carry_budget=ips_config.budget.annual_carry_pct / 100.0 * book_notional,
        required_crash_offset=required_crash_offset(
            book_notional,
            shock.crash_scenario_pct,
            ips_config.drawdown.max_tolerance_pct,
            portfolio_beta=portfolio_beta,
        ),
        shock=shock,
    )


# ---------------------------------------------------------------------------
# Pricing wrapper
# ---------------------------------------------------------------------------


def size_hedge(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    candidate_pct_otm: float,
    candidate_maturity_years: float,
) -> HedgeSizingResult:
    """Size a candidate put against the IPS risk-budget constraints.

    Derives the strike from *candidate_pct_otm*, delegates per-contract
    pricing to :func:`~deltadewa.analysis.candidate.evaluate_candidate`, then
    calls :func:`size_from_unit` for the scalar arithmetic.

    The per-contract payoff is priced with the **same crash skew** the book
    surfaces use — ``crash_vol_shock`` plus the per-leg ``skew_steepening``
    anchored to each candidate's own ``skew_reference_delta`` wing, all sourced
    from ``ips_config.convexity`` (M1.7). Sizing therefore no longer
    under-states payoffs on the flat bump and over-hedges relative to the gauge.

    Sizing operates on the **beta-adjusted (SPX-equivalent) notional**
    ``book_notional * ips_config.sizing.portfolio_beta`` (handbook
    `Beta-Adjusted Hedge Sizing
    <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_):
    the crash offset is measured against it, so a book beta
    below/above 1.0 sizes the hedge down/up proportionally. The achieved
    convexity is *reported* on the strip's basis (gain over the unadjusted
    book notional, #410), so beta changes the contracts bought but not the
    yardstick the result is read against. ``portfolio_beta``
    is a **user input, not estimated** (set in the IPS); SPX puts hedge only the
    systematic component and therefore **under-protect idiosyncratic risk**. The
    carry budget stays on the true ``book_notional`` — the premium budget is a
    fraction of actual wealth, which beta does not change.

    Args:
        portfolio: Live portfolio; supplies spot, vol, rate, div, exercise
            style, and valuation date.
        ips_config: Policy parameters (carry budget, drawdown tolerance,
            crash scenario, convexity target band, portfolio beta).
        candidate_pct_otm: Strike as percent out-of-the-money
            (e.g. 5.0 → ``strike = spot * 0.95``).
        candidate_maturity_years: Time to expiry in years
            (e.g. 0.25 for ~3 months).

    The candidate is priced where the portfolio says a candidate there trades
    (``OptionPortfolio.candidate_vol``): the fetched smile.

    Returns:
        ``HedgeSizingResult`` with all sizing and convexity metrics.

    Raises:
        ValueError: When the book notional is 0 (no underlying position);
            sizing is undefined and never returns a fabricated zero result.

    """
    basis = sizing_basis(portfolio, ips_config, purpose="hedge sizing")

    strike = portfolio.spot_price * (1.0 - candidate_pct_otm / 100.0)
    metrics = evaluate_candidate(
        portfolio,
        strike=strike,
        maturity_years=candidate_maturity_years,
        shock=basis.shock,
    )

    sizing = size_from_unit(
        basis.required_crash_offset,
        metrics.per_contract_payoff,
        metrics.per_contract_carry,
        basis.carry_budget,
    )

    # The strip's own gauge, scaled by the contracts sized -- never a
    # second formula (#410). Sizing still *sizes* on gross payoff vs the
    # beta-adjusted offset above; only the achieved-convexity reading moved.
    achieved_convexity_pct = (
        sizing.contracts_needed * metrics.per_contract_convexity_pct
    )
    achieved_convexity = grade_convexity(
        achieved_convexity_pct,
        ips_config.convexity,
        at_shock_pct=basis.shock.crash_scenario_pct,
    )

    return HedgeSizingResult(
        candidate_pct_otm=candidate_pct_otm,
        candidate_maturity_years=candidate_maturity_years,
        book_notional=basis.book_notional,
        portfolio_beta=basis.portfolio_beta,
        beta_adjusted_notional=basis.beta_adjusted_notional,
        carry_budget=basis.carry_budget,
        required_crash_offset=basis.required_crash_offset,
        per_contract_payoff=metrics.per_contract_payoff,
        per_contract_intrinsic_floor=metrics.per_contract_intrinsic_floor,
        per_contract_carry=metrics.per_contract_carry,
        contracts_needed=sizing.contracts_needed,
        implied_annual_carry=sizing.implied_annual_carry,
        within_budget=sizing.within_budget,
        carry_headroom=sizing.carry_headroom,
        max_affordable_contracts=sizing.max_affordable_contracts,
        achieved_convexity_pct=achieved_convexity_pct,
        achieved_convexity=achieved_convexity,
        vol_quote=metrics.vol_quote,
    )
