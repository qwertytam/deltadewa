"""A ``ProgramState`` priced on stated flat market figures, with no feed.

Most state and page tests are about what the program does with a priced
book: journaling, saving, rendering, grading. They want a spot, a rate and a
volatility they can state, not a chain to resolve. :class:`FlatFeedState` is
the real state with one thing replaced: instead of resolving the feed, it
reports every input as fetched at those figures. Everything else (the saved
record, the history, the priced book, every mutator) is the product's own.

The resolver and the chain-to-book path are tested with real chains, in
``tests/feed_fixtures.py``'s users.

It also keeps a few seeding conveniences the program itself no longer has:
:meth:`FlatFeedState.add_position` (a lot with a chosen volatility, journaled
as an opening fill) and :meth:`FlatFeedState.set_market`.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from deltadewa.analysis.priced_book import price_book
from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    ResolvedInputs,
    ResolvedValue,
)
from deltadewa.clock import program_now
from deltadewa.constants import OptionType
from deltadewa.portfolio.book_record import (
    DividendYield,
    LegRecord,
    new_position_id,
)
from deltadewa.portfolio.history import FillKind, MarkInput, mark_book
from deltadewa.state import ProgramState
from tests.book_helpers import DEFAULT_VOL, FlatVolSource
from tests.feed_fixtures import session_of

if TYPE_CHECKING:
    from datetime import datetime

    import pytest

    from deltadewa.portfolio.book_record import BookRecord
    from deltadewa.portfolio.history import BookMark

#: The market figures a state starts on: the old typed book's defaults.
DEFAULT_SPOT = 100.0
DEFAULT_RATE = 0.05


class FlatFeedState(ProgramState):
    """The program state, priced on flat figures a test states.

    Class attributes set the figures a newly loaded state starts on;
    :meth:`set_market` changes them on one instance.
    """

    start_spot: float = DEFAULT_SPOT
    start_rate: float = DEFAULT_RATE
    start_vol: float = DEFAULT_VOL

    def __init__(self, **kwargs: Any) -> None:
        """Hold the figures before the base class first prices the book."""
        self.flat_spot = type(self).start_spot
        self.flat_rate = type(self).start_rate
        self.flat_vol = type(self).start_vol
        self.leg_vols: dict[str, float] = {}
        super().__init__(**kwargs)

    # ── The one replaced step ───────────────────────────────────────────

    def _flat_resolution(self) -> ResolvedInputs:
        record = self._record
        session = session_of(self._valuation_date)

        def fed(value: float, detail: str) -> ResolvedValue:
            return ResolvedValue(
                value,
                InputOrigin.FETCHED,
                detail,
                session=session,
                fetched=value,
                sessions_behind=0,
            )

        def pinned(value: float, fetched: float) -> ResolvedValue:
            return ResolvedValue(
                value,
                InputOrigin.OVERRIDE,
                "your override",
                fetched=fetched,
            )

        spot = fed(self.flat_spot, f"chain index level, {session} close")
        if record.spot_override is not None:
            spot = pinned(record.spot_override.value, self.flat_spot)
        legs: dict[str, ResolvedValue] = {}
        for leg in record.legs:
            vol = self.leg_vols.get(leg.position_id, self.flat_vol)
            pin = leg.volatility_override
            legs[leg.position_id] = (
                fed(vol, f"{session} close")
                if pin is None
                else pinned(pin.value, vol)
            )
        policy = (
            self._ips_config.pricing_feed
            if self._ips_config is not None
            else None
        )
        return ResolvedInputs(
            spot=spot,
            risk_free_rate=fed(self.flat_rate, f"observed {session}"),
            dividend_yield=record.dividend_yield.value,
            legs=legs,
            readings={},
            series=(),
            priced_session=session,
            rate_session=session,
            feed_down_after_sessions=(
                None if policy is None else policy.feed_down_after_sessions
            ),
            error=None,
            resolved_at=self._resolved_at,
        )

    def _rebuild_view(self) -> None:
        with self._lock:
            resolution = self._flat_resolution()
            view = price_book(
                self._record,
                resolution,
                valuation_date=self._valuation_date,
                default_exercise_style=self._default_exercise_style,
            )
            if view is not None:
                view.vol_source = FlatVolSource(self.flat_vol)
            self._resolution = resolution
            self._view = view

    # ── Seeding conveniences ────────────────────────────────────────────

    def set_market(
        self,
        *,
        spot_price: float | None = None,
        risk_free_rate: float | None = None,
        volatility: float | None = None,
        dividend_yield: float | None = None,
        valuation_date: datetime | None = None,
    ) -> None:
        """Change what the stated feed says, and reprice.

        The dividend yield is typed, so it is saved like any edit of it.
        """
        with self._lock:
            if spot_price is not None:
                self.flat_spot = spot_price
            if risk_free_rate is not None:
                self.flat_rate = risk_free_rate
            if volatility is not None:
                self.flat_vol = volatility
            if valuation_date is not None:
                self._valuation_date = valuation_date
                # A date stated on purpose is the book's date: it no longer
                # follows the program's day (#578), so a test can hold the
                # app behind it.
                self._follows_program_day = False
            if dividend_yield is not None:
                self._record = self._with_dividend(dividend_yield)
                self._mutate_and_save()
            else:
                self._rebuild_view()

    def _with_dividend(self, value: float) -> BookRecord:
        return replace(
            self._record,
            dividend_yield=DividendYield(
                value,
                self._record.dividend_yield.confirmed_at,
            ),
        )

    def seed_lot(self, *args: Any, **kwargs: Any) -> Any:
        """Add one lot with **no** history record: a lot already held.

        The shape of a book held before the history started, and of a lot
        that reached the book without being journaled.

        Returns:
            The priced position.

        """
        with self._lock:
            leg = self._new_lot(*args, **kwargs)
            self._record = self._record.with_leg(leg)
            self._mutate_and_save()
            return self.portfolio.positions[-1]

    def add_position(self, *args: Any, **kwargs: Any) -> Any:
        """Add one lot, journaled as an ``OPEN`` with fees not captured.

        Returns:
            The priced position.

        """
        with self._lock:
            self._check_history_readable()
            leg = self._new_lot(*args, **kwargs)
            previous = self._record
            self._record = previous.with_leg(leg)
            self._journal_and_save(
                [
                    self._fill(
                        FillKind.OPEN,
                        leg,
                        quantity=leg.quantity,
                        price_per_share=leg.entry_premium,
                        fees=None,
                        trade_date=self._program_date(leg.entry_date),
                        note="seeded",
                    ),
                ],
                previous=previous,
            )
            return self.portfolio.positions[-1]

    def _new_lot(  # pylint: disable=too-many-arguments
        self,
        strike_price: float,
        maturity_date: datetime,
        quantity: int,
        option_type: OptionType = OptionType.CALL,
        contract_size: int | None = None,
        volatility: float | None = None,
        exercise_style: Any = None,
        entry_spot: float | None = None,
        entry_date: datetime | None = None,
        entry_premium: float | None = None,
        structure_id: str | None = None,
    ) -> LegRecord:
        style = exercise_style or self._default_exercise_style
        if style is None:
            raise ValueError("exercise_style cannot be resolved")
        leg = LegRecord(
            position_id=new_position_id(),
            option_type=OptionType(option_type),
            strike_price=float(strike_price),
            maturity_date=maturity_date,
            quantity=int(quantity),
            contract_size=(
                self._record.contract_size
                if contract_size is None
                else contract_size
            ),
            exercise_style=style,
            entry_spot=self.flat_spot if entry_spot is None else entry_spot,
            entry_date=(
                self._valuation_date if entry_date is None else entry_date
            ),
            entry_premium=entry_premium,
            structure_id=structure_id,
        )
        if volatility is not None:
            self.leg_vols[leg.position_id] = volatility
        return leg


def flat_state_class(
    *,
    spot: float = DEFAULT_SPOT,
    rate: float = DEFAULT_RATE,
    vol: float = DEFAULT_VOL,
) -> type[FlatFeedState]:
    """Return a :class:`FlatFeedState` that loads on these figures."""

    class _Stated(FlatFeedState):
        start_spot = spot
        start_rate = rate
        start_vol = vol

    return _Stated


def mark_of(state: ProgramState, *, is_opening: bool = False) -> BookMark:
    """Mark the priced book as the weekly job would, without recording it."""
    resolved = state.resolution.legs
    return mark_book(
        state.portfolio,
        marked_at=program_now(),
        written_by="test",
        inputs={
            position.position_id: MarkInput(
                resolved[position.position_id].origin.value,
                resolved[position.position_id].session,
            )
            for position in state.portfolio.positions
        },
        priced_session=state.resolution.priced_session,
        sessions_behind=0,
        is_opening=is_opening,
    )


def patch_flat_state(
    monkeypatch: pytest.MonkeyPatch,
    *modules: str,
    spot: float = DEFAULT_SPOT,
    rate: float = DEFAULT_RATE,
    vol: float = DEFAULT_VOL,
) -> type[FlatFeedState]:
    """Make each module's ``ProgramState`` load on flat figures.

    For a CLI that loads its own state (the weekly digest, the history CLI,
    the importer).

    Args:
        monkeypatch: The test's monkeypatch.
        *modules: Dotted module names whose ``ProgramState`` to replace.
        spot: The spot those states are priced on.
        rate: The rate.
        vol: Every lot's and candidate's volatility.

    Returns:
        The class they now load.

    """
    stated = flat_state_class(spot=spot, rate=rate, vol=vol)
    for module in modules:
        monkeypatch.setattr(f"{module}.ProgramState", stated)
    return stated
