"""The `/design` page: editor (BOOK), planners (PLANNING), stress (EXPLORATION).

BOOK: add/remove positions, the underlying quantity, and guarded
import/export. PLANNING: the read-only planners — sizing, strike ladder,
roll, monetization — each a thin wrapper over its `analysis/` function,
pricing the same IPS crash basis `/monitor`'s gauge uses, alongside the
panels that read a different basis and chip themselves accordingly
(market environment, hedge triggers, delta drift, convexity cliff).
EXPLORATION: the three notebook stress surfaces — spot/vol heatmap,
time/price heatmap, Monte Carlo distribution — priced on a *different*
basis (proportional vol, a generic GBM move) than PLANNING's crash-skew;
the zone header, a boundary sentence, and a basis chip on every panel say
so, so the two zones' numbers disagreeing on the same cell reads as two
questions, not a bug. Gates at the page level: without ``ips_config``
there is no source for the exercise-style default and no policy to plan
against, so the whole page becomes a single "no IPS policy loaded" state,
the same discipline ``monitor.py`` uses.

BOOK's own mutators, and the guarded-mutation convention they share
(:func:`~deltadewa.app.pages.design.book._guarded_mutation`, module-level
``_..._logic`` functions directly callable from tests), now live in
:mod:`~deltadewa.app.pages.design.book` — see that module's docstring.
PLANNING's and EXPLORATION's own reads have no mutator to guard, so they
route through :func:`_safe_render` instead — the same no-leaked-traceback
discipline, applied to an engine ``ValueError`` (a structurally missing
input, e.g. no underlying position or an out-of-range dial) rather than
a failed mutation. Every panel here watches ``book.BOOK_VERSION_STORE`` —
the single ``dcc.Store`` a successful BOOK edit bumps — for "the book
changed, re-read it."
"""

from __future__ import annotations

import logging
from functools import cache
from typing import TYPE_CHECKING, Any, Final

from dash import Input, Output, dcc, html

from deltadewa import __version__
from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.queue_items import Level, QueueUnavailable
from deltadewa.app.basis_chip import basis_chip, price_age_chip
from deltadewa.app.compliance import verdict_stale_mark
from deltadewa.app.ips_notice import build_no_ips_layout
from deltadewa.app.legend import word_key_block
from deltadewa.app.panel_guard import safe_value
from deltadewa.app.panel_head import question_line
from deltadewa.app.queue_block import (
    QUEUE_BODY_ID,
    QUEUE_SECTION,
    build_queue,
    queue_block,
    queue_body,
)
from deltadewa.app.section_nav import (
    TOP_ANCHOR_ID,
    SectionGroup,
    back_to_top_link,
    build_section_nav,
)
from deltadewa.app.shape_notice import shape_notice_text
from deltadewa.app.unpriced import build_unpriced_layout
from deltadewa.clock import program_now
from deltadewa.formatters.values import format_count

from . import book, grouping, review_form, trades
from .exploration import (
    monte_carlo,
    spot_vol,
    time_price,
    vega_term,
    volatility_profile,
)
from .planning import (
    book_changes,
    convexity_cliff,
    delta_drift,
    hedge_triggers,
    ladder,
    ladder_composer,
    market_data,
    monetization,
    position_aging,
    roll_plan,
    roll_status,
    skew_beta,
)
from .planning import compliance as compliance_panel
from .planning import market_env as market_env_panel

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.state import ProgramState

_logger = logging.getLogger(__name__)

# Every PLANNING panel prices this basis — size_hedge, build_candidate_grid,
# and evaluate_roll_status each build CrashShock.from_ips(...) internally,
# the same construction /monitor's build_scenario uses at the IPS crash
# point. One literal, so the zone header and every panel's chip say the
# same thing.
_BASIS_CRASH_SKEW = "basis: crash-skew (IPS anchor)"
# The market-environment panel's own _BASIS_LIVE_MARKET_DATA now lives in
# planning/market_env.py, its only reader.
# Nor does the trigger panel: it reads the book's Greeks at today's market,
# with no crash shock applied at all.
_BASIS_BOOK_GREEKS = "basis: book Greeks at today's market"
# The delta drift panel's own _BASIS_MINUS_5PCT, the convexity cliff
# panel's own _BASIS_MATURITY_CALENDAR, and the volatility profile
# panel's own _BASIS_BOOK_VOLATILITY now live in planning/delta_drift.py,
# planning/convexity_cliff.py, and exploration/volatility_profile.py —
# each is that panel's only reader. The EXPLORATION dial defaults and
# _METRIC_OPTIONS/_EXPLORATION_EMPTY_BOOK_MSG now live with the panels
# that use them (spot_vol.py, time_price.py, monte_carlo.py) or in
# dials.py, for the two of those needed by more than one panel module.

# Every EXPLORATION panel prices this basis instead — a generic vol move,
# not the policy crash. proportional_vol is always passed explicitly to
# the cache (M2.1 finding (c): VolMapping is required, never defaulted).
_BASIS_PROPORTIONAL = "basis: proportional vol (GBM, risk-neutral drift)"

# #357: the zone headings' own anchor ids — book.ZONE_ANCHOR is the third,
# owned by book.py since it renders that H2.
_PLANNING_ZONE_ANCHOR: Final = "zone-planning"
_EXPLORATION_ZONE_ANCHOR: Final = "zone-exploration"

# #357: the page's TOC is derived from the same per-panel SECTION constants
# each layout() call below uses for its own heading — one source, so a
# panel added to a zone without adding it here fails
# test_design_sections.py's document-order check rather than silently
# drifting from the rendered page.
_PLANNING_SECTIONS: Final = (
    compliance_panel.SECTION,
    market_env_panel.SECTION,
    ladder.SECTION,
    ladder_composer.SECTION,
    roll_plan.SECTION,
    roll_status.SECTION,
    market_data.SECTION,
    book_changes.SECTION,
    position_aging.SECTION,
    hedge_triggers.SECTION,
    delta_drift.SECTION,
    skew_beta.SECTION,
    convexity_cliff.SECTION,
    monetization.SECTION,
)
_EXPLORATION_SECTIONS: Final = (
    volatility_profile.SECTION,
    spot_vol.SECTION,
    time_price.SECTION,
    monte_carlo.SECTION,
    vega_term.SECTION,
)

# #554: every section is in one of these two tuples, and a test says so. The
# first are worked out on the book's prices with nothing of their own to say
# how old those are, so their headings carry the age when it is old.
_HEADING_SAYS_PRICE_AGE: Final = (
    ladder.SECTION,
    ladder_composer.SECTION,
    roll_plan.SECTION,
    roll_status.SECTION,
    position_aging.SECTION,
    hedge_triggers.SECTION,
    delta_drift.SECTION,
    skew_beta.SECTION,
    volatility_profile.SECTION,
    spot_vol.SECTION,
    time_price.SECTION,
    monte_carlo.SECTION,
    vega_term.SECTION,
)
# These say it in their answer or their table, or read no price at all (the
# position history; the cliff's expiry dates).
_NEEDS_NO_PRICE_AGE_HEADING: Final = (
    compliance_panel.SECTION,
    market_env_panel.SECTION,
    monetization.SECTION,
    market_data.SECTION,
    book_changes.SECTION,
    convexity_cliff.SECTION,
)
_PRICE_AGE_ANCHORS: Final = frozenset(
    spec.anchor_id for spec in _HEADING_SAYS_PRICE_AGE
)


def _head_price_age(node: object, mark: str) -> None:
    """Add *mark* to the heading of every section read on old prices.

    The headings are built with the page, outside the parts a panel's own
    callback redraws, so a redraw keeps them.
    """
    if isinstance(node, list | tuple):
        for child in node:
            _head_price_age(child, mark)
    elif isinstance(node, html.H3):
        if getattr(node, "id", None) in _PRICE_AGE_ANCHORS:
            node.children = [*node.children, price_age_chip(mark)]
    elif (children := getattr(node, "children", None)) is not None:
        _head_price_age(children, mark)


def _no_ips_layout(state: ProgramState) -> html.Div:
    """Build the single "no IPS policy loaded" state for the /design page."""
    return build_no_ips_layout(
        state,
        title="Design",
        lead=(
            "No IPS policy is loaded, so there is no policy to plan "
            "against — sizing targets, ladder bands, and roll thresholds "
            "are all policy-derived, and the position editor's "
            "exercise-style default has no source either."
        ),
        page_class="page-design",
    )


def _unpriced_layout(app: ProgramDashApp, ips_config: IpsConfig) -> html.Div:
    """Build the page with nothing priced: what to do, and Market data."""
    return build_unpriced_layout(
        app.program_state,
        title="Design",
        page_class="page-design",
        queue=queue_block(app, ips_config),
        body=[
            review_form.layout(
                app=app,
                queue=lambda: build_queue(app, ips_config),
            ),
            market_data.layout(app=app, ips_config=ips_config),
            html.Div(id=book.MUTATION_STATUS),
            dcc.Store(id=book.BOOK_VERSION_STORE, data=0),
            _page_footer(),
        ],
    )


# 9c.5: the three zones are closed by default. A zone holding the target of a
# queue item that asks something renders open, decided here from the queue.
_BOOK_ANSWER: Final = "zone-book-answer"
_PLANNING_ANSWER: Final = "zone-planning-answer"
_BOOK_ANCHORS: Final = frozenset(
    spec.anchor_id
    for spec in (
        *book.SECTIONS_BEFORE_TRADES,
        *trades.SECTIONS,
        *book.SECTIONS_AFTER_TRADES,
    )
)
_PLANNING_ANCHORS: Final = frozenset(s.anchor_id for s in _PLANNING_SECTIONS)
_BOOK_QUESTION: Final = "Is there a trade to record?"
_PLANNING_QUESTION: Final = "Is there something to look at here?"
_EXPLORATION_QUESTION: Final = "What if the market moves?"


def _pointing_at(outcome: QueueOutcome, anchors: frozenset[str]) -> int:
    """Count the queue items that ask something and link into *anchors*."""
    return sum(
        item.where in anchors
        for item in outcome.items
        if item.level is not Level.NOTHING
    )


def _zone_state(
    queue: Callable[[], QueueOutcome],
    anchors: frozenset[str],
) -> tuple[bool, str]:
    """Return whether a zone starts open, and its one-line answer.

    Guarded: with no queue to read the zone stays closed and says so.
    """

    def _read() -> tuple[bool, str]:
        outcome = queue()
        if isinstance(outcome, QueueUnavailable):
            return (
                False,
                "Could not be read: the action queue could not be built.",
            )
        count = _pointing_at(outcome, anchors)
        if not count:
            return False, "Nothing above points here."
        items = format_count(
            count,
            "item above points",
            plural="items above point",
        )
        return True, f"{items} here."

    value, _notice = safe_value(
        _read,
        (False, "Could not be read: see the server log."),
        failed="A zone's answer could not be read.",
    )
    return value


def _zone(
    heading: list[Any],
    anchor_id: str,
    line: Component,
    body: Component,
    *,
    opened: bool,
) -> html.Details:
    """Build one zone: its heading and answer are the disclosure's summary."""
    return html.Details(
        [
            html.Summary([html.H2(heading, id=anchor_id), line]),
            body,
        ],
        className="collapsible zone",
        open=opened,
    )


def _shape_notice_children(
    portfolio: OptionPortfolio,
) -> str | Component | None:
    """Return the book-shape notice, or a notice that it failed (#489).

    The text itself, not a wrapper: the stylesheet hides the box when it is
    empty.
    """
    notice, failure = safe_value(
        lambda: shape_notice_text(portfolio),
        None,
        failed="The book-shape check failed — see the server log.",
    )
    return failure if failure is not None else notice


def render(app: ProgramDashApp) -> html.Div:
    """Build the /design page: the BOOK zone and the PLANNING zone.

    BOOK is the editor (add/remove, import/export); PLANNING is the
    read-only planners (sizing, strike ladder, roll, monetization) priced on
    the same IPS crash basis ``/monitor``'s gauge uses, plus the panels
    carrying their own basis chip. Built
    fresh per request from ``app.program_state``/``app.ips_config`` — no
    module-level singleton, so this page's content actually differs from
    ``/monitor``'s (``test_pages.py``'s distinctness assertion).
    """
    if app.ips_config is None:
        return _no_ips_layout(app.program_state)

    ips_config = app.ips_config
    if not app.program_state.priced:
        return _unpriced_layout(app, ips_config)
    portfolio = app.program_state.portfolio
    default_style = ips_config.pricing.exercise_style.value

    # One assessment shared by the market-environment and monetization
    # panels: a second fetch could return a different reading, and the panels
    # would then disagree on one page. Each panel asks for it inside its own
    # guard (#489), so a raise degrades those two and nothing else. ``cache``
    # keeps the first reading that succeeds.
    @cache
    def market_env() -> MarketEnvironment:
        return assess_market_environment(
            app.market_data,
            ips_config.market_environment,
        )

    # Read once: the block draws it and the zones open by it.
    @cache
    def queue() -> QueueOutcome:
        return build_queue(app, ips_config, market_env=market_env)

    # What old prices put beside an answer read on them.
    stale_mark, unread = safe_value(
        lambda: verdict_stale_mark(
            app.program_state.resolution,
            now=program_now(ips_config.program.timezone),
        ),
        None,
        failed="The age of the prices could not be read.",
    )

    book_open, book_answer = _zone_state(queue, _BOOK_ANCHORS)
    planning_open, planning_answer = _zone_state(queue, _PLANNING_ANCHORS)

    book_zone = _zone(
        ["Book"],
        book.ZONE_ANCHOR,
        html.Div(
            question_line(_BOOK_QUESTION, book_answer),
            id=_BOOK_ANSWER,
        ),
        book.layout(
            app=app,
            portfolio=portfolio,
            default_style=default_style,
            grouping_form=grouping.layout(),
            trade_forms=trades.layout(),
        ),
        opened=book_open,
    )

    planning_body = html.Div(
        [
            html.P(
                "Every panel below that prices the book prices the IPS "
                "crash — the same basis /monitor's gauge uses. Those agree "
                "with /monitor to the cent. Any panel on a different basis — "
                "reading the live feed, the book's Greeks unshocked, another "
                "shock, or just the position calendar — carries its own "
                "chip.",
                className="plain-language",
            ),
            compliance_panel.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                resolution=app.program_state.resolution,
                queue=queue,
            ),
            market_env_panel.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                market_env=market_env,
                stale_mark=stale_mark,
            ),
            ladder.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_crash_skew=_BASIS_CRASH_SKEW,
            ),
            ladder_composer.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_crash_skew=_BASIS_CRASH_SKEW,
            ),
            roll_plan.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_crash_skew=_BASIS_CRASH_SKEW,
                queue=queue,
            ),
            roll_status.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_crash_skew=_BASIS_CRASH_SKEW,
                queue=queue,
            ),
            market_data.layout(app=app, ips_config=ips_config),
            book_changes.layout(app=app),
            position_aging.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_book_greeks=_BASIS_BOOK_GREEKS,
            ),
            hedge_triggers.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_book_greeks=_BASIS_BOOK_GREEKS,
                queue=queue,
            ),
            delta_drift.layout(portfolio=portfolio),
            skew_beta.layout(portfolio=portfolio, ips_config=ips_config),
            convexity_cliff.layout(
                portfolio=portfolio,
                ips_config=ips_config,
            ),
            monetization.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                market_env=market_env,
                basis_crash_skew=_BASIS_CRASH_SKEW,
                stale_mark=stale_mark,
            ),
            back_to_top_link(),
        ],
        className="zone-planning",
    )
    planning_zone = _zone(
        ["Planning", basis_chip(_BASIS_CRASH_SKEW)],
        _PLANNING_ZONE_ANCHOR,
        html.Div(
            question_line(_PLANNING_QUESTION, planning_answer),
            id=_PLANNING_ANSWER,
        ),
        planning_body,
        opened=planning_open,
    )

    exploration_body = html.Div(
        [
            html.P(
                "These grids price a generic volatility move — every leg "
                "scaled so the vega-weighted average reaches the level on "
                "the axis. The PLANNING panels above price the IPS crash "
                "with its wing-anchored skew instead. The same spot/vol "
                "cell will read differently on the two — they are answers "
                "to different questions, not a disagreement.",
                className="plain-language",
            ),
            dcc.Link(
                "See the policy crash number on /monitor.",
                href="/monitor",
            ),
            volatility_profile.layout(portfolio=portfolio),
            spot_vol.layout(
                portfolio=portfolio,
                cache=app.scenario_cache,
                basis_proportional=_BASIS_PROPORTIONAL,
            ),
            time_price.layout(
                portfolio=portfolio,
                cache=app.scenario_cache,
                basis_proportional=_BASIS_PROPORTIONAL,
            ),
            monte_carlo.layout(
                app=app,
                portfolio=portfolio,
                basis_proportional=_BASIS_PROPORTIONAL,
            ),
            vega_term.layout(
                portfolio=portfolio,
                ips_config=ips_config,
                basis_book_greeks=_BASIS_BOOK_GREEKS,
            ),
            back_to_top_link(),
        ],
        className="zone-exploration",
    )
    # An age that cannot be read is said too: no mark would read as current.
    price_age = stale_mark if unread is None else "price age not read"
    if price_age is not None:
        _head_price_age([planning_body, exploration_body], price_age)
    exploration_zone = _zone(
        ["Exploration", basis_chip(_BASIS_PROPORTIONAL)],
        _EXPLORATION_ZONE_ANCHOR,
        question_line(_EXPLORATION_QUESTION),
        exploration_body,
        opened=False,
    )

    # #357: derived from the same SECTION constants every panel's own
    # layout() renders its heading id from — see _PLANNING_SECTIONS/
    # _EXPLORATION_SECTIONS above and book.SECTIONS. A panel added to a
    # zone without adding it to one of those tuples is caught by
    # test_design_sections.py, not by a reader noticing it's unreachable.
    section_nav = build_section_nav(
        [
            SectionGroup(
                label=None,
                anchor_id=None,
                sections=(QUEUE_SECTION, review_form.SECTION),
            ),
            SectionGroup(
                label="Book",
                anchor_id=book.ZONE_ANCHOR,
                sections=(
                    *book.SECTIONS_BEFORE_TRADES,
                    *trades.SECTIONS,
                    *book.SECTIONS_AFTER_TRADES,
                ),
            ),
            SectionGroup(
                label="Planning",
                anchor_id=_PLANNING_ZONE_ANCHOR,
                sections=_PLANNING_SECTIONS,
            ),
            SectionGroup(
                label="Exploration",
                anchor_id=_EXPLORATION_ZONE_ANCHOR,
                sections=_EXPLORATION_SECTIONS,
            ),
        ],
    )

    return html.Div(
        [
            html.H1("Design", id=TOP_ANCHOR_ID),
            section_nav,
            queue_block(app, ips_config, outcome=queue),
            review_form.layout(app=app, queue=queue),
            html.Div(
                _shape_notice_children(portfolio),
                id="shape-notice",
                className="shape-notice",
            ),
            book_zone,
            planning_zone,
            exploration_zone,
            word_key_block(),
            _page_footer(),
        ],
        className="page page-design",
    )


def _page_footer() -> html.Div:
    """Build the page's own last element: a muted build-version stamp.

    #359 (originally fixed on /monitor, applied here to match): a
    build-version stamp styled identically to the surrounding financial
    sentences gets skimmed past. This used to be a ``.plain-language``
    paragraph sandwiched inside the exploration zone, after the vega
    term exposure panel. Placed here instead — the true last child of
    the page, after every zone — it stays in the same place regardless
    of which panels are expanded or collapsed, and its styling (shared
    ``.page-footer`` class, same as /monitor) marks it as metadata
    rather than portfolio commentary.
    """
    return html.Div(
        html.P(f"Running v{__version__}"),
        className="page-footer",
    )


def register_callbacks(  # pylint: disable=too-many-locals
    app: ProgramDashApp,
) -> None:
    """Wire the BOOK zone's mutating callbacks and the read-only panels.

    One nested callback per mutator/panel is the natural shape of this
    function — the local count tracks how many the page wires, not
    unrelated complexity, so a targeted disable is more honest than
    restructuring around the lint.

    A no-op when ``app.ips_config is None`` — mirrors ``render()``'s own
    page-level gate, so a gated page has nothing wired to a mutator
    either.
    """
    if app.ips_config is None:
        return
    # Captured once into a local rather than re-read from app.ips_config
    # inside each nested callback below: mypy narrows a local variable's
    # None-ness across a closure, but not a property re-accessed later
    # (the same reason monitor.py's register_callbacks does this).
    ips_config = app.ips_config

    book.register(app)
    review_form.register(app, ips_config=ips_config)
    trades.register(app)
    grouping.register(app)

    @app.callback(
        Output(QUEUE_BODY_ID, "children"),
        Output(_BOOK_ANSWER, "children"),
        Output(_PLANNING_ANSWER, "children"),
        Input(book.BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _redraw_queue(_version: int) -> tuple[Component, ...]:
        # An edit changes what the queue says (a settled lot, a new override,
        # a confirmed dividend), and the header already follows it, so the
        # block and the zones' answers must too or the page contradicts
        # itself until it is reloaded. Which zones are open is left alone.
        @cache
        def queue() -> QueueOutcome:
            return build_queue(app, ips_config)

        return (
            queue_body(app, ips_config, outcome=queue),
            question_line(_BOOK_QUESTION, _zone_state(queue, _BOOK_ANCHORS)[1]),
            question_line(
                _PLANNING_QUESTION,
                _zone_state(queue, _PLANNING_ANCHORS)[1],
            ),
        )

    compliance_panel.register(app, ips_config=ips_config)
    convexity_cliff.register(app, ips_config=ips_config)
    position_aging.register(app, ips_config=ips_config)
    hedge_triggers.register(app, ips_config=ips_config)
    delta_drift.register(app)
    skew_beta.register(app, ips_config=ips_config)
    ladder.register(app, ips_config=ips_config)
    ladder_composer.register(app, ips_config=ips_config)
    roll_plan.register(app, ips_config=ips_config)
    roll_status.register(app, ips_config=ips_config)
    market_data.register(app, ips_config=ips_config)
    book_changes.register(app)
    monetization.register(app, ips_config=ips_config)
    market_env_panel.register(app, ips_config=ips_config)
    volatility_profile.register(app)
    spot_vol.register(app)
    time_price.register(app)
    monte_carlo.register(app)
    vega_term.register(app, ips_config=ips_config)

    @app.callback(
        Output("shape-notice", "children"),
        Input(book.BOOK_VERSION_STORE, "data"),
    )
    def _render_shape_notice(_version: int) -> str | Component | None:
        # Restores #261: /design can change the book's shape (add/remove a
        # position) without a re-import, so this has to watch book-version
        # like every other read-only panel on this page, not just render
        # once at page load.
        return _shape_notice_children(app.program_state.portfolio)
