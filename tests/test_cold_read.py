"""The cold-read harness builds the book #558 asks for, in all three states."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING

import pytest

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
    assert f"**As of:** {cold_read.LAST_MONDAY}" in built.digest
    assert ("PRICING FEED DOWN" in built.headline) is (name == "down")
    assert ("Override active" in built.digest) is (name == "override")


def test_an_unknown_state_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown state"):
        cold_read.build(tmp_path / "x", "sideways")
