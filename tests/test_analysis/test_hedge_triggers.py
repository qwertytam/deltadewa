"""Tests for deltadewa.analysis.hedge_triggers."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from deltadewa.analysis.delta_ratio_text import delta_ratio_sentence
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerResult,
    HedgeTriggerThresholds,
    TriggerStatus,
    evaluate_hedge_trigger_set,
    rally_reason,
    worst_rally_from_entry,
)
from deltadewa.analysis.queue_sources import trigger_items
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import TERMS
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import IpsTriggers, load_ips_config
from deltadewa.portfolio.core import OptionPortfolio
from tests.book_helpers import FlatVolPortfolio
from tests.clock_helpers import days_from_today
from tests.ips_sections import hedge_thresholds

EXAMPLE_IPS_YAML = (
    Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
)
# #245: the real config/ips.yaml is gitignored, so these tests (which only
# compare mapped-vs-source fields, never a pinned value) exercise the
# tracked config/ips.example.yaml instead.


def _mock_portfolio(
    net_delta: float,
    underlying_qty: float,
    total_theta: float = 0.0,
    total_gamma: float = 0.0,
) -> Mock:
    """Positionless portfolio mock: crafted net_delta / equity / theta / gamma.

    With ``spot_price == underlying_qty == 100`` the gamma-drift metric
    (``|gamma| * spot / |underlying_qty|``) equals ``total_gamma``, so the
    crafted gamma is also the drift percent.
    """
    portfolio = Mock()
    portfolio.positions = []
    portfolio.unpriced_legs = ()
    portfolio.spot_price = 100.0
    portfolio.summary_stats.return_value = {
        "net_delta": net_delta,
        "underlying_quantity": underlying_qty,
        "total_theta": total_theta,
        "total_gamma": total_gamma,
    }
    return portfolio


def _metrics(
    portfolio: OptionPortfolio | Mock,
    thresholds: HedgeTriggerThresholds,
) -> HedgeTriggerResult:
    """Evaluate the trigger set and return its structured metrics."""
    return evaluate_hedge_trigger_set(portfolio, thresholds).metrics


def _action_text(result_actions: list[tuple[str, str]]) -> str:
    """Join all action descriptions for substring assertions."""
    return " ".join(desc for _, desc in result_actions)


# Seeded off the program clock, not pinned: a fixed literal drifts into
# the past under the clock-shift probe and expires the book (#321/#343).
# The 200-day expiry_bands case needs the longest runway of any test
# below, so this stays well clear of it.
_ASOF_MATURITY = days_from_today(365)


def _asof_portfolio(days_before_maturity: int) -> OptionPortfolio:
    """Single-put portfolio whose valuation date is N days before maturity."""
    portfolio = FlatVolPortfolio(
        underlying_quantity=100.0,
        spot_price=100.0,
        volatility=0.2,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    portfolio.add_position(
        strike_price=90.0,
        maturity_date=_ASOF_MATURITY,
        quantity=1,
        option_type=OptionType.PUT,
    )
    portfolio.valuation_date = _ASOF_MATURITY - timedelta(
        days=days_before_maturity,
    )
    return portfolio


class TestValuationDateDrivesExpiry:
    """Expiry/DTE triggers move with the portfolio's what-if valuation date."""

    # Seeded off the program clock — the furthest case here is 100 days
    # out, so 365 leaves plenty of runway at every clock-shift probe step.
    _MATURITY = days_from_today(365)

    def _portfolio_asof(self, days_before_maturity: int) -> OptionPortfolio:
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.2,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        portfolio.add_position(
            strike_price=90.0,
            maturity_date=self._MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )
        # A what-if valuation date, not the wall clock, sets the DTE.
        portfolio.valuation_date = self._MATURITY - timedelta(
            days=days_before_maturity,
        )
        return portfolio

    def test_a_book_with_no_option_lot_has_no_expiry_to_read(self) -> None:
        """#660: no lot is "no expiry", not a 999-day runway."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.2,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        triggers = evaluate_hedge_trigger_set(portfolio, hedge_thresholds())

        assert triggers.metrics.days_to_nearest_expiry is None
        assert triggers.expiry.status is TriggerStatus.UNAVAILABLE
        assert "999" not in triggers.expiry.reason
        assert "no option lot" in triggers.expiry.reason

    def test_far_valuation_date_is_not_urgent(self) -> None:
        """100 days out -> nearest expiry 100 days, nothing near-expiry."""
        result = _metrics(self._portfolio_asof(100), hedge_thresholds())
        assert result.days_to_nearest_expiry == 100
        assert result.near_expiry_count == 0

    def test_soon_window_exercises_the_dataframe_dte_path(self) -> None:
        """15 days out (soon-but-not-urgent) uses the valuation-date DTE."""
        result = _metrics(self._portfolio_asof(15), hedge_thresholds())
        assert result.days_to_nearest_expiry == 15
        assert result.near_expiry_count == 0

    def test_near_valuation_date_is_urgent(self) -> None:
        """5 days out (< 7-day urgent window) counts as near-expiry."""
        result = _metrics(self._portfolio_asof(5), hedge_thresholds())
        assert result.days_to_nearest_expiry == 5
        assert result.near_expiry_count == 1


class TestHedgeTriggerThresholdsFromIpsConfig:
    """Tests for HedgeTriggerThresholds.from_ips."""

    def test_maps_shared_fields(self) -> None:
        """Test that fields present in IpsConfig are mapped across."""
        ips = load_ips_config(EXAMPLE_IPS_YAML)

        thresholds = HedgeTriggerThresholds.from_ips(ips.triggers)

        assert (
            thresholds.target_delta_ratio_pct
            == ips.triggers.target_delta_ratio_pct
        )
        assert (
            thresholds.delta_ratio_deviation_warn_pct
            == ips.triggers.delta_ratio_deviation_warn_pct
        )
        assert (
            thresholds.delta_ratio_deviation_action_pct
            == ips.triggers.delta_ratio_deviation_action_pct
        )
        assert thresholds.expiry_urgent_days == ips.triggers.expiry_urgent_days
        assert thresholds.expiry_soon_days == ips.triggers.expiry_soon_days

    def test_maps_gamma_drift_bands(self) -> None:
        """The gamma-drift bands are mapped too — nothing stays unmapped now."""
        ips = load_ips_config(EXAMPLE_IPS_YAML)

        thresholds = HedgeTriggerThresholds.from_ips(ips.triggers)

        assert (
            thresholds.gamma_drift_moderate_pct
            == ips.triggers.gamma_drift_moderate_pct
        )
        assert (
            thresholds.gamma_drift_high_pct == ips.triggers.gamma_drift_high_pct
        )

    def test_from_ips_maps_triggers_section_directly(self) -> None:
        """Test from_ips accepts an IpsTriggers section directly."""
        ips = load_ips_config(EXAMPLE_IPS_YAML)

        thresholds = HedgeTriggerThresholds.from_ips(ips.triggers)

        assert (
            thresholds.delta_ratio_deviation_warn_pct
            == ips.triggers.delta_ratio_deviation_warn_pct
        )
        assert (
            thresholds.delta_ratio_deviation_action_pct
            == ips.triggers.delta_ratio_deviation_action_pct
        )


class TestIpsThresholdsMoveTriggers:
    """Each newly-mapped IPS threshold changes the trigger it drives."""

    def test_from_ips_maps_all_non_gamma_thresholds(self) -> None:
        """Distinct IPS values (not the dataclass defaults) are mapped."""
        triggers = IpsTriggers(
            delta_ratio_deviation_warn_pct=5.0,
            delta_ratio_deviation_action_pct=10.0,
            roll_at_months_remaining=9.0,
            rally_monitor_pct=5.0,
            rally_review_pct=10.0,
            rally_action_pct=15.0,
            rally_urgent_pct=20.0,
            expiry_urgent_days=9,
            expiry_soon_days=40,
            roll_review_buffer=1.5,
            target_delta_ratio_pct=90.0,
            gamma_drift_moderate_pct=2.0,
            gamma_drift_high_pct=5.0,
        )

        thresholds = HedgeTriggerThresholds.from_ips(triggers)

        assert thresholds.expiry_urgent_days == 9
        assert thresholds.expiry_soon_days == 40

    def test_expiry_soon_days_moves_the_soon_action(self) -> None:
        """A wider soon window turns a 25-DTE book into a SOON action."""
        portfolio = _asof_portfolio(days_before_maturity=25)

        narrow = _metrics(
            portfolio,
            hedge_thresholds(expiry_soon_days=21),
        )
        wide = _metrics(
            portfolio,
            hedge_thresholds(expiry_soon_days=30),
        )

        # The expiry-specific SOON action (distinct from a delta-drift one).
        assert "approaching expiration" not in _action_text(narrow.actions)
        assert "approaching expiration" in _action_text(wide.actions)

    def test_expiry_urgent_days_moves_the_urgent_count(self) -> None:
        """The urgent window decides whether a 5-DTE leg is near-expiry."""
        portfolio = _asof_portfolio(days_before_maturity=5)

        narrow = _metrics(
            portfolio,
            hedge_thresholds(expiry_urgent_days=3),
        )
        wide = _metrics(
            portfolio,
            hedge_thresholds(expiry_urgent_days=7),
        )

        assert narrow.near_expiry_count == 0  # 5 is not < 3
        assert wide.near_expiry_count == 1  # 5 < 7


class TestGammaDriftTrigger:
    """The gamma trigger fires on book-size-independent gamma drift."""

    @staticmethod
    def _gamma_action_present(result: object) -> bool:
        return any(
            "gamma drift" in desc.lower()
            for _, desc in result.actions  # type: ignore[attr-defined]
        )

    def test_low_gamma_drift_is_low_risk(self) -> None:
        """1% drift (< 2% moderate) reads LOW and emits no gamma action."""
        portfolio = _mock_portfolio(
            net_delta=90.0,
            underlying_qty=100.0,
            total_gamma=1.0,
        )

        triggers = evaluate_hedge_trigger_set(portfolio, hedge_thresholds())
        result = triggers.metrics

        assert result.gamma_drift_pct == pytest.approx(
            1.0, rel=1e-4
        )  # 1.0 * 100 / 100
        assert triggers.gamma.status is TriggerStatus.OK
        assert not self._gamma_action_present(result)

    def test_high_gamma_drift_fires(self) -> None:
        """6% drift (> 5% high) reads HIGH RISK and emits a MONITOR action.

        Raw gamma of 6 would sit far below the old inert 10/30 bands and never
        fire; normalized drift catches it.
        """
        portfolio = _mock_portfolio(
            net_delta=90.0,
            underlying_qty=100.0,
            total_gamma=6.0,
        )

        triggers = evaluate_hedge_trigger_set(portfolio, hedge_thresholds())
        result = triggers.metrics

        assert result.gamma_drift_pct == pytest.approx(6.0, rel=1e-7)
        assert triggers.gamma.status is TriggerStatus.ACTION
        assert self._gamma_action_present(result)

    def test_bands_move_the_classification(self) -> None:
        """Gamma-drift bands move a 3% book between MODERATE and HIGH."""
        portfolio = _mock_portfolio(
            net_delta=90.0,
            underlying_qty=100.0,
            total_gamma=3.0,
        )

        wide = evaluate_hedge_trigger_set(
            portfolio,
            hedge_thresholds(
                gamma_drift_moderate_pct=2.0,
                gamma_drift_high_pct=5.0,
            ),
        )
        narrow = evaluate_hedge_trigger_set(
            portfolio,
            hedge_thresholds(
                gamma_drift_moderate_pct=1.0,
                gamma_drift_high_pct=2.5,
            ),
        )

        assert wide.gamma.status is TriggerStatus.MONITOR
        assert narrow.gamma.status is TriggerStatus.ACTION

    def test_unavailable_without_underlying(self) -> None:
        """No equity position -> gamma drift is None and reads unavailable."""
        portfolio = _mock_portfolio(
            net_delta=0.0,
            underlying_qty=0.0,
            total_gamma=6.0,
        )

        triggers = evaluate_hedge_trigger_set(portfolio, hedge_thresholds())

        assert triggers.metrics.gamma_drift_pct is None
        assert triggers.gamma.status is TriggerStatus.UNAVAILABLE


class TestThetaHasNoBand:
    """Annual theta is checked once, against the carry budget (5.0.0, #587).

    The trigger set holds the reading and, when it cannot be read, why. It
    asks nothing of a reader and adds no action, whatever the cost.
    """

    def test_theta_cost_none_and_says_why(self) -> None:
        """No equity position -> theta_cost_pct None, no fabricated 0."""
        portfolio = _mock_portfolio(
            net_delta=0.0,
            underlying_qty=0.0,
            total_theta=-100.0,
        )

        triggers = evaluate_hedge_trigger_set(
            portfolio,
            hedge_thresholds(),
        )

        assert triggers.metrics.theta_cost_pct is None
        assert triggers.theta_unmeasured is not None
        assert "no underlying quantity set" in triggers.theta_unmeasured

    def test_a_high_cost_reads_and_asks_nothing(self) -> None:
        """A cost far past any old band adds no action and no band."""
        portfolio = _mock_portfolio(
            net_delta=90.0,
            underlying_qty=100.0,
            total_theta=-10_000.0,
        )

        result = _metrics(
            portfolio,
            hedge_thresholds(),
        )
        triggers = evaluate_hedge_trigger_set(portfolio, hedge_thresholds())

        assert result.theta_cost_pct is not None
        assert triggers.theta_unmeasured is None
        assert "Theta cost" not in _action_text(result.actions)
        assert "Theta" not in [t.label for t in triggers]


class TestEvaluateDeltaDriftTrigger:
    """Delta-drift banding, unavailability, and messaging (M1)."""

    def _thresholds(self, target: float = 90.0) -> HedgeTriggerThresholds:
        return hedge_thresholds(target_delta_ratio_pct=target)

    def test_at_target_holds(self) -> None:
        """A book at target reads 0.0 drift and triggers no delta action."""
        result = _metrics(
            _mock_portfolio(net_delta=90.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert result.delta_ratio_deviation_pct == pytest.approx(0.0, abs=1e-9)
        assert "delta" not in _action_text(result.actions).lower()

    def test_within_warn_holds(self) -> None:
        """Drift below the warn band raises no delta action."""
        result = _metrics(
            _mock_portfolio(net_delta=93.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert result.delta_ratio_deviation_pct == pytest.approx(3.0, rel=1e-7)
        assert "delta" not in _action_text(result.actions).lower()

    def test_monitor_band_raises_soon(self) -> None:
        """Drift in (warn, action] raises a SOON monitor action."""
        result = _metrics(
            _mock_portfolio(net_delta=97.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert result.delta_ratio_deviation_pct == pytest.approx(7.0, rel=1e-7)
        text = _action_text(result.actions)
        assert "Monitor net delta vs target" in text
        assert "🟡 SOON" in {label for label, _ in result.actions}

    def test_action_band_raises_urgent_with_target_relative_shares(
        self,
    ) -> None:
        """Drift beyond the action band raises an URGENT rebalance action.

        The share count restores the target ratio (target_net_delta - net_delta
        = 90 - 105 = -15), not full neutrality, and cites no "Section 7".
        """
        result = _metrics(
            _mock_portfolio(net_delta=105.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert result.delta_ratio_deviation_pct == pytest.approx(15.0, rel=1e-4)
        text = _action_text(result.actions)
        assert "🔴 URGENT" in {label for label, _ in result.actions}
        assert "Rebalance delta (sell 15 shares)" in text
        assert "net-delta target of 90% of the shares held" in text
        assert "Section 7" not in text

    def test_over_hedged_bands_on_magnitude(self) -> None:
        """Negative drift beyond the action band still fires (abs banding)."""
        result = _metrics(
            _mock_portfolio(net_delta=78.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert result.delta_ratio_deviation_pct == pytest.approx(
            -12.0, rel=1e-4
        )
        assert "🔴 URGENT" in {label for label, _ in result.actions}

    def test_unset_underlying_is_unavailable(self) -> None:
        """No equity position -> None drift, no verdict, no delta action."""
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(net_delta=0.0, underlying_qty=0.0),
            self._thresholds(),
        )
        result = triggers.metrics

        assert result.delta_ratio_deviation_pct is None
        assert "delta" not in _action_text(result.actions).lower()
        assert triggers.delta.status is TriggerStatus.UNAVAILABLE

    def test_target_change_moves_verdict(self) -> None:
        """The same book flips MONITOR->ACTION as the target tightens."""
        monitor = _metrics(
            _mock_portfolio(net_delta=97.0, underlying_qty=100.0),
            self._thresholds(target=90.0),
        )
        action = _metrics(
            _mock_portfolio(net_delta=97.0, underlying_qty=100.0),
            self._thresholds(target=85.0),
        )

        assert monitor.delta_ratio_deviation_pct == pytest.approx(7.0, rel=1e-7)
        assert "🟡 SOON" in {label for label, _ in monitor.actions}
        assert action.delta_ratio_deviation_pct == pytest.approx(12.0, rel=1e-4)
        assert "🔴 URGENT" in {label for label, _ in action.actions}


class TestEvaluateHedgeTriggerSet:
    """The pure core (M2.7): same bands, structured instead of printed.

    Nothing above this class was touched by the M2.7 extraction — the whole
    existing suite is the contract that the refactor did not move where any
    trigger fires. These tests cover what only the structured form exposes:
    the per-trigger status and its reason.
    """

    @staticmethod
    def _thresholds(**overrides: float) -> HedgeTriggerThresholds:
        return hedge_thresholds(**overrides)

    def test_returns_every_trigger_in_report_order(self) -> None:
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(net_delta=90.0, underlying_qty=100.0),
            self._thresholds(),
        )

        assert [t.label for t in triggers] == [
            "Net delta vs target",
            "Expiry",
            "Gamma drift",
            # Names its basis (#412): this row is the book's worst-rallied
            # leg, not the per-tranche reading the roll-status table shows.
            "Rally since entry (book — worst leg)",
        ]

    @pytest.mark.parametrize(
        ("net_delta", "expected"),
        [
            (90.0, TriggerStatus.OK),
            (97.0, TriggerStatus.MONITOR),
            (105.0, TriggerStatus.ACTION),
        ],
    )
    def test_delta_bands(
        self,
        net_delta: float,
        expected: TriggerStatus,
    ) -> None:
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(net_delta=net_delta, underlying_qty=100.0),
            self._thresholds(),
        )

        assert triggers.delta.status is expected

    @pytest.mark.parametrize(
        ("gamma", "expected"),
        [
            (1.0, TriggerStatus.OK),
            (3.0, TriggerStatus.MONITOR),
            (7.0, TriggerStatus.ACTION),
        ],
    )
    def test_gamma_bands(
        self,
        gamma: float,
        expected: TriggerStatus,
    ) -> None:
        # _mock_portfolio's spot == underlying_qty == 100 makes the crafted
        # gamma equal the drift percent.
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(
                net_delta=90.0,
                underlying_qty=100.0,
                total_gamma=gamma,
            ),
            self._thresholds(),
        )

        assert triggers.gamma.status is expected

    @pytest.mark.parametrize(
        ("days", "expected"),
        [
            (200, TriggerStatus.OK),
            (14, TriggerStatus.MONITOR),
            (3, TriggerStatus.ACTION),
        ],
    )
    def test_expiry_bands(self, days: int, expected: TriggerStatus) -> None:
        triggers = evaluate_hedge_trigger_set(
            _asof_portfolio(days),
            self._thresholds(),
        )

        assert triggers.expiry.status is expected

    def test_missing_underlying_is_unavailable_not_ok(self) -> None:
        """Three metrics can't be measured without an equity position.

        UNAVAILABLE must be its own status: folding it into OK would show a
        green book that was never actually measured.
        """
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(net_delta=0.0, underlying_qty=0.0),
            self._thresholds(),
        )

        assert triggers.delta.status is TriggerStatus.UNAVAILABLE
        assert triggers.gamma.status is TriggerStatus.UNAVAILABLE
        for trigger in (triggers.delta, triggers.gamma):
            assert "no underlying quantity set" in trigger.reason
        assert triggers.theta_unmeasured is not None
        assert "no underlying quantity set" in triggers.theta_unmeasured

    def test_every_reason_states_the_reading_and_the_threshold(self) -> None:
        """A verdict word alone is not a reason — the roll table's rule."""
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(
                net_delta=97.0,
                underlying_qty=100.0,
                total_theta=-1.0,
                total_gamma=3.0,
            ),
            self._thresholds(),
        )

        assert "the deviation is +7.0 pp from target" in triggers.delta.reason
        assert "inner line 5 pp, outer line 10 pp" in triggers.delta.reason
        assert "inner line 2%" in triggers.gamma.reason

    def test_thresholds_come_from_the_ips(self) -> None:
        """from_ips maps every band, so none stays on a dataclass literal."""
        ips = load_ips_config(EXAMPLE_IPS_YAML)
        triggers = evaluate_hedge_trigger_set(
            _mock_portfolio(net_delta=97.0, underlying_qty=100.0),
            HedgeTriggerThresholds.from_ips(ips.triggers),
        )

        assert (
            f"the target keeps {ips.triggers.target_delta_ratio_pct:.1f}%"
            in triggers.delta.reason
        )


class TestBookLevelRallyTrigger:
    """#297: one book-level reading of a per-tranche quantity."""

    @staticmethod
    def _book(*legs: tuple[float, float | None, int]) -> OptionPortfolio:
        """Build a book from ``(strike, entry_spot, quantity)`` triples."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=120.0,
            volatility=0.2,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        for strike, entry_spot, quantity in legs:
            portfolio.add_position(
                strike_price=strike,
                maturity_date=days_from_today(400),
                quantity=quantity,
                option_type=(
                    OptionType.PUT if quantity > 0 else OptionType.CALL
                ),
            )
            portfolio.positions[-1].entry_spot = entry_spot
        return portfolio

    def test_reports_the_worst_leg_and_names_it(self) -> None:
        """A max must hand back a pointer, or the reader cannot act."""
        book = self._book((90.0, 110.0, 1), (80.0, 100.0, 1))

        worst = worst_rally_from_entry(book)

        assert worst is not None
        rally, leg = worst
        assert rally == pytest.approx(20.0)
        assert leg == "PUT 80"

    def test_short_and_call_legs_are_not_protection(self) -> None:
        book = self._book((90.0, 110.0, 1), (130.0, 50.0, -1))

        worst = worst_rally_from_entry(book)

        assert worst is not None
        assert worst[1] == "PUT 90"

    def test_unavailable_when_no_leg_records_an_entry_spot(self) -> None:
        """Degenerate case: unmeasurable, which is not a 0% rally."""
        book = self._book((90.0, None, 1))

        assert worst_rally_from_entry(book) is None

    def test_empty_book_is_unavailable(self) -> None:
        """Degenerate case: empty."""
        assert worst_rally_from_entry(self._book()) is None

    def test_single_leg_is_its_own_worst(self) -> None:
        """Degenerate case: one leg."""
        worst = worst_rally_from_entry(self._book((90.0, 100.0, 1)))

        assert worst is not None
        assert worst[0] == pytest.approx(20.0)

    def test_all_identical_legs_report_that_rally(self) -> None:
        """Degenerate case: nothing to choose between."""
        book = self._book((90.0, 100.0, 1), (90.0, 100.0, 1))

        worst = worst_rally_from_entry(book)

        assert worst is not None
        assert worst[0] == pytest.approx(20.0)

    def test_bands_map_onto_three_statuses_and_name_the_band(self) -> None:
        t = hedge_thresholds()

        assert rally_reason((2.0, "PUT 90"), t).status is TriggerStatus.OK
        assert rally_reason((7.0, "PUT 90"), t).status is TriggerStatus.MONITOR
        assert rally_reason((17.0, "PUT 90"), t).status is TriggerStatus.ACTION
        assert rally_reason(None, t).status is TriggerStatus.UNAVAILABLE
        assert "PUT 90" in rally_reason((17.0, "PUT 90"), t).reason

    def test_unavailable_is_not_reported_as_ok(self) -> None:
        """A metric that could not be measured must never read as fine."""
        reason = rally_reason(None, hedge_thresholds())

        assert reason.status is not TriggerStatus.OK
        assert "cannot be measured" in reason.reason

    def test_from_ips_maps_the_rally_bands(self) -> None:
        """#297: the key that was validated and read by nothing.

        Deliberately built from values that are NOT the dataclass defaults.
        Reading these off ``ips.example.yaml`` proves nothing: it ships
        5.0/15.0, which are exactly the defaults, so an unmapped field would
        pass — and did, until policy-leak-checker caught it. This is the
        same trap ``test_from_ips_maps_all_non_gamma_thresholds`` above
        already guards against.
        """
        triggers = replace(
            load_ips_config(EXAMPLE_IPS_YAML).triggers,
            rally_monitor_pct=6.5,
            rally_action_pct=17.5,
        )

        thresholds = HedgeTriggerThresholds.from_ips(triggers)

        assert thresholds.rally_monitor_pct == pytest.approx(6.5)
        assert thresholds.rally_action_pct == pytest.approx(17.5)
        assert hedge_thresholds().rally_monitor_pct != pytest.approx(6.5)
        assert hedge_thresholds().rally_action_pct != pytest.approx(17.5)


class TestTheDeltaRatioTargetMeansOneThing:
    """#661: one sentence says what the target means, wherever it is read.

    The trigger measures net delta (options and shares together) against the
    equity's delta. The sentence says both ways round, and the trigger row,
    the queue item and the digest all print the trigger's reason, so they
    cannot read two ways.
    """

    def test_net_delta_at_the_target_share_is_no_deviation(self) -> None:
        thresholds = hedge_thresholds()
        target = thresholds.target_delta_ratio_pct
        portfolio = _mock_portfolio(net_delta=target, underlying_qty=100.0)

        triggers = evaluate_hedge_trigger_set(portfolio, thresholds)

        assert triggers.metrics.delta_ratio_deviation_pct == pytest.approx(0.0)

    def test_the_reason_opens_with_the_one_sentence(self) -> None:
        thresholds = hedge_thresholds()
        target = thresholds.target_delta_ratio_pct
        portfolio = _mock_portfolio(net_delta=target - 4.0, underlying_qty=100)

        reason = evaluate_hedge_trigger_set(portfolio, thresholds).delta.reason

        assert reason.startswith(
            delta_ratio_sentence(net_pct=target - 4.0, target_pct=target),
        )

    def test_the_registered_sentence_is_the_same_text(self) -> None:
        said = sentence(
            "triggers.delta_ratio",
            context=Context.DETAIL,
            net=86.0,
            gross=14.0,
            target=90.0,
            pp=-4.0,
        )

        assert said == delta_ratio_sentence(net_pct=86.0, target_pct=90.0)

    def test_the_queue_item_reads_the_same_reason(self) -> None:
        thresholds = hedge_thresholds()
        target = thresholds.target_delta_ratio_pct
        far = thresholds.delta_ratio_deviation_action_pct + 1.0
        portfolio = _mock_portfolio(net_delta=target - far, underlying_qty=100)
        triggers = evaluate_hedge_trigger_set(portfolio, thresholds)

        (item,) = [
            i
            for i in trigger_items(triggers, stale=False)
            if i.key == "trigger:delta"
        ]

        assert item.why == triggers.delta.reason

    def test_the_word_key_says_both_ways_round(self) -> None:
        (term,) = [t for t in TERMS if t.word == "Delta-ratio target"]

        assert "keeps after the hedge" in term.gloss
        assert "the hedge offsets the rest" in term.gloss
