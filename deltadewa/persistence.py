"""Save and load the book: the record of what a human holds (9c.3).

The saved book is a
:class:`~deltadewa.portfolio.book_record.BookRecord`: contracts and trades,
the underlying holding, the typed dividend yield with its confirmation, and
any override. **It carries no market input** (spot, rate, an option's IV)
and nothing priced from one: the feed supplies those, and a file that names
one is refused by name rather than read and ignored.

JSON is the program's own format (``exports/program_state.json`` and its
exports). YAML is the same shape, for hand-written and example books, with
the conveniences a person needs: optional ids and entry data, and a relative
``maturity_days``.
"""

from __future__ import annotations

import datetime
import json
from datetime import datetime as dt
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

from deltadewa.clock import program_now, program_trading_date
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
    Override,
    new_position_id,
)

try:
    import yaml

    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


#: The saved format's version, in ``metadata.version``.
FORMAT_VERSION: Final = "4.0"

#: The keys :meth:`PortfolioSerializer.export_to_json` always writes under
#: ``book``, and on each position, that its reader needs.
JSON_BOOK_KEYS: Final[tuple[str, ...]] = (
    "underlying_quantity",
    "symbol",
    "contract_size",
    "dividend_yield",
    "spot_override",
)
JSON_POSITION_KEYS: Final[tuple[str, ...]] = (
    "position_id",
    "option_type",
    "strike_price",
    "maturity_date",
    "quantity",
    "contract_size",
    "exercise_style",
    "volatility_override",
    "entry_spot",
    "entry_date",
    "entry_premium",
    "structure_id",
)

#: Keys of the pre-3.0.0 formats, refused by name wherever they appear.
_MARKET_KEYS: Final[frozenset[str]] = frozenset(
    {
        "spot_price",
        "volatility",
        "risk_free_rate",
        "spot_as_of",
        "risk_free_rate_as_of",
        "dividend_yield_as_of",
        "custom_volatility",
        "volatility_as_of",
        "liquidity",
    },
)

_UPGRADE_HINT: Final = (
    "A book saved by 2.x is converted first with the script in tag v3.0.0; "
    "one saved by 1.x with the script in tag v2.0.1 (docs/RUNBOOK.md §9)."
)


def _require_portfolio_shape(
    data: object,
    filepath: str | Path,
) -> dict[str, Any]:
    """Confirm *data* looks like a saved book before reading it.

    #325's acceptance criterion #4: a malformed or non-portfolio file must
    fail with a legible message, not a bare ``KeyError``/``TypeError``.

    Returns:
        *data*, narrowed to ``dict[str, Any]``.

    Raises:
        ValueError: If *data* is not a mapping, or lacks ``book`` or
            ``positions``.

    """
    if not isinstance(data, dict):
        raise ValueError(
            f"Not a portfolio file: {filepath} does not contain a mapping "
            "at the top level",
        )
    if "market_parameters" in data:
        raise ValueError(
            f"{filepath} has a 'market_parameters' section: the feed supplies "
            f"market inputs, so a saved book carries none. {_UPGRADE_HINT}",
        )
    for required in ("book", "positions"):
        if required not in data:
            raise ValueError(
                f"Not a portfolio file: {filepath} has no '{required}' section",
            )
    if not isinstance(data["book"], dict) or not isinstance(
        data["positions"],
        list,
    ):
        raise ValueError(
            f"Not a portfolio file: {filepath} needs a 'book' mapping and a "
            "'positions' list",
        )
    return data


def _refuse_market_keys(data: dict[str, Any], filepath: str | Path) -> None:
    """Refuse, naming them, market inputs a saved book may not carry.

    Raises:
        ValueError: If any is present.

    """
    found = sorted(f"book.{key}" for key in set(data["book"]) & _MARKET_KEYS)
    for index, position in enumerate(data["positions"]):
        if isinstance(position, dict):
            found.extend(
                f"positions[{index}].{key}"
                for key in sorted(set(position) & _MARKET_KEYS)
            )
    if found:
        raise ValueError(
            f"{filepath} carries market inputs a saved book may not: "
            f"{', '.join(found)}. The feed supplies them. {_UPGRADE_HINT}",
        )


def _require_written_keys(data: dict[str, Any], filepath: str | Path) -> None:
    """Refuse a JSON book that lacks a key this version's writer writes.

    A missing key is named, as a ``ValueError``, so ``/design``'s import says
    what is wrong rather than "Unexpected error".

    Raises:
        ValueError: If ``metadata`` or any of :data:`JSON_BOOK_KEYS` or
            :data:`JSON_POSITION_KEYS` is missing.

    """
    missing = [] if "metadata" in data else ["metadata"]
    missing.extend(
        f"book.{key}" for key in JSON_BOOK_KEYS if key not in data["book"]
    )
    for index, position in enumerate(data["positions"]):
        missing.extend(
            f"positions[{index}].{key}"
            for key in JSON_POSITION_KEYS
            if not isinstance(position, dict) or key not in position
        )
    if missing:
        raise ValueError(
            f"{filepath} is not a book this version saved: it has no "
            f"{', '.join(missing)}. {_UPGRADE_HINT}",
        )


def _iso(value: dt | None) -> str | None:
    return None if value is None else value.isoformat()


def _when(raw: object) -> dt | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, dt):
        return raw
    return dt.fromisoformat(str(raw))


def _override_to_dict(override: Override | None) -> dict[str, Any] | None:
    if override is None:
        return None
    return {
        "value": override.value,
        "set_at": override.set_at.isoformat(),
        "reason": override.reason,
        "reviewed_at": _iso(override.reviewed_at),
    }


def _override_from_dict(raw: object, where: str) -> Override | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or not {"value", "set_at", "reason"} <= set(
        raw,
    ):
        raise ValueError(
            f"{where} must be null or a mapping with 'value', 'set_at' and "
            f"'reason', got {raw!r}. A 3.x book is converted with "
            "the script in tag `v4.0.0` (that tag's docs/RUNBOOK.md §9).",
        )
    if not isinstance(raw["reason"], str):
        raise ValueError(f"{where}.reason must be text")
    set_at = _when(raw["set_at"])
    if set_at is None:
        raise ValueError(f"{where}.set_at must be a timestamp")
    return Override(
        value=float(raw["value"]),
        set_at=set_at,
        reason=raw["reason"],
        reviewed_at=_when(raw.get("reviewed_at")),
    )


def _dividend_from_dict(raw: object) -> DividendYield:
    if not isinstance(raw, dict) or "value" not in raw:
        raise ValueError(
            "book.dividend_yield must be a mapping {value, confirmed_at}, "
            f"got {raw!r}",
        )
    return DividendYield(
        value=float(raw["value"]),
        confirmed_at=_when(raw.get("confirmed_at")),
    )


def record_to_dict(record: BookRecord) -> dict[str, Any]:
    """Return *record* as the saved format's ``book`` and ``positions``."""
    return {
        "book": {
            "underlying_quantity": record.underlying_quantity,
            "symbol": record.symbol,
            "contract_size": record.contract_size,
            "dividend_yield": {
                "value": record.dividend_yield.value,
                "confirmed_at": _iso(record.dividend_yield.confirmed_at),
            },
            "spot_override": _override_to_dict(record.spot_override),
        },
        "positions": [
            {
                "position_id": leg.position_id,
                "option_type": leg.option_type.value,
                "strike_price": leg.strike_price,
                "maturity_date": leg.maturity_date.isoformat(),
                "quantity": leg.quantity,
                "contract_size": leg.contract_size,
                "exercise_style": leg.exercise_style.value,
                "volatility_override": _override_to_dict(
                    leg.volatility_override,
                ),
                "entry_spot": leg.entry_spot,
                "entry_date": _iso(leg.entry_date),
                "entry_premium": leg.entry_premium,
                "structure_id": leg.structure_id,
            }
            for leg in record.legs
        ],
    }


def _exercise_style(
    raw: object,
    default: ExerciseStyle | None,
    where: str,
) -> ExerciseStyle:
    if raw is not None:
        try:
            return ExerciseStyle(str(raw).upper())
        except ValueError:
            raise ValueError(
                f"{where}: unknown exercise style {raw!r}"
            ) from None
    if default is None:
        raise ValueError(
            f"{where}: no exercise_style, and no default to take it from "
            "(ips.yaml's pricing.exercise_style)",
        )
    return default


def _option_type(raw: object, where: str) -> OptionType:
    try:
        return OptionType(str(raw).upper())
    except ValueError:
        raise ValueError(f"{where}: unknown option type {raw!r}") from None


class PortfolioSerializer:
    """Handle the saved book's export and import."""

    def __init__(
        self,
        export_dir: str | Path,
        examples_dir: str | Path | None = None,
        *,
        writer_label: str = "app",
    ) -> None:
        """Initialize the serializer.

        Args:
            export_dir: Directory path for exports (str or Path). If None, must
            be set later.
            examples_dir: Directory path for example portfolios (str or Path)
            If None, must be set later.
            writer_label: Identifies which process wrote a given export, in
                its ``metadata.written_by`` field (#355) — e.g. ``"app"``
                for the live worker, ``"import_portfolio_cli"`` for the
                importer. Never derived from ``sys.argv``: ``exports/`` is
                pushed to an offsite git remote nightly, and a raw command
                line is exactly the kind of operational value that must not
                land in a backed-up artifact.

        """
        self.export_dir = Path(export_dir)
        self.writer_label = writer_label
        try:
            self.export_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # If creation fails, keep the path but it won't exist
            print(f"Export directory creation failed. {e}")

        self.examples_dir = (
            Path(examples_dir) if examples_dir is not None else None
        )
        if self.examples_dir is not None:
            self.examples_dir.mkdir(parents=True, exist_ok=True)

    # ========== Helper Functions ==========

    def list_available_files(self, d: Path) -> dict[str, list[Path]]:
        """List all available portfolio files in the given directory.

        Returns:
            dict with 'json' and 'yaml' keys containing lists of file paths

        """
        json_files = sorted(
            d.glob("*.json"),
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        yaml_files = sorted(
            d.glob("*.yaml"),
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        yaml_files.extend(
            sorted(
                d.glob("*.yml"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            ),
        )
        return {"json": json_files, "yaml": yaml_files}

    @staticmethod
    def detect_file_format(filepath: str | Path) -> str | None:
        """Detect portfolio file format from extension.

        Args:
            filepath: Path to file

        Returns:
            str: 'yaml', 'json', or None if unsupported

        """
        suffix = Path(filepath).suffix.lower()
        if suffix in [".yaml", ".yml"]:
            return "yaml"
        if suffix == ".json":
            return "json"
        return None

    # ========== Export Functions ==========

    def _build_export_data(self, record: BookRecord) -> dict[str, Any]:
        """Return the whole saved document for *record*."""
        return {
            "metadata": {
                "exported_at": program_now(datetime.UTC).isoformat(),
                "version": FORMAT_VERSION,
                "written_by": self.writer_label,
            },
            **record_to_dict(record),
        }

    def export_to_json(
        self,
        record: BookRecord,
        filename: str = "portfolio_book.json",
    ) -> Path:
        """Write *record* to a JSON file in the export directory.

        Args:
            record: The book.
            filename: output filename

        Returns:
            Path to saved file

        """
        data = self._build_export_data(record)

        # Write to a temp file and rename onto the destination, so a
        # concurrent reader (or a crash mid-write) never observes a
        # truncated file.
        output_path = self.export_dir / filename
        tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
        try:
            with tmp_path.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            tmp_path.replace(output_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

        return output_path

    def export_to_yaml(
        self,
        record: BookRecord,
        filename: str = "portfolio_export.yaml",
    ) -> Path | None:
        """Write *record* to a YAML file in the export directory.

        Args:
            record: The book.
            filename: output filename

        Returns:
            Path to saved file, or None if YAML not available

        """
        if not YAML_AVAILABLE:
            print("⚠️  PyYAML not installed. Cannot export to YAML.")
            return None

        output_path = self.export_dir / filename
        with Path.open(output_path, "w", encoding="utf-8") as f:
            yaml.dump(
                self._build_export_data(record),
                f,
                default_flow_style=False,
                sort_keys=False,
            )
        return Path(output_path)

    # ========== Import Functions ==========

    def import_from_json(
        self,
        filepath: str | Path,
        default_exercise_style: ExerciseStyle | None = None,
    ) -> dict[str, Any]:
        """Import a book from a JSON file this version saved.

        Every key :meth:`export_to_json` writes must be present
        (:data:`JSON_BOOK_KEYS`, :data:`JSON_POSITION_KEYS`); a value may
        be null where the writer writes null.

        Args:
            filepath: path to JSON file
            default_exercise_style: exercise style for a position whose
                ``exercise_style`` is null.

        Returns:
            dict with 'record' and 'metadata' keys

        Raises:
            ValueError: If the file is not a book, carries a market input,
                or lacks a key this version writes.

        """
        with Path.open(Path(filepath), encoding="utf-8") as f:
            data = json.load(f)
        data = _require_portfolio_shape(data, filepath)
        _refuse_market_keys(data, filepath)
        _require_written_keys(data, filepath)
        return {
            "record": self._read_record(
                data,
                filepath,
                default_exercise_style=default_exercise_style,
                as_of=None,
            ),
            "metadata": data["metadata"],
        }

    def import_from_yaml(
        self,
        filepath: str | Path,
        default_exercise_style: ExerciseStyle | None = None,
        *,
        valuation_date: dt | None = None,
    ) -> dict[str, Any]:
        """Import a book from a hand-written or exported YAML file.

        Args:
            filepath: path to YAML file
            default_exercise_style: exercise style applied to positions whose
                config has no ``exercise_style``. Callers should pass the
                program's IPS style (``ips_config.pricing.exercise_style``).
            valuation_date: Anchors any relative ``maturity_days`` entry.
                Defaults to the program trading date; tests asserting values
                that depend on time to expiry pass a pinned date.

        Returns:
            dict with 'record' and 'metadata' keys

        """
        if not YAML_AVAILABLE:
            raise RuntimeError(
                "⚠️  PyYAML not installed. Cannot import from YAML.",
            )

        with Path.open(Path(filepath), encoding="utf-8") as f:
            try:
                config = yaml.safe_load(f)
            except yaml.YAMLError as exc:
                raise ValueError(
                    f"Malformed YAML in {filepath}: {exc}",
                ) from exc
        config = _require_portfolio_shape(config, filepath)
        _refuse_market_keys(config, filepath)
        return {
            "record": self._read_record(
                config,
                filepath,
                default_exercise_style=default_exercise_style,
                # One anchor for the whole load, so a load straddling
                # midnight cannot price a 548-day tenor as 549/365 (#182).
                as_of=valuation_date or program_trading_date(),
            ),
            "metadata": {"source": "yaml", "filepath": str(filepath)},
        }

    def _read_record(
        self,
        data: dict[str, Any],
        filepath: str | Path,
        *,
        default_exercise_style: ExerciseStyle | None,
        as_of: dt | None,
    ) -> BookRecord:
        """Build the record from a shape-checked document.

        *as_of* is set for YAML only, where ``maturity_days`` is allowed.
        """
        book = data["book"]
        contract_size = int(book.get("contract_size", 100))
        legs: list[LegRecord] = []
        for index, raw in enumerate(data["positions"]):
            where = f"{filepath}: positions[{index}]"
            if not isinstance(raw, dict):
                raise ValueError(f"{where} must be a mapping")
            for required in ("option_type", "strike_price", "quantity"):
                if required not in raw:
                    raise ValueError(f"{where} has no '{required}'")
            if "maturity_date" in raw:
                maturity = _when(raw["maturity_date"])
            elif "maturity_days" in raw and as_of is not None:
                maturity = as_of + timedelta(days=raw["maturity_days"])
            else:
                maturity = None
            if maturity is None:
                raise ValueError(f"{where} has no 'maturity_date'")
            # A naive datetime is read as UTC, so no later comparison with an
            # aware one can raise.
            if maturity.tzinfo is None:
                maturity = maturity.replace(tzinfo=datetime.UTC)
            legs.append(
                LegRecord(
                    position_id=str(
                        raw.get("position_id") or new_position_id(),
                    ),
                    option_type=_option_type(raw["option_type"], where),
                    strike_price=float(raw["strike_price"]),
                    maturity_date=maturity,
                    quantity=int(raw["quantity"]),
                    contract_size=int(
                        raw.get("contract_size") or contract_size,
                    ),
                    exercise_style=_exercise_style(
                        raw.get("exercise_style"),
                        default_exercise_style,
                        where,
                    ),
                    entry_spot=raw.get("entry_spot"),
                    entry_date=_when(raw.get("entry_date")),
                    entry_premium=raw.get("entry_premium"),
                    structure_id=raw.get("structure_id"),
                    volatility_override=_override_from_dict(
                        raw.get("volatility_override"),
                        f"{where}.volatility_override",
                    ),
                ),
            )
        return BookRecord(
            legs=tuple(legs),
            underlying_quantity=float(book.get("underlying_quantity", 0.0)),
            symbol=str(book.get("symbol", "UNKNOWN")),
            contract_size=contract_size,
            dividend_yield=_dividend_from_dict(book.get("dividend_yield")),
            spot_override=_override_from_dict(
                book.get("spot_override"),
                "book.spot_override",
            ),
        )

    def import_portfolio(
        self,
        filepath: str | Path,
        default_exercise_style: ExerciseStyle | None = None,
    ) -> dict[str, Any]:
        """Import a book, choosing the reader by the file's extension.

        Args:
            filepath: path to JSON or YAML file
            default_exercise_style: exercise style applied to positions with no
                ``exercise_style``.

        Returns:
            dict with 'record' and 'metadata' keys

        """
        file_format = self.detect_file_format(filepath)

        if file_format == "yaml":
            return self.import_from_yaml(
                filepath,
                default_exercise_style=default_exercise_style,
            )
        if file_format == "json":
            return self.import_from_json(
                filepath,
                default_exercise_style=default_exercise_style,
            )
        raise ValueError(f"Unsupported file format: {filepath}")
