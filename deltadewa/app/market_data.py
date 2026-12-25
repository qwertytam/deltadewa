"""The Market data view: what the book is priced on, lot by lot (A4).

It replaces the Pricing inputs, Pricing input provenance and Liquidity check
panels. For every held lot it shows the IV that prices it, where that came
from, and the quote it was solved from with its liquidity: bid and ask,
spread, open interest, volume and what is wrong with the quote, in words.
Below, the book's three inputs (spot, rate, dividend yield), every active
override and anything priced from a fill or a last good quote.

``/design`` adds the controls (the emergency override and the dividend
confirm); ``/monitor`` shows this view read-only. Pure: it takes an
already-built resolution and ledger and fetches nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import html

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.liquidity import (
    grade_open_interest,
    grade_spread,
    held_share_of_oi_pct,
    quoted_liquidity,
)
from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    aged_origin,
    describe_flags,
    origin_at,
)
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    PER_YEAR,
    format_count,
    format_date,
    format_index,
    format_number,
    format_pct,
    format_price,
    format_sessions,
)
from deltadewa.marketdata.chain import MatchFlag
from deltadewa.marketdata.releases import (
    chain_sessions_behind,
    rate_sessions_behind,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from dash.development.base_component import Component

    from deltadewa.analysis.chain_quotes import ChainReading
    from deltadewa.analysis.liquidity import QuotedLiquidity
    from deltadewa.analysis.pricing_resolution import (
        FeedAlarm,
        ResolvedInputs,
        ResolvedValue,
    )
    from deltadewa.analysis.provenance import OverrideNote, ProvenanceLedger
    from deltadewa.ips_config import IpsConfig, IpsLiquidity
    from deltadewa.portfolio.book_record import BookRecord, LegRecord

_DASH: Final = "—"
#: The ledger's key for a spot override.
_SPOT_KEY: Final = "book.spot"

#: What the feed cannot measure, said beside the table that grades the rest.
_UNMEASURED_LIQUIDITY: Final = (
    "Quotes are each contract's close. Depth behind the quote and a spread "
    f"that widens in a stress are {NOT_MEASURED} by this feed."
)

#: The CSS class for where a value came from.
ORIGIN_CLASS: Final[dict[InputOrigin, str]] = {
    InputOrigin.FETCHED: "origin--fetched",
    InputOrigin.LAST_GOOD: "origin--last-good",
    InputOrigin.FILL: "origin--fill",
    InputOrigin.OVERRIDE: "origin--override",
    InputOrigin.EXPIRED: "origin--expired",
    InputOrigin.UNMEASURED: "origin--unmeasured",
}

#: The Market data section's question, on both pages.
PRICED_ON_QUESTION: Final = "What is the book priced on?"


def heading_sentence(ledger: ProvenanceLedger) -> str:
    """Answer "what is the book priced on?" in one line."""
    return f"{PRICED_ON_QUESTION} {heading_answer(ledger)}"


def heading_answer(ledger: ProvenanceLedger) -> str:
    """Answer it alone, for a heading that already asks the question."""
    if not ledger.priced:
        return (
            "Nothing yet: there is no spot or no rate from the feed or its "
            "history."
        )
    said = ledger.freshness_sentence
    if ledger.alarm is None and ledger.feed_down_after_sessions is not None:
        limit = format_count(ledger.feed_down_after_sessions, "session")
        said += f" Prices count as old after {limit}."
    if ledger.overrides:
        return f"{said} An override of yours is active."
    return said


def origin_words(value: ResolvedValue, *, now: datetime) -> str:
    """Return where one value came from, aged at *now*."""
    behind = (
        None
        if value.session is None
        else chain_sessions_behind(value.session, now=now)
    )
    match value.origin:
        case InputOrigin.FETCHED if not behind:
            fetched = say(InputOrigin.FETCHED)
            return f"{fetched}, {format_date(value.session)} close"
        case InputOrigin.FETCHED | InputOrigin.LAST_GOOD:
            close = format_date(value.session)
            return (
                f"{say(InputOrigin.LAST_GOOD)}, {close} close "
                f"({format_sessions(behind or 0, old=True)})"
            )
        case InputOrigin.FILL:
            fill = say(InputOrigin.FILL)
            return f"{fill}, {format_date(value.session)}"
        case InputOrigin.OVERRIDE:
            return value.detail.capitalize()
        case InputOrigin.EXPIRED:
            return f"{say(InputOrigin.EXPIRED)}: intrinsic value"
        case InputOrigin.UNMEASURED:
            return say(InputOrigin.UNMEASURED).capitalize()


def rate_words(value: ResolvedValue, *, now: datetime) -> str:
    """Return where the rate came from, aged on the bond-market calendar."""
    if value.session is None:
        return say(InputOrigin.FETCHED)
    behind = rate_sessions_behind(value.session, now=now)
    seen = format_date(value.session)
    if not behind:
        return f"{say(InputOrigin.FETCHED)}, observed {seen}"
    return (
        f"{say(InputOrigin.LAST_GOOD)}, observed {seen} "
        f"({format_sessions(behind, old=True)})"
    )


def _rate_class(rate: ResolvedValue | None, *, now: datetime) -> str:
    """Return the rate cell's class, aged on the bond-market calendar."""
    if rate is None:
        return "origin"
    behind = (
        None
        if rate.session is None
        else rate_sessions_behind(rate.session, now=now)
    )
    return f"origin {ORIGIN_CLASS[aged_origin(rate.origin, behind)]}"


def _origin_cell(
    value: ResolvedValue | None,
    *,
    now: datetime,
    override: OverrideNote | None = None,
) -> html.Td:
    """Say where *value* came from; an override says its age and the feed's."""
    if value is None:
        return html.Td(_DASH)
    text = (
        override.row_words()
        if override is not None and value.origin is InputOrigin.OVERRIDE
        else origin_words(value, now=now)
    )
    shown = origin_at(value, now=now)
    return html.Td(text, className=f"origin {ORIGIN_CLASS[shown]}")


def _iv_text(value: ResolvedValue | None) -> str:
    if value is None or value.value is None:
        return _DASH
    if value.origin is InputOrigin.EXPIRED:
        return _DASH
    return format_pct(value.value * 100, of=None, places=2)


def _graded(text: str, grade: str) -> str:
    return f"{text} ({grade})" if grade else text


def _spread_text(
    quote: QuotedLiquidity | None,
    policy: IpsLiquidity | None,
) -> str:
    if quote is None or quote.spread_pct is None:
        return _DASH
    return _graded(
        format_pct(quote.spread_pct, of="the mid"),
        say(grade_spread(quote, policy)),
    )


def _open_interest_text(
    quote: QuotedLiquidity | None,
    policy: IpsLiquidity | None,
    quantity: int,
) -> str:
    if quote is None or quote.open_interest is None:
        return _DASH
    text = _graded(
        format_number(quote.open_interest),
        say(grade_open_interest(quote, policy)),
    )
    share = held_share_of_oi_pct(quantity, quote)
    if share is None:
        return text
    return f"{text}; you hold {format_pct(share, of='it')}"


def lot_name(leg: LegRecord) -> str:
    """Name a lot as the Positions table does, with its structure tag."""
    name = leg.label()
    if leg.structure_id is not None:
        name = f"{name} [{leg.structure_id}]"
    return name


def _flags_at(
    reading: ChainReading,
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> frozenset[MatchFlag]:
    """Return a reading's flags as they stand at *now*, not at the start.

    The resolver sets ``STALE_QUOTE`` once, when the app reads the feed. A
    quote that crosses the limit afterwards is counted in the header,
    ``/health`` and the digest at render time, so the row says it too, from
    the same age against the same limit (#657).
    """
    limit = resolution.feed_down_after_sessions
    if limit is None:
        return reading.flags
    if chain_sessions_behind(reading.session_date, now=now) <= limit:
        return reading.flags
    return reading.flags | {MatchFlag.STALE_QUOTE}


def _lot_row(
    leg: LegRecord,
    resolution: ResolvedInputs,
    policy: IpsLiquidity | None,
    override: OverrideNote | None,
    *,
    now: datetime,
    alarm: FeedAlarm | None = None,
) -> html.Tr:
    value = resolution.legs.get(leg.position_id)
    reading = resolution.readings.get(leg.position_id)
    quote = quoted_liquidity(reading)
    flags = (
        ""
        if reading is None
        else describe_flags(
            _flags_at(reading, resolution, now=now),
            sessions_old=chain_sessions_behind(reading.session_date, now=now),
            limit=resolution.feed_down_after_sessions,
            whole_feed_sessions=(
                alarm.sessions
                if alarm is not None and reading.session_date == alarm.session
                else None
            ),
        )
    )
    if value is not None and value.origin is InputOrigin.UNMEASURED:
        flags = value.detail
    bid_ask = (
        _DASH
        if quote is None
        else (
            f"{format_price(quote.bid)} / {format_price(quote.ask)} "
            f"({format_price(quote.mid)})"
        )
    )
    return html.Tr(
        [
            html.Td(lot_name(leg)),
            html.Td(_iv_text(value)),
            _origin_cell(value, now=now, override=override),
            html.Td(bid_ask),
            html.Td(_spread_text(quote, policy)),
            html.Td(_open_interest_text(quote, policy, leg.quantity)),
            html.Td(
                _DASH
                if quote is None or quote.volume is None
                else format_number(quote.volume),
            ),
            html.Td(flags or _DASH),
        ],
    )


_LOT_HEADER: Final = (
    "Leg",
    "IV",
    "Where it came from",
    "Bid / ask (mid), a share",
    "Spread, of mid",
    "Open interest",
    "Volume",
    "Flags",
)


def _table(
    header: Sequence[str],
    rows: Sequence[html.Tr],
) -> html.Table:
    return html.Table(
        [
            html.Thead(html.Tr([html.Th(name) for name in header])),
            html.Tbody(list(rows)),
        ],
        className="market-data-table",
    )


def _book_rows(
    resolution: ResolvedInputs,
    ledger: ProvenanceLedger,
    *,
    now: datetime,
) -> list[html.Tr]:
    """Build the spot, rate and dividend rows."""
    spot = resolution.spot
    rate = resolution.risk_free_rate
    rows = [
        html.Tr(
            [
                html.Td("Spot"),
                html.Td(
                    _DASH
                    if spot is None or spot.value is None
                    else format_index(spot.value, places=2),
                ),
                _origin_cell(
                    spot,
                    now=now,
                    override=_overrides_by_key(ledger).get(_SPOT_KEY),
                ),
                html.Td(
                    "no chain cached or recorded"
                    if spot is None
                    else spot.detail,
                ),
            ],
        ),
        html.Tr(
            [
                html.Td("Risk-free rate"),
                html.Td(
                    _DASH
                    if rate is None or rate.value is None
                    else (
                        f"{format_pct(rate.value * 100, of=None, places=2)} "
                        f"{PER_YEAR}, continuous"
                    ),
                ),
                html.Td(
                    _DASH if rate is None else rate_words(rate, now=now),
                    className=_rate_class(rate, now=now),
                ),
                html.Td(
                    "no rate cached or recorded"
                    if rate is None
                    else rate.detail,
                ),
            ],
        ),
    ]
    dividend = ledger.dividend
    if dividend is not None:
        rows.append(
            html.Tr(
                [
                    html.Td("Dividend yield"),
                    html.Td(
                        f"{format_pct(dividend.value * 100, of=None, places=2)}"
                        f" {PER_YEAR}",
                    ),
                    html.Td(
                        "Your value (typed by you: the one input the feed "
                        "does not supply, not an override)",
                        className="origin origin--due"
                        if dividend.due
                        else "origin",
                    ),
                    html.Td(
                        f"{dividend.detail}. Never fetched: put-call parity "
                        "cannot separate it from funding and timing.",
                    ),
                ],
            ),
        )
    return rows


def _overrides_by_key(ledger: ProvenanceLedger) -> dict[str, OverrideNote]:
    return {note.key: note for note in ledger.overrides}


def _lot_key(position_id: str) -> str:
    return f"leg.{position_id}.iv"


def _rows_showing_an_override(resolution: ResolvedInputs) -> set[str]:
    """Return the override keys a table row already says."""
    shown: set[str] = set()
    spot = resolution.spot
    if spot is not None and spot.origin is InputOrigin.OVERRIDE:
        shown.add(_SPOT_KEY)
    shown.update(
        _lot_key(position_id)
        for position_id, value in resolution.legs.items()
        if value.origin is InputOrigin.OVERRIDE
    )
    return shown


def _unshown_overrides(
    resolution: ResolvedInputs,
    ledger: ProvenanceLedger,
) -> list[Component]:
    """List each override no row says, so none can be hidden.

    A pin on an input that is not priced (an unpriced book) has no row
    showing it.
    """
    shown = _rows_showing_an_override(resolution)
    return [
        html.P(note.sentence(), className="market-data-override")
        for note in ledger.overrides
        if note.key not in shown
    ]


def build_market_data(
    record: BookRecord,
    resolution: ResolvedInputs,
    ledger: ProvenanceLedger,
    ips_config: IpsConfig,
    *,
    now: datetime,
    heading: bool = True,
) -> html.Div:
    """Build the read-only Market data view.

    Args:
        record: The saved book.
        resolution: What priced it.
        ledger: The provenance ledger for this request.
        ips_config: The policy (its ``liquidity`` grading).
        now: The instant ages are shown at (aware).
        heading: Whether the view starts with :func:`heading_sentence`.
            ``False`` where the caller already shows it, as ``/monitor``
            does in its collapsed summary.

    Returns:
        The view.

    """
    session = ledger.priced_session
    overrides = _overrides_by_key(ledger)
    children: list[Component] = []
    if heading:
        children.append(
            html.P(heading_sentence(ledger), className="market-data-heading"),
        )
    children.extend(
        html.P(line, className="env-verdict env-verdict--warn")
        for line in (*ledger.faults, *ledger.unmeasured)
    )
    if record.legs:
        children.append(
            _table(
                _LOT_HEADER,
                [
                    _lot_row(
                        leg,
                        resolution,
                        ips_config.liquidity,
                        overrides.get(_lot_key(leg.position_id)),
                        now=now,
                        alarm=ledger.alarm,
                    )
                    for leg in record.legs
                ],
            ),
        )
        children.append(
            html.P(
                _UNMEASURED_LIQUIDITY
                + (
                    ""
                    if session is None
                    else f" The priced session is {format_date(session)}."
                ),
                className="plain-language",
            ),
        )
    else:
        children.append(html.P("No legs in the book.", className="env-verdict"))
    children.append(
        _table(
            ("Input", "Priced on", "Where it came from", "Detail"),
            _book_rows(resolution, ledger, now=now),
        ),
    )
    children.extend(_unshown_overrides(resolution, ledger))
    children.extend(
        html.P(note, className="market-data-note") for note in ledger.notes
    )
    return html.Div(children, className="market-data")
