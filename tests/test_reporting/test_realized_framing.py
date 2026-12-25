"""Digest §4 from the position history (#313).

The section builder chooses what to show; the row builder says it once for
both renderers; and §4 never shows a realized figure the history cannot
support (no figure from one mark, no start date it does not have).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from deltadewa.analysis.history_health import (
    HistoryCondition,
    HistoryFinding,
    HistoryHealth,
)
from deltadewa.formatters.values import format_date
from deltadewa.portfolio.history import (
    CloseReason,
    FillKind,
    PositionHistory,
)
from deltadewa.reporting.program_cost import CLEAN_SPAN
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
SAID0, SAID1 = format_date(D0), format_date(D1)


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
            f"On {SAID1} the book was marked on prices 5 sessions old.",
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
            "Theta carry since 1 Jul 2026 (model)",
        ]
        assert "Realized carry since 7 Nov 2026, gross" in labels
        assert "Realized carry since 7 Nov 2026, net of monetization" in labels
        assert "Realized carry 14 Nov 2026 to 21 Nov 2026, gross" in labels
        assert (
            "After-hedge return since 7 Nov 2026 (of starting portfolio value)"
            in labels
        )
        assert notes[0] == (
            "No position history before 7 Nov 2026. The book held then is "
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
        gross = rows["Realized carry since 7 Nov 2026, gross"]
        assert gross.startswith("$10,500 (")
        assert (
            rows[
                "Before-hedge return since 7 Nov 2026 (the index's price alone)"
            ]
            == "-10.00%"
        )

    def test_every_reason_is_listed_grouped_by_kind(self) -> None:
        """Seven reasons: all seven named under one heading, none counted."""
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
        assert any("(7 reasons)" in note for note in notes)
        assert "A price or fee not captured (7):" in notes
        assert sum(note.startswith("- OPEN") for note in notes) == 7
        assert not any("more" in note for note in notes)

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
            "From 14 Nov 2026 to 21 Nov 2026" in note
            and "1 further reason" in note
            for note in notes
        )
        assert any(
            "was recorded after the 14 Nov 2026 mark" in n for n in notes
        )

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

        assert any("(1 reason)" in note for note in notes)
        assert not any("further reason" in note for note in notes)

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
            "not yet measurable (one mark, 7 Nov 2026)"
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


def _section_notes(
    history: PositionHistory,
    *,
    health: HistoryHealth | None = None,
    budget_pct: float | None = 1.0,
) -> tuple[dict[str, str], list[str]]:
    section = build_realized_carry_section(
        history,
        feed_down_after_sessions=3,
        budget_pct=budget_pct,
        health=health,
    )
    rows, notes = realized_framing_rows(_framing(section))
    return dict(rows), notes


def _two_marks(
    *,
    sessions_behind: int | None = None,
    start_origin: str = "FETCHED",
    end_origin: str = "FETCHED",
    end: date = D1,
) -> PositionHistory:
    return PositionHistory(
        marks=(
            mark(
                D0,
                (leg("a", 10, 10.0, origin=start_origin),),
                is_opening=True,
            ),
            mark(
                end,
                (leg("a", 10, 9.5, origin=end_origin),),
                sessions_behind=sessions_behind,
            ),
        ),
    )


class TestAClosingMarkThatIsNotFromToday:
    """The closing mark's age is said whenever it is not zero (#488)."""

    def test_one_session_old_is_said_inside_the_limit(self) -> None:
        _, notes = _section_notes(_two_marks(sessions_behind=2))

        assert (
            f"The {SAID1} mark was priced on a close 2 sessions old." in notes
        )

    def test_a_close_from_the_session_itself_says_nothing(self) -> None:
        _, notes = _section_notes(_two_marks(sessions_behind=0))

        assert not any("priced on a close" in n for n in notes)


class TestTheStartMarksOfThePeriodsShown:
    """#572: a stale V0 does not read the same as a current one."""

    def test_the_latest_periods_start_and_the_spans_are_both_said(
        self,
    ) -> None:
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    sessions_behind=2,
                ),
                mark(D1, (leg("a", 10, 9.0),), sessions_behind=4),
                mark(D2, (leg("a", 10, 8.0),), sessions_behind=0),
            ),
        )

        _, notes = _section_notes(history)

        aged = [n for n in notes if "sessions old" in n]
        assert aged == [
            f"The {SAID0} mark was priced on a close 2 sessions old.",
            f"On {SAID1} the book was marked on prices 4 sessions old.",
        ]


class TestTheCleanLine:
    """#488: a span that ties says so, and only when it was checked."""

    def test_it_is_said_when_the_history_was_checked_and_ties(self) -> None:
        _, notes = _section_notes(
            _two_marks(),
            health=HistoryHealth(findings=()),
        )

        assert CLEAN_SPAN in notes

    def test_it_is_not_said_when_the_lots_were_not_checked(self) -> None:
        _, notes = _section_notes(_two_marks(), health=None)

        assert CLEAN_SPAN not in notes
        assert "The lots held were not checked against the history." in notes

    def test_a_lot_the_history_cannot_explain_is_listed_not_cleaned(
        self,
    ) -> None:
        """A kept-and-flagged change is a §4 problem, not reconcilable."""
        finding = HistoryFinding(
            HistoryCondition.UNEXPLAINED,
            "2026-11-14 mark: lot x1 — the history implies 0 contracts",
        )

        _, notes = _section_notes(
            _two_marks(),
            health=HistoryHealth(findings=(finding,)),
        )

        assert CLEAN_SPAN not in notes
        assert any(finding.detail in n for n in notes)

    @pytest.mark.parametrize(
        "condition",
        [
            HistoryCondition.LOST,
            HistoryCondition.NO_MARK,
            HistoryCondition.UNREADABLE,
            HistoryCondition.DUPLICATE,
        ],
    )
    def test_a_damaged_history_is_not_called_clean(
        self,
        condition: HistoryCondition,
    ) -> None:
        health = HistoryHealth(findings=(HistoryFinding(condition, "x"),))

        _, notes = _section_notes(_two_marks(), health=health)

        assert CLEAN_SPAN not in notes
        assert any("found damage to the history files" in n for n in notes)

    def test_an_unchecked_loss_is_said_and_not_called_damage(self) -> None:
        """#602/#608: unknown is not whole, and it is not damage either."""
        health = HistoryHealth(
            findings=(
                HistoryFinding(
                    HistoryCondition.LOSS_UNCHECKED,
                    "cannot check for lost records: no readable snapshot",
                ),
            ),
        )

        _, notes = _section_notes(_two_marks(), health=health)

        assert CLEAN_SPAN not in notes
        assert "Cannot check for lost records: no readable snapshot." in notes
        assert not any("damage" in n for n in notes)

    def test_a_break_in_the_span_is_not_called_clean(self) -> None:
        _, notes = _section_notes(
            _three_marks(fees=None),
            health=HistoryHealth(findings=()),
        )

        assert CLEAN_SPAN not in notes

    def test_a_repricing_does_not_stop_it_and_is_named_beside_it(self) -> None:
        _, notes = _section_notes(
            _two_marks(start_origin="FILL", end_origin="FETCHED"),
            health=HistoryHealth(findings=()),
        )

        assert CLEAN_SPAN in notes
        assert any("1 re-pricing in this span" in n for n in notes)
        assert any("its IV changed source" in n for n in notes)


class TestTheGaugeBeforeAndAfterAYear:
    """#447: realized carry beside the budget, ungraded until a year."""

    def test_a_few_weeks_are_not_read_against_an_annual_budget(self) -> None:
        _, notes = _section_notes(_two_marks())

        (gauge,) = [n for n in notes if n.startswith("Not checked yet")]
        assert gauge.startswith("Not checked yet: against the annual carry")
        assert "7 days" in gauge
        assert "the budget's one grade" in gauge

    def test_after_a_year_it_reads_within_or_over(self) -> None:
        year = D0 + timedelta(days=365)

        _, within = _section_notes(_two_marks(end=year), budget_pct=1.0)
        _, over = _section_notes(_two_marks(end=year), budget_pct=0.001)

        assert any(
            n.startswith("Against the annual carry budget of 1.00%")
            for n in within
        )
        assert any(": within it." in n for n in within)
        assert any(": over it." in n for n in over)

    def test_an_unreconciled_year_is_not_graded(self) -> None:
        year = D0 + timedelta(days=365)
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "b", 1, 1.0, day=D1, fees=None),
            ),
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(year, (leg("a", 10, 9.5), leg("b", 1, 1.0))),
            ),
        )

        _, notes = _section_notes(history)

        assert any(
            "not checked, because the figure is not reconciled" in n
            for n in notes
        )

    def test_without_a_policy_there_is_no_gauge_sentence(self) -> None:
        _, notes = _section_notes(_two_marks(), budget_pct=None)

        assert not any(n.startswith("Against the") for n in notes)


class TestEveryRepricingIsListed:
    def test_a_flip_and_back_is_two_lines_beside_the_figure(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0, origin="FETCHED"),)),
                mark(D2, (leg("a", 10, 8.0, origin="FILL"),)),
            ),
        )

        _, notes = _section_notes(history)

        assert any("2 re-pricings in this span" in n for n in notes)
        assert sum("its IV changed source" in n for n in notes) == 2


class TestAPeriodInsideTheSpan:
    """A re-dated fill leaves the span tied and one of its periods not."""

    @staticmethod
    def _history() -> PositionHistory:
        late = fill(
            FillKind.OPEN,
            "b",
            5,
            4.0,
            day=date(2026, 11, 10),
            fees=0.0,
            recorded_at=at(date(2026, 11, 15), 6),
        )
        d3 = D2 + timedelta(days=7)
        return PositionHistory(
            recorded_fills=(late,),
            marks=(
                mark(D0, is_opening=True),
                mark(D1, (leg("b", 5, 4.0),)),
                mark(D2, (leg("b", 5, 3.5),)),
                mark(d3, (leg("b", 5, 3.0),)),
            ),
        )

    def test_it_is_named_and_the_clean_line_is_not_said(self) -> None:
        _, notes = _section_notes(
            self._history(),
            health=HistoryHealth(findings=()),
        )

        assert any(
            n.startswith("From 7 Nov 2026 to 14 Nov 2026") for n in notes
        )
        assert CLEAN_SPAN not in notes


class TestADamagedHistory:
    def test_it_is_said_and_pointed_at_the_queue(self) -> None:
        health = HistoryHealth(
            findings=(HistoryFinding(HistoryCondition.LOST, "x"),),
        )

        _, notes = _section_notes(_two_marks(), health=health)

        assert any("found damage to the history files" in n for n in notes)


class TestWhenOnlyTimeMoved:
    """#672: two marks on one close, nothing traded, agree with the model."""

    CLOSE = date(2026, 11, 6)

    def _notes(self, *, second_close: date) -> list[str]:
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    priced_session=self.CLOSE,
                ),
                mark(
                    D1,
                    (leg("a", 10, 9.5),),
                    priced_session=second_close,
                ),
            ),
        )
        section = build_realized_carry_section(
            history,
            feed_down_after_sessions=3,
        )
        return realized_framing_rows(_framing(section))[1]

    def test_it_says_why_the_two_are_one(self) -> None:
        notes = self._notes(second_close=self.CLOSE)

        said = " ".join(notes)
        assert "will not agree" not in said
        assert "They should agree" in said
        assert f"priced on the {format_date(self.CLOSE)} close" in said
        assert "only time moved" in said

    def test_a_new_close_keeps_the_difference(self) -> None:
        notes = self._notes(second_close=D1)

        said = " ".join(notes)
        assert "will not agree" in said
        assert "only time moved" not in said
