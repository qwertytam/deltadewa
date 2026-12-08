"""Tests for the append-only position-history store (#313).

The store's promises: what is appended reads back, nothing is ever
skipped (a torn or malformed line raises, naming the line), a record that
would make the history unreadable never reaches disk, and the first mark
for a date is the one kept.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
from datetime import date
from typing import TYPE_CHECKING

import pytest
from filelock import FileLock, Timeout

from deltadewa import history_store
from deltadewa.history_store import (
    EVENTS_FILENAME,
    LOCK_FILENAME,
    MARKS_FILENAME,
    HistoryCorruptError,
    HistoryStore,
)
from deltadewa.portfolio.history import EditKind, FillKind
from tests.history_builders import edit, fill, leg, mark

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

D1 = date(2026, 11, 7)
D2 = date(2026, 11, 14)
D3 = date(2026, 11, 21)


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    """An empty store under a temporary export directory."""
    return HistoryStore(tmp_path / "history")


def test_empty_store_loads_empty(store: HistoryStore) -> None:
    """No files means no history, and nothing is created by reading."""
    history = store.load()
    assert history.fills == ()
    assert history.marks == ()
    assert store.history_start is None
    assert not store.exists()
    assert not store.root.exists()


def test_round_trip_keeps_record_order(store: HistoryStore) -> None:
    """Fills and edits read back in the order they were appended."""
    first = fill(FillKind.OPEN, "a", 10, 3.0, day=D1)
    amend = edit(
        EditKind.AMEND,
        "a",
        day=D1,
        quantity_before=10,
        quantity_after=12,
    )
    second = fill(FillKind.OPEN, "b", 5, 2.0, day=D2, fees=None)
    store.append_fill(first)
    store.append_edit(amend)
    store.append_fill(second)
    assert store.append_mark(mark(D1, (leg("a", 12, 3.0),), is_opening=True))

    history = store.load()
    assert history.recorded_fills == (first, second)
    assert history.edits == (amend,)
    assert store.history_start == D1
    assert store.events_path.name == EVENTS_FILENAME
    assert store.marks_path.name == MARKS_FILENAME
    # One record per line, each terminated.
    assert store.events_path.read_text().count("\n") == 3


def test_first_mark_for_a_date_is_kept(store: HistoryStore) -> None:
    """A same-day re-run keeps the boundary already taken."""
    original = mark(D1, (leg("a", 10, 3.0),))
    rerun = mark(D1, (leg("a", 10, 9.0),))
    assert store.append_mark(original)
    assert not store.append_mark(rerun)
    assert store.load().marks == (original,)


def test_marks_only_move_forward(store: HistoryStore) -> None:
    """Inserting a mark into the past would split a reported period."""
    store.append_mark(mark(D2))
    with pytest.raises(ValueError, match="only move forward"):
        store.append_mark(mark(D1))


def test_one_opening_mark(store: HistoryStore) -> None:
    """The history starts once."""
    store.append_mark(mark(D1, is_opening=True))
    with pytest.raises(ValueError, match="only one opening mark"):
        store.append_mark(mark(D2, is_opening=True))


def test_bad_correction_never_reaches_disk(store: HistoryStore) -> None:
    """A fill the history could not read back is refused before writing."""
    store.append_fill(fill(FillKind.OPEN, "a", 1, 1.0, day=D1))
    before = store.events_path.read_text()
    stray = fill(FillKind.OPEN, "a", 1, 1.0, day=D1, supersedes="missing")
    with pytest.raises(ValueError, match="never recorded"):
        store.append_fill(stray)
    assert store.events_path.read_text() == before


def test_valid_correction_is_appended(store: HistoryStore) -> None:
    """A correction lands as a new line; the original stays on disk."""
    original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1, fees=None)
    store.append_fill(original)
    fixed = dataclasses.replace(
        original,
        event_id="fix",
        fees=0.65,
        supersedes=original.event_id,
    )
    store.append_fill(fixed)
    history = store.load()
    assert history.fills == (fixed,)
    assert len(history.recorded_fills) == 2


class TestNothingIsSkipped:
    """Unreadable lines raise, naming the file and line."""

    def test_torn_final_line(self, store: HistoryStore) -> None:
        """A write cut off mid-record is reported, not dropped."""
        store.append_fill(fill(FillKind.OPEN, "a", 1, 1.0, day=D1))
        with store.events_path.open("a", encoding="utf-8") as handle:
            handle.write('{"schema": 1, "record": "fi')
        with pytest.raises(HistoryCorruptError, match=r":2: the final line"):
            store.load()

    def test_final_record_without_newline(self, store: HistoryStore) -> None:
        """A record missing only its line end would corrupt the next append."""
        store.append_fill(fill(FillKind.OPEN, "a", 1, 1.0, day=D1))
        text = store.events_path.read_text()
        store.events_path.write_text(text.rstrip("\n"))
        with pytest.raises(HistoryCorruptError, match="no newline"):
            store.load()

    def test_malformed_middle_line(self, store: HistoryStore) -> None:
        """A bad line that is not the last is a corruption, named by line."""
        store.append_fill(fill(FillKind.OPEN, "a", 1, 1.0, day=D1))
        good_line = store.events_path.read_text()
        store.events_path.write_text(good_line + "not json\n" + good_line)
        with pytest.raises(HistoryCorruptError, match=r":2:"):
            store.load()

    def test_unknown_schema_in_file(self, store: HistoryStore) -> None:
        """A record from another schema version is refused on read."""
        store.root.mkdir(parents=True)
        store.marks_path.write_text('{"schema": 99, "record": "mark"}\n')
        with pytest.raises(HistoryCorruptError, match="refusing to guess"):
            store.load()

    def test_record_in_the_wrong_file(self, store: HistoryStore) -> None:
        """A mark among the events means the files were mixed up."""
        store.root.mkdir(parents=True)
        store.events_path.write_text(json.dumps(mark(D1).to_json()) + "\n")
        with pytest.raises(HistoryCorruptError, match="stored with the events"):
            store.load()

    def test_corrupt_history_blocks_appends(self, store: HistoryStore) -> None:
        """Appending onto a corrupt file would bury the corruption."""
        store.root.mkdir(parents=True)
        store.events_path.write_text("{broken\n")
        with pytest.raises(HistoryCorruptError):
            store.append_fill(fill(FillKind.OPEN, "a", 1, 1.0, day=D3))

    def test_non_utf8_bytes_are_a_corruption_not_a_crash(
        self,
        store: HistoryStore,
    ) -> None:
        """A byte that is not UTF-8 raises the one type callers handle."""
        store.root.mkdir(parents=True)
        store.events_path.write_bytes(b"\xff\xfe not text\n")
        with pytest.raises(HistoryCorruptError, match="cannot be read"):
            store.load()

    def test_an_unreadable_path_is_a_corruption_not_a_crash(
        self,
        store: HistoryStore,
    ) -> None:
        """A directory where the file should be (EISDIR) is the same."""
        store.events_path.mkdir(parents=True)
        with pytest.raises(HistoryCorruptError, match="cannot be read"):
            store.load()


class TestAppendEvents:
    """Several records for one change are written all or none."""

    def test_records_land_in_order_in_one_write(
        self,
        store: HistoryStore,
    ) -> None:
        first = fill(FillKind.OPEN, "a", 1, 1.0, day=D1)
        second = fill(FillKind.OPEN, "b", 1, 1.0, day=D1)
        gone = edit(EditKind.DELETE, "a", day=D2, quantity_before=1)
        store.append_events([first, second, gone])
        history = store.load()
        assert history.recorded_fills == (first, second)
        assert history.edits == (gone,)
        assert store.events_path.read_text().count("\n") == 3

    def test_one_bad_record_writes_none_of_them(
        self,
        store: HistoryStore,
    ) -> None:
        """A good fill followed by a correction of nothing: neither lands."""
        good = fill(FillKind.OPEN, "a", 1, 1.0, day=D1)
        bad = fill(FillKind.OPEN, "b", 1, 1.0, day=D1, supersedes="missing")
        with pytest.raises(ValueError, match="never recorded"):
            store.append_events([good, bad])
        assert not store.events_path.exists()

    def test_nothing_to_append_creates_nothing(
        self,
        store: HistoryStore,
    ) -> None:
        """An empty change is not a write."""
        store.append_events([])
        assert not store.root.exists()

    def test_a_record_the_reader_would_refuse_is_never_written(
        self,
        store: HistoryStore,
    ) -> None:
        """#596: the reader is strict, so a writer cannot be looser."""
        half = fill(FillKind.OPEN, "a", 2.5, 4.0, day=D1)  # type: ignore[arg-type]

        with pytest.raises(ValueError, match="whole number"):
            store.append_fill(half)

        assert not store.events_path.exists()


class TestOneWriterAtATime:
    """#496: the check and the append are one step, across writers."""

    def test_two_writers_for_one_date_leave_a_history_that_loads(
        self,
        store: HistoryStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Force the race: both writers read the marks before either appends.

        Each writer waits, after its read, for the other to have read too.
        Under the lock the second cannot read yet, so the first gives up
        waiting and writes, and the second then sees its mark. Without the
        lock both reads happen, both append, and the history stops loading.
        """
        read = history_store._read_records
        both_have_read = threading.Barrier(2)

        def read_then_wait(path: Path) -> list[object]:
            records = read(path)
            in_a_writer = threading.current_thread() is not (
                threading.main_thread()
            )
            if path.name == MARKS_FILENAME and in_a_writer:
                with contextlib.suppress(threading.BrokenBarrierError):
                    both_have_read.wait(timeout=0.5)
            return records

        monkeypatch.setattr(history_store, "_read_records", read_then_wait)
        record = mark(D1, (leg("a", 12, 3.0),), is_opening=True)
        written: list[bool] = []
        raised: list[Exception] = []

        def write() -> None:
            try:
                written.append(HistoryStore(store.root).append_mark(record))
            except Exception as exc:  # collected for the assert
                raised.append(exc)

        writers = [threading.Thread(target=write) for _ in range(2)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join(timeout=10)

        assert not raised
        assert sorted(written) == [False, True]
        assert len(HistoryStore(store.root).load().marks) == 1

    @pytest.mark.parametrize(
        "append",
        [
            lambda s: s.append_mark(
                mark(D1, (leg("a", 12, 3.0),), is_opening=True),
            ),
            lambda s: s.append_events([edit(EditKind.DELETE, "a", day=D1)]),
            lambda s: s.append_edit(edit(EditKind.DELETE, "a", day=D1)),
        ],
        ids=["mark", "events", "edit"],
    )
    def test_a_writer_that_cannot_get_the_lock_writes_nothing(
        self,
        store: HistoryStore,
        monkeypatch: pytest.MonkeyPatch,
        append: Callable[[HistoryStore], object],
    ) -> None:
        monkeypatch.setattr(history_store, "LOCK_TIMEOUT_SECONDS", 0.05)
        store.root.mkdir(parents=True)

        with FileLock(store.root / LOCK_FILENAME), pytest.raises(Timeout):
            append(store)

        assert not store.exists()


class TestTheCheckReadsBetweenAppends:
    """#599: ``inspect`` never sees the middle of a write."""

    def test_it_waits_for_a_writer(self, store: HistoryStore) -> None:
        store.append_mark(mark(D1, (leg("a", 12, 3.0),), is_opening=True))
        counted: list[int | None] = []
        reader = threading.Thread(
            target=lambda: counted.append(
                HistoryStore(store.root).inspect().records.marks,
            ),
        )

        with FileLock(store.root / LOCK_FILENAME):
            # A write cut in half, as a reader would find it mid-append.
            whole = store.marks_path.read_text(encoding="utf-8")
            store.marks_path.write_text(whole[:20], encoding="utf-8")
            reader.start()
            reader.join(timeout=0.3)
            assert reader.is_alive()
            store.marks_path.write_text(whole, encoding="utf-8")
        reader.join(timeout=10)

        assert counted == [1]

    def test_a_lock_it_cannot_get_costs_no_answer(
        self,
        store: HistoryStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store.append_mark(mark(D1, (leg("a", 12, 3.0),), is_opening=True))
        monkeypatch.setattr(history_store, "READ_LOCK_TIMEOUT_SECONDS", 0.05)

        with FileLock(store.root / LOCK_FILENAME):
            loaded = store.inspect()

        assert loaded.errors == ()
        assert loaded.records.marks == 1

    def test_reading_an_unstarted_history_creates_nothing(
        self,
        store: HistoryStore,
    ) -> None:
        store.inspect()

        assert not store.root.exists()
