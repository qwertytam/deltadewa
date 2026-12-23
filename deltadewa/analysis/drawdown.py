"""The drawdown referee: what the book loses in the IPS crash (#547).

``drawdown.max_tolerance_pct`` was read by the sizing workbench alone, so a
live book that would lose more than the program tolerates read "every graded
IPS band is met". :func:`grade_crash_loss` is the one place that loss is
worked out and compared with the tolerance; every surface reads its grade
through the compliance row ``build_ips_compliance`` makes from it.

The rules:

**Net loss** is the underlying's loss in the IPS crash, scaled by
``sizing.portfolio_beta``, less what the hedge gains on what it is worth
today, as a percent of the book's own value (``abs(quantity) * spot``). The
hedge is every live option lot, repriced at the IPS crash state, exactly as
``/monitor``'s net P&L reprices it; at a beta of 1 the two are one figure.

**Beta applies to the underlying only.** The options are written on SPX
itself. Beta is how far the book moves when SPX does, which is what sizing
uses it for.

**The tolerance is inclusive**: a loss exactly at it is inside.

**Unmeasured is not breaching** (#433): with no underlying there is no book
to take a share of, and with a held lot unpriced the hedge's gain is not the
whole hedge's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.convexity_band import matching_places
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_hedge_value,
    hedge_value,
    underlying_pnl,
)
from deltadewa.formatters.values import format_pct

if TYPE_CHECKING:
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

__all__ = ["CRASH_LOSS_BASIS", "CrashLossGrading", "grade_crash_loss"]

#: What the net loss in the IPS crash is a percentage of.
CRASH_LOSS_BASIS: Final = "book"


@dataclass(frozen=True)
class CrashLossGrading:
    """The book's net loss in the IPS crash against the drawdown tolerance.

    Attributes:
        loss_pct: The raw net loss as a percent of the book; negative when
            the hedge gains more than the underlying loses; ``None`` when it
            could not be measured.
        tolerance_pct: ``drawdown.max_tolerance_pct``.
        shock_pct: The crash depth the loss was taken at.
        portfolio_beta: ``sizing.portfolio_beta``, applied to the underlying.

    """

    loss_pct: float | None
    tolerance_pct: float
    shock_pct: float
    portfolio_beta: float

    def _within(self, loss_pct: float) -> bool:
        return loss_pct <= self.tolerance_pct

    @property
    def meets(self) -> bool | None:
        """Whether the loss is inside the tolerance; ``None`` if unmeasured."""
        return None if self.loss_pct is None else self._within(self.loss_pct)

    def display(self, *, of: str | None) -> str:
        """Return the loss as a reader should see it, matching its grade.

        Args:
            of: What the percentage is of (:data:`CRASH_LOSS_BASIS`), or
                ``None`` where the column header says.

        Returns:
            ``"12.3%"``; ``"none (net gain 4.0%)"`` when the book comes out
            ahead; an em dash when unmeasured.

        """
        if self.loss_pct is None:
            return "—"
        if self.loss_pct < 0:
            gain = -self.loss_pct
            shown = format_pct(
                gain,
                of=of,
                places=matching_places(gain, lambda value: value > 0.0),
            )
            return f"none (net gain {shown})"
        return format_pct(
            self.loss_pct,
            of=of,
            places=matching_places(self.loss_pct, self._within),
        )


def grade_crash_loss(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> CrashLossGrading:
    """Work out and grade *portfolio*'s net loss in the IPS crash.

    Args:
        portfolio: The book to grade.
        ips_config: Supplies the crash basis, the beta and the tolerance.

    Returns:
        The grading; unmeasured with no underlying or an unpriced lot.

    """
    shock = CrashShock.from_ips(ips_config.convexity)
    beta = ips_config.sizing.portfolio_beta
    book = abs(portfolio.underlying_quantity * portfolio.spot_price)
    loss_pct: float | None = None
    if book and not portfolio.unpriced_legs:
        underlying = underlying_pnl(
            quantity=portfolio.underlying_quantity,
            spot_price=portfolio.spot_price,
            spot_shock=shock.crash_move,
        )
        gain = crash_hedge_value(portfolio, shock=shock) - hedge_value(
            portfolio,
        )
        loss_pct = float(-(beta * underlying + gain) / book * 100.0)
    return CrashLossGrading(
        loss_pct=loss_pct,
        tolerance_pct=ips_config.drawdown.max_tolerance_pct,
        shock_pct=shock.crash_scenario_pct,
        portfolio_beta=beta,
    )
