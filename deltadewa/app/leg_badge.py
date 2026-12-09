"""The one badge a leg wears on ``/monitor`` and ``/design`` (#583)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from dash import html

from deltadewa.analysis.roll_planner import leg_action, leg_action_label
from deltadewa.analysis.roll_status import RollVerdict
from deltadewa.analysis.vocabulary import leg_word
from deltadewa.app import format as fmt

if TYPE_CHECKING:
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.ips_config import IpsTriggers

__all__ = ["leg_badge"]


def leg_badge(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
) -> html.Span:
    """Badge a leg with its word, coloured by the plan's action."""
    decided = leg_action(record, ips_triggers=ips_triggers)
    if record.verdict is RollVerdict.EXPIRED:
        modifier = "expired"
    elif decided is None:
        modifier = "excluded"
    else:
        modifier = decided.action.value.lower()
    word = leg_word(
        record,
        leg_action_label(record, ips_triggers=ips_triggers),
    )
    return html.Span(
        fmt.action_lines(word),
        className=f"verdict-badge verdict-badge--{modifier}",
    )
