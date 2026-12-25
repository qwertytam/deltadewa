"""The shared header: one freshness line, then what must not hide (A3).

Also the cross-page nav (#323). The ledger is built from crafted
resolutions, as ``tests/test_analysis/test_provenance.py`` builds them.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from dash import dcc, html

from deltadewa.analysis.market_environment import DataQuality
from deltadewa.analysis.pricing_resolution import InputOrigin
from deltadewa.app.chrome import (
    NAV_ID,
    NavItem,
    build_chrome,
    build_no_policy_chrome,
    build_page_nav,
    nav_items,
)
from deltadewa.app.market_data import heading_answer
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    Override,
)
from tests.test_analysis.test_provenance import (
    _ledger,
    _lot,
    _resolution,
    _stamp,
    _value,
)

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.provenance import ProvenanceLedger

_NEW_YORK = ZoneInfo("America/New_York")
_A_WEEK_ON = datetime(2026, 11, 24, 12, tzinfo=_NEW_YORK)
#: A confirmed dividend and nothing else: a healthy program.
_HEALTHY = BookRecord(
    dividend_yield=DividendYield(0.013, _stamp(date(2026, 11, 2))),
)


def _chrome(ledger: ProvenanceLedger, **kwargs: object) -> Component:
    return build_chrome(ledger, _NEW_YORK, **kwargs)  # type: ignore[arg-type]


def _lines(chrome: Component) -> list[tuple[str, str]]:
    """Return each header line as (class, text)."""
    return [(child.className, str(child.children)) for child in chrome.children]


def _classes(chrome: Component) -> list[str]:
    return [cls for cls, _text in _lines(chrome)]


class TestATemplatePolicyIsSaid:
    """#459: a policy still carrying the template's markers is on the header."""

    def test_the_banner_names_the_marker_and_the_count(self) -> None:
        lines = _lines(_chrome(_ledger(_HEALTHY), example_value_lines=31))

        said = [text for cls, text in lines if cls.endswith("--example")]
        assert len(said) == 1
        assert "still carries EXAMPLE VALUE placeholders" in said[0]
        assert "31 lines" in said[0]

    def test_a_policy_with_no_markers_adds_nothing(self) -> None:
        with_none = _classes(_chrome(_ledger(_HEALTHY), example_value_lines=0))

        assert with_none == _classes(_chrome(_ledger(_HEALTHY)))
        assert not any(cls.endswith("--example") for cls in with_none)


class TestAHealthyProgramIsQuiet:
    def test_the_stamp_and_the_read_time_and_nothing_else(self) -> None:
        lines = _lines(_chrome(_ledger(_HEALTHY)))

        assert [cls for cls, _ in lines] == [
            "chrome-stamp",
            "chrome-priced",
            "chrome-priced",
        ]
        assert lines[0][1] == "Prices from the 16 Nov 2026 close."
        assert "does not update them" in lines[1][1]
        assert lines[2][1].startswith("Market readings from the ")

    def test_the_market_stamp_says_origin_and_age_not_a_quality_word(
        self,
    ) -> None:
        """B10: CACHED / LIVE is /health's word; the header gives the age."""
        lines = _lines(_chrome(_ledger(_HEALTHY)))

        stamp = lines[2][1]
        assert not any(word in stamp for word in ("CACHED", "LIVE", "STALE"))
        assert stamp.endswith(".")

    def test_a_newer_cached_close_is_said(self) -> None:
        lines = _lines(
            _chrome(_ledger(_HEALTHY), newer_session=date(2026, 11, 17)),
        )

        assert any(
            "A newer close (17 Nov 2026) is cached" in text for _, text in lines
        )


class TestTheOneBanner:
    def test_past_the_limit_it_is_the_stale_banner(self) -> None:
        chrome = _chrome(_ledger(_HEALTHY, now=_A_WEEK_ON))

        cls, text = _lines(chrome)[0]
        assert cls == "chrome-banner chrome-banner--stale"
        assert text.startswith("PRICING FEED DOWN: prices from")
        assert "The policy allows 3 sessions." in text
        assert "restart the app (docs/RUNBOOK.md §9)" in text

    def test_nothing_priced_is_the_unavailable_banner(self) -> None:
        chrome = _chrome(_ledger(_HEALTHY, _resolution(priced=False)))

        assert _lines(chrome)[0][0] == (
            "chrome-banner chrome-banner--unavailable"
        )
        # No read time for prices that do not exist.
        assert not any("Prices read at" in text for _, text in _lines(chrome))

    def test_no_policy_says_nothing_is_priced(self) -> None:
        assert "nothing is priced" in str(build_no_policy_chrome())


class TestWhatMustNotHide:
    def test_unpriced_lots_are_counted(self) -> None:
        record = BookRecord(
            legs=(_lot("a"), _lot("b")),
            dividend_yield=_HEALTHY.dividend_yield,
        )
        resolution = _resolution(
            {
                "a": _value(None, InputOrigin.UNMEASURED),
                "b": _value(None, InputOrigin.UNMEASURED),
            },
        )

        lines = _lines(_chrome(_ledger(record, resolution)))

        assert (
            "chrome-notice chrome-notice--unmeasured",
            (
                "2 lots are not priced: every total leaves them out. "
                "See Market data."
            ),
        ) in lines

    def test_every_override_has_its_own_line(self) -> None:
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
            dividend_yield=_HEALTHY.dividend_yield,
        )

        classes = _classes(_chrome(_ledger(record)))

        assert classes.count("chrome-notice chrome-notice--override") == 2

    def test_a_fault_is_said(self) -> None:
        chrome = _chrome(_ledger(_HEALTHY, _resolution(error="boom")))

        assert (
            "chrome-notice chrome-notice--fault",
            "Pricing fault: boom.",
        ) in _lines(chrome)

    def test_stale_market_readings_replace_their_quiet_stamp(self) -> None:
        lines = _lines(_chrome(_ledger(_HEALTHY, quality=DataQuality.STALE)))

        classes = [cls for cls, _ in lines]
        assert "chrome-notice chrome-notice--market" in classes
        assert not any("Market readings from the" in text for _, text in lines)
        assert classes[0] == "chrome-stamp"  # no feed banner

    def test_a_due_dividend_is_said(self) -> None:
        chrome = _chrome(_ledger(BookRecord()))

        assert (
            "chrome-notice chrome-notice--dividend",
            (
                "Dividend yield never confirmed: confirm it in the Quarterly "
                "review on /design."
            ),
        ) in _lines(chrome)


class TestNavItems:
    """``nav_items`` — the cross-page nav's children (#323)."""

    _ITEMS = (NavItem("/monitor", "Monitor"), NavItem("/design", "Design"))

    def test_every_item_renders_when_current_is_none(self) -> None:
        """The pre-router-resolution state: fully navigable, no marker."""
        children = nav_items(self._ITEMS, current=None)

        assert len(children) == 2
        assert all(isinstance(child, dcc.Link) for child in children)

    def test_current_page_renders_as_an_unlinked_span(self) -> None:
        children = nav_items(self._ITEMS, current="/design")

        by_label = {child.children: child for child in children}
        assert isinstance(by_label["Monitor"], dcc.Link)
        assert isinstance(by_label["Design"], html.Span)

    def test_current_page_is_never_rendered_as_a_link_to_itself(self) -> None:
        """The literal acceptance criterion, checked at the markup level."""
        children = nav_items(self._ITEMS, current="/monitor")

        current = next(c for c in children if c.children == "Monitor")
        assert not isinstance(current, dcc.Link)

    def test_unknown_pathname_marks_nothing_current(self) -> None:
        """A pathname matching no item degrades to "every item is a link"."""
        children = nav_items(self._ITEMS, current="/does-not-exist")

        assert all(isinstance(child, dcc.Link) for child in children)


class TestBuildPageNav:
    """``build_page_nav`` — the assembled nav bar."""

    def test_carries_the_shared_nav_id(self) -> None:
        nav = build_page_nav(
            (NavItem("/monitor", "Monitor"), NavItem("/design", "Design")),
            current="/monitor",
        )

        assert nav.id == NAV_ID

    def test_never_wrapped_in_a_notice_on_its_own(self) -> None:
        """Nav has no data dependency and cannot raise — see chrome.py's
        module docstring: it is never passed through safe_chrome, only
        the provenance-dependent banner is.
        """
        nav = build_page_nav(
            (NavItem("/monitor", "Monitor"), NavItem("/design", "Design")),
            current="/design",
        )

        assert "panel-notice" not in str(nav)


class TestTheLimitIsOnThePage:
    """#663: a reader can tell when the feed counts as down, from the pages."""

    def test_the_market_data_answer_says_when_prices_count_as_old(self) -> None:
        ledger = _ledger(_HEALTHY)

        assert ledger.feed_down_after_sessions is not None
        assert "Prices count as old after 3 sessions." in heading_answer(ledger)

    def test_the_alarm_says_the_limit_and_what_to_do_once(self) -> None:
        ledger = _ledger(_HEALTHY, now=_A_WEEK_ON)

        said = heading_answer(ledger)

        assert said.count("The policy allows 3 sessions.") == 1
        assert "Prices count as old" not in said
        assert said.count("restart the app") == 1


def test_a_reading_is_stamped_by_the_close_it_is_never_a_midnight() -> None:
    """#669: no reader meets "00:00" beside a price's "close"."""
    lines = _lines(_chrome(_ledger(_HEALTHY)))

    stamp = lines[2][1]
    assert "close" in stamp
    assert "00:00" not in stamp
