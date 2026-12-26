"""Draw "Where the program stands": five cards and the market line (12b.1).

The readings are ``reporting.readings``', the same the compliance rows and the
digest read. A card is a name, a value, a verdict and a band, and nothing else;
the precise term is its hover. This module only draws them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from dash import html

from deltadewa.analysis.breach_escalation import ACCEPTED_WORD
from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import format_date

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.reporting.readings import Reading

__all__ = ["market_line", "reading_cards"]

_BAND = "Band: {band}"


def _data_key(reading: Reading) -> dict[str, Any]:
    """Name the reading in the markup, for a test to read it by."""
    return {"data-reading": reading.key}


def _state(reading: Reading) -> str:
    """Name a card's state, for its class: inside, outside or unmeasured."""
    if reading.inside is None:
        return "unmeasured"
    return "inside" if reading.inside else "outside"


def _verdict(reading: Reading) -> str:
    """Say a card's verdict word, or that it was not measured."""
    return "" if reading.verdict is None else say(reading.verdict)


def _accepted(reading: Reading, accepted: Mapping[str, date]) -> str:
    """Say a breach was accepted, beside its FAIL and never instead of it."""
    if (
        reading.verdict is not ComplianceStanding.FAIL
        or reading.metric is None
        or reading.metric not in accepted
    ):
        return ""
    return f"{ACCEPTED_WORD} {format_date(accepted[reading.metric])}"


def card(reading: Reading, accepted: Mapping[str, date]) -> html.Div:
    """Draw one card: the name, the value, the verdict word and the band.

    A breach the review accepted says so beside its FAIL. The grade never
    changes with a decision.
    """
    return html.Div(
        [
            html.Span(
                reading.name,
                className="reading-card__name",
                title=reading.term,
            ),
            html.Span(reading.shown, className="reading-card__value"),
            html.Span(
                " ".join(
                    part
                    for part in (
                        _verdict(reading),
                        _accepted(reading, accepted),
                    )
                    if part
                ),
                className="reading-card__verdict",
            ),
            html.Span(
                "" if not reading.band else _BAND.format(band=reading.band),
                className="reading-card__band",
            ),
        ],
        className=f"reading-card reading-card--{_state(reading)}",
        **_data_key(reading),
    )


def reading_cards(
    readings: Sequence[Reading],
    *,
    accepted: Mapping[str, date] | None = None,
) -> html.Div:
    """Draw the Tier-1 cards, in the order they were read."""
    marks = {} if accepted is None else accepted
    return html.Div(
        [card(reading, marks) for reading in readings],
        className="reading-cards",
        id="reading-cards",
    )


def _market_item(reading: Reading) -> html.Li:
    """Draw one market reading: its name, then what it reads."""
    parts = [reading.shown, _verdict(reading)]
    return html.Li(
        [
            html.Span(
                reading.name,
                className="market-line__name",
                title=reading.term,
            ),
            " ",
            html.Span(
                " · ".join(part for part in parts if part),
                className="market-line__value",
            ),
        ],
        className=f"market-line__item market-line__item--{_state(reading)}",
        **_data_key(reading),
    )


def market_line(readings: Sequence[Reading]) -> html.Ul:
    """Draw the Tier-2 line: the market read, under the cards."""
    return html.Ul(
        [_market_item(reading) for reading in readings],
        className="market-line",
        id="market-line",
    )
