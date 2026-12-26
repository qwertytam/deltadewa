"""The referee (9c.4): the digest, ``/monitor`` and ``/design`` show one queue.

One invented book is asked of the three surfaces that say "do this", each
loading the saved files for itself as the app and the digest job do. They must
render the same item keys in the same order, with the same weeks, and the
digest's subject must be the queue's headline word for word.

The queue is built by one function (``reporting/queue_inputs.py``) that all
three call, so this is a referee and not a re-derivation: it fails if any
surface starts building its own, or reading the history differently.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.analysis.queue_items import ActionQueue, Level
from deltadewa.app import queue_block
from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from deltadewa.clock import program_trading_date
from deltadewa.marketdata import (
    Source,
    default_cache_dir,
    write_cache_manifest,
)
from deltadewa.reporting.queue_render import queue_line
from deltadewa.reporting.weekly_report import (
    build_and_render,
    build_unpriced_notice,
)
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    FRED_PCT,
    STRIKES,
    FedProvider,
    fed_chain,
    feed_ips,
    leg_expiry,
    load_state,
    make_provider,
    write_book,
)
from tests.history_builders import leg, mark
from tests.layout_helpers import collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from dash.development.base_component import Component

    from deltadewa.marketdata import MarketDataProvider


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _walk(node: object) -> Any:
    """Yield every component under *node*, in document order."""
    if node is None or isinstance(node, str | int | float):
        return
    if isinstance(node, list | tuple):
        for child in node:
            yield from _walk(child)
        return
    yield node
    yield from _walk(getattr(node, "children", None))


def _page_keys(page: Component) -> list[str]:
    """Return the queue item keys a page rendered, in order."""
    return [
        node.to_plotly_json()["props"]["data-key"]
        for node in _walk(page)
        if "data-key"
        in getattr(node, "to_plotly_json", dict)().get("props", {})
    ]


def _page_headline(page: Component) -> str:
    (node,) = [
        n
        for n in _walk(page)
        if getattr(n, "className", None) == "queue-headline"
    ]
    return str(node.children)


class _Seen:
    """One book, three surfaces."""

    def __init__(
        self,
        tmp_path: Path,
        provider: MarketDataProvider,
        *,
        today: date | None = None,
        as_of: date | None = None,
    ) -> None:
        write_cache_manifest(default_cache_dir(), {})
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        ips = state.ips_config
        assert ips is not None
        app = create_app(state=state, market_data=provider, ips_config=ips)
        self.monitor = monitor.render(app)
        self.design = design.render(app)

        digest_state = load_state(tmp_path, feed_ips(tmp_path), provider)
        day = as_of or program_trading_date(ips.program.timezone).date()
        self.queue: ActionQueue | None = None
        self.notice_headline: str | None = None
        if digest_state.priced:
            rendered = build_and_render(
                state=digest_state,
                ips_config=ips,
                as_of=day,
                period_label="referee",
                export_dir=tmp_path,
            )
            assert isinstance(rendered.digest.queue, ActionQueue)
            self.numbers = rendered.digest.numbers
            self.queue = rendered.digest.queue
            self.subject = rendered.digest.headline
            self.digest = rendered.markdown
            assert rendered.report_markdown is not None
            self.report = rendered.report_markdown
            self.snapshot = rendered.digest.snapshot
        else:
            notice = build_unpriced_notice(
                state=digest_state,
                ips_config=ips,
                as_of=day,
                export_dir=tmp_path,
            )
            self.subject = notice.headline
            self.digest = notice.markdown
            self.report = notice.markdown
            self.snapshot = None


class TestOneBookThreeSurfaces:
    @pytest.fixture
    def seen(self, tmp_path: Path) -> _Seen:
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )
        return _Seen(tmp_path, make_provider())

    def test_the_queue_is_not_empty(self, seen: _Seen) -> None:
        """A referee that compared two empty lists would prove nothing."""
        assert seen.queue is not None
        assert seen.queue.items
        assert any(k.startswith("override:") for k in _page_keys(seen.monitor))

    def test_both_pages_render_the_digests_keys_in_its_order(
        self,
        seen: _Seen,
    ) -> None:
        assert seen.queue is not None
        expected = [item.key for item in seen.queue.items]

        assert _page_keys(seen.monitor) == expected
        assert _page_keys(seen.design) == expected

    def test_the_subject_names_the_top_item_and_pages_count_them(
        self,
        seen: _Seen,
    ) -> None:
        """#593: one line for an inbox, a counted answer for a page."""
        assert seen.queue is not None

        assert seen.subject == seen.queue.headline()
        assert _page_headline(seen.monitor) == seen.queue.summary()
        assert _page_headline(seen.design) == seen.queue.summary()

    def test_every_surface_lays_out_the_same_readings_and_choices(
        self,
        seen: _Seen,
    ) -> None:
        assert seen.queue is not None
        said = [
            text
            for item in seen.queue.items
            for text in (
                *(r.metric for r in item.readings),
                *(r.now for r in item.readings),
                *(c.label for c in item.choices),
                *(c.detail for c in item.choices),
                item.default,
            )
            if text
        ]
        assert said, "a referee over no breach would prove nothing"

        for page in (seen.monitor, seen.design):
            shown = " ".join(
                child
                for node in _walk(page)
                for child in (
                    node.children
                    if isinstance(getattr(node, "children", None), list)
                    else [getattr(node, "children", None)]
                )
                if isinstance(child, str)
            )
            for text in said:
                assert text in shown, text
        for text in said:
            assert text in seen.report, text

    def test_the_digest_body_names_every_item(self, seen: _Seen) -> None:
        assert seen.queue is not None

        for item in seen.queue.items:
            # The full card, whole, is in the report; the digest has its line.
            assert item.what in seen.report
            if item.level is not Level.NOTHING:
                assert queue_line(item)[0] in seen.digest

    def test_a_do_this_item_never_sits_under_a_quiet_subject(
        self,
        seen: _Seen,
    ) -> None:
        assert seen.queue is not None
        if seen.queue.top(Level.DO):
            assert seen.subject.startswith(("DO THIS", "PRICING FEED DOWN"))
            assert "Yes: " in _page_headline(seen.monitor)
        assert "NO ACTION" not in seen.subject


def _page_numbers(page: Component) -> dict[str, str]:
    """Return the five headline values a page rendered, by key."""
    found: dict[str, str] = {}
    for node in _walk(page):
        props = getattr(node, "to_plotly_json", dict)().get("props", {})
        if "data-number" in props:
            _label, value, _note = node.children
            found[props["data-number"]] = value.children
    return found


class TestTheFiguresAgree:
    """12b.1: /monitor's figures and cards are the digest's, read once each."""

    def test_the_cost_block_prints_the_digests_figures(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        seen = _Seen(tmp_path, make_provider())

        digest = {number.key: number.value for number in seen.numbers}

        assert len(digest) == 5
        assert "not measured" not in digest["hedge-gain"]
        page_numbers = _page_numbers(seen.monitor)
        assert set(page_numbers) == {"annual-carry", "realized-cost"}
        for key, value in page_numbers.items():
            assert value == digest[key]
        # The crash zone says the direction the digest's gain does.
        assert (
            "gains" if digest["hedge-gain"].startswith("+") else "loses"
        ) in (collect_text(seen.monitor))
        for number in seen.numbers:
            assert f"| {number.label} | {number.value} |" in seen.report

    def test_each_card_is_its_row_is_the_digests_line(
        self,
        tmp_path: Path,
    ) -> None:
        """One grade per metric: card = compliance row = digest §6 line."""
        write_book(tmp_path)
        seen = _Seen(tmp_path, make_provider())

        cards = {
            getattr(node, "to_plotly_json", dict)()
            .get("props", {})
            .get("data-reading"): collect_text(node)
            for node in _walk(seen.monitor)
            if "data-reading"
            in getattr(node, "to_plotly_json", dict)().get("props", {})
        }
        rows = re.findall(
            r"\| [^|]+ \| [^|]+ \| [^|]+ \| [✓✗] (PASS|FAIL) \|", seen.report
        )

        assert len(rows) == 4
        said = [
            "PASS" if "PASS" in cards[key] else "FAIL"
            for key in ("carry", "convexity", "vega", "net-loss")
        ]
        assert said == rows
        # And the digest's own line for each, in zone 2, says the same word.
        glance = seen.digest.split("## Where does the program stand?")[1]
        lines = re.findall(
            r"^- (PASS|FAIL)[^·]* · (?:Carry|Convexity|Vega sufficiency|"
            r"Net loss) ",
            glance,
            re.M,
        )
        assert lines == rows


def _page_details(page: Component) -> dict[str, list[str]]:
    """Return the sentences a page printed under a headline number."""
    found: dict[str, list[str]] = {}
    for node in _walk(page):
        props = getattr(node, "to_plotly_json", dict)().get("props", {})
        if "data-detail" in props:
            _label, *lines = node.children
            found[props["data-detail"]] = [line.children for line in lines]
    return found


class TestTheRealizedCostAgrees:
    """9d.4: one figure on /monitor, in the digest's section 1 and section 4."""

    def test_every_surface_prints_the_one_reading(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        store = load_state(
            tmp_path,
            feed_ips(tmp_path),
            make_provider(),
        ).history
        assert store is not None
        store.append_mark(
            mark(
                date(2026, 11, 7),
                (leg("a", 10, 10.0, origin="FILL"),),
                is_opening=True,
            ),
        )
        store.append_mark(
            mark(date(2026, 11, 14), (leg("a", 10, 8.0, origin="FETCHED"),)),
        )

        seen = _Seen(tmp_path, make_provider())
        number = next(n for n in seen.numbers if n.key == "realized-cost")

        assert number.value == "$2,000"
        assert _page_numbers(seen.monitor)["realized-cost"] == number.value
        assert _page_details(seen.monitor)["realized-cost"] == list(
            number.detail,
        )
        assert number.detail
        assert f"| {number.label} | {number.value} |" in seen.report
        assert f"Realized carry since 7 Nov 2026, gross | {number.value}" in (
            seen.report
        )
        for line in number.detail:
            assert line in seen.report


class TestAFeedDown:
    def test_every_surface_leads_with_the_one_alarm(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        seen = _Seen(tmp_path, FedProvider(chains={}, rates={}))

        assert seen.queue is None
        assert seen.subject.startswith("PRICING FEED DOWN")
        assert _page_keys(seen.monitor) == _page_keys(seen.design)
        assert _page_keys(seen.monitor)[0] == "feed:down"
        answer = _page_headline(seen.monitor)
        assert answer.startswith("PRICING FEED DOWN")
        assert _page_headline(seen.design) == answer
        assert seen.subject in seen.digest


class TestWeeksAgreeBetweenDigests:
    """A page read mid-week says what the Monday digest said."""

    def test_a_page_two_days_later_counts_the_same_week(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_book(tmp_path)
        monday = program_trading_date(None).date()
        provider = make_provider()
        first = _Seen(tmp_path, provider, as_of=monday - timedelta(days=7))
        assert first.queue is not None
        # Last week's digest wrote its snapshot...
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        (weekly / f"snapshot-{first.snapshot.as_of}.json").write_text(
            json.dumps(first.snapshot.to_json_dict()),
            encoding="utf-8",
        )
        # ... and this week's digest runs on Monday.
        digest_week = _Seen(tmp_path, provider, as_of=monday)
        assert digest_week.queue is not None
        (weekly / f"snapshot-{digest_week.snapshot.as_of}.json").write_text(
            json.dumps(digest_week.snapshot.to_json_dict()),
            encoding="utf-8",
        )

        # Wednesday: the page's own clock is two days on.
        wednesday = monday + timedelta(days=2)
        real = queue_block.program_trading_date
        monkeypatch.setattr(
            queue_block,
            "program_trading_date",
            lambda tz=None: real(tz).replace(
                year=wednesday.year,
                month=wednesday.month,
                day=wednesday.day,
            ),
        )
        page = _Seen(tmp_path, provider, as_of=wednesday)

        assert page.queue is not None
        # The breach has stood two snapshots, so the count is not vacuous.
        assert digest_week.queue.items[0].weeks == 2
        assert [(i.key, i.weeks) for i in page.queue.items] == [
            (i.key, i.weeks) for i in digest_week.queue.items
        ]
        assert _page_keys(page.monitor) == [
            i.key for i in digest_week.queue.items
        ]


class TestOldPricesAreSaidBesideTheFiveNumbers:
    """The figures are read on the same prices as the strip they sit under."""

    def test_both_surfaces_mark_them(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        # The only chain there is was taken two weeks ago.
        old = FedProvider(
            chains={
                "SPX": fed_chain(
                    leg_expiry().date(),
                    STRIKES,
                    program_day=days_from_today(-14),
                ),
            },
            rates={"DGS1": FRED_PCT},
            feed_source=Source.STALE,
        )
        seen = _Seen(tmp_path, old)

        page = collect_text(seen.monitor)

        assert seen.subject.startswith("PRICING FEED DOWN")
        assert "(valued on prices" in page  # the positions answer
        assert "These figures are read on prices" in seen.digest
        assert "(read on prices" in page  # the crash answer
        assert "a quiet week" not in seen.digest
