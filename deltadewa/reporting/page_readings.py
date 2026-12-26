"""One page load's readings, each taken once (12b.1, #549).

``/monitor`` used to assess the market environment and grade the IPS rows more
than once a load: its decisions panel, its market data panel, the freshness
header and the action queue each took their own, so two panels could read two
assessments, and agreed only because the feed answers from one cache.
:class:`PageReadings` is the per-request memo. A surface builds one and hands
it to everything that reads: the action queue
(:func:`~deltadewa.reporting.queue_inputs.assemble_queue`), the five cards, the
headline numbers and the panels. A reading is **agreed by construction**, not
by a test that two calls happen to match.

**Each part is read inside the first guard that asks for it.** Nothing is read
at construction, and a part that raises is not remembered, so the next asker
tries again inside its own guard. A raise costs the panels that need that part
and nothing else (#363).

It is per load. A dial callback keeps its own build, and so does each
``/design`` callback.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerThresholds,
    evaluate_hedge_trigger_set,
)
from deltadewa.analysis.monetization import build_monetization_plan
from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    ips_anchor_dials,
)
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import (
    build_ips_compliance,
    decision_result,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date, datetime

    from deltadewa.analysis.compliance import IpsComplianceSection
    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.hedge_triggers import HedgeTriggerSet
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.monitor_scenario import ScenarioResult
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.ips_config import IpsConfig
    from deltadewa.reporting.compliance_sections import ComplianceSections
    from deltadewa.state import ProgramState

__all__ = ["PageReadings"]

_T = TypeVar("_T")


class PageReadings:
    """The readings one load shares, each read once and on demand.

    Attributes:
        state: The loaded program state.
        ips_config: The program's policy.
        as_of: The program's day.
        now: The instant the feed's age is graded at.

    """

    def __init__(
        self,
        state: ProgramState,
        ips_config: IpsConfig,
        *,
        market_env: Callable[[], MarketEnvironment],
        as_of: date,
        now: datetime,
    ) -> None:
        """Hold what a load reads from; read nothing yet.

        Args:
            state: The loaded program state.
            ips_config: The program's policy.
            market_env: Gives the market-environment assessment. A callable,
                so that a fetch that raises is inside the guard of the first
                reader that asks.
            as_of: The program's day.
            now: The instant the feed's age is graded at.

        """
        self.state = state
        self.ips_config = ips_config
        self.as_of = as_of
        self.now = now
        self._market_env = market_env
        self._taken: dict[str, Any] = {}

    def once(self, name: str, read: Callable[[], _T]) -> _T:
        """Return the reading *name*, taking it on the first ask.

        A raise is not stored: the next asker reads again, inside its own
        guard, so one asker's failure never hides the reading from another.
        """
        if name not in self._taken:
            self._taken[name] = read()
        found: _T = self._taken[name]
        return found

    def environment(self) -> MarketEnvironment:
        """Return the assessed market environment: the load's only one."""
        return self.once("environment", self._market_env)

    def sections(self) -> ComplianceSections:
        """Return the four IPS readings at the anchor for the priced book."""
        return self.once(
            "sections",
            lambda: compliance_sections_at_ips_anchor(
                self.state.portfolio,
                self.ips_config,
            ),
        )

    def compliance(self) -> IpsComplianceSection:
        """Return the graded IPS rows: the one definition of "in policy"."""
        return self.once(
            "compliance",
            lambda: build_ips_compliance(*self.sections()),
        )

    def roll_records(self) -> list[RollStatusRecord]:
        """Return each priced leg's roll status."""
        return self.once(
            "roll_records",
            lambda: evaluate_roll_status(
                self.state.portfolio,
                self.ips_config,
            ),
        )

    def triggers(self) -> HedgeTriggerSet:
        """Return the hedge rebalance triggers."""
        return self.once(
            "triggers",
            lambda: evaluate_hedge_trigger_set(
                self.state.portfolio,
                HedgeTriggerThresholds.from_ips(self.ips_config.triggers),
            ),
        )

    def monetization(self) -> MonetizationPlan:
        """Return the advisory monetization plan."""
        return self.once(
            "monetization",
            lambda: build_monetization_plan(
                self.state.portfolio,
                self.ips_config,
                market_env=self.environment(),
            ),
        )

    def decision(self) -> DecisionResult | None:
        """Return the market-timing verdict, or ``None`` with no policy."""
        return self.once(
            "decision",
            lambda: decision_result(
                ips_config=self.ips_config,
                market_env=self.environment(),
                protection=self.sections()[1],
                monetization_plan=self.monetization(),
            ),
        )

    def scenario(self) -> ScenarioResult:
        """Return the crash scenario at the IPS anchor dials."""
        return self.once("scenario", self._anchor_scenario)

    def _anchor_scenario(self) -> ScenarioResult:
        """Build the scenario at the anchor: hedge gain, offset, efficiency."""
        portfolio = self.state.portfolio
        dials = ips_anchor_dials(portfolio, self.ips_config)
        return build_scenario(
            portfolio,
            self.ips_config,
            spot_pct=dials.spot_pct,
            vol_points=dials.vol_points,
            quantity=dials.quantity,
        )
