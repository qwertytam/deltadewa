"""Draw the cost block of "Positions and rolls" (12b.1).

The figures are ``reporting.headline_numbers``', the same the weekly digest
prints, so the page and the email cannot differ. This module only draws them:
the annual carry in dollars, and the cost since the position history began
with the sentences that qualify it (its gauge against the budget and any
re-pricings).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from dash import html

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.reporting.headline_numbers import HeadlineNumber

__all__ = ["cost_block"]


def _data_key(
    number: HeadlineNumber,
    *,
    name: str = "data-number",
) -> dict[str, Any]:
    """Name the figure in the markup, for a test to read it by."""
    return {name: number.key}


def cost_block(
    numbers: Sequence[HeadlineNumber],
    *,
    valuation_line: str | None = None,
) -> html.Div:
    """Return the cost figures, each with what it is and what qualifies it.

    A number that goes on to say more (the realized cost's gauge sentence and
    its re-pricings) has those sentences under the figures, headed by its
    label. *valuation_line* says which close prices them and which day they
    count from, once.
    """
    grid = html.Div(
        [
            html.Div(
                [
                    html.Span(number.label, className="big-number-label"),
                    html.Span(number.value, className="headline-number__value"),
                    html.Span(
                        number.note or "",
                        className="headline-number__note",
                    ),
                ],
                className="headline-number",
                **_data_key(number),
            )
            for number in numbers
        ],
        className="headline-numbers",
    )
    details = [
        html.Div(
            [html.P(number.label, className="headline-detail__label")]
            + [
                html.P(line, className="plain-language")
                for line in number.detail
            ],
            className="headline-detail",
            **_data_key(number, name="data-detail"),
        )
        for number in numbers
        if number.detail
    ]
    return html.Div(
        [
            grid,
            *(
                []
                if valuation_line is None
                else [html.P(valuation_line, className="plain-language")]
            ),
            *details,
        ],
        className="cost-block",
        id="cost-block",
    )
