"""Dash app factory: two pages, shared chrome, one shared program state.

Routing is a single ``dcc.Location`` plus one callback that swaps the page
content by pathname — not Dash's ``use_pages``/``register_page`` machinery,
which keeps registration in process-global state that's awkward to reset
between repeated ``create_app()`` calls (e.g. in tests). Two static
placeholder pages don't need it; revisit if a later milestone wants Dash
Pages' own nav/title support.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Final, cast

from dash import Dash, Input, Output, dcc, html
from flask import jsonify

from deltadewa.analysis.cache import ScenarioGridCache
from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    aged_origin,
    newer_cached_session,
    oldest_quote_sessions,
    origin_at,
)
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.analysis.spot_reading import check_spot
from deltadewa.analysis.vocabulary import NOTHING_CACHED_WORD, say
from deltadewa.app import hash_scroll
from deltadewa.app.chrome import (
    NAV_ID,
    NavItem,
    build_chrome,
    build_no_policy_chrome,
    build_page_nav,
    nav_items,
)
from deltadewa.app.health_checks import GRADES, run_checks, summarize
from deltadewa.app.pages import design, monitor
from deltadewa.app.pages.design.book import BOOK_VERSION_STORE
from deltadewa.app.panel_guard import safe_chrome, safe_page
from deltadewa.app.weekly_report_page import serve_weekly_report
from deltadewa.clock import program_now, program_trading_date
from deltadewa.marketdata import MarketDataError, default_cache_dir
from deltadewa.marketdata.releases import (
    chain_sessions_behind,
    rate_sessions_behind,
)
from deltadewa.reporting.history_check import HistoryHealthCache
from deltadewa.reporting.report_files import ROUTE

if TYPE_CHECKING:
    from datetime import date, datetime

    from dash.development.base_component import Component
    from flask import Flask, Response

    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.ips_config import IpsConfig
    from deltadewa.marketdata import MarketDataProvider, Observation
    from deltadewa.state import ProgramState

_logger = logging.getLogger(__name__)

_DEFAULT_ROUTE = "/monitor"
_ROUTES: dict[str, Callable[[ProgramDashApp], html.Div]] = {
    "/design": design.render,
    "/monitor": monitor.render,
}
# #323: the one place the two routes' nav labels are named — both
# ``_render_nav`` below and any test asserting "both routes link to the
# sibling route" read this, rather than each hardcoding the pair.
_NAV_ITEMS: Final[tuple[NavItem, ...]] = (
    NavItem("/monitor", "Monitor"),
    NavItem("/design", "Design"),
)


def _history_payload(health: HistoryHealth) -> dict[str, Any]:
    """Return the position history's findings as ``/health`` reports them."""
    return {
        "grades": GRADES["history"],
        "degraded": health.degraded,
        "findings": [
            {
                "condition": say(finding.condition),
                "degrades": finding.degrades,
                "file": finding.file,
                "detail": finding.detail,
            }
            for finding in health.findings
        ],
    }


def _history_check(
    cache: HistoryHealthCache,
    state: ProgramState,
    ips_config: IpsConfig | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``/health``'s ``history`` object and ``history_error``.

    A finding that degrades joins ``degraded`` (the rule is in
    ``health_checks.py``'s docstring); a raise in assessing is named in the
    error, and degrades too. Both are ``None`` without a policy or a store.
    """
    if ips_config is None:
        return None, None
    try:
        health = cache.read(
            state,
            ips_config,
            today=program_trading_date(ips_config.program.timezone).date(),
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("History assessment failed for /health")
        return None, type(exc).__name__
    return (None if health is None else _history_payload(health)), None


def _market_data_payload(environment: MarketEnvironment) -> dict[str, Any]:
    """Build ``/health``'s ``market_data`` object.

    #368: ``fetched_at``/``series``/``oldest_series`` let an operator tell
    "one series is on its normal, expected lag" apart from "the pipeline
    stopped" — the confusion a 2026-08-25 field test hit with only
    ``source``/``as_of`` available here.
    """
    return {
        "source": environment.data_quality.value,
        "as_of": (
            environment.as_of.isoformat()
            if environment.as_of is not None
            else None
        ),
        "fetched_at": (
            environment.fetched_at.isoformat()
            if environment.fetched_at is not None
            else None
        ),
        "oldest_series": environment.oldest_series,
        "series": {
            series.name: {
                "quality": series.quality.value,
                "as_of": (
                    series.as_of.isoformat()
                    if series.as_of is not None
                    else None
                ),
                "fetched_at": (
                    series.fetched_at.isoformat()
                    if series.fetched_at is not None
                    else None
                ),
            }
            for series in environment.series
        },
    }


def _pricing_payload(
    state: ProgramState,
    provider: MarketDataProvider,
    ips_config: IpsConfig | None,
    ledger: ProvenanceLedger,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Build ``/health``'s ``pricing`` object: what prices the book (A3).

    The priced session and how many sessions behind it is *now* beside the
    policy limit, the held lots counted by origin, every active override
    with the feed's own figure, when the dividend yield was last confirmed,
    and the one place the chain's spot is cross-checked against the index
    close (A2). ``resolved_at`` is when the process read the prices (once,
    at start; a reload does not re-read them) and ``newer_cached_session``
    says a newer usable chain waits for a restart.

    Never raises: ``/health`` is what a dead-man's switch reads, so a fault
    here is reported in the payload, never as a 500.
    """
    try:
        resolution = state.resolution
        legs: dict[str, int] = {}
        for value in resolution.legs.values():
            origin = origin_at(value, now=now).value
            legs[origin] = legs.get(origin, 0) + 1
        try:
            newer = newer_cached_session(provider, ips_config, resolution)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception("/health: reading the newest cached chain failed")
            newer = None
        return {
            "priced": ledger.priced,
            "priced_session": _iso(ledger.priced_session),
            "sessions_behind": ledger.sessions_behind,
            "limit": ledger.feed_down_after_sessions,
            "legs_by_origin": legs,
            # A lot can rest on an old quote while the feed is current. Said
            # here and on every surface; it does not move ``status``.
            "oldest_quote_sessions_behind": oldest_quote_sessions(
                resolution,
                now=now,
            ),
            "lots_on_old_quotes": (
                0 if ledger.old_quotes is None else ledger.old_quotes.lots
            ),
            "overrides": [
                {
                    "key": note.key,
                    "label": note.label,
                    "value": note.value,
                    "feed_value": note.fetched,
                    "set_at": note.set_at.isoformat(),
                    "age_days": note.age_days,
                }
                for note in ledger.overrides
            ],
            "dividend_confirmed_at": (
                None
                if ledger.dividend is None
                else _iso(ledger.dividend.confirmed_at)
            ),
            "spot_check": _spot_check_payload(state, ips_config),
            "resolved_at": resolution.resolved_at.isoformat(),
            "newer_cached_session": _iso(newer),
            "error": resolution.error,
            "surface_error": resolution.surface_error,
            "grades": GRADES["pricing"],
        }
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("/health: describing the pricing failed")
        return {"error": type(exc).__name__, "grades": GRADES["pricing"]}


def _iso(value: date | None) -> str | None:
    """Return *value* in ISO form, or ``None``."""
    return None if value is None else value.isoformat()


def _spot_check_payload(
    state: ProgramState,
    ips_config: IpsConfig | None,
) -> dict[str, Any] | None:
    """Build the chain-spot against index-close cross-check, or ``None``."""
    if ips_config is None:
        return None
    check = check_spot(
        state.resolution,
        state.feed.index_spot,
        warn_pct=(ips_config.market_environment.index_spot_divergence_warn_pct),
    )
    return {
        "priced_session": _iso(check.priced_session),
        "index_session": _iso(check.index_session),
        "divergence_pct": check.divergence_pct,
        "warn": check.warn,
    }


def _sessions_behind(
    name: str,
    observation: Observation[Any],
    graded_at: datetime,
) -> int | None:
    """Return how far a cached feed series is behind, in its own sessions."""
    if name == "chain":
        return chain_sessions_behind(
            observation.value.session_date,
            now=graded_at,
        )
    if observation.as_of is None:
        return None
    return rate_sessions_behind(observation.as_of.date(), now=graded_at)


def _feed_payload(
    provider: MarketDataProvider,
    ips_config: IpsConfig | None,
    graded_at: datetime,
) -> dict[str, Any] | None:
    """Build ``/health``'s ``market_data.feed``: the pricing-feed series.

    The option chain and the policy's FRED rate series, each with the same
    quality / as_of / fetched_at triple ``series`` carries, ``origin`` (the
    pages' word for where the price came from: fetched, or last good once a
    newer session has been released) and
    ``sessions_behind``: how far the cached value is behind the newest one
    its source could have released at *graded_at*, the time of this request
    (``None`` with nothing cached). Unlike ``pricing``, which describes the
    session the app priced on at start, this block reads the cache on every
    request, so a refresh that has stopped shows here before a restart.
    ``None`` without an IPS policy (nothing is fetched).

    Deliberately **outside** ``market_data.series`` and outside
    ``assess_market_environment`` (the four VIX-family readings), and it
    never sets ``status``: only the one feed alarm does.

    Never raises. A series nothing has cached says ``NOTHING CACHED`` (not the
    feed alarm's word, which is graded on the prices the app started with)
    with null times (an ordinary state, not logged;
    a book with no chain or rate cannot be priced); anything else that goes
    wrong reading it is ``ERROR``, logged with its traceback, so a code fault
    never reads as an empty cache.
    """
    if ips_config is None:
        return None
    feed = ips_config.pricing_feed
    readings: dict[str, Callable[[], Observation[Any]]] = {
        "chain": lambda: provider.get_option_chain(
            ips_config.program.instrument,
        ),
        "rate": lambda: provider.get_rate(feed.rate_series),
    }
    payload: dict[str, Any] = {}
    for name, read in readings.items():
        try:
            observation = read()
        except MarketDataError:
            payload[name] = {
                "quality": NOTHING_CACHED_WORD,
                "origin": None,
                "session_date": None,
                "as_of": None,
                "fetched_at": None,
                "sessions_behind": None,
            }
            continue
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception(
                "/health: reading the %s feed series failed", name
            )
            payload[name] = {
                "quality": "ERROR",
                "origin": None,
                "session_date": None,
                "as_of": None,
                "fetched_at": None,
                "sessions_behind": None,
            }
            continue
        behind = _sessions_behind(name, observation, graded_at)
        payload[name] = {
            "quality": observation.source.value,
            "origin": say(aged_origin(InputOrigin.FETCHED, behind)),
            "session_date": (
                observation.value.session_date.isoformat()
                if name == "chain"
                else None
            ),
            "as_of": (
                observation.as_of.isoformat()
                if observation.as_of is not None
                else None
            ),
            "fetched_at": (
                observation.fetched_at.isoformat()
                if observation.fetched_at is not None
                else None
            ),
            "sessions_behind": behind,
        }
    return payload


#: The element the shared header is drawn into, so an edit can redraw it.
_CHROME_SLOT: Final = "chrome-slot"


class FetchCapableProviderError(RuntimeError):
    """Raised when ``create_app`` is given a provider that can live-fetch.

    The app runs unattended and must never depend on network reachability —
    a feed outage should raise the header's alarm, not take the app
    down. Checked structurally via ``MarketDataProvider.is_read_only``
    rather than trusted from a docstring.
    """


class ProgramDashApp(Dash):
    """A ``Dash`` app carrying the one shared program state + data provider.

    Attributes are set once in :func:`create_app` and read by every
    request — there is no per-request or per-session re-construction.
    """

    program_state: ProgramState
    market_data: MarketDataProvider
    ips_config: IpsConfig | None
    scenario_cache: ScenarioGridCache


def create_app(
    *,
    state: ProgramState,
    market_data: MarketDataProvider,
    ips_config: IpsConfig | None = None,
) -> ProgramDashApp:
    """Build the Dash app: two pages over one shared ``ProgramState``.

    Args:
        state: The single shared program state (see ``deltadewa.state``).
            Constructed once by the caller and threaded through — every
            request reads this same instance, never a per-session copy.
        market_data: Market data provider. Must never perform a live
            fetch — pass a read-only provider (e.g.
            ``CboeFredProvider(read_only=True)``); this app only reads
            cached/last-good values, so a feed outage raises the header's
            alarm rather than taking the app down. Enforced at
            construction via ``market_data.is_read_only``.
        ips_config: Hedge program policy, used to classify market
            conditions and to age the prices for the header. ``None`` (no
            ips.yaml loaded) shows a header saying nothing is priced.

    Returns:
        A ready-to-run ``Dash`` app.

    Raises:
        FetchCapableProviderError: If ``market_data.is_read_only`` is
            ``False``.

    """
    if not market_data.is_read_only:
        raise FetchCapableProviderError(
            "create_app() requires a read-only market data provider "
            f"(got {type(market_data).__name__} with "
            "is_read_only=False); pass e.g. "
            "CboeFredProvider(read_only=True)",
        )

    app = ProgramDashApp(__name__, suppress_callback_exceptions=True)
    app.program_state = state
    app.market_data = market_data
    app.ips_config = ips_config
    # One instance for the app's lifetime, not per-request/per-callback --
    # it self-invalidates on the portfolio state hash (and, for the
    # spot/vol grid, on vol_mapping + days_forward too), so sharing it is
    # what makes repeat EXPLORATION-zone dial moves free (M2.5 Prompt D).
    app.scenario_cache = ScenarioGridCache()
    # 9d.3 (#445): /health stays O(1) per request; the history is
    # re-assessed only when a file it read has changed.
    history_cache = HistoryHealthCache()

    env_policy = (
        ips_config.market_environment if ips_config is not None else None
    )

    def _assess_provenance() -> tuple[
        MarketEnvironment, ProvenanceLedger | None
    ]:
        # Re-assessed per request (not baked in once at startup) so a feed
        # outage that starts mid-session still shows its age on the next
        # page load. Cheap: market_data is expected to be read-only, i.e.
        # a local cache read, never a network call.
        #
        # #381: this is shared *code*, never a shared *value*. Both
        # _serve_layout() and /health call it fresh inside their own
        # guard. Precomputing one result for both would mean a single
        # raise took down the page and the endpoint that would have
        # reported it — see safe_chrome()'s docstring, and #376's refusal
        # of the same shortcut one layer down in monitor.py.
        environment = assess_market_environment(market_data, env_policy)
        if ips_config is None:
            return environment, None
        program_tz = ips_config.program.timezone
        ledger = build_provenance_ledger(
            environment,
            state.record,
            ips_config.review,
            resolution=state.resolution,
            as_of=program_trading_date(program_tz).date(),
            now=program_now(program_tz),
        )
        return environment, ledger

    def _chrome() -> html.Div:
        ledger = _assess_provenance()[1]
        if ledger is None:
            return build_no_policy_chrome()
        return build_chrome(
            ledger,
            state.program_timezone,
            newer_session=newer_cached_session(
                market_data,
                ips_config,
                state.resolution,
            ),
            example_value_lines=state.ips_example_value_lines,
        )

    def _serve_layout() -> html.Div:
        # Only the chrome (banner) is guarded: dcc.Location, nav, and
        # page-content mount unconditionally, so a failed provenance
        # assessment degrades the banner without taking routing — or nav,
        # or /monitor's own safe_render-wrapped panels — down with it
        # (#381, #323). Nav renders with current=None on this first,
        # request-scoped build; ``_render_nav`` below corrects it as soon
        # as the router's own pathname is known — a page-load flash of
        # both links un-marked, never a missing nav.
        return html.Div(
            [
                html.Div(
                    [
                        build_page_nav(_NAV_ITEMS, current=None),
                        html.Div(safe_chrome(_chrome), id=_CHROME_SLOT),
                    ],
                    className="chrome-shell",
                ),
                dcc.Location(id="url", refresh=False),
                html.Div(id="page-content"),
                hash_scroll.store(),
            ],
        )

    app.layout = _serve_layout
    design.register_callbacks(app)
    monitor.register_callbacks(app)
    hash_scroll.register(app)

    @app.callback(
        Output(_CHROME_SLOT, "children"),
        Input(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _refresh_chrome(_version: int) -> Component:
        # The header lists overrides, unpriced lots and a due dividend, all
        # of which a /design edit changes without a page load. The store
        # exists only on /design, so no other page fires this.
        return safe_chrome(_chrome)

    @app.callback(Output(NAV_ID, "children"), Input("url", "pathname"))
    def _render_nav(pathname: str | None) -> list[Component]:
        # A separate callback from _render_page below, deliberately: both
        # read the same Input, but sharing one callback would let a nav
        # rendering failure take page routing down with it, and vice
        # versa (#323, the same isolation _assess_provenance's own
        # docstring argues for one layer up).
        return nav_items(_NAV_ITEMS, current=pathname)

    @app.callback(Output("page-content", "children"), Input("url", "pathname"))
    def _render_page(pathname: str | None) -> Component:
        route = _ROUTES.get(pathname or _DEFAULT_ROUTE, _ROUTES[_DEFAULT_ROUTE])
        return safe_page(lambda: route(app))

    # app.server is typed Any on Dash (it's pluggable, per-backend); cast
    # once so the route decorator below is properly typed rather than
    # silently erasing _health's own annotation.
    flask_app = cast("Flask", app.server)

    @flask_app.route("/health")
    def _health() -> tuple[Response, int]:
        # Reuses the same cheap, no-network read _serve_layout already
        # does for the chrome banner — a dead-man's-switch ping must not
        # itself trigger a fetch or a reprice. Every boot-wiring check
        # below is the same class: O(1) attribute reads, one Path.stat(),
        # or one mkdir+write+unlink — see health_checks.py's module
        # docstring (#309).
        # #381: the same guard _serve_layout() applies, for the same
        # reason one layer up — a raise here 500s the endpoint the
        # dead-man's switch reads, so the alarm dies with the program
        # (#364). Called fresh, never sharing _serve_layout()'s value.
        provenance_error: str | None = None
        market_data_payload: dict[str, Any] | None = None
        pricing_payload: dict[str, Any] | None = None
        freshness_reason: str | None = None
        try:
            environment, ledger = _assess_provenance()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _logger.exception("Provenance assessment failed for /health")
            # Deliberately not DataQuality.UNAVAILABLE in the block below:
            # that is a real value meaning "the provider failed and every
            # field is None" — a *successful* assessment with an empty
            # answer. Reusing it here would make a genuine feed outage
            # indistinguishable from a code fault. null plus a named
            # error keeps the two apart.
            provenance_error = type(exc).__name__
        else:
            market_data_payload = _market_data_payload(environment)
            market_data_payload["grades"] = GRADES["market_data"]
            market_data_payload["feed"] = _feed_payload(
                market_data,
                ips_config,
                program_now(state.program_timezone),
            )
            if ledger is not None:
                pricing_payload = _pricing_payload(
                    state,
                    market_data,
                    ips_config,
                    ledger,
                    now=program_now(state.program_timezone),
                )
                # The one feed alarm, graded at this request (A3). Only
                # reachable on this branch: a raise above leaves nothing to
                # grade, and provenance_error already degrades status.
                if ledger.alarm is not None:
                    freshness_reason = ledger.alarm.sentence

        # #395: the same guard as _assess_provenance() above, one call
        # lower in the same route — run_checks()/summarize() carry no
        # documented "never raises" contract, and a couple of the
        # individual checks do attribute reads on state/state.portfolio
        # that assume a shape. wiring_status defaults to "degraded" so a
        # raise here still reads as unhealthy even before boot_wiring_error
        # is consulted; boot_wiring stays None rather than a fabricated
        # all-failing table, matching how market_data_payload/
        # pricing_payload stay None above.
        # 9d.3 (#445): the position history, guarded like the two blocks
        # around it (the rule is in health_checks.py's docstring).
        history_payload, history_error = _history_check(
            history_cache,
            state,
            ips_config,
        )
        history_degraded = bool(
            history_payload is not None and history_payload["degraded"],
        )

        boot_wiring_error: str | None = None
        wiring_status = "degraded"
        boot_wiring: dict[str, dict[str, Any]] | None = None
        try:
            checks = run_checks(state, cache_dir=default_cache_dir())
            wiring_status, boot_wiring = summarize(checks)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _logger.exception("Boot-wiring checks failed for /health")
            boot_wiring_error = type(exc).__name__
        # "status" reflects boot-wiring health and data freshness, not
        # just liveness — but HTTP always stays 200 (see summarize()'s
        # docstring): a policy nit like a defaulted IPS section must never
        # look like a reason to restart-loop a working container. Every
        # one of the four causes below joins as "degraded" rather than
        # becoming a third or fourth status word: this is the field a dumb
        # watcher greps, so two values it can act on beat several it has
        # to learn. provenance_error/boot_wiring_error/freshness_reason
        # are where the distinguishing detail lives. Freshness degrades
        # status on one condition only, the feed alarm: see
        # health_checks.py's module docstring.
        status = (
            "degraded"
            if (
                wiring_status == "degraded"
                or provenance_error is not None
                or boot_wiring_error is not None
                or freshness_reason is not None
                or state.resolution.error is not None
                or state.resolution.surface_error is not None
                or history_degraded
                or history_error is not None
            )
            else "ok"
        )
        return jsonify(
            {
                "status": status,
                "state_loaded": state.loaded_from is not None,
                "market_data": market_data_payload,
                # Null without an IPS policy, or when the assessment below
                # raised.
                "pricing": pricing_payload,
                # #381: null unless the assessment itself raised, in which
                # case market_data/pricing above are null and this names
                # the fault — so a heartbeat watcher gets *an* answer, and a
                # diagnosis, instead of a 500.
                "provenance_error": provenance_error,
                # Null unless the feed alarm is what degraded status, in
                # which case it is the alarm's own sentence, the header's.
                # A *reason*, not an _error: it reports a condition this
                # endpoint successfully assessed.
                "freshness_reason": freshness_reason,
                # Null unless resolving the pricing inputs itself failed,
                # in which case the book is priced on the recorded history
                # or not at all, and this names the fault (the app still
                # boots and the weekly email still sends).
                "resolution_error": state.resolution.error,
                # Null unless candidates are unmeasured because the
                # chain's surface could not be built (held lots are still
                # priced); also degrades status.
                "surface_error": state.resolution.surface_error,
                # #355: who last wrote the shared state file, and whether
                # it has changed since this worker last read or wrote it
                # itself — a single Path.stat() under external_write_
                # detected(), no lock, no reprice. Lets the CLI importer
                # (or an operator) tell "the running worker already has
                # this" apart from "only the file has this."
                "state": {
                    "written_by": state.written_by,
                    "loaded_at": state.loaded_at,
                    "external_write_detected": (
                        state.external_write_detected()
                    ),
                    "grades": GRADES["state"],
                },
                # #309: a small, explicit set of post-boot assertions on
                # the objects the real boot path constructed — see
                # health_checks.py for which six and why.
                "boot_wiring": boot_wiring,
                # A sibling, not a key inside: boot_wiring is keyed by check
                # name, so a string there would read as a check (#675).
                "boot_wiring_grades": GRADES["boot_wiring"],
                # #395: null unless run_checks()/summarize() itself raised,
                # in which case boot_wiring above is null and this names
                # the fault — the same shape provenance_error carries for
                # the assessment above it.
                "boot_wiring_error": boot_wiring_error,
                # 9d.3 (#445): the position history's findings, each with
                # whether it degrades status; null without an IPS policy
                # or a history store. history_error names a raise in
                # assessing it.
                "history": history_payload,
                "history_error": history_error,
            },
        ), 200

    @flask_app.route(ROUTE)
    def _weekly_report(day: str) -> tuple[Response, int]:
        """Serve one week's full report, read-only (12b.2).

        The file the digest job wrote from the same build as the email; it is
        never rebuilt here. An unreadable day, or one with no file, is a
        sentence and a 404, not a traceback.
        """
        return serve_weekly_report(state.state_path.parent, day)

    return app
