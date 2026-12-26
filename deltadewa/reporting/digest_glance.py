"""The digest's second zone: the program at a glance (12b.2).

The same five Tier-1 readings and the same Tier-2 line ``/monitor`` draws,
read from the same functions (:func:`~deltadewa.reporting.readings.tier_one`
and :func:`~deltadewa.reporting.readings.tier_two`), each with last week's
value beside it. Nothing here grades or computes a reading: a line's verdict
is its compliance row's word, and a prior value is read off the snapshot the
digest already holds.

**No snapshot key is added.** Where the snapshot lacks a reading (vega
sufficiency, the efficiency, the net loss and forward volatility were never
stored as values) the line says nothing about last week, and one footnote
names every reading that has no prior value (rule 3). A prior value is never
fabricated, and never shown across a change of basis: a skew percentile ranked
over a different window is a different number.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING

from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.market_environment import HedgeCostVerdict, VixBand
from deltadewa.analysis.sentences import PCT, Context, Edged, fill, sentence
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    format_ordinal_percentile,
)
from deltadewa.reporting.program_report import expired_legs_caveat
from deltadewa.reporting.readings import (
    Reading,
    accepted_words,
    standing_answer,
    tier_one,
    tier_two,
)
from deltadewa.reporting.weekly_snapshot import said_word

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.reporting.page_readings import PageReadings
    from deltadewa.reporting.weekly_snapshot import WeeklySnapshot

__all__ = [
    "GLANCE_QUESTION",
    "Glance",
    "Unavailable",
    "build_glance",
    "glance_html",
    "glance_markdown",
    "glance_unavailable_html",
    "glance_unavailable_markdown",
]

_logger = logging.getLogger(__name__)

#: Zone 2's question, on the pages and in the digest.
GLANCE_QUESTION = "Where does the program stand?"


@dataclass(frozen=True)
class Unavailable:
    """A part of the digest that could not be built, and why (12b.2).

    Attributes:
        reason: The exception's type name: the log has the text, and a
            reader needs only to know the part is missing.

    """

    reason: str


@dataclass(frozen=True)
class Glance:
    """Zone 2: the readings, last week's values and what was said of them.

    Attributes:
        cards: The five Tier-1 readings.
        market: The Tier-2 line.
        priors: Last week's value of a reading, as a phrase, by reading key.
            A reading with no entry has no prior value to show.
        first_run: Whether there is no prior snapshot at all.
        answer: The standing answer: ``n of m`` inside their bands.
        caveats: What is said beside the cards: a figure that left an expired
            lot out (#375).

    """

    cards: tuple[Reading, ...]
    market: tuple[Reading, ...]
    priors: Mapping[str, str]
    first_run: bool
    answer: str
    caveats: tuple[str, ...] = ()

    @property
    def readings(self) -> tuple[Reading, ...]:
        """Every reading the zone shows, cards first."""
        return self.cards + self.market

    def without_prior(self) -> tuple[Reading, ...]:
        """Return the readings that have no value from last week to show."""
        return tuple(r for r in self.readings if r.key not in self.priors)


def _percent(reading: Reading, prior: float) -> str:
    """Say last week's percentage as this week's is said: the same rounding."""
    value = prior if reading.edge is None else Edged(prior, reading.edge)
    return fill(PCT, value, Context.CARD)


def _prior_pct(reading: Reading, prior: float | None) -> str | None:
    """Return a percentage reading's prior phrase, or ``None`` without one."""
    return None if prior is None else _percent(reading, prior)


def _prior_skew(
    reading: Reading,
    prior: WeeklySnapshot,
    window: int | None,
) -> str | None:
    """Return last week's skew rank, but only over the same window."""
    if prior.skew_percentile is None or reading.value is None:
        return None
    if prior.skew_lookback_days != window:
        return None
    return format_ordinal_percentile(prior.skew_percentile)


def _prior_phrases(
    readings: Sequence[Reading],
    prior: WeeklySnapshot,
    skew_window: int | None,
) -> dict[str, str]:
    """Return what each reading read last week, where the snapshot has it.

    Carry and convexity are stored as values; the VIX regime, the price of
    protection and the timing verdict as words. The rest were never stored,
    so they have no entry: "no prior reading" is said for them, once.
    """
    by_key = {reading.key: reading for reading in readings}
    found: dict[str, str | None] = {}
    if "carry" in by_key:
        found["carry"] = _prior_pct(
            by_key["carry"],
            prior.carry_pct_of_notional,
        )
    if "convexity" in by_key:
        found["convexity"] = _prior_pct(
            by_key["convexity"],
            prior.convexity_pct,
        )
    if "vix" in by_key and prior.regime_label is not None:
        found["vix"] = said_word(VixBand, prior.regime_label)
    if "skew" in by_key:
        found["skew"] = _prior_skew(by_key["skew"], prior, skew_window)
    if "cost" in by_key and prior.hedge_cost_verdict is not None:
        found["cost"] = said_word(HedgeCostVerdict, prior.hedge_cost_verdict)
    if "timing" in by_key:
        found["timing"] = said_word(DecisionVerdict, prior.decision_verdict)
    return {key: said for key, said in found.items() if said is not None}


def _efficiency(readings: PageReadings) -> HedgeEfficiency | None:
    """Read the efficiency at the IPS anchor, or ``None`` if it cannot be.

    Read apart from the other four, as ``/monitor`` does: a raise in the
    scenario costs the efficiency line and leaves the rest standing.
    """
    try:
        return readings.scenario().efficiency
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("digest: the hedge efficiency could not be read")
        return None


def build_glance(
    readings: PageReadings,
    prior: WeeklySnapshot | None,
) -> Glance:
    """Read zone 2 from the one :class:`PageReadings` the digest holds.

    Args:
        readings: The per-request memo, the same ``/monitor`` reads.
        prior: Last week's snapshot, or ``None`` on a first run.

    Returns:
        The readings with their prior values and the standing answer.

    """
    sections = readings.sections()
    cards = tier_one(sections, _efficiency(readings))
    market = tier_two(
        readings.environment(),
        readings.ips_config.market_environment,
        readings.decision(),
    )
    window = readings.environment().skew_lookback_days
    caveat = expired_legs_caveat(sections[1].excluded_expired_legs)
    return Glance(
        cards=cards,
        market=market,
        priors=(
            {}
            if prior is None
            else _prior_phrases((*cards, *market), prior, window)
        ),
        first_run=prior is None,
        answer=standing_answer(cards),
        caveats=() if caveat is None else (caveat,),
    )


def _what(reading: Reading) -> str:
    """Name a reading and what it reads, in one phrase."""
    return f"{reading.name} {reading.shown}".strip()


def _line(
    reading: Reading,
    glance: Glance,
    accepted: Mapping[str, date],
) -> str:
    """Say one reading in one line: its verdict first, then the rest.

    A card carries its band, as it does on ``/monitor``; a market reading
    does not, since that line is read for its word.
    """
    if reading.verdict is None:
        return sentence(
            "glance.unmeasured",
            context=Context.CARD,
            what=reading.name,
            why=reading.why or "it could not be read",
        )
    verdict = " ".join(
        part
        for part in (say(reading.verdict), accepted_words(reading, accepted))
        if part
    )
    prior = glance.priors.get(reading.key)
    if reading in glance.cards:
        if prior is None:
            return sentence(
                "glance.line",
                context=Context.CARD,
                verdict=verdict,
                what=_what(reading),
                band=reading.band,
            )
        return sentence(
            "glance.line_was",
            context=Context.CARD,
            verdict=verdict,
            what=_what(reading),
            prior=prior,
            band=reading.band,
        )
    if prior is None:
        return sentence(
            "glance.market",
            context=Context.CARD,
            verdict=verdict,
            what=_what(reading),
        )
    return sentence(
        "glance.market_was",
        context=Context.CARD,
        verdict=verdict,
        what=_what(reading),
        prior=prior,
    )


def _footnote(glance: Glance) -> str | None:
    """Say, once, which readings have no value from last week."""
    if glance.first_run:
        return sentence("glance.first_run", context=Context.CARD)
    missing = glance.without_prior()
    if not missing:
        return None
    return sentence(
        "glance.no_prior",
        context=Context.CARD,
        names=", ".join(reading.name.lower() for reading in missing),
    )


def _parts(
    glance: Glance,
    accepted: Mapping[str, date],
) -> tuple[list[str], list[str], str | None]:
    """Return the Tier-1 lines, the Tier-2 lines and the footnote."""
    return (
        [_line(reading, glance, accepted) for reading in glance.cards],
        [_line(reading, glance, accepted) for reading in glance.market],
        _footnote(glance),
    )


def glance_markdown(
    glance: Glance,
    *,
    accepted: Mapping[str, date],
    stale_note: str | None = None,
    overrides: Sequence[str] = (),
) -> list[str]:
    """Render zone 2 as markdown: the answer, the readings, the footnote.

    Args:
        glance: The zone's readings.
        accepted: ``(metric, accepted on)`` from the queue, said beside a FAIL.
        stale_note: What the figures rest on when prices are old, said once
            over them.
        overrides: Each active override's sentence: a pinned input colours
            every reading, so it is said beside them, never alarmed.

    Returns:
        The zone's lines.

    """
    cards, market, footnote = _parts(glance, accepted)
    lines = ["## " + GLANCE_QUESTION, "", glance.answer, ""]
    if stale_note is not None:
        lines += [f"> ⚠ {stale_note}", ""]
    lines += [f"- {line}" for line in cards]
    lines += [""] + [f"- {line}" for line in market] + [""]
    said = [*glance.caveats, *overrides]
    lines += said
    lines += [""] if said else []
    if footnote is not None:
        lines += [footnote, ""]
    return lines


def glance_html(
    glance: Glance,
    *,
    accepted: Mapping[str, date],
    stale_note: str | None = None,
    overrides: Sequence[str] = (),
) -> str:
    """Render zone 2 as HTML, the same lines as :func:`glance_markdown`."""
    cards, market, footnote = _parts(glance, accepted)
    parts = [
        f"<h2>{escape(GLANCE_QUESTION)}</h2>",
        f"<p>{escape(glance.answer)}</p>",
    ]
    if stale_note is not None:
        parts.append(f"<p><strong>{escape(stale_note)}</strong></p>")
    for lines in (cards, market):
        rows = "\n".join(f"<li>{escape(line)}</li>" for line in lines)
        parts.append(f'<ul class="glance">\n{rows}\n</ul>')
    parts += [
        f"<p>{escape(said)}</p>" for said in (*glance.caveats, *overrides)
    ]
    if footnote is not None:
        parts.append(f'<p class="note">{escape(footnote)}</p>')
    return "\n".join(parts)


def _unavailable(reason: str) -> str:
    """Say zone 2 could not be built, in the registered words."""
    return sentence("glance.unavailable", context=Context.CARD, reason=reason)


def glance_unavailable_markdown(reason: str) -> list[str]:
    """Say zone 2 could not be built: static text, which cannot raise."""
    return [f"## {GLANCE_QUESTION}", "", f"> ⚠ {_unavailable(reason)}", ""]


def glance_unavailable_html(reason: str) -> str:
    """Say zone 2 could not be built, as HTML: static, cannot raise."""
    return (
        f"<h2>{escape(GLANCE_QUESTION)}</h2>\n"
        f'<div class="caveat">&#9888;&#160;<strong>'
        f"{escape(_unavailable(reason))}</strong></div>"
    )
