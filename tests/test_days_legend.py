"""Every surface that counts days says once that a day is a calendar day.

Decision 11 of the B10 close-out: a number followed by "days" is not
qualified at each site ("calendar days" thirteen times); each surface's legend
says it once. These pin the legends, and that no figure beside "days" moved
off the one formatter.
"""

from __future__ import annotations

from dash import html

from deltadewa.app.legend import word_key_block
from deltadewa.formatters.values import format_day_range, format_days
from deltadewa.reporting.weekly_report import _GLOSSARY

_SENTENCE = "a day is a calendar day"


def _text(component: object) -> str:
    """Return all the text under a Dash component, joined."""
    children = getattr(component, "children", None)
    if children is None:
        return ""
    if isinstance(children, str):
        return children
    if isinstance(children, list | tuple):
        return " ".join(_text(child) for child in children)
    return _text(children)


def test_the_page_word_key_says_a_day_is_a_calendar_day() -> None:
    """/monitor and /design mount one word key, and it carries the sentence."""
    assert isinstance(word_key_block(), html.Details)
    assert _SENTENCE in _text(word_key_block()).lower()


def test_the_digest_glossary_says_a_day_is_a_calendar_day() -> None:
    """The digest's footer glossary carries the same sentence."""
    definitions = " ".join(definition for _, definition in _GLOSSARY).lower()
    assert _SENTENCE in definitions


def test_the_day_forms_do_not_qualify_each_site() -> None:
    """A count says "days"; the legend says which days (no "calendar" tag)."""
    assert "calendar" not in format_days(42)
    assert "calendar" not in format_day_range(31, 60)
