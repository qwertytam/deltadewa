"""Position history: the records realized carry is computed from (#313).

The handbook's `Realized Carry Methodology
<https://qwertytam.github.io/deltadewa-handbook/part-7/realized-carry-methodology/>`_
measures what the hedge actually cost over a period that has already
happened::

    Realized Carry $ = V0 + P - R - V1          (positive = a cost)

It needs two things nothing else in the program records. The first is
**fills** (P and R): cash paid for positions opened and received for
positions closed or settled, fees included, a roll as two events. The
second is **boundary marks** (V0 and V1): the book's mark-to-market at
each end of the period, on a stated basis, computed once and shared by
the two periods that meet at it. This module holds exactly those records
and nothing a period figure could be derived from instead. Greeks,
risk metrics, cash totals and carry are all derived, in
:mod:`deltadewa.analysis.realized_carry`.

Three record types
    :class:`Fill`
        A cash-moving trade: ``OPEN``, ``CLOSE`` (full or partial) or
        ``SETTLE`` (expiry; worthless is a settlement at zero; SPX is
        European and cash-settled, so exercise and assignment are
        settlements too).
    :class:`BookEdit`
        A change to the book that has **no fill**: a leg's terms or
        quantity edited in place, a leg deleted, the whole book replaced
        by an import. These are recorded rather than forbidden, so
        ``/design``'s correction workflow keeps working, and any period
        containing one is reported as not reconcilable. That is the
        handbook's reconciliation break, caught at the moment it happens
        rather than found at year-end. The exception is ``GROUP``, a
        change of a lot's structure tag: it moves no contract and no
        value, so it is no break.
    :class:`BookMark`
        One per program date: every open leg's model mark plus the
        inputs it was priced on, including how old the priced close was.

Unknown is not zero
    ``Fill.price_per_share`` and ``Fill.fees`` are nullable, and ``None``
    means *not captured*. Fees "booked to the account but never captured
    against a position" are the handbook's first-listed cause of a
    reconciliation break, so a missing fee must never quietly read as
    ``0.0``. An explicit ``0.0`` is a legal, recorded zero.

Before the history existed
    There is none. The layer starts at an *opening mark*
    (:attr:`BookMark.is_opening`), and legs held before it come in at
    that mark's V0, never as synthetic ``OPEN`` fills built from
    ``entry_premium``, which would charge years of premium to the first
    week. See :mod:`deltadewa.history`.

Storage is :mod:`deltadewa.history_store`; this module does no IO.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date, format_strike

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.position import OptionPosition

#: On-disk record version. A reader refuses any other value rather than
#: guessing at a shape it was not written for. 2: marks record where each
#: IV came from and the age of the priced close, and no confirmation stamps
#: (9c.3). Tag ``v3.0.0``'s ``upgrade_to_3`` converts version 1.
SCHEMA_VERSION: Final = 2

#: A leg's IV origin on marks taken before 9c.3, when a person typed it.
#: Written only by the converter; nothing prices a leg this way now.
TYPED_ORIGIN: Final = "TYPED"

#: A lot the book held but could not price: it is marked at nothing.
UNMEASURED_ORIGIN: Final = "UNMEASURED"


class HistorySchemaError(ValueError):
    """A stored history record is malformed or of an unknown version."""


class FillKind(StrEnum):
    """What a cash-moving trade did to the book."""

    OPEN = "OPEN"
    CLOSE = "CLOSE"
    SETTLE = "SETTLE"


class EditKind(StrEnum):
    """A change to the book that moved no cash."""

    AMEND = "AMEND"
    DELETE = "DELETE"
    REPLACE = "REPLACE"
    #: A lot's structure tag set or removed (#565). Contract, quantity and
    #: entry data are unchanged.
    GROUP = "GROUP"


class CloseReason(StrEnum):
    """Why a position was closed: the handbook's gross/net partition of R.

    ``ROUTINE`` proceeds (expiries, scheduled rolls) reduce gross carry,
    which is the insurance premium measured against the carry budget.
    ``MONETIZATION`` proceeds, discretionary gains harvested in stress,
    are kept out of gross carry and reported in net carry only. The
    choice is recorded when the trade is entered, before the crisis, as
    the handbook asks, and never inferred afterwards.
    """

    ROUTINE = "ROUTINE"
    MONETIZATION = "MONETIZATION"


class MarkBasis(StrEnum):
    """How a mark was priced.

    The identity is only meaningful when both ends of a period share a
    basis. ``MODEL`` (the analytic engine at each lot's own volatility,
    whose source the mark records) is the only basis the program can
    produce today. A
    future mid-market basis would be a new member, and a period whose two
    marks disagree is refused rather than compared.
    """

    MODEL = "MODEL"


def new_event_id() -> str:
    """Return a fresh, unique event id."""
    return str(uuid.uuid4())


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware, got {value!r}")


def fill_cash(
    *,
    quantity: int,
    price_per_share: float,
    fees: float,
    contract_size: int,
) -> float:
    """Return the cash a trade moves: ``+`` received, ``-`` paid.

    The one place the arithmetic lives:
    ``-quantity * price_per_share * contract_size - fees``. Buying pays
    (negative), selling and settling a long leg receive (positive), and
    fees always reduce cash. :meth:`Fill.cash_flow` reads it for a
    recorded fill; a form that shows the operator what a trade *will*
    move reads it for one not yet recorded, so the two cannot disagree.

    Args:
        quantity: Signed contracts moved **into** the book: ``+`` bought,
            ``-`` sold.
        price_per_share: The fill price per share.
        fees: Commissions and fees, ``>= 0``.
        contract_size: Shares per contract.

    Returns:
        The signed cash flow.

    """
    return -quantity * price_per_share * contract_size - fees


@dataclass(frozen=True)
class ContractTerms:
    """The contract a lot holds: what is traded, not how much of it.

    Attributes:
        option_type: Put or call.
        strike: Strike price.
        expiry: Expiry date.
        contract_size: Shares per contract.
        exercise_style: European or American.

    """

    option_type: OptionType
    strike: float
    expiry: date
    contract_size: int
    exercise_style: ExerciseStyle

    @classmethod
    def from_leg(cls, leg: LegRecord) -> ContractTerms:
        """Read the terms off a recorded lot."""
        return cls(
            option_type=OptionType(leg.option_type),
            strike=float(leg.strike_price),
            expiry=leg.expiry,
            contract_size=int(leg.contract_size),
            exercise_style=ExerciseStyle(leg.exercise_style),
        )

    @classmethod
    def from_position(cls, position: OptionPosition) -> ContractTerms:
        """Read the terms off a live position."""
        return cls(
            option_type=OptionType(position.option.option_type),
            strike=float(position.option.strike_price),
            expiry=position.option.maturity_date.date(),
            contract_size=int(position.contract_size),
            exercise_style=ExerciseStyle(position.exercise_style),
        )

    def describe(self) -> str:
        """Return a short label, e.g. ``PUT 4,150 13 Aug 2027``."""
        return (
            f"{self.option_type.value} {format_strike(self.strike)} "
            f"{format_date(self.expiry)}"
        )

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict."""
        return {
            "option_type": self.option_type.value,
            "strike": self.strike,
            "expiry": self.expiry.isoformat(),
            "contract_size": self.contract_size,
            "exercise_style": self.exercise_style.value,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ContractTerms:
        """Deserialize from :meth:`to_json`'s output."""
        return cls(
            option_type=OptionType(data["option_type"]),
            strike=_number(data, "strike"),
            expiry=date.fromisoformat(data["expiry"]),
            contract_size=_whole(data, "contract_size"),
            exercise_style=ExerciseStyle(data["exercise_style"]),
        )


@dataclass(frozen=True)
class Fill:  # pylint: disable=too-many-instance-attributes  # one field per handbook column
    """One cash-moving trade.

    Attributes:
        event_id: Unique id; what :attr:`supersedes` points at.
        kind: ``OPEN``, ``CLOSE`` or ``SETTLE``.
        trade_date: When the trade happened, as a program trading date.
            Decides which period the cash belongs to.
        recorded_at: When it was entered (timezone-aware). Separate from
            ``trade_date`` so a fill recorded after the mark it should
            have been in is detectable as late.
        written_by: The writing process's label (#355).
        position_id: The lot. Cost basis is specific identification by
            lot: a partial close reduces this lot and no other.
        terms: The contract traded.
        quantity: Signed contracts moved **into** the book: ``+`` bought,
            ``-`` sold. Closing or settling a long leg is negative.
        price_per_share: The fill price, or for ``SETTLE`` the
            settlement value per share (``0.0`` when worthless). ``None``
            means not captured.
        fees: Commissions and fees, ``>= 0``. ``None`` means not captured,
            which is not the same as zero.
        reason: The R partition. Required for ``CLOSE``; ``SETTLE`` is
            always ``ROUTINE``; ``OPEN`` has none.
        roll_id: Links the close and open of one roll. A roll is two
            fills, never one net figure.
        supersedes: The ``event_id`` this record corrects. History is
            append-only: a mistyped fill is replaced by a later record,
            never edited in place.
        note: Free text for the operator.

    """

    event_id: str
    kind: FillKind
    trade_date: date
    recorded_at: datetime
    written_by: str
    position_id: str
    terms: ContractTerms
    quantity: int
    price_per_share: float | None
    fees: float | None
    reason: CloseReason | None = None
    roll_id: str | None = None
    supersedes: str | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        """Reject a fill no trade could have produced."""
        _require_aware(self.recorded_at, "recorded_at")
        if self.quantity == 0:
            raise ValueError("a fill must move a non-zero quantity")
        if self.price_per_share is not None and self.price_per_share < 0:
            raise ValueError(
                f"price_per_share must be >= 0, got {self.price_per_share}",
            )
        if self.fees is not None and self.fees < 0:
            raise ValueError(f"fees must be >= 0, got {self.fees}")
        if self.kind is FillKind.OPEN and self.reason is not None:
            raise ValueError("an OPEN fill has no close reason")
        if self.kind is FillKind.CLOSE and self.reason is None:
            raise ValueError(
                "a CLOSE fill needs a reason (ROUTINE or MONETIZATION) — "
                "it decides whether the proceeds count against gross carry",
            )
        if self.kind is FillKind.SETTLE and self.reason not in {
            None,
            CloseReason.ROUTINE,
        }:
            raise ValueError("a SETTLE fill is always ROUTINE")
        if self.supersedes == self.event_id:
            raise ValueError("a fill cannot supersede itself")

    @property
    def effective_reason(self) -> CloseReason | None:
        """The close reason, with ``SETTLE`` resolved to ``ROUTINE``."""
        if self.kind is FillKind.SETTLE:
            return CloseReason.ROUTINE
        return self.reason

    def cash_flow(self) -> float | None:
        """Return cash into the account: ``+`` received, ``-`` paid.

        The arithmetic is :func:`fill_cash`'s, the one place it lives.

        Returns:
            The signed cash flow, or ``None`` when either the price or
            the fees were not captured. Never a guess.

        """
        if self.price_per_share is None or self.fees is None:
            return None
        return fill_cash(
            quantity=self.quantity,
            price_per_share=self.price_per_share,
            fees=self.fees,
            contract_size=self.terms.contract_size,
        )

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe record."""
        return {
            "schema": SCHEMA_VERSION,
            "record": "fill",
            "event_id": self.event_id,
            "kind": self.kind.value,
            "trade_date": self.trade_date.isoformat(),
            "recorded_at": self.recorded_at.isoformat(),
            "written_by": self.written_by,
            "position_id": self.position_id,
            "terms": self.terms.to_json(),
            "quantity": self.quantity,
            "price_per_share": self.price_per_share,
            "fees": self.fees,
            "reason": self.reason.value if self.reason else None,
            "roll_id": self.roll_id,
            "supersedes": self.supersedes,
            "note": self.note,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Fill:
        """Deserialize from :meth:`to_json`'s output."""
        reason = data.get("reason")
        return cls(
            event_id=data["event_id"],
            kind=FillKind(data["kind"]),
            trade_date=date.fromisoformat(data["trade_date"]),
            recorded_at=datetime.fromisoformat(data["recorded_at"]),
            written_by=data["written_by"],
            position_id=data["position_id"],
            terms=ContractTerms.from_json(data["terms"]),
            quantity=_whole(data, "quantity"),
            price_per_share=_optional_number(data, "price_per_share"),
            fees=_optional_number(data, "fees"),
            reason=CloseReason(reason) if reason else None,
            roll_id=data.get("roll_id"),
            supersedes=data.get("supersedes"),
            note=data.get("note"),
        )


@dataclass(frozen=True)
class BookEdit:  # pylint: disable=too-many-instance-attributes  # before/after pairs
    """A change to the book that moved no cash.

    Attributes:
        event_id: Unique id.
        kind: ``AMEND``, ``DELETE``, ``REPLACE`` or ``GROUP``.
        effective_date: The program trading date it was made on.
        recorded_at: When it was made (timezone-aware).
        written_by: The writing process's label (#355).
        position_id: The lot edited; ``None`` for a whole-book ``REPLACE``.
        before: The lot's terms before the edit, if it existed.
        after: The lot's terms after the edit, if it still exists.
        quantity_before: The lot's quantity before, if it existed.
        quantity_after: The lot's quantity after, if it still exists.
        detail: An operator-readable sentence, quoted in the caveat of
            every period this edit falls in.

    """

    event_id: str
    kind: EditKind
    effective_date: date
    recorded_at: datetime
    written_by: str
    position_id: str | None
    before: ContractTerms | None
    after: ContractTerms | None
    quantity_before: int | None
    quantity_after: int | None
    detail: str

    def __post_init__(self) -> None:
        """Reject an edit that names no lot unless it replaces the book."""
        _require_aware(self.recorded_at, "recorded_at")
        if self.position_id is None and self.kind is not EditKind.REPLACE:
            raise ValueError(f"a {self.kind.value} edit must name its lot")

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe record."""
        return {
            "schema": SCHEMA_VERSION,
            "record": "edit",
            "event_id": self.event_id,
            "kind": self.kind.value,
            "effective_date": self.effective_date.isoformat(),
            "recorded_at": self.recorded_at.isoformat(),
            "written_by": self.written_by,
            "position_id": self.position_id,
            "before": self.before.to_json() if self.before else None,
            "after": self.after.to_json() if self.after else None,
            "quantity_before": self.quantity_before,
            "quantity_after": self.quantity_after,
            "detail": self.detail,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BookEdit:
        """Deserialize from :meth:`to_json`'s output."""
        before = data.get("before")
        after = data.get("after")
        return cls(
            event_id=data["event_id"],
            kind=EditKind(data["kind"]),
            effective_date=date.fromisoformat(data["effective_date"]),
            recorded_at=datetime.fromisoformat(data["recorded_at"]),
            written_by=data["written_by"],
            position_id=data.get("position_id"),
            before=ContractTerms.from_json(before) if before else None,
            after=ContractTerms.from_json(after) if after else None,
            quantity_before=_optional_whole(data, "quantity_before"),
            quantity_after=_optional_whole(data, "quantity_after"),
            detail=data["detail"],
        )


@dataclass(frozen=True)
class LegMark:
    """One open lot's mark inside a :class:`BookMark`.

    Attributes:
        position_id: The lot.
        terms: Its contract.
        quantity: Signed contracts held at the mark.
        volatility: The volatility it was priced at, or ``None`` when the
            lot could not be priced.
        price_per_share: The per-share mark, or ``None`` when unpriced.
        value: ``quantity * price_per_share * contract_size``, signed, or
            ``None`` when unpriced: unknown is not zero.
        expired_unsettled: The lot is at or past expiry and no settlement
            has been recorded, so it is still in the book. The model
            prices an expired option at its intrinsic value at the mark's
            spot, which is not its settlement value, so any period this
            mark bounds is not reconcilable until the ``SETTLE`` fill is
            entered.
        volatility_origin: Where that volatility came from: an
            ``InputOrigin`` value, or :data:`TYPED_ORIGIN` on a mark taken
            before 9c.3. A period whose two marks disagree on it was
            re-priced with no trade, and ``realized_carry`` says so.
        quote_session: The session the IV was solved from, or ``None``
            (an override, an unpriced lot, or a mark before 9c.3).

    """

    position_id: str
    terms: ContractTerms
    quantity: int
    volatility: float | None
    price_per_share: float | None
    value: float | None
    expired_unsettled: bool
    volatility_origin: str
    quote_session: date | None = None

    @property
    def priced(self) -> bool:
        """Whether the lot has a value at this mark."""
        return self.value is not None

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict."""
        return {
            "position_id": self.position_id,
            "terms": self.terms.to_json(),
            "quantity": self.quantity,
            "volatility": self.volatility,
            "price_per_share": self.price_per_share,
            "value": self.value,
            "expired_unsettled": self.expired_unsettled,
            "volatility_origin": self.volatility_origin,
            "quote_session": _optional_date_iso(self.quote_session),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> LegMark:
        """Deserialize from :meth:`to_json`'s output."""
        return cls(
            position_id=data["position_id"],
            terms=ContractTerms.from_json(data["terms"]),
            quantity=_whole(data, "quantity"),
            volatility=_nullable_number(data, "volatility"),
            price_per_share=_nullable_number(data, "price_per_share"),
            value=_nullable_number(data, "value"),
            expired_unsettled=bool(data["expired_unsettled"]),
            volatility_origin=str(data["volatility_origin"]),
            quote_session=_optional_date(data["quote_session"]),
        )


@dataclass(frozen=True)
class BookMark:  # pylint: disable=too-many-instance-attributes  # the mark's inputs, stated
    """The whole hedge book, marked once on one program date.

    A boundary mark is computed once and reused: the mark that ends one
    period starts the next, so a discrepancy cannot fall between them
    (the handbook's warning on boundary marks).

    Attributes:
        mark_date: The program trading date the book was priced on. At
            most one mark per date.
        marked_at: When the mark was taken (timezone-aware).
        written_by: The writing process's label (#355).
        basis: How the legs were priced.
        spot: The spot the book was priced on.
        priced_session: The close the book's prices are from, or ``None``
            on a mark taken before 9c.3.
        sessions_behind: How many sessions old that close was when the mark
            was taken, or ``None`` before 9c.3. A mark on last good prices
            is still a mark, but the reader is told.
        risk_free_rate: The rate the book was priced on.
        dividend_yield: The dividend yield the book was priced on.
        underlying_quantity: Shares of the hedged underlying. With
            ``spot``, this gives the portfolio value that realized carry
            is expressed against, and the before-hedge return.
        legs: Every lot in the book at the mark.
        is_opening: The migration mark that starts the history. There is
            no data before it, and the book held then enters at its
            value here.

    """

    mark_date: date
    marked_at: datetime
    written_by: str
    basis: MarkBasis
    spot: float
    risk_free_rate: float
    dividend_yield: float
    underlying_quantity: float
    legs: tuple[LegMark, ...]
    priced_session: date | None = None
    sessions_behind: int | None = None
    is_opening: bool = False

    def __post_init__(self) -> None:
        """Reject a mark with no time or no price to have been taken at."""
        _require_aware(self.marked_at, "marked_at")
        if self.spot <= 0:
            raise ValueError(f"spot must be > 0, got {self.spot}")

    @property
    def hedge_value(self) -> float:
        """V: the signed sum of every **priced** lot's mark.

        A lot the book could not price adds nothing, and
        ``realized_carry`` names it as a reason the period does not
        reconcile (:attr:`unpriced_legs`).
        """
        return sum(leg.value for leg in self.legs if leg.value is not None)

    @property
    def unpriced_legs(self) -> tuple[LegMark, ...]:
        """Lots the mark could not price."""
        return tuple(leg for leg in self.legs if not leg.priced)

    @property
    def portfolio_value(self) -> float:
        """The hedged portfolio's value: ``underlying_quantity * spot``."""
        return self.underlying_quantity * self.spot

    @property
    def expired_unsettled_legs(self) -> tuple[LegMark, ...]:
        """Lots marked past expiry with no settlement recorded."""
        return tuple(leg for leg in self.legs if leg.expired_unsettled)

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe record."""
        return {
            "schema": SCHEMA_VERSION,
            "record": "mark",
            "mark_date": self.mark_date.isoformat(),
            "marked_at": self.marked_at.isoformat(),
            "written_by": self.written_by,
            "basis": self.basis.value,
            "spot": self.spot,
            "priced_session": _optional_date_iso(self.priced_session),
            "sessions_behind": self.sessions_behind,
            "risk_free_rate": self.risk_free_rate,
            "dividend_yield": self.dividend_yield,
            "underlying_quantity": self.underlying_quantity,
            "legs": [leg.to_json() for leg in self.legs],
            "is_opening": self.is_opening,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BookMark:
        """Deserialize from :meth:`to_json`'s output."""
        return cls(
            mark_date=date.fromisoformat(data["mark_date"]),
            marked_at=datetime.fromisoformat(data["marked_at"]),
            written_by=data["written_by"],
            basis=MarkBasis(data["basis"]),
            spot=_number(data, "spot"),
            priced_session=_optional_date(data["priced_session"]),
            sessions_behind=(
                None
                if data["sessions_behind"] is None
                else _whole(data, "sessions_behind")
            ),
            risk_free_rate=_number(data, "risk_free_rate"),
            dividend_yield=_number(data, "dividend_yield"),
            underlying_quantity=_number(data, "underlying_quantity"),
            legs=tuple(LegMark.from_json(leg) for leg in data["legs"]),
            is_opening=bool(data.get("is_opening")),
        )


@dataclass(frozen=True)
class OpenOrder:  # pylint: disable=too-many-instance-attributes  # one field per order term
    """What an operator bought or sold to open a lot, at its fill.

    The request half of ``ProgramState.open_position`` and the opening
    half of a :class:`RollLeg`. ``fees`` is required here,
    unlike on :class:`Fill`: a trade entered through these methods is
    entered *as* a fill, so the operator is asked for the fee rather than
    allowed to leave it uncaptured. ``0.0`` is a legal answer.

    Attributes:
        strike_price: Strike.
        maturity_date: Expiry (timezone-aware).
        option_type: Put or call.
        quantity: Signed contracts: ``+`` bought, ``-`` sold.
        price_per_share: The fill price per share.
        fees: Commissions and fees for this leg, ``>= 0``.
        contract_size: Shares per contract; the book's default if
            ``None``.
        exercise_style: The pricing style; the book's default if ``None``.
        structure_id: Groups lots that trade as one structure (#333).

    """

    strike_price: float
    maturity_date: datetime
    option_type: OptionType
    quantity: int
    price_per_share: float
    fees: float
    contract_size: int | None = None
    exercise_style: ExerciseStyle | None = None
    structure_id: str | None = None

    def __post_init__(self) -> None:
        """Reject an order no fill could have produced."""
        if self.quantity == 0:
            raise ValueError("an order must open a non-zero quantity")
        if self.price_per_share < 0:
            raise ValueError(
                f"price_per_share must be >= 0, got {self.price_per_share}",
            )
        if self.fees < 0:
            raise ValueError(f"fees must be >= 0, got {self.fees}")


@dataclass(frozen=True)
class RollLeg:
    """One leg of a structure roll: the lot closed and the lot opened.

    The request half of ``ProgramState.roll_structure``. Each leg is its
    own roll, a close at its own price and fees and an open at its own,
    so a spread rolled as one decision still records every leg as two
    linked fills, never one net figure.

    Attributes:
        position_id: The lot being rolled out of.
        close_price_per_share: Its fill price.
        close_fees: Its commissions and fees, ``>= 0``. Required, like
            :class:`OpenOrder`'s: ``0.0`` is a legal, recorded zero.
        into: The lot being rolled into, with its own fill and fees.

    """

    position_id: str
    close_price_per_share: float
    close_fees: float
    into: OpenOrder

    def __post_init__(self) -> None:
        """Reject a close no fill could have produced."""
        if self.close_price_per_share < 0:
            raise ValueError(
                "close_price_per_share must be >= 0, "
                f"got {self.close_price_per_share}",
            )
        if self.close_fees < 0:
            raise ValueError(
                f"close_fees must be >= 0, got {self.close_fees}",
            )


HistoryRecord = Fill | BookEdit | BookMark

_DECODERS: Final[dict[str, Callable[[dict[str, Any]], HistoryRecord]]] = {
    "fill": Fill.from_json,
    "edit": BookEdit.from_json,
    "mark": BookMark.from_json,
}


def record_from_json(data: object) -> HistoryRecord:
    """Decode one stored record, refusing anything it was not written as.

    Raises:
        HistorySchemaError: If *data* is not a mapping, carries a schema
            version other than :data:`SCHEMA_VERSION`, names an unknown
            record type, or is missing or mistyping a field.

    """
    if not isinstance(data, dict):
        raise HistorySchemaError(
            f"history record must be a mapping, got {type(data).__name__}",
        )
    version = data.get("schema")
    if version != SCHEMA_VERSION:
        raise HistorySchemaError(
            f"history record schema {version!r} is not {SCHEMA_VERSION} — "
            "written by a different version of deltadewa; refusing to guess. "
            "A record from before 3.0.0 is converted once with "
            "`python -m deltadewa.upgrade_to_3` from tag v3.0.0 "
            "(docs/RUNBOOK.md §9)",
        )
    decoder = _DECODERS.get(str(data.get("record")))
    if decoder is None:
        raise HistorySchemaError(
            f"unknown history record type {data.get('record')!r}",
        )
    try:
        return decoder(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise HistorySchemaError(f"malformed history record: {exc}") from exc


def is_after_mark(day: date, recorded_at: datetime, mark: BookMark) -> bool:
    """Whether a record dated *day* falls after *mark*.

    A later date does and an earlier one does not. A trade has a date and no
    time, so on the mark's own date it is **when it was recorded** that
    decides: recorded after the mark was taken, the mark was taken without
    it, and it belongs to the next period. That keeps a lot on the same side
    of a mark as its cash. It matters because the weekly mark is taken on a
    trading day, while the market is open (RUNBOOK 9).

    Args:
        day: The record's date (a fill's ``trade_date``, an edit's
            ``effective_date``).
        recorded_at: When it was recorded (aware).
        mark: The boundary mark.

    Returns:
        ``True`` when the record is on the later side of the mark.

    """
    if day != mark.mark_date:
        return day > mark.mark_date
    return recorded_at > mark.marked_at


@dataclass(frozen=True)
class PositionHistory:
    """Everything recorded, with corrections resolved.

    Attributes:
        recorded_fills: Every fill as stored, superseded ones included,
            in record order. Kept for audit; :attr:`fills` is what any
            calculation reads.
        edits: Every book edit, in record order.
        marks: Every mark, sorted by ``mark_date``.

    Raises:
        ValueError: If two marks share a date, a mark other than the
            earliest is an opening mark, or a fill supersedes an event
            that was never recorded.

    """

    recorded_fills: tuple[Fill, ...] = ()
    edits: tuple[BookEdit, ...] = ()
    marks: tuple[BookMark, ...] = ()
    _active_fills: tuple[Fill, ...] = field(
        default=(),
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        """Order the marks, check them, and resolve supersession."""
        ordered = tuple(sorted(self.marks, key=lambda m: m.mark_date))
        object.__setattr__(self, "marks", ordered)
        dates = [m.mark_date for m in ordered]
        if len(dates) != len(set(dates)):
            raise ValueError("two marks share a mark_date")
        if any(m.is_opening for m in ordered[1:]):
            raise ValueError("only the earliest mark can be the opening mark")
        object.__setattr__(
            self,
            "_active_fills",
            _resolve_supersession(self.recorded_fills, ordered),
        )

    @property
    def fills(self) -> tuple[Fill, ...]:
        """Fills in force: each superseded record replaced by its correction."""
        return self._active_fills

    @property
    def history_start(self) -> date | None:
        """The first mark's date: there is no data before it."""
        return self.marks[0].mark_date if self.marks else None

    @property
    def opening_mark(self) -> BookMark | None:
        """The migration mark, if the history was started with one."""
        if self.marks and self.marks[0].is_opening:
            return self.marks[0]
        return None

    def original_of(self, fill: Fill) -> Fill:
        """Return the first record of *fill*'s trade, before any correction."""
        by_id = {f.event_id: f for f in self.recorded_fills}
        while fill.supersedes is not None:
            fill = by_id[fill.supersedes]
        return fill

    def booked_at(self, fill: Fill) -> datetime:
        """Return when *fill*'s trade was first recorded.

        For a correction that is the original's time: a correction changes
        what is written about a trade, not when the book changed.
        """
        return self.original_of(fill).recorded_at

    def contract_fix_refusal(
        self,
        fill: Fill,
        *,
        at: datetime,
    ) -> str | None:
        """Say why *fill*'s strike, expiry or quantity cannot be corrected.

        A correction of the contract rewrites what the book held, so it is
        allowed only while nothing has been worked out from it
        (:func:`_contract_fix_refusal`).

        Args:
            fill: The fill that would be corrected.
            at: When the correction would be recorded (aware).

        Returns:
            The reason, or ``None`` when the contract can be corrected.

        """
        return _contract_fix_refusal(
            fill,
            original=self.original_of(fill),
            at=at,
            fills=self.recorded_fills,
            marks=self.marks,
        )

    def fills_between(
        self,
        start: BookMark,
        end: BookMark,
    ) -> tuple[Fill, ...]:
        """Return the fills of the period between two marks.

        A fill is in the period when it falls after *start* and not after
        *end* (:func:`is_after_mark`).
        """
        return tuple(
            f
            for f in self.fills
            if is_after_mark(f.trade_date, self.booked_at(f), start)
            and not is_after_mark(f.trade_date, self.booked_at(f), end)
        )

    def edits_between(
        self,
        start: BookMark,
        end: BookMark,
    ) -> tuple[BookEdit, ...]:
        """Return the book edits of the period between two marks."""
        return tuple(
            e
            for e in self.edits
            if is_after_mark(e.effective_date, e.recorded_at, start)
            and not is_after_mark(e.effective_date, e.recorded_at, end)
        )

    def records(self) -> Iterable[HistoryRecord]:
        """Every stored record, fills and edits first, then marks."""
        yield from self.recorded_fills
        yield from self.edits
        yield from self.marks


def _contract_fix_refusal(
    fill: Fill,
    *,
    original: Fill,
    at: datetime,
    fills: tuple[Fill, ...],
    marks: tuple[BookMark, ...],
) -> str | None:
    """Say why a correction may not change *fill*'s contract or quantity.

    Only an opening fill names a contract a person typed. It can be fixed
    while no mark has been taken since it was recorded and the lot has no
    other trade: after either, a stored value or a second record rests on
    the old contract.
    """
    if fill.kind is not FillKind.OPEN:
        return "only an opening fill's contract and quantity can be corrected"
    taken = [m for m in marks if original.recorded_at <= m.marked_at <= at]
    if taken:
        return (
            f"a weekly mark ({format_date(taken[0].mark_date)}) has been "
            "taken since this trade was recorded"
        )
    if any(
        other.position_id == fill.position_id
        and other.kind is not FillKind.OPEN
        and other.recorded_at <= at
        for other in fills
    ):
        return "the lot has a later trade"
    return None


def _resolve_supersession(
    fills: tuple[Fill, ...],
    marks: tuple[BookMark, ...],
) -> tuple[Fill, ...]:
    """Replace each corrected fill with its correction.

    A correction fixes what was *recorded* about a trade: its price, fees,
    reason, date or note. It can never change which kind of trade it was,
    which lot moved, or the option type, contract size or exercise style.
    Strike, expiry and quantity can be fixed only while nothing rests on
    them (:func:`_contract_fix_refusal`); otherwise a change to the book is
    a :class:`BookEdit`, journaled as one. Keeping the two apart is what
    lets the lot reconciliation in :mod:`deltadewa.analysis.realized_carry`
    stay exact.
    """
    by_id = {f.event_id: f for f in fills}
    superseded: set[str] = set()
    for fill in fills:
        if fill.supersedes is None:
            continue
        original = by_id.get(fill.supersedes)
        if original is None:
            raise ValueError(
                f"fill {fill.event_id} supersedes {fill.supersedes}, "
                "which was never recorded",
            )
        same_trade = replace(
            fill.terms,
            strike=original.terms.strike,
            expiry=original.terms.expiry,
        )
        if (fill.kind, fill.position_id, same_trade) != (
            original.kind,
            original.position_id,
            original.terms,
        ):
            raise ValueError(
                f"fill {fill.event_id} corrects {original.event_id} but "
                "changes its kind, lot, option type, contract size or "
                "exercise style",
            )
        if (fill.terms, fill.quantity) != (original.terms, original.quantity):
            first = original
            while first.supersedes is not None:
                first = by_id[first.supersedes]
            refusal = _contract_fix_refusal(
                original,
                original=first,
                at=fill.recorded_at,
                fills=fills,
                marks=marks,
            )
            if refusal is not None:
                raise ValueError(
                    f"fill {fill.event_id} corrects {original.event_id}'s "
                    f"contract or quantity, but {refusal}",
                )
        if fill.supersedes in superseded:
            raise ValueError(
                f"fill {fill.supersedes} is corrected more than once — "
                "correct the latest correction instead",
            )
        superseded.add(fill.supersedes)
    return tuple(f for f in fills if f.event_id not in superseded)


@dataclass(frozen=True)
class FillCorrection:
    """What a recorded fill should have said: the whole corrected record.

    The request half of ``ProgramState.correct_fill``. Price and fees are
    required, as on a trade entered today. ``strike``, ``expiry`` and
    ``quantity`` are ``None`` to leave the contract as recorded.

    Attributes:
        trade_date: When it traded.
        price_per_share: The fill price (a settlement value for ``SETTLE``).
        fees: Commissions and fees, ``>= 0``.
        reason: The R partition, for a ``CLOSE``; ignored otherwise.
        note: Free text kept with the fill.
        strike: Corrected strike, or ``None``.
        expiry: Corrected expiry, or ``None``.
        quantity: Corrected signed quantity, or ``None``.

    """

    trade_date: date
    price_per_share: float
    fees: float
    reason: CloseReason | None = None
    note: str | None = None
    strike: float | None = None
    expiry: date | None = None
    quantity: int | None = None

    def applied_to(self, fill: Fill) -> Fill:
        """Return *fill* as it should have read, keeping its identity.

        The caller gives the result its own id, time and ``supersedes``.
        """
        return replace(
            fill,
            trade_date=self.trade_date,
            price_per_share=self.price_per_share,
            fees=self.fees,
            reason=(
                self.reason if fill.kind is FillKind.CLOSE else fill.reason
            ),
            note=self.note,
            terms=replace(
                fill.terms,
                strike=(
                    fill.terms.strike if self.strike is None else self.strike
                ),
                expiry=(
                    fill.terms.expiry if self.expiry is None else self.expiry
                ),
            ),
            quantity=fill.quantity if self.quantity is None else self.quantity,
        )


@dataclass(frozen=True)
class MarkInput:
    """Where one lot's IV came from, for the mark.

    Attributes:
        origin: An ``InputOrigin`` value.
        session: The session the IV was solved from, or ``None``.

    """

    origin: str
    session: date | None = None


def mark_book(
    portfolio: OptionPortfolio,
    *,
    marked_at: datetime,
    written_by: str,
    inputs: Mapping[str, MarkInput],
    priced_session: date | None = None,
    sessions_behind: int | None = None,
    basis: MarkBasis = MarkBasis.MODEL,
    is_opening: bool = False,
) -> BookMark:
    """Mark the whole book on its own valuation date.

    The mark's date is the portfolio's ``valuation_date``, not an
    argument, so a mark cannot carry a different day from the one it was
    priced on. Each priced lot is valued through
    ``OptionPosition.position_value``, the same read every other "a leg's
    value today" surface uses (pinned by
    ``tests/test_portfolio/test_leg_marks_agree.py``), so the history adds
    no new pricing route. A lot the book could not price
    (``portfolio.unpriced_legs``) is marked at nothing.

    Args:
        portfolio: The priced book, at its valuation date.
        marked_at: When the mark is being taken.
        written_by: The writing process's label (#355).
        inputs: Where each priced lot's IV came from, by ``position_id``
            (``ProgramState.resolution``'s legs).
        priced_session: The close the prices are from.
        sessions_behind: How many sessions old that close is now.
        basis: The pricing basis. Only ``MODEL`` exists today.
        is_opening: Whether this is the migration mark that starts the
            history.

    Returns:
        The mark. Nothing is written.

    Raises:
        KeyError: If a priced lot has no entry in *inputs*.

    """
    # Local import: deltadewa.analysis imports OptionPortfolio, so a
    # module-level import here would be circular (see core.add_position).
    # pylint: disable-next=import-outside-toplevel
    from deltadewa.analysis.crash_repricing import is_expired

    valuation_date = portfolio.valuation_date
    priced = [
        LegMark(
            position_id=pos.position_id,
            terms=ContractTerms.from_position(pos),
            quantity=int(pos.quantity),
            volatility=float(pos.option.volatility),
            price_per_share=float(pos.option.price()),
            value=float(pos.position_value()),
            expired_unsettled=is_expired(pos, valuation_date=valuation_date),
            volatility_origin=inputs[pos.position_id].origin,
            quote_session=inputs[pos.position_id].session,
        )
        for pos in portfolio.positions
    ]
    unpriced = [
        LegMark(
            position_id=leg.position_id,
            terms=ContractTerms.from_leg(leg),
            quantity=int(leg.quantity),
            volatility=None,
            price_per_share=None,
            value=None,
            expired_unsettled=leg.expiry <= valuation_date.date(),
            volatility_origin=UNMEASURED_ORIGIN,
        )
        for leg in portfolio.unpriced_legs
    ]
    return BookMark(
        mark_date=valuation_date.date(),
        marked_at=marked_at,
        written_by=written_by,
        basis=basis,
        spot=float(portfolio.spot_price),
        priced_session=priced_session,
        sessions_behind=sessions_behind,
        risk_free_rate=float(portfolio.risk_free_rate),
        dividend_yield=float(portfolio.dividend_yield),
        underlying_quantity=float(portfolio.underlying_quantity),
        legs=(*priced, *unpriced),
        is_opening=is_opening,
    )


def _number(data: Mapping[str, Any], name: str) -> float:
    """Read a stored number, refusing a string or a bool (#596).

    Only the program writes these files, so a wrong-typed field means the
    file was edited or damaged: coercing it would accept the damage.
    """
    value = data[name]
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise TypeError(f"{name} must be a number, got {value!r}")
    return float(value)


def _whole(data: Mapping[str, Any], name: str) -> int:
    """Read a stored whole number: a JSON integer and nothing else."""
    value = data[name]
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be a whole number, got {value!r}")
    return value


def _nullable_number(data: Mapping[str, Any], name: str) -> float | None:
    """Read a number that may be ``null`` but must be written."""
    return None if data[name] is None else _number(data, name)


def _optional_number(data: Mapping[str, Any], name: str) -> float | None:
    """Read a number that may be ``null`` or left out."""
    return None if data.get(name) is None else _number(data, name)


def _optional_whole(data: Mapping[str, Any], name: str) -> int | None:
    """Read a whole number that may be ``null`` or left out."""
    return None if data.get(name) is None else _whole(data, name)


def _optional_date_iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _optional_date(value: object) -> date | None:
    return date.fromisoformat(str(value)) if value else None
