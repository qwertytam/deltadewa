"""The five cards read the rows, and the market line reads one environment.

12b.1: ``/monitor``'s cards, the IPS compliance rows and the digest read one
function per reading. A card's verdict is its row's by construction; these
tests pin it on books that read inside, outside and not measured, so a card
cannot say what its row does not.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.market_environment import (
    DataQuality,
    RegimeLabel,
    VixBand,
    assess_market_environment,
)
from deltadewa.analysis.monitor_scenario import build_scenario, ips_anchor_dials
from deltadewa.analysis.vocabulary import say
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.reporting.readings import (
    Reading,
    standing_answer,
    tier_one,
    tier_two,
)

from ..test_analysis.test_convexity_agreement import _ips
from ..test_analysis.test_ladder import _held_book

if TYPE_CHECKING:
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

_CARDS = ("carry", "convexity", "vega", "efficiency", "net-loss")


def _inside_ips(**bands: float) -> IpsConfig:
    """The held book's policy with every band set to hold it."""
    ips = _ips(**bands)
    return replace(
        ips,
        vega=replace(ips.vega, sufficiency_min_pct=0.5),
        convexity=replace(ips.convexity, efficiency_max_ratio=20.0),
    )


def _efficiency(book: OptionPortfolio, ips: IpsConfig):
    dials = ips_anchor_dials(book, ips)
    return build_scenario(
        book,
        ips,
        spot_pct=dials.spot_pct,
        vol_points=dials.vol_points,
        quantity=dials.quantity,
    ).efficiency


def _cards(
    book: OptionPortfolio,
    ips: IpsConfig,
) -> tuple[Reading, ...]:
    return tier_one(
        compliance_sections_at_ips_anchor(book, ips),
        _efficiency(book, ips),
    )


class TestTheFiveCards:
    """Five cards, in the order the page shows them."""

    def test_they_are_carry_convexity_vega_efficiency_and_net_loss(
        self,
    ) -> None:
        cards = _cards(_held_book(), _ips())

        assert tuple(c.key for c in cards) == _CARDS

    def test_a_card_is_a_name_a_value_a_verdict_and_a_band(self) -> None:
        for card in _cards(_held_book(), _inside_ips()):
            assert card.name
            assert card.shown != NOT_MEASURED
            assert card.verdict is not None
            assert card.band
            assert card.term.endswith(".")


class TestACardIsItsRow:
    """The verdict on a card is the row's own, for each of the four rows."""

    @pytest.mark.parametrize(
        "bands",
        [
            {},
            {"target_min_pct": 90.0, "target_max_pct": 95.0},
            {"target_min_pct": 1.0, "target_max_pct": 3.0},
            {"max_tolerance_pct": 0.5},
        ],
        ids=["in-policy", "convexity-below", "convexity-above", "loss-over"],
    )
    def test_each_verdict_is_its_rows_passes(
        self,
        bands: dict[str, float],
    ) -> None:
        book, ips = _held_book(), _ips(**bands)
        sections = compliance_sections_at_ips_anchor(book, ips)
        rows = build_ips_compliance(*sections).rows
        cards = tier_one(sections, _efficiency(book, ips))
        by_key = {c.key: c for c in cards}

        for key, row in zip(
            ("carry", "convexity", "vega", "net-loss"),
            rows,
            strict=True,
        ):
            card = by_key[key]
            assert card.metric == row.metric
            expected = (
                None
                if row.passes is None
                else (
                    ComplianceStanding.PASS
                    if row.passes
                    else ComplianceStanding.FAIL
                )
            )
            assert card.verdict is expected, key

    def test_the_four_rows_are_not_the_efficiency(self) -> None:
        """Efficiency is a reading against a band, never a compliance row."""
        book, ips = _held_book(), _ips()
        sections = compliance_sections_at_ips_anchor(book, ips)

        rows = build_ips_compliance(*sections).rows

        assert len(rows) == 4
        efficiency = next(c for c in _cards(book, ips) if c.key == "efficiency")
        assert isinstance(efficiency.verdict, EfficiencyVerdict)
        assert efficiency.metric is None

    def test_the_efficiency_is_the_scenarios_own(self) -> None:
        book, ips = _held_book(), _ips()
        expected = _efficiency(book, ips)

        card = next(c for c in _cards(book, ips) if c.key == "efficiency")

        assert card.verdict is expected.verdict
        assert card.value == expected.ratio


class TestCheapBecauseSmall:
    """#304: an attractive ratio over a short book is not a good deal."""

    def test_a_short_book_says_why_the_ratio_is_high(self) -> None:
        book, ips = _held_book(), _ips()
        cards = {c.key: c for c in _cards(book, ips)}

        assert cards["vega"].verdict is ComplianceStanding.FAIL
        assert cards["efficiency"].verdict is EfficiencyVerdict.ATTRACTIVE
        assert "above it, because the book is short of vega" in (
            cards["efficiency"].band
        )

    def test_a_book_inside_its_bands_says_nothing(self) -> None:
        book, ips = _held_book(), _inside_ips()
        cards = {c.key: c for c in _cards(book, ips)}

        assert "short of" not in cards["efficiency"].band


class TestAMultipleIsNeverReadAcrossItsEdge:
    """An efficiency just under its floor does not show as the floor."""

    @pytest.mark.parametrize(
        ("ratio", "shown"),
        [(2.96, "2.96"), (6.04, "6.04"), (3.0, "3.0"), (4.5, "4.5")],
    )
    def test_it_keeps_the_places_that_keep_it_off_the_edge(
        self,
        ratio: float,
        shown: str,
    ) -> None:
        from deltadewa.analysis.sentences import (
            MULTIPLE,
            Context,
            Edged,
            fill,
        )

        edge = 3.0 if ratio < 4 else 6.0

        text = fill(MULTIPLE, Edged(ratio, edge), Context.CARD)

        assert shown in text


class TestARowIsNeverReadAcrossItsEdge:
    """A card never rounds a reading across the edge it is graded on."""

    def test_a_reading_just_under_a_floor_does_not_show_as_the_floor(
        self,
    ) -> None:
        book = _held_book()
        sections = compliance_sections_at_ips_anchor(book, _ips())
        row = build_ips_compliance(*sections).rows[1]
        assert row.floor is not None
        # Put the book's own reading just under its own floor.
        ips = _ips(target_min_pct=row.reading + 0.04 if row.reading else 10.0)

        card = next(c for c in _cards(book, ips) if c.key == "convexity")

        assert card.verdict is ComplianceStanding.FAIL
        assert card.shown != f"{ips.convexity.target_min_pct:.0f}%"


class TestNotMeasured:
    """A lot nothing prices leaves every card not measured, as the rows."""

    def test_an_unpriced_lot_reads_every_card_not_measured(self) -> None:
        book, ips = _held_book(), _ips()
        sections = compliance_sections_at_ips_anchor(book, ips)
        unpriced = (replace(sections[0], unpriced_lots=1), *sections[1:])

        cards = tier_one(unpriced, _efficiency(book, ips))

        assert [c.verdict for c in cards] == [None] * 5
        assert {c.shown for c in cards} == {NOT_MEASURED}
        assert all("1 lot" in (c.why or "") for c in cards)
        assert all(c.inside is None for c in cards)

    def test_no_efficiency_at_all_reads_not_measured(self) -> None:
        book, ips = _held_book(), _ips()

        cards = tier_one(compliance_sections_at_ips_anchor(book, ips), None)

        card = next(c for c in cards if c.key == "efficiency")
        assert card.verdict is None
        assert card.shown == NOT_MEASURED


class TestTheAnswer:
    """ "<n> of 5 inside their bands", naming any outside and any unread."""

    def test_all_inside(self) -> None:
        cards = _cards(_held_book(), _inside_ips())
        assert all(c.inside for c in cards)

        assert standing_answer(cards) == "5 of 5 readings inside their bands."

    def test_it_names_the_ones_outside(self) -> None:
        cards = _cards(
            _held_book(),
            _inside_ips(target_min_pct=90.0, target_max_pct=95.0),
        )

        said = standing_answer(cards)

        assert said.startswith("4 of 5 readings inside their bands.")
        assert said.endswith("Outside: convexity.")

    def test_it_names_the_ones_not_measured(self) -> None:
        book, ips = _held_book(), _inside_ips()
        sections = compliance_sections_at_ips_anchor(book, ips)
        unpriced = (replace(sections[0], unpriced_lots=1), *sections[1:])

        said = standing_answer(tier_one(unpriced, None))

        # Nothing was graded, so no count is said: only what was not read.
        assert "inside their bands" not in said
        assert said.startswith("Not measured: carry, convexity")

    def test_a_reading_not_measured_is_not_counted_inside(self) -> None:
        book, ips = _held_book(), _inside_ips()
        cards = tier_one(compliance_sections_at_ips_anchor(book, ips), None)

        said = standing_answer(cards)

        # The count is of the readings graded, never over the five.
        assert said.startswith("4 of 4 readings inside their bands.")
        assert "Not measured: efficiency." in said


def _environment(**provider: float) -> tuple[object, IpsConfig]:
    ips = _ips()
    return (
        assess_market_environment(
            StaticProvider(vix=provider.get("vix", 22.0)),
            ips.market_environment,
        ),
        ips,
    )


class TestTheMarketLine:
    """Tier-2 is read from one assessed environment."""

    def test_it_is_five_readings(self) -> None:
        env, ips = _environment()

        line = tier_two(env, ips.market_environment, None)  # type: ignore[arg-type]

        assert tuple(r.key for r in line) == (
            "vix",
            "skew",
            "term",
            "cost",
            "timing",
        )

    def test_the_vix_reads_against_the_ips_band(self) -> None:
        ips = _ips()
        low, high = (
            ips.market_environment.vol_regime_low * 100,
            ips.market_environment.vol_regime_high * 100,
        )
        for vix, band in (
            (low - 1.0, VixBand.BELOW),
            ((low + high) / 2, VixBand.INSIDE),
            (high + 1.0, VixBand.ABOVE),
        ):
            env = assess_market_environment(
                StaticProvider(vix=vix),
                ips.market_environment,
            )

            reading = tier_two(env, ips.market_environment, None)[0]

            assert reading.verdict is band
            assert say(band) in reading.verdict.value or reading.verdict

    def test_the_skew_names_its_window_and_its_label(self) -> None:
        env, ips = _environment()

        skew = tier_two(env, ips.market_environment, None)[1]  # type: ignore[arg-type]

        assert "percentile" in skew.shown
        assert "trailing" in skew.shown
        assert isinstance(skew.verdict, RegimeLabel)

    def test_a_feed_that_could_not_be_read_is_not_measured(self) -> None:
        ips = _ips()
        env = assess_market_environment(None, None)
        assert env.data_quality is DataQuality.UNAVAILABLE

        line = tier_two(env, ips.market_environment, None)

        assert [r.verdict for r in line] == [None] * 5
        assert all(r.shown == NOT_MEASURED for r in line)

    def test_the_timing_reads_the_decision_it_is_given(self) -> None:
        env, ips = _environment()
        book = _held_book()
        sections = compliance_sections_at_ips_anchor(book, ips)
        from deltadewa.reporting.program_report import decision_result

        decision = decision_result(
            ips_config=ips,
            market_env=env,  # type: ignore[arg-type]
            protection=sections[1],
            monetization_plan=None,
        )
        assert decision is not None

        timing = tier_two(env, ips.market_environment, decision)[4]  # type: ignore[arg-type]

        assert timing.verdict is decision.verdict
