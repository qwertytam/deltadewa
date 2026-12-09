"""The saved book: what a human records, with no market inputs (9c.3).

The feed prices the program. Spot, the risk-free rate and every held
option's implied volatility come from the nightly chain and rate, so the
saved book holds none of them. It holds what only a person knows: the
contracts and the trades behind them, the underlying holding, the dividend
yield (which no feed can supply, confirmed quarterly) and any emergency
override pinned above the feed.

:class:`~deltadewa.portfolio.core.OptionPortfolio` is the *priced* book. It
is built from a :class:`BookRecord` and a pricing resolution
(``deltadewa.analysis.priced_book.price_book``) and is never saved, so a
fetched number cannot reach the file, be stamped as confirmed, or be
journaled as a trade.

Everything here is immutable: a change returns a new record, so the state can
put back exactly the book it had when a journal write fails.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Final

from deltadewa.formatters.values import format_date, format_strike

if TYPE_CHECKING:
    from datetime import date, datetime

    from deltadewa.constants import ExerciseStyle, OptionType

__all__ = [
    "MAX_OVERRIDE_REASON",
    "MAX_OVERRIDE_VOLATILITY",
    "BookRecord",
    "DividendYield",
    "LegRecord",
    "Override",
    "new_position_id",
]

#: An IV override is a fraction; anything above this is a percentage typed
#: where a fraction was asked for (25 for 25%), which would price the leg at
#: 2,500% vol.
MAX_OVERRIDE_VOLATILITY: Final = 5.0

#: An override's reason is said in the header and the digest: a sentence or
#: two, not a note.
MAX_OVERRIDE_REASON: Final = 200

#: The shares per contract an SPX option is written on.
_DEFAULT_CONTRACT_SIZE: Final = 100


def new_position_id() -> str:
    """Return a fresh, unique position id."""
    return str(uuid.uuid4())


def _require_aware(value: datetime | None, name: str) -> None:
    if value is not None and value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware, got {value!r}")


@dataclass(frozen=True)
class Override:
    """Your own value, pinned above the feed: an emergency tool.

    Attributes:
        value: An index level, or an IV as a fraction.
        set_at: When it was pinned (aware).
        reason: Why you pinned it, in your words; kept on one line.
        reviewed_at: When a review last kept it, or ``None``.

    """

    value: float
    set_at: datetime
    reason: str
    reviewed_at: datetime | None = None

    def __post_init__(self) -> None:
        """Reject a value no market could show."""
        if not math.isfinite(self.value) or self.value <= 0.0:
            raise ValueError(
                f"an override must be a positive number, got {self.value!r}",
            )
        _require_aware(self.set_at, "set_at")
        reason = " ".join(self.reason.split())
        if not reason:
            raise ValueError("an override needs a reason: say why")
        if len(reason) > MAX_OVERRIDE_REASON:
            raise ValueError(
                f"keep an override's reason to {MAX_OVERRIDE_REASON} "
                "characters",
            )
        object.__setattr__(self, "reason", reason)
        _require_aware(self.reviewed_at, "reviewed_at")


@dataclass(frozen=True)
class DividendYield:
    """The one pricing input a person types.

    Attributes:
        value: The continuous dividend yield, as a fraction.
        confirmed_at: When a person last confirmed it, or ``None`` if never.

    """

    value: float
    confirmed_at: datetime | None = None

    def __post_init__(self) -> None:
        """Reject a yield that is not a number."""
        if not math.isfinite(self.value):
            raise ValueError(f"dividend yield must be finite: {self.value!r}")


@dataclass(frozen=True)
class LegRecord:  # pylint: disable=too-many-instance-attributes  # one field per term of a lot
    """One lot as recorded: the contract, how much, and how it was opened.

    Attributes:
        position_id: Stable identity, kept across saves.
        option_type: Put or call.
        strike_price: Strike in index points.
        maturity_date: Expiry.
        quantity: Signed contracts.
        contract_size: Shares per contract.
        exercise_style: How this program prices it.
        entry_spot: Spot when opened, or ``None`` if unknown.
        entry_date: When opened, or ``None`` if unknown.
        entry_premium: Per-share premium paid at entry, or ``None``.
        structure_id: Groups lots that trade as one structure (#333).
        volatility_override: Your IV pinned above the feed, or ``None``.

    """

    position_id: str
    option_type: OptionType
    strike_price: float
    maturity_date: datetime
    quantity: int
    contract_size: int
    exercise_style: ExerciseStyle
    entry_spot: float | None = None
    entry_date: datetime | None = None
    entry_premium: float | None = None
    structure_id: str | None = None
    volatility_override: Override | None = None

    def __post_init__(self) -> None:
        """Reject a lot that names no contract."""
        if not self.position_id:
            raise ValueError("a lot needs a position_id")
        if not math.isfinite(self.strike_price) or self.strike_price <= 0.0:
            raise ValueError(f"strike must be > 0, got {self.strike_price!r}")
        if (
            self.volatility_override is not None
            and self.volatility_override.value > MAX_OVERRIDE_VOLATILITY
        ):
            raise ValueError(
                "an IV override is a fraction (0.25 for 25%), not a percentage",
            )

    @property
    def expiry(self) -> date:
        """The expiry as a calendar date."""
        return self.maturity_date.date()

    def label(self) -> str:
        """Return a short name for a reader, e.g. ``put 4150 exp ...``."""
        return (
            f"{self.option_type.value} {format_strike(self.strike_price)} "
            f"exp {format_date(self.expiry)}"
        )


@dataclass(frozen=True)
class BookRecord:
    """The whole saved book.

    Attributes:
        legs: Every held lot, in book order.
        underlying_quantity: Units of the hedged underlying.
        symbol: The underlying's symbol.
        contract_size: The default shares per contract for a new lot.
        dividend_yield: The typed dividend yield and its confirmation.
        spot_override: Your spot pinned above the feed, or ``None``.

    """

    legs: tuple[LegRecord, ...] = ()
    underlying_quantity: float = 0.0
    symbol: str = "SPX"
    contract_size: int = _DEFAULT_CONTRACT_SIZE
    dividend_yield: DividendYield = field(
        default_factory=lambda: DividendYield(0.0),
    )
    spot_override: Override | None = None

    def __post_init__(self) -> None:
        """Reject two lots with one identity."""
        ids = [leg.position_id for leg in self.legs]
        if len(set(ids)) != len(ids):
            raise ValueError("two lots share a position_id")

    def index_of(self, position_id: str) -> int:
        """Return a lot's place in the book.

        Raises:
            KeyError: If no lot has *position_id*.

        """
        for index, leg in enumerate(self.legs):
            if leg.position_id == position_id:
                return index
        raise KeyError(f"no position with id {position_id!r}")

    def leg(self, position_id: str) -> LegRecord:
        """Return the lot with *position_id*.

        Raises:
            KeyError: If no lot has *position_id*.

        """
        return self.legs[self.index_of(position_id)]

    def with_leg(self, leg: LegRecord) -> BookRecord:
        """Return the book with *leg* added at the end."""
        return replace(self, legs=(*self.legs, leg))

    def without_leg(self, position_id: str) -> BookRecord:
        """Return the book without the lot *position_id*.

        Raises:
            KeyError: If no lot has *position_id*.

        """
        index = self.index_of(position_id)
        return replace(self, legs=self.legs[:index] + self.legs[index + 1 :])

    def replace_leg(self, leg: LegRecord) -> BookRecord:
        """Return the book with the lot of *leg*'s identity replaced by it.

        Raises:
            KeyError: If no lot has that identity.

        """
        index = self.index_of(leg.position_id)
        legs = (*self.legs[:index], leg, *self.legs[index + 1 :])
        return replace(self, legs=legs)
