"""How long a condition has stood: runs of consecutive weekly snapshots (9c.4).

Every date, metric and key here is invented to exercise the rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pytest

from deltadewa.analysis.runs import (
    MAY_BE_LONGER_NOTE,
    RollMembers,
    RunStart,
    SkippedSnapshot,
    breach_key,
    breach_runs,
    current_week,
    describe_skipped,
    describe_weeks,
    roll_key,
    roll_runs,
)

_DAY = date(2026, 8, 5)
_CARRY = "Annual carry cost"
_VEGA = "Vega sufficiency"


@dataclass(frozen=True)
class _Snap:
    """A snapshot as a run reads it."""

    as_of: date
    ips_compliance_rows: tuple[tuple[str, bool | None], ...] = ()
    roll_now_keys: tuple[str, ...] | None = ()
    worst_roll_verdict: str = "HOLD"
    unpriced_lots: int = 0


def _weeks_before(n: int) -> date:
    return _DAY - timedelta(days=7 * n)


class TestBreachRuns:
    def test_nothing_failing_has_no_run(self) -> None:
        assert breach_runs((), [(_CARRY, True)], today=_DAY) == {}

    def test_the_first_week_is_week_one_and_starts_today(self) -> None:
        runs = breach_runs((), [(_CARRY, False)], today=_DAY)

        run = runs[breach_key(_CARRY)]
        assert (run.weeks, run.since) == (1, _DAY)

    def test_consecutive_failing_snapshots_count(self) -> None:
        history = [
            _Snap(_weeks_before(n), ((_CARRY, False),)) for n in (3, 2, 1)
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert (run.weeks, run.since) == (4, _weeks_before(3))

    @pytest.mark.parametrize("breaking", [True, None, "absent"])
    def test_a_pass_an_unmeasured_week_or_a_missing_row_ends_the_run(
        self,
        breaking: object,
    ) -> None:
        """Only a recorded breach extends a run (#433)."""
        rows = () if breaking == "absent" else ((_CARRY, breaking),)
        history = [
            _Snap(_weeks_before(3), ((_CARRY, False),)),
            _Snap(_weeks_before(2), rows),  # type: ignore[arg-type]
            _Snap(_weeks_before(1), ((_CARRY, False),)),
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.weeks == 2

    def test_an_unmeasured_row_starts_no_run(self) -> None:
        assert breach_runs((), [(_CARRY, None)], today=_DAY) == {}

    def test_each_metric_is_counted_on_its_own(self) -> None:
        """#492: two breaches of different ages are two runs, never one."""
        history = [
            _Snap(_weeks_before(n), ((_VEGA, False), (_CARRY, True)))
            for n in range(10, 0, -1)
        ]

        runs = breach_runs(
            history,
            [(_VEGA, False), (_CARRY, False)],
            today=_DAY,
        )

        assert runs[breach_key(_VEGA)].weeks == 11
        assert runs[breach_key(_CARRY)].weeks == 1


class TestRollRuns:
    _A = roll_key(None, "lot-a")
    _B = roll_key(None, "lot-b")

    def test_no_key_has_no_run(self) -> None:
        assert roll_runs((), [], today=_DAY) == {}

    def test_a_run_counts_the_snapshots_that_held_its_key(self) -> None:
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(self._A,)),
            _Snap(_weeks_before(1), roll_now_keys=(self._A, self._B)),
        ]

        runs = roll_runs(history, [self._A, self._B], today=_DAY)

        assert runs[self._A].weeks == 3
        assert runs[self._B].weeks == 2

    def test_two_lots_at_one_strike_keep_separate_runs(self) -> None:
        """The 9c.1 bug: a label (type and strike) named both expiries."""
        history = [_Snap(_weeks_before(1), roll_now_keys=(self._A,))]

        runs = roll_runs(history, [self._A, self._B], today=_DAY)

        assert runs[self._A].weeks == 2
        assert runs[self._B].weeks == 1

    def test_a_structure_is_one_key_whatever_its_legs(self) -> None:
        assert roll_key("spread-1", "lot-a") == roll_key("spread-1", "lot-b")
        assert roll_key(None, "lot-a") != roll_key(None, "lot-b")

    def test_a_week_without_the_key_ends_the_run(self) -> None:
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(self._A,)),
            _Snap(_weeks_before(1), roll_now_keys=()),
        ]

        assert roll_runs(history, [self._A], today=_DAY)[self._A].weeks == 1

    def test_grouping_a_lot_does_not_restart_its_count(self) -> None:
        """Weeks recorded under the lot's own key still count (#565)."""
        tagged = roll_key("spread-1", "lot-a")
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(self._A,)),
            _Snap(_weeks_before(1), roll_now_keys=(self._A,)),
        ]

        runs = roll_runs(
            history,
            [tagged],
            today=_DAY,
            members={tagged: RollMembers(lot_keys=(self._A, self._B))},
        )

        assert runs[tagged].weeks == 3
        assert roll_runs(history, [tagged], today=_DAY)[tagged].weeks == 1

    @pytest.mark.parametrize("tagged", [roll_key("other", "x"), _A])
    def test_ungrouping_or_retagging_does_not_restart_the_count(
        self,
        tagged: str,
    ) -> None:
        """#571: a week records the lots beside the old tag."""
        old = roll_key("spread-1", "lot-a")
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(old, self._A, self._B)),
            _Snap(_weeks_before(1), roll_now_keys=(old, self._A, self._B)),
        ]

        runs = roll_runs(
            history,
            [tagged],
            today=_DAY,
            members={tagged: RollMembers(lot_keys=(self._A,))},
        )

        assert runs[tagged].weeks == 3

    def test_a_recorded_roll_ends_the_run(self) -> None:
        """#571: the roll keeps the tag; the new lots start none."""
        key = roll_key("spread-1", "new-lot")
        old_lot = roll_key(None, "rolled-out")
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(key, old_lot)),
            _Snap(_weeks_before(1), roll_now_keys=(key,)),
        ]
        new = RollMembers(
            lot_keys=(roll_key(None, "new-lot"),),
            held_since=_weeks_before(1),
        )

        run = roll_runs(history, [key], today=_DAY, members={key: new})[key]

        assert (run.weeks, run.may_be_longer) == (1, False)

    def test_a_tag_recorded_before_the_lots_were_followed_still_counts(
        self,
    ) -> None:
        """Weeks that hold the tag alone count for lots held then."""
        key = roll_key("spread-1", "lot-a")
        history = [
            _Snap(_weeks_before(2), roll_now_keys=(key,)),
            _Snap(_weeks_before(1), roll_now_keys=(key,)),
        ]
        held = RollMembers(
            lot_keys=(self._A,),
            held_since=_weeks_before(30),
        )

        runs = roll_runs(history, [key], today=_DAY, members={key: held})

        assert runs[key].weeks == 3

    def test_an_old_tag_alone_says_the_count_may_be_longer(self) -> None:
        """Nothing ties that week to the lot but the later regrouping."""
        key = roll_key("renamed", "lot-a")
        history = [
            _Snap(
                _weeks_before(1),
                roll_now_keys=(roll_key("spread-1", "lot-a"),),
            ),
        ]
        regrouped = RollMembers(lot_keys=(self._A,), regrouped=_DAY)

        run = roll_runs(
            history,
            [key],
            today=_DAY,
            members={key: regrouped},
        )[key]

        assert (run.weeks, run.may_be_longer) == (1, True)

    def test_only_snapshots_before_the_reading_count(self) -> None:
        history = [
            _Snap(_weeks_before(1), roll_now_keys=(self._A,)),
            _Snap(_DAY + timedelta(days=7), roll_now_keys=(self._A,)),
        ]

        assert roll_runs(history, [self._A], today=_DAY)[self._A].weeks == 2


class TestAWeekWithNoKeysRecorded:
    """A snapshot converted from before the keys were kept (``None``)."""

    _KEY = roll_key(None, "lot-a")

    def test_a_roll_verdict_does_not_stretch_a_run_and_says_so(self) -> None:
        """A week that cannot name a lot is not counted for this one.

        Counting it would date a new item as old; ending the run and saying it
        may be longer undercounts, and says that it does.
        """
        history = [
            _Snap(
                _weeks_before(1),
                roll_now_keys=None,
                worst_roll_verdict="ROLL",
            ),
        ]

        run = roll_runs(history, [self._KEY], today=_DAY)[self._KEY]

        assert (run.weeks, run.may_be_longer) == (1, True)

    def test_another_lots_week_is_not_this_lots_run(self) -> None:
        """The pre-key weeks must not give a young item an old one's age."""
        other = roll_key(None, "lot-b")
        history = [
            _Snap(
                _weeks_before(n),
                roll_now_keys=None,
                worst_roll_verdict="ROLL",
            )
            for n in (3, 2, 1)
        ]

        runs = roll_runs(history, [self._KEY, other], today=_DAY)

        assert runs[self._KEY].weeks == 1
        assert runs[other].weeks == 1

    def test_a_review_week_may_hide_a_roll_now(self) -> None:
        history = [
            _Snap(
                _weeks_before(1),
                roll_now_keys=None,
                worst_roll_verdict="REVIEW",
            ),
        ]

        run = roll_runs(history, [self._KEY], today=_DAY)[self._KEY]

        assert (run.weeks, run.may_be_longer) == (1, True)

    def test_a_quiet_old_week_is_a_real_end(self) -> None:
        history = [_Snap(_weeks_before(1), roll_now_keys=None)]

        run = roll_runs(history, [self._KEY], today=_DAY)[self._KEY]

        assert (run.weeks, run.may_be_longer) == (1, False)

    def test_a_week_that_recorded_its_keys_is_never_flagged(self) -> None:
        history = [
            _Snap(
                _weeks_before(1),
                roll_now_keys=(),
                worst_roll_verdict="REVIEW",
            ),
        ]

        assert not roll_runs(history, [self._KEY], today=_DAY)[
            self._KEY
        ].may_be_longer

    def test_an_unpriced_week_may_hide_one_too(self) -> None:
        history = [_Snap(_weeks_before(1), roll_now_keys=(), unpriced_lots=1)]

        assert roll_runs(history, [self._KEY], today=_DAY)[
            self._KEY
        ].may_be_longer

    def test_the_note_says_what_it_means(self) -> None:
        assert "may be longer" in MAY_BE_LONGER_NOTE


class TestWhereTheLiveReadingSits:
    """A page read mid-week says what the Monday digest said, not one more."""

    def test_a_snapshot_under_a_week_old_is_the_readings_own_week(self) -> None:
        monday = _Snap(_DAY - timedelta(days=2), ((_CARRY, False),))
        earlier = _Snap(_DAY - timedelta(days=9), ((_CARRY, False),))

        runs = breach_runs(
            [earlier, monday],
            [(_CARRY, False)],
            today=_DAY,
        )

        assert runs[breach_key(_CARRY)].weeks == 2
        assert runs[breach_key(_CARRY)].since == earlier.as_of

    def test_a_week_old_snapshot_is_a_week_behind(self) -> None:
        last = _Snap(_DAY - timedelta(days=7), ((_CARRY, False),))

        runs = breach_runs([last], [(_CARRY, False)], today=_DAY)

        assert runs[breach_key(_CARRY)].weeks == 2

    def test_the_digest_and_a_later_page_count_alike(self) -> None:
        """The digest on Monday, then a page on Wednesday, one book."""
        last_week = _Snap(_DAY - timedelta(days=7), ((_CARRY, False),))
        monday = _DAY
        digest = breach_runs([last_week], [(_CARRY, False)], today=monday)
        # The digest wrote Monday's snapshot; the page is read on Wednesday.
        monday_snapshot = _Snap(monday, ((_CARRY, False),))
        page = breach_runs(
            [last_week, monday_snapshot],
            [(_CARRY, False)],
            today=monday + timedelta(days=2),
        )

        assert page == digest

    def test_the_reading_is_counted_at_the_readers_day(self) -> None:
        """Whatever days the history holds, the anchor is today (#581)."""
        a = _Snap(_DAY - timedelta(days=14))
        b = _Snap(_DAY - timedelta(days=1))

        earlier, counted_at = current_week([b, a], _DAY)

        assert earlier == (a, b)
        assert counted_at == _DAY

    def test_a_snapshot_dated_today_is_the_reading_itself(self) -> None:
        a = _Snap(_DAY - timedelta(days=14))
        own = _Snap(_DAY)

        earlier, counted_at = current_week([a, own], _DAY)

        assert earlier == (a,)
        assert counted_at == _DAY

    def test_no_history_counts_at_today(self) -> None:
        assert current_week((), _DAY) == ((), _DAY)


class TestABreachRunThatMayBeLonger:
    """The run stops where the metric could not be read, and says so."""

    @pytest.mark.parametrize(
        ("rows", "unpriced", "longer"),
        [
            (((_CARRY, True),), 0, False),
            (((_CARRY, None),), 0, True),
            ((), 0, True),
            (((_CARRY, None),), 1, True),
        ],
        ids=["a pass is a real end", "unmeasured", "not tracked", "unpriced"],
    )
    def test_only_a_pass_is_a_real_end(
        self,
        rows: tuple[tuple[str, bool | None], ...],
        unpriced: int,
        longer: bool,
    ) -> None:
        history = [_Snap(_weeks_before(1), rows, unpriced_lots=unpriced)]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert (run.weeks, run.may_be_longer) == (1, longer)

    def test_a_run_back_to_the_first_snapshot_is_not_flagged(self) -> None:
        history = [_Snap(_weeks_before(1), ((_CARRY, False),))]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert (run.weeks, run.may_be_longer) == (2, False)


class TestTwoSnapshotsInOneWeekAreOneWeek:
    """A digest run again by hand must not add a week."""

    def test_the_older_of_two_same_week_snapshots_is_not_counted(self) -> None:
        last_week = _Snap(_DAY - timedelta(days=9), ((_CARRY, False),))
        first_run = _Snap(_DAY - timedelta(days=3), ((_CARRY, False),))
        rerun = _Snap(_DAY - timedelta(days=2), ((_CARRY, False),))

        runs = breach_runs(
            [last_week, first_run, rerun],
            [(_CARRY, False)],
            today=_DAY,
        )

        assert runs[breach_key(_CARRY)].weeks == 2

    def test_the_digest_rerun_and_the_next_days_page_agree(self) -> None:
        week_before = _Snap(_DAY - timedelta(days=7), ((_CARRY, False),))
        first_run = _Snap(_DAY, ((_CARRY, False),))
        # The digest is run again the next day, then a page is read.
        rerun_day = _DAY + timedelta(days=1)
        digest = breach_runs(
            [week_before, first_run],
            [(_CARRY, False)],
            today=rerun_day,
        )
        rerun = _Snap(rerun_day, ((_CARRY, False),))
        page = breach_runs(
            [week_before, first_run, rerun],
            [(_CARRY, False)],
            today=rerun_day + timedelta(days=1),
        )

        assert page == digest
        assert page[breach_key(_CARRY)].weeks == 2


class TestAMissingWeekIsBridgedAndNamed:
    """9d.3 (#548): a week no snapshot recorded is counted, and said."""

    def test_a_breach_on_both_sides_of_a_missing_week_carries_over(
        self,
    ) -> None:
        history = [
            _Snap(_weeks_before(n), ((_CARRY, False),)) for n in (4, 3, 1)
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert (run.weeks, run.unrecorded_weeks) == (5, 1)
        assert run.since == _weeks_before(4)
        assert not run.may_be_longer

    def test_a_roll_on_both_sides_of_two_missing_weeks_carries_over(
        self,
    ) -> None:
        key = roll_key(None, "lot-a")
        history = [_Snap(_weeks_before(n), roll_now_keys=(key,)) for n in (3,)]

        run = roll_runs(history, [key], today=_DAY)[key]

        assert (run.weeks, run.unrecorded_weeks) == (4, 2)
        assert run.since == _weeks_before(3)

    def test_a_gap_before_a_pass_is_no_part_of_the_run(self) -> None:
        """The bridge needs the condition on both sides of the gap."""
        history = [
            _Snap(_weeks_before(3), ((_CARRY, True),)),
            _Snap(_weeks_before(1), ((_CARRY, False),)),
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert (run.weeks, run.unrecorded_weeks) == (2, 0)

    @pytest.mark.parametrize(
        ("days_apart", "unrecorded"),
        [(7, 0), (10, 0), (11, 1), (14, 1), (17, 1), (18, 2), (21, 2)],
    )
    def test_a_gap_is_rounded_to_whole_weeks(
        self,
        days_apart: int,
        unrecorded: int,
    ) -> None:
        """A digest a few days late is no missing week."""
        history = [
            _Snap(_DAY - timedelta(days=days_apart), ((_CARRY, False),)),
        ]
        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.unrecorded_weeks == unrecorded
        assert run.weeks == 2 + unrecorded

    def test_the_words(self) -> None:
        assert describe_weeks(3, 0) == "3rd week"
        assert describe_weeks(5, 1) == "5th week, 1 not recorded"

    def test_a_first_week_says_where_it_began(self) -> None:
        assert describe_weeks(1, 0) == "new this week"
        assert (
            describe_weeks(1, 0, start=RunStart.AFTER_DIGEST)
            == "new since the last weekly digest"
        )
        assert (
            describe_weeks(1, 0, start=RunStart.NO_DIGEST_YET)
            == "new, no weekly digest yet"
        )

    def test_a_breach_the_latest_email_passed_is_new_since_it(self) -> None:
        history = [_Snap(_DAY - timedelta(days=7), ((_CARRY, True),))]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.weeks == 1
        assert run.start is RunStart.AFTER_DIGEST

    def test_a_breach_the_latest_email_showed_is_new_this_week(self) -> None:
        # A snapshot under a week old is this week's own reading.
        history = [_Snap(_DAY - timedelta(days=3), ((_CARRY, False),))]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.weeks == 1
        assert run.start is RunStart.COUNTED

    def test_no_digest_yet_says_so(self) -> None:
        """#656: a first-week run with no digest never says "this week"."""
        run = breach_runs([], [(_CARRY, False)], today=_DAY)[breach_key(_CARRY)]

        assert run.start is RunStart.NO_DIGEST_YET

    def test_a_run_back_to_the_first_digest_says_so(self) -> None:
        """#678: a start that is only where the record begins is told."""
        history = [
            _Snap(_DAY - timedelta(days=14), ((_CARRY, False),)),
            _Snap(_DAY - timedelta(days=7), ((_CARRY, False),)),
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.weeks == 3
        assert run.start is RunStart.FIRST_DIGEST

    def test_a_run_a_pass_ended_is_not_the_first_digest(self) -> None:
        history = [
            _Snap(_DAY - timedelta(days=14), ((_CARRY, True),)),
            _Snap(_DAY - timedelta(days=7), ((_CARRY, False),)),
        ]

        run = breach_runs(history, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        assert run.start is RunStart.COUNTED


class TestSayingWhatCouldNotBeRead:
    """9d.3 (#548): the words an unreadable snapshot gets, on every surface."""

    def test_nothing_skipped_says_nothing(self) -> None:
        assert describe_skipped(()) == ""

    def test_one_file_is_named_and_its_week_counted_as_not_recorded(
        self,
    ) -> None:
        said = describe_skipped([SkippedSnapshot("snapshot-x.json", "why")])

        assert said.startswith("1 weekly snapshot could not be read")
        assert "(snapshot-x.json)" in said
        assert "that week is counted as not recorded" in said

    def test_several_files_are_all_named(self) -> None:
        said = describe_skipped(
            [
                SkippedSnapshot("snapshot-a.json", "x"),
                SkippedSnapshot("snapshot-b.json", "y"),
            ],
        )

        assert said.startswith("2 weekly snapshots could not be read")
        assert "snapshot-a.json, snapshot-b.json" in said
        assert "those weeks are counted as not recorded" in said


class TestIrregularSnapshotDatesCountOnce:
    """One breach, one count, whoever reads it or when it was written (#581).

    Invented history, today at day 0: the metric failed at day -12, passed at
    day -7, failed at day -5, and fails now. The digest adds its own snapshot
    (dated today) before it counts; a page does not.
    """

    _HISTORY = (
        _Snap(_DAY - timedelta(days=12), ((_CARRY, False),)),
        _Snap(_DAY - timedelta(days=7), ((_CARRY, True),)),
        _Snap(_DAY - timedelta(days=5), ((_CARRY, False),)),
    )

    def test_a_page_and_the_digest_keep_the_same_snapshots(self) -> None:
        page = breach_runs(self._HISTORY, [(_CARRY, False)], today=_DAY)
        digest = breach_runs(
            (*self._HISTORY, _Snap(_DAY, ((_CARRY, False),))),
            [(_CARRY, False)],
            today=_DAY,
        )

        assert page == digest

    def test_the_pass_ends_the_run(self) -> None:
        run = breach_runs(self._HISTORY, [(_CARRY, False)], today=_DAY)[
            breach_key(_CARRY)
        ]

        # It failed at day -5 and fails now: one week, after a real pass.
        assert (run.weeks, run.may_be_longer) == (1, False)

    def test_a_roll_run_counts_alike_on_both_paths(self) -> None:
        key = "roll:a"
        history = tuple(
            _Snap(
                _DAY - timedelta(days=days),
                roll_now_keys=keys,
            )
            for days, keys in ((12, (key,)), (7, ()), (5, (key,)))
        )

        page = roll_runs(history, [key], today=_DAY)
        digest = roll_runs(
            (*history, _Snap(_DAY, roll_now_keys=(key,))),
            [key],
            today=_DAY,
        )

        assert page == digest
        assert page[key].weeks == 1
