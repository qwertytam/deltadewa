"""The five headline numbers (9c.5, B5): what each says, and when it cannot.

Invented book: a held put spread's long leg and underlying, priced on the test
feed.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.history_health import HistoryHealth
from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.app.factory import create_app
from deltadewa.app.pages import monitor
from deltadewa.clock import program_now, program_trading_date
from deltadewa.reporting import headline_numbers as module
from deltadewa.reporting.headline_numbers import (
    build_headline_numbers,
    valuation_day_line,
)
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.program_report import (
    RealizedCarrySection,
    ReturnFramingSection,
    build_realized_carry_section,
    realized_framing_rows,
)
from deltadewa.reporting.weekly_report import build_and_render
from tests.feed_fixtures import (
    STRIKES,
    book_record,
    feed_ips,
    load_state,
    make_provider,
    write_book,
)
from tests.history_builders import leg, mark
from tests.layout_helpers import collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.reporting.headline_numbers import HeadlineNumber
    from deltadewa.state import ProgramState

_KEYS = [
    "hedge-gain",
    "offset-ratio",
    "annual-carry",
    "realized-cost",
    "next-roll",
]


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _readings(state: ProgramState) -> PageReadings:
    ips = state.ips_config
    assert ips is not None
    return PageReadings(
        state,
        ips,
        market_env=lambda: assess_market_environment(
            make_provider(),
            ips.market_environment,
        ),
        as_of=program_trading_date(ips.program.timezone).date(),
        now=program_now(ips.program.timezone),
    )


def _numbers(state: ProgramState) -> dict[str, str]:
    ips = state.ips_config
    assert ips is not None
    built = build_headline_numbers(_readings(state))
    assert [number.key for number in built] == _KEYS
    return {number.key: number.value for number in built}


def _state(
    tmp_path: Path, strikes: tuple[float, ...] = STRIKES
) -> ProgramState:
    write_book(tmp_path, book_record(strikes))
    return load_state(tmp_path, feed_ips(tmp_path), make_provider())


class TestTheValuationDay:
    def test_it_names_the_close_and_the_day_counted_from(self) -> None:
        assert valuation_day_line(date(2026, 8, 4), date(2026, 8, 5)) == (
            "Priced on the 4 Aug 2026 close; counted from 5 Aug 2026."
        )

    def test_nothing_priced_says_nothing(self) -> None:
        assert valuation_day_line(None, date(2026, 8, 5)) is None


class TestAPricedBook:
    def test_realized_cost_waits_for_two_marks(self, tmp_path: Path) -> None:
        assert _numbers(_state(tmp_path))["realized-cost"] == (
            "not yet measurable"
        )

    def test_money_leads_with_its_sign(self, tmp_path: Path) -> None:
        values = _numbers(_state(tmp_path))

        assert values["hedge-gain"].startswith(("+$", "-$"))
        assert values["annual-carry"].startswith("$")
        assert values["annual-carry"].endswith(" a year")


class TestOneUnpricedLot:
    """No whole-book figure is read off the lots that remain."""

    def test_nothing_is_measured_from_part_of_the_book(
        self,
        tmp_path: Path,
    ) -> None:
        values = _numbers(_state(tmp_path, (STRIKES[0], 3750.0)))

        for key in _KEYS[:3]:
            assert values[key] == "not measured", key
        # It reads no price today, so a lot unpriced now does not touch it.
        assert values["realized-cost"] == "not yet measurable"
        # Never "none due" or a count: the unpriced lot might be sooner.
        assert values["next-roll"] in {"not measured", "now"}


class TestARaise:
    def test_one_number_failing_leaves_the_rest(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path)

        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic"
            raise RuntimeError(msg)

        monkeypatch.setattr(module, "cost_since_inception", boom)

        values = _numbers(state)

        assert values["realized-cost"] == "not measured"
        assert values["hedge-gain"] != "not measured"


def _numbers_in_full(state: ProgramState) -> dict[str, HeadlineNumber]:
    ips = state.ips_config
    assert ips is not None
    built = build_headline_numbers(_readings(state))
    return {number.key: number for number in built}


def _mark_twice(
    state: ProgramState,
    *,
    start_origin: str = "FETCHED",
    end_origin: str = "FETCHED",
    end_behind: int | None = None,
) -> None:
    store = state.history
    assert store is not None
    store.append_mark(
        mark(
            date(2026, 11, 7),
            (leg("a", 10, 10.0, origin=start_origin),),
            is_opening=True,
        ),
    )
    store.append_mark(
        mark(
            date(2026, 11, 14),
            (leg("a", 10, 8.0, origin=end_origin),),
            sessions_behind=end_behind,
        ),
    )


class TestTheRealizedCostIsOneFigureEverywhere:
    """9d.4: the headline and section 4 read the same ``CostLines``.

    The first agreement test the program has had for this figure: one
    history, one instant, the surfaces that print it.
    """

    @staticmethod
    def _section(state: ProgramState) -> RealizedCarrySection:
        ips = state.ips_config
        assert ips is not None
        assert state.history is not None
        return build_realized_carry_section(
            state.history.load(),
            feed_down_after_sessions=3,
            budget_pct=ips.budget.annual_carry_pct,
            health=HistoryHealth(findings=()),
        )

    def test_the_measured_value_is_asserted(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        _mark_twice(state)

        number = _numbers_in_full(state)["realized-cost"]

        assert number.value == "$2,000"
        assert number.note is not None
        assert number.note.startswith(
            "Since 7 Nov 2026, to the 14 Nov 2026 weekly mark: the hedge's "
            "value lost between weekly marks",
        )

    def test_section_four_says_the_same_figure_note_and_detail(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        _mark_twice(state, start_origin="FILL")

        number = _numbers_in_full(state)["realized-cost"]
        section = self._section(state)
        assert section.lines is not None
        rows, notes = realized_framing_rows(
            ReturnFramingSection(
                carry_drag_annual_pct=1.0,
                realized=section,
            ),
        )

        assert number.value == section.lines.figure
        assert number.note == section.lines.note
        assert number.detail == section.lines.detail
        gross = dict(rows)["Realized carry since 7 Nov 2026, gross"]
        assert gross.startswith(number.value)
        assert all(f"- {line}" in notes for line in section.lines.repricings)

    def test_a_repricing_is_said_beside_the_figure(
        self, tmp_path: Path
    ) -> None:
        state = _state(tmp_path)
        _mark_twice(state, start_origin="FILL", end_origin="FETCHED")

        number = _numbers_in_full(state)["realized-cost"]

        assert number.note is not None
        assert "Includes a re-pricing:" in number.note
        assert "its fill price to the feed" in number.note
        assert any("IV changed source" in line for line in number.detail)

    def test_a_mark_past_the_policys_limit_is_said_beside_the_figure(
        self,
        tmp_path: Path,
    ) -> None:
        """#572: the limit is the IPS's, passed through by the headline."""
        state = _state(tmp_path)
        assert state.ips_config is not None
        limit = state.ips_config.pricing_feed.feed_down_after_sessions
        _mark_twice(state, end_behind=limit + 1)

        number = _numbers_in_full(state)["realized-cost"]

        assert number.note is not None
        assert (
            f"The 14 Nov 2026 mark was priced {limit + 1} sessions old, past "
            f"the limit of {limit} sessions" in number.note
        )

    def test_a_lot_unpriced_today_does_not_unmeasure_it(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, (STRIKES[0], 3750.0))
        _mark_twice(state)

        assert _numbers_in_full(state)["realized-cost"].value == "$2,000"


class TestThePageAndTheDigestNameOneValuationDay:
    """#657: one book at one instant, one close and one day counted from."""

    def test_the_two_surfaces_print_the_same_line(self, tmp_path: Path) -> None:
        state = _state(tmp_path)
        ips = state.ips_config
        assert ips is not None
        today = program_trading_date(ips.program.timezone).date()
        expected = valuation_day_line(state.resolution.priced_session, today)
        assert expected is not None

        app = create_app(
            state=state,
            market_data=make_provider(),
            ips_config=ips,
        )
        page = collect_text(monitor.render(app))
        digest = build_and_render(
            state=state,
            ips_config=ips,
            as_of=today,
            period_label="week",
            export_dir=tmp_path,
        ).report_markdown

        assert expected in page
        assert digest is not None
        assert expected in digest
