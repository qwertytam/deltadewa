"""PLANNING zone: the Ladder composer -- score a blend of strikes as one unit.

Handbook `Strike Selection
<https://qwertytam.github.io/deltadewa-handbook/part-7/strike-selection/>`_
asks whether a *ladder* -- layers of protection at several strikes, 35/40/25
across 20/30/40% OTM -- trades convexity against carry better than a single
strike, and how it covers the crash spectrum. The Strike candidates table
above answers a different question (each row alone), so this panel composes
rungs and weights, sizes them as one ladder, and shows it beside the live
book (#410, 8d).

The panel is a presentation layer. Sizing, the shadow book and the depth
profile come from :mod:`deltadewa.analysis.ladder`; every grade comes from
:func:`deltadewa.app.compliance.scorecard`, the same call that grades the
live book -- there is no convexity or band comparison written out here.

Input format: ``pct@years:weight, ...`` (``20@1.5:35, 30@1.5:40``).
``@years`` defaults to the program's entry tenor and ``:weight`` to equal
weights; weights are *relative* (shares of contract count), so 35/40/25 and
7/8/5 are the same ladder.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final, NamedTuple

from dash import (
    ALL,
    Input,
    NoUpdate,
    Output,
    State,
    ctx,
    dcc,
    html,
    no_update,
)

from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import (
    NOT_MEASURED,
    UNMEASURED_NOT_BREACHING,
    format_depth,
    unmeasured_candidate,
)
from deltadewa.analysis.ladder import (
    LadderSource,
    ProposedLadder,
    RungSpec,
    book_convexity_by_depth,
    ladder_depth_profile,
    ladder_from_book,
    legs_outside_ladder,
    materialize_ladder,
    profile_depths,
    size_ladder,
    unmeasured_rungs,
)
from deltadewa.analysis.sizing import GROSS_SIZING_NOTE, sizing_basis
from deltadewa.analysis.vocabulary import NO_WORD, say
from deltadewa.analysis.vol_source import vol_basis_note, vol_origin_words
from deltadewa.app.bands import band_bar
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.compliance import Scorecard, scorecard
from deltadewa.app.panel_guard import NoticeKind, panel_notice, status_message
from deltadewa.app.panel_guard import incomplete_notice as _incomplete
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.formatters.values import (
    PER_YEAR,
    format_count,
    format_index,
    format_money,
    format_multiple,
    format_multiple_band,
    format_number,
    format_pct,
    format_years,
    plural_phrase,
)

from ..book import BOOK_VERSION_STORE
from .ladder import ADD_RUNG_TYPE
from .vega_block import vega_sufficiency_block

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dash.development.base_component import Component

    from deltadewa.analysis.compliance import (
        IpsComplianceRow,
        IpsComplianceSection,
    )
    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.analysis.ladder import SizedLadder, UnmeasuredRung
    from deltadewa.analysis.sizing import SizingBasis
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.vol_quote import VolQuote

_logger = logging.getLogger(__name__)

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-ladder-composer",
    title="Ladder composer",
)

# #326: safe_render's BLOCKED remediation pointer -- size_ladder raises
# ValueError on a book with no underlying position.
_COMPOSER_BLOCKED_HINT = (
    "Set the underlying spot and quantity in the BOOK zone; a ladder is "
    "sized against them."
)

_EMPTY_HEADLINE = "No rungs yet."
_EMPTY_DETAIL = (
    "Load the IPS ladder or the current book, add strikes from the Strike "
    "candidates table above, or type rungs as pct@years:weight, e.g. "
    "20@1.5:35, 30@1.5:40, 40@1.5:25."
)

# The one thing a reader most needs to know about the convexity row. Every
# ladder here is sized to the same crash-offset target (on gross repriced
# value), so its convexity at the IPS depth lands near |crash| - drawdown
# tolerance whatever its shape, less premium drag (the row is net of
# premium, and premium does depend on shape) and rounding. A FAIL therefore
# usually says the IPS's own tolerance and band do not line up, not that the
# ladder is badly shaped; carry, efficiency and the depth table tell
# ladders apart.
_CONVEXITY_CAVEAT = (
    "Every ladder here is sized to the same crash-offset target, so "
    "convexity at the IPS depth is close for all of them; it differs only "
    "by premium paid and rounding. A FAIL there usually means your drawdown "
    "tolerance and convexity band do not line up, not that this ladder is "
    "badly shaped. Carry, efficiency and the depth table are what separate "
    "one ladder from another."
)

_DEPTH_FOOTNOTE = (
    "Only the IPS depth is compared with the convexity band: the handbook "
    "states the band at one depth, and a figure at any other depth cannot "
    "be read against it. The other depths are shown only."
)

_RUNG_PATTERN: Final = re.compile(
    r"^\s*(?P<pct>-?\d+(?:\.\d+)?)"
    r"\s*(?:@\s*(?P<years>\d+(?:\.\d+)?))?"
    r"\s*(?::\s*(?P<weight>\d+(?:\.\d+)?))?\s*$",
)


_RUNGS_INPUT_ID: Final[str] = "ladder-composer-rungs"
_LOAD_IPS_ID: Final[str] = "ladder-composer-load-ips"
_LOAD_BOOK_ID: Final[str] = "ladder-composer-load-book"
_PANEL_ID: Final[str] = "plan-ladder-composer-panel"
_STATUS_ID: Final[str] = "ladder-composer-status"


# ---------------------------------------------------------------------------
# Text <-> rungs
# ---------------------------------------------------------------------------


def _num(value: float, decimals: int) -> str:
    """Format *value* with at most *decimals* places, no trailing zeros."""
    return f"{value:.{decimals}f}".rstrip("0").rstrip(".")


def _format_rungs(rungs: Sequence[RungSpec]) -> str:
    """Write rungs back as ``pct@years:weight, ...`` for the input."""
    return ", ".join(
        f"{_num(r.pct_otm, 2)}@{_num(r.maturity_years, 3)}:{_num(r.weight, 2)}"
        for r in rungs
    )


def _parse_rungs(
    raw: str | None,
    *,
    default_tenor: float,
) -> tuple[ProposedLadder | None, str | None]:
    """Parse the input text into a ladder.

    Returns:
        ``(ladder, None)`` on success, ``(None, None)`` for blank text, and
        ``(None, message)`` for text that does not describe a valid ladder
        -- a dial-parsing failure, handled before anything is priced.

    """
    if raw is None or not raw.strip():
        return None, None
    parts = [part for part in raw.split(",") if part.strip()]
    if not parts:
        # Only separators ("," or " , "): nothing was typed, same as blank.
        return None, None
    specs: list[RungSpec] = []
    for part in parts:
        match = _RUNG_PATTERN.match(part)
        if match is None:
            return None, (
                f"Could not read {part.strip()!r}. Write each rung as "
                "pct@years:weight, e.g. 20@1.5:35."
            )
        try:
            specs.append(
                RungSpec(
                    pct_otm=float(match["pct"]),
                    maturity_years=(
                        float(match["years"])
                        if match["years"] is not None
                        else default_tenor
                    ),
                    weight=(
                        float(match["weight"])
                        if match["weight"] is not None
                        else 1.0
                    ),
                ),
            )
        except ValueError as exc:
            return None, f"{part.strip()!r}: {exc}"
    try:
        ladder = ProposedLadder(
            rungs=tuple(specs),
            source=LadderSource.OPERATOR,
        )
    except ValueError as exc:
        return None, str(exc)
    return ladder, None


def _seed_text(portfolio: OptionPortfolio, ips_config: IpsConfig) -> str:
    """Return the composer's starting rungs: IPS ladder, else book, else none.

    In that order -- the program's stated intent first, what it happens to
    hold second. The live book is always shown as the baseline regardless
    of which seeds the input.
    """
    if ips_config.strike_ladder is not None:
        return _format_rungs(
            ProposedLadder.from_ips(
                ips_config.strike_ladder,
                ips_config.maturity_selection,
            ).rungs,
        )
    held = ladder_from_book(portfolio)
    return _format_rungs(held.rungs) if held is not None else ""


def _safe_seed_text(portfolio: OptionPortfolio, ips_config: IpsConfig) -> str:
    """Return :func:`_seed_text`, or blank text if the book defeats it.

    ``layout()`` runs while the whole page is being built, outside any
    panel's ``safe_render``, so an exception here would take /design down
    rather than degrade one panel. A book that cannot be read as a ladder
    (a zero spot, say) starts the composer blank; the panel below still
    explains itself through its own guarded render.
    """
    try:
        return _seed_text(portfolio, ips_config)
    except Exception:  # pylint: disable=broad-exception-caught
        # Logged, like safe_render's own swallow: the blank seed renders
        # "No rungs yet", which is only honest if the server log says why.
        _logger.exception("Could not seed the ladder composer")
        return ""


class _Update(NamedTuple):
    """What a control click does to the rungs input.

    ``text`` is the input's next value, or ``None`` to leave it alone.
    ``note`` says why a click changed nothing -- a no-op is never silent.
    """

    text: str | None
    note: str | None = None


def _append_rung(
    current: str | None,
    *,
    pct_otm: float,
    maturity_years: float,
    default_tenor: float,
) -> _Update:
    """Add one strike to the typed rungs.

    The new rung takes the average of the existing weights (weights are
    relative, so a fixed ``1`` would be a rounding error beside 35/40/25).
    A strike already in the ladder, or text that does not parse, is left
    untouched rather than guessed at -- and the :class:`_Update` says so.
    """
    ladder, error = _parse_rungs(current, default_tenor=default_tenor)
    if error is not None:
        return _Update(None, f"Fix the rungs text before adding: {error}")
    try:
        if ladder is None:
            return _Update(
                _format_rungs([RungSpec(pct_otm, maturity_years, 1.0)]),
            )
        if any(
            abs(r.pct_otm - pct_otm) < 0.005
            and abs(r.maturity_years - maturity_years) < 0.0005
            for r in ladder.rungs
        ):
            return _Update(None, "That strike is already in the ladder.")
        mean_weight = sum(r.weight for r in ladder.rungs) / len(ladder.rungs)
        return _Update(
            _format_rungs(
                [*ladder.rungs, RungSpec(pct_otm, maturity_years, mean_weight)],
            ),
        )
    except ValueError as exc:
        return _Update(None, f"Could not add that strike: {exc}")


def _next_rungs_text(
    trigger: str | dict[str, float] | None,
    *,
    current: str | None,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> _Update:
    """Decide the input's next text from whichever control fired.

    ``text`` is ``None`` when the click should change nothing (an unknown
    trigger, nothing to load, a duplicate strike); ``note`` then says why.
    """
    if trigger == _LOAD_IPS_ID:
        if ips_config.strike_ladder is None:
            return _Update(None, "ips.yaml has no strike_ladder: section.")
        return _Update(
            _format_rungs(
                ProposedLadder.from_ips(
                    ips_config.strike_ladder,
                    ips_config.maturity_selection,
                ).rungs,
            ),
        )
    if trigger == _LOAD_BOOK_ID:
        held = ladder_from_book(portfolio)
        if held is None:
            return _Update(None, "The book holds no live long puts to load.")
        return _Update(_format_rungs(held.rungs))
    if isinstance(trigger, dict):
        return _append_rung(
            current,
            pct_otm=trigger["pct_otm"],
            maturity_years=trigger["maturity"],
            default_tenor=ips_config.maturity_selection.entry_tenor_years,
        )
    return _Update(None)


def _status(note: str | None) -> Component | str:
    """Render a click's note, or clear the status line."""
    return "" if note is None else html.P(note, className="unsolvable-note")


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _standing_word(passes: bool) -> str:
    """Say PASS or FAIL for a yes or no, as the badge beside it does."""
    return say(ComplianceStanding.PASS if passes else ComplianceStanding.FAIL)


def _badge(passes: bool | None) -> html.Span:
    """Build a PASS/FAIL badge in the compliance strip's own classes.

    ``None`` is an unmeasured reading: grey and worded as such, because a
    metric that could not be measured must not read as one that is fine,
    nor as one that failed.
    """
    if passes is None:
        return html.Span(
            NOT_MEASURED,
            className="verdict-badge verdict-badge--unavailable",
            title=f"{NOT_MEASURED.capitalize()}. {UNMEASURED_NOT_BREACHING}",
        )
    return html.Span(
        say(ComplianceStanding.PASS if passes else ComplianceStanding.FAIL),
        className=(
            "verdict-badge verdict-badge--ok"
            if passes
            else "verdict-badge verdict-badge--action"
        ),
    )


def _otm_text(pct_otm: float) -> str:
    return f"{format_pct(pct_otm, of=None)} OTM"


def _years_text(years: float) -> str:
    return format_years(years)


def _efficiency_text(efficiency: HedgeEfficiency) -> str:
    """Write the efficiency ratio and its band reading in words."""
    if efficiency.ratio is None or efficiency.verdict is None:
        return f"{NO_WORD} (no carry, or a lot is not priced)"
    multiple = format_multiple(efficiency.ratio, places=2)
    return f"{multiple} ({say(efficiency.verdict).lower()})"


def _convexity_row(
    compliance: IpsComplianceSection,
) -> IpsComplianceRow | None:
    """Pick the crash-convexity row out of a compliance section."""
    return next(
        (r for r in compliance.rows if r.metric.startswith("Crash convexity")),
        None,
    )


def _all_checks(compliance: IpsComplianceSection) -> bool | None:
    """Pass, fail, or not measured: never FAIL for a row nothing could read."""
    standing = compliance.standing
    if standing is ComplianceStanding.INCOMPLETE:
        return None
    return standing is ComplianceStanding.PASS


def _scorecard_table(
    baseline: Scorecard,
    proposal: Scorecard,
    *,
    ips_config: IpsConfig,
) -> html.Table:
    """Grade the book and the ladder side by side, with one function."""
    rows = [
        html.Tr(
            [
                html.Td(base.metric),
                html.Td(base.target),
                html.Td(
                    [base.actual, _badge(base.passes)],
                    className="scorecard-cell",
                ),
                html.Td(
                    [prop.actual, _badge(prop.passes)],
                    className="scorecard-cell",
                ),
            ],
        )
        for base, prop in zip(
            baseline.compliance.rows,
            proposal.compliance.rows,
            strict=True,
        )
    ]
    conv = ips_config.convexity
    rows.append(
        html.Tr(
            [
                html.Td(
                    "Hedge efficiency (crash payoff, as a multiple of a "
                    "year's carry)",
                ),
                html.Td(
                    format_multiple_band(
                        conv.efficiency_min_ratio,
                        conv.efficiency_max_ratio,
                        sep="-",
                    ),
                ),
                html.Td(_efficiency_text(baseline.efficiency)),
                html.Td(_efficiency_text(proposal.efficiency)),
            ],
        ),
    )
    # The compliance section's own overall verdict -- the one /monitor's
    # strip and the digest render -- rather than leaving it computed and
    # dropped. Efficiency is a reading, not a row, so it is not in it.
    rows.append(
        html.Tr(
            [
                html.Td("All IPS checks above"),
                html.Td("every row passes"),
                html.Td(
                    _badge(_all_checks(baseline.compliance)),
                    className="scorecard-cell",
                ),
                html.Td(
                    _badge(_all_checks(proposal.compliance)),
                    className="scorecard-cell",
                ),
            ],
            className="depth-row--ips",
        ),
    )
    return html.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Metric"),
                        html.Th("IPS target"),
                        html.Th("Current book"),
                        html.Th("This ladder (in place of the book's options)"),
                    ],
                ),
            ),
            html.Tbody(rows),
        ],
        className="planning-table",
    )


def _unmeasured_notes(
    baseline: Scorecard,
    proposal: Scorecard,
) -> list[html.P]:
    """Say, as text, why each unmeasured cell of the scorecard is (#533).

    The badge's hover title is lost on a touch screen and in print. The
    reason is the row's own ``action``, said once and named for the column
    or columns it applies to.
    """
    columns: dict[str, list[str]] = {}
    for column, card in (
        ("Current book", baseline),
        ("This ladder", proposal),
    ):
        for row in card.compliance.rows:
            if row.passes is None:
                reason = row.action or f"{row.metric}: {NOT_MEASURED}."
                columns.setdefault(reason, []).append(column)
    return [
        html.P(
            f"{' and '.join(names)}: {reason}",
            className="plain-language scorecard-unmeasured",
        )
        for reason, names in columns.items()
    ]


def _rung_iv_text(quote: VolQuote | None) -> str:
    """Show a rung's IV and how it was decided (9b, D3)."""
    if quote is None:
        return NO_WORD
    iv = format_pct(quote.vol * 100.0, of=None)
    return f"{iv} ({vol_origin_words(quote.origin)})"


def _rung_table(sized: SizedLadder, *, floor: bool) -> html.Table:
    """Tabulate the sized rungs: one contract of each, then the position.

    Args:
        sized: The sized ladder.
        floor: Show each rung's intrinsic floor, a labelled conservative
            lower bound the IPS opts in to
            (``convexity.crash_floor_reported``). Never the headline: it
            reads far below the repriced payoff. See
            ``docs/repricing-methodology.md`` sections 3 and 5.

    """
    weights = sized.ladder.normalized_weights
    total = sized.total_contracts
    rows = [
        html.Tr(
            [
                html.Td(_otm_text(rung.spec.pct_otm)),
                html.Td(format_index(rung.metrics.strike)),
                html.Td(_years_text(rung.spec.maturity_years)),
                html.Td(_rung_iv_text(rung.metrics.vol_quote), className="num"),
                *(
                    html.Td(format_money(value, places=2), className="num")
                    for value in (
                        rung.metrics.per_contract_payoff,
                        *(
                            [rung.metrics.per_contract_intrinsic_floor]
                            if floor
                            else []
                        ),
                        rung.metrics.per_contract_carry,
                    )
                ),
                html.Td(format_pct(weight * 100.0, of=None), className="num"),
                html.Td(format_number(rung.contracts), className="num"),
                # Achieved, not asked: rounding each rung up moves it.
                html.Td(
                    format_pct(rung.contracts / total * 100.0, of=None)
                    if total
                    else NO_WORD,
                    className="num",
                ),
                html.Td(
                    format_money(rung.contracts * rung.metrics.premium),
                    className="num",
                ),
                html.Td(
                    format_money(
                        rung.contracts * rung.metrics.per_contract_carry
                    ),
                    className="num",
                ),
            ],
        )
        for rung, weight in zip(sized.rungs, weights, strict=True)
    ]
    rows.append(
        html.Tr(
            [
                html.Td("Ladder"),
                *(html.Td("") for _ in range(7 if floor else 6)),
                html.Td(format_number(sized.total_contracts), className="num"),
                html.Td(""),
                html.Td(
                    format_money(
                        sum(
                            r.contracts * r.metrics.premium for r in sized.rungs
                        )
                    ),
                    className="num",
                ),
                html.Td(
                    format_money(sized.implied_annual_carry),
                    className="num",
                ),
            ],
            className="depth-row--ips",
        ),
    )
    return html.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Rung"),
                        html.Th("Strike"),
                        html.Th("Tenor"),
                        html.Th("IV (basis)", className="num"),
                        html.Th("Crash payoff / contract", className="num"),
                        *(
                            [
                                html.Th(
                                    "Intrinsic floor / contract",
                                    className="num",
                                ),
                            ]
                            if floor
                            else []
                        ),
                        html.Th("Carry / contract / yr", className="num"),
                        html.Th("Weight asked", className="num"),
                        html.Th("Contracts", className="num"),
                        html.Th("Share held", className="num"),
                        html.Th("Premium", className="num"),
                        html.Th("Annual carry", className="num"),
                    ],
                ),
            ),
            html.Tbody(rows),
        ],
        className="planning-table",
    )


def _rung_labels(sized: SizedLadder) -> list[str]:
    """Label each rung by strike, adding the tenor where strikes repeat.

    Two rungs at one strike with different expiries would otherwise share a
    header and read as the same column.
    """
    strikes = [round(r.spec.pct_otm, 1) for r in sized.rungs]
    return [
        f"{_otm_text(r.spec.pct_otm)}, {_years_text(r.spec.maturity_years)}"
        if strikes.count(round(r.spec.pct_otm, 1)) > 1
        else _otm_text(r.spec.pct_otm)
        for r in sized.rungs
    ]


def _depth_label(shock_pct: float) -> str:
    """Label a crash depth without rounding it: ``-25%``, ``-22.5%``."""
    return format_depth(shock_pct, signed=True)


def _percent_or_dash(value: float | None) -> str:
    """Format a percent, or an em dash for a reading that was not measured."""
    return "\u2014" if value is None else format_pct(value, of=None)


def _depth_table(
    sized: SizedLadder,
    portfolio: OptionPortfolio,
    shadow: OptionPortfolio,
    baseline: Scorecard,
    proposal: Scorecard,
) -> html.Table:
    """Crash gain by depth: per rung, the ladder, and the current book."""
    shock = sized.basis.shock
    depths = profile_depths(shock)
    profile = ladder_depth_profile(
        shadow,
        sized,
        shock=shock,
        depths=depths,
    )
    baseline_pct = book_convexity_by_depth(
        portfolio,
        shock=shock,
        depths=depths,
    )
    conv_row = _convexity_row(proposal.compliance)
    base_row = _convexity_row(baseline.compliance)
    rows = []
    for row, base_pct in zip(profile, baseline_pct, strict=True):
        graded: list[Component] = [html.Td("")]
        combined_pct = _percent_or_dash(row.combined_pct_of_book)
        book_pct = _percent_or_dash(base_pct)
        if row.is_ips_depth and conv_row is not None:
            graded = [html.Td(_badge(conv_row.passes))]
            # The graded cell is the strip's own text, which follows the
            # referee's display rule (#434): "4.99%" beside a FAIL, never
            # "5.0%" beside it. The other depths are shown, not graded.
            combined_pct = conv_row.actual
            if base_row is not None:
                # The book's own figure at the graded depth, from the same
                # scorecard row, so the baseline beside a badge follows the
                # same display rule as the proposal's.
                book_pct = base_row.actual
        rows.append(
            html.Tr(
                [
                    html.Td(_depth_label(row.shock_pct)),
                    *(
                        html.Td(format_money(g), className="num")
                        for g in row.rung_gains
                    ),
                    html.Td(format_money(row.combined_gain), className="num"),
                    html.Td(combined_pct, className="num"),
                    html.Td(book_pct, className="num"),
                    *graded,
                ],
                className="depth-row--ips" if row.is_ips_depth else "",
            ),
        )
    return html.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("SPX move"),
                        *(
                            html.Th(label, className="num")
                            for label in _rung_labels(sized)
                        ),
                        html.Th("Ladder gain", className="num"),
                        html.Th("Ladder, % of book", className="num"),
                        html.Th("Current book, % of book", className="num"),
                        html.Th("vs IPS band"),
                    ],
                ),
            ),
            html.Tbody(rows),
        ],
        className="planning-table",
    )


def _comparability_notes(portfolio: OptionPortfolio) -> list[str]:
    """Say where "Current book" and "This ladder" are not like-for-like.

    The ladder column is the ladder *in place of* the book's option legs:
    long puts only, priced off the fetched chain. "Current book" is the
    book as held. Where those differ the reader is told, rather than left
    to read two columns as one measuring stick.
    """
    notes: list[str] = []
    # One count, the live book's. A ladder read from the book earlier carried
    # its own, which could be stale and larger (#635).
    outside = legs_outside_ladder(portfolio)
    if outside:
        notes.append(
            f"{format_count(outside, 'leg')} of the current book "
            f"{plural_phrase(outside, 'is', 'are')} not live long puts "
            '(short, call or expired). "Current book" includes '
            f"{plural_phrase(outside, 'it', 'them')}; "
            '"This ladder" cannot.'
        )
    # 9b: a held leg is on the chain's basis where the feed prices it, and
    # not where an override or its fill price does; rungs are always read
    # off the fetched chain.
    notes.append(
        "Current legs are priced at their own IV (the chain's where the feed "
        "prices them, yours or the fill's where it does not); rungs are "
        "priced from the fetched chain, so the two columns are on one "
        "volatility basis only for legs the chain prices.",
    )
    return notes


def _rung_vol_text(sized: SizedLadder) -> str:
    """Say what the rungs were priced on: the chain's smile.

    Names each rung's origin (a listed contract, between strikes, between
    expiries) so a reader knows how far each rung's IV is the market's.
    """
    note = vol_basis_note(rung.metrics.vol_quote for rung in sized.rungs)
    return note if note is not None else "No rung is priced."


def _rationale(basis: SizingBasis) -> str:
    """Say what every ladder is sized to, and where the figure comes from."""
    return (
        f"Book notional {format_money(basis.book_notional)} x beta "
        f"{format_number(basis.portfolio_beta, places=2)} = beta-adjusted "
        "notional "
        f"{format_money(basis.beta_adjusted_notional)}. The hedge must "
        f"recover {format_money(basis.required_crash_offset)} beyond the "
        "drawdown tolerance at the IPS crash."
    )


def _budget_children(sized: SizedLadder) -> list[Component]:
    """Show the ladder's carry against the budget, and what it affords."""
    basis = sized.basis
    limit = sized.max_affordable_contracts
    afford = (
        "no carry, so no limit"
        if limit is None
        else f"max affordable {format_count(limit, 'contract')} "
        "at these weights"
    )
    return [
        html.P(
            f"{format_count(sized.total_contracts, 'contract')} needed: "
            "implied carry "
            f"{format_money(sized.implied_annual_carry, per=PER_YEAR)} "
            f"vs {format_money(basis.carry_budget)} budget "
            f"({_standing_word(sized.within_budget)}, "
            f"headroom {format_money(sized.carry_headroom, signed=True)}; "
            f"{afford}).",
            className="plain-language",
        ),
        band_bar(
            value=sized.implied_annual_carry,
            low=0.0,
            high=basis.carry_budget,
            fmt=format_money,
        ),
    ]


def _unmeasured_ladder_view(
    ladder: ProposedLadder,
    gaps: Sequence[UnmeasuredRung],
    *,
    basis: SizingBasis,
) -> Component:
    """Render a ladder with a rung past the chain's last expiry (#521).

    The ladder is sized and graded as one, so no contract count, total,
    scorecard or crash profile is shown: summing the other rungs would
    present part of a ladder as the ladder.
    """
    reasons = {gap.spec: gap.reason for gap in gaps}
    rows = [
        html.Tr(
            [
                html.Td(_otm_text(spec.pct_otm)),
                html.Td(_years_text(spec.maturity_years)),
                html.Td(
                    unmeasured_candidate(reasons[spec])
                    if spec in reasons
                    else "Not sized: the ladder is unmeasured.",
                ),
            ],
        )
        for spec in ladder.rungs
    ]
    return html.Div(
        [
            # The target depends on no volatility, so it is still shown.
            html.P(_rationale(basis), className="plain-language"),
            html.P(
                f"This ladder is {NOT_MEASURED}: {len(gaps)} of its "
                f"{format_count(len(ladder.rungs), 'rung')} cannot be "
                "priced. No contract "
                "count, total, pass or fail, or crash profile is shown, "
                "because a ladder is sized and checked as a whole. "
                f"{UNMEASURED_NOT_BREACHING}",
                className="unsolvable-note",
            ),
            html.H4("Rungs"),
            html.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Rung"),
                                html.Th("Tenor"),
                                html.Th("Reading"),
                            ],
                        ),
                    ),
                    html.Tbody(rows),
                ],
                className="planning-table",
            ),
        ],
    )


def _ladder_answer(
    sized: SizedLadder,
    compliance: IpsComplianceSection,
) -> str:
    """Answer from the ladder's own scorecard, shown below."""
    size = format_count(sized.total_contracts, "contract")
    if compliance.standing is ComplianceStanding.PASS:
        return f"{size}, and it passes every IPS check."
    if compliance.standing is ComplianceStanding.INCOMPLETE:
        return f"{size}; not every IPS check could be measured."
    failing = ", ".join(r.metric for r in compliance.rows if r.passes is False)
    return f"{size}, but it fails: {failing}."


def _composer_view(
    *,
    ladder: ProposedLadder,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Component:
    """Size the ladder, grade it beside the live book, and lay it out."""
    gaps = unmeasured_rungs(portfolio, ladder)
    if gaps:
        return _unmeasured_ladder_view(
            ladder,
            gaps,
            basis=sizing_basis(portfolio, ips_config, purpose="ladder sizing"),
        )
    sized = size_ladder(portfolio, ips_config, ladder)
    shadow = materialize_ladder(portfolio, sized)
    baseline = scorecard(portfolio, ips_config)
    proposal = scorecard(shadow, ips_config)
    basis = sized.basis

    children: list[Component] = [
        html.P(_rationale(basis), className="plain-language"),
        *_budget_children(sized),
        html.P(
            "Sized as one ladder, so its repriced value at the IPS crash "
            "covers the required offset. Each rung rounds up to whole "
            "contracts, so the share held can differ a little from the "
            "weight asked for. "
            + _rung_vol_text(sized)
            # With nothing to cover there is no under-target reading for the
            # gross-sizing caveat to explain.
            + (
                " " + GROSS_SIZING_NOTE
                if basis.required_crash_offset > 0.0
                else ""
            ),
            className="plain-language",
        ),
        html.H4("Rungs"),
        _rung_table(sized, floor=ips_config.convexity.crash_floor_reported),
        html.H4("Scorecard"),
        _scorecard_table(baseline, proposal, ips_config=ips_config),
        *_unmeasured_notes(baseline, proposal),
        html.P(_CONVEXITY_CAVEAT, className="plain-language"),
        html.H4("Crash gain by depth"),
        _depth_table(sized, portfolio, shadow, baseline, proposal),
        html.P(_DEPTH_FOOTNOTE, className="plain-language"),
    ]
    for note in reversed(_comparability_notes(portfolio)):
        children.insert(0, html.P(note, className="unsolvable-note"))
    if basis.required_crash_offset <= 0.0:
        children.insert(
            0,
            html.P(
                "No contracts are needed: the IPS drawdown tolerance "
                "already covers the crash depth, so the required offset is "
                "$0 and an empty ladder is what sizing asks for.",
                className="unsolvable-note",
            ),
        )
    elif not sized.covers_offset:
        children.insert(
            0,
            html.P(
                "This ladder's repriced value at the IPS crash is below the "
                "required offset, so it does not cover it.",
                className="unsolvable-note",
            ),
        )
    children.insert(
        0,
        question_line(
            "What would a new ladder look like, and would it pass?",
            _ladder_answer(sized, proposal.compliance),
        ),
    )
    return html.Div(children)


def _render_composer_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    rungs_raw: str | None,
) -> Component:
    """Render the composer's result for the typed rungs.

    The parse is inside the guard too (#489): ``layout()`` calls this while
    the page is being built.
    """

    def _build() -> Component:
        ladder, error = _parse_rungs(
            rungs_raw,
            default_tenor=ips_config.maturity_selection.entry_tenor_years,
        )
        if error is not None:
            return _incomplete(error)
        if ladder is None:
            return panel_notice(
                _EMPTY_HEADLINE,
                kind=NoticeKind.EMPTY,
                detail=_EMPTY_DETAIL,
            )
        return _composer_view(
            ladder=ladder,
            portfolio=portfolio,
            ips_config=ips_config,
        )

    return html.Div(
        [
            _safe_render(_build, blocked_hint=_COMPOSER_BLOCKED_HINT),
            # Guarded apart, and not part of the ladder: it must stand with
            # no rungs typed and no underlying set (Part X #4).
            _safe_render(
                lambda: vega_sufficiency_block(portfolio, ips_config),
            ),
        ],
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_crash_skew: str,
) -> html.Div:
    """Build the Ladder composer panel."""
    seed = _safe_seed_text(portfolio, ips_config)
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(basis_crash_skew)],
                id=SECTION.anchor_id,
            ),
            html.P(
                "Compose a ladder — strikes and weights — and score the "
                "blend as one unit against the live book. Weights are "
                "shares of contract count and are relative (35/40/25 is "
                "7/8/5). One rung sizes a single strike bought alone.",
                className="plain-language",
            ),
            html.Div(
                [
                    html.Button(
                        "Load IPS ladder",
                        id=_LOAD_IPS_ID,
                        n_clicks=0,
                        disabled=ips_config.strike_ladder is None,
                        title=(
                            "No strike_ladder: section in ips.yaml"
                            if ips_config.strike_ladder is None
                            else "Load the ladder stated in the IPS"
                        ),
                    ),
                    html.Button(
                        "Load current book",
                        id=_LOAD_BOOK_ID,
                        n_clicks=0,
                        title=(
                            "Load the shape of the long puts held now "
                            "(re-sized to the target)"
                        ),
                    ),
                ],
                className="ladder-composer-actions",
            ),
            html.Div(
                [
                    html.Label("Rungs (pct OTM @ years : weight)"),
                    dcc.Input(
                        id=_RUNGS_INPUT_ID,
                        type="text",
                        value=seed,
                        debounce=True,
                        placeholder="20@1.5:35, 30@1.5:40, 40@1.5:25",
                    ),
                ],
                className="editor-field",
            ),
            html.Div(id=_STATUS_ID),
            html.Div(
                _render_composer_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                    rungs_raw=seed,
                ),
                id=_PANEL_ID,
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the composer's input-writing and re-render callbacks."""

    @app.callback(
        Output(_RUNGS_INPUT_ID, "value"),
        Output(_STATUS_ID, "children"),
        Input(_LOAD_IPS_ID, "n_clicks"),
        Input(_LOAD_BOOK_ID, "n_clicks"),
        Input(
            {"type": ADD_RUNG_TYPE, "pct_otm": ALL, "maturity": ALL},
            "n_clicks",
        ),
        State(_RUNGS_INPUT_ID, "value"),
        prevent_initial_call=True,
    )
    def _write_rungs(
        _load_ips: int | None,
        _load_book: int | None,
        _add_clicks: list[int | None],
        current: str | None,
    ) -> tuple[str | NoUpdate, Component | str | NoUpdate]:
        # A pattern-matching ALL input fires once, with n_clicks still 0,
        # the moment new matching buttons appear in the DOM (every time the
        # candidates table re-solves) -- not just on a click. The same
        # guard the table's sort callback uses: the triggering value is the
        # real click count, so a falsy one means "just appeared".
        if not ctx.triggered or not ctx.triggered[0]["value"]:
            return no_update, no_update
        try:
            update = _next_rungs_text(
                ctx.triggered_id,
                current=current,
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
            )
        except Exception:  # pylint: disable=broad-exception-caught
            # A click that raises must say so on the page, not only in the
            # server log -- the operator would otherwise see nothing happen.
            _logger.exception("Ladder composer control failed")
            return no_update, status_message(
                "Could not update the ladder — see the server log.",
                error=True,
            )
        return (
            no_update if update.text is None else update.text,
            _status(update.note),
        )

    @app.callback(
        Output(_PANEL_ID, "children"),
        Input(BOOK_VERSION_STORE, "data"),
        Input(_RUNGS_INPUT_ID, "value"),
    )
    def _render_composer(
        _version: int,
        rungs_raw: str | None,
    ) -> Component:
        return _render_composer_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            rungs_raw=rungs_raw,
        )
