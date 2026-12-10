"""History health (9d.3, #445): one test per condition and per level.

Every history here is invented, on pinned dates, and written through the
real store to a temporary directory, so the inspection and the grade are
tested together.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.history_health import (
    DAMAGING,
    DEGRADING,
    HistoryCondition,
    assess_history,
)
from deltadewa.analysis.runs import SkippedSnapshot
from deltadewa.history_store import HistoryRecords, HistoryStore
from deltadewa.portfolio.decisions import ReviewRecord
from deltadewa.portfolio.history import EditKind, FillKind
from tests.history_builders import at, edit, fill, leg, mark

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.analysis.history_health import HistoryHealth

OPENED = date(2026, 3, 2)
LIMIT = 10
#: A snapshot that counted nothing, so no file can hold fewer.
NOTHING_COUNTED = HistoryRecords(marks=0, events=0, decisions=0)


def _lot(position_id: str, quantity: int) -> SimpleNamespace:
    """A saved lot as ``reconcile_book`` reads it."""
    return SimpleNamespace(position_id=position_id, quantity=quantity)


def _review() -> ReviewRecord:
    return ReviewRecord(
        review_id="r1",
        reviewed_at=at(OPENED),
        written_by="test",
        dividend_before=0.015,
        dividend_after=0.015,
    )


def _started(store: HistoryStore, *days: date) -> None:
    """Start the history with one lot held, marked on each of *days*."""
    for index, day in enumerate(days):
        store.append_mark(
            mark(day, (leg("A", 2, 50.0),), is_opening=index == 0),
        )


def _assess(
    store: HistoryStore,
    *,
    today: date,
    lots: tuple[SimpleNamespace, ...] = (_lot("A", 2),),
    recorded: HistoryRecords | None = NOTHING_COUNTED,
) -> HistoryHealth:
    return assess_history(
        store.inspect(),
        positions=lots,  # type: ignore[arg-type]  # the two fields read
        recorded=recorded,
        today=today,
        mark_late_after_days=LIMIT,
    )


def _conditions(health: HistoryHealth) -> list[HistoryCondition]:
    return [finding.condition for finding in health.findings]


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    """An empty store in a temporary directory."""
    return HistoryStore(tmp_path / "history")


class TestWholeAndKeptUp:
    def test_a_history_marked_weekly_has_no_finding(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED, date(2026, 3, 9))
        health = _assess(store, today=date(2026, 3, 12))
        assert health.findings == ()
        assert not health.degraded

    def test_a_history_not_started_is_said_and_does_not_degrade(
        self,
        store: HistoryStore,
    ) -> None:
        health = _assess(store, today=OPENED, lots=())
        assert _conditions(health) == [HistoryCondition.NOT_STARTED]
        assert not health.degraded

    def test_a_book_imported_before_init_is_not_started(
        self,
        store: HistoryStore,
    ) -> None:
        """An import is an edit, not a trade: nothing has been lost."""
        store.append_events([edit(EditKind.REPLACE, None, day=OPENED)])
        health = _assess(store, today=OPENED)
        assert _conditions(health) == [HistoryCondition.NOT_STARTED]
        assert not health.degraded


class TestUnreadable:
    def test_a_torn_line_names_its_file_and_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        with store.marks_path.open("a", encoding="utf-8") as handle:
            handle.write('{"kind": "MARK", "mark_d')
        health = _assess(store, today=OPENED)
        assert _conditions(health) == [HistoryCondition.UNREADABLE]
        assert health.findings[0].file == "marks.jsonl"
        assert health.degraded

    def test_an_unreadable_decisions_file_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        store.decisions_path.write_text("not json\n", encoding="utf-8")
        health = _assess(store, today=OPENED)
        assert _conditions(health) == [HistoryCondition.UNREADABLE]
        assert health.findings[0].file == "decisions.jsonl"


class TestLost:
    def test_fewer_records_than_the_snapshot_counted_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED, date(2026, 3, 9))
        recorded = HistoryRecords(marks=3, events=0, decisions=0)
        health = _assess(store, today=date(2026, 3, 12), recorded=recorded)
        assert _conditions(health) == [HistoryCondition.LOST]
        assert health.findings[0].file == "marks.jsonl"
        assert health.degraded

    def test_a_missing_decisions_file_the_snapshot_counted_is_lost(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        recorded = HistoryRecords(marks=1, events=0, decisions=2)
        health = _assess(store, today=OPENED, recorded=recorded)
        assert _conditions(health) == [HistoryCondition.LOST]
        assert health.findings[0].file == "decisions.jsonl"

    @pytest.mark.parametrize(
        ("snapshot_read", "why"),
        [
            (False, "no readable snapshot"),
            (True, "the newest weekly snapshot holds no record counts"),
        ],
    )
    def test_with_no_count_a_loss_is_said_to_be_unchecked(
        self,
        store: HistoryStore,
        snapshot_read: bool,
        why: str,
    ) -> None:
        """#602: never read as nothing lost; said, so no grade moves."""
        _started(store, OPENED)
        health = assess_history(
            store.inspect(),
            positions=(_lot("A", 2),),  # type: ignore[arg-type]
            recorded=None,
            snapshot_read=snapshot_read,
            today=OPENED,
            mark_late_after_days=LIMIT,
        )

        assert _conditions(health) == [HistoryCondition.LOSS_UNCHECKED]
        assert health.findings[0].detail == (
            f"cannot check for lost records: {why}"
        )
        assert not health.degraded
        assert not health.damaged

    def test_every_snapshot_unreadable_and_a_record_file_removed(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        store.append_review(_review())
        store.decisions_path.unlink()
        health = assess_history(
            store.inspect(),
            positions=(_lot("A", 2),),  # type: ignore[arg-type]
            recorded=None,
            today=OPENED,
            mark_late_after_days=LIMIT,
            skipped_snapshots=(SkippedSnapshot("snapshot-a.json", "x"),),
        )

        assert _conditions(health) == [
            HistoryCondition.LOSS_UNCHECKED,
            HistoryCondition.SNAPSHOT_SKIPPED,
        ]

    def test_a_count_not_recorded_is_not_compared(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        recorded = HistoryRecords(marks=None, events=None, decisions=None)
        assert _assess(store, today=OPENED, recorded=recorded).findings == ()

    def test_trades_with_no_mark_have_their_own_word(
        self,
        store: HistoryStore,
    ) -> None:
        store.append_events(
            [fill(FillKind.OPEN, "A", 2, 50.0, day=OPENED)],
        )
        health = _assess(store, today=OPENED)
        assert HistoryCondition.NO_MARK in _conditions(health)
        assert HistoryCondition.LOST not in _conditions(health)
        assert health.degraded
        assert health.damaged


class TestDuplicate:
    def test_one_event_recorded_twice_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        opened = fill(FillKind.OPEN, "B", 1, 40.0, day=OPENED, event_id="e1")
        store.append_events([opened])
        line = store.events_path.read_text(encoding="utf-8")
        store.events_path.write_text(line * 2, encoding="utf-8")
        health = _assess(store, today=OPENED)
        assert HistoryCondition.DUPLICATE in _conditions(health)
        found = next(
            f
            for f in health.findings
            if f.condition is HistoryCondition.DUPLICATE
        )
        assert found.file == "events.jsonl"
        assert "e1" in found.detail
        assert health.degraded

    def test_two_marks_on_one_date_are_a_duplicate_not_unreadable(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        line = store.marks_path.read_text(encoding="utf-8")
        store.marks_path.write_text(line * 2, encoding="utf-8")
        health = _assess(store, today=OPENED)
        assert _conditions(health) == [HistoryCondition.DUPLICATE]
        assert health.findings[0].file == "marks.jsonl"

    def test_one_review_recorded_twice_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        store.append_review(_review())
        line = store.decisions_path.read_text(encoding="utf-8")
        store.decisions_path.write_text(line * 2, encoding="utf-8")
        health = _assess(store, today=OPENED)
        assert _conditions(health) == [HistoryCondition.DUPLICATE]
        assert health.findings[0].file == "decisions.jsonl"


class TestUnexplained:
    def test_a_lot_the_history_does_not_explain_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        health = _assess(store, today=OPENED, lots=(_lot("A", 3),))
        assert _conditions(health) == [HistoryCondition.UNEXPLAINED]
        assert health.degraded


class TestLateAndGap:
    def test_a_mark_exactly_at_the_limit_is_not_late(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        today = date(2026, 3, 12)  # 10 days
        assert _assess(store, today=today).findings == ()

    def test_one_day_past_the_limit_is_late_and_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        health = _assess(store, today=date(2026, 3, 13))  # 11 days
        assert _conditions(health) == [HistoryCondition.MARK_LATE]
        assert health.degraded

    def test_a_past_gap_is_said_and_does_not_degrade(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED, date(2026, 3, 23), date(2026, 3, 30))
        health = _assess(store, today=date(2026, 3, 31))
        assert _conditions(health) == [HistoryCondition.GAP]
        assert "2 Mar 2026" in health.findings[0].detail
        assert not health.degraded

    def test_without_a_policy_lateness_is_not_graded(
        self,
        store: HistoryStore,
    ) -> None:
        """The backup's check runs with no policy; nothing stands in."""
        _started(store, OPENED, date(2026, 3, 30))
        health = assess_history(
            store.inspect(),
            positions=(_lot("A", 2),),  # type: ignore[arg-type]
            recorded=NOTHING_COUNTED,
            today=date(2026, 6, 1),
            mark_late_after_days=None,
        )
        assert health.findings == ()


class TestAPeriodThatDoesNotReconcile:
    """#603: said, with a count and the first few; never a file's fault."""

    @staticmethod
    def _uncaptured_fee(store: HistoryStore, day: date) -> None:
        store.append_fill(
            fill(FillKind.OPEN, f"B{day}", 1, 4.0, day=day, fees=None),
        )

    def test_an_earlier_broken_period_is_found_behind_a_clean_latest(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED, date(2026, 3, 9), date(2026, 3, 16))
        self._uncaptured_fee(store, date(2026, 3, 5))

        health = _assess(store, today=date(2026, 3, 17))

        (found,) = [
            f
            for f in health.findings
            if f.condition is HistoryCondition.PERIOD_NOT_RECONCILED
        ]
        assert found.detail.startswith("1 of 2 periods")
        assert "2 Mar 2026 to 9 Mar 2026" in found.detail
        assert "a price or fee not captured" in found.detail
        assert not found.degrades
        assert not health.damaged

    def test_past_three_the_rest_are_counted(
        self,
        store: HistoryStore,
    ) -> None:
        days = [OPENED + timedelta(weeks=n) for n in range(6)]
        _started(store, *days)
        for day in days[:-1]:
            self._uncaptured_fee(store, day + timedelta(days=3))

        health = _assess(store, today=days[-1])

        (found,) = [
            f
            for f in health.findings
            if f.condition is HistoryCondition.PERIOD_NOT_RECONCILED
        ]
        assert found.detail.startswith("5 of 5 periods")
        assert "and 2 more" in found.detail
        assert f"{days[3]} to {days[4]}" not in found.detail


class TestASnapshotThatCouldNotBeRead:
    """9d.3 (#548): said, never degraded; the week counts as not recorded."""

    def test_each_skipped_file_is_said_and_none_degrades(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        health = assess_history(
            store.inspect(),
            positions=(_lot("A", 2),),  # type: ignore[arg-type]
            recorded=NOTHING_COUNTED,
            today=OPENED,
            mark_late_after_days=LIMIT,
            skipped_snapshots=(
                SkippedSnapshot("snapshot-a.json", "ValueError: torn"),
                SkippedSnapshot("snapshot-b.json", "TypeError: wrong"),
            ),
        )

        assert _conditions(health) == [HistoryCondition.SNAPSHOT_SKIPPED] * 2
        assert [f.file for f in health.findings] == [
            "snapshot-a.json",
            "snapshot-b.json",
        ]
        assert "counted as not recorded" in health.findings[0].detail
        assert not health.degraded
        assert not health.damaged

    def test_it_is_said_beside_a_degrading_finding_too(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        health = assess_history(
            store.inspect(),
            positions=(_lot("A", 2),),  # type: ignore[arg-type]
            recorded=NOTHING_COUNTED,
            today=date(2026, 3, 13),
            mark_late_after_days=LIMIT,
            skipped_snapshots=(SkippedSnapshot("snapshot-a.json", "x"),),
        )

        assert _conditions(health) == [
            HistoryCondition.MARK_LATE,
            HistoryCondition.SNAPSHOT_SKIPPED,
        ]
        assert health.degraded


class TestDamaged:
    """Whether a backup taken now would replace a good copy with a bad one."""

    def test_an_unreadable_file_is_damage(self, store: HistoryStore) -> None:
        _started(store, OPENED)
        store.events_path.write_text("not json\n", encoding="utf-8")
        assert _assess(store, today=OPENED).damaged

    def test_a_late_mark_degrades_but_is_no_damage(
        self,
        store: HistoryStore,
    ) -> None:
        _started(store, OPENED)
        health = _assess(store, today=date(2026, 3, 13))
        assert health.degraded
        assert not health.damaged


def test_the_damaging_set_is_the_documented_one() -> None:
    assert {
        HistoryCondition.UNREADABLE,
        HistoryCondition.LOST,
        HistoryCondition.NO_MARK,
        HistoryCondition.DUPLICATE,
    } == DAMAGING
    assert DAMAGING <= DEGRADING


def test_the_degrading_set_is_the_documented_one() -> None:
    assert frozenset(HistoryCondition) - DEGRADING == {
        HistoryCondition.LOSS_UNCHECKED,
        HistoryCondition.PERIOD_NOT_RECONCILED,
        HistoryCondition.GAP,
        HistoryCondition.SNAPSHOT_SKIPPED,
        HistoryCondition.NOT_STARTED,
    }


class TestCountRecords:
    def test_absent_files_count_zero(self, store: HistoryStore) -> None:
        assert store.count_records() == HistoryRecords(0, 0, 0)

    def test_counts_each_files_records(self, store: HistoryStore) -> None:
        _started(store, OPENED, date(2026, 3, 9))
        store.append_events(
            [fill(FillKind.OPEN, "B", 1, 40.0, day=date(2026, 3, 10))],
        )
        assert store.count_records() == HistoryRecords(2, 1, 0)

    def test_counts_round_trip_through_json(self) -> None:
        counts = HistoryRecords(marks=4, events=None, decisions=0)
        assert HistoryRecords.from_json(counts.to_json()) == counts

    @pytest.mark.parametrize(
        "data",
        [
            [1, 2, 3],
            {"marks": 1, "events": 2},
            {"marks": "1", "events": 0, "decisions": 0},
            {"marks": True, "events": 0, "decisions": 0},
        ],
    )
    def test_a_malformed_count_is_refused(self, data: object) -> None:
        with pytest.raises((TypeError, KeyError)):
            HistoryRecords.from_json(data)

    def test_a_negative_count_is_refused(self) -> None:
        with pytest.raises(ValueError, match=">= 0"):
            HistoryRecords.from_json(
                {"marks": -1, "events": 0, "decisions": 0},
            )


class TestHighWater:
    """A loss is named every week, not once (#445)."""

    def test_counts_never_fall_below_the_last_snapshots(self) -> None:
        before = HistoryRecords(marks=5, events=9, decisions=2)
        now = HistoryRecords(marks=3, events=12, decisions=0)

        kept = now.high_water(before)

        assert kept == HistoryRecords(marks=5, events=12, decisions=2)

    def test_a_count_that_could_not_be_read_keeps_the_earlier(self) -> None:
        before = HistoryRecords(marks=5, events=None, decisions=2)
        now = HistoryRecords(marks=None, events=4, decisions=None)

        kept = now.high_water(before)

        assert kept == HistoryRecords(marks=5, events=4, decisions=2)

    def test_with_no_earlier_snapshot_the_counts_stand(self) -> None:
        now = HistoryRecords(marks=1, events=0, decisions=0)

        assert now.high_water(None) == now

    def test_a_directory_replaced_by_a_file_is_unreadable(
        self,
        tmp_path: Path,
    ) -> None:
        root = tmp_path / "history"
        root.write_text("not a directory")
        health = _assess(HistoryStore(root), today=OPENED, lots=())

        assert HistoryCondition.UNREADABLE in _conditions(health)
        assert health.damaged
