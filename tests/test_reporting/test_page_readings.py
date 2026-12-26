"""One load's readings are each taken once, and a raise is not kept (#549)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.clock import program_now, program_trading_date
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.reporting.headline_numbers import build_headline_numbers
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.readings import tier_one, tier_two
from tests.feed_fixtures import (
    feed_ips,
    load_state,
    make_provider,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.analysis.market_environment import MarketEnvironment


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    write_cache_manifest(default_cache_dir(), {})


class _Counting:
    """A market-environment source that counts its assessments."""

    def __init__(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        provider = make_provider()
        self.state = load_state(tmp_path, feed_ips(tmp_path), provider)
        ips = self.state.ips_config
        assert ips is not None
        self.ips = ips
        self.calls = 0
        self._provider = provider

    def assess(self) -> MarketEnvironment:
        self.calls += 1
        return assess_market_environment(
            self._provider,
            self.ips.market_environment,
        )

    def readings(self) -> PageReadings:
        return PageReadings(
            self.state,
            self.ips,
            market_env=self.assess,
            as_of=program_trading_date(self.ips.program.timezone).date(),
            now=program_now(self.ips.program.timezone),
        )


class TestOneAssessmentPerLoad:
    """Everything that reads the environment on one load reads one."""

    def test_the_queue_the_cards_and_the_numbers_share_it(
        self,
        tmp_path: Path,
    ) -> None:
        held = _Counting(tmp_path)
        readings = held.readings()

        queue = assemble_queue(readings, history=())
        tier_two(
            readings.environment(),
            held.ips.market_environment,
            readings.decision(),
        )
        tier_one(readings.sections(), readings.scenario().efficiency)
        build_headline_numbers(readings)
        readings.monetization()

        assert isinstance(queue, ActionQueue)
        assert held.calls == 1

    def test_nothing_is_read_until_asked(self, tmp_path: Path) -> None:
        held = _Counting(tmp_path)

        held.readings()

        assert held.calls == 0

    def test_each_part_is_the_same_object_every_time(
        self,
        tmp_path: Path,
    ) -> None:
        readings = _Counting(tmp_path).readings()

        assert readings.compliance() is readings.compliance()
        assert readings.roll_records() is readings.roll_records()
        assert readings.monetization() is readings.monetization()
        assert readings.environment() is readings.environment()

    def test_the_queue_grades_the_rows_the_cards_read(
        self,
        tmp_path: Path,
    ) -> None:
        readings = _Counting(tmp_path).readings()

        queue = assemble_queue(readings, history=())

        assert isinstance(queue, ActionQueue)
        assert queue.compliance_rows == readings.compliance().rows


class TestARaiseIsNotKept:
    """A part that raises costs its asker; the next asker reads again."""

    def test_the_next_asker_reads_again(self) -> None:
        attempts: list[int] = []

        def flaky() -> MarketEnvironment:
            attempts.append(1)
            if len(attempts) == 1:
                msg = "the feed blinked"
                raise RuntimeError(msg)
            return assess_market_environment(None, None)

        readings = PageReadings(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            market_env=flaky,
            as_of=program_trading_date().date(),
            now=program_now(),
        )

        with pytest.raises(RuntimeError):
            readings.environment()
        again = readings.environment()

        assert again is readings.environment()
        assert len(attempts) == 2
