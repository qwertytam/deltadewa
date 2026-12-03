"""The five headline numbers (9c.5, B5): what each says, and when it cannot.

Invented book: a held put spread's long leg and underlying, priced on the test
feed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from deltadewa.clock import program_trading_date
from deltadewa.reporting import headline_numbers as module
from deltadewa.reporting.headline_numbers import build_headline_numbers
from tests.feed_fixtures import (
    STRIKES,
    book_record,
    feed_ips,
    load_state,
    make_provider,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState

_KEYS = [
    "hedge-gain",
    "offset-ratio",
    "annual-carry",
    "realized-cost",
    "next-roll",
]


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _numbers(state: ProgramState) -> dict[str, str]:
    ips = state.ips_config
    assert ips is not None
    built = build_headline_numbers(
        state,
        ips,
        as_of=program_trading_date(ips.program.timezone).date(),
    )
    assert [number.key for number in built] == _KEYS
    return {number.key: number.value for number in built}


def _state(
    tmp_path: Path, strikes: tuple[float, ...] = STRIKES
) -> ProgramState:
    write_book(tmp_path, book_record(strikes))
    return load_state(tmp_path, feed_ips(tmp_path), make_provider())


class TestAPricedBook:
    def test_realized_cost_waits_for_two_marks(self, tmp_path: Path) -> None:
        assert _numbers(_state(tmp_path))["realized-cost"] == (
            "not yet measurable"
        )

    def test_money_leads_with_its_sign(self, tmp_path: Path) -> None:
        values = _numbers(_state(tmp_path))

        assert values["hedge-gain"].startswith(("+$", "-$"))
        assert values["annual-carry"].startswith("$")
        assert values["annual-carry"].endswith(" a year")


class TestOneUnpricedLot:
    """No whole-book figure is read off the lots that remain."""

    def test_nothing_is_measured_from_part_of_the_book(
        self,
        tmp_path: Path,
    ) -> None:
        values = _numbers(_state(tmp_path, (STRIKES[0], 3750.0)))

        for key in _KEYS[:4]:
            assert values[key] == "not measured", key
        # Never "none due" or a count: the unpriced lot might be sooner.
        assert values["next-roll"] in {"not measured", "due now"}


class TestARaise:
    def test_one_number_failing_leaves_the_rest(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path)

        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic"
            raise RuntimeError(msg)

        monkeypatch.setattr(module, "since_inception", boom)

        values = _numbers(state)

        assert values["realized-cost"] == "not measured"
        assert values["hedge-gain"] != "not measured"
