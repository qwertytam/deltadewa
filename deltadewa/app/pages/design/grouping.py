"""The `/design` Positions table's grouping controls (#565).

A spread already held can be given a structure tag, so the Roll form offers
it as one structure and the Roll plan nets it. Nothing is traded: no cash
moves and no lot's contract, quantity or entry data changes.

Both forms are ``trades``' review-then-confirm shape. The lots are picked
with the tick boxes ``book`` draws in each Positions row; what a form means
is ``trade_entry``'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from dash import ALL, Input, State, ctx, dcc, html

from deltadewa.app import trade_entry as te

from .book import GROUP_SELECT
from .trades import TradeForm, Wiring, confirm_row, register_form

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.app.factory import ProgramDashApp

GROUP: Final = TradeForm(
    prefix="group",
    parse=lambda raw, _today: te.parse_group(raw),
    review=lambda entry, held, _today, _mark: te.review_group(entry, held),
    record=te.record_group,
)
UNGROUP: Final = TradeForm(
    prefix="ungroup",
    parse=lambda raw, _today: te.parse_ungroup(raw),
    review=lambda entry, held, _today, _mark: te.review_ungroup(entry, held),
    record=te.record_ungroup,
)


def _group_fields() -> Component:
    return html.Fieldset(
        [
            html.Div(
                [
                    html.Label("Structure tag"),
                    dcc.Input(id="group-tag", type="text"),
                    html.Small(
                        "A name for the spread, such as the tranche's.",
                        className="field-hint",
                    ),
                ],
                className="editor-field",
            ),
            html.Button(
                "Review grouping",
                id="group-review",
                className="btn btn-primary",
            ),
        ],
        className="editor-form",
    )


def layout() -> html.Div:
    """Build the grouping block shown under the Positions table."""
    return html.Div(
        [
            html.H4("Group lots into a structure", id="section-group"),
            html.P(
                "Legs of a spread that share a tag roll as one: the Roll "
                "form offers them together and the Roll plan nets their "
                "cost. Tick the lots above. Nothing is traded. Never Remove "
                "and re-add a lot to tag it.",
                className="plain-language",
            ),
            html.Div(_group_fields(), id="group-fields"),
            html.Div(id="group-status"),
            confirm_row("group", "grouping"),
            dcc.Store(id="group-pending", data=None),
            html.Div(id="ungroup-fields"),
            html.Button(
                "Review ungrouping",
                id="ungroup-review",
                className="btn btn-secondary",
            ),
            html.Div(id="ungroup-status"),
            confirm_row("ungroup", "ungrouping"),
            dcc.Store(id="ungroup-pending", data=None),
        ],
        className="trade-form",
    )


def _ticked(states: list[dict[str, Any]]) -> list[str]:
    """Return the lots whose box is ticked, from the states Dash passes."""
    return [item["id"]["lot"] for item in states if item.get("value")]


def _group_raw(values: tuple[object, ...]) -> dict[str, Any]:
    return {"tag": values[0], "selected": _ticked(ctx.states_list[1])}


def _ungroup_raw(_values: tuple[object, ...]) -> dict[str, Any]:
    return {"selected": _ticked(ctx.states_list[0])}


def register(app: ProgramDashApp) -> None:
    """Wire the grouping forms' callbacks."""
    boxes = {"type": GROUP_SELECT, "lot": ALL}
    register_form(
        app,
        GROUP,
        Wiring(
            states=[State("group-tag", "value"), State(boxes, "value")],
            read_raw=_group_raw,
            edit_inputs=[
                Input("group-tag", "value"),
                Input(boxes, "value"),
            ],
            rebuild=_group_fields,
        ),
    )
    register_form(
        app,
        UNGROUP,
        Wiring(
            states=[State(boxes, "value")],
            read_raw=_ungroup_raw,
            edit_inputs=[Input(boxes, "value")],
            rebuild=html.Div,
        ),
    )
