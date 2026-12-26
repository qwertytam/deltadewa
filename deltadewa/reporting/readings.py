"""The readings a reader meets first: five cards and the market line (12b.1).

``/monitor``'s five cards, the compliance rows and the weekly digest read
**one function per reading**. A card is a name, a value, a verdict and a band
and nothing else; the precise term is its hover. The verdicts are the rows':
:func:`tier_one` grades through
:func:`~deltadewa.reporting.program_report.build_ips_compliance`, the program's
one definition of "in policy", and reads the efficiency from
:func:`~deltadewa.analysis.hedge_efficiency.hedge_efficiency`, so a card cannot
say what its row does not. ``tests/test_readings.py`` pins it on the four
cold-read states.

Tier-1 is Part X #1 to #5 (``docs/part-x-coverage.md``): carry, convexity,
vega sufficiency, hedge efficiency and the net loss in the IPS crash. Tier-2 is
the market read that decides what protection to buy: the VIX against its
band, the skew percentile, the term shape, the price of protection now and the
timing verdict. It stands under the cards and is never counted in them.

**Nothing here computes a figure.** A value is read off a row or a section,
and rounded by its kind for a card (style rule 4, ``Context.CARD``): whole
percent, except that a reading is never rounded across the edge it is graded
against (#436).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import ACCEPTED_WORD
from deltadewa.analysis.compliance import ComplianceStanding, HedgeDirection
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.market_environment import (
    classify_skew_percentile,
    describe_skew_percentile,
)
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.sentences import (
    MULTIPLE,
    PCT,
    Context,
    Edged,
    fill,
    sentence,
)
from deltadewa.formatters.values import (
    format_date,
    format_multiple_band,
    format_percentile_band,
    format_vix_band,
    format_vix_level,
)
from deltadewa.reporting.program_report import build_ips_compliance

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date
    from enum import StrEnum

    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.ips_config import IpsMarketEnvironment
    from deltadewa.reporting.compliance_sections import ComplianceSections

__all__ = [
    "INSIDE",
    "Reading",
    "accepted_words",
    "standing_answer",
    "tier_one",
    "tier_two",
]

#: The verdicts that mean a reading is inside its band.
INSIDE: Final[frozenset[StrEnum]] = frozenset(
    {ComplianceStanding.PASS, EfficiencyVerdict.ACCEPTABLE},
)

_HOVERS: Final = {
    "carry": (
        "Annual carry cost: what a year of holding the hedge costs, "
        "as a share of the underlying's notional."
    ),
    "convexity": (
        "Crash convexity: what the hedge gains in the IPS crash, "
        "as a share of the protected book."
    ),
    "vega": (
        "Vega sufficiency: what the book gains if volatility rises ten "
        "points, as a share of the protected book."
    ),
    "efficiency": (
        "Hedge efficiency: the hedge's gain in the IPS crash, as a "
        "multiple of a year's carry."
    ),
    "net-loss": (
        "Net loss in the IPS crash: the underlying's loss less the "
        "hedge's gain, as a share of the protected book."
    ),
    "vix": ("The VIX, read against the IPS band for volatility."),
    "skew": (
        "The CBOE SKEW index, ranked against its own history and read "
        "against the IPS band."
    ),
    "term": (
        "Whether near volatility is priced under, over or level with "
        "later volatility."
    ),
    "cost": (
        "What protection costs to buy now: volatility and skew read together."
    ),
    "timing": (
        "Whether to add, keep or take gains on protection, from the "
        "market and the book's own convexity."
    ),
}


@dataclass(frozen=True)
class Reading:
    """One reading, as a card or a line shows it.

    Attributes:
        key: A stable name, for a surface's markup and a test.
        name: What the reading is, in the words a reader uses.
        term: The precise definition: the hover.
        shown: The value as a card prints it, or ``not measured``.
        value: The reading as a number, or ``None`` when it has none.
        verdict: The status word's member, or ``None`` for a reading with no
            grade or one that could not be taken.
        band: The band it is read against, or ``""`` for an ungraded one.
        why: Why it was not measured, or ``None``.
        metric: The compliance row's own name, for a surface that says
            beside a breach that it was accepted; ``None`` for a reading
            that is not a row.
        edge: The band edge it is graded against, so an earlier value of the
            same reading is rounded the same way; ``None`` when it has none.

    """

    key: str
    name: str
    term: str
    shown: str
    value: float | None
    verdict: StrEnum | None
    band: str
    why: str | None = None
    metric: str | None = None
    edge: float | None = None

    @property
    def inside(self) -> bool | None:
        """Whether it is inside its band; ``None`` when it was not measured."""
        if self.verdict is None:
            return None
        return self.verdict in INSIDE


def _edge(row: IpsComplianceRow) -> float | None:
    """Return the band edge a reading sits nearest: the one it is graded on."""
    reading = row.reading
    edges = [e for e in (row.floor, row.ceiling) if e is not None]
    if reading is None or not edges:
        return None
    return min(edges, key=lambda edge: abs(reading - edge))


def _unmeasured(
    key: str,
    name: str,
    band: str,
    why: str,
    *,
    metric: str | None = None,
) -> Reading:
    """Return a reading that could not be taken, and why."""
    return Reading(
        key=key,
        name=name,
        term=f"{_HOVERS[key]} {NOT_MEASURED.capitalize()}: {why}.",
        shown=NOT_MEASURED,
        value=None,
        verdict=None,
        band=band,
        why=why,
        metric=metric,
    )


def _from_row(
    key: str,
    name: str,
    row: IpsComplianceRow,
    *,
    unpriced: int,
) -> Reading:
    """Read a compliance row as a card: the row's grade, the card's rounding."""
    if row.passes is None or row.reading is None:
        why = lots_not_priced(unpriced) if unpriced else "it could not be read"
        return _unmeasured(key, name, row.target, why, metric=row.metric)
    edge = _edge(row)
    value = row.reading
    shown = fill(
        PCT,
        value if edge is None else Edged(value, edge),
        Context.CARD,
    )
    return Reading(
        key=key,
        name=name,
        term=_HOVERS[key],
        shown=shown,
        value=value,
        verdict=(
            ComplianceStanding.PASS if row.passes else ComplianceStanding.FAIL
        ),
        band=row.target,
        metric=row.metric,
        edge=edge,
    )


def _short_of(rows: Sequence[tuple[str, IpsComplianceRow]]) -> str:
    """Name the rows of the book that are short and ask for more hedge (#304).

    Empty when none is: an attractive ratio over a book inside its bands is
    a good deal, and the card says nothing.
    """
    return " and ".join(
        name
        for name, row in rows
        if row.passes is False and row.direction is HedgeDirection.ADD
    )


#: Which side of its band an efficiency outside it is on, said beside it.
_SIDE: Final = {
    EfficiencyVerdict.POOR: "below it",
    EfficiencyVerdict.ATTRACTIVE: "above it",
}


def _efficiency_reading(
    efficiency: HedgeEfficiency | None,
    *,
    unpriced: int,
    short_of: str = "",
) -> Reading:
    """Read the hedge efficiency as a card: the ratio and its band."""
    if efficiency is None:
        return _unmeasured(
            "efficiency",
            "Efficiency",
            "",
            lots_not_priced(unpriced) if unpriced else "it could not be read",
        )
    band = format_multiple_band(
        efficiency.band_min_ratio,
        efficiency.band_max_ratio,
    )
    if efficiency.ratio is None or efficiency.verdict is None:
        return _unmeasured(
            "efficiency",
            "Efficiency",
            band,
            "the book has no carry to divide by",
        )
    # The ratio is never shown rounded onto an edge of its band.
    ratio = efficiency.ratio
    nearest = min(
        (efficiency.band_min_ratio, efficiency.band_max_ratio),
        key=lambda edge: abs(edge - ratio),
    )
    where = _SIDE.get(efficiency.verdict)
    # #304: an ATTRACTIVE ratio over a book short of its bands is a tiny
    # carry in the denominator, not a good deal, and the card says so.
    if short_of and efficiency.verdict is EfficiencyVerdict.ATTRACTIVE:
        where = f"{where}, because the book is short of {short_of}"
    return Reading(
        key="efficiency",
        name="Efficiency",
        term=_HOVERS["efficiency"],
        shown=fill(
            MULTIPLE,
            Edged(ratio, nearest),
            Context.CARD,
        ),
        value=efficiency.ratio,
        verdict=efficiency.verdict,
        band=band if where is None else f"{band}; {where}",
        edge=nearest,
    )


def tier_one(
    sections: ComplianceSections,
    efficiency: HedgeEfficiency | None,
) -> tuple[Reading, ...]:
    """Return the five Tier-1 readings, in the order the cards stand.

    The first, second, third and fifth are the IPS compliance rows, graded by
    :func:`~deltadewa.reporting.program_report.build_ips_compliance` from the
    same sections, so a card's verdict is its row's by construction. The
    fourth is the hedge efficiency: a reading against its band that is **not**
    a compliance row and not a queue item (``build_ips_compliance`` says why).

    Args:
        sections: The four readings at the IPS anchor, as
            :func:`~deltadewa.reporting.compliance_sections.compliance_sections_at_ips_anchor`
            returns them.
        efficiency: The efficiency at the same anchor, or ``None`` when it
            could not be read.

    Returns:
        The five, in the order the page shows them. With any lot unpriced
        every one reads not measured, as the rows do.

    """
    cost = sections[0]
    unpriced = cost.unpriced_lots
    carry_row, convexity_row, vega_row, loss_row = build_ips_compliance(
        *sections,
    ).rows
    carry = _from_row("carry", "Carry", carry_row, unpriced=unpriced)
    if (
        carry.verdict is ComplianceStanding.PASS
        and cost.earned_pct_of_notional > 0
    ):
        earned = fill(
            PCT,
            Edged(cost.earned_pct_of_notional, 0.0),
            Context.CARD,
        )
        carry = Reading(
            key=carry.key,
            name=carry.name,
            term=carry.term,
            shown=f"earns {earned}",
            value=carry.value,
            verdict=carry.verdict,
            band=carry.band,
            metric=carry.metric,
            edge=carry.edge,
        )
    return (
        carry,
        _from_row("convexity", "Convexity", convexity_row, unpriced=unpriced),
        _from_row("vega", "Vega sufficiency", vega_row, unpriced=unpriced),
        _efficiency_reading(
            None if unpriced else efficiency,
            unpriced=unpriced,
            short_of=_short_of(
                (("convexity", convexity_row), ("vega", vega_row)),
            ),
        ),
        _from_row("net-loss", "Net loss", loss_row, unpriced=unpriced),
    )


def tier_two(
    environment: MarketEnvironment,
    policy: IpsMarketEnvironment,
    decision: DecisionResult | None,
) -> tuple[Reading, ...]:
    """Return the Tier-2 line: the market read, from one assessed environment.

    VIX against its band, the skew percentile (with its window), the term
    shape (unbanded since N11), the price of protection now and the timing
    verdict. Each is from *environment*, the one the queue and every other
    reading on the page share (decision 7).

    Args:
        environment: The assessed market environment.
        policy: The IPS market-environment policy.
        decision: The timing verdict, or ``None`` with no convexity policy.

    Returns:
        The five, in the order the line shows them. A reading the feed could
        not supply reads not measured.

    """
    why = "the feed could not supply it"
    vix_band = format_vix_band(
        policy.vol_regime_low * 100,
        policy.vol_regime_high * 100,
        sep="\u2013",
    )
    skew_band = format_percentile_band(
        policy.skew_low_pctile,
        policy.skew_high_pctile,
        sep="\u2013",
    )
    if environment.vix is None or environment.regime_label is None:
        vix = _unmeasured("vix", "VIX regime", vix_band, why)
    else:
        vix = Reading(
            "vix",
            "VIX regime",
            _HOVERS["vix"],
            format_vix_level(environment.vix, places=1),
            environment.vix,
            environment.regime_label,
            vix_band,
        )
    if environment.skew_percentile is None:
        skew = _unmeasured("skew", "Skew", skew_band, why)
    else:
        skew = Reading(
            "skew",
            "Skew",
            _HOVERS["skew"],
            describe_skew_percentile(
                environment.skew_percentile,
                environment.skew_lookback_days,
            ),
            environment.skew_percentile,
            classify_skew_percentile(environment.skew_percentile, policy),
            skew_band,
        )
    if environment.term_shape is None:
        term = _unmeasured("term", "Forward volatility", "", why)
    else:
        term = Reading(
            "term",
            "Forward volatility",
            _HOVERS["term"],
            "",
            environment.forward_vol_front_3m,
            environment.term_shape,
            "",
        )
    if environment.hedge_cost_verdict is None:
        cost = _unmeasured("cost", "Price of protection now", "", why)
    else:
        cost = Reading(
            "cost",
            "Price of protection now",
            _HOVERS["cost"],
            "",
            None,
            environment.hedge_cost_verdict,
            "",
        )
    if decision is None:
        timing = _unmeasured(
            "timing",
            "Market timing",
            "",
            "no convexity policy is loaded",
        )
    else:
        timing = Reading(
            "timing",
            "Market timing",
            _HOVERS["timing"],
            "",
            None,
            decision.verdict,
            "",
        )
    return (vix, skew, term, cost, timing)


def _names(readings: Sequence[Reading]) -> str:
    """Name each reading, lower-cased, comma-joined."""
    return ", ".join(r.name.lower() for r in readings)


def accepted_words(
    reading: Reading,
    accepted: Mapping[str, date],
) -> str:
    """Say a breach was accepted, beside its FAIL and never instead of it.

    The grade never changes with a decision (9c.6): this is said beside it, on
    every surface that shows the reading, from the queue's own record.
    """
    if (
        reading.verdict is not ComplianceStanding.FAIL
        or reading.metric is None
        or reading.metric not in accepted
    ):
        return ""
    return f"{ACCEPTED_WORD} {format_date(accepted[reading.metric])}"


def standing_answer(readings: Sequence[Reading]) -> str:
    """Answer "where does the program stand?" from the five cards.

    ``<n> of <m> readings inside their bands``, then the ones outside, then
    the ones not measured: nothing else, since each card says its own number.
    A reading not measured is neither inside nor outside, so the answer never
    reads quieter than its data (9c.5).

    Args:
        readings: The Tier-1 cards.

    Returns:
        The answer.

    """
    inside = [r for r in readings if r.inside is True]
    outside = [r for r in readings if r.inside is False]
    unread = [r for r in readings if r.inside is None]
    # Only the readings that were graded are counted: a reading not measured
    # is named after, never a part of "n of m".
    said = (
        [
            sentence(
                "standing.inside",
                context=Context.CARD,
                inside=str(len(inside)),
                total=len(inside) + len(outside),
            ),
        ]
        if inside or outside
        else []
    )
    if outside:
        said.append(
            sentence(
                "standing.outside",
                context=Context.CARD,
                names=_names(outside),
            ),
        )
    if unread:
        said.append(
            sentence(
                "standing.unmeasured",
                context=Context.CARD,
                names=_names(unread),
            ),
        )
    return " ".join(said)
