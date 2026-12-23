"""Tests for the reader's formatters: one date, one money, one percent."""

from datetime import date

import pandas as pd
import pytest

from deltadewa.formatters import dataframes
from deltadewa.formatters.values import (
    PER_DAY,
    PER_YEAR,
    format_band_edge,
    format_carry_cost,
    format_count,
    format_date,
    format_day,
    format_day_range,
    format_days,
    format_hours_ago,
    format_index,
    format_money,
    format_multiple,
    format_number,
    format_number_auto_precision,
    format_ordinal,
    format_ordinal_percentile,
    format_pct,
    format_pct_band,
    format_pp,
    format_price,
    format_price_per_share,
    format_sessions,
    format_strike,
    format_vol_points,
    format_years,
    plural_phrase,
)


class TestDates:
    """One date format everywhere (#594)."""

    def test_reads_day_month_year(self) -> None:
        assert format_date(date(2026, 12, 6)) == "6 Dec 2026"

    def test_with_the_weekday(self) -> None:
        assert format_day(date(2027, 3, 8)) == "Monday 8 Mar 2027"

    def test_no_date_is_nothing_to_show(self) -> None:
        assert format_date(None) == "—"


class TestNumber:
    """A bare number, for a place whose header states the unit."""

    def test_grouped_and_rounded(self) -> None:
        assert format_number(1_234_567.4) == "1,234,567"
        assert format_number(0.12346, places=4) == "0.1235"

    @pytest.mark.parametrize("value", [-0.0, -0.4])
    def test_what_rounds_to_nothing_is_unsigned(self, value: float) -> None:
        assert format_number(value) == "0"
        assert format_number(value, signed=True) == "0"


class TestPercent:
    """A percent number, and what it is a percentage of (#584)."""

    def test_states_its_basis(self) -> None:
        assert format_pct(2.84, of="notional") == "2.8% of notional"

    def test_basis_left_to_the_sentence(self) -> None:
        assert format_pct(-4.5, of=None) == "-4.5%"

    def test_signed(self) -> None:
        assert format_pct(12.3, of=None, signed=True) == "+12.3%"
        assert format_pct(-0.001, of=None, signed=True) == "0.0%"

    def test_points(self) -> None:
        assert format_pp(1.2, of="OTM") == "+1.2 pp of OTM"
        assert format_pp(1.25, places=2, signed=False) == "1.25 pp"


class TestMoney:
    """The sign leads the dollar mark, and the unit follows (#473, #594)."""

    @pytest.mark.parametrize(
        ("value", "places", "shown"),
        [
            (1_234_567.0, 0, "$1,234,567"),
            (-1_234.0, 0, "-$1,234"),
            (0.0, 0, "$0"),
            (1_234.5, 2, "$1,234.50"),
            (-5.0, 0, "-$5"),
            (-0.0, 2, "$0.00"),
            (-0.004, 2, "$0.00"),
            (-0.4, 0, "$0"),
        ],
    )
    def test_plain(self, value: float, places: int, shown: str) -> None:
        assert format_money(value, places=places) == shown

    def test_signed(self) -> None:
        assert format_money(45_000.0, signed=True) == "+$45,000"
        assert format_money(-12_300.0, signed=True) == "-$12,300"
        assert format_money(-0.4, signed=True) == "$0"

    def test_per(self) -> None:
        assert format_money(-1_234.0, per=PER_YEAR) == "-$1,234 a year"
        assert format_money(12.0, per=PER_DAY) == "$12 a day"

    @pytest.mark.parametrize(
        ("value", "shown"),
        [
            (942.0, "$942"),
            (45_231.0, "$45.2K"),
            (823_000.0, "$823K"),
            (5_226_004.0, "$5.23M"),
            (2_360_000_000.0, "$2.36B"),
            (999_500.0, "$1.00M"),
            (0.0, "$0.00"),
            (-1_500_000.0, "-$1.50M"),
        ],
    )
    def test_compact(self, value: float, shown: str) -> None:
        assert format_money(value, compact=True) == shown

    def test_compact_signed(self) -> None:
        assert format_money(5_226_004.0, compact=True, signed=True) == "+$5.23M"
        assert format_money(-999_500.0, compact=True) == "-$1.00M"

    def test_an_option_price_has_its_cents(self) -> None:
        assert format_price(12.3) == "$12.30"


class TestCarryCost:
    """A year's theta reads as what holding costs, or what it earns."""

    def test_cost(self) -> None:
        assert format_carry_cost(-1_200.0) == "$1,200 a year"

    def test_earned(self) -> None:
        assert format_carry_cost(1_200.0) == "$1,200 a year earned"

    def test_nothing_earns_nothing(self) -> None:
        assert format_carry_cost(0.2) == "$0 a year"


class TestPluralPhrase:
    """One function makes a sentence's number agree with its words."""

    @pytest.mark.parametrize(
        ("count", "expected"),
        [
            (0, "0 lots are not priced"),
            (1, "1 lot is not priced"),
            (2, "2 lots are not priced"),
            (1200, "1,200 lots are not priced"),
        ],
    )
    def test_the_count_picks_the_wording_and_fills_its_slot(
        self,
        count: int,
        expected: str,
    ) -> None:
        said = plural_phrase(
            count,
            "{count} lot is not priced",
            "{count} lots are not priced",
        )

        assert said == expected


class TestCounts:
    """A count says what it counts; days are not sessions (#584)."""

    def test_noun_agrees(self) -> None:
        assert format_count(1, "contract") == "1 contract"
        assert format_count(3, "contract") == "3 contracts"
        assert format_count(-2, "contract", signed=True) == "-2 contracts"
        assert format_count(2, "entry", plural="entries") == "2 entries"

    def test_days_and_sessions(self) -> None:
        assert format_days(42) == "42 days"
        assert format_sessions(1) == "1 session"
        assert (
            format_sessions(7, old=True, limit=5) == "7 sessions old (limit 5)"
        )


class TestLevelsAndRatios:
    """Index levels, strikes and multiples carry no dollar mark."""

    def test_index(self) -> None:
        assert format_index(4_000.4) == "4,000"

    def test_strike_is_exact(self) -> None:
        assert format_strike(4_150.0) == "4,150"
        assert format_strike(450.5) == "450.50"

    def test_multiple(self) -> None:
        assert format_multiple(8.14) == "8.1\u00d7"


class TestFormatNumberAutoPrecision:
    """Test cases for format_number_auto_precision function."""

    def test_millions(self) -> None:
        """Test formatting of millions."""
        assert format_number_auto_precision(1234567.0) == "1,234,567"

    def test_ten_thousands(self) -> None:
        """Test formatting of ten thousands."""
        assert format_number_auto_precision(12345.0) == "12,345"

    def test_hundreds(self) -> None:
        """Test formatting of hundreds."""
        assert format_number_auto_precision(123.456) == "123.46"

    def test_tens(self) -> None:
        """Test formatting of tens."""
        assert format_number_auto_precision(12.3456) == "12.346"

    def test_small(self) -> None:
        """Test formatting of small numbers (0.1-1)."""
        assert format_number_auto_precision(0.1234) == "0.1234"

    def test_very_small(self) -> None:
        """Test formatting of very small numbers (<0.1)."""
        assert format_number_auto_precision(0.001234) == "0.001234"

    def test_negative(self) -> None:
        """Test formatting of negative numbers."""
        assert format_number_auto_precision(-1234567.0) == "-1,234,567"
        assert format_number_auto_precision(-12.3456) == "-12.346"

    def test_boundary_million(self) -> None:
        """Test boundary at 1 million."""
        assert format_number_auto_precision(1_000_000.0) == "1,000,000"
        assert format_number_auto_precision(999_999.0) == "999,999"

    def test_boundary_ten_thousand(self) -> None:
        """Test boundary at 10,000."""
        assert format_number_auto_precision(10_000.0) == "10,000"
        assert format_number_auto_precision(9_999.0) == "9,999.00"

    def test_boundary_hundred(self) -> None:
        """Test boundary at 100."""
        assert format_number_auto_precision(100.0) == "100.00"
        assert format_number_auto_precision(99.999) == "99.999"

    def test_boundary_ten(self) -> None:
        """Test boundary at 10."""
        assert format_number_auto_precision(10.0) == "10.000"
        assert format_number_auto_precision(9.9999) == "9.9999"

    def test_boundary_tenth(self) -> None:
        """Test boundary at 0.1."""
        assert format_number_auto_precision(0.1) == "0.1000"
        assert format_number_auto_precision(0.09999) == "0.099990"


class TestNotebookDegradation:
    """#279 removed the Jupyter stack, so IPython is genuinely absent.

    ``dataframes.py`` has always guarded its ``IPython.display`` import and
    fallen back to ``print``, but nothing exercised the fallback while the
    notebook toolchain was installed. It is now the only path, and it is what
    keeps the production image importable — so it gets a test.
    """

    def test_ipython_is_not_available(self) -> None:
        """The guarded import resolves to the fallback, not a hard failure."""
        assert dataframes.IPYTHON_AVAILABLE is False

    def test_display_dataframe_summary_falls_back_to_print(
        self,
        capsys,
    ) -> None:
        """The summary still prints the frame without IPython.display."""
        df = pd.DataFrame({"a": [1, 2, 3]})

        dataframes.display_dataframe_summary(df)

        out = capsys.readouterr().out
        assert "3 rows x 1 columns" in out


class TestFormatOrdinal:
    """format_ordinal — the one English-ordinal rule, for weeks and ranks."""

    @pytest.mark.parametrize(
        ("n", "expected"),
        [
            (1, "1st"),
            (2, "2nd"),
            (3, "3rd"),
            (4, "4th"),
            (10, "10th"),
            (11, "11th"),
            (12, "12th"),
            (13, "13th"),
            (21, "21st"),
            (22, "22nd"),
            (23, "23rd"),
            (101, "101st"),
            (111, "111th"),
            (112, "112th"),
            (113, "113th"),
        ],
    )
    def test_ordinal(self, n: int, expected: str) -> None:
        assert format_ordinal(n) == expected

    def test_the_percentile_helper_is_the_same_rule(self) -> None:
        """No second copy of the suffix rule: the percentile calls this."""
        assert format_ordinal_percentile(0.11) == format_ordinal(11)
        assert format_ordinal_percentile(0.22) == format_ordinal(22)


class TestFormatOrdinalPercentile:
    """format_ordinal_percentile — English ordinals, not a bare "th" (N5)."""

    @pytest.mark.parametrize(
        ("fraction", "expected"),
        [
            (0.0, "0th"),
            (0.01, "1st"),
            (0.02, "2nd"),
            (0.03, "3rd"),
            (0.04, "4th"),
            (0.11, "11th"),
            (0.12, "12th"),
            (0.13, "13th"),
            (0.21, "21st"),
            (0.22, "22nd"),
            (0.876984126984127, "88th"),
            (0.875, "88th"),  # exactly 87.5: half rounds up, not to even
            (1.0, "100th"),
        ],
    )
    def test_ordinal(self, fraction: float, expected: str) -> None:
        """Each rank gets the English suffix, rounded half up."""
        assert format_ordinal_percentile(fraction) == expected


class TestBandForms:
    """The band edge, the percent band, days, years and vol points (9e.8)."""

    @pytest.mark.parametrize(
        ("edge", "min_places", "expected"),
        [
            (10.0, 0, "10"),
            (10.0, 1, "10.0"),
            (10.5, 0, "10.5"),
            (10.04, 0, "10.04"),
            (10.04, 2, "10.04"),
            (0.00004, 0, "0.0000"),
        ],
    )
    def test_an_edge_keeps_every_decimal_it_has(
        self, edge: float, min_places: int, expected: str
    ) -> None:
        """An edge is never rounded away, and never over-padded."""
        assert format_band_edge(edge, min_places=min_places) == expected

    def test_a_percent_band_is_one_form(self) -> None:
        """The same band reads the same, with its basis or without."""
        assert format_pct_band(10, 20, of=None) == "10\u201320%"
        assert format_pct_band(10.5, 20, of="book") == "10.5\u201320% of book"
        assert format_pct_band(10, 20, of=None, sep="-") == "10-20%"

    def test_a_price_for_one_share_says_so(self) -> None:
        assert format_price_per_share(12.5) == "$12.50 per share"

    def test_a_whole_day_count_is_a_count(self) -> None:
        """One day is singular; a policy edge that is not whole is plural."""
        assert format_days(1) == "1 day"
        assert format_days(12.0) == "12 days"
        assert format_days(1.5) == "1.5 days"
        assert format_days(0) == "0 days"

    def test_a_day_range(self) -> None:
        """A range says its unit once; a one-day range is a count."""
        assert format_day_range(31, 60) == "31-60 days"
        assert format_day_range(181, None) == "181+ days"
        assert format_day_range(1, 1) == "1 day"

    def test_years_and_vol_points(self) -> None:
        """A span and a volatility gap each carry their own unit."""
        assert format_years(0.5) == "0.50 years"
        assert format_years(1.0) == "1.00 year"
        assert format_vol_points(2.54) == "2.5 vol points"
        assert format_vol_points(1.0) == "1.0 vol point"
        assert format_vol_points(2.0, signed=True) == "+2.0 vol points"

    def test_an_age_in_hours(self) -> None:
        """A wall-clock age reads "about N hours ago"."""
        assert format_hours_ago(3.46) == "about 3.5 hours ago"
        assert format_hours_ago(1.0) == "about 1.0 hour ago"
