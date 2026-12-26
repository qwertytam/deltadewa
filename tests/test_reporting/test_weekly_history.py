"""The weekly job's mark step and §4, end to end through ``main()`` (#313).

The mark and the digest are isolated both ways: a digest that fails still
leaves the week's mark, and a mark (or a history) that fails still lets
the digest send, saying why §4 has no new figure.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from deltadewa.app.import_portfolio import main as import_portfolio_main
from deltadewa.history_cli import main as history_cli_main
from deltadewa.history_store import HistoryStore
from deltadewa.reporting import weekly_report as weekly_report_module
from deltadewa.reporting.weekly_report import main
from deltadewa.reporting.weekly_snapshot import load_snapshot_history
from tests.clock_helpers import days_from_today
from tests.history_builders import mark
from tests.state_helpers import patch_flat_state

if TYPE_CHECKING:
    from collections.abc import Sequence

_IPS = Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
# Relative maturities, so the book stays live under the clock-shift probe.
_PORTFOLIO = Path("examples/portfolios/spx_tail_20m.yaml")

_EXIT_OK = 0
_EXIT_REFUSED = 1
_EXIT_BUILD_FAILED = 3


def _run(export_dir: Path, *extra: str) -> int:
    """Run the digest for the program's own date: the mark is taken."""
    args: Sequence[str] = [
        "--export-dir",
        str(export_dir),
        "--ips-path",
        str(_IPS),
        *extra,
    ]
    return main(list(args))


def _digest_text(export_dir: Path) -> str:
    """Read the full report: §4, where the history is said, is in it."""
    (path,) = (export_dir / "reports" / "weekly").glob("report-*.md")
    return path.read_text(encoding="utf-8")


@pytest.fixture
def export_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp export dir holding the §4 example book; no market cache."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    patch_flat_state(
        monkeypatch,
        "deltadewa.reporting.weekly_report",
        "deltadewa.app.import_portfolio",
        spot=6600.0,
        rate=0.045,
    )
    assert (
        import_portfolio_main(
            [
                str(_PORTFOLIO),
                "--export-dir",
                str(tmp_path),
                "--ips-path",
                str(_IPS),
            ],
        )
        == 0
    )
    return tmp_path


def _marks(export_dir: Path) -> int:
    return len(HistoryStore(export_dir / "history").load().marks)


def _init(export_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start the history as RUNBOOK §5.1 does: ``history_cli init``."""
    patch_flat_state(
        monkeypatch,
        "deltadewa.history_cli",
        spot=6600.0,
        rate=0.045,
    )
    assert (
        history_cli_main(
            ["init", "--export-dir", str(export_dir), "--ips-path", str(_IPS)],
        )
        == 0
    )


def _started_last_week(export_dir: Path) -> None:
    """An opening mark a week back, so this week's mark is a second one."""
    HistoryStore(export_dir / "history").append_mark(
        mark(days_from_today(-7).date(), is_opening=True),
    )


def test_the_digest_never_starts_the_history(export_dir: Path) -> None:
    """9d.3 (#445): with no marks the weekly job refuses and says why."""
    assert _run(export_dir) == _EXIT_OK
    assert _marks(export_dir) == 0
    text = _digest_text(export_dir)
    assert "no mark taken: the position history has no marks" in text
    assert "history_cli init" in text
    assert "PENDING" not in text


def test_a_run_after_init_reads_the_history(
    export_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After ``init`` the digest keeps that day's mark and reads it."""
    _init(export_dir, monkeypatch)
    assert _run(export_dir) == _EXIT_OK
    assert _marks(export_dir) == 1
    text = _digest_text(export_dir)
    assert "No position history before" in text
    assert "not yet measurable (one mark" in text
    assert "PENDING" not in text
    assert "Theta carry drag (annual, model)" in text
    (html_path,) = (export_dir / "reports" / "weekly").glob("report-*.html")
    html = html_path.read_text(encoding="utf-8")
    assert "No position history before" in html
    assert "PENDING" not in html


def test_the_snapshot_counts_the_history_after_the_mark(
    export_dir: Path,
) -> None:
    """The count LOST compares against includes this week's own mark."""
    _started_last_week(export_dir)
    assert _run(export_dir) == _EXIT_OK

    (snapshot,) = load_snapshot_history(export_dir, before=date.max)

    assert snapshot.history_records is not None
    assert snapshot.history_records.marks == 2
    assert snapshot.history_records == (
        HistoryStore(export_dir / "history").count_records()
    )


def test_a_snapshot_that_could_not_be_read_is_named_in_the_digest(
    export_dir: Path,
) -> None:
    """9d.3 (#548): the digest says which file, and what it does to counts."""
    weekly = export_dir / "reports" / "weekly"
    weekly.mkdir(parents=True)
    (weekly / "snapshot-torn.json").write_text("{")

    assert _run(export_dir) == _EXIT_OK

    text = _digest_text(export_dir)
    assert "1 weekly snapshot could not be read (snapshot-torn.json)" in text
    (html_path,) = weekly.glob("report-*.html")
    assert "snapshot-torn.json" in html_path.read_text(encoding="utf-8")


def test_a_loss_is_named_in_every_later_digest_not_once(
    export_dir: Path,
) -> None:
    """9d.3 (#445): a later digest must not take the damage as normal."""
    _started_last_week(export_dir)
    weeks = [days_from_today(-14).date(), days_from_today(-7).date()]
    assert _run(export_dir, "--as-of", weeks[0].isoformat()) == _EXIT_OK
    store = HistoryStore(export_dir / "history")
    assert store.count_records().marks == 1

    store.marks_path.unlink()
    for as_of in (weeks[1], days_from_today(0).date()):
        assert _run(export_dir, "--as-of", as_of.isoformat()) == _EXIT_OK
        newest = max(
            load_snapshot_history(export_dir, before=date.max),
            key=lambda snap: snap.as_of,
        )
        assert newest.history_records is not None
        assert newest.history_records.marks == 1, (
            f"the baseline fell to the damage in the {as_of} snapshot"
        )


def test_a_history_the_job_cannot_count_costs_the_snapshot_its_counts_only(
    export_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """9d.3 (#445): not the digest, its snapshot, or the heartbeat."""

    def _boom(self: HistoryStore) -> None:
        raise PermissionError("history is not readable by this account")

    _started_last_week(export_dir)
    monkeypatch.setattr(HistoryStore, "count_records", _boom)

    assert _run(export_dir) == _EXIT_OK

    (snapshot,) = load_snapshot_history(export_dir, before=date.max)
    assert snapshot.history_records is None
    assert _digest_text(export_dir)


def test_backdated_run_takes_no_mark(export_dir: Path) -> None:
    """A re-run for a past date cannot mark today's book as of then."""
    _started_last_week(export_dir)
    assert _run(export_dir, "--as-of", "2026-08-05") == _EXIT_OK
    assert _marks(export_dir) == 1
    assert "no mark taken: the book is priced on" in _digest_text(export_dir)


def test_failed_build_still_leaves_the_mark(
    export_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#364's raise writes no digest, but the week keeps its boundary."""

    def _boom(**_kwargs: object) -> None:
        raise RuntimeError("simulated build failure")

    _started_last_week(export_dir)
    monkeypatch.setattr(weekly_report_module, "build_and_render", _boom)
    assert _run(export_dir) == _EXIT_BUILD_FAILED
    assert _marks(export_dir) == 2


def test_failed_mark_does_not_stop_the_digest(
    export_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The digest still builds, and §4 says the mark step failed."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(weekly_report_module, "take_mark", _boom)
    assert _run(export_dir) == _EXIT_OK
    text = _digest_text(export_dir)
    assert "This week: no mark taken — the mark step failed: disk full." in (
        text
    )
    assert "has not started" in text


def test_unreadable_history_degrades_section_four(export_dir: Path) -> None:
    """A corrupt history costs §4 its figures, not the digest."""
    history = export_dir / "history"
    history.mkdir(exist_ok=True)
    (history / "marks.jsonl").write_text("{broken\n")
    assert _run(export_dir) == _EXIT_OK
    text = _digest_text(export_dir)
    assert "The position history could not be read:" in text
    assert "| Realized carry | not measured |" in text


def test_empty_book_is_refused_but_still_marked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A book that closed everything still needs its V1 = 0 boundary."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    patch_flat_state(
        monkeypatch,
        "deltadewa.reporting.weekly_report",
        spot=5000.0,
    )
    _started_last_week(tmp_path)
    assert _run(tmp_path) == _EXIT_REFUSED
    marks = HistoryStore(tmp_path / "history").load().marks
    assert len(marks) == 2
    assert marks[-1].hedge_value == pytest.approx(0.0)


def test_non_utf8_history_degrades_section_four_not_the_digest(
    export_dir: Path,
) -> None:
    """An unreadable file once escaped as exit 3 and cost the whole digest."""
    history = export_dir / "history"
    history.mkdir(exist_ok=True)
    (history / "events.jsonl").write_bytes(b"\xff\xfe not utf-8\n")
    assert _run(export_dir) == _EXIT_OK
    text = _digest_text(export_dir)
    assert "The position history could not be read:" in text
    assert "cannot be read" in text


def test_a_raise_building_section_four_does_not_cost_the_digest(
    export_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever §4's builder raises, the rest of the digest still sends."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise ValueError("simulated §4 failure")

    monkeypatch.setattr(
        weekly_report_module,
        "build_realized_carry_section",
        _boom,
    )
    assert _run(export_dir) == _EXIT_OK
    text = _digest_text(export_dir)
    assert "The position history could not be read: simulated §4 failure" in (
        text
    )
