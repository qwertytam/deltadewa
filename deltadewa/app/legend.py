"""Draw the one shared legend on a page (9c.5, B3).

The words are :data:`deltadewa.analysis.vocabulary.LEGEND`'s, the same the
digest footer prints. This module only draws them.
"""

from __future__ import annotations

from dash import html

from deltadewa.analysis.pricing_resolution import FEED_DOWN_WORD
from deltadewa.analysis.vocabulary import LEGEND, TERMS, word_key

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
    """Return every status word and every term, with its meaning, closed."""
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
            html.Table(
                [
                    html.Thead(
                        html.Tr([html.Th("Term"), html.Th("Meaning")]),
                    ),
                    html.Tbody(
                        [
                            html.Tr(
                                [html.Td(term.word), html.Td(term.gloss)],
                            )
                            for term in TERMS
                        ],
                    ),
                ],
                className="planning-table",
            ),
            html.P(
                f"{FEED_DOWN_WORD}: the line that says it says which of the "
                "prices is old or missing, and what the book is priced on.",
                className="plain-language",
            ),
        ],
        className="word-key",
    )
