"""``assemble_queue``: one route to a queue, and it never raises (9c.4)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING, NoReturn

import pytest

from deltadewa.analysis.queue_items import ActionQueue, QueueUnavailable
from deltadewa.analysis.runs import SkippedSnapshot
from deltadewa.clock import program_now, program_trading_date
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.reporting import queue_inputs
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.weekly_snapshot import load_snapshot_history
from tests.feed_fixtures import (
    FedProvider,
    feed_ips,
    load_state,
    make_provider,
    write_book,
)
from tests.test_reporting.test_weekly_snapshot import _snap_at

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    write_cache_manifest(default_cache_dir(), {})


def _boom(*_args: object, **_kwargs: object) -> NoReturn:
    msg = "deliberately broken for this test"
    raise RuntimeError(msg)


def _state(tmp_path: Path, provider: FedProvider) -> ProgramState:
    write_book(tmp_path)
    return load_state(tmp_path, feed_ips(tmp_path), provider)


def _assemble(state: ProgramState, **kw: object):  # type: ignore[no-untyped-def]
    ips = state.ips_config
    assert ips is not None
    args: dict[str, object] = {
        "market_env": lambda: __import__(
            "deltadewa.analysis.market_environment",
            fromlist=["x"],
        ).assess_market_environment(state.market_data, ips.market_environment),
        "as_of": program_trading_date(ips.program.timezone).date(),
        "now": program_now(ips.program.timezone),
        "history": (),
    }
    args.update(kw)
    readings = PageReadings(
        state,
        ips,
        market_env=args.pop("market_env"),  # type: ignore[arg-type]
        as_of=args.pop("as_of"),  # type: ignore[arg-type]
        now=args.pop("now"),  # type: ignore[arg-type]
    )
    return assemble_queue(readings, **args)  # type: ignore[arg-type]


class TestItNeverRaises:
    def test_a_priced_book_is_a_queue(self, tmp_path: Path) -> None:
        state = _state(tmp_path, make_provider())

        assert isinstance(_assemble(state), ActionQueue)

    def test_a_failing_market_assessment_is_named_and_keeps_the_alarm(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, FedProvider(chains={}, rates={}))

        outcome = _assemble(state, market_env=_boom)

        assert isinstance(outcome, QueueUnavailable)
        assert outcome.reason == "RuntimeError"
        assert outcome.feed_alarm is not None
        assert outcome.headline().startswith("PRICING FEED DOWN")

    def test_a_failing_alarm_read_does_not_take_the_queue_down(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path, make_provider())
        monkeypatch.setattr(queue_inputs, "feed_alarm", _boom)

        outcome = _assemble(state)

        assert isinstance(outcome, ActionQueue)

    def test_a_failing_builder_is_named(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path, make_provider())
        monkeypatch.setattr(queue_inputs, "build_action_queue", _boom)

        outcome = _assemble(state)

        assert isinstance(outcome, QueueUnavailable)
        assert "NOTHING NEEDS YOU" not in outcome.headline()


class TestTheHistoryLoaderSkipsWhatItCannotRead:
    """A snapshot of the wrong shape is skipped, not a raise past the digest."""

    @pytest.mark.parametrize(
        "text",
        ["not json", "[]", "null", "{}", '{"as_of": 3}'],
        ids=["not json", "a list", "null", "empty", "wrong types"],
    )
    def test_each_unreadable_shape(self, tmp_path: Path, text: str) -> None:
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        (weekly / "snapshot-2026-07-29.json").write_text(text, "utf-8")
        good = _snap_at(date(2026, 7, 22), compliance_rows=())
        (weekly / "snapshot-2026-07-22.json").write_text(
            json.dumps(good.to_json_dict()),
            "utf-8",
        )

        history = load_snapshot_history(
            tmp_path,
            before=date(2026, 8, 5) + timedelta(days=1),
        )

        assert [snap.as_of for snap in history] == [date(2026, 7, 22)]


_UNCHECKED = "Cannot check for lost records: no readable snapshot."


class TestTheHistoryReachesTheQueue:
    """Every surface's queue carries the history's health (9d.3, #445)."""

    def test_an_unreadable_history_is_a_do_this_item(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, make_provider())
        assert state.history is not None
        state.history.root.mkdir(parents=True, exist_ok=True)
        state.history.marks_path.write_text("not json\n", encoding="utf-8")

        queue = _assemble(state)

        assert isinstance(queue, ActionQueue)
        keys = [item.key for item in queue.asking()]
        assert "history:unreadable" in keys

    def test_a_snapshot_that_could_not_be_read_is_said_not_asked(
        self,
        tmp_path: Path,
    ) -> None:
        """9d.3 (#548): a note beside the queue; no item, no new headline."""
        state = _state(tmp_path, make_provider())
        plain = _assemble(state)

        queue = _assemble(
            state,
            skipped_snapshots=[SkippedSnapshot("snapshot-x.json", "torn")],
        )

        assert isinstance(queue, ActionQueue)
        assert len(queue.notes) == 2
        assert "snapshot-x.json" in queue.notes[0]
        assert queue.notes[1] == _UNCHECKED
        assert queue.headline() == plain.headline()
        assert [i.key for i in queue.items] == [i.key for i in plain.items]

    def test_with_no_snapshot_the_lost_check_is_said_not_run(
        self,
        tmp_path: Path,
    ) -> None:
        """#602: a note beside the queue, which asks nothing."""
        state = _state(tmp_path, make_provider())

        queue = _assemble(state)

        assert queue.notes == (_UNCHECKED,)

    def test_the_note_survives_a_queue_that_could_not_be_built(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, make_provider())

        def _boom() -> object:
            raise RuntimeError("deliberately broken for this test")

        queue = _assemble(
            state,
            market_env=_boom,
            skipped_snapshots=[SkippedSnapshot("snapshot-x.json", "torn")],
        )

        assert isinstance(queue, QueueUnavailable)
        assert "snapshot-x.json" in queue.notes[0]

    def test_an_unstarted_history_asks_nothing(self, tmp_path: Path) -> None:
        state = _state(tmp_path, make_provider())

        queue = _assemble(state)

        assert isinstance(queue, ActionQueue)
        assert not [i for i in queue.items if i.key.startswith("history:")]
