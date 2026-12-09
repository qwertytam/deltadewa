"""The emergency override and the dividend yield, review then confirm.

``review_entry`` says what confirming would do and writes nothing;
``record_entry`` does it. The warnings are the policy's own thresholds:
``market_environment.index_spot_divergence_warn_pct`` for spot and
``pricing_feed.override_warn_vol_points`` for an IV.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.pricing_resolution import InputOrigin
from deltadewa.app.input_overrides import (
    EntryKind,
    InputEntryError,
    parse_entry,
    record_entry,
    review_entry,
)
from tests.chain_builders import DIVIDEND, SPOT, smile
from tests.feed_fixtures import (
    feed_ips,
    load_state,
    make_provider,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState

_LOT = "lot-4000"
_WHY = "the feed's close is wrong"


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    """A saved book priced through a synthetic feed."""
    write_book(tmp_path)
    return load_state(tmp_path, feed_ips(tmp_path), make_provider())


def _entry(state: ProgramState, target: str, value: str = "", **raw: str):
    return parse_entry(
        {
            "action": "set",
            "target": target,
            "value": value,
            "reason": _WHY,
            **raw,
        },
        state,
    )


def _priced_vol(state: ProgramState, position_id: str) -> float:
    return next(
        p.option.volatility
        for p in state.portfolio.positions
        if p.position_id == position_id
    )


class TestParsing:
    """What was typed becomes one valid entry, or a plain refusal."""

    def test_a_spot_override(self, state: ProgramState) -> None:
        entry = _entry(state, "spot", "4,900")

        assert entry.kind is EntryKind.OVERRIDE_SPOT
        assert entry.value == pytest.approx(4900.0)

    def test_an_iv_is_typed_in_percent(self, state: ProgramState) -> None:
        entry = _entry(state, f"iv:{_LOT}", "27.5%")

        assert entry.kind is EntryKind.OVERRIDE_IV
        assert entry.value == pytest.approx(0.275)
        assert entry.position_id == _LOT

    def test_the_dividend_yield_is_typed_in_percent(
        self,
        state: ProgramState,
    ) -> None:
        entry = _entry(state, "dividend", "1.3")

        assert entry.kind is EntryKind.DIVIDEND
        assert entry.value == pytest.approx(0.013)

    def test_a_clear_needs_no_value(self, state: ProgramState) -> None:
        spot = _entry(state, "spot", action="clear")
        lot = _entry(state, f"iv:{_LOT}", action="clear")

        assert spot.kind is EntryKind.CLEAR_SPOT
        assert lot.kind is EntryKind.CLEAR_IV
        assert spot.value is None

    def test_an_override_without_a_reason_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        for target, value in (("spot", "4900"), (f"iv:{_LOT}", "30")):
            with pytest.raises(InputEntryError, match="Say why"):
                _entry(state, target, value, reason="   ")

    def test_a_reason_too_long_for_the_header_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(InputEntryError, match="200 characters"):
            _entry(state, "spot", "4900", reason="x" * 201)

    def test_a_reason_is_kept_on_one_line(self, state: ProgramState) -> None:
        entry = _entry(state, "spot", "4900", reason="  a bad\n  print ")

        assert entry.reason == "a bad print"

    def test_the_yield_and_a_clear_ask_for_no_reason(
        self,
        state: ProgramState,
    ) -> None:
        assert _entry(state, "dividend", "1.3", reason="").reason is None
        assert _entry(state, "spot", action="clear", reason="").reason is None

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ({"target": ""}, "Pick the input"),
            ({"target": "spot", "value": ""}, "Enter your spot"),
            ({"target": "spot", "value": "abc"}, "not a number"),
            ({"target": "spot", "value": "nan"}, "not a number"),
            ({"target": "spot", "value": "-5"}, "must be positive"),
            ({"target": "dividend", "value": "25"}, "not one"),
            ({"target": "dividend", "value": "-1"}, "not one"),
            ({"target": "nonsense", "value": "1"}, "Pick the input"),
        ],
    )
    def test_nonsense_is_refused(
        self,
        state: ProgramState,
        raw: dict[str, str],
        message: str,
    ) -> None:
        with pytest.raises(InputEntryError, match=message):
            parse_entry({"action": "set", **raw}, state)

    def test_an_iv_typed_as_a_fraction_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(InputEntryError, match="entered in percent"):
            _entry(state, f"iv:{_LOT}", "0.275")

    def test_an_option_that_has_gone_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(InputEntryError, match="no longer in the book"):
            _entry(state, "iv:gone", "30")


class TestReview:
    """Review says what confirming does, writes nothing, and warns."""

    def test_a_spot_override_names_the_feeds_figure(
        self,
        state: ProgramState,
    ) -> None:
        review = review_entry(_entry(state, "spot", "4990"), state)

        assert "4,990.00" in review.summary
        assert any("5,000.00" in line for line in review.lines)
        assert any("not forgotten" in line for line in review.lines)
        assert f"Reason recorded: {_WHY}" in review.lines
        assert any("does not re-solve" in line for line in review.lines)
        assert review.warnings == ()
        assert state.portfolio.spot_price == pytest.approx(SPOT)

    def test_a_spot_far_from_the_feed_warns(self, state: ProgramState) -> None:
        ips = state.ips_config
        assert ips is not None
        threshold = ips.market_environment.index_spot_divergence_warn_pct
        far = SPOT * (1 - 2 * threshold / 100.0)

        review = review_entry(_entry(state, "spot", str(far)), state)

        (warning,) = review.warnings
        assert "from the feed's" in warning

    def test_an_iv_override_names_the_feeds_iv(
        self,
        state: ProgramState,
    ) -> None:
        near = smile(4000.0) * 100.0 + 0.5

        review = review_entry(
            _entry(state, f"iv:{_LOT}", f"{near:.2f}"),
            state,
        )

        assert "PUT 4,000 exp " in review.summary
        assert any(
            "solved at the book's rate and yield" in x for x in review.lines
        )
        assert review.warnings == ()

    def test_an_iv_far_from_the_feed_warns(self, state: ProgramState) -> None:
        far = smile(4000.0) * 100.0 + 10.0

        review = review_entry(
            _entry(state, f"iv:{_LOT}", f"{far:.2f}"),
            state,
        )

        (warning,) = review.warnings
        assert "vol points from the feed's" in warning

    def test_a_clear_says_the_feed_prices_it_again(
        self,
        state: ProgramState,
    ) -> None:
        record_entry(_entry(state, "spot", "4900"), state)

        review = review_entry(_entry(state, "spot", action="clear"), state)

        assert "price spot again" in review.summary
        assert any("5,000.00" in line for line in review.lines)

    def test_clearing_with_no_feed_figure_says_it_will_not_price(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        state = load_state(
            tmp_path,
            feed_ips(tmp_path),
            make_provider(with_chain=False),
        )

        review = review_entry(_entry(state, "spot", action="clear"), state)

        assert any("not be priced" in line for line in review.lines)

    def test_the_dividend_review_says_it_re_solves_the_ivs(
        self,
        state: ProgramState,
    ) -> None:
        review = review_entry(_entry(state, "dividend", "1.5"), state)

        assert "1.50%" in review.summary
        assert any("re-solves every IV" in x for x in review.lines)
        assert any("never fetched" in x for x in review.lines)


class TestRecord:
    """Confirming writes exactly what was reviewed."""

    def test_an_override_prices_the_book_until_cleared(
        self,
        state: ProgramState,
    ) -> None:
        record_entry(_entry(state, "spot", "4900"), state)

        assert state.portfolio.spot_price == pytest.approx(4900.0)
        spot = state.resolution.spot
        assert spot is not None
        assert spot.origin is InputOrigin.OVERRIDE
        assert state.record.spot_override is not None

        record_entry(_entry(state, "spot", action="clear"), state)

        assert state.portfolio.spot_price == pytest.approx(SPOT)
        assert state.record.spot_override is None

    def test_an_iv_override_and_its_clear(self, state: ProgramState) -> None:
        target = f"iv:{_LOT}"

        record_entry(_entry(state, target, "40"), state)

        assert state.resolution.legs[_LOT].origin is InputOrigin.OVERRIDE
        assert _priced_vol(state, _LOT) == pytest.approx(0.40)

        record_entry(_entry(state, target, action="clear"), state)

        assert state.resolution.legs[_LOT].origin is InputOrigin.FETCHED

    def test_the_dividend_yield_is_typed_confirmed_and_re_solves(
        self,
        state: ProgramState,
    ) -> None:
        before = _priced_vol(state, _LOT)

        record_entry(_entry(state, "dividend", "2.5"), state)

        assert state.record.dividend_yield.value == pytest.approx(0.025)
        assert state.record.dividend_yield.value != pytest.approx(DIVIDEND)
        assert state.record.dividend_yield.confirmed_at is not None
        assert state.portfolio.dividend_yield == pytest.approx(0.025)
        # The IV is solved at the new yield, so it moved.
        assert _priced_vol(state, _LOT) != pytest.approx(before, abs=1e-6)


def test_the_form_and_the_record_share_one_iv_ceiling() -> None:
    from deltadewa.app import input_overrides
    from deltadewa.portfolio.book_record import MAX_OVERRIDE_VOLATILITY

    assert (
        pytest.approx(
            MAX_OVERRIDE_VOLATILITY * 100.0,
        )
        == input_overrides._MAX_IV_PCT
    )
