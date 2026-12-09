"""Draw the one shared legend on a page (9c.5, B3).

The words are :data:`deltadewa.analysis.vocabulary.LEGEND`'s, the same the
digest footer prints. This module only draws them.
"""

from __future__ import annotations

from dash import html

from deltadewa.analysis.vocabulary import LEGEND, word_key

__all__ = ["legend_block", "word_key_block"]


def legend_block() -> html.Ul:
    """Return the three levels and what each asks of a reader."""
    return html.Ul(
        [
            html.Li(
                [html.Strong(level.value), f" — {meaning}"],
                className=f"level-legend__item level--{level.name.lower()}",
            )
            for level, meaning in LEGEND
        ],
        className="level-legend",
    )


def word_key_block() -> html.Details:
    """Return every status word with its level and meaning, closed."""
    rows = [
        html.Tr(
            [
                html.Td(word),
                html.Td(
                    ", ".join(
                        "detail only" if level is None else level.value
                        for level in levels
                    ),
                ),
                html.Td(meaning),
            ],
        )
        for word, levels, meaning in word_key()
    ]
    return html.Details(
        [
            html.Summary("What each word means"),
            html.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Word"),
                                html.Th("What it asks of you"),
                                html.Th("Meaning"),
                            ],
                        ),
                    ),
                    html.Tbody(rows),
                ],
                className="planning-table",
            ),
            html.P(
                "A day is a calendar day. A session is a trading day, the "
                "unit a price's age is counted in.",
                className="plain-language",
            ),
            html.P(
                "(3rd week) beside an item: the third weekly digest running "
                "with it. Where the count may be short, the item says so.",
                className="plain-language",
            ),
            html.P(
                "PRICING FEED DOWN: the closing prices or the rate are older "
                "than ips.yaml allows, or one is missing. The line that says "
                "it says which, and what the book is priced on.",
                className="plain-language",
            ),
        ],
        className="word-key",
    )
