"""One lot nothing prices, on every panel that grades or lists lots (A1).

A reading that needs every lot's price is unmeasured. One that needs only a
contract's own terms (its expiry, its entry spot) counts the lot. A panel
that lists lots names it. The unpriced lot here is the one that matters
most: days from expiry and far from its entry spot, so any reading that
skipped it would come out comfortably inside its band.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.cache import ScenarioGridCache
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerThresholds,
    TriggerStatus,
    evaluate_hedge_trigger_set,
)
from deltadewa.analysis.monetization import (
    build_monetization_plan,
    compute_hedge_gain_pct,
)
from deltadewa.analysis.runs import roll_key, roll_runs
from deltadewa.app.factory import create_app
from deltadewa.app.pages import monitor
from deltadewa.app.pages.design import book as design_book
from deltadewa.app.pages.design.exploration import (
    monte_carlo,
    spot_vol,
    time_price,
    vega_term,
    volatility_profile,
)
from deltadewa.app.pages.design.planning import (
    delta_drift,
    hedge_triggers,
    monetization,
    position_aging,
    roll_plan,
    roll_status,
    skew_beta,
)
from deltadewa.clock import program_trading_date
from deltadewa.ips_config import load_ips_config
from deltadewa.reporting.weekly_report import build_and_render
from deltadewa.reporting.weekly_snapshot import (
    WeeklySnapshot,
    diff_snapshots,
)
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    STRIKES,
    book_record,
    feed_ips,
    held_lot,
    load_state,
    make_provider,
    write_book,
)
from tests.layout_helpers import collect_text, find_by_class
from tests.queue_helpers import NO_QUEUE
from tests.test_app.conftest import EXAMPLE_IPS

if TYPE_CHECKING:
    from pathlib import Path

    from dash.development.base_component import Component

    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.state import ProgramState

#: A strike the standard chain does not list, with no fill recorded.
_UNLISTED = 3750.0
_DAYS_LEFT = 5
#: Well below the 5,000 spot: a rally past every band.
_ENTRY_SPOT = 3900.0


def _urgent_lot(quantity: int = 10):
    return replace(
        held_lot(_UNLISTED, quantity),
        maturity_date=days_from_today(_DAYS_LEFT),
        entry_spot=_ENTRY_SPOT,
        entry_premium=12.0,
    )


def _state(tmp_path: Path, *, priced: bool = True, quantity: int = 10):
    """A book with the urgent unpriced lot, beside one priced lot or none."""
    base = book_record((STRIKES[0],))
    held = tuple(
        replace(leg, entry_premium=50.0) for leg in base.legs if priced
    )
    write_book(tmp_path, replace(base, legs=(*held, _urgent_lot(quantity))))
    state = load_state(tmp_path, feed_ips(tmp_path), make_provider())
    assert len(state.portfolio.unpriced_legs) == 1
    assert len(state.portfolio.positions) == len(held)
    return state


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _ips(state: ProgramState) -> IpsConfig:
    assert state.ips_config is not None
    return state.ips_config


class TestTheHedgeTriggers:
    def test_what_needs_every_price_is_unmeasured(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)

        triggers = evaluate_hedge_trigger_set(
            state.portfolio,
            HedgeTriggerThresholds.from_ips(_ips(state).triggers),
        )

        for reading in (triggers.delta, triggers.gamma):
            assert reading.status is TriggerStatus.UNAVAILABLE
            assert reading.reason.startswith("1 lot is not priced")
        assert triggers.theta_unmeasured is not None
        assert triggers.theta_unmeasured.startswith("1 lot is not priced")
        assert triggers.metrics.delta_ratio_deviation_pct is None
        assert triggers.metrics.theta_cost_pct is None
        assert triggers.metrics.gamma_drift_pct is None

    def test_expiry_and_rally_count_the_lot(self, tmp_path: Path) -> None:
        state = _state(tmp_path)

        triggers = evaluate_hedge_trigger_set(
            state.portfolio,
            HedgeTriggerThresholds.from_ips(_ips(state).triggers),
        )

        assert triggers.metrics.days_to_nearest_expiry == _DAYS_LEFT
        assert triggers.metrics.near_expiry_count == 1
        assert triggers.expiry.status is TriggerStatus.ACTION
        assert triggers.rally.status is TriggerStatus.ACTION
        assert "PUT 3,750" in triggers.rally.reason

    def test_the_panel_never_says_every_trigger_is_inside_its_band(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)

        text = collect_text(
            hedge_triggers._render_hedge_triggers_panel_logic(
                portfolio=state.portfolio,
                ips_config=_ips(state),
                queue=lambda: NO_QUEUE,
            ),
        )

        assert "1 lot is not priced" in text
        assert "every trigger is inside its band" not in text


class TestTheConvexityCliff:
    def test_the_nearer_unpriced_put_sets_it(self, tmp_path: Path) -> None:
        state = _state(tmp_path)

        days = PortfolioAnalyzer(
            state.portfolio,
        ).calculate_convexity_cliff_days(cliff_threshold_days=150)

        assert days == 0


class TestMonetization:
    def test_a_gain_over_the_other_puts_is_not_the_hedges(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)

        plan = build_monetization_plan(state.portfolio, _ips(state))

        assert compute_hedge_gain_pct(state.portfolio) is None
        assert plan.gain_basis == "unpriced"
        assert plan.current_gain_pct is None
        assert not any(step.triggered for step in plan.steps)
        text = collect_text(monetization._monetization_panel_view(plan))
        assert "1 lot is not priced (a held long put)" in text
        assert "Current hedge gain" not in text
        assert "No entry price" not in text

    def test_an_unpriced_short_put_does_not_block_it(
        self,
        tmp_path: Path,
    ) -> None:
        """The gain is over the protective puts, and all of those price."""
        state = _state(tmp_path, quantity=-10)

        plan = build_monetization_plan(state.portfolio, _ips(state))

        assert plan.gain_basis == "paid"
        assert plan.unevaluated_reason is None


class TestThePanelsThatListLots:
    @pytest.mark.parametrize(
        ("render", "lead"),
        [
            (roll_plan._render_roll_plan_panel_logic, "No roll plan for"),
            (roll_status._render_roll_panel_logic, "No roll action for"),
            (
                position_aging._render_position_aging_panel_logic,
                "Left out of the buckets and the calendar:",
            ),
        ],
    )
    @pytest.mark.parametrize("priced", [True, False])
    def test_each_names_the_lot_and_its_days_to_run(
        self,
        tmp_path: Path,
        render,
        lead: str,
        priced: bool,
    ) -> None:
        state = _state(tmp_path, priced=priced)

        queued = (
            {}
            if render is position_aging._render_position_aging_panel_logic
            else {"queue": lambda: NO_QUEUE}
        )

        text = collect_text(
            render(
                portfolio=state.portfolio,
                ips_config=_ips(state),
                **queued,
            ),
        )

        assert lead in text
        assert f"({_DAYS_LEFT} days to expiry): not measured." in text
        assert "No positions in the book yet" not in text
        assert "Add a position" not in text


def _totals_panels(book: OptionPortfolio) -> dict[str, Component]:
    """Render every /design panel that totals or averages the priced lots."""
    cache = ScenarioGridCache()
    return {
        "net delta": design_book._net_delta_readout(portfolio=book),
        "delta drift": delta_drift._render_delta_drift_panel_logic(
            portfolio=book,
        ),
        "skew exposure": skew_beta._render_skew_beta_panel_logic(
            portfolio=book,
            ips_config=load_ips_config(EXAMPLE_IPS),
        ),
        "vega term": vega_term._render_vega_term_panel_logic(
            portfolio=book,
            ips_config=load_ips_config(EXAMPLE_IPS),
        ),
        "volatility profile": (
            volatility_profile._render_volatility_profile_panel_logic(
                portfolio=book,
            )
        ),
        "monte carlo": monte_carlo._render_mc_panel_logic(
            portfolio=book,
            num_paths=200,
            horizon_days=None,
            expected_return_pct=None,
            seed=1,
        ),
        "spot x vol": spot_vol._render_spot_vol_panel_logic(
            portfolio=book,
            cache=cache,
            spot_pct=10,
            vol_pct=10,
            resolution=3,
            days_forward=0,
            metric="pnl",
        ),
        "time x price": time_price._render_time_price_panel_logic(
            portfolio=book,
            cache=cache,
            spot_pct=10,
            num_time_steps=3,
            num_price_steps=3,
            metric="pnl",
        ),
    }


class TestThePanelsThatTotalTheBook:
    """A total over the priced lots says which it leaves out, where it is."""

    def test_each_names_what_it_leaves_out(self, tmp_path: Path) -> None:
        panels = _totals_panels(_state(tmp_path).portfolio)

        for name, panel in panels.items():
            text = collect_text(panel)
            assert "These figures leave out" in text, name
            assert f"({_DAYS_LEFT} days to expiry)" in text, name

    def test_with_nothing_priced_there_is_the_note_and_no_figure(
        self,
        tmp_path: Path,
    ) -> None:
        panels = _totals_panels(_state(tmp_path, priced=False).portfolio)

        for name, panel in panels.items():
            text = collect_text(panel)
            assert text.startswith("These figures leave out"), name
            assert text.endswith("Market data says why."), name

    def test_a_fully_priced_book_says_nothing(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        book = load_state(
            tmp_path,
            feed_ips(tmp_path),
            make_provider(),
        ).portfolio

        for name, panel in _totals_panels(book).items():
            assert "leave out" not in collect_text(panel), name


class TestMonitorAndDigest:
    def test_the_decision_row_gives_the_real_reason(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        app = create_app(
            state=state,
            market_data=make_provider(),
            ips_config=state.ips_config,
        )

        text = collect_text(monitor.render(app))

        assert "convexity not measured — 1 lot is not priced" in text
        assert "no underlying position" not in text

    @pytest.mark.parametrize("priced", [True, False])
    def test_monitor_shows_no_whole_book_figure(
        self,
        tmp_path: Path,
        priced: bool,
    ) -> None:
        state = _state(tmp_path, priced=priced)
        app = create_app(
            state=state,
            market_data=make_provider(),
            ips_config=state.ips_config,
        )
        layout = monitor.render(app)

        panel = find_by_class(layout, "scenario-explorer")

        assert panel is not None
        text = collect_text(panel)
        assert text.startswith("Not measured while a lot is not priced")
        assert f"({_DAYS_LEFT} days to expiry)" in text
        assert ("/design shows the priced lots' figures" in text) is priced
        for figure in ("Annual carry", "Hedge value", "Offset ratio", "$"):
            assert figure not in text
        assert "payoff-curve" not in str(layout)
        total = find_by_class(layout, "position-detail-total")
        assert total is not None
        assert collect_text(total).endswith("not measured")
        assert "$" not in collect_text(total)
        # A contract count needs no price: every held lot is in it.
        held = sum(leg.quantity for leg in state.record.legs)
        assert f"{held:,}" in collect_text(total)

    def test_a_priced_book_keeps_its_scenario_and_total(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())
        app = create_app(
            state=state,
            market_data=make_provider(),
            ips_config=state.ips_config,
        )
        layout = monitor.render(app)

        panel = find_by_class(layout, "cost-block")

        assert panel is not None
        assert "$" in collect_text(panel)
        total = find_by_class(layout, "position-detail-total")
        assert total is not None
        assert "$" in collect_text(total)

    def test_the_digest_shows_no_whole_book_figure(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        ips = _ips(state)

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=program_trading_date(ips.program.timezone).date(),
            period_label="unpriced",
            export_dir=tmp_path,
        )

        note = "1 lot is not priced: no figure for the whole book is shown"
        assert rendered.report_markdown is not None
        assert rendered.report_html is not None
        for body, heading in (
            (rendered.report_markdown, "## {}. "),
            (rendered.report_html, "<h2>{}. "),
        ):
            for number in (1, 2, 4):
                section = body.split(heading.format(number))[1]
                section = section.split(heading.format(number + 1))[0]
                assert note in section, number
                assert "not measured" in section, number
                assert "$" not in section, number

    def test_the_digest_gives_no_advisory_and_says_why(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        ips = _ips(state)

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=program_trading_date(ips.program.timezone).date(),
            period_label="unpriced",
            export_dir=tmp_path,
        )

        assert rendered.report_markdown is not None
        assert rendered.report_html is not None
        for body in (rendered.report_markdown, rendered.report_html):
            assert "1 lot is not priced (a held long put)" in body
            assert "Estimated value to harvest" not in body
            assert "cost basis unavailable" not in body


class TestWeekOverWeek:
    """A lot that stops being priced must not read as a roll resolved."""

    @pytest.mark.parametrize(("left_out", "restarts"), [(1, True), (0, False)])
    def test_the_running_total_starts_again_after_a_week_left_out(
        self,
        week: WeeklySnapshot,
        tmp_path: Path,
        left_out: int,
        restarts: bool,
    ) -> None:
        """It cannot be carried across a week that priced only some lots."""
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())
        ips = _ips(state)
        today = program_trading_date(ips.program.timezone).date()
        started = today - timedelta(days=28)
        earlier = replace(
            week,
            as_of=today - timedelta(days=7),
            carry_since=started,
            cumulative_carry_cost=12_345.0,
            unpriced_lots=left_out,
        )
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True, exist_ok=True)
        for old in weekly.glob("snapshot-*.json"):
            old.unlink()
        (weekly / f"snapshot-{earlier.as_of.isoformat()}.json").write_text(
            json.dumps(earlier.to_json_dict()),
            encoding="utf-8",
        )

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=today,
            period_label="priced again",
            export_dir=tmp_path,
        )

        snapshot = rendered.digest.snapshot
        # A restart's total covers the week since the unpriced snapshot.
        restarted = today - timedelta(days=7)
        assert snapshot.carry_since == (restarted if restarts else started)
        assert bool(snapshot.cumulative_carry_cost < 12_345.0) is restarts
        assert rendered.report_markdown is not None
        said = "running carry total starts again" in rendered.report_markdown
        assert said is restarts

    @pytest.fixture
    def week(self, tmp_path: Path) -> WeeklySnapshot:
        state = _state(tmp_path)
        ips = _ips(state)
        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=program_trading_date(ips.program.timezone).date(),
            period_label="unpriced",
            export_dir=tmp_path,
        )
        return rendered.digest.snapshot

    def test_the_snapshot_records_the_lot_left_out(
        self,
        week: WeeklySnapshot,
    ) -> None:
        assert week.unpriced_lots == 1
        assert WeeklySnapshot.from_json_dict(week.to_json_dict()) == week

    def test_a_falling_roll_verdict_says_a_lot_was_left_out(
        self,
        week: WeeklySnapshot,
    ) -> None:
        before = replace(
            week,
            as_of=week.as_of - timedelta(days=7),
            worst_roll_verdict="ROLL",
            worst_roll_action="ROLL NOW",
            unpriced_lots=0,
        )
        now = replace(week, worst_roll_verdict="HOLD", worst_roll_action="HOLD")

        (crossing,) = [
            change
            for change in diff_snapshots(before, now).crossings
            if change.label == "Worst leg's plan action"
        ]

        assert crossing.detail.startswith("ROLL NOW \u2192 HOLD")
        assert "this week 1 lot is not priced" in crossing.detail
        assert "the week before" not in crossing.detail

    @pytest.mark.parametrize(("unpriced", "longer"), [(1, True), (0, False)])
    def test_a_run_that_stops_on_an_unpriced_week_may_be_longer(
        self,
        week: WeeklySnapshot,
        unpriced: int,
        longer: bool,
    ) -> None:
        key = roll_key(None, "a-lot")
        before = replace(
            week,
            as_of=week.as_of - timedelta(days=7),
            roll_now_keys=(),
            worst_roll_verdict="HOLD",
            unpriced_lots=unpriced,
        )

        runs = roll_runs((before,), [key], today=week.as_of)

        assert runs[key].weeks == 1
        assert runs[key].may_be_longer is longer
