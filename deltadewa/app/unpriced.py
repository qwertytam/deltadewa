"""The page when nothing prices the book (A1).

On the ``_no_ips_layout`` precedent: with no spot or no rate (a new host
before its first refresh, or a feed and history both unreadable) there is no
priced book, so a page shows what to do and the market data, and **nothing
priced**. Never a table of figures computed on a stand-in number.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from dash import html

from deltadewa.app.panel_guard import NoticeKind, panel_notice

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dash.development.base_component import Component

    from deltadewa.state import ProgramState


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
