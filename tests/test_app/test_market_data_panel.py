"""The Market data view: what each lot is priced on, in words (A4).

Built from the real resolver over a synthetic chain, so a column cannot show
a figure the book is not priced on.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from dash import no_update

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.analysis.vocabulary import NO_LIMIT
from deltadewa.app.factory import create_app
from deltadewa.app.market_data import build_market_data
from deltadewa.app.pages.design.planning import market_data as panel
from deltadewa.clock import program_now, program_trading_date
from deltadewa.ips_config import IpsLiquidity
from deltadewa.marketdata.releases import chain_sessions_behind
from tests.chain_builders import SPOT, smile
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    FRED_PCT,
    STRIKES,
    FedProvider,
    book_record,
    fed_chain,
    feed_ips,
    instant_past_the_feed_limit,
    leg_expiry,
    load_state,
    make_provider,
    write_book,
)
from tests.layout_helpers import collect_text, find_by_class

if TYPE_CHECKING:
    from pathlib import Path

    from dash.development.base_component import Component

    from deltadewa.marketdata import MarketDataProvider
    from deltadewa.state import ProgramState

#: A strike the standard chain does not list, with no fill recorded.
_UNLISTED = 3750.0
_COLUMNS = (
    "Leg",
    "IV",
    "Where it came from",
    "Bid / ask (mid), a share",
    "Spread, of mid",
    "Open interest",
    "Volume",
    "Flags",
)


def _state(
    tmp_path: Path,
    provider: MarketDataProvider | None = None,
    strikes: tuple[float, ...] = STRIKES,
) -> ProgramState:
    write_book(tmp_path, book_record(strikes))
    return load_state(
        tmp_path,
        feed_ips(tmp_path),
        make_provider() if provider is None else provider,
    )


def _view(
    state: ProgramState,
    liquidity: IpsLiquidity | str | None = "policy",
) -> Component:
    ips = state.ips_config
    assert ips is not None
    if not isinstance(liquidity, str):
        ips = replace(ips, liquidity=liquidity)
    now = program_now(ips.program.timezone)
    ledger = build_provenance_ledger(
        assess_market_environment(make_provider(), ips.market_environment),
        state.record,
        ips.review,
        resolution=state.resolution,
        as_of=program_trading_date(ips.program.timezone).date(),
        now=now,
    )
    return build_market_data(
        state.record,
        state.resolution,
        ledger,
        ips,
        now=now,
    )


def _walk(node: object, kind: str) -> list[Any]:
    if isinstance(node, list | tuple):
        return [found for child in node for found in _walk(child, kind)]
    if node is None or isinstance(node, str | int | float):
        return []
    own = [node] if type(node).__name__ == kind else []
    return own + _walk(getattr(node, "children", None), kind)


def _rows(view: object) -> dict[str, dict[str, str]]:
    """Return each lot's row by its name, as column -> text."""
    table = _walk(view, "Table")[0]
    header = [collect_text(cell) for cell in _walk(table, "Th")]
    assert tuple(header) == _COLUMNS
    rows = {}
    for row in _walk(table, "Tbody")[0].children:
        cells = [collect_text(cell) for cell in row.children]
        rows[cells[0]] = dict(zip(header, cells, strict=True))
    return rows


def _lot(view: object, strike: float) -> dict[str, str]:
    (found,) = [
        row
        for name, row in _rows(view).items()
        if name.startswith(f"PUT {strike:,.0f} ")
    ]
    return found


def _book_row(view: object, name: str) -> list[str]:
    table = _walk(view, "Table")[-1]
    (found,) = [
        [collect_text(cell) for cell in row.children]
        for row in _walk(table, "Tbody")[0].children
        if collect_text(row.children[0]) == name
    ]
    return found


class TestTheLotColumns:
    def test_a_fetched_lot_shows_its_iv_source_and_quote(
        self,
        tmp_path: Path,
    ) -> None:
        row = _lot(_view(_state(tmp_path)), STRIKES[0])

        assert row["IV"] == f"{smile(STRIKES[0]):.2%}"
        assert row["Where it came from"].startswith("Fetched, ")
        assert "/" in row["Bid / ask (mid), a share"]
        assert row["Open interest"].startswith("1,000")
        assert "you hold 1.0%" in row["Open interest"]
        assert row["Volume"] == "10"
        assert row["Flags"] == "—"

    def test_an_unpriced_lot_says_why_in_words(self, tmp_path: Path) -> None:
        state = _state(tmp_path, strikes=(STRIKES[0], _UNLISTED))

        row = _lot(_view(state), _UNLISTED)

        assert row["IV"] == "—"
        assert row["Where it came from"] == "Not measured"
        assert "not listed on the chain" in row["Flags"]
        assert "no opening fill is recorded" in row["Flags"]
        assert "ABSENT" not in row["Flags"]

    def test_an_old_quote_says_its_age_and_never_a_raw_code(
        self,
        tmp_path: Path,
    ) -> None:
        old = FedProvider(
            chains={
                "SPX": fed_chain(
                    leg_expiry().date(),
                    STRIKES,
                    program_day=days_from_today(-14),
                ),
            },
            rates={"DGS1": FRED_PCT},
        )

        row = _lot(_view(_state(tmp_path, old)), STRIKES[0])

        assert row["Where it came from"].startswith("Last good, ")
        assert "sessions old)" in row["Where it came from"]
        # The count of sessions in fourteen calendar days depends on the day
        # of the week and the holidays in it, so it is counted, not typed.
        behind = chain_sessions_behind(
            days_from_today(-14).date(),
            now=program_now(),
        )
        # Every lot is on that close and the feed alarm is raised: the
        # reader is told the whole feed is old, not that one lot is.
        assert row["Flags"] == (
            f"the whole feed is {behind} sessions old (PRICING FEED DOWN)"
        )


class TestAProcessNotRestarted:
    """The prices are read once; their age is said when the page is built."""

    def test_the_colour_ages_with_the_words(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path)
        later = instant_past_the_feed_limit()
        monkeypatch.setattr(
            "tests.test_app.test_market_data_panel.program_now",
            lambda *_args: later,
        )

        view = _view(state)

        origins = [
            cell
            for cell in _walk(view, "Td")
            if "origin--" in str(getattr(cell, "className", ""))
        ]
        assert origins
        assert not [
            cell for cell in origins if "origin--fetched" in cell.className
        ]
        assert all("sessions old)" in collect_text(cell) for cell in origins)
        # No string fixed at start says an age of its own beside these.
        assert "sessions behind" not in collect_text(view)
        assert "session behind" not in collect_text(view)

    def test_current_prices_read_fetched(self, tmp_path: Path) -> None:
        view = _view(_state(tmp_path))

        classes = {
            str(getattr(cell, "className", "")) for cell in _walk(view, "Td")
        }
        assert "origin origin--fetched" in classes
        assert "origin origin--last-good" not in classes


class TestTheLiquidityGrades:
    @pytest.mark.parametrize(
        ("policy", "spread", "open_interest"),
        [
            (IpsLiquidity(10.0, 500), "(OK)", "(OK)"),
            (IpsLiquidity(1.0, 5_000), "(Over limit)", "(Thin)"),
        ],
    )
    def test_graded_against_the_policy(
        self,
        tmp_path: Path,
        policy: IpsLiquidity,
        spread: str,
        open_interest: str,
    ) -> None:
        row = _lot(_view(_state(tmp_path), policy), STRIKES[0])

        assert row["Spread, of mid"].endswith(spread)
        assert open_interest in row["Open interest"]

    def test_with_no_policy_it_says_no_limit_is_set(
        self,
        tmp_path: Path,
    ) -> None:
        row = _lot(_view(_state(tmp_path), None), STRIKES[0])

        assert row["Spread, of mid"].endswith(f"({NO_LIMIT})")
        assert f"({NO_LIMIT})" in row["Open interest"]

    def test_what_the_feed_cannot_see_is_said(self, tmp_path: Path) -> None:
        text = collect_text(_view(_state(tmp_path)))

        assert "Depth behind the quote" in text
        assert "not measured by this feed" in text


class TestAnActiveOverride:
    def test_its_row_says_its_age_and_the_feeds_figure_once(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        pinned = state.record.legs[1].position_id
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )
        state.set_input_override(
            OverrideKind.VOLATILITY,
            0.40,
            position_id=pinned,
            confirm=True,
            reason="the close is wrong",
        )

        view = _view(state)

        spot = _book_row(view, "Spot")
        assert spot[1] == "4,900.00"
        assert spot[2] == (
            f"Override, set 0 days ago; the feed says {SPOT:,.2f}; "
            "reason given: the close is wrong"
        )
        lot = _lot(view, STRIKES[1])
        assert lot["IV"] == "40.00%"
        assert lot["Where it came from"] == (
            f"Override, set 0 days ago; the feed says {smile(STRIKES[1]):.2%}; "
            "reason given: the close is wrong"
        )
        # Said in the row, so not repeated below the tables.
        assert find_by_class(view, "market-data-override") is None

    def test_one_no_row_can_show_is_still_listed(self, tmp_path: Path) -> None:
        """An unpriced book cannot hide a pin."""
        state = _state(tmp_path, FedProvider(chains={}, rates={}))
        state.set_input_override(
            OverrideKind.VOLATILITY,
            0.40,
            position_id=state.record.legs[0].position_id,
            confirm=True,
            reason="the close is wrong",
        )

        view = _view(state)

        line = find_by_class(view, "market-data-override")
        assert line is not None
        assert "40.00%" in collect_text(line)


class TestTheReloadHint:
    """The page's layout differs between a priced and an unpriced book."""

    _SET: ClassVar = {
        "target": "spot",
        "action": "set",
        "value": "4900",
        "reason": "the close is wrong",
    }
    _CLEAR: ClassVar = {"target": "spot", "action": "clear", "value": None}

    @staticmethod
    def _confirm(state: ProgramState, raw: dict[str, Any]) -> tuple:
        version, status, recorded, reload_to = panel.confirm_override(
            raw,
            7,
            state,
        )
        assert recorded
        return version, collect_text(status), reload_to

    def test_each_way_across_reloads_and_redraws_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        """A rate but no chain: your spot is all that can price the book."""
        state = _state(tmp_path, FedProvider(chains={}, rates={"DGS1": 4.5}))
        assert not state.priced

        version, said, reload_to = self._confirm(state, self._SET)
        assert (version, reload_to) == (no_update, "/design")
        assert "priced now: reloading" in said

        version, said, reload_to = self._confirm(state, self._CLEAR)
        assert (version, reload_to) == (no_update, "/design")
        assert "no longer priced: reloading" in said

    def test_the_review_does_not_claim_a_chain_it_has_not_got(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, FedProvider(chains={}, rates={"DGS1": 4.5}))

        _, _, review, _ = panel.review_override(self._SET, state)

        text = collect_text(review)
        assert "There is no chain" in text
        assert "own index level" not in text

    def test_with_a_chain_the_review_says_which_ivs_hold(
        self,
        tmp_path: Path,
    ) -> None:
        _, _, review, _ = panel.review_override(self._SET, _state(tmp_path))

        assert "the IVs read from the chain" in collect_text(review)

    def test_staying_priced_redraws_in_place(self, tmp_path: Path) -> None:
        state = _state(tmp_path)

        version, said, reload_to = self._confirm(state, self._SET)

        assert (version, reload_to) == (8, no_update)
        assert "reload" not in said

    def test_staying_unpriced_does_not_say_no_longer(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path, FedProvider(chains={}, rates={}))

        version, said, reload_to = self._confirm(state, self._SET)

        assert (version, reload_to) == (8, no_update)
        assert "reload" not in said


class TestTheOverrideDisclosure:
    def test_it_is_closed_and_named_as_an_emergency(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state(tmp_path)
        app = create_app(
            state=state,
            market_data=make_provider(),
            ips_config=state.ips_config,
        )
        assert state.ips_config is not None

        layout = panel.layout(app=app, ips_config=state.ips_config)

        details = find_by_class(layout, "market-data-override-controls")
        assert details is not None
        assert type(details).__name__ == "Details"
        assert not getattr(details, "open", False)
        assert collect_text(details.children[0]) == panel.OVERRIDE_SUMMARY
        assert panel.OVERRIDE_SUMMARY.startswith("Emergency override")
