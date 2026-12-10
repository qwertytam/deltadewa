"""Tests for deltadewa.persistence: the saved book's save and load (9c.3).

The saved book is a record of contracts and trades with no market input. Every
book here is invented.
"""

# pylint: disable=redefined-outer-name

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from deltadewa.clock import days_between
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.persistence import (
    FORMAT_VERSION,
    JSON_BOOK_KEYS,
    JSON_POSITION_KEYS,
    PortfolioSerializer,
)
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
    Override,
)
from tests import cold_read
from tests.clock_helpers import days_from_today

_STAMP = datetime(2026, 11, 16, 17, tzinfo=UTC)
_MATURITY = days_from_today(365)
_EXPIRED = days_from_today(-5)


def _lot(position_id: str, **changes: object) -> LegRecord:
    fields: dict[str, object] = {
        "position_id": position_id,
        "option_type": OptionType.PUT,
        "strike_price": 4150.0,
        "maturity_date": _MATURITY,
        "quantity": 10,
        "contract_size": 100,
        "exercise_style": ExerciseStyle.EUROPEAN,
    }
    fields.update(changes)
    return LegRecord(**fields)  # type: ignore[arg-type]


@pytest.fixture
def record() -> BookRecord:
    """A book using every field it can save."""
    return BookRecord(
        legs=(
            _lot(
                "long",
                entry_spot=5000.0,
                entry_date=_STAMP,
                entry_premium=48.5,
                structure_id="spread-1",
                volatility_override=Override(
                    0.27,
                    _STAMP,
                    reviewed_at=_STAMP,
                    reason="the close is wrong",
                ),
            ),
            _lot(
                "short",
                option_type=OptionType.CALL,
                quantity=-4,
                contract_size=50,
                exercise_style=ExerciseStyle.AMERICAN,
                maturity_date=_EXPIRED,
            ),
        ),
        underlying_quantity=1500.0,
        symbol="SPX",
        contract_size=100,
        dividend_yield=DividendYield(0.013, confirmed_at=_STAMP),
        spot_override=Override(5050.0, _STAMP, reason="the close is wrong"),
    )


def _written(tmp_path: Path, record: BookRecord) -> dict:
    path = PortfolioSerializer(tmp_path).export_to_json(record, "book.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _load_text(tmp_path: Path, data: dict) -> BookRecord:
    path = tmp_path / "edited.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return PortfolioSerializer(tmp_path).import_from_json(path)["record"]


class TestTheSavedStampReadsTheProgramClock:
    def test_exported_at_follows_the_program_day(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        """B10: a pinned program day pins what /health says was loaded."""
        with cold_read.program_day(date(2027, 3, 10)):
            data = _written(tmp_path, record)

        stamp = datetime.fromisoformat(data["metadata"]["exported_at"])
        assert stamp == datetime(
            2027,
            3,
            10,
            12,
            tzinfo=ZoneInfo("America/New_York"),
        )


class TestFilesAndFormats:
    def test_init_creates_export_dir(self, tmp_path: Path) -> None:
        export_dir = tmp_path / "exports"

        serializer = PortfolioSerializer(export_dir)

        assert export_dir.exists()
        assert serializer.export_dir == export_dir

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("a.json", "json"),
            ("a.yaml", "yaml"),
            (Path("a.yml"), "yaml"),
            ("a.csv", None),
            ("a", None),
        ],
    )
    def test_detect_file_format(
        self,
        name: str,
        expected: str | None,
    ) -> None:
        assert PortfolioSerializer.detect_file_format(name) == expected

    def test_list_available_files(self, tmp_path: Path) -> None:
        for name in ("a.json", "b.yaml", "c.yml", "d.txt"):
            (tmp_path / name).write_text("")

        files = PortfolioSerializer(tmp_path).list_available_files(tmp_path)

        assert [p.name for p in files["json"]] == ["a.json"]
        assert sorted(p.name for p in files["yaml"]) == ["b.yaml", "c.yml"]


class TestJsonRoundTrip:
    def test_every_field_comes_back(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        path = PortfolioSerializer(tmp_path).export_to_json(
            record,
            "book.json",
        )

        loaded = PortfolioSerializer(tmp_path).import_from_json(path)

        assert loaded["record"] == record
        assert loaded["metadata"]["version"] == FORMAT_VERSION

    def test_it_saves_no_market_input(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        data = _written(tmp_path, record)

        assert "market_parameters" not in data
        assert "spot_price" not in data["book"]
        for position in data["positions"]:
            assert "volatility" not in position
            assert "price" not in position

    def test_the_writer_writes_every_required_key(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        data = _written(tmp_path, record)

        assert set(JSON_BOOK_KEYS) <= set(data["book"])
        for position in data["positions"]:
            assert set(JSON_POSITION_KEYS) <= set(position)

    def test_an_interrupted_write_leaves_nothing_behind(
        self,
        tmp_path: Path,
        record: BookRecord,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("simulated crash mid-write")

        monkeypatch.setattr(json, "dump", _boom)

        with pytest.raises(RuntimeError, match="simulated crash"):
            PortfolioSerializer(tmp_path).export_to_json(record, "book.json")

        assert not (tmp_path / "book.json").exists()
        assert not (tmp_path / "book.json.tmp").exists()

    def test_a_null_exercise_style_takes_the_programs(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        data = _written(tmp_path, record)
        data["positions"][0]["exercise_style"] = None
        path = tmp_path / "nostyle.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        serializer = PortfolioSerializer(tmp_path)

        loaded = serializer.import_from_json(
            path,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )["record"]

        assert loaded.legs[0].exercise_style is ExerciseStyle.EUROPEAN
        with pytest.raises(ValueError, match="no exercise_style"):
            serializer.import_from_json(path)


class TestOnlyTheCurrentFormatLoads:
    """No reader for an older file: it is refused, by name."""

    @pytest.mark.parametrize("key", JSON_BOOK_KEYS)
    def test_a_missing_book_key_is_named(
        self,
        tmp_path: Path,
        record: BookRecord,
        key: str,
    ) -> None:
        data = _written(tmp_path, record)
        del data["book"][key]

        with pytest.raises(ValueError, match=rf"book\.{key}"):
            _load_text(tmp_path, data)

    @pytest.mark.parametrize("key", JSON_POSITION_KEYS)
    def test_a_missing_lot_key_is_named(
        self,
        tmp_path: Path,
        record: BookRecord,
        key: str,
    ) -> None:
        data = _written(tmp_path, record)
        del data["positions"][1][key]

        with pytest.raises(ValueError, match=rf"positions\[1\]\.{key}"):
            _load_text(tmp_path, data)

    def test_an_override_saved_with_no_reason_is_refused(
        self,
        tmp_path: Path,
        record: BookRecord,
    ) -> None:
        data = _written(tmp_path, record)
        del data["book"]["spot_override"]["reason"]

        with pytest.raises(ValueError, match=r"book\.spot_override.*reason"):
            _load_text(tmp_path, data)

    def test_a_2x_book_is_refused_and_points_at_the_converter(
        self,
        tmp_path: Path,
    ) -> None:
        old = {"market_parameters": {"spot_price": 5000.0}, "positions": []}

        with pytest.raises(ValueError, match="market_parameters") as raised:
            _load_text(tmp_path, old)

        assert "tag v3.0.0" in str(raised.value)

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            ("book", "spot_price"),
            ("book", "risk_free_rate"),
            ("positions", "volatility"),
            ("positions", "liquidity"),
        ],
    )
    def test_a_market_input_is_refused_by_name(
        self,
        tmp_path: Path,
        record: BookRecord,
        section: str,
        key: str,
    ) -> None:
        data = _written(tmp_path, record)
        target = data["book"] if section == "book" else data["positions"][0]
        target[key] = 0.2
        where = "book" if section == "book" else r"positions\[0\]"

        with pytest.raises(ValueError, match=rf"{where}\.{key}"):
            _load_text(tmp_path, data)


def _yaml_book(*positions: dict) -> dict:
    return {
        "book": {
            "underlying_quantity": 100.0,
            "symbol": "TEST",
            "contract_size": 100,
            "dividend_yield": {"value": 0.02, "confirmed_at": None},
            "spot_override": None,
        },
        "positions": [
            {
                "option_type": "put",
                "strike_price": 90.0,
                "quantity": 1,
                "exercise_style": "european",
                **position,
            }
            for position in positions
        ],
    }


def _write_yaml(tmp_path: Path, config: object) -> Path:
    path = tmp_path / "book.yaml"
    path.write_text(yaml.dump(config), encoding="utf-8")
    return path


class TestYaml:
    def test_round_trip(self, tmp_path: Path, record: BookRecord) -> None:
        serializer = PortfolioSerializer(tmp_path)
        path = serializer.export_to_yaml(record, "book.yaml")
        assert path is not None

        assert serializer.import_from_yaml(path)["record"] == record

    def test_the_pin_anchors_relative_maturities_only(
        self,
        tmp_path: Path,
    ) -> None:
        """``maturity_days`` is anchored on the pin; a date is untouched."""
        as_of = datetime(2026, 7, 26, tzinfo=UTC)
        path = _write_yaml(
            tmp_path,
            _yaml_book(
                {"maturity_days": 548},
                {"maturity_date": "2027-06-17"},
            ),
        )

        relative, absolute = (
            PortfolioSerializer(tmp_path)
            .import_from_yaml(path, valuation_date=as_of)["record"]
            .legs
        )

        assert relative.maturity_date == as_of + timedelta(days=548)
        assert absolute.maturity_date == datetime(2027, 6, 17, tzinfo=UTC)

    def test_unpinned_relative_maturity_uses_the_program_date(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The program's trading date, never the server's UTC day (#182)."""
        # Invented, and stood in for the clock so no real instant is read.
        today = datetime(2027, 2, 20, tzinfo=UTC)
        monkeypatch.setattr(
            "deltadewa.persistence.program_trading_date",
            lambda: today,
        )
        path = _write_yaml(tmp_path, _yaml_book({"maturity_days": 30}))

        (lot,) = (
            PortfolioSerializer(tmp_path).import_from_yaml(path)["record"].legs
        )

        assert lot.maturity_date == today + timedelta(days=30)
        assert days_between(today, lot.maturity_date) == 30

    def test_a_lot_without_an_id_gets_one(self, tmp_path: Path) -> None:
        path = _write_yaml(
            tmp_path,
            _yaml_book({"maturity_days": 30}, {"maturity_days": 60}),
        )

        first, second = (
            PortfolioSerializer(tmp_path).import_from_yaml(path)["record"].legs
        )

        assert first.position_id
        assert first.position_id != second.position_id


class TestUniversalImport:
    @pytest.mark.parametrize("fmt", ["json", "yaml"])
    def test_the_extension_chooses_the_reader(
        self,
        tmp_path: Path,
        record: BookRecord,
        fmt: str,
    ) -> None:
        serializer = PortfolioSerializer(tmp_path)
        write = (
            serializer.export_to_json
            if fmt == "json"
            else serializer.export_to_yaml
        )
        path = write(record, f"book.{fmt}")
        assert path is not None

        assert serializer.import_portfolio(path)["record"] == record

    def test_an_unknown_extension_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Unsupported file format"):
            PortfolioSerializer(tmp_path).import_portfolio(tmp_path / "a.txt")


class TestMalformedFilesSayWhy:
    """#325: a bad file fails legibly, never a bare ``KeyError``."""

    @pytest.mark.parametrize(
        ("name", "text", "match"),
        [
            ("broken.yaml", "book: [unclosed", "Malformed YAML"),
            ("list.yaml", "- a\n- b\n", "does not contain a mapping"),
            ("list.json", "[1, 2]", "does not contain a mapping"),
            ("nobook.yaml", "positions: []\n", "no 'book' section"),
            ("noposs.json", '{"book": {}}', "no 'positions' section"),
        ],
    )
    def test_the_message_names_the_problem(
        self,
        tmp_path: Path,
        name: str,
        text: str,
        match: str,
    ) -> None:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")

        with pytest.raises(ValueError, match=match):
            PortfolioSerializer(tmp_path).import_portfolio(path)

    def test_a_lot_without_a_maturity_is_named(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, _yaml_book({}))

        with pytest.raises(ValueError, match=r"positions\[0\].*maturity_date"):
            PortfolioSerializer(tmp_path).import_portfolio(
                path,
            )
