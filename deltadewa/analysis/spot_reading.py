"""Cross-check the chain's spot against the index close, for ``/health`` (A2).

The book is priced on the index level the option chain was struck at, one
spot everywhere. The CBOE index close is the one independent reading of the
same number, so ``/health`` compares the two. No page shows it, and the
index close never prices anything. Comparing two different sessions would
report a day's market move as an error, so the divergence is given only
when both are the same session.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from deltadewa.analysis.pricing_resolution import InputOrigin

if TYPE_CHECKING:
    from datetime import date

    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.marketdata import Observation

__all__ = ["SpotCheck", "check_spot"]


@dataclass(frozen=True)
class SpotCheck:
    """The priced session's chain spot beside the index close.

    Attributes:
        priced_session: The chain session the book is priced from.
        chain_spot: That session's index level (the feed's, even while an
            override prices the book), or ``None``.
        index_session: The index close's date, or ``None``.
        index_spot: The index close, or ``None`` when none is cached.
        warn_pct: ``market_environment.index_spot_divergence_warn_pct``.

    """

    priced_session: date | None
    chain_spot: float | None
    index_session: date | None
    index_spot: float | None
    warn_pct: float

    @property
    def divergence_pct(self) -> float | None:
        """Signed ``(index - chain) / chain`` in percent, same session only."""
        if (
            self.chain_spot is None
            or self.index_spot is None
            or not self.chain_spot
            or self.index_session != self.priced_session
        ):
            return None
        return (self.index_spot - self.chain_spot) / self.chain_spot * 100.0

    @property
    def warn(self) -> bool | None:
        """Whether the two diverge past policy; ``None`` when not compared."""
        divergence = self.divergence_pct
        if divergence is None:
            return None
        return abs(divergence) > self.warn_pct


def check_spot(
    resolution: ResolvedInputs,
    index: Observation[float] | None,
    *,
    warn_pct: float,
) -> SpotCheck:
    """Compare the chain's spot with the index close *index*.

    Args:
        resolution: What priced the book.
        index: The cached index close, or ``None``.
        warn_pct: The IPS divergence threshold, percent.

    Returns:
        The two readings and, for one session, their divergence.

    """
    spot = resolution.spot
    chain_spot = None
    if spot is not None:
        chain_spot = (
            spot.fetched if spot.origin is InputOrigin.OVERRIDE else spot.value
        )
    return SpotCheck(
        priced_session=resolution.priced_session,
        chain_spot=chain_spot,
        index_session=(
            None if index is None or index.as_of is None else index.as_of.date()
        ),
        index_spot=None if index is None else index.value,
        warn_pct=warn_pct,
    )
