"""A daily record of the option chain: IV history, and the last good prices.

The program asks its chain source for one session at a time and keeps only
the latest two, so a day's quotes that are not saved are not kept. The
refresh job therefore appends a few hundred rows
after each live chain fetch to ``exports/chain-history/SPX-<year>.jsonl``.
They are the raw close quotes (bid, ask, the vendor's IV, open interest), not
a solved IV: a raw row can be re-solved at any rate and dividend yield later.

Three kinds of row, all keyed by the chain's trading **session**:

- ``held``: one per option the book holds, so the book's own contracts have
  a daily quote history without anyone remembering to look.
- ``market``: about 120 fixed points: the standard ``SPX`` expiries from 30
  days to 3 years out, the listed put nearest 5, 10, 20, 30, 40 and 50% out
  of the money, and the at-the-money put and call. These survive rolls, so
  the series stays comparable year to year.
- ``rate``: the FRED yield the book is priced at, as it read when the chain
  was recorded (9c.3).

This is the only chain data under ``exports/`` (the raw payload lives in the
cache folder, outside the git-backed backup): about 34 KB a session, so
about 9 MB a year. Because it is backed up, it is also where the app finds
its **last good** prices (9c.3): the cache keeps only the latest two chains,
so after a restore or on a new host :func:`read_recent_sessions` is what the
book is priced from until the next refresh. A session's spot, rate and
quotes are read together, so an IV is solved at the spot and rate of its
own session.

Idempotent per session: a second run for a session already recorded writes
nothing, except the ``rate`` row if the session has none (one recorded before
9c.3, or on a run whose rate fetch failed). A book that cannot be read costs
only the ``held`` rows, and a row that cannot be read back costs only itself.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from deltadewa import constants as const
from deltadewa.constants import OptionType
from deltadewa.marketdata.chain import ChainQuote, ChainSnapshot, session_close

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from deltadewa.marketdata import Observation

__all__ = [
    "HeldContract",
    "RecordedRate",
    "SessionRecord",
    "append_daily_record",
    "listed_quote",
    "market_quotes",
    "read_held_contracts",
    "read_recent_sessions",
]

#: How many sessions back :func:`read_recent_sessions` looks by default:
#: about a trading year, the span a "last good" quote could usefully come
#: from.
DEFAULT_HISTORY_SESSIONS: Final[int] = 260

_logger = logging.getLogger(__name__)

#: How far out of the money the fixed market points sit.
_PCT_OTM: Final[tuple[float, ...]] = (5.0, 10.0, 20.0, 30.0, 40.0, 50.0)
_MIN_DAYS_OUT: Final[int] = 30
_MAX_DAYS_OUT: Final[int] = 3 * const.DAYS_PER_YEAR

#: A spread no quote reaches: the record keeps every quote, usable or not.
_ANY_SPREAD: Final[float] = float("inf")


@dataclass(frozen=True)
class HeldContract:
    """One option the book holds, as the chain names it."""

    expiry: date
    option_type: OptionType
    strike: float


@dataclass(frozen=True)
class RecordedRate:
    """The FRED yield recorded beside one session's quotes.

    Attributes:
        series: The FRED series (``DGS1``).
        value_pct: The yield in percent, as FRED published it.
        observed: The observation date of the yield, or ``None`` if the
            reading carried none.

    """

    series: str
    value_pct: float
    observed: date | None


@dataclass(frozen=True)
class SessionRecord:
    """One session read back from the history.

    Attributes:
        session: The trading session.
        spot: The index level the session's quotes were struck at.
        rate: The rate recorded that session, or ``None`` (a session
            recorded before 9c.3 has none).
        quotes: The recorded quotes (held and market rows).

    """

    session: date
    spot: float
    rate: RecordedRate | None
    quotes: tuple[ChainQuote, ...]

    def snapshot(self) -> ChainSnapshot:
        """Return the session as a chain snapshot of its recorded quotes.

        Only the recorded contracts are in it, so a contract it does not
        list may well have been listed that day: read an ``ABSENT`` here as
        "not recorded".
        """
        return ChainSnapshot(
            underlying="SPX",
            spot=self.spot,
            quoted_at=session_close(self.session),
            session_date=self.session,
            quotes=self.quotes,
        )


def read_held_contracts(book_path: Path) -> tuple[HeldContract, ...]:
    """Read the held options from the book file, read-only.

    Deliberately not :meth:`ProgramState.load`: that attaches the position
    history and takes the state lock, and the refresh job must have no such
    side effects on a book the app owns.

    Args:
        book_path: ``exports/program_state.json``.

    Returns:
        The distinct contracts, in book order.

    Raises:
        OSError: If the file cannot be read.
        ValueError: If it is not JSON.
        KeyError: If a position lacks a contract field.
        TypeError: If the document is not the expected shape.

    """
    document = json.loads(book_path.read_text(encoding="utf-8"))
    held: list[HeldContract] = []
    for position in document["positions"]:
        contract = HeldContract(
            expiry=datetime.fromisoformat(position["maturity_date"]).date(),
            option_type=OptionType(position["option_type"]),
            strike=float(position["strike_price"]),
        )
        if contract not in held:
            held.append(contract)
    return tuple(held)


def listed_quote(
    snapshot: ChainSnapshot,
    contract: HeldContract,
) -> ChainQuote | None:
    """Return the chain's quote for a held contract, or ``None`` if unlisted.

    Any spread counts: the question is whether the contract is on the chain,
    not whether its quote is usable.
    """
    return snapshot.match(
        expiry=contract.expiry,
        option_type=contract.option_type,
        strike=contract.strike,
        max_spread_pct=_ANY_SPREAD,
    ).quote


def _nearest(strikes: Sequence[float], wanted: float) -> float:
    """Return the listed strike closest to *wanted*."""
    return min(strikes, key=lambda listed: abs(listed - wanted))


def market_quotes(snapshot: ChainSnapshot) -> list[ChainQuote]:
    """Return the fixed market points off *snapshot*.

    Args:
        snapshot: The parsed chain.

    Returns:
        One quote per distinct (expiry, type, strike) point, for the
        standard expiries 30 days to 3 years out.

    """
    low = snapshot.session_date + timedelta(days=_MIN_DAYS_OUT)
    high = snapshot.session_date + timedelta(days=_MAX_DAYS_OUT)
    points: dict[tuple[date, OptionType, float], ChainQuote] = {}
    for expiry in snapshot.expiries():
        if not low <= expiry <= high:
            continue
        puts = snapshot.listed_strikes(
            expiry=expiry,
            option_type=OptionType.PUT,
        )
        calls = snapshot.listed_strikes(
            expiry=expiry,
            option_type=OptionType.CALL,
        )
        wanted: list[tuple[OptionType, float]] = []
        if puts:
            wanted.extend(
                (
                    OptionType.PUT,
                    _nearest(puts, snapshot.spot * (1.0 - pct / 100.0)),
                )
                for pct in _PCT_OTM
            )
            wanted.append((OptionType.PUT, _nearest(puts, snapshot.spot)))
        if calls:
            wanted.append((OptionType.CALL, _nearest(calls, snapshot.spot)))
        for option_type, strike in wanted:
            quote = snapshot.match(
                expiry=expiry,
                option_type=option_type,
                strike=strike,
                max_spread_pct=_ANY_SPREAD,
            ).quote
            if quote is not None:
                points[expiry, option_type, strike] = quote
    return list(points.values())


def _row(
    kind: str,
    quote: ChainQuote,
    snapshot: ChainSnapshot,
) -> dict[str, Any]:
    """Serialise one quote."""
    return {
        "session": snapshot.session_date.isoformat(),
        "kind": kind,
        "symbol": quote.symbol,
        "root": quote.root,
        "expiry": quote.expiry.isoformat(),
        "type": quote.option_type.value,
        "strike": quote.strike,
        "bid": quote.bid,
        "ask": quote.ask,
        "vendor_iv": quote.vendor_iv,
        "open_interest": quote.open_interest,
        "volume": quote.volume,
        "underlying": snapshot.spot,
    }


def _read_text(path: Path) -> str:
    """Read *path*; an undecodable byte spoils its own row, not the file."""
    return path.read_text(encoding="utf-8", errors="replace")


def _last_session(path: Path) -> str | None:
    """Return the session of the file's last readable row, or ``None``."""
    if not path.exists():
        return None
    for line in reversed(_read_text(path).splitlines()):
        try:
            return str(json.loads(line)["session"])
        except (ValueError, KeyError, TypeError):
            continue
    return None


def _has_rate_row(path: Path, session: str) -> bool:
    """Whether *path* records a rate for *session*."""
    for line in _read_text(path).splitlines():
        try:
            row = json.loads(line)
            if row["session"] == session and row["kind"] == "rate":
                return True
        except (ValueError, KeyError, TypeError):
            continue
    return False


def _rate_row(
    session: str,
    rate: Observation[float],
    series: str,
) -> dict[str, Any]:
    return {
        "session": session,
        "kind": "rate",
        "series": series,
        "value": rate.value,
        "observed": (
            None if rate.as_of is None else rate.as_of.date().isoformat()
        ),
    }


def _append_rows(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        # Nothing to record writes nothing: not an empty file, and never
        # the torn-row repair's lone newline (#534).
        return
    payload = "".join(json.dumps(row) + "\n" for row in rows)
    text = _read_text(path) if path.exists() else ""
    if text and not text.endswith("\n"):
        # A torn final row (a crash mid-append): start on a fresh line so
        # the first new row is not glued onto the corrupt one.
        payload = "\n" + payload
    with path.open("a", encoding="utf-8") as handle:
        handle.write(payload)


def append_daily_record(
    snapshot: ChainSnapshot,
    held: Iterable[HeldContract] | None,
    history_dir: Path,
    *,
    rate: Observation[float] | None = None,
    rate_series: str | None = None,
) -> int:
    """Append one session's rows to ``<history_dir>/SPX-<year>.jsonl``.

    Args:
        snapshot: The parsed chain.
        held: The contracts the book holds, or ``None`` when the book could
            not be read (the market rows are still written).
        history_dir: Where the yearly files live; created if absent.
        rate: The rate to record beside the session, or ``None``.
        rate_series: The FRED series *rate* is from.

    Returns:
        The number of rows written; ``0`` when this session is already
        recorded, rate included. A recorded session with no rate row gets
        that one row.

    """
    history_dir.mkdir(parents=True, exist_ok=True)
    path = history_dir / f"SPX-{snapshot.session_date.year}.jsonl"
    session = snapshot.session_date.isoformat()
    rate_rows = (
        []
        if rate is None or rate_series is None
        else [_rate_row(session, rate, rate_series)]
    )
    if _last_session(path) == session:
        if not rate_rows or _has_rate_row(path, session):
            return 0
        _append_rows(path, rate_rows)
        return len(rate_rows)
    rows: list[dict[str, Any]] = []
    for contract in held or ():
        quote = listed_quote(snapshot, contract)
        if quote is None:
            _logger.warning(
                "chain history: a held option is not listed on the chain",
            )
            continue
        rows.append(_row("held", quote, snapshot))
    rows.extend(
        _row("market", quote, snapshot) for quote in market_quotes(snapshot)
    )
    rows.extend(rate_rows)
    _append_rows(path, rows)
    return len(rows)


@dataclass
class _Building:
    """One session's rows as they are read back."""

    spot: float | None
    rate: RecordedRate | None
    quotes: dict[str, ChainQuote]


def _quote_from_row(row: dict[str, Any]) -> ChainQuote:
    """Read one ``held`` or ``market`` row back into a quote."""
    return ChainQuote(
        symbol=str(row["symbol"]),
        root=str(row["root"]),
        expiry=date.fromisoformat(row["expiry"]),
        option_type=OptionType(row["type"]),
        strike=float(row["strike"]),
        bid=float(row["bid"]),
        ask=float(row["ask"]),
        vendor_iv=(
            None if row.get("vendor_iv") is None else float(row["vendor_iv"])
        ),
        open_interest=(
            None
            if row.get("open_interest") is None
            else int(row["open_interest"])
        ),
        volume=None if row.get("volume") is None else int(row["volume"]),
    )


def _add_row(sessions: dict[date, _Building], row: dict[str, Any]) -> None:
    """Fold one row into its session."""
    session = date.fromisoformat(row["session"])
    building = sessions.setdefault(session, _Building(None, None, {}))
    if row["kind"] == "rate":
        observed = row.get("observed")
        building.rate = RecordedRate(
            series=str(row["series"]),
            value_pct=float(row["value"]),
            observed=(
                None if observed is None else date.fromisoformat(observed)
            ),
        )
        return
    quote = _quote_from_row(row)
    building.quotes[quote.symbol] = quote
    building.spot = float(row["underlying"])


def read_recent_sessions(
    history_dir: Path,
    *,
    limit: int = DEFAULT_HISTORY_SESSIONS,
    on_or_before: date | None = None,
) -> tuple[SessionRecord, ...]:
    """Read the newest recorded sessions back, newest first.

    A row that cannot be read is skipped with a warning, never fatal: one
    torn line must not leave the book unpriced. Neither must a file that
    cannot be opened, which is skipped the same way.

    Args:
        history_dir: ``exports/chain-history``. Missing reads as empty.
        limit: How many sessions to return at most.
        on_or_before: Ignore sessions after this day, or ``None``.

    Returns:
        The sessions, newest first. A session with no quote row (and so no
        spot) is left out.

    """
    if limit <= 0 or not history_dir.is_dir():
        return ()
    found: dict[date, _Building] = {}
    skipped = 0
    for path in sorted(history_dir.glob("SPX-*.jsonl"), reverse=True):
        try:
            lines = _read_text(path).splitlines()
        except OSError:
            _logger.warning(
                "chain history: %s could not be read and is skipped",
                path.name,
                exc_info=True,
            )
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if (
                    on_or_before is not None
                    and date.fromisoformat(row["session"]) > on_or_before
                ):
                    continue
                _add_row(found, row)
            except (ValueError, KeyError, TypeError):
                skipped += 1
        # A year file holds one year's sessions: once there are enough,
        # an older file cannot add a newer one.
        if sum(1 for b in found.values() if b.spot is not None) >= limit:
            break
    if skipped:
        _logger.warning("chain history: skipped %d unreadable rows", skipped)
    return tuple(
        SessionRecord(
            session=session,
            spot=building.spot,
            rate=building.rate,
            quotes=tuple(building.quotes.values()),
        )
        for session, building in sorted(found.items(), reverse=True)
        if building.spot is not None
    )[:limit]
