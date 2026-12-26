"""An invented book, served and dumped as text for a cold read (#558).

    poetry run python -m tests.cold_read <output-dir>

builds one invented book in four states (the feed healthy, the feed down, a
price override active, the day after a recorded time roll), and for each
writes what a reader would meet to
``<output-dir>/pages/<state>/``: ``/monitor`` and ``/design`` as they load and
with every section open, last Monday's digest, ``/health``, and ``/design``
after Review and after Confirm. The ``cold-reader`` agent is given the files
under ``pages/`` and nothing else; the book and its history are under
``work/``, which it is never given.

The browser needs ``poetry run playwright install chromium`` once.

**The program's day is pinned** (:func:`program_day`) to an invented
Wednesday, and the weeks before it are replayed one Monday at a time. So the
history has a real mark and snapshot for each week, "last Monday's email" is
two days old, each week was priced on its own spot, and the same run gives
the same pages whenever it is made. Every "today" in the program comes from
``deltadewa/clock.py`` (#182), so that one module is all that is pinned.

Nothing here is a real position: strikes, quantities, premiums and prices are
made up.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from unittest import mock
from urllib.request import urlopen

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from deltadewa import clock
from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.analysis.roll_planner import find_next_roll
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.app.factory import create_app
from deltadewa.app.pages import design
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date, format_pct
from deltadewa.history_cli import take_mark
from deltadewa.marketdata import (
    Source,
    default_cache_dir,
    write_cache_manifest,
)
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
)
from deltadewa.reporting.weekly_report import _write_snapshot, build_and_render
from tests.chain_builders import DIVIDEND, SPOT, payload, priced_contract
from tests.feed_fixtures import (
    FRED_PCT,
    FedProvider,
    feed_ips,
    load_state,
    session_of,
    write_book,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Page

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.state import ProgramState

__all__ = [
    "STATES",
    "Built",
    "build",
    "dump",
    "main",
    "program_day",
    "published_yield_text",
    "serve",
]

STATES: Final = ("healthy", "down", "override", "rolled")

#: The day the book is read: an invented Wednesday.
READ_ON: Final = date(2027, 3, 10)
#: Monday of that week: the day of the email the reader holds.
LAST_MONDAY: Final = READ_ON - timedelta(days=READ_ON.weekday())
#: How many Mondays of history stand behind that one.
_WEEKS: Final = 6
#: With the feed down, the last session it delivered: far enough back that
#: Monday's email already says so.
_LAST_GOOD_DAY: Final = LAST_MONDAY - timedelta(days=10)

_NEAR_EXPIRY: Final = datetime.combine(
    READ_ON + timedelta(days=190),
    time(),
    tzinfo=UTC,
)
_FAR_EXPIRY: Final = datetime.combine(
    READ_ON + timedelta(days=540),
    time(),
    tzinfo=UTC,
)
_STRIKES: Final = (3500.0, 3750.0, 4000.0, 4250.0, 4500.0, 4750.0)
#: Each week's spot against ``SPOT``, oldest first, ending with last Monday
#: and then the day of reading.
_SPOT_PATH: Final = (0.965, 0.972, 0.990, 0.981, 1.004, 1.012, 0.994, 1.0)


@contextmanager
def program_day(day: date) -> Iterator[None]:
    """Make midday on *day*, in the program's zone, the program's "now".

    One instant, whatever zone is asked: a caller that wants the time in
    another zone gets the same moment converted, so two stamps taken from the
    pin never differ by a zone's offset.
    """
    instant = datetime.combine(
        day,
        time(12),
        tzinfo=clock.DEFAULT_PROGRAM_TIMEZONE,
    )

    class _Pinned(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return instant.astimezone(tz or UTC)

    with mock.patch.object(clock, "dt", _Pinned):
        yield


def _lot(
    position_id: str,
    strike: float,
    expiry: datetime,
    quantity: int,
    premium: float,
    tag: str | None = None,
) -> LegRecord:
    return LegRecord(
        position_id=position_id,
        option_type=OptionType.PUT,
        strike_price=strike,
        maturity_date=expiry,
        quantity=quantity,
        contract_size=100,
        exercise_style=ExerciseStyle.EUROPEAN,
        entry_spot=SPOT * 0.97,
        entry_premium=premium,
        structure_id=tag,
    )


def _record() -> BookRecord:
    """A put spread about 18 months out and an outright put nearer in."""
    return BookRecord(
        legs=(
            _lot("spread-long", 4500.0, _FAR_EXPIRY, 12, 180.0, "spread-a"),
            _lot("spread-short", 3750.0, _FAR_EXPIRY, -12, 70.0, "spread-a"),
            _lot("near-put", 4000.0, _NEAR_EXPIRY, 15, 45.0),
        ),
        underlying_quantity=1000.0,
        dividend_yield=DividendYield(
            DIVIDEND, confirmed_at=clock.program_now()
        ),
    )


def _provider(spot: float, *, last_day: date | None = None) -> FedProvider:
    """A feed priced at *spot*, as of today or as of *last_day*."""
    today = clock.program_trading_date()
    # The refresh reads the last close already made, never today's.
    day = (
        today - timedelta(days=1)
        if last_day is None
        else today - timedelta(days=(today.date() - last_day).days)
    )
    session = session_of(day)
    contracts = [
        priced_contract(
            "SPX",
            expiry.date(),
            OptionType.PUT,
            strike,
            spot=spot,
            valuation=session,
        )
        for expiry in (_NEAR_EXPIRY, _FAR_EXPIRY)
        for strike in _STRIKES
    ]
    chain = parse_marketdata_chain(
        payload(contracts, spot=spot, session=session),
    )
    stale: dict[str, Any] = (
        {}
        if last_day is None
        else {"feed_source": Source.STALE, "fetched_at": day}
    )
    return FedProvider(
        chains={"SPX": chain},
        rates={"DGS1": FRED_PCT},
        **stale,
    )


def _record_time_roll(state: ProgramState) -> None:
    """Roll the nearer put out to the far expiry, through the Roll form."""
    raw: dict[str, Any] = {
        "legs": [
            {
                "position_id": "near-put",
                "close_price": 40.0,
                "close_fees": 9.75,
                "strike": 4000.0,
                "maturity": _FAR_EXPIRY.date().isoformat(),
                "quantity": None,
                "price": 160.0,
                "fees": 9.75,
            },
        ],
        "reason": "ROUTINE",
        "date": None,
        "tag": "",
        "note": "",
    }
    _version, status, changed = design.confirm_trade(design.ROLL, raw, 0, state)
    if not changed:
        raise RuntimeError(f"the invented roll was refused: {status}")


@dataclass(frozen=True)
class Built:
    """One state of the invented book, ready to serve.

    Attributes:
        app: The Dash app over the book as read on :data:`READ_ON`.
        state: The loaded program state behind it.
        digest: Last Monday's email, as Markdown: the four zones.
        digest_html: The same email, as the HTML a phone opens.
        report: The full report that email links to, as Markdown.
        headline: The email's subject.

    """

    app: ProgramDashApp
    state: ProgramState
    digest: str
    digest_html: str
    report: str
    headline: str


def _mondays() -> list[date]:
    """Return the replayed Mondays, oldest first, ending with last Monday."""
    return [LAST_MONDAY - timedelta(weeks=w) for w in range(_WEEKS, -1, -1)]


def _feed_for(name: str, week: int, day: date) -> FedProvider:
    """The feed as it stood on *day*, the *week*-th Monday replayed."""
    if name == "down" and day > _LAST_GOOD_DAY:
        # One close, so one price, on every day the feed stays down.
        last = sum(monday <= _LAST_GOOD_DAY for monday in _mondays()) - 1
        return _provider(SPOT * _SPOT_PATH[last], last_day=_LAST_GOOD_DAY)
    return _provider(SPOT * _SPOT_PATH[week])


def build(root: Path, name: str) -> Built:
    """Build state *name* of the invented book under *root*.

    The caller serves the app inside ``program_day(READ_ON)``. ``*root*`` is
    emptied first, and ``DELTADEWA_CACHE_DIR`` must point inside it.

    Args:
        root: Where the book, its history and its snapshots are written.
        name: One of :data:`STATES`.

    Returns:
        The app and last Monday's email.

    Raises:
        ValueError: If *name* is not a state.

    """
    if name not in STATES:
        raise ValueError(f"unknown state {name!r}")
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    mondays = _mondays()
    # Written on the day of reading: /health's age and the pages then share
    # one clock.
    with program_day(READ_ON):
        write_cache_manifest(default_cache_dir(), {})

    with program_day(mondays[0]):
        write_book(root, _record())
        ips = feed_ips(root)

    digest = digest_html = report = headline = ""
    for week, monday in enumerate(mondays):
        with program_day(monday):
            state = load_state(root, ips, _feed_for(name, week, monday))
            if name == "override" and monday == LAST_MONDAY:
                state.set_input_override(
                    OverrideKind.SPOT,
                    round(SPOT * _SPOT_PATH[week] * 0.99),
                    confirm=True,
                    reason="the close is wrong",
                )
            assert state.ips_config is not None
            take_mark(
                state,
                written_by="cold-read",
                opening=week == 0,
                as_of=monday,
            )
            rendered = build_and_render(
                state=state,
                ips_config=state.ips_config,
                as_of=monday,
                period_label=f"week to {monday}",
                export_dir=root,
            )
            _write_snapshot(root, rendered.digest.snapshot)
            assert rendered.report_markdown is not None
            digest, headline = rendered.markdown, rendered.digest.headline
            report = rendered.report_markdown
            digest_html = rendered.html

    if name == "rolled":
        day = READ_ON - timedelta(days=1)
        with program_day(day):
            week = len(_SPOT_PATH) - 1
            _record_time_roll(
                load_state(root, ips, _feed_for(name, week, day)),
            )

    with program_day(READ_ON):
        market = _feed_for(name, len(_SPOT_PATH) - 1, READ_ON)
        state = load_state(root, ips, market)
        assert state.ips_config is not None
        app = create_app(
            state=state,
            market_data=market,
            ips_config=state.ips_config,
        )
    return Built(
        app=app,
        state=state,
        digest=digest,
        digest_html=digest_html,
        report=report,
        headline=headline,
    )


@contextmanager
def serve(app: ProgramDashApp) -> Iterator[str]:
    """Serve *app* on a free local port and yield its address."""
    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


#: Input boxes, radio buttons and tick boxes do not show in ``innerText``:
#: write beside each what is in it.
_MARK: Final = """() => {
  document.querySelectorAll('input').forEach(i => {
    if (i.type === 'hidden' || i.type === 'file') return;
    if (i.offsetParent === null) return;
    const m = document.createElement('span');
    m.className = 'dumpmark';
    if (i.type === 'radio' || i.type === 'checkbox') {
      m.textContent = i.checked ? '(x) ' : '( ) ';
    } else {
      m.textContent = '[box: ' + (i.value || i.placeholder || 'empty') + '] ';
    }
    i.parentNode.insertBefore(m, i);
  });
}"""
_UNMARK: Final = (
    "() => document.querySelectorAll('.dumpmark').forEach(e => e.remove())"
)
_REVIEW_FORM: Final = "#section-quarterly-review"
_SETTLE_MS: Final = 2500
_TIMEOUT_MS: Final = 60_000


def _text(page: Page) -> str:
    page.evaluate(_MARK)
    text = page.inner_text("body")
    page.evaluate(_UNMARK)
    return text


def _load(page: Page, url: str) -> None:
    page.goto(url, timeout=_TIMEOUT_MS)
    page.wait_for_selector(".page-footer", timeout=_TIMEOUT_MS)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(_SETTLE_MS)


def _open_all(page: Page) -> None:
    for summary in page.locator("details > summary").all():
        parent = summary.locator("xpath=..")
        if summary.is_visible() and parent.get_attribute("open") is None:
            summary.click()
    page.wait_for_timeout(_SETTLE_MS)


def _next_roll_day(state: ProgramState) -> date:
    """The next roll's date, read as the queue and the headline read it.

    Called inside ``program_day(READ_ON)``. With no dated roll, a month on.
    """
    ips = state.ips_config
    assert ips is not None
    found = find_next_roll(
        evaluate_roll_status(state.portfolio, ips),
        ips_triggers=ips.triggers,
    )
    if found is None or found.by is None:
        return READ_ON + timedelta(days=30)
    return found.by


#: What the invented operator types for every breach.
_REASON: Final = "an invented reason"
_REVISIT: Final = "something invented"
#: Starts the brief's line for each price override, which the form asks
#: Keep or Clear and which no page shows chosen (#667).
_OVERRIDE_HEAD: Final = "Override decision:"


def _review(page: Page, out: Path, act_by: date) -> None:
    """Fill the Quarterly review with made-up choices, then confirm it.

    *act_by* is the next roll's date, which is what a person would type for
    "at the next roll". What is typed is also written to
    ``operator-brief.txt`` in *out*, from the same values, so the reader is
    told what the operator decided and the two cannot differ: the decisions
    are the operator's own words, which no page holds.
    """
    form = page.locator(_REVIEW_FORM)
    overrides = []
    for clear in form.locator("input[type=radio][value=clear]").all():
        clear.check()
        sentence = clear.locator("xpath=ancestor::div[./p][1]/p").inner_text()
        choice = clear.evaluate("e => e.closest('label').textContent").strip()
        overrides.append(
            f"{_OVERRIDE_HEAD} {sentence.strip()} Chosen: {choice}.",
        )
    breaches = form.locator(".review-breach").all()
    brief = [
        (
            "What the operator decided at the quarterly review, breach by "
            "breach. These are the operator's own words, which no page shows."
        ),
        "",
    ]
    for number, breach in enumerate(breaches):
        choice = "Act" if number == 0 and len(breaches) > 1 else "Accept"
        title = breach.inner_text().strip().splitlines()[0]
        breach.get_by_text(choice, exact=True).click()
        boxes = breach.locator("input[type=text]")
        boxes.nth(0).fill(_REASON)
        boxes.nth(1).fill(_REVISIT)
        line = f"{title}: {choice}. Reason: {_REASON}. Revisit if: {_REVISIT}."
        if choice == "Act":
            boxes.nth(2).fill(act_by.isoformat())
            line += f" Act by: {format_date(act_by)}."
        brief.append(line)
    brief.extend(overrides or [f"{_OVERRIDE_HEAD} none was active."])
    (out / "operator-brief.txt").write_text(
        "\n".join(brief) + "\n",
        encoding="utf-8",
    )
    page.click("#review-check")
    page.wait_for_selector(
        "#review-confirm-row:not([hidden])",
        timeout=_TIMEOUT_MS,
    )
    page.wait_for_timeout(_SETTLE_MS)
    (out / "design-after-review.txt").write_text(_text(page), encoding="utf-8")
    page.click("#review-confirm")
    page.wait_for_selector("text=Review recorded.", timeout=_TIMEOUT_MS)
    page.wait_for_timeout(_SETTLE_MS)
    (out / "design-after-confirm.txt").write_text(_text(page), encoding="utf-8")


def dump(page: Page, url: str, out: Path, act_by: date) -> None:
    """Write both pages, ``/health`` and the review's two steps into *out*."""
    out.mkdir(parents=True, exist_ok=True)
    for name in ("monitor", "design"):
        _load(page, f"{url}/{name}")
        (out / f"{name}.txt").write_text(_text(page), encoding="utf-8")
        _open_all(page)
        (out / f"{name}-open.txt").write_text(_text(page), encoding="utf-8")
    with urlopen(f"{url}/health", timeout=60) as response:  # ruff: ignore[suspicious-url-open-usage]  # this process's own app
        (out / "health.txt").write_bytes(response.read())
    _load(page, f"{url}/design")
    _open_all(page)
    _review(page, out, act_by)


def published_yield_text() -> str:
    """What a partner would look up: the index's published yield.

    Equal to the one the book types, dated to the day of reading, and naming
    the page it came from, so a reader can call it current.
    """
    published = format_pct(DIVIDEND * 100, of="index", places=2)
    return (
        "Published dividend yield, S&P 500 (S&P Dow Jones Indices, index "
        f"page and factsheet), as of {format_date(READ_ON)}: {published} a "
        "year\n"
    )


def _page_errors(page: Page) -> list[str]:
    """Collect what the browser's console throws while *page* is read."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    return errors


def main(argv: list[str] | None = None) -> int:
    """Build the four states and dump each one."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path, help="an output directory")
    out = parser.parse_args(argv).out.resolve()
    # One line per request would bury the four lines this prints.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for name in STATES:
                root = out / "work" / name
                cache = {"DELTADEWA_CACHE_DIR": str(root / "cache")}
                with mock.patch.dict(os.environ, cache):
                    built = build(root, name)
                    pages = out / "pages" / name
                    pages.mkdir(parents=True, exist_ok=True)
                    # The subject is the email's own line, not the body's.
                    (pages / "digest.md").write_text(
                        f"Subject: {built.headline}\n\n{built.digest}",
                        encoding="utf-8",
                    )
                    (pages / "report.md").write_text(
                        built.report,
                        encoding="utf-8",
                    )
                    page = browser.new_page(
                        viewport={"width": 1280, "height": 900},
                    )
                    errors = _page_errors(page)
                    # What a partner would look up: the index's published
                    # yield, equal to the one the book types.
                    (pages / "published-yield.txt").write_text(
                        published_yield_text(),
                        encoding="utf-8",
                    )
                    with program_day(READ_ON), serve(built.app) as url:
                        dump(page, url, pages, _next_roll_day(built.state))
                    page.close()
                print(f"{name}: {built.headline} (page errors: {len(errors)})")
        finally:
            browser.close()
    print(f"pages written under {out / 'pages'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
