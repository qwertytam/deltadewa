"""The crash explorer says the net is unmeasured with no underlying (#591)."""

from __future__ import annotations

from typing import Any

from deltadewa.analysis.monitor_scenario import build_scenario
from deltadewa.app.pages.monitor import (
    _headline_sentence,
    _scenario_numbers,
)
from tests.test_analysis.test_monitor_scenario import (
    _CRASH_PCT,
    _VOL_SHOCK,
    _make_ips_config,
    _make_mixed_leg_book,
)


def _texts(node: Any) -> list[str]:
    """Collect every string in a Dash component tree, titles included."""
    if isinstance(node, str):
        return [node]
    found: list[str] = []
    title = getattr(node, "title", None)
    if isinstance(title, str):
        found.append(title)
    children = getattr(node, "children", None)
    if children is None:
        return found
    if not isinstance(children, (list, tuple)):
        children = [children]
    return found + [text for child in children for text in _texts(child)]


def _result(quantity: float) -> Any:
    return build_scenario(
        _make_mixed_leg_book(),
        _make_ips_config(),
        spot_pct=_CRASH_PCT,
        vol_points=_VOL_SHOCK,
        quantity=quantity,
    )


class TestTheFiguresSayWhatTheyCannot:
    def test_the_net_figure_reads_not_measured(self) -> None:
        text = " | ".join(
            t for part in _scenario_numbers(_result(0.0)) for t in _texts(part)
        )

        assert "not measured" in text
        assert "no underlying to net the hedge against" in text

    def test_the_headline_names_the_gain_and_withholds_the_net(self) -> None:
        sentence = _headline_sentence(_result(0.0), portfolio_beta=1.0)

        text = sentence.children
        assert "the hedge gains" in text
        assert "nets" not in text
        assert "no underlying to net the hedge against" in text

    def test_with_shares_the_headline_still_nets(self) -> None:
        sentence = _headline_sentence(_result(1000.0), portfolio_beta=1.0)

        assert " nets " in sentence.children
        assert "not measured" not in sentence.children
