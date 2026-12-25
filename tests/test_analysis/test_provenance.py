"""The one freshness channel (9c.3, A3): what the ledger says, and when.

The ledger is what the pages' header, the Market data panel, ``/health`` and
the digest all read. One alarm: the feed's prices past the limit, or nothing
priced. Everything else it states without alarming.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis.market_environment import (
    DataQuality,
    MarketEnvironment,
)
from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    ResolvedInputs,
    ResolvedValue,
)
from deltadewa.analysis.provenance import (
    ProvenanceLedger,
    build_provenance_ledger,
)
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
    Override,
)
from tests.ips_sections import REVIEW

_NEW_YORK = ZoneInfo("America/New_York")
_NOW = datetime(2026, 11, 17, 12, tzinfo=_NEW_YORK)
_A_WEEK_ON = datetime(2026, 11, 24, 12, tzinfo=_NEW_YORK)
_SESSION = date(2026, 11, 16)
_AS_OF = date(2026, 11, 17)
_REVIEW = REVIEW


def _stamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=_NEW_YORK)


def _lot(position_id: str, override: Override | None = None) -> LegRecord:
    return LegRecord(
        position_id=position_id,
        option_type=OptionType.PUT,
        strike_price=4000.0,
        maturity_date=_stamp(date(2027, 12, 17)),
        quantity=5,
        contract_size=100,
        exercise_style=ExerciseStyle.EUROPEAN,
        volatility_override=override,
    )


def _value(
    value: float | None,
    origin: InputOrigin = InputOrigin.FETCHED,
    *,
    detail: str = "detail",
    fetched: float | None = None,
) -> ResolvedValue:
    return ResolvedValue(
        value,
        origin,
        detail,
        session=_SESSION,
        fetched=fetched,
    )


def _resolution(
    legs: dict[str, ResolvedValue] | None = None,
    *,
    spot: ResolvedValue | None = None,
    priced: bool = True,
    error: str | None = None,
    surface_error: str | None = None,
) -> ResolvedInputs:
    return ResolvedInputs(
        spot=(spot or _value(5000.0)) if priced else None,
        risk_free_rate=_value(0.045) if priced else None,
        dividend_yield=0.013,
        legs=legs or {},
        readings={},
        series=(),
        priced_session=_SESSION if priced else None,
        rate_session=_SESSION if priced else None,
        feed_down_after_sessions=3,
        error=error,
        resolved_at=_NOW,
        surface_error=surface_error,
    )


def _environment(
    quality: DataQuality = DataQuality.CACHED,
) -> MarketEnvironment:
    return MarketEnvironment(
        vix=18.0,
        regime_band_position_pct=30.0,
        regime_label=None,
        skew_index=None,
        skew_percentile=None,
        term_structure=None,
        term_shape=None,
        forward_vol_front_3m=None,
        hedge_cost_verdict=None,
        data_quality=quality,
        as_of=_stamp(_SESSION),
        oldest_series="skew",
    )


def _ledger(
    record: BookRecord | None = None,
    resolution: ResolvedInputs | None = None,
    *,
    quality: DataQuality = DataQuality.CACHED,
    now: datetime = _NOW,
    as_of: date = _AS_OF,
) -> ProvenanceLedger:
    return build_provenance_ledger(
        _environment(quality),
        record or BookRecord(),
        _REVIEW,
        resolution=resolution or _resolution(),
        as_of=as_of,
        now=now,
    )


class TestTheFreshnessLine:
    def test_current_prices_name_their_close(self) -> None:
        ledger = _ledger()

        assert ledger.alarm is None
        assert ledger.freshness_sentence == (
            f"Prices from the {format_date(_SESSION)} close."
        )

    def test_behind_inside_the_limit_says_how_far(self) -> None:
        ledger = _ledger(now=datetime(2026, 11, 18, 12, tzinfo=_NEW_YORK))

        assert ledger.alarm is None
        assert "(1 session old)" in ledger.freshness_sentence

    def test_a_lagging_rate_is_named_not_blamed_on_the_close(self) -> None:
        resolution = replace(_resolution(), rate_session=date(2026, 11, 12))

        ledger = _ledger(resolution=resolution)

        assert ledger.alarm is None
        assert ledger.freshness_sentence.startswith(
            f"Prices from the {format_date(_SESSION)} close; the rate, "
            "observed 12 Nov 2026, is ",
        )
        assert ledger.freshness_sentence.endswith(" old.")

    def test_priced_with_no_chain_close_is_the_alarm(self) -> None:
        """An override spot and a cached rate price a book with no chain."""
        resolution = replace(_resolution(), priced_session=None)

        ledger = _ledger(resolution=resolution)

        assert ledger.alarm is not None
        assert ledger.alarm.headline == "PRICING FEED DOWN (no chain)"
        assert ledger.alarm.stale_mark == "with no chain close"
        assert ledger.freshness_sentence == (
            "PRICING FEED DOWN: no option chain is cached or recorded; spot "
            "is your override. The policy allows 3 sessions. Run the "
            "refresh and restart the app (docs/RUNBOOK.md §9)."
        )

    def test_past_the_limit_it_is_the_alarm(self) -> None:
        ledger = _ledger(now=_A_WEEK_ON)

        assert ledger.alarm is not None
        assert ledger.freshness_sentence == ledger.alarm.sentence
        assert ledger.freshness_sentence.startswith("PRICING FEED DOWN")

    def test_unpriced_says_so(self) -> None:
        ledger = _ledger(resolution=_resolution(priced=False))

        assert not ledger.priced
        assert "nothing is priced" in ledger.freshness_sentence


class TestOnlyTheFeedAlarms:
    @pytest.mark.parametrize(
        "quality",
        [DataQuality.STALE, DataQuality.STATIC, DataQuality.UNAVAILABLE],
    )
    def test_stale_market_readings_are_noted_not_alarmed(
        self,
        quality: DataQuality,
    ) -> None:
        ledger = _ledger(quality=quality)

        assert ledger.alarm is None
        assert ledger.market_readings_note is not None
        assert "they do not price the book" in ledger.market_readings_note

    def test_current_market_readings_say_nothing(self) -> None:
        assert _ledger().market_readings_note is None

    def test_a_due_dividend_and_an_override_do_not_alarm(self) -> None:
        record = BookRecord(
            spot_override=Override(
                4900.0, _stamp(date(2026, 1, 2)), reason="the close is wrong"
            ),
            dividend_yield=DividendYield(0.013, _stamp(date(2026, 1, 2))),
        )

        ledger = _ledger(record)

        assert ledger.alarm is None


class TestTheDividend:
    @pytest.mark.parametrize(
        ("confirmed", "due", "words"),
        [
            (date(2026, 11, 1), False, "confirmed 1 Nov 2026"),
            (date(2026, 7, 1), True, "due for review"),
            (None, True, "never confirmed"),
        ],
        ids=["recent", "past the cadence", "never"],
    )
    def test_graded_by_the_review_cadence(
        self,
        confirmed: date | None,
        due: bool,
        words: str,
    ) -> None:
        stamp = None if confirmed is None else _stamp(confirmed)

        ledger = _ledger(
            BookRecord(dividend_yield=DividendYield(0.013, stamp)),
        )

        assert ledger.dividend is not None
        assert ledger.dividend.due is due
        assert words in ledger.dividend.detail


class TestOverrides:
    def test_each_is_listed_with_its_age_and_the_feeds_figure(self) -> None:
        record = BookRecord(
            legs=(
                _lot(
                    "a",
                    Override(
                        0.31,
                        _stamp(date(2026, 11, 10)),
                        reason="the close is wrong",
                    ),
                ),
            ),
            spot_override=Override(
                4900.0, _stamp(date(2026, 11, 16)), reason="the close is wrong"
            ),
        )
        resolution = _resolution(
            {"a": _value(0.31, InputOrigin.OVERRIDE, fetched=0.27)},
            spot=_value(4900.0, InputOrigin.OVERRIDE, fetched=5000.0),
        )

        spot, leg = _ledger(record, resolution).overrides

        assert spot.sentence() == (
            "Override active: Spot is your 4,900.00, set 1 day ago; "
            "the feed says 5,000.00. Reason given: the close is wrong."
        )
        assert spot.row_words().endswith("reason given: the close is wrong")
        assert "is your 31.00%, set 7 days ago; the feed says 27.00%" in (
            leg.sentence()
        )

    def test_one_on_an_unpriced_book_is_still_listed(self) -> None:
        """Read off the saved book: an unpriced book cannot hide a pin."""
        record = BookRecord(
            spot_override=Override(
                4900.0, _stamp(date(2026, 11, 16)), reason="the close is wrong"
            ),
        )

        (note,) = _ledger(record, _resolution(priced=False)).overrides

        assert "the feed has no figure" in note.sentence()

    def test_a_reason_ending_in_a_stop_takes_no_second_one(self) -> None:
        record = BookRecord(
            spot_override=Override(
                4900.0,
                _stamp(date(2026, 11, 16)),
                reason="The close is wrong.",
            ),
        )

        (note,) = _ledger(record).overrides

        assert note.sentence().endswith("Reason given: The close is wrong.")


class TestWhatEveryLotIsPricedOn:
    def test_unmeasured_and_fallback_lots_are_named(self) -> None:
        record = BookRecord(
            legs=(_lot("none"), _lot("fill"), _lot("old"), _lot("new")),
        )
        resolution = _resolution(
            {
                "none": _value(None, InputOrigin.UNMEASURED, detail="gone"),
                "fill": _value(0.2, InputOrigin.FILL, detail="from fill"),
                "old": _value(0.2, InputOrigin.LAST_GOOD, detail="old"),
                "new": _value(0.2),
            },
        )

        ledger = _ledger(record, resolution)

        assert [line.split(": ", 1)[1] for line in ledger.unmeasured] == [
            "gone.",
        ]
        assert [line.split(": ", 1)[1] for line in ledger.notes] == [
            "from fill.",
            "old.",
        ]

    def test_faults_are_said_in_words(self) -> None:
        ledger = _ledger(
            resolution=_resolution(error="boom", surface_error="no surface"),
        )

        assert ledger.faults[0] == "Pricing fault: boom."
        assert "no surface" in ledger.faults[1]


def test_the_oldest_market_reading_is_named_in_words_not_as_a_key() -> None:
    env = replace(_environment(DataQuality.STALE), oldest_series="skew_index")
    ledger = build_provenance_ledger(
        env,
        BookRecord(),
        _REVIEW,
        resolution=_resolution(),
        now=_NOW,
        as_of=_AS_OF,
    )

    note = ledger.market_readings_note

    assert note is not None
    assert "(the oldest is the SKEW index)" in note
    assert "skew_index" not in note
