"""Tests for analysis.spot_reading: the /health spot cross-check (A2)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    ResolvedInputs,
    ResolvedValue,
)
from deltadewa.analysis.spot_reading import check_spot
from deltadewa.marketdata import Observation, Source

_SESSION = date(2026, 11, 16)
_NOW = datetime(2026, 11, 17, 15, tzinfo=UTC)


def _resolution(spot: ResolvedValue | None) -> ResolvedInputs:
    return ResolvedInputs(
        spot=spot,
        risk_free_rate=None,
        dividend_yield=0.015,
        legs={},
        readings={},
        series=(),
        priced_session=_SESSION,
        rate_session=None,
        feed_down_after_sessions=3,
        error=None,
        resolved_at=_NOW,
    )


def _fed(value: float = 5000.0) -> ResolvedValue:
    return ResolvedValue(value, InputOrigin.FETCHED, "chain", session=_SESSION)


def _index(value: float, session: date = _SESSION) -> Observation[float]:
    return Observation(
        value=value,
        source=Source.CACHED,
        as_of=datetime(session.year, session.month, session.day, tzinfo=UTC),
        fetched_at=_NOW,
    )


class TestCheckSpot:
    def test_the_same_session_gives_a_divergence(self) -> None:
        check = check_spot(_resolution(_fed()), _index(5100.0), warn_pct=2.0)

        assert check.divergence_pct == pytest.approx(2.0)
        assert check.warn is False

    def test_past_the_threshold_warns(self) -> None:
        check = check_spot(_resolution(_fed()), _index(5101.0), warn_pct=2.0)

        assert check.warn is True

    def test_two_sessions_are_never_compared(self) -> None:
        """A day's market move is not a data error."""
        check = check_spot(
            _resolution(_fed()),
            _index(5400.0, date(2026, 11, 13)),
            warn_pct=2.0,
        )

        assert check.divergence_pct is None
        assert check.warn is None

    def test_an_override_compares_the_feeds_own_spot(self) -> None:
        """The cross-check is feed against index, never your number."""
        pinned = ResolvedValue(
            4000.0,
            InputOrigin.OVERRIDE,
            "your override",
            fetched=5000.0,
        )

        check = check_spot(_resolution(pinned), _index(5050.0), warn_pct=2.0)

        assert check.chain_spot == pytest.approx(5000.0)
        assert check.divergence_pct == pytest.approx(1.0)

    @pytest.mark.parametrize(
        ("spot", "index"),
        [(None, _index(5000.0)), (_fed(), None)],
        ids=["no chain spot", "no index close"],
    )
    def test_a_missing_side_is_not_compared(
        self,
        spot: ResolvedValue | None,
        index: Observation[float] | None,
    ) -> None:
        check = check_spot(_resolution(spot), index, warn_pct=2.0)

        assert check.divergence_pct is None
        assert check.warn is None
