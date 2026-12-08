"""Append-only storage for the position history (#313).

Three JSON-lines files under ``exports/history/``:

``events.jsonl``
    Fills and book edits (:class:`~deltadewa.portfolio.history.Fill`,
    :class:`~deltadewa.portfolio.history.BookEdit`), in the order they
    were recorded. Written by ``ProgramState`` (the app, or the importer
    CLI's whole-book replace).
``marks.jsonl``
    Boundary marks (:class:`~deltadewa.portfolio.history.BookMark`),
    written by the weekly job and by ``python -m deltadewa.history init``.
``decisions.jsonl``
    Quarterly reviews and the breach decisions recorded with them
    (:mod:`deltadewa.portfolio.decisions`, 9c.6), written by
    ``ProgramState.record_review``: one write per review, so a review and
    its decisions land together or not at all.

Why ``exports/``
    It is the bind-mounted directory, and ``ops/backup-exports.sh``
    already archives all of it, encrypted, every night. Configuration is
    baked into the image and is not backed up, so a history kept anywhere
    else would not survive the droplet.

What bounds it
    Events are written only when a person changes the book: tens a year.
    Marks are capped at one per program date and taken weekly: about
    10 lots x 52 weeks x 400 bytes, or roughly 200 KB a year. Nothing is
    ever pruned: dropping old records would break the property that a
    year's realized carry is the sum of its quarters, and the
    reconciliation against statements with it.

Write discipline
    Each record is one line, appended in one write and ``fsync``-ed.
    Records are never edited in place: a correction is a new fill that
    ``supersedes`` the old one. Every append first validates the whole
    history *including* the new record, and reads each new line back, so a
    record that would make the history unreadable (a correction of an
    unknown fill, a second mark for a date, a fraction of a contract) never
    reaches disk.

One writer at a time (#496)
    That check and its append are one step. The app, the weekly job and
    ``history_cli`` are separate processes over one directory, so every append
    holds a lock file beside the two histories from before the read until
    after the write. Without it, two writers could each read before either had
    appended, and two marks for one date leave a history that no longer loads.
    A writer that cannot get the lock within
    :data:`LOCK_TIMEOUT_SECONDS` raises and writes nothing. The check below
    (:meth:`HistoryStore.inspect`) reads under the same lock, so it never
    sees one file before an append and another after (#599); where it
    cannot take the lock it reads anyway. :meth:`HistoryStore.load` takes
    none.

Reading never skips
    A malformed line, including a torn final line from a crash mid-write,
    raises :class:`HistoryCorruptError` naming the file and line. Skipping
    it would drop a fill silently, and a dropped fill breaks the identity
    with no visible sign.

Checking without raising (9d.3, #445)
    :meth:`HistoryStore.inspect` reads all three files and reports what it
    found, file by file, instead of raising: what ``/health``, the queue and
    the backup check grade (:mod:`deltadewa.analysis.history_health`).
    :meth:`HistoryStore.count_records` counts each file's records without
    decoding them; the weekly snapshot keeps that count, so a file that
    later holds fewer records (deleted, truncated, restored from an older
    copy) is seen to have lost some.
"""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, TypeVar

from filelock import FileLock

from deltadewa.portfolio.decisions import (
    BreachDecision,
    DecisionSchemaError,
    ReviewLog,
    ReviewRecord,
    decision_record_from_json,
)
from deltadewa.portfolio.history import (
    BookEdit,
    BookMark,
    Fill,
    HistorySchemaError,
    PositionHistory,
    record_from_json,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from datetime import date
    from pathlib import Path

    from deltadewa.portfolio.history import HistoryRecord

EVENTS_FILENAME: Final = "events.jsonl"
MARKS_FILENAME: Final = "marks.jsonl"
DECISIONS_FILENAME: Final = "decisions.jsonl"
#: Empty. Only the lock held on it matters; it is not a record.
LOCK_FILENAME: Final = ".lock"
_Record = TypeVar("_Record")

#: How long a writer waits for another's append before giving up. An append
#: is a read of two small files and one write.
LOCK_TIMEOUT_SECONDS: Final = 30.0

#: How long the check waits for an append before reading without the lock.
#: ``/health`` waits here, so it is shorter than a writer's wait.
READ_LOCK_TIMEOUT_SECONDS: Final = 5.0

_logger = logging.getLogger(__name__)

#: Where the history lives, relative to a program's export directory.
HISTORY_DIRNAME: Final = "history"


class HistoryCorruptError(ValueError):
    """A history file holds a line that cannot be read back."""


@dataclass(frozen=True)
class HistoryRecords:
    """How many records each history file held: lines, not decoded.

    Attributes:
        marks: Records in ``marks.jsonl``; ``None`` if it could not be read.
        events: Records in ``events.jsonl``; ``None`` likewise.
        decisions: Records in ``decisions.jsonl``; ``None`` likewise.

    """

    marks: int | None
    events: int | None
    decisions: int | None

    def high_water(self, previous: HistoryRecords | None) -> HistoryRecords:
        """Return these counts, never lower than *previous* held.

        What a weekly snapshot keeps. A snapshot written after a loss would
        otherwise record the reduced counts, and the loss would be named
        once and then become the baseline: the next week's check would
        compare the damaged files with themselves (9d.3, #445). A count that
        could not be read keeps the earlier one.
        """
        if previous is None:
            return self
        return HistoryRecords(
            marks=_higher(self.marks, previous.marks),
            events=_higher(self.events, previous.events),
            decisions=_higher(self.decisions, previous.decisions),
        )

    def to_json(self) -> dict[str, int | None]:
        """Return the counts as a JSON object."""
        return {
            "marks": self.marks,
            "events": self.events,
            "decisions": self.decisions,
        }

    @classmethod
    def from_json(cls, data: object) -> HistoryRecords:
        """Read the counts back.

        Raises:
            TypeError: If *data* is not an object of three counts.
            KeyError: If a count is missing.
            ValueError: If a count is negative.

        """
        if not isinstance(data, dict):
            raise TypeError(f"history_records must be an object, got {data!r}")
        counts = [data[name] for name in ("marks", "events", "decisions")]
        for count in counts:
            if count is None:
                continue
            if not isinstance(count, int) or isinstance(count, bool):
                raise TypeError(f"a record count must be an integer: {count!r}")
            if count < 0:
                raise ValueError(f"a record count must be >= 0: {count}")
        return cls(*counts)


@dataclass(frozen=True)
class HistoryLoad:
    """What reading the three history files found, without raising.

    Attributes:
        history: The fills, edits and marks, or ``None`` if they could not
            be read together.
        reviews: The reviews and decisions, or ``None`` if they could not be
            read.
        errors: ``(file name, why)`` for each file that could not be read.
        records: How many records each file holds.
        duplicates: ``(file name, id)`` for each id recorded more than once:
            an event id, a review or decision id, or a mark's date.

    """

    history: PositionHistory | None
    reviews: ReviewLog | None
    errors: tuple[tuple[str, str], ...]
    records: HistoryRecords
    duplicates: tuple[tuple[str, str], ...]


class HistoryStore:
    """The two history files under one directory."""

    def __init__(self, root: Path) -> None:
        """Point the store at *root*; nothing is created until a write.

        Args:
            root: The history directory, normally
                ``<export_dir>/history``.

        """
        self.root = root

    @property
    def events_path(self) -> Path:
        """``events.jsonl``: fills and book edits."""
        return self.root / EVENTS_FILENAME

    @property
    def marks_path(self) -> Path:
        """``marks.jsonl``: boundary marks."""
        return self.root / MARKS_FILENAME

    @property
    def decisions_path(self) -> Path:
        """``decisions.jsonl``: reviews and breach decisions."""
        return self.root / DECISIONS_FILENAME

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Hold the store against every other writer, in any process.

        Raises:
            filelock.Timeout: If another writer still holds it after
                :data:`LOCK_TIMEOUT_SECONDS`.

        """
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(self.root / LOCK_FILENAME, timeout=LOCK_TIMEOUT_SECONDS):
            yield

    @contextmanager
    def _between_appends(self) -> Iterator[None]:
        """Hold writers off while reading, without ever stopping the read.

        Creates no directory: with none there is nothing to be torn. A lock
        that cannot be taken (a writer stuck, a read-only restore) costs the
        guarantee, not the answer.
        """
        lock = None
        if self.root.is_dir():
            lock = FileLock(
                self.root / LOCK_FILENAME,
                timeout=READ_LOCK_TIMEOUT_SECONDS,
            )
            try:
                lock.acquire()
            except OSError:  # filelock's Timeout is one
                _logger.warning(
                    "Reading the history without its lock",
                    exc_info=True,
                )
                lock = None
        try:
            yield
        finally:
            if lock is not None:
                lock.release()

    def exists(self) -> bool:
        """Whether any history has been recorded here."""
        return self.events_path.exists() or self.marks_path.exists()

    def count_records(self) -> HistoryRecords:
        """Count each file's records without decoding them."""
        return HistoryRecords(
            marks=_count_lines(self.marks_path),
            events=_count_lines(self.events_path),
            decisions=_count_lines(self.decisions_path),
        )

    def inspect(self) -> HistoryLoad:
        """Read every file, reporting what failed rather than raising.

        Each file is read on its own, so a fault names the file it is in.
        An id recorded twice is reported as a duplicate, and two marks for
        one date are reported that way rather than as an unreadable file.
        """
        errors: list[tuple[str, str]] = []
        if self.root.exists() and not self.root.is_dir():
            errors.append((self.root.name, "is a file, not a directory"))
        with self._between_appends():
            events = _read_or_note(self.events_path, _read_records, errors)
            marks = _read_or_note(self.marks_path, _read_records, errors)
            decisions = _read_or_note(
                self.decisions_path,
                lambda path: _read_lines(path, decision_record_from_json),
                errors,
            )
            records = self.count_records()
        duplicates = _duplicates(events, marks, decisions)
        history: PositionHistory | None = None
        if events is not None and marks is not None:
            dated_twice = any(name == MARKS_FILENAME for name, _ in duplicates)
            if not dated_twice:
                try:
                    history = _history_from(self.root, events, marks)
                except HistoryCorruptError as exc:
                    errors.append((EVENTS_FILENAME, str(exc)))
        reviews = (
            None
            if decisions is None
            else ReviewLog(
                reviews=tuple(
                    r for r in decisions if isinstance(r, ReviewRecord)
                ),
                decisions=tuple(
                    r for r in decisions if isinstance(r, BreachDecision)
                ),
            )
        )
        return HistoryLoad(
            history=history,
            reviews=reviews,
            errors=tuple(errors),
            records=records,
            duplicates=duplicates,
        )

    def load(self) -> PositionHistory:
        """Read every record back, corrections resolved.

        Returns:
            The history. Empty when nothing has been recorded.

        Raises:
            HistoryCorruptError: If any line is unreadable, a record is in
                the wrong file, or the records contradict each other.

        """
        return _history_from(
            self.root,
            _read_records(self.events_path),
            _read_records(self.marks_path),
        )

    @property
    def history_start(self) -> date | None:
        """The first mark's date, or ``None`` before the history starts."""
        return self.load().history_start

    def append_fill(self, fill: Fill) -> None:
        """Append one fill.

        Raises:
            ValueError: If the history would not read back with it, e.g.
                it corrects an event that was never recorded.
            HistoryCorruptError: If the existing history is unreadable.

        """
        self.append_events([fill])

    def append_edit(self, edit: BookEdit) -> None:
        """Append one book edit.

        Raises:
            HistoryCorruptError: If the existing history is unreadable.

        """
        with self._exclusive():
            self.load()
            _append_lines(self.events_path, [edit])

    def append_events(self, records: Sequence[Fill | BookEdit]) -> None:
        """Append several fills and edits as one change, all or none.

        One book change can be several records (a roll is a close and an
        open; clearing the book is a delete per lot). Written one at a time,
        a failure part-way would leave the history holding some records of a
        change that the caller then reverts. Here every record is validated
        against the history as it would stand with all of them, then the
        lines go down in a single write, so a failure leaves none (or, if
        the write itself is cut short, a torn final line that the next read
        reports rather than skips).

        Raises:
            ValueError: If the history would not read back with the records,
                e.g. a correction of an event that was never recorded.
            HistoryCorruptError: If the existing history is unreadable.

        """
        if not records:
            self.load()  # still report an unreadable history
            return
        with self._exclusive():
            current = self.load()
            fills = [r for r in records if isinstance(r, Fill)]
            PositionHistory(
                recorded_fills=(*current.recorded_fills, *fills),
                edits=current.edits,
                marks=current.marks,
            )
            _append_lines(self.events_path, records)

    def load_reviews(self) -> ReviewLog:
        """Read every review and decision back, in the order written.

        Raises:
            HistoryCorruptError: If any line is unreadable.

        """
        records = _read_lines(self.decisions_path, decision_record_from_json)
        return ReviewLog(
            reviews=tuple(r for r in records if isinstance(r, ReviewRecord)),
            decisions=tuple(
                r for r in records if isinstance(r, BreachDecision)
            ),
        )

    def append_review(
        self,
        review: ReviewRecord,
        decisions: Sequence[BreachDecision] = (),
    ) -> None:
        """Append one review and its decisions as one change, all or none.

        Raises:
            HistoryCorruptError: If the existing record is unreadable.

        """
        with self._exclusive():
            self.load_reviews()
            _append_lines(self.decisions_path, [*decisions, review])

    def append_mark(self, mark: BookMark) -> bool:
        """Append a mark unless its date is already marked.

        The first mark for a date wins. The handbook requires a boundary
        mark to be computed once and reused, never recomputed, so a
        second run of the weekly job on the same day keeps the mark it
        already took.

        Returns:
            ``True`` if the mark was written, ``False`` if a mark for that
            date already existed and was kept.

        Raises:
            ValueError: If the mark is dated before the latest existing
                mark (that would split a period already reported), or is
                an opening mark when the history has already started.
            HistoryCorruptError: If the existing history is unreadable.

        """
        with self._exclusive():
            current = self.load()
            if any(m.mark_date == mark.mark_date for m in current.marks):
                return False
            if mark.is_opening and current.marks:
                raise ValueError(
                    f"the history already started on {current.history_start}; "
                    "it can have only one opening mark",
                )
            if current.marks and mark.mark_date < current.marks[-1].mark_date:
                raise ValueError(
                    f"mark for {mark.mark_date} is earlier than the latest "
                    f"mark ({current.marks[-1].mark_date}); marks only move "
                    "forward",
                )
            _append_lines(self.marks_path, [mark])
            return True


def _history_from(
    root: Path,
    events: Sequence[HistoryRecord],
    marks: Sequence[HistoryRecord],
) -> PositionHistory:
    """Assemble the history, refusing a record in the wrong file."""
    fills: list[Fill] = []
    edits: list[BookEdit] = []
    for record in events:
        if isinstance(record, Fill):
            fills.append(record)
        elif isinstance(record, BookEdit):
            edits.append(record)
        else:
            raise HistoryCorruptError(
                f"{root / EVENTS_FILENAME}: a mark is stored with the events",
            )
    kept: list[BookMark] = []
    for record in marks:
        if not isinstance(record, BookMark):
            raise HistoryCorruptError(
                f"{root / MARKS_FILENAME}: a non-mark record is stored with "
                "the marks",
            )
        kept.append(record)
    try:
        return PositionHistory(
            recorded_fills=tuple(fills),
            edits=tuple(edits),
            marks=tuple(kept),
        )
    except ValueError as exc:
        raise HistoryCorruptError(f"{root}: {exc}") from exc


def _read_or_note(
    path: Path,
    read: Callable[[Path], list[_Record]],
    errors: list[tuple[str, str]],
) -> list[_Record] | None:
    """Read *path*, or note why not in *errors* and return ``None``."""
    try:
        return read(path)
    except HistoryCorruptError as exc:
        errors.append((path.name, str(exc)))
        return None


def _duplicates(
    events: Sequence[HistoryRecord] | None,
    marks: Sequence[HistoryRecord] | None,
    decisions: Sequence[ReviewRecord | BreachDecision] | None,
) -> tuple[tuple[str, str], ...]:
    """Name each id a file records more than once, in file order."""
    found: list[tuple[str, str]] = []
    if events is not None:
        ids = Counter(
            r.event_id for r in events if isinstance(r, Fill | BookEdit)
        )
        found.extend((EVENTS_FILENAME, i) for i, n in ids.items() if n > 1)
    if marks is not None:
        dates = Counter(
            r.mark_date.isoformat() for r in marks if isinstance(r, BookMark)
        )
        found.extend((MARKS_FILENAME, d) for d, n in dates.items() if n > 1)
    if decisions is not None:
        ids = Counter(
            r.review_id if isinstance(r, ReviewRecord) else r.decision_id
            for r in decisions
        )
        found.extend((DECISIONS_FILENAME, i) for i, n in ids.items() if n > 1)
    return tuple(found)


def _higher(now: int | None, before: int | None) -> int | None:
    """Return the larger of two counts, the one known when only one is."""
    if now is None:
        return before
    if before is None:
        return now
    return max(now, before)


def _count_lines(path: Path) -> int | None:
    """Count *path*'s non-blank lines: 0 if absent, ``None`` if unreadable."""
    if not path.exists():
        return 0
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return sum(1 for line in text.split("\n") if line.strip())


def _append_lines(
    path: Path,
    records: Sequence[HistoryRecord | ReviewRecord | BreachDecision],
) -> None:
    """Append *records*, one line each, in one write, then ``fsync`` it."""
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(record.to_json(), separators=(",", ":"))
        for record in records
    ]
    for record, line in zip(records, lines, strict=True):
        if isinstance(record, Fill | BookEdit | BookMark):
            # The reader is strict (#596): a record it would refuse must
            # not reach disk, where it would make the history unreadable.
            record_from_json(json.loads(line))
    text = "".join(f"{line}\n" for line in lines)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def _read_records(path: Path) -> list[HistoryRecord]:
    """Decode every line of a fills or marks file."""
    return _read_lines(path, record_from_json)


def _read_lines(
    path: Path,
    decode: Callable[[object], _Record],
) -> list[_Record]:
    """Decode every line of *path*; a missing file is an empty history."""
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # Not "corrupt" in the sense of a bad line, but the same thing to
        # every caller: the history cannot be read, and nothing may be
        # guessed. Raising the one type they already handle keeps a
        # permissions fault or a non-UTF-8 byte from escaping as something
        # nobody catches (the digest would otherwise fail outright over a
        # section-four problem).
        raise HistoryCorruptError(
            f"{path}: cannot be read ({type(exc).__name__}: {exc}). "
            "Nothing was skipped; check the file's permissions and "
            "encoding, or restore it from the offsite backup",
        ) from exc
    lines = text.split("\n")
    # A complete file ends with "\n", leaving one empty trailing element.
    torn_tail = lines[-1] != ""
    records: list[_Record] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        is_last = number == len(lines)
        try:
            records.append(decode(json.loads(line)))
        except (
            json.JSONDecodeError,
            HistorySchemaError,
            DecisionSchemaError,
        ) as exc:
            if is_last and torn_tail:
                raise HistoryCorruptError(
                    f"{path}:{number}: the final line is incomplete — a "
                    "write was interrupted. Nothing was skipped; restore "
                    "the file from the offsite backup (RUNBOOK §7) or "
                    "remove the partial line by hand once you have "
                    "confirmed what it was",
                ) from exc
            raise HistoryCorruptError(f"{path}:{number}: {exc}") from exc
    if torn_tail and records:
        # The last line parsed but has no newline: a write cut off at
        # exactly a record boundary. Readable, but the next append would
        # join onto it, so say so now rather than corrupt the file later.
        raise HistoryCorruptError(
            f"{path}:{len(lines)}: the final line has no newline — a write "
            "was interrupted after the record but before its line end",
        )
    return records
