"""Draw "Where the program stands": the five headline numbers (9c.5, B5).

The figures are ``reporting.headline_numbers``', the same the weekly digest
prints. This module only draws them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from dash import html

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.reporting.headline_numbers import HeadlineNumber

__all__ = ["five_numbers"]


def _data_key(
    number: HeadlineNumber,
    *,
    name: str = "data-number",
) -> dict[str, Any]:
    """Name the figure in the markup, for a test to read it by."""
    return {name: number.key}


def five_numbers(
    numbers: Sequence[HeadlineNumber],
    *,
    stale_mark: str | None = None,
    valuation_line: str | None = None,
) -> html.Div:
    """Return the five figures, each with what it is and what qualifies it.

    A number that goes on to say more (the realized cost's gauge sentence and
    its re-pricings) has those sentences under the grid, headed by its label.

    With *stale_mark*, the line the strip and the queue carry stands over the
    figures too: they are read on the same old prices. *valuation_line* says
    which close prices them and which day they count from.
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
    body = html.Div(
        [
            grid,
            *(
                []
                if valuation_line is None
                else [html.P(valuation_line, className="plain-language")]
            ),
            *details,
        ],
    )
    if stale_mark is None:
        return body
    return html.Div(
        [
            html.P(
                f"These figures are read {stale_mark}.",
                className="env-verdict env-verdict--warn",
            ),
            body,
        ],
    )
