"""PLANNING zone: the Position Aging panel (expiry buckets and calendar).

``basis_book_greeks`` is a parameter, not a module constant: this panel
shares its basis chip text with ``hedge_triggers`` and (in the
EXPLORATION zone) ``vega_term``, so the string lives in ``page.py`` and
is passed down to whichever panel needs it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.position_aging import (
    ExpiryBucketLabel,
    evaluate_position_aging,
)
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import incomplete_notice as _incomplete
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import MODEL_VALUE_NOTE, question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import with_unpriced_note
from deltadewa.constants import MAX_DAYS_PER_MONTH, MEAN_DAYS_PER_MONTH
from deltadewa.formatters.values import (
    format_date,
    format_day_range,
    format_days,
    format_money,
    format_number,
)

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.position_aging import (
        ExpiryBucketTotal,
        ExpiryCalendarEntry,
        ExpiryWindows,
        PositionAging,
        SignedTotals,
    )
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-position-aging",
    title="Position aging",
)


def _day_range_text(low: int, high: int) -> str:
    """Format an inclusive day range, naming a collapsed one as empty."""
    if low > high:
        return "none (IPS windows meet)"
    return format_day_range(low, high)


def _bucket_words(
    label: ExpiryBucketLabel,
    windows: ExpiryWindows,
) -> str:
    """Name a bucket in plain words (9c.5, B3).

    The enum's own names are not printed: "ROLL REVIEW" and "URGENT" read as
    the roll verdict and the cliff grade, which they are not.
    """
    words = {
        ExpiryBucketLabel.EXPIRED: "expired",
        ExpiryBucketLabel.URGENT: (
            f"under {format_days(windows.urgent_days)} to expiry"
        ),
        ExpiryBucketLabel.SOON: (
            f"under {format_days(windows.soon_days)} to expiry"
        ),
        ExpiryBucketLabel.ROLL_DUE: "inside the roll window",
        ExpiryBucketLabel.ROLL_REVIEW: "approaching the roll window",
        ExpiryBucketLabel.LONG_TERM: "beyond the roll window",
    }
    return words[label]


def _expiry_window_text(
    label: ExpiryBucketLabel,
    windows: ExpiryWindows,
) -> str:
    """Spell out what *label* covers, from *windows*.

    The bucket labels deliberately carry no numbers (see
    :class:`~deltadewa.analysis.position_aging.ExpiryBucketLabel`): this is
    where the IPS-resolved windows become visible, so editing ``ips.yaml``
    moves both the grading and the printed window. The roll window is
    counted in calendar months before each leg's own expiry and graded in
    days per leg, so its day ranges here are "about" (a mean month); every
    range is calendar days to expiry (the panel's note says so).
    """
    nominal_roll_days = windows.roll_months * MEAN_DAYS_PER_MONTH
    roll_days = round(nominal_roll_days)
    review_days = round(nominal_roll_days * windows.review_buffer)
    # "None" is said only when the longest calendar window still ends before
    # the soon window does: a mean month would say it of a leg whose own
    # months are the long ones, and the grading counts those (#660).
    longest_roll_days = windows.roll_months * MAX_DAYS_PER_MONTH
    roll_due = (
        "none (IPS windows meet)"
        if longest_roll_days < windows.soon_days
        else "about "
        + format_day_range(windows.soon_days, max(roll_days, windows.soon_days))
    )
    review = (
        "none (IPS windows meet)"
        if windows.review_buffer <= 1.0
        else f"about {format_day_range(roll_days + 1, review_days)}"
    )
    texts = {
        ExpiryBucketLabel.EXPIRED: f"{format_days(0)} or less",
        ExpiryBucketLabel.URGENT: f"under {format_days(windows.urgent_days)}",
        ExpiryBucketLabel.SOON: _day_range_text(
            windows.urgent_days,
            windows.soon_days - 1,
        ),
        ExpiryBucketLabel.ROLL_DUE: roll_due,
        ExpiryBucketLabel.ROLL_REVIEW: review,
        ExpiryBucketLabel.LONG_TERM: f"over about {format_days(review_days)}",
    }
    return texts[label]


def _nets_near_zero(value: float) -> bool:
    """Whether *value* would render as a whole-dollar/theta zero (#334).

    The columns this guards both format at zero decimals
    (:func:`~deltadewa.formatters.values.format_money`), so anything that
    rounds to ``0`` at that precision is what a reader would actually
    see as "$0".
    """
    return abs(round(value)) == 0


def _net_and_gross_cell(
    *,
    net_text: str,
    long_text: str,
    short_text: str,
    show_gross: bool,
) -> html.Td:
    """Net on the first line; ``L ... - S ...`` muted underneath.

    *show_gross* is ``False`` for a pure-long or pure-short row -- a
    gross breakdown of a single side repeats the net and teaches
    nothing (#334).
    """
    if not show_gross:
        return html.Td(net_text)
    return html.Td(
        [
            html.Div(net_text),
            html.Div(
                f"long {long_text} · short {short_text}",
                className="aging-gross-line",
            ),
        ],
    )


def _aging_row_class(
    totals: SignedTotals,
    *,
    legs: int,
) -> str | None:
    """Pick the row's styling hook: empty, offsetting, or plain.

    ``aging-row--offsetting`` fires only when the net would otherwise
    read as "$0" *and* both a long and a short leg produced it --
    exactly the case #334 reported as indistinguishable from an empty
    bucket. A non-empty net (e.g. a real spread's mark) needs no flag
    even when it mixes long and short legs; that net is a meaningful
    number, not a cancellation to call out.
    """
    if legs == 0:
        return "aging-row--empty"
    if totals.is_offsetting and _nets_near_zero(totals.net_value):
        return "aging-row--offsetting"
    return None


def _aging_bucket_row(
    total: ExpiryBucketTotal,
    windows: ExpiryWindows,
) -> html.Tr:
    """One bucket's window, leg count and the size rolling off in it."""
    totals = total.totals
    show_gross = totals.is_offsetting
    return html.Tr(
        [
            html.Td(_bucket_words(total.label, windows)),
            html.Td(_expiry_window_text(total.label, windows)),
            html.Td(format_number(total.legs)),
            html.Td(format_number(total.contracts, signed=True)),
            _net_and_gross_cell(
                net_text=format_money(total.position_value),
                long_text=format_money(totals.long_value, signed=True),
                short_text=format_money(totals.short_value, signed=True),
                show_gross=show_gross,
            ),
            _net_and_gross_cell(
                net_text=format_money(total.position_theta, signed=True),
                long_text=format_money(totals.long_theta, signed=True),
                short_text=format_money(totals.short_theta, signed=True),
                show_gross=show_gross,
            ),
        ],
        className=_aging_row_class(totals, legs=total.legs),
    )


def _aging_calendar_row(
    entry: ExpiryCalendarEntry,
    windows: ExpiryWindows,
) -> html.Tr:
    """One dated roll-off: every leg sharing this maturity."""
    totals = entry.totals
    show_gross = totals.is_offsetting
    return html.Tr(
        [
            html.Td(format_date(entry.maturity_date)),
            html.Td(format_number(entry.days_to_expiry)),
            html.Td(_bucket_words(entry.bucket, windows)),
            html.Td(format_number(entry.legs)),
            html.Td(format_number(entry.contracts, signed=True)),
            _net_and_gross_cell(
                net_text=format_money(entry.position_value),
                long_text=format_money(totals.long_value, signed=True),
                short_text=format_money(totals.short_value, signed=True),
                show_gross=show_gross,
            ),
            _net_and_gross_cell(
                net_text=format_money(entry.position_theta, signed=True),
                long_text=format_money(totals.long_theta, signed=True),
                short_text=format_money(totals.short_theta, signed=True),
                show_gross=show_gross,
            ),
        ],
        className=_aging_row_class(totals, legs=entry.legs),
    )


def _position_aging_panel_view(aging: PositionAging) -> Component:
    """Render the bucket summary and the expiration calendar."""
    if not aging.positions:
        return _incomplete(
            "Add a position in the BOOK zone to see the roll-off schedule.",
        )

    bucket_table = html.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Bucket"),
                        html.Th("Window"),
                        html.Th("Legs"),
                        html.Th("Contracts"),
                        html.Th("Model value"),
                        html.Th("Theta, $ a day"),
                    ],
                ),
            ),
            html.Tbody(
                [
                    _aging_bucket_row(total, aging.windows)
                    for total in aging.buckets
                ],
            ),
        ],
        className="planning-table",
    )
    calendar_table = html.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Expiry"),
                        html.Th("Calendar days to expiry"),
                        html.Th("Bucket"),
                        html.Th("Legs"),
                        html.Th("Contracts"),
                        html.Th("Model value"),
                        html.Th("Theta, $ a day"),
                    ],
                ),
            ),
            html.Tbody(
                [
                    _aging_calendar_row(entry, aging.windows)
                    for entry in aging.calendar
                ],
            ),
        ],
        className="planning-table",
    )
    return html.Div(
        [
            html.P(
                "Every window comes from ips.yaml: expiry_urgent_days, "
                "expiry_soon_days, and the roll window "
                "(roll_at_months_remaining x roll_review_buffer). "
                "The two roll buckets use the roll status table's own "
                "window. Every figure is calendar days to expiry. "
                "The roll window is set in months before each leg's expiry, "
                "so its day ranges are approximate.",
                className="plain-language",
            ),
            html.P(
                "Value and Theta/day are the NET mark and daily bleed of "
                "every leg in the row — what unwinding it realises today. "
                "When a row mixes a long and a short leg, an 'L · S' line "
                "underneath shows the gross sides that produced the net, "
                "so a row highlighted amber is a real offsetting position "
                "netting to $0 — not an empty one (#334).",
                className="plain-language",
            ),
            bucket_table,
            html.H4("Expiration calendar"),
            html.P(
                "One row per expiry date — how much of the book rolls off "
                "at a time.",
                className="plain-language",
            ),
            calendar_table,
            html.P(MODEL_VALUE_NOTE, className="plain-language"),
        ],
    )


def _render_position_aging_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Component:
    """Render the per-leg expiry buckets and expiration calendar."""
    return _safe_render(
        lambda: with_unpriced_note(
            portfolio,
            "Left out of the buckets and the calendar:",
            lambda: _position_aging_panel_view(
                evaluate_position_aging(portfolio, ips_config),
            ),
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_book_greeks: str,
) -> html.Div:
    """Build the Position Aging panel."""
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(basis_book_greeks)],
                id=SECTION.anchor_id,
            ),
            question_line("When does the book roll off?"),
            html.Div(
                _render_position_aging_panel_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                ),
                id="plan-position-aging-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Position Aging panel's re-render callback."""

    @app.callback(
        Output("plan-position-aging-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_position_aging_panel(_version: int) -> Component:
        return _render_position_aging_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )
