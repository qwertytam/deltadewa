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


def _data_key(number: HeadlineNumber) -> dict[str, Any]:
    """Name the figure in the markup, for a test to read it by."""
    return {"data-number": number.key}


def five_numbers(
    numbers: Sequence[HeadlineNumber],
    *,
    stale_mark: str | None = None,
) -> html.Div:
    """Return the five figures, each with what it is and what qualifies it.

    With *stale_mark*, the line the strip and the queue carry stands over the
    figures too: they are read on the same old prices.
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
    if stale_mark is None:
        return grid
    return html.Div(
        [
            html.P(
                f"These figures are read {stale_mark}.",
                className="env-verdict env-verdict--warn",
            ),
            grid,
        ],
    )
