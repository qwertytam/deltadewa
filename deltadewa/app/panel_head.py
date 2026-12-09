"""Verdict first: a panel's first line is its question, then the answer (9c.5).

The design's house style (B4). A graded panel's answer is read from the same
object the panel then details, never worked out again for the line. A panel
that only shows something says so instead of inventing a verdict.

:func:`collapsed_section` is the default-closed form (B5): the heading and the
question line are the disclosure's summary, so a reader who opens nothing
still gets every answer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import html

if TYPE_CHECKING:
    from dash.development.base_component import Component

__all__ = ["NOT_GRADED", "collapsed_section", "question_line"]

#: What a panel that grades nothing says in place of an answer.
NOT_GRADED: Final = "For information: nothing here passes or fails."

#: What a position's value is, said under every table that shows one (#584).
MODEL_VALUE_NOTE: Final = (
    "Model value: the pricing model's value of the lot on its own IV source, "
    "at the priced close, so it is not the quoted mid times the contract "
    "size times the contracts."
)


def question_line(question: str, answer: str = NOT_GRADED) -> html.P:
    """Return the question a panel answers, followed by the answer."""
    return html.P(
        [html.Strong(question), " ", answer],
        className="panel-question",
    )


def collapsed_section(
    title: str,
    question: str,
    answer: str,
    body: Component,
    *,
    class_name: str = "",
    opened: bool = False,
) -> html.Details:
    """Return a section closed by default, its answer readable while closed.

    Args:
        title: The section's heading.
        question: The question it answers.
        answer: The answer, in a sentence.
        body: The details. The caller guards it; the heading and the answer
            stand outside it, so a degraded body keeps both.
        class_name: Extra classes for the disclosure.
        opened: Render it open.

    """
    return html.Details(
        [
            html.Summary([html.H2(title), question_line(question, answer)]),
            body,
        ],
        className=f"collapsible {class_name}".strip(),
        open=opened,
    )
