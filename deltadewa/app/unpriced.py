"""What a page says when the book, or one lot of it, is not priced (A1).

On the ``_no_ips_layout`` precedent: with no spot or no rate (a new host
before its first refresh, or a feed and history both unreadable) there is no
priced book, so a page shows what to do and the market data, and **nothing
priced**. Never a table of figures computed on a stand-in number.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from dash import html

from deltadewa.app.panel_guard import NoticeKind, panel_notice
from deltadewa.clock import days_between

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from dash.development.base_component import Component

    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.state import ProgramState

#: What an exploration panel says when lots are held and none is priced.
_NOTHING_PRICED_LOT: str = (
    "No held lot is priced, so there is nothing to show. Market data says why."
)


def empty_book_message(portfolio: OptionPortfolio, no_lots: str) -> str:
    """Say why a panel has no priced lot to show.

    *no_lots* ("add a position") is only true of a book that holds none.
    """
    return _NOTHING_PRICED_LOT if portfolio.unpriced_legs else no_lots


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
        lead: How the note opens, before the lots ("No roll verdict for").
        view: Builds the panel from the priced lots.

    Returns:
        The panel.

    """
    if not portfolio.unpriced_legs:
        return view()
    names = "; ".join(
        f"{leg.label()} "
        f"({days_between(portfolio.valuation_date, leg.maturity_date)}d to "
        "expiry)"
        for leg in portfolio.unpriced_legs
    )
    note = html.P(
        f"{lead} {names}: not priced. Market data says why.",
        className="env-verdict env-verdict--warn unpriced-note",
    )
    return html.Div([note, view()] if portfolio.positions else [note])


def build_unpriced_layout(
    state: ProgramState,
    *,
    title: str,
    page_class: str,
    body: Sequence[Component],
) -> html.Div:
    """Build the "nothing is priced" page.

    Args:
        state: The program state, for why it is not priced.
        title: The page heading.
        page_class: The page's own CSS class.
        body: What follows the notice: the Market data panel.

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
                f"{lead} Do this: run the market-data refresh, then restart "
                "the app (docs/RUNBOOK.md §9). No figure is shown until "
                "something prices the book.",
                kind=NoticeKind.ERROR,
            ),
            *body,
        ],
        className=f"page {page_class}",
    )
