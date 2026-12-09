"""The drawdown row: the book's net loss in the IPS crash (#547).

Every book here is invented. The first group pins the figure, the second the
compliance row it makes, and the last the two places that read a row's
**side** (which edge it is beyond) and its **direction** (which way the hedge
should move) as one thing: this row is over a ceiling and asks to add.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime

import pytest

from deltadewa.analysis.breach_escalation import (
    BreachState,
    Lapse,
    breach_standings,
)
from deltadewa.analysis.compliance import HedgeDirection, IpsComplianceRow
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_convexity_pct,
)
from deltadewa.analysis.drawdown import CrashLossGrading, grade_crash_loss
from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    ips_anchor_dials,
)
from deltadewa.analysis.runs import Run, breach_key
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import (
    IpsConfig,
    IpsDrawdown,
    IpsSizing,
    load_ips_config,
)
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.decisions import (
    BreachChoice,
    BreachDecision,
    BreachDirection,
    ReviewLog,
)
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.reporting.weekly_snapshot import breach_readings
from tests.book_helpers import FlatVolPortfolio
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import EXAMPLE_IPS
from tests.ips_sections import BREACH_ESCALATION
from tests.queue_helpers import queue_of

_SPOT = 5000.0
_METRIC = "Net loss (-25% shock)"


def _ips(*, tolerance: float = 15.0, beta: float = 1.0) -> IpsConfig:
    return dataclasses.replace(
        load_ips_config(EXAMPLE_IPS),
        drawdown=IpsDrawdown(max_tolerance_pct=tolerance),
        sizing=IpsSizing(portfolio_beta=beta),
    )


def _book(contracts: int = 10, *, shares: float = 1000.0) -> OptionPortfolio:
    book = FlatVolPortfolio(
        spot_price=_SPOT,
        underlying_quantity=shares,
        volatility=0.20,
        risk_free_rate=0.04,
        dividend_yield=0.0,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    if contracts:
        book.add_position(
            strike_price=4500.0,
            maturity_date=days_from_today(400),
            quantity=contracts,
            option_type=OptionType.PUT,
        )
    return book


class TestTheFigure:
    def test_an_unhedged_book_loses_the_whole_crash(self) -> None:
        grading = grade_crash_loss(_book(0), _ips())

        assert grading.loss_pct == pytest.approx(25.0)
        assert grading.meets is False

    def test_at_beta_one_it_is_the_monitors_net_figure(self) -> None:
        """One loss, whether read off /monitor or off the strip."""
        ips, book = _ips(), _book()
        dials = ips_anchor_dials(book, ips)
        scenario = build_scenario(
            book,
            ips,
            spot_pct=dials.spot_pct,
            vol_points=dials.vol_points,
            quantity=dials.quantity,
        )

        grading = grade_crash_loss(book, ips)

        assert grading.loss_pct == pytest.approx(
            -scenario.net / scenario.book_notional * 100,
        )

    def test_at_beta_one_it_is_the_depth_less_the_convexity(self) -> None:
        """So a floor of depth minus tolerance passes and fails with it."""
        ips, book = _ips(), _book()
        convexity = crash_convexity_pct(
            book,
            shock=CrashShock.from_ips(ips.convexity),
        )
        assert convexity is not None

        assert grade_crash_loss(book, ips).loss_pct == pytest.approx(
            25.0 - convexity,
        )

    def test_beta_moves_the_underlying_and_not_the_hedge(self) -> None:
        plain = grade_crash_loss(_book(), _ips()).loss_pct
        high = grade_crash_loss(_book(), _ips(beta=1.2)).loss_pct
        assert plain is not None
        assert high is not None

        assert high - plain == pytest.approx(0.2 * 25.0)

    @pytest.mark.parametrize(
        ("loss", "meets", "shown"),
        [
            (15.0, True, "15.0%"),
            (15.04, False, "15.04%"),
            (-3.25, True, "none (net gain 3.2%)"),
        ],
    )
    def test_the_tolerance_is_inclusive_and_never_contradicted(
        self,
        loss: float,
        meets: bool,
        shown: str,
    ) -> None:
        grading = CrashLossGrading(loss, 15.0, -25.0, 1.0)

        assert grading.meets is meets
        assert grading.display(of=None) == shown

    def test_no_underlying_is_unmeasured(self) -> None:
        grading = grade_crash_loss(_book(shares=0.0), _ips())

        assert grading.loss_pct is None
        assert grading.meets is None
        assert grading.display(of=None) == "—"


def _row(contracts: int, **policy: float) -> IpsComplianceRow:
    ips = _ips(**policy)
    section = build_ips_compliance(
        *compliance_sections_at_ips_anchor(_book(contracts), ips),
    )
    (row,) = (r for r in section.rows if r.metric == _METRIC)
    return row


class TestTheRow:
    def test_a_breach_is_over_the_ceiling_and_asks_to_add(self) -> None:
        row = _row(0)

        assert row.passes is False
        assert row.direction is HedgeDirection.ADD
        assert row.side is BreachDirection.ABOVE
        assert row.band_key == "drawdown.max_tolerance_pct"
        assert row.target == "≤ 15% of book"
        assert row.ceiling == pytest.approx(15.0)
        assert row.floor is None

    def test_a_pass_names_no_direction_or_side(self) -> None:
        row = _row(0, tolerance=30.0)

        assert row.passes is True
        assert row.direction is None
        assert row.side is None
        assert row.action is None

    def test_a_beta_other_than_one_is_said_beside_the_target(self) -> None:
        assert _row(0, beta=1.2).target.endswith(
            "(underlying at beta 1.2 to SPX)"
        )


def _floor_row() -> IpsComplianceRow:
    return IpsComplianceRow(
        metric="Crash convexity (-25% shock)",
        target="an invented band",
        actual="5.0%",
        passes=False,
        direction=HedgeDirection.ADD,
        reading=5.0,
        floor=10.0,
        ceiling=20.0,
        band_key="convexity.target_min_pct",
    )


class TestItVotesByDirectionAndEscalatesBySide:
    def test_with_a_row_below_its_floor_it_is_one_item_to_add(self) -> None:
        """Both ask to add: no conflict, and no decision in the first week."""
        queue = queue_of(_ips(), rows=[_floor_row(), _row(0)])

        (item,) = (i for i in queue.items if i.key.startswith("breach"))
        assert "Add to the hedge" in item.how
        assert "Decision needed" not in item.what

    def test_a_loss_grown_materially_asks_again(self) -> None:
        """Further over the ceiling re-arms an accepted breach."""
        row = _row(0)  # loses 25%
        # As the review records it and the weekly snapshot keeps it: both
        # take the edge from the row, so a wrong one never re-arms.
        assert row.side is not None
        decided = BreachDecision(
            decision_id="an-id",
            metric=_METRIC,
            direction=row.side,
            choice=BreachChoice.ACCEPT,
            decided_at=datetime(2027, 3, 1, 12, tzinfo=UTC),
            written_by="test",
            reason="an invented reason",
            revisit_if="an invented condition",
            review_by=date(2027, 9, 1),
            act_by=None,
            band_at_decision=(None, 15.0),
            reading_at_decision=17.0,
        )

        @dataclasses.dataclass(frozen=True)
        class _Snap:
            as_of: date
            breach_readings: tuple[tuple[str, str, float], ...]

        standing = breach_standings(
            [row],
            runs={
                breach_key(_METRIC): Run(
                    breach_key(_METRIC),
                    9,
                    date(2027, 3, 17),
                ),
            },
            log=ReviewLog(decisions=(decided,)),
            history=(_Snap(date(2027, 3, 10), breach_readings([row])),),
            policy=BREACH_ESCALATION,
            as_of=date(2027, 3, 17),
        )[_METRIC]

        assert standing.state is BreachState.DECISION_NEEDED
        assert standing.lapse is Lapse.WORSE
