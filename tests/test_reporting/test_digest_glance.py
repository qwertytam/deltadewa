"""The digest's second zone: the cards, and last week beside them (12b.2)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.market_environment import (
    HedgeCostVerdict,
    VixBand,
    assess_market_environment,
)
from deltadewa.clock import program_now, program_trading_date
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.reporting.digest_glance import (
    Glance,
    build_glance,
    glance_html,
    glance_markdown,
    glance_unavailable_html,
    glance_unavailable_markdown,
)
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.readings import Reading, tier_one, tier_two
from tests.feed_fixtures import (
    feed_ips,
    load_state,
    make_provider,
    write_book,
)
from tests.test_reporting.test_weekly_report import _prior_snapshot

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    write_cache_manifest(default_cache_dir(), {})


def _readings(tmp_path: Path) -> PageReadings:
    write_book(tmp_path)
    provider = make_provider()
    state = load_state(tmp_path, feed_ips(tmp_path), provider)
    ips = state.ips_config
    assert ips is not None
    return PageReadings(
        state,
        ips,
        market_env=lambda: assess_market_environment(
            provider,
            ips.market_environment,
        ),
        as_of=program_trading_date(ips.program.timezone).date(),
        now=program_now(ips.program.timezone),
    )


def _card(**kwargs: object) -> Reading:
    fields: dict[str, object] = {
        "key": "carry",
        "name": "Carry",
        "term": "t",
        "shown": "3.8%",
        "value": 3.8,
        "verdict": ComplianceStanding.FAIL,
        "band": "\u2264 1.00% of notional a year",
        "metric": "Annual carry cost",
        "edge": 1.0,
    }
    return Reading(**{**fields, **kwargs})  # type: ignore[arg-type]


def _glance(
    cards: tuple[Reading, ...],
    market: tuple[Reading, ...] = (),
    *,
    priors: dict[str, str] | None = None,
    first_run: bool = False,
) -> Glance:
    return Glance(
        cards=cards,
        market=market,
        priors=priors or {},
        first_run=first_run,
        answer="0 of 1 inside their bands. Outside: carry.",
    )


class TestTheCardsAreMonitorsCards:
    """One function per reading: the digest holds the very same readings."""

    def test_the_zone_reads_the_one_pair_of_functions(
        self,
        tmp_path: Path,
    ) -> None:
        readings = _readings(tmp_path)

        glance = build_glance(readings, None)

        assert glance.cards == tier_one(
            readings.sections(),
            readings.scenario().efficiency,
        )
        assert glance.market == tier_two(
            readings.environment(),
            readings.ips_config.market_environment,
            readings.decision(),
        )

    def test_the_zone_builds_nothing_a_second_time(
        self,
        tmp_path: Path,
    ) -> None:
        readings = _readings(tmp_path)
        before = readings.sections()

        build_glance(readings, None)

        assert readings.sections() is before


class TestLastWeeksValue:
    """The prior value is the snapshot's, and only where it is comparable."""

    def _glance(self, tmp_path: Path, **prior: object) -> Glance:
        readings = _readings(tmp_path)
        window = readings.environment().skew_lookback_days
        snapshot = replace(
            _prior_snapshot(),
            skew_lookback_days=window,
            **prior,  # type: ignore[arg-type]
        )
        return build_glance(readings, snapshot)

    def test_carry_and_convexity_are_values(self, tmp_path: Path) -> None:
        glance = self._glance(
            tmp_path,
            carry_pct_of_notional=3.6,
            convexity_pct=22.0,
        )

        assert glance.priors["carry"] == "3.6%"
        assert glance.priors["convexity"] == "22%"

    def test_the_regime_and_the_two_verdicts_are_words(
        self,
        tmp_path: Path,
    ) -> None:
        glance = self._glance(
            tmp_path,
            regime_label="BELOW",
            hedge_cost_verdict="CHEAP",
            decision_verdict="ADD",
        )

        assert glance.priors["vix"] == "below the band"
        assert glance.priors["cost"] == "CHEAP"
        assert glance.priors["timing"] == "ADD"

    def test_a_skew_ranked_over_another_window_is_not_compared(
        self,
        tmp_path: Path,
    ) -> None:
        readings = _readings(tmp_path)
        window = readings.environment().skew_lookback_days
        assert window is not None
        snapshot = replace(
            _prior_snapshot(),
            skew_percentile=0.40,
            skew_lookback_days=window + 1,
        )

        glance = build_glance(readings, snapshot)

        assert "skew" not in glance.priors

    def test_readings_the_snapshot_never_held_have_no_prior(
        self,
        tmp_path: Path,
    ) -> None:
        glance = self._glance(tmp_path)

        for key in ("vega", "efficiency", "net-loss", "term"):
            assert key not in glance.priors
        said = [r.key for r in glance.without_prior()]
        assert {"vega", "efficiency", "net-loss", "term"} <= set(said)

    def test_a_first_run_has_none_at_all(self, tmp_path: Path) -> None:
        glance = build_glance(_readings(tmp_path), None)

        assert glance.first_run
        assert glance.priors == {}


class TestTheLines:
    """A line is its verdict, the reading, and then what is left to say."""

    def test_the_verdict_comes_first_then_the_band(self) -> None:
        lines = glance_markdown(_glance((_card(),)), accepted={})

        (line,) = [x for x in lines if x.startswith("- ")]
        assert line == (
            "- FAIL \u00b7 Carry 3.8% \u00b7 band "
            "\u2264 1.00% of notional a year"
        )

    def test_last_week_is_said_beside_the_value(self) -> None:
        glance = _glance((_card(),), priors={"carry": "3.6%"})

        (line,) = [
            x
            for x in glance_markdown(glance, accepted={})
            if x.startswith("- ")
        ]

        assert "Carry 3.8%, was 3.6%" in line

    def test_an_accepted_breach_is_said_beside_its_fail(self) -> None:
        lines = glance_markdown(
            _glance((_card(),)),
            accepted={"Annual carry cost": date(2026, 8, 5)},
        )

        assert "- FAIL accepted 5 Aug 2026 \u00b7 Carry 3.8%" in "\n".join(
            lines,
        )

    def test_a_reading_not_measured_says_why_and_has_no_verdict(self) -> None:
        unread = _card(
            shown="not measured",
            value=None,
            verdict=None,
            why="1 lot is not priced",
        )

        lines = glance_markdown(_glance((unread,)), accepted={})

        assert "- Not measured \u00b7 Carry \u00b7 1 lot is not priced" in lines

    def test_a_market_reading_has_no_band(self) -> None:
        vix = Reading(
            "vix",
            "VIX regime",
            "t",
            "16.0",
            16.0,
            VixBand.INSIDE,
            "15\u201320",
        )
        cost = Reading(
            "cost",
            "Price of protection now",
            "t",
            "",
            None,
            HedgeCostVerdict.FAIR,
            "",
        )
        timing = Reading(
            "timing",
            "Market timing",
            "t",
            "",
            None,
            DecisionVerdict.MAINTAIN,
            "",
        )

        lines = glance_markdown(
            _glance((_card(),), (vix, cost, timing), priors={"cost": "CHEAP"}),
            accepted={},
        )

        assert "- inside the band \u00b7 VIX regime 16.0" in lines
        assert "- FAIR \u00b7 Price of protection now, was CHEAP" in lines
        assert "- MAINTAIN \u00b7 Market timing" in lines
        assert not any("15\u201320" in line for line in lines)

    def test_the_efficiency_keeps_its_own_verdict_word(self) -> None:
        efficiency = _card(
            key="efficiency",
            name="Efficiency",
            shown="6.01\u00d7",
            verdict=EfficiencyVerdict.ATTRACTIVE,
            band="3\u20136\u00d7; above it",
            metric=None,
        )

        lines = glance_markdown(_glance((efficiency,)), accepted={})

        assert (
            "- ATTRACTIVE \u00b7 Efficiency 6.01\u00d7 \u00b7 band "
            "3\u20136\u00d7; above it"
        ) in lines


class TestWhatIsSaidOnceAboutLastWeek:
    """Rule 3: "no prior reading" is one footnote, not one phrase a line."""

    def test_one_footnote_names_every_reading_without_one(self) -> None:
        cards = (_card(), _card(key="vega", name="Vega sufficiency"))
        lines = glance_markdown(
            _glance(cards, priors={"carry": "3.6%"}),
            accepted={},
        )

        notes = [line for line in lines if line.startswith("No prior")]
        assert notes == ["No prior reading: vega sufficiency."]
        assert "no prior reading" not in " ".join(
            line for line in lines if line.startswith("- ")
        )

    def test_a_first_run_says_it_once(self) -> None:
        lines = glance_markdown(
            _glance((_card(),), first_run=True),
            accepted={},
        )

        assert (
            lines.count(
                "No prior reading yet: this is the first snapshot.",
            )
            == 1
        )

    def test_nothing_is_said_when_every_reading_has_a_prior(self) -> None:
        lines = glance_markdown(
            _glance((_card(),), priors={"carry": "3.6%"}),
            accepted={},
        )

        assert not any(line.startswith("No prior") for line in lines)


class TestHtml:
    """The same lines, escaped."""

    def test_it_says_what_the_markdown_says(self) -> None:
        glance = _glance((_card(),), priors={"carry": "3.6%"})

        html = glance_html(glance, accepted={})

        assert "<li>FAIL \u00b7 Carry 3.8%, was 3.6% \u00b7 band" in html
        assert "<h2>Where does the program stand?</h2>" in html

    def test_a_name_is_escaped(self) -> None:
        html = glance_html(
            _glance((_card(name="<b>Carry</b>"),)),
            accepted={},
        )

        assert "<b>Carry</b>" not in html
        assert "&lt;b&gt;Carry&lt;/b&gt;" in html

    def test_old_prices_are_said_once_over_the_figures(self) -> None:
        note = "These figures are read on prices 4 sessions old."

        md = glance_markdown(_glance((_card(),)), accepted={}, stale_note=note)
        html = glance_html(_glance((_card(),)), accepted={}, stale_note=note)

        assert f"> \u26a0 {note}" in md
        assert note in html


class TestUnavailable:
    def test_the_zone_says_it_could_not_be_built(self) -> None:
        md = glance_unavailable_markdown("KeyError")
        html = glance_unavailable_html("KeyError")

        assert md[0] == "## Where does the program stand?"
        assert "could not be built (KeyError)" in md[2]
        assert "could not be built (KeyError)" in html
