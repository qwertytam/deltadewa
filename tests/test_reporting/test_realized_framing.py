"""Digest §4 from the position history (#313).

The section builder chooses what to show; the row builder says it once for
both renderers; and §4 never shows a realized figure the history cannot
support (no figure from one mark, no start date it does not have).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from deltadewa.portfolio.history import (
    CloseReason,
    FillKind,
    PositionHistory,
)
from deltadewa.reporting.program_report import (
    RealizedCarrySection,
    RealizedStatus,
    ReturnFramingSection,
    build_realized_carry_section,
    realized_framing_rows,
)
from tests.history_builders import at, fill, leg, mark

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)


def _framing(section: RealizedCarrySection) -> ReturnFramingSection:
    return ReturnFramingSection(
        carry_drag_annual_pct=1.15,
        weekly_carry_cost=1400.0,
        elapsed_days=7,
        cumulative_carry_cost=2800.0,
        cumulative_since=date(2026, 7, 1),
        premium_paid_point_in_time=300_000.0,
        realized=section,
    )


def _three_marks(*, fees: float | None = 0.0) -> PositionHistory:
    return PositionHistory(
        recorded_fills=(
            fill(FillKind.OPEN, "b", 5, 4.0, day=D1, fees=fees),
            fill(
                FillKind.CLOSE,
                "a",
                -10,
                9.0,
                day=D2,
                reason=CloseReason.MONETIZATION,
            ),
        ),
        marks=(
            mark(D0, (leg("a", 10, 10.0),), is_opening=True),
            mark(D1, (leg("a", 10, 9.5), leg("b", 5, 4.0))),
            mark(D2, (leg("b", 5, 3.0),), spot=4500.0),
        ),
    )


class TestAMarkThatLeftALotOut:
    """An amount measured to or from it is over part of the book."""

    @staticmethod
    def _framed(*, at_start: bool) -> tuple[dict[str, str], list[str]]:
        unpriced = replace(
            leg("b", 5, 4.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        whole = (leg("a", 10, 10.0), leg("b", 5, 4.0))
        partial = (leg("a", 10, 10.0), unpriced)
        history = PositionHistory(
            marks=(
                mark(D0, partial if at_start else whole, is_opening=True),
                mark(D1, whole if at_start else partial),
            ),
        )
        section = build_realized_carry_section(
            history,
            feed_down_after_sessions=3,
        )
        rows, notes = realized_framing_rows(_framing(section))
        return dict(rows), notes

    @pytest.mark.parametrize("at_start", [True, False])
    def test_no_carry_amount_is_printed(self, at_start: bool) -> None:
        rows, notes = self._framed(at_start=at_start)

        realized = [v for k, v in rows.items() if k.startswith("Realized")]
        assert realized
        assert set(realized) == {"not measured"}
        after = next(v for k, v in rows.items() if k.startswith("After-hedge"))
        assert after == "not measured"
        before = next(v for k, v in rows.items() if k.startswith("Before-"))
        assert before != "not measured"
        assert any("not priced at the" in note for note in notes)

    def test_the_opening_value_is_not_stated_from_part_of_the_book(
        self,
    ) -> None:
        _, notes = self._framed(at_start=True)

        (carried,) = [n for n in notes if n.startswith("No position history")]
        assert "its value is not measured" in carried
        assert "$" not in carried


class TestAStaleEndMark:
    """A6: a mark on last good prices is a mark, and the reader is told."""

    @staticmethod
    def _notes(sessions_behind: int, *, limit: int | None) -> list[str]:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(
                    D1,
                    (leg("a", 10, 9.5),),
                    sessions_behind=sessions_behind,
                ),
            ),
        )
        section = build_realized_carry_section(
            history,
            feed_down_after_sessions=limit,
        )
        _, notes = realized_framing_rows(_framing(section))
        return [note for note in notes if "marked on prices" in note]

    def test_past_the_limit_it_is_said(self) -> None:
        assert self._notes(5, limit=3) == [
            f"On {D1} the book was marked on prices 5 sessions old.",
        ]

    @pytest.mark.parametrize(("behind", "limit"), [(3, 3), (0, 3), (5, None)])
    def test_within_the_limit_or_without_one_it_is_not(
        self,
        behind: int,
        limit: int | None,
    ) -> None:
        assert self._notes(behind, limit=limit) == []


class TestSection:
    """Which spans are shown, and when there is nothing to show."""

    def test_not_started(self) -> None:
        """No marks: nothing measured, no start date claimed."""
        section = build_realized_carry_section(
            PositionHistory(), feed_down_after_sessions=3
        )
        assert section.status is RealizedStatus.NOT_STARTED
        assert section.history_start is None

    def test_one_mark(self) -> None:
        """One mark is a start date and an opening value, not a carry."""
        history = PositionHistory(
            marks=(mark(D0, (leg("a", 10, 10.0),), is_opening=True),),
        )
        section = build_realized_carry_section(
            history, feed_down_after_sessions=3
        )
        assert section.status is RealizedStatus.ONE_MARK
        assert section.history_start == D0
        assert section.opening_value == pytest.approx(10_000.0)
        assert section.inception is None

    def test_two_marks_have_no_separate_latest(self) -> None:
        """When the latest period is the whole history, it is shown once."""
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0),)),
            ),
        )
        section = build_realized_carry_section(
            history, feed_down_after_sessions=3
        )
        assert section.status is RealizedStatus.MEASURED
        assert section.inception is not None
        assert section.latest is None

    def test_three_marks(self) -> None:
        """Since inception, plus the latest period, plus the hedged return."""
        section = build_realized_carry_section(
            _three_marks(), feed_down_after_sessions=3
        )
        assert section.inception is not None
        assert section.latest is not None
        assert (section.latest.start, section.latest.end) == (D1, D2)
        assert section.inception_return is not None
        assert section.inception_return.before_hedge_pct == pytest.approx(
            -10.0,
        )
        # Net carry: 10,500 gross less 9,000 monetized = 1,500 on 5,000,000.
        assert section.inception_return.after_hedge_pct == pytest.approx(
            -10.03,
        )


class TestRows:
    """What §4 says, built once for both formats."""

    def test_measured_rows_and_notes(self) -> None:
        """Theta is relabelled as theta, and the start is stated."""
        rows, notes = realized_framing_rows(
            _framing(
                build_realized_carry_section(
                    _three_marks(), feed_down_after_sessions=3
                )
            ),
        )
        labels = [label for label, _ in rows]
        assert labels[:3] == [
            "Theta carry drag (annual, model)",
            "Theta carry this period (model)",
            "Theta carry since 2026-07-01 (model)",
        ]
        assert "Realized carry since 2026-11-07, gross" in labels
        assert "Realized carry since 2026-11-07, net of monetization" in labels
        assert "Realized carry 2026-11-14 to 2026-11-21, gross" in labels
        assert "After-hedge return since 2026-11-07" in labels
        assert notes[0] == (
            "No position history before 2026-11-07. The book held then is "
            "carried in at its model mark of $10,000."
        )
        assert any("will not agree" in note for note in notes)

    def test_figures(self) -> None:
        """V0 10,000 + P 2,000 - R_routine 0 - V1 1,500 = 10,500 gross."""
        rows = dict(
            realized_framing_rows(
                _framing(
                    build_realized_carry_section(
                        _three_marks(), feed_down_after_sessions=3
                    )
                ),
            )[0],
        )
        gross = rows["Realized carry since 2026-11-07, gross"]
        assert gross.startswith("$10,500 (")
        assert rows["Before-hedge return since 2026-11-07"] == "-10.00%"

    def test_breaks_are_listed_then_counted(self) -> None:
        """More than five reasons: five named, the rest counted."""
        opens = tuple(
            fill(FillKind.OPEN, f"x{i}", 1, 1.0, day=D1, fees=None)
            for i in range(7)
        )
        history = PositionHistory(
            recorded_fills=opens,
            marks=(
                mark(D0, is_opening=True),
                mark(D1, tuple(leg(f"x{i}", 1, 1.0) for i in range(7))),
            ),
        )
        _, notes = realized_framing_rows(
            _framing(
                build_realized_carry_section(
                    history, feed_down_after_sessions=3
                )
            ),
        )
        assert any("(7 reason(s))" in note for note in notes)
        assert sum(note.startswith("- OPEN") for note in notes) == 5
        assert any("and 2 more" in note for note in notes)

    def test_a_break_only_the_latest_period_has_is_named(self) -> None:
        """Found auditing the trade forms (#446): the digest read clean.

        A trade dated in a period but recorded after the mark that ended it
        breaks the *next* period's lot rule only. The span since
        inception is exact, so §4 printed no reason beside a latest-period
        figure that ``history_cli status`` called not reconcilable.
        """
        late = fill(
            FillKind.OPEN,
            "b",
            5,
            4.0,
            day=date(2026, 11, 13),
            fees=0.0,
            recorded_at=at(D2, 6),
        )
        history = PositionHistory(
            recorded_fills=(late,),
            marks=(
                mark(D0, is_opening=True),
                mark(D1, (leg("b", 5, 4.0),)),
                mark(D2, (leg("b", 5, 3.0),)),
            ),
        )
        section = build_realized_carry_section(
            history, feed_down_after_sessions=3
        )
        assert section.inception is not None
        assert section.inception.reconcilable
        assert section.latest is not None
        assert not section.latest.reconcilable

        _, notes = realized_framing_rows(_framing(section))

        assert any(
            "From 2026-11-14 to 2026-11-21" in note
            and "1 further reason(s)" in note
            for note in notes
        )
        assert any("was recorded after the 2026-11-14 mark" in n for n in notes)

    def test_a_reason_already_listed_since_inception_is_not_repeated(
        self,
    ) -> None:
        """An uncaptured fee in the latest period is in both spans' lists."""
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "b", 5, 4.0, day=D2, fees=None),
            ),
            marks=(
                mark(D0, is_opening=True),
                mark(D1),
                mark(D2, (leg("b", 5, 3.0),)),
            ),
        )
        section = build_realized_carry_section(
            history, feed_down_after_sessions=3
        )
        assert section.latest is not None
        assert not section.latest.reconcilable

        _, notes = realized_framing_rows(_framing(section))

        assert any("(1 reason(s))" in note for note in notes)
        assert not any("further reason(s)" in note for note in notes)

    def test_one_mark_shows_no_figure(self) -> None:
        """No zero, no dash: it says why there is no figure yet."""
        history = PositionHistory(marks=(mark(D0, is_opening=True),))
        rows = dict(
            realized_framing_rows(
                _framing(
                    build_realized_carry_section(
                        history, feed_down_after_sessions=3
                    )
                ),
            )[0],
        )
        assert rows["Realized carry"] == (
            "not yet measurable (one mark, 2026-11-07)"
        )

    def test_mark_note_and_unreadable(self) -> None:
        """A missing mark and an unreadable history are both said aloud."""
        section = RealizedCarrySection(
            status=RealizedStatus.UNREADABLE,
            error="events.jsonl:3: malformed",
            mark_note="no mark taken — the mark step failed: boom",
        )
        rows, notes = realized_framing_rows(_framing(section))
        assert dict(rows)["Realized carry"] == "not measured"
        assert notes == [
            "The position history could not be read: events.jsonl:3: malformed",
            "This week: no mark taken — the mark step failed: boom.",
        ]
