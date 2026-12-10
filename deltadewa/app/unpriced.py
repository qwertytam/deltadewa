"""What a page says when the book, or one lot of it, is not priced (A1).

On the ``_no_ips_layout`` precedent: with no spot or no rate (a new host
before its first refresh, or a feed and history both unreadable) there is no
priced book, so a page shows what to do and the market data, and **nothing
priced**. Never a table of figures computed on a stand-in number.
"""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Final, ParamSpec, cast

from dash import html

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.app.panel_guard import NoticeKind, panel_notice
from deltadewa.clock import days_between
from deltadewa.formatters.values import format_days

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from dash.development.base_component import Component

    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.state import ProgramState

#: How a panel of totals or averages opens its note: its figures are real,
#: and are not the whole book's.
TOTALS_LEAD: Final = "These figures leave out"

_P = ParamSpec("_P")


def name_with_days(portfolio: OptionPortfolio) -> str:
    """Name the unpriced lots, each with how long it has to run."""
    runs = [
        (leg, days_between(portfolio.valuation_date, leg.maturity_date))
        for leg in portfolio.unpriced_legs
    ]
    return "; ".join(
        f"{leg.label()} ({format_days(days)} to expiry)" for leg, days in runs
    )


def book_figures_not_measured(portfolio: OptionPortfolio) -> html.P:
    """Say why a page shows no whole-book figure while a lot is unpriced.

    ``/monitor`` shows none (decided 2026-12-01). A figure over the other
    lots can err either way: without a short put the hedge's gain reads too
    high, without a long put its carry reads too low. ``/design`` keeps such
    figures, labelled, for working out what is going on.
    """
    elsewhere = (
        " /design shows the priced lots' figures, labelled."
        if portfolio.positions
        else ""
    )
    return html.P(
        f"{NOT_MEASURED.capitalize()} while a lot is not priced: "
        f"{name_with_days(portfolio)}. A figure over the other lots would "
        f"not be the book's.{elsewhere} Market data says why.",
        className="env-verdict env-verdict--warn unpriced-note",
    )


def with_unpriced_note(
    portfolio: OptionPortfolio,
    lead: str,
    view: Callable[[], Component],
) -> Component:
    """Return a per-lot panel's *view*, naming the lots it cannot include.

    A lot nothing prices is not among the priced book's positions, so a
    panel built from them would drop it without a word. Its expiry needs no
    price and is the thing not to miss, so each is named with its days to
    run. With no priced lot at all, the note is the whole panel.

    Args:
        portfolio: The priced book.
        lead: How the note opens, before the lots ("No roll action for").
        view: Builds the panel from the priced lots.

    Returns:
        The panel.

    """
    if not portfolio.unpriced_legs:
        return view()
    note = html.P(
        f"{lead} {name_with_days(portfolio)}: {NOT_MEASURED}. "
        "Market data says why.",
        className="env-verdict env-verdict--warn unpriced-note",
    )
    return html.Div([note, view()] if portfolio.positions else [note])


def names_unpriced_in_totals(
    render: Callable[_P, Component],
) -> Callable[_P, Component]:
    """Name, on a panel of totals, the lots its totals leave out.

    For a panel renderer that takes its priced book as the keyword
    ``portfolio``. The page's header says totals leave a lot out, and a
    reader far down a long page does not have it in view.
    """

    @wraps(render)
    def _render(*args: _P.args, **kwargs: _P.kwargs) -> Component:
        return with_unpriced_note(
            cast("OptionPortfolio", kwargs["portfolio"]),
            TOTALS_LEAD,
            lambda: render(*args, **kwargs),
        )

    return _render


def build_unpriced_layout(
    state: ProgramState,
    *,
    title: str,
    page_class: str,
    queue: Component,
    body: Sequence[Component],
) -> html.Div:
    """Build the "nothing is priced" page.

    What to do is the action queue's (9c.4): with nothing priced it is the
    feed item, the overrides and the dividend, so this page says why nothing
    is priced and then shows the queue, the one place that says "do this".

    Args:
        state: The program state, for why it is not priced.
        title: The page heading.
        page_class: The page's own CSS class.
        queue: The action queue block.
        body: What follows the queue: the Market data panel.

    Returns:
        The page.

    """
    reason = state.resolution.error
    lead = (
        "Nothing is priced: there is no spot or no rate from the feed or its "
        "recorded history."
        if reason is None
        else f"Nothing is priced: {reason}."
    )
    return html.Div(
        [
            html.H1(title),
            panel_notice(
                f"{lead} No figure is shown until something prices the book.",
                kind=NoticeKind.ERROR,
            ),
            queue,
            *body,
        ],
        className=f"page {page_class}",
    )
