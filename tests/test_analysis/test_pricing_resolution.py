"""The feed-only resolver ladder, rung by rung (9c.3, A1).

Synthetic data only: the chain is priced by this repo's own engine from a
known smile, and each history session at its own spot, rate and volatility,
so every IV the resolver solves has an exact expected answer.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis import pricing_resolution as resolution_module
from deltadewa.analysis.implied_vol import cmt_to_continuous
from deltadewa.analysis.pricing_resolution import (
    BookInputs,
    FeedInputs,
    InputOrigin,
    LegTerms,
    OldQuotes,
    OpeningFill,
    ResolvedInputs,
    aged_origin,
    feed_alarm,
    lagging_rate,
    old_quotes,
    oldest_quote_sessions,
    origin_at,
    resolve_pricing_inputs,
    resolve_safely,
    sessions_behind,
    stale_verdict_mark,
)
from deltadewa.constants import OptionType
from deltadewa.formatters.values import format_date
from deltadewa.ips_config import IpsPricingFeed
from deltadewa.marketdata import Observation, Source
from deltadewa.marketdata.chain import ChainQuote
from deltadewa.marketdata.chain_history import RecordedRate, SessionRecord
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from deltadewa.portfolio.book_record import Override
from tests.chain_builders import (
    DECEMBER,
    DIVIDEND,
    SESSION,
    engine_price,
    occ,
    smile,
    standard_chain,
)

_NEW_YORK = ZoneInfo("America/New_York")
#: Midday the day after the chain's session, once it has been released.
_NEXT_DAY = datetime(2026, 11, 17, 12, tzinfo=_NEW_YORK)
#: A week later with nothing newer: the chain is several sessions old.
_A_WEEK_ON = datetime(2026, 11, 24, 12, tzinfo=_NEW_YORK)
_EARLIER = date(2026, 11, 13)

#: The live FRED yield (percent) and the one recorded on ``_EARLIER``.
_FRED_PCT = 4.6
_EARLIER_PCT = 3.0

_POLICY = IpsPricingFeed(
    rate_series="DGS1",
    feed_down_after_sessions=3,
    max_spread_pct=25.0,
    override_warn_vol_points=2.0,
)

_LISTED = LegTerms("held", DECEMBER, OptionType.PUT, 4000.0)
#: Not in the standard chain: only the history or a fill can price it.
_UNLISTED = LegTerms("old", DECEMBER, OptionType.PUT, 4010.0)

_PINNED_AT = datetime(2026, 11, 17, 9, tzinfo=_NEW_YORK)


def _observed(value: object, day: date) -> Observation:
    stamp = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return Observation(
        value=value,
        source=Source.CACHED,
        as_of=stamp,
        fetched_at=stamp + timedelta(hours=20),
    )


def _earlier_session(
    strike: float = 4010.0,
    *,
    vol: float = 0.25,
    spot: float = 4900.0,
) -> SessionRecord:
    """A recorded session quoting *strike* at *vol*, at its own rate."""
    price = engine_price(
        DECEMBER,
        OptionType.PUT,
        strike,
        vol=vol,
        spot=spot,
        rate=cmt_to_continuous(_EARLIER_PCT),
        valuation=_EARLIER,
    )
    quote = ChainQuote(
        symbol=occ("SPX", DECEMBER, OptionType.PUT, strike),
        root="SPX",
        expiry=DECEMBER,
        option_type=OptionType.PUT,
        strike=strike,
        bid=price * 0.999,
        ask=price * 1.001,
        vendor_iv=None,
        open_interest=100,
        volume=1,
    )
    return SessionRecord(
        session=_EARLIER,
        spot=spot,
        rate=RecordedRate("DGS1", _EARLIER_PCT, _EARLIER),
        quotes=(quote,),
    )


def _feed(
    *,
    chain: bool = True,
    rate: bool = True,
    history: tuple[SessionRecord, ...] = (),
) -> FeedInputs:
    return FeedInputs(
        chain=(
            _observed(parse_marketdata_chain(standard_chain()), SESSION)
            if chain
            else None
        ),
        rate=_observed(_FRED_PCT, SESSION) if rate else None,
        history=history,
    )


def _resolve(
    legs: tuple[LegTerms, ...] = (_LISTED,),
    *,
    feed: FeedInputs | None = None,
    book: BookInputs | None = None,
    fills: dict[str, OpeningFill] | None = None,
    policy: IpsPricingFeed | None = _POLICY,
    now: datetime = _NEXT_DAY,
) -> ResolvedInputs:
    return resolve_pricing_inputs(
        book=book or BookInputs(dividend_yield=DIVIDEND),
        legs=legs,
        fills=fills or {},
        policy=policy,
        feed=_feed() if feed is None else feed,
        program_date=now.date(),
        resolved_at=now,
    )


def _pinned_leg(value: float, leg: LegTerms) -> BookInputs:
    return BookInputs(
        dividend_yield=DIVIDEND,
        leg_overrides={
            leg.position_id: Override(
                value, _PINNED_AT, reason="the close is wrong"
            )
        },
    )


def _fill(leg: LegTerms, *, vol: float = 0.22) -> OpeningFill:
    price = engine_price(
        leg.expiry,
        leg.option_type,
        leg.strike,
        vol=vol,
        rate=cmt_to_continuous(_FRED_PCT),
        valuation=SESSION,
    )
    return OpeningFill(leg.position_id, price, SESSION)


class TestTheOriginsAreFeedOnly:
    def test_there_is_no_typed_origin(self) -> None:
        """The only typed price left is a deliberate override."""
        assert {origin.value for origin in InputOrigin} == {
            "FETCHED",
            "LAST_GOOD",
            "FILL",
            "OVERRIDE",
            "EXPIRED",
            "UNMEASURED",
        }


class TestSpotAndRate:
    def test_the_newest_chain_and_observation_price_them(self) -> None:
        resolved = _resolve()

        assert resolved.priced
        assert resolved.spot is not None
        assert resolved.spot.origin is InputOrigin.FETCHED
        assert resolved.spot.value == pytest.approx(5000.0)
        assert resolved.priced_session == SESSION
        assert resolved.risk_free_rate is not None
        assert resolved.risk_free_rate.value == pytest.approx(
            cmt_to_continuous(_FRED_PCT),
        )

    def test_a_week_later_they_are_last_good(self) -> None:
        resolved = _resolve(now=_A_WEEK_ON)

        assert resolved.spot is not None
        assert resolved.spot.origin is InputOrigin.LAST_GOOD
        assert resolved.spot.sessions_behind is not None
        assert resolved.spot.sessions_behind > 3

    def test_with_no_cache_the_history_prices_them(self) -> None:
        resolved = _resolve(
            feed=_feed(chain=False, rate=False, history=(_earlier_session(),)),
        )

        assert resolved.priced
        assert resolved.priced_session == _EARLIER
        assert resolved.spot is not None
        assert resolved.spot.value == pytest.approx(4900.0)
        assert resolved.risk_free_rate is not None
        assert resolved.risk_free_rate.value == pytest.approx(
            cmt_to_continuous(_EARLIER_PCT),
        )

    def test_a_spot_override_beats_the_chain_and_shows_the_feeds(self) -> None:
        book = BookInputs(
            dividend_yield=DIVIDEND,
            spot_override=Override(
                4800.0, _PINNED_AT, reason="the close is wrong"
            ),
        )

        resolved = _resolve(book=book)

        assert resolved.spot is not None
        assert resolved.spot.origin is InputOrigin.OVERRIDE
        assert resolved.spot.value == pytest.approx(4800.0)
        assert resolved.spot.fetched == pytest.approx(5000.0)

    @pytest.mark.parametrize("missing", ["chain", "rate"])
    def test_without_a_spot_or_a_rate_nothing_is_priced(
        self,
        missing: str,
    ) -> None:
        resolved = _resolve(
            feed=_feed(chain=missing != "chain", rate=missing != "rate"),
        )

        assert not resolved.priced
        assert resolved.unmeasured_legs == {"held"}

    def test_without_a_policy_nothing_is_priced_and_it_says_why(self) -> None:
        resolved = _resolve(policy=None)

        assert not resolved.priced
        assert resolved.error is not None
        assert "ips.yaml" in resolved.error


class TestTheLegLadder:
    def test_fetched_is_solved_from_the_newest_mid(self) -> None:
        value = _resolve().legs["held"]

        assert value.origin is InputOrigin.FETCHED
        assert value.value == pytest.approx(smile(4000.0), abs=2e-3)
        assert value.session == SESSION

    def test_a_week_old_quote_is_last_good_never_rejected(self) -> None:
        value = _resolve(now=_A_WEEK_ON).legs["held"]

        assert value.origin is InputOrigin.LAST_GOOD
        assert value.value == pytest.approx(smile(4000.0), abs=2e-3)

    def test_the_history_prices_what_the_newest_chain_does_not(self) -> None:
        """Solved at that session's own spot and rate: an IV is a pair."""
        resolved = _resolve(
            (_UNLISTED,),
            feed=_feed(history=(_earlier_session(vol=0.25),)),
        )

        value = resolved.legs["old"]
        assert value.origin is InputOrigin.LAST_GOOD
        assert value.session == _EARLIER
        assert value.value == pytest.approx(0.25, abs=1e-3)

    def test_the_fill_prices_a_lot_nothing_quoted(self) -> None:
        value = _resolve(
            (_UNLISTED,),
            fills={"old": _fill(_UNLISTED, vol=0.22)},
        ).legs["old"]

        assert value.origin is InputOrigin.FILL
        assert value.session == SESSION
        assert value.value == pytest.approx(0.22, abs=1e-3)

    def test_a_quote_beats_the_fill(self) -> None:
        value = _resolve(fills={"held": _fill(_LISTED, vol=0.5)}).legs["held"]

        assert value.origin is InputOrigin.FETCHED

    def test_nothing_leaves_it_unmeasured_and_says_why(self) -> None:
        value = _resolve((_UNLISTED,)).legs["old"]

        assert value.origin is InputOrigin.UNMEASURED
        assert value.value is None
        assert "no opening fill is recorded" in value.detail

    def test_an_expired_lot_is_not_solved(self) -> None:
        expired = LegTerms("gone", date(2026, 11, 16), OptionType.PUT, 4000.0)

        value = _resolve((expired,)).legs["gone"]

        assert value.origin is InputOrigin.EXPIRED
        assert value.value is not None

    @pytest.mark.parametrize(
        ("leg", "kwargs", "feed_figure"),
        [
            (_LISTED, {}, True),  # above fetched
            (_LISTED, {"now": _A_WEEK_ON}, True),  # above last good
            (_UNLISTED, {"fills": {"old": _fill(_UNLISTED)}}, False),
            (_UNLISTED, {}, False),  # above unmeasured
        ],
        ids=["fetched", "last good", "fill", "unmeasured"],
    )
    def test_an_override_sits_above_every_rung(
        self,
        leg: LegTerms,
        kwargs: dict,
        feed_figure: bool,
    ) -> None:
        value = _resolve(
            (leg,),
            book=_pinned_leg(0.31, leg),
            **kwargs,
        ).legs[leg.position_id]

        assert value.origin is InputOrigin.OVERRIDE
        assert value.value == pytest.approx(0.31)
        assert (value.fetched is not None) is feed_figure


class TestTheAge:
    def test_the_rate_ages_the_prices_too(self) -> None:
        """A rate feed that stops while the chain arrives is not hidden."""
        feed = FeedInputs(
            chain=_feed().chain,
            rate=_observed(_FRED_PCT, date(2026, 11, 6)),
        )

        behind = sessions_behind(_resolve(feed=feed), now=_NEXT_DAY)

        assert behind is not None
        assert behind > 3

    def test_the_alarm_fires_only_past_the_limit(self) -> None:
        resolved = _resolve()

        assert feed_alarm(resolved, now=_NEXT_DAY) is None
        alarm = feed_alarm(resolved, now=_A_WEEK_ON)
        assert alarm is not None
        assert alarm.sessions is not None
        assert alarm.headline == (
            f"PRICING FEED DOWN ({alarm.sessions} sessions old)"
        )
        assert alarm.stale_mark == f"on prices {alarm.sessions} sessions old"

    def test_it_is_graded_now_not_at_start(self) -> None:
        """A process that never restarts must not report its start age."""
        resolved = _resolve(now=_NEXT_DAY)

        assert feed_alarm(resolved, now=_NEXT_DAY) is None
        assert feed_alarm(resolved, now=_A_WEEK_ON) is not None

    def test_unpriced_is_always_alarmed(self) -> None:
        alarm = feed_alarm(
            _resolve(feed=_feed(chain=False, rate=False)),
            now=_NEXT_DAY,
        )

        assert alarm is not None
        assert alarm.headline == "PRICING FEED DOWN (not priced)"
        assert alarm.stale_mark is None


class TestAgesAreSaidAsOfTheReader:
    """Nothing fixed when the feed was read carries an age (9c.3, A3)."""

    def test_no_label_states_an_age(self) -> None:
        """Resolved a week late, so every fed value is already behind."""
        resolved = _resolve(now=_A_WEEK_ON)

        assert resolved.spot is not None
        assert resolved.risk_free_rate is not None
        details = [
            resolved.spot.detail,
            resolved.risk_free_rate.detail,
            *(value.detail for value in resolved.legs.values()),
            *(use.detail for use in resolved.series),
        ]
        assert not [d for d in details if "behind" in d or " old" in d]

    def test_a_fetched_value_reads_last_good_once_a_session_passes(
        self,
    ) -> None:
        resolved = _resolve(now=_NEXT_DAY)
        spot = resolved.spot
        assert spot is not None
        assert spot.origin is InputOrigin.FETCHED

        assert origin_at(spot, now=_NEXT_DAY) is InputOrigin.FETCHED
        assert origin_at(spot, now=_A_WEEK_ON) is InputOrigin.LAST_GOOD

    @pytest.mark.parametrize(
        "origin",
        [o for o in InputOrigin if o is not InputOrigin.FETCHED],
    )
    def test_no_other_origin_changes_name_with_age(
        self,
        origin: InputOrigin,
    ) -> None:
        assert aged_origin(origin, 9) is origin


class TestNoChainAtAll:
    """Only an override spot can price a book that has no chain anywhere."""

    def test_the_feed_is_down_however_fresh_the_rate(self) -> None:
        resolved = _resolve(
            feed=_feed(chain=False),
            book=BookInputs(
                dividend_yield=DIVIDEND,
                spot_override=Override(
                    5000.0, _PINNED_AT, reason="the close is wrong"
                ),
            ),
        )
        assert resolved.priced

        alarm = feed_alarm(resolved, now=_NEXT_DAY)

        assert alarm is not None
        assert alarm.headline == "PRICING FEED DOWN (no chain)"
        assert alarm.stale_mark == "with no chain close"
        assert "spot is your override" in alarm.sentence
        assert "None" not in alarm.sentence


class TestTheAlarmNamesWhatIsOld:
    def test_an_old_close_is_said_of_the_close(self) -> None:
        resolved = _resolve()

        alarm = feed_alarm(resolved, now=_A_WEEK_ON)

        assert alarm is not None
        assert alarm.rate_session is None
        assert f"prices from the {format_date(SESSION)} close" in alarm.sentence

    def test_an_old_rate_is_never_said_of_a_current_close(self) -> None:
        observed = date(2026, 11, 6)
        feed = FeedInputs(
            chain=_feed().chain,
            rate=_observed(_FRED_PCT, observed),
        )
        resolved = _resolve(feed=feed)

        alarm = feed_alarm(resolved, now=_NEXT_DAY)

        assert alarm is not None
        assert lagging_rate(resolved, now=_NEXT_DAY) == observed
        assert alarm.sentence.startswith(
            f"PRICING FEED DOWN: the rate, observed "
            f"{format_date(observed)}, is "
            f"{alarm.sessions} sessions old (counted to the newest published "
            "rate); spot and quotes are from the "
            f"{format_date(SESSION)} close.",
        )
        assert alarm.stale_mark == f"on a rate {alarm.sessions} sessions old"


class TestOldQuotes:
    """A lot past the limit among newer prices (decided 2026-12-01)."""

    def test_a_quote_inside_the_limit_is_not_warned(self) -> None:
        """The earlier session is one behind the chain's: within three."""
        resolved = _resolve(
            (_UNLISTED,),
            feed=_feed(history=(_earlier_session(),)),
        )

        assert resolved.legs["old"].origin is InputOrigin.LAST_GOOD
        assert old_quotes(resolved, now=_NEXT_DAY) is None
        assert oldest_quote_sessions(resolved, now=_NEXT_DAY) == 1

    def test_a_fill_past_the_limit_is_warned_as_a_fill(self) -> None:
        stale_fill = replace(_fill(_UNLISTED), session=date(2026, 11, 2))
        resolved = _resolve((_UNLISTED,), fills={"old": stale_fill})
        assert resolved.legs["old"].origin is InputOrigin.FILL

        old = old_quotes(resolved, now=_NEXT_DAY)

        assert old is not None
        assert (old.fills, old.quotes) == (True, False)
        assert old.mark.startswith("1 lot on its opening fill ")

    def test_when_everything_is_old_it_is_the_feeds_age_not_a_lots(
        self,
    ) -> None:
        """A week on, the lot is exactly as old as the close: the alarm."""
        resolved = _resolve()

        assert feed_alarm(resolved, now=_A_WEEK_ON) is not None
        assert old_quotes(resolved, now=_A_WEEK_ON) is None

    @pytest.mark.parametrize(
        ("lots", "quotes", "fills", "mark"),
        [
            (1, True, False, "1 lot on a quote 9 sessions old"),
            (1, False, True, "1 lot on its opening fill 9 sessions old"),
            (2, True, False, "2 lots on quotes up to 9 sessions old"),
            (2, False, True, "2 lots on opening fills up to 9 sessions old"),
            (
                2,
                True,
                True,
                "2 lots on quotes or fills up to 9 sessions old",
            ),
        ],
    )
    def test_the_wording(
        self,
        lots: int,
        quotes: bool,
        fills: bool,
        mark: str,
    ) -> None:
        old = OldQuotes(lots, 9, quotes, fills, limit=3)

        assert old.mark == mark
        assert old.sentence.endswith(
            "9 sessions old, past the limit of 3 sessions. See Market data.",
        )

    def test_the_mark_joins_the_feeds_own(self) -> None:
        alarm = feed_alarm(_resolve(), now=_A_WEEK_ON)
        assert alarm is not None
        old = OldQuotes(1, 20, quotes=True, fills=False, limit=3)

        assert stale_verdict_mark(alarm, old) == (
            f"{alarm.stale_mark}; 1 lot on a quote 20 sessions old"
        )
        assert stale_verdict_mark(None, old) == old.mark
        assert stale_verdict_mark(None, None) is None


class TestAFault:
    def _safely(
        self,
        feed: FeedInputs,
    ) -> tuple[ResolvedInputs, Exception | None]:
        return resolve_safely(
            book=BookInputs(dividend_yield=DIVIDEND),
            legs=(_LISTED,),
            fills={},
            policy=_POLICY,
            feed=feed,
            program_date=_NEXT_DAY.date(),
            resolved_at=_NEXT_DAY,
        )

    def test_it_retries_on_the_history_alone_and_says_so(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = resolution_module.resolve_pricing_inputs

        def breaks_on_a_cache(**kwargs: object) -> ResolvedInputs:
            if kwargs["feed"].chain is not None:  # type: ignore[attr-defined]
                raise RuntimeError("bad chain")
            return real(**kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(
            resolution_module,
            "resolve_pricing_inputs",
            breaks_on_a_cache,
        )

        resolved, fault = self._safely(
            _feed(history=(_earlier_session(4000.0),)),
        )

        assert isinstance(fault, RuntimeError)
        assert resolved.priced
        assert resolved.priced_session == _EARLIER
        assert resolved.error is not None
        assert "bad chain" in resolved.error
        assert "recorded history alone" in resolved.error

    def test_a_second_fault_leaves_it_unpriced_and_never_raises(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(**_kwargs: object) -> ResolvedInputs:
            raise RuntimeError("always")

        monkeypatch.setattr(resolution_module, "resolve_pricing_inputs", boom)

        resolved, fault = self._safely(_feed())

        assert fault is not None
        assert not resolved.priced
        assert resolved.error == "RuntimeError: always"
