"""The one sentence that says what the delta-ratio target means (#661).

The trigger measures **net** delta (options and shares together) as a share
of the equity's delta. A reader thinks of the hedge, so the sentence says
both ways round, once: what the book keeps and what the hedge offsets.
The trigger's reason, the queue item that reads it and the digest all print
this function's output, and the registry holds the same template
(``triggers.delta_ratio``) so its length is tested without rendering.

It sits below :mod:`~deltadewa.analysis.sentences`, which imports
``vocabulary``, which imports ``hedge_triggers``: the trigger cannot import
the registry, so the template text lives here and the registry reads it.
"""

from __future__ import annotations

from typing import Final

from deltadewa.formatters.values import format_pct, format_pp

__all__ = ["DELTA_RATIO_TEMPLATE", "delta_ratio_sentence"]

#: ``{net}``, ``{gross}`` and ``{target}`` are percentages, ``{pp}`` a gap.
#: It has no full stop: a caller adds the lines it is read against, in the
#: same sentence, so a surface that prints it twice repeats one sentence.
DELTA_RATIO_TEMPLATE: Final = (
    "The book keeps {net} of the equity's delta (the hedge offsets "
    "{gross}); the target keeps {target}, so the deviation is {pp} from "
    "target"
)


def delta_ratio_sentence(*, net_pct: float, target_pct: float) -> str:
    """Say what net delta is, what the target is and the gap between them.

    Args:
        net_pct: Net delta as a percent of the equity's delta.
        target_pct: ``triggers.target_delta_ratio_pct``.

    """
    return DELTA_RATIO_TEMPLATE.format(
        net=format_pct(net_pct, of=None),
        gross=format_pct(100.0 - net_pct, of=None),
        target=format_pct(target_pct, of=None),
        pp=format_pp(net_pct - target_pct),
    )
