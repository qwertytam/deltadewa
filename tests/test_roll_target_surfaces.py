"""The Roll plan, the queue and the digest say one set of figures (#585)."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, NoReturn

import pytest

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.analysis.roll_target import RollTarget, target_line
from deltadewa.app.pages.design.planning.roll_plan import (
    _render_roll_plan_panel_logic,
)
from deltadewa.clock import program_now, program_trading_date
from deltadewa.formatters.values import format_date
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.portfolio.book_record import BookRecord, DividendYield
from deltadewa.reporting import queue_inputs
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.weekly_report import build_and_render
from tests.chain_builders import DIVIDEND, SPOT
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    FRED_PCT,
    FedProvider,
    fed_chain,
    feed_ips,
    held_lot,
    load_state,
    write_book,
)
from tests.layout_helpers import collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState

_STRIKES = tuple(float(k) for k in range(3000, 5001, 100))
_KEY = "roll:lot-4000"


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    write_cache_manifest(default_cache_dir(), {})


def _state(tmp_path: Path) -> ProgramState:
    """One put inside its roll window, and a chain listing a later expiry."""
    near = days_from_today(150)
    chain = fed_chain(near.date(), _STRIKES)
    later = fed_chain(days_from_today(548).date(), _STRIKES)
    chain = dataclasses.replace(chain, quotes=(*chain.quotes, *later.quotes))
    lot = dataclasses.replace(
        held_lot(4000.0),
        maturity_date=near,
        entry_spot=SPOT,
    )
    write_book(
        tmp_path,
        BookRecord(
            legs=(lot,),
            underlying_quantity=1000.0,
            dividend_yield=DividendYield(DIVIDEND, confirmed_at=program_now()),
        ),
    )
    return load_state(
        tmp_path,
        feed_ips(tmp_path),
        FedProvider(chains={"SPX": chain}, rates={"DGS1": FRED_PCT}),
    )


def _queue(state: ProgramState) -> ActionQueue:
    ips = state.ips_config
    assert ips is not None
    queue = assemble_queue(
        PageReadings(
            state,
            ips,
            market_env=lambda: assess_market_environment(
                state.market_data,
                ips.market_environment,
            ),
            as_of=program_trading_date(ips.program.timezone).date(),
            now=program_now(),
        ),
        history=(),
    )
    assert isinstance(queue, ActionQueue)
    return queue


def _digest(state: ProgramState, tmp_path: Path) -> str:
    ips = state.ips_config
    assert ips is not None
    rendered = build_and_render(
        state=state,
        ips_config=ips,
        as_of=program_trading_date(ips.program.timezone).date(),
        period_label="this week",
        export_dir=tmp_path,
    )
    assert rendered.report_markdown is not None
    return rendered.report_markdown


def _target(queue: ActionQueue) -> RollTarget:
    assert queue.roll_targets is not None
    return queue.roll_targets[_KEY]


def test_the_three_surfaces_say_the_same_figures(tmp_path: Path) -> None:
    state = _state(tmp_path)
    ips = state.ips_config
    assert ips is not None

    queue = _queue(state)
    target = _target(queue)
    line = target_line(target)
    (item,) = [i for i in queue.items if i.key == _KEY]
    panel = collect_text(
        _render_roll_plan_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips,
            queue=lambda: queue,
        ),
    )
    digest = _digest(state, tmp_path)

    assert target.net_cost is not None
    assert target.sized_contracts is not None
    assert item.how.startswith(line)
    assert line in panel
    assert line in digest
    assert target.expiry is not None
    rolls_to = f"{format_date(target.expiry)} at {target.legs[0].strike:,.0f}"
    assert "| Rolls to |" in digest
    assert f"| {rolls_to} |" in digest


def test_a_plan_that_cannot_be_built_costs_the_figures_not_the_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> NoReturn:
        msg = "deliberately broken for this test"
        raise RuntimeError(msg)

    monkeypatch.setattr(queue_inputs, "build_roll_plan", _boom)
    state = _state(tmp_path)

    queue = _queue(state)
    (item,) = [i for i in queue.items if i.key == _KEY]
    digest = _digest(state, tmp_path)

    assert queue.roll_targets is None
    assert "figures could not be worked out" in item.how
    assert "later expiry not worked out" in digest
