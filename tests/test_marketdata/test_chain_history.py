"""Tests for deltadewa.marketdata.chain_history: the daily chain record."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from deltadewa.constants import OptionType
from deltadewa.marketdata import Observation, Source
from deltadewa.marketdata.chain_history import (
    HeldContract,
    RecordedRate,
    append_daily_record,
    market_quotes,
    read_held_contracts,
    read_recent_sessions,
)
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from tests.chain_builders import (
    BOTH_ROOTS,
    DECEMBER,
    JUNE_THURSDAY,
    SESSION,
    WEEKLY_ONLY,
    payload,
    priced_contract,
    standard_chain,
)

_HELD = HeldContract(DECEMBER, OptionType.PUT, 4000.0)


@pytest.fixture(name="snapshot")
def _snapshot():
    return parse_marketdata_chain(standard_chain())


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _rate(value_pct: float, observed: date) -> Observation[float]:
    """Return a cached FRED reading observed on *observed*."""
    stamp = datetime(observed.year, observed.month, observed.day, tzinfo=UTC)
    return Observation(
        value=value_pct,
        source=Source.CACHED,
        as_of=stamp,
        fetched_at=stamp,
    )


def _record(history_dir: Path, session: date, value_pct: float) -> None:
    """Record one session of the standard chain with its rate."""
    append_daily_record(
        parse_marketdata_chain(standard_chain(session=session)),
        [_HELD],
        history_dir,
        rate=_rate(value_pct, session),
        rate_series="DGS1",
    )


class TestMarketQuotes:
    """The fixed market points."""

    def test_only_standard_expiries_inside_the_window(self, snapshot) -> None:
        """The weekly-only date is not a standard expiry, so it is not kept."""
        expiries = {quote.expiry for quote in market_quotes(snapshot)}

        assert expiries == {JUNE_THURSDAY, DECEMBER, BOTH_ROOTS}
        assert WEEKLY_ONLY not in expiries

    def test_points_are_distinct(self, snapshot) -> None:
        """A coarse grid can land two percentages on one strike: kept once."""
        quotes = market_quotes(snapshot)
        keys = [(q.expiry, q.option_type, q.strike) for q in quotes]

        assert len(keys) == len(set(keys))

    def test_puts_at_the_fixed_distances_out_of_the_money(
        self,
        snapshot,
    ) -> None:
        """5000 spot: 20/30/40/50% OTM are 4000/3500/3000/2500."""
        strikes = {
            q.strike
            for q in market_quotes(snapshot)
            if q.expiry == DECEMBER and q.option_type is OptionType.PUT
        }

        assert {4000.0, 3500.0, 3000.0, 2500.0} <= strikes
        assert 5000.0 in strikes

    def test_a_call_is_taken_at_the_money_when_listed(self) -> None:
        """The at-the-money call joins the puts where calls are listed."""
        contracts = [
            priced_contract("SPX", DECEMBER, OptionType.PUT, 5000.0),
            priced_contract("SPX", DECEMBER, OptionType.CALL, 5000.0),
        ]
        quotes = market_quotes(parse_marketdata_chain(payload(contracts)))

        assert {q.option_type for q in quotes} == {
            OptionType.PUT,
            OptionType.CALL,
        }

    def test_the_count_is_bounded(self, snapshot) -> None:
        """Roughly a handful per expiry, never the whole chain."""
        assert 3 <= len(market_quotes(snapshot)) <= 3 * 8


class TestAppendDailyRecord:
    """One session's rows, idempotently."""

    def test_writes_held_and_market_rows_to_a_yearly_file(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        written = append_daily_record(snapshot, [_HELD], tmp_path)

        rows = _rows(tmp_path / "SPX-2026.jsonl")
        assert written == len(rows)
        assert {row["kind"] for row in rows} == {"held", "market"}
        assert {row["session"] for row in rows} == {SESSION.isoformat()}
        held = [row for row in rows if row["kind"] == "held"]
        assert len(held) == 1
        assert held[0]["strike"] == pytest.approx(4000.0)
        assert held[0]["underlying"] == pytest.approx(5000.0)
        assert held[0]["bid"] > 0
        assert held[0]["vendor_iv"] is not None

    def test_a_second_run_for_the_same_session_writes_nothing(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        append_daily_record(snapshot, [_HELD], tmp_path)
        before = (tmp_path / "SPX-2026.jsonl").read_text()

        assert append_daily_record(snapshot, [_HELD], tmp_path) == 0
        assert (tmp_path / "SPX-2026.jsonl").read_text() == before

    def test_a_session_with_no_rows_writes_nothing(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        """#534: not an empty file, and never a lone newline."""
        empty = replace(snapshot, quotes=())

        assert append_daily_record(empty, None, tmp_path) == 0
        assert append_daily_record(empty, None, tmp_path) == 0

        assert not (tmp_path / "SPX-2026.jsonl").exists()

    def test_an_empty_file_gets_no_leading_newline(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        """An empty file is no torn row, so there is nothing to repair."""
        path = tmp_path / "SPX-2026.jsonl"
        path.write_text("")

        append_daily_record(snapshot, [_HELD], tmp_path)

        assert not path.read_text().startswith("\n")

    def test_a_new_session_appends(self, snapshot, tmp_path: Path) -> None:
        append_daily_record(snapshot, [_HELD], tmp_path)
        next_day = parse_marketdata_chain(
            standard_chain(session=date(2026, 11, 17)),
        )
        assert next_day.session_date == date(2026, 11, 17)

        written = append_daily_record(next_day, [_HELD], tmp_path)

        sessions = [r["session"] for r in _rows(tmp_path / "SPX-2026.jsonl")]
        assert written > 0
        assert sessions[-1] == "2026-11-17"
        assert SESSION.isoformat() in sessions

    def test_no_book_still_records_the_market_points(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        append_daily_record(snapshot, None, tmp_path)

        rows = _rows(tmp_path / "SPX-2026.jsonl")
        assert rows
        assert {row["kind"] for row in rows} == {"market"}

    def test_a_held_option_the_chain_does_not_list_is_skipped(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        unlisted = HeldContract(DECEMBER, OptionType.PUT, 4050.0)

        append_daily_record(snapshot, [unlisted, _HELD], tmp_path)

        held = [
            r for r in _rows(tmp_path / "SPX-2026.jsonl") if r["kind"] == "held"
        ]
        assert [row["strike"] for row in held] == [4000.0]

    def test_a_torn_last_line_does_not_defeat_idempotency(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        """A partial final row is skipped; the last readable row decides."""
        append_daily_record(snapshot, None, tmp_path)
        path = tmp_path / "SPX-2026.jsonl"
        path.write_text(path.read_text() + '{"session": "2026-11-1')

        assert append_daily_record(snapshot, None, tmp_path) == 0

    def test_a_torn_last_line_is_not_glued_onto_the_next_sessions_rows(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        """A crash mid-append leaves a partial row; the next session starts
        on a fresh line so every row it wrote still parses."""
        append_daily_record(snapshot, None, tmp_path)
        path = tmp_path / "SPX-2026.jsonl"
        path.write_text(path.read_text() + '{"session": "2026-11-1')
        next_day = parse_marketdata_chain(
            standard_chain(session=date(2026, 11, 17)),
        )

        written = append_daily_record(next_day, None, tmp_path)

        parsed = 0
        for line in path.read_text().splitlines():
            try:
                json.loads(line)
            except ValueError:
                continue
            parsed += 1
        sessions = [
            json.loads(line)["session"]
            for line in path.read_text().splitlines()[-written:]
        ]
        assert set(sessions) == {"2026-11-17"}
        assert parsed == len(path.read_text().splitlines()) - 1

    def test_the_file_is_named_for_the_sessions_year(
        self,
        tmp_path: Path,
    ) -> None:
        january = parse_marketdata_chain(
            standard_chain(session=date(2027, 1, 4)),
        )

        append_daily_record(january, None, tmp_path)

        assert (tmp_path / "SPX-2027.jsonl").exists()

    def test_the_history_directory_is_created(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        target = tmp_path / "exports" / "chain-history"

        append_daily_record(snapshot, None, target)

        assert (target / "SPX-2026.jsonl").exists()

    def test_the_default_chain_is_the_session_above(
        self,
        snapshot,
    ) -> None:
        """Guards the builder: the fixtures describe the 2026-11-16 close."""
        assert snapshot.session_date == SESSION


class TestTheRateRow:
    """9c.3: the rate is recorded beside the quotes it prices."""

    def test_it_is_written_once_with_its_observation_date(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        append_daily_record(
            snapshot,
            [_HELD],
            tmp_path,
            rate=_rate(4.1, SESSION),
            rate_series="DGS1",
        )

        (row,) = [
            r for r in _rows(tmp_path / "SPX-2026.jsonl") if r["kind"] == "rate"
        ]
        assert row == {
            "session": SESSION.isoformat(),
            "kind": "rate",
            "series": "DGS1",
            "value": 4.1,
            "observed": SESSION.isoformat(),
        }

    def test_a_recorded_session_with_no_rate_gets_the_one_row(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        """A 2.x refresh, or a failed rate fetch, left the session without."""
        written = append_daily_record(snapshot, [_HELD], tmp_path)
        path = tmp_path / "SPX-2026.jsonl"
        before = _rows(path)

        assert written > 0
        again = append_daily_record(
            snapshot,
            [_HELD],
            tmp_path,
            rate=_rate(4.1, SESSION),
            rate_series="DGS1",
        )
        third = append_daily_record(
            snapshot,
            [_HELD],
            tmp_path,
            rate=_rate(4.1, SESSION),
            rate_series="DGS1",
        )

        assert (again, third) == (1, 0)
        *kept, added = _rows(path)
        assert kept == before
        assert added["kind"] == "rate"
        (session,) = read_recent_sessions(tmp_path)
        assert session.rate == RecordedRate("DGS1", 4.1, SESSION)

    def test_no_rate_writes_no_rate_row(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        append_daily_record(snapshot, [_HELD], tmp_path)

        kinds = {r["kind"] for r in _rows(tmp_path / "SPX-2026.jsonl")}
        assert "rate" not in kinds


class TestReadRecentSessions:
    """The history is read back as sessions: where last good prices are."""

    def test_sessions_come_back_newest_first_with_spot_rate_and_quotes(
        self,
        tmp_path: Path,
    ) -> None:
        _record(tmp_path, SESSION, 4.1)
        _record(tmp_path, date(2026, 11, 17), 4.2)

        newest, older = read_recent_sessions(tmp_path)

        assert newest.session == date(2026, 11, 17)
        assert older.session == SESSION
        assert newest.spot == pytest.approx(5000.0)
        assert newest.rate == RecordedRate("DGS1", 4.2, date(2026, 11, 17))
        assert older.rate == RecordedRate("DGS1", 4.1, SESSION)
        held = [q for q in older.quotes if q.strike == pytest.approx(4000.0)]
        assert any(q.expiry == DECEMBER for q in held)

    def test_a_quote_read_back_is_the_quote_recorded(
        self,
        snapshot,
        tmp_path: Path,
    ) -> None:
        append_daily_record(snapshot, [_HELD], tmp_path)

        (session,) = read_recent_sessions(tmp_path)

        original = {quote.symbol: quote for quote in snapshot.quotes}
        assert session.quotes
        assert all(quote == original[quote.symbol] for quote in session.quotes)
        assert session.snapshot().spot == snapshot.spot

    def test_it_reads_across_a_year_boundary(self, tmp_path: Path) -> None:
        _record(tmp_path, date(2026, 12, 31), 4.1)
        _record(tmp_path, date(2027, 1, 4), 4.0)

        days = [s.session for s in read_recent_sessions(tmp_path)]

        assert days == [date(2027, 1, 4), date(2026, 12, 31)]

    def test_the_limit_and_the_cut_off_day(self, tmp_path: Path) -> None:
        for day in (SESSION, date(2026, 11, 17), date(2026, 11, 18)):
            _record(tmp_path, day, 4.1)

        (only,) = read_recent_sessions(tmp_path, limit=1)
        assert only.session == date(2026, 11, 18)

        earlier = read_recent_sessions(tmp_path, on_or_before=SESSION)
        assert [s.session for s in earlier] == [SESSION]

    def test_a_torn_row_costs_only_itself(self, tmp_path: Path) -> None:
        """One unreadable line must not leave the book unpriced."""
        _record(tmp_path, SESSION, 4.1)
        path = tmp_path / "SPX-2026.jsonl"
        path.write_text(path.read_text() + '{"session": "2026-11-1')

        (session,) = read_recent_sessions(tmp_path)

        assert session.session == SESSION
        assert session.quotes

    def test_an_undecodable_byte_costs_only_its_row(
        self,
        tmp_path: Path,
    ) -> None:
        _record(tmp_path, SESSION, 4.1)
        path = tmp_path / "SPX-2026.jsonl"
        path.write_bytes(path.read_bytes() + b"\xff\xfe not text\n")

        (session,) = read_recent_sessions(tmp_path)

        assert session.session == SESSION
        assert session.quotes

    def test_a_file_that_cannot_be_opened_costs_only_itself(
        self,
        tmp_path: Path,
    ) -> None:
        """A directory under the year's file name stands in for it."""
        _record(tmp_path, SESSION, 4.1)
        (tmp_path / "SPX-2027.jsonl").mkdir()

        (session,) = read_recent_sessions(tmp_path)

        assert session.session == SESSION

    def test_a_session_with_only_a_rate_has_no_spot_and_is_left_out(
        self,
        tmp_path: Path,
    ) -> None:
        (tmp_path / "SPX-2026.jsonl").write_text(
            json.dumps(
                {
                    "session": SESSION.isoformat(),
                    "kind": "rate",
                    "series": "DGS1",
                    "value": 4.1,
                    "observed": SESSION.isoformat(),
                },
            )
            + "\n",
        )

        assert read_recent_sessions(tmp_path) == ()

    def test_no_directory_reads_as_empty(self, tmp_path: Path) -> None:
        assert read_recent_sessions(tmp_path / "missing") == ()


class TestReadHeldContracts:
    """The book is read for its contracts only, read-only."""

    def _book(self, tmp_path: Path, positions: list[dict]) -> Path:
        path = tmp_path / "program_state.json"
        path.write_text(json.dumps({"positions": positions}))
        return path

    def test_reads_type_strike_and_expiry_in_book_order(
        self,
        tmp_path: Path,
    ) -> None:
        path = self._book(
            tmp_path,
            [
                {
                    "option_type": "PUT",
                    "strike_price": 4000.0,
                    "maturity_date": "2027-12-17T00:00:00-05:00",
                },
                {
                    "option_type": "PUT",
                    "strike_price": 4400.0,
                    "maturity_date": "2027-06-17T00:00:00",
                },
            ],
        )

        assert read_held_contracts(path) == (
            HeldContract(DECEMBER, OptionType.PUT, 4000.0),
            HeldContract(JUNE_THURSDAY, OptionType.PUT, 4400.0),
        )

    def test_a_contract_held_in_two_lots_is_one(self, tmp_path: Path) -> None:
        lot = {
            "option_type": "PUT",
            "strike_price": 4000.0,
            "maturity_date": "2027-12-17T00:00:00",
        }

        assert len(read_held_contracts(self._book(tmp_path, [lot, lot]))) == 1

    def test_a_missing_file_raises_os_error(self, tmp_path: Path) -> None:
        with pytest.raises(OSError):
            read_held_contracts(tmp_path / "program_state.json")

    @pytest.mark.parametrize(
        "text",
        ["not json", "{}", '{"positions": [{"option_type": "PUT"}]}'],
    )
    def test_an_unexpected_shape_raises(
        self,
        tmp_path: Path,
        text: str,
    ) -> None:
        path = tmp_path / "program_state.json"
        path.write_text(text)

        with pytest.raises((ValueError, KeyError, TypeError)):
            read_held_contracts(path)
