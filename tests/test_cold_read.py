"""The cold-read harness builds the book #558 asks for, in all four states."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa import history_cli
from deltadewa.analysis.queue_items import ActionQueue, ItemSource
from deltadewa.app import queue_block
from deltadewa.formatters.values import format_date
from tests import cold_read

if TYPE_CHECKING:
    from pathlib import Path

_MONDAY = 0


@pytest.mark.parametrize("name", cold_read.STATES)
def test_each_state_has_a_history_and_a_monday_email(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Weekly marks at differing prices, and a digest that says the state."""
    root = tmp_path / name
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(root / "cache"))

    built = cold_read.build(root, name)

    lines = (root / "history" / "marks.jsonl").read_text().splitlines()
    marks = [json.loads(line) for line in lines]
    days = [date.fromisoformat(mark["mark_date"]) for mark in marks]
    assert len(days) >= 2
    assert {day.weekday() for day in days} == {_MONDAY}
    assert days[-1] == cold_read.LAST_MONDAY
    assert len({mark["spot"] for mark in marks}) > 2
    assert f"**As of:** {format_date(cold_read.LAST_MONDAY)}" in built.digest
    assert ("PRICING FEED DOWN" in built.headline) is (name == "down")
    assert ("Override active" in built.digest) is (name == "override")


def _roll_keys(built: cold_read.Built) -> set[str]:
    """Return the keys of the roll items a page shows on the day of reading."""
    ips = built.app.ips_config
    assert ips is not None
    with cold_read.program_day(cold_read.READ_ON):
        queue = queue_block.build_queue(built.app, ips)
    assert isinstance(queue, ActionQueue)
    return {i.key for i in queue.items if i.source is ItemSource.ROLL}


def test_the_day_after_a_time_roll_the_queue_has_dropped_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rolled lot's time trigger is gone and the history reconciles."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "a" / "cache"))
    before = _roll_keys(cold_read.build(tmp_path / "a", "healthy"))
    root = tmp_path / "rolled"
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(root / "cache"))

    built = cold_read.build(root, "rolled")

    assert "roll:near-put" in before
    held = {leg.position_id for leg in built.state.record.legs}
    assert "near-put" not in held
    new = held - {"spread-long", "spread-short"}
    assert len(new) == 1
    after = _roll_keys(built)
    assert not after & {"roll:near-put", *(f"roll:{lot}" for lot in new)}
    with cold_read.program_day(cold_read.READ_ON):
        code = history_cli.main(
            [
                "check",
                "--export-dir",
                str(root),
                "--ips-path",
                str(root / "ips.yaml"),
            ],
        )
    assert code == 0


def test_the_act_by_date_is_the_next_rolls_not_an_invented_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The harness types the date the queue and the headline name."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    built = cold_read.build(tmp_path, "healthy")

    with cold_read.program_day(cold_read.READ_ON):
        day = cold_read._next_roll_day(built.state)

    assert day != cold_read.READ_ON + timedelta(days=30)
    assert format_date(day) in built.digest


def test_the_manifest_is_written_on_the_day_of_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/health's age is then about zero, never negative or a real week old."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    cold_read.build(tmp_path, "healthy")

    path = tmp_path / "cache" / "refresh-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))

    stamp = datetime.fromisoformat(manifest["written_at"])
    assert stamp.date() == cold_read.READ_ON


def test_an_unknown_state_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown state"):
        cold_read.build(tmp_path / "x", "sideways")
