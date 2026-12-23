"""Tests for deltadewa.formatters.chart_text (#630)."""

from __future__ import annotations

import math
from itertools import pairwise
from pathlib import Path

import pytest

from deltadewa.formatters.chart_text import (
    fraction_text,
    fraction_ticks,
    hover_template,
    money_ticks,
    multiple_ticks,
    nice_ticks,
)


class TestNiceTicks:
    def test_round_steps_inside_the_range(self) -> None:
        ticks = nice_ticks(-1_480_000.0, 520_000.0)

        assert ticks[0] >= -1_480_000.0
        assert ticks[-1] <= 520_000.0
        steps = {round(b - a) for a, b in pairwise(ticks)}
        assert len(steps) == 1

    def test_a_point_is_one_tick(self) -> None:
        assert nice_ticks(3.0, 3.0) == [3.0]

    def test_a_non_finite_end_is_no_ticks(self) -> None:
        assert nice_ticks(math.nan, 1.0) == []
        assert nice_ticks(0.0, math.inf) == []

    def test_ends_may_come_in_either_order(self) -> None:
        assert nice_ticks(10.0, 0.0) == nice_ticks(0.0, 10.0)

    def test_no_negative_zero(self) -> None:
        assert all(
            math.copysign(1.0, t) > 0 for t in nice_ticks(-1.0, 1.0) if t == 0
        )


class TestMoneyTicks:
    def test_the_prefix_is_k_m_b_never_si_g(self) -> None:
        _, text = money_ticks([0.0, 3_000_000_000.0])

        assert any(t.endswith("B") for t in text)
        assert not any("G" in t for t in text)

    def test_zero_is_a_plain_zero(self) -> None:
        _, text = money_ticks([-5.0, 5.0])

        assert "$0" in text

    def test_nothing_drawn_is_no_ticks(self) -> None:
        assert money_ticks([None, math.nan]) == ([], [])


class TestFractionTicks:
    def test_a_probability_axis(self) -> None:
        vals, text = fraction_ticks([0.0, 1.0])

        assert vals[0] == pytest.approx(0.0)
        assert text[0] == "0%"
        assert text[-1] == "100%"

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            ([0.15, 0.2], ["15%", "20%"]),
            ([0.175, 0.185], ["17.5%", "18.5%"]),
        ],
    )
    def test_places_grow_only_until_ticks_differ(
        self,
        values: list[float],
        expected: list[str],
    ) -> None:
        assert fraction_text(values) == expected


class TestMultipleTicks:
    def test_the_times_sign(self) -> None:
        _, text = multiple_ticks([0.0, 2.0])

        assert text
        assert all(t.endswith("\u00d7") for t in text)

    def test_places_grow_until_ticks_differ(self) -> None:
        _, text = multiple_ticks([0.0, 0.3])

        assert len(set(text)) == len(text)


class TestHoverTemplate:
    def test_it_names_customdata_slots_and_hides_the_trace_name(self) -> None:
        template = hover_template(("SPX", 0), ("Net P&L", 2))

        assert template == (
            "SPX: %{customdata[0]}<br>Net P&L: %{customdata[2]}<extra></extra>"
        )


class TestNoChartSetsAD3Format:
    """A d3 spec cannot call a Python formatter, so none may come back."""

    _CHARTS = sorted(
        (Path(__file__).parent.parent / "deltadewa" / "visualization").glob(
            "*_plotly.py",
        ),
    )

    def test_the_three_chart_modules_are_found(self) -> None:
        assert len(self._CHARTS) == 3

    @pytest.mark.parametrize("path", _CHARTS, ids=lambda p: p.name)
    def test_no_tick_or_label_format_string(self, path: Path) -> None:
        source = path.read_text(encoding="utf-8")

        for name in ("tickformat", "labelformat", "hoverformat"):
            assert name not in source, f"{path.name} sets {name}"
