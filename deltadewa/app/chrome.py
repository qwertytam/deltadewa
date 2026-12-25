"""Shared chrome: cross-page nav and the freshness header.

Rendered once, above the page content, so it appears identically on every
page regardless of route — a reader who lands on either page sees the same
honest answer to "what is this priced on, and how old is it".

#323: :func:`build_page_nav` is the cross-page nav, added alongside the
freshness header rather than folded into it. ``app/factory.py`` mounts
them as siblings inside one ``.chrome-shell`` — nav is never wrapped in
:func:`~deltadewa.app.panel_guard.safe_chrome`, because it has no data
dependency to guard: it renders a fixed pair of links and cannot raise.
Wrapping it would only add a way for it to disappear along with a
provenance failure, stranding an operator on whatever page they were on
with no way to leave it — the same shape #381 exists to remove, one layer
up. The only fallible part is *which* link is "current", and that comes
from the router's own pathname via a separate callback
(``factory._render_nav``) — sharing ``_render_page``'s callback would let
a nav-side failure take routing down with it.

**One freshness header (A3).** The feed prices the book, so there is one
question: how old are the prices? The first line answers it, as a quiet
stamp while the feed is healthy and as the banner **PRICING FEED DOWN** when
the one feed alarm fires. Below it, only what else a reader must not miss:
a lot nothing prices, an active override, a fault, the market readings being
stale, and the dividend yield being due. Nothing else mounts, so a healthy
program shows two quiet lines and no banner, indefinitely.

Pure functions of an already-built ``ProvenanceLedger``; no market-data,
policy, or grading logic lives here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import TYPE_CHECKING, Final

from dash import dcc, html

from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.clock import describe_stamp
from deltadewa.formatters.values import format_date, plural_phrase
from deltadewa.ips_config import example_value_sentence

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date, datetime, tzinfo

    from dash.development.base_component import Component

    from deltadewa.analysis.provenance import ProvenanceLedger

#: The nav's own element id — imported by name (never written as a bare
#: literal a second time) wherever it needs to be Output/Input'd, the same
#: discipline #308 pinned for ``pages/design/``.
NAV_ID: Final[str] = "page-nav"


@dataclass(frozen=True, slots=True)
class NavItem:
    """One cross-page nav entry: the route and its label."""

    href: str
    label: str


def nav_items(
    items: Sequence[NavItem],
    *,
    current: str | None,
) -> list[Component]:
    """Build the nav's children: a link for every route but the current one.

    The current page renders as a plain, unlinked ``html.Span`` (not a
    ``dcc.Link`` styled to look inert) — the acceptance criterion is that
    the current page is never *rendered as a link to itself*, which a CSS
    treatment of an otherwise-real link would not actually satisfy.

    Args:
        items: The full set of routes to offer.
        current: The pathname to mark as current (e.g. from
            ``dcc.Location``'s ``pathname``), or ``None`` before the
            router's own callback has resolved it — every item then
            renders as a link, which is the correct degraded state (see
            the module docstring): fully navigable, just without a
            marker yet.

    Returns:
        One component per item, in the given order.

    """
    children: list[Component] = []
    for item in items:
        if item.href == current:
            children.append(
                html.Span(item.label, className="app-nav__current"),
            )
        else:
            children.append(
                dcc.Link(
                    item.label,
                    href=item.href,
                    className="app-nav__link",
                ),
            )
    return children


def build_page_nav(
    items: Sequence[NavItem],
    *,
    current: str | None,
) -> html.Nav:
    """Build the cross-page nav bar.

    Args:
        items: The routes to link between (``/monitor``, ``/design``).
        current: The active route's pathname, or ``None`` before the
            router callback has resolved it.

    Returns:
        An ``html.Nav`` (id :data:`NAV_ID`, class ``app-nav``) — the
        ``id`` is what ``factory._render_nav`` re-renders on every
        ``dcc.Location`` pathname change.

    """
    return html.Nav(
        nav_items(items, current=current),
        id=NAV_ID,
        className="app-nav",
    )


def priced_notice(read_at: datetime, zone: tzinfo) -> str:
    """Say when the prices were read, and that a reload does not re-read them.

    The app reads the feed **once, at start** (9b, D1-B): a page reload
    re-renders the same readings, and only a restart (the nightly one, after
    the refresh) reads new ones. A viewer who reloads expecting fresh prices
    must be told they will not get them, on every page that shows a price.
    """
    read = describe_stamp(read_at, zone)
    return (
        f"Prices read at {read}. The app reads new prices "
        "only when it restarts (nightly, after the refresh); refreshing this "
        "page does not update them."
    )


def newer_close_notice(session: date) -> str:
    """Say a newer close is cached that only a restart would price."""
    return (
        f"A newer close ({format_date(session)}) is cached; it prices after "
        "the app "
        "restarts."
    )


def _observation_day(stamp: datetime, zone: tzinfo) -> date:
    """Return the day a reading is the close of (#669).

    A series' stamp is its observation day at midnight, in whatever zone the
    feed wrote it: that midnight names the day, and showing it as "00:00"
    beside a price's "close" made two readings of one kind. A stamp with a
    time of day is a real instant, read in the program's zone.
    """
    if stamp.tzinfo is None or stamp.time() == time.min:
        return stamp.date()
    return stamp.astimezone(zone).date()


def _market_stamp(ledger: ProvenanceLedger, zone: tzinfo) -> str | None:
    """Return the market readings' quiet as-of line, while they are current."""
    if ledger.market_readings_note is not None:
        return None
    if ledger.market_data_as_of is None:
        return "Market readings: no as-of date."
    # A fetched series gives a date, shown as that date (#506); a real
    # instant is shown in the program's timezone with the zone named
    # rather than assumed (#182). The header says where the readings are
    # from and how old, not a grade: the quality word is /health's.
    line = (
        "Market readings from the "
        f"{format_date(_observation_day(ledger.market_data_as_of, zone))} "
        "close"
    )
    # #368: as_of is the *oldest* series' observation date. Naming when the
    # pipeline last ran, and which series lags, tells a normal lag apart
    # from "the pipeline stopped".
    if (
        ledger.market_data_fetched_at is not None
        and ledger.oldest_series is not None
    ):
        refreshed = describe_stamp(ledger.market_data_fetched_at, zone)
        return (
            f"{line} (refreshed {refreshed} · oldest series: "
            f"{ledger.oldest_series})."
        )
    return f"{line}."


def _warning(text: str, modifier: str) -> html.Div:
    return html.Div(text, className=f"chrome-notice chrome-notice--{modifier}")


def build_no_policy_chrome() -> html.Div:
    """Build the header when no IPS policy loaded: nothing can be priced."""
    return html.Div(
        html.Div(
            "No IPS policy is loaded, so nothing is priced.",
            className="chrome-banner chrome-banner--unavailable",
        ),
        className="chrome",
    )


def build_chrome(
    ledger: ProvenanceLedger,
    zone: tzinfo,
    *,
    newer_session: date | None = None,
    example_value_lines: int = 0,
) -> html.Div:
    """Build the shared header: one freshness line, then what must not hide.

    Args:
        ledger: The provenance ledger for this request — see
            ``analysis.provenance.build_provenance_ledger``.
        zone: The program's timezone (``ips.program.timezone``), which every
            instant in the header is shown in.
        newer_session: A cached close newer than the priced one, or ``None``.
        example_value_lines: How many lines of the loaded ``ips.yaml`` still
            carry the template's ``EXAMPLE VALUE`` marker (#459); ``0`` adds
            nothing.

    Returns:
        The chrome ``html.Div``, meant to be placed above page content.

    """
    children: list[Component] = []
    if ledger.alarm is None:
        children.append(
            html.Div(ledger.freshness_sentence, className="chrome-stamp"),
        )
    else:
        modifier = "unavailable" if not ledger.priced else "stale"
        children.append(
            html.Div(
                ledger.freshness_sentence,
                className=f"chrome-banner chrome-banner--{modifier}",
            ),
        )
    if ledger.priced and ledger.priced_at is not None:
        children.append(
            html.Div(
                priced_notice(ledger.priced_at, zone),
                className="chrome-priced",
            ),
        )
    if newer_session is not None:
        children.append(
            html.Div(
                newer_close_notice(newer_session),
                className="chrome-priced",
            ),
        )
    if ledger.unmeasured:
        count = len(ledger.unmeasured)
        counted = (
            f"{lots_not_priced(count)}: every total leaves "
            f"{plural_phrase(count, 'it', 'them')} out"
        )
        children.append(
            _warning(
                f"{counted}. See Market data.",
                "unmeasured",
            ),
        )
    if ledger.old_quotes is not None:
        children.append(_warning(ledger.old_quotes.sentence, "old-quote"))
    if example_value_lines:
        children.append(
            _warning(example_value_sentence(example_value_lines), "example"),
        )
    children.extend(
        _warning(note.sentence(), "override") for note in ledger.overrides
    )
    children.extend(_warning(fault, "fault") for fault in ledger.faults)
    if ledger.market_readings_note is not None:
        children.append(_warning(ledger.market_readings_note, "market"))
    else:
        stamp = _market_stamp(ledger, zone)
        if stamp is not None:
            children.append(html.Div(stamp, className="chrome-priced"))
    if ledger.dividend is not None and ledger.dividend.due:
        children.append(
            _warning(
                f"Dividend yield {ledger.dividend.detail}: confirm it in "
                "the Quarterly review on /design.",
                "dividend",
            ),
        )
    return html.Div(children, className="chrome")
