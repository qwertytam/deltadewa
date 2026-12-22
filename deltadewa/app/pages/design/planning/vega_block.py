"""Part X #4 Vega Sufficiency, shown under the Ladder composer (#440).

Not a panel of its own: it is the composer's question one step back (the
composer asks "how many contracts", this asks "does what we already hold
respond to volatility at all"). It is drawn whatever the composer does, since
it depends on neither the rungs nor an underlying position, so folding it into
the ladder's own render would let an unfinished entry or an empty book take
Part X #4 off the page.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from dash import html

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.breach_escalation import OUTSIDE_POLICY_WORD
from deltadewa.analysis.convexity_band import (
    COULD_NOT_BE_MEASURED,
    UNMEASURED_NOT_BREACHING,
)
from deltadewa.app.bands import band_bar
from deltadewa.formatters.values import format_pct
from deltadewa.reporting.program_report import build_vega_section

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

__all__ = ["vega_sufficiency_block"]


def vega_sufficiency_block(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Component:
    """Render Part X #4: is the book big enough to answer a vol spike.

    It describes **the current book**, not the ladder above it, and says so,
    or the reading is naturally taken for the ladder's.

    The denominator is named for the same reason.
    ``calculate_vega_sufficiency_pct`` normalizes by total portfolio value
    (options **plus** underlying), which on a tail-hedge book is dominated
    by the equity leg: a reader assuming the option book alone would take
    this figure for something roughly two orders of magnitude larger.

    The band comparison comes from
    :func:`~deltadewa.reporting.program_report.build_vega_section`, not
    from an ``<=`` written out here (#409), so this block, the compliance
    strip and the digest give one answer.
    """
    section = build_vega_section(
        sufficiency_pct=PortfolioAnalyzer(
            portfolio,
        ).calculate_vega_sufficiency_pct(),
        ips_vega=ips_config.vega,
    )
    value = section.sufficiency_pct
    if value is None:  # a book with no value to normalise by (#467)
        return html.Div(
            [
                html.H4("Vega sufficiency"),
                html.P(
                    f"Vega sufficiency {COULD_NOT_BE_MEASURED} for this book. "
                    + UNMEASURED_NOT_BREACHING,
                    className="plain-language",
                ),
            ],
            id="vega-sufficiency",
        )
    verdict = "inside policy" if section.meets_target else OUTSIDE_POLICY_WORD
    # The referee's display rule, as the convexity panels use it (#469): the
    # figure printed beside "outside policy" never sits on the band's edge.
    return html.Div(
        [
            html.H4("Vega sufficiency"),
            html.P(
                "The book as it stands moves "
                f"{section.display(of=None)} of total "
                "portfolio value (options plus underlying) per +10 vol "
                f"points, against an IPS band of "
                f"{section.band_display(of=None, sep='-')} "
                f"({verdict}). "
                "This describes the current book, not the ladder above.",
                className="plain-language",
            ),
            band_bar(
                value=value,
                low=section.floor_pct,
                high=section.ceiling_pct,
                fmt=partial(format_pct, of=None),
                within=section.meets_target,
                value_text=section.display(of=None),
            ),
        ],
        id="vega-sufficiency",
    )
