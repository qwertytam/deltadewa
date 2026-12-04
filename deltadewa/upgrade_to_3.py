r"""Convert a 2.x host's saved files to the 3.0.0 formats, once (9c.3).

3.0.0 prices the program on the feed, so a saved book carries no market
input, and it keeps no reader for an older format. This module rewrites the
saved files a 2.x host may hold so 3.0.0's strict readers load them, and then
checks that they do. Run it once on the host, after deploying 3.0.0 and
before the first digest (RUNBOOK §9, "Upgrading 2.x to 3.0.0"):

    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_3
    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_3 \
        --write

The first command is a dry run: it prints counts and changes nothing.
``--write`` copies the files it will change into
``<export-dir>/upgrade-backup-3.0.0/`` first, rewrites them, and then loads
every one with 3.0.0's own readers. A converted file is left as it is, so a
second run changes nothing. The output names files and counts, never a
value. A file it cannot convert is reported and nothing is written.

**Books** (``program_state.json`` and every other book in the exports
directory, such as a ``/design`` export):

- ``market_parameters`` becomes ``book``. The spot, the book volatility,
  the risk-free rate and their review stamps are dropped: the feed supplies
  them.
- A pinned spot (``spot_override: true``) becomes
  ``{value, set_at, reviewed_at: null}``, ``set_at`` being the spot's stamp,
  or the file's export time if it had none. Without a pin it is ``null``.
- The dividend yield and its stamp become
  ``dividend_yield: {value, confirmed_at}``.
- Each lot loses its volatility, ``custom_volatility``,
  ``volatility_as_of``, ``liquidity`` and the figures priced from them
  (Greeks, price, value). A pinned IV (``volatility_override: true``)
  becomes ``{value, set_at, reviewed_at: null}`` the same way.
- ``risk_metrics`` and ``session_changelog`` are dropped. Both were derived
  from the typed inputs; the originals are in the backup.

**Position history** (``history/events.jsonl`` and ``marks.jsonl``). Every
record moves to schema 2. A mark loses ``spot_as_of`` and each lot's
``volatility_as_of``, and gains ``priced_session``, ``sessions_behind`` and
``quote_session`` as ``null``: they were not recorded. A lot's
``volatility_origin`` of ``ENTERED`` or ``FALLBACK``, or none, becomes
``TYPED``: a person's number priced it. No value, quantity or fill changes.

**Weekly snapshots** (``reports/weekly/snapshot-*.json``).
``data_quality`` and ``data_quality_alarm`` are dropped for
``market_readings_quality`` and ``feed_alarm``, both ``null``: the old two
graded a different thing under a different rule. ``roll_now_legs`` (labels,
which name a type and a strike and so two expiries at one strike alike) is
replaced by ``roll_now_keys`` (9c.4): ``[]`` stays ``[]``, and a week that
had any leg at ROLL NOW becomes ``null``, since a label cannot be turned
into the lot it meant. A run never counts a ``null`` week for a lot, and says
it may be longer than counted. ``breach_readings`` (9c.6) is added empty: no
earlier week recorded how far outside its band a row was.

``ips.yaml`` is the operator's own file and is **not** edited: the run
prints the keys to change.

Delete this module once the host is converted: nothing else imports it.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from deltadewa.constants import ExerciseStyle
from deltadewa.history_store import (
    EVENTS_FILENAME,
    HISTORY_DIRNAME,
    MARKS_FILENAME,
    HistoryStore,
)
from deltadewa.ips_config import REMOVED_KEYS
from deltadewa.persistence import FORMAT_VERSION, PortfolioSerializer
from deltadewa.portfolio.history import SCHEMA_VERSION, TYPED_ORIGIN
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = [
    "convert_book",
    "convert_history_record",
    "convert_snapshot",
    "is_book",
    "main",
]

_DEFAULT_EXPORT_DIR: Final = Path("exports")
_WEEKLY_DIR: Final = Path("reports") / "weekly"
_SNAPSHOT_GLOB: Final = "snapshot-*.json"
BACKUP_DIR_NAME: Final = "upgrade-backup-3.0.0"

_OLD_SCHEMA: Final = 1
#: A 2.x mark's origins that mean a person's number priced the lot.
_TYPED_BEFORE: Final = frozenset({"ENTERED", "FALLBACK"})

#: Per-lot keys 3.0.0 does not save: market inputs, and figures priced
#: from them.
_DROPPED_LOT_KEYS: Final = (
    "volatility",
    "custom_volatility",
    "volatility_as_of",
    "liquidity",
    "greeks",
    "price",
    "position_value",
)

#: The keys ips.yaml must now carry, printed beside the removed ones.
_NEW_IPS_KEYS: Final = (
    "review.interval_days",
    "review.grace_days",
    "review.override_max_age_days",
    "review.dividend_yield_max_age_days",
    "breach_escalation.decision_needed_after_weeks",
    "breach_escalation.rearm_worsening_pct_of_edge",
    "convexity.cliff_threshold_days",
    "convexity.cliff_review_days",
    "convexity.cliff_urgent_days",
    "triggers.roll_review_buffer",
    "market_environment.vix_label_low_pct",
    "market_environment.vix_label_high_pct",
    "pricing_feed.rate_series",
    "pricing_feed.feed_down_after_sessions",
    "pricing_feed.max_spread_pct",
    "pricing_feed.override_warn_vol_points",
    "market_environment.index_spot_divergence_warn_pct",
)

_EXIT_OK: Final = 0
_EXIT_FAILED: Final = 1


# ── Books ───────────────────────────────────────────────────────────────


def is_book(data: object) -> bool:
    """Whether a JSON file's contents are a saved book, 2.x or 3.0.0."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("positions"), list)
        and (
            isinstance(data.get("market_parameters"), dict)
            or isinstance(data.get("book"), dict)
        )
    )


def _aware(raw: object) -> str | None:
    """Return a stored timestamp with a timezone, reading a naive one as UTC."""
    if raw is None or raw == "":
        return None
    stamp = datetime.fromisoformat(str(raw))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.isoformat()


def _pin(
    pinned: object,
    value: object,
    stamp: object,
    saved_at: object,
) -> dict[str, Any] | None:
    """Turn a 2.x pin flag and its value into a 3.0.0 override, or ``None``.

    Raises:
        ValueError: If it is pinned and no time says when.

    """
    if not pinned:
        return None
    set_at = _aware(stamp) or _aware(saved_at)
    if set_at is None:
        raise ValueError("a pinned value has no stamp and no export time")
    return {"value": value, "set_at": set_at, "reviewed_at": None}


def convert_book(data: dict[str, Any]) -> dict[str, Any]:
    """Return a saved book's contents in the 3.0.0 format.

    Pure: *data* is not changed. A book already in the 3.0.0 format comes
    back equal to itself.

    Raises:
        KeyError: A key every 2.x writer wrote is missing: the file is
            older than 2.x, and is converted with tag v2.0.1 first.
        ValueError: A stored value cannot be read.

    """
    if "market_parameters" not in data:
        return dict(data)
    market = data["market_parameters"]
    saved_at = data["metadata"].get("exported_at")
    positions = []
    for position in data["positions"]:
        lot = {
            key: value
            for key, value in position.items()
            if key not in _DROPPED_LOT_KEYS
        }
        lot["volatility_override"] = _pin(
            position["volatility_override"],
            position["volatility"],
            position["volatility_as_of"],
            saved_at,
        )
        positions.append(lot)
    return {
        "metadata": {**data["metadata"], "version": FORMAT_VERSION},
        "book": {
            "underlying_quantity": market["underlying_quantity"],
            "symbol": market["symbol"],
            "contract_size": market["contract_size"],
            "dividend_yield": {
                "value": market["dividend_yield"],
                "confirmed_at": _aware(market["dividend_yield_as_of"]),
            },
            "spot_override": _pin(
                market["spot_override"],
                market["spot_price"],
                market["spot_as_of"],
                saved_at,
            ),
        },
        "positions": positions,
    }


# ── Position history ────────────────────────────────────────────────────


def _convert_leg_mark(leg: dict[str, Any]) -> dict[str, Any]:
    converted = {
        key: value for key, value in leg.items() if key != "volatility_as_of"
    }
    origin = leg.get("volatility_origin")
    converted["volatility_origin"] = (
        TYPED_ORIGIN if origin is None or origin in _TYPED_BEFORE else origin
    )
    converted["quote_session"] = None
    return converted


def convert_history_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return one history record in schema 2.

    Pure: *record* is not changed. A schema-2 record comes back equal to
    itself.

    Raises:
        ValueError: If it is of neither schema.
        KeyError: A mark has no ``legs``.

    """
    schema = record.get("schema")
    if schema == SCHEMA_VERSION:
        return dict(record)
    if schema != _OLD_SCHEMA:
        raise ValueError(f"history record schema {schema!r} is not 1 or 2")
    converted = {**record, "schema": SCHEMA_VERSION}
    if record.get("record") == "mark":
        converted.pop("spot_as_of", None)
        converted["priced_session"] = None
        converted["sessions_behind"] = None
        converted["legs"] = [_convert_leg_mark(leg) for leg in record["legs"]]
    return converted


def _convert_history_text(text: str) -> str:
    """Return a history file's text in schema 2, line for line.

    Raises:
        ValueError: If a line is unreadable or the file ends mid-line.

    """
    if text and not text.endswith("\n"):
        raise ValueError("the final line is incomplete")
    out: list[str] = []
    changed = False
    for number, line in enumerate(text.split("\n")[:-1], start=1):
        if not line.strip():
            out.append(line)
            continue
        try:
            record = json.loads(line)
            converted = convert_history_record(record)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"line {number}: {exc}") from exc
        if converted == record:
            out.append(line)
            continue
        changed = True
        out.append(json.dumps(converted, separators=(",", ":")))
    return "".join(f"{line}\n" for line in out) if changed else text


# ── Weekly snapshots ────────────────────────────────────────────────────


def convert_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Return a weekly snapshot's contents in the 3.0.0 format.

    Pure: *data* is not changed. A file already converted comes back equal
    to itself.

    Raises:
        KeyError: It is neither a 2.x nor a 3.0.0 snapshot.

    """
    converted = dict(data)
    if "feed_alarm" not in converted:
        old = ("data_quality", "data_quality_alarm")
        missing = [key for key in old if key not in converted]
        if missing:
            raise KeyError(", ".join(missing))
        for key in old:
            del converted[key]
        converted["market_readings_quality"] = None
        converted["feed_alarm"] = None
        # 2.x priced every lot, on a typed value where the feed had none.
        converted["unpriced_lots"] = 0
    if "roll_now_keys" not in converted:
        converted["roll_now_keys"] = _roll_now_keys(
            converted.pop("roll_now_legs")
        )
    # No earlier week recorded how far outside its band a row was (9c.6).
    converted.setdefault("breach_readings", [])
    return converted


def _roll_now_keys(legs: list[str] | None) -> list[str] | None:
    """Convert a snapshot's ROLL NOW legs, named by label, to item keys.

    A label is a type and a strike, which names no one lot, so a week with a
    leg at ROLL NOW cannot be given keys: it becomes ``None`` ("not
    recorded"), which a run does not count for any lot and reports as
    possibly longer. A week with none stays ``[]``: that was recorded, and it
    ends every run.
    """
    if legs is None or legs:
        return None
    return []


# ── The run ─────────────────────────────────────────────────────────────


@dataclass
class _Report:
    """What a run found and did: counts and file names, never values."""

    books: int = 0
    history_files: int = 0
    snapshots: int = 0
    changed: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    yaml_files: list[str] = field(default_factory=list)

    def lines(self, export_dir: Path, *, wrote: bool) -> list[str]:
        out = [
            f"books: {self.books} file(s)",
            f"history files: {self.history_files}",
            f"weekly snapshots: {self.snapshots} file(s)",
            (
                f"{'converted' if wrote else 'would convert'}: "
                f"{len(self.changed)} file(s)"
            ),
        ]
        out.extend(f"  {path.relative_to(export_dir)}" for path in self.changed)
        if self.yaml_files:
            out.append(
                f"not converted: {len(self.yaml_files)} YAML file(s). A book "
                "exported to YAML by 2.x will not import into 3.0.0:",
            )
            out.extend(f"  {name}" for name in self.yaml_files)
        out.extend(f"PROBLEM: {problem}" for problem in self.problems)
        return out


def _json_files(paths: Sequence[Path]) -> list[tuple[Path, object]]:
    """Read every JSON file that parses; the rest are not ours to judge."""
    found = []
    for path in paths:
        try:
            found.append((path, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return found


def _book_paths(export_dir: Path) -> list[Path]:
    """Every saved book directly in the exports directory."""
    return [
        path
        for path, data in _json_files(sorted(export_dir.glob("*.json")))
        if is_book(data)
    ]


def _history_paths(export_dir: Path) -> list[Path]:
    root = export_dir / HISTORY_DIRNAME
    return [
        path
        for path in (root / EVENTS_FILENAME, root / MARKS_FILENAME)
        if path.exists()
    ]


def _snapshot_paths(export_dir: Path) -> list[Path]:
    return sorted((export_dir / _WEEKLY_DIR).glob(_SNAPSHOT_GLOB))


def _convert_json_text(
    convert: Callable[[dict[str, Any]], dict[str, Any]],
) -> Callable[[str], str]:
    """Lift a record converter to a whole JSON file's text."""

    def _convert(text: str) -> str:
        data = json.loads(text)
        converted = convert(data)
        return text if converted == data else json.dumps(converted, indent=2)

    return _convert


def _plan(export_dir: Path) -> tuple[_Report, dict[Path, str]]:
    """Read every file and work out its converted text."""
    report = _Report()
    rewrites: dict[Path, str] = {}
    books = _book_paths(export_dir)
    history = _history_paths(export_dir)
    snapshots = _snapshot_paths(export_dir)
    report.books = len(books)
    report.history_files = len(history)
    report.snapshots = len(snapshots)
    report.yaml_files = sorted(
        path.name
        for pattern in ("*.yaml", "*.yml")
        for path in export_dir.glob(pattern)
    )
    plans: tuple[tuple[list[Path], Callable[[str], str]], ...] = (
        (books, _convert_json_text(convert_book)),
        (history, _convert_history_text),
        (snapshots, _convert_json_text(convert_snapshot)),
    )
    for paths, convert in plans:
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                converted = convert(text)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ) as exc:
                report.problems.append(
                    f"{path.relative_to(export_dir)}: cannot convert "
                    f"({type(exc).__name__}: {exc})",
                )
                continue
            if converted != text:
                report.changed.append(path)
                rewrites[path] = converted
    return report, rewrites


def _back_up(export_dir: Path, paths: Sequence[Path]) -> Path:
    backup = export_dir / BACKUP_DIR_NAME
    for path in paths:
        target = backup / path.relative_to(export_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            # A second run must not replace the original with a converted copy.
            shutil.copy2(path, target)
    return backup


def _rewrite(path: Path, text: str) -> None:
    """Replace *path*'s contents whole: never a half-written file."""
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    shutil.copymode(path, tmp_path)
    tmp_path.replace(path)


def _verify(export_dir: Path) -> list[str]:
    """Load every file with 3.0.0's own readers; return what failed."""
    problems: list[str] = []
    serializer = PortfolioSerializer(export_dir)
    for path in _book_paths(export_dir):
        try:
            # The style only fills a lot saved without one; this checks
            # that the book loads, not how it is priced.
            serializer.import_from_json(
                path,
                default_exercise_style=ExerciseStyle.EUROPEAN,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{path.name}: does not load ({exc})")
    if _history_paths(export_dir):
        try:
            HistoryStore(export_dir / HISTORY_DIRNAME).load()
        except (OSError, ValueError) as exc:
            problems.append(f"history: does not load ({exc})")
    for path in _snapshot_paths(export_dir):
        try:
            WeeklySnapshot.from_json_dict(
                json.loads(path.read_text(encoding="utf-8")),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{path.name}: does not load ({exc!r})")
    return problems


def _ips_lines() -> list[str]:
    """List the ips.yaml changes this release needs; the file is not edited."""
    return [
        "ips.yaml is not edited. Remove or rename these keys where present:",
        *(f"  {key}: {why}" for key, why in REMOVED_KEYS.items()),
        "and make sure it has:",
        *(f"  {key}" for key in _NEW_IPS_KEYS),
        (
            "Then check it: python -m deltadewa.ips_config --check "
            "(docs/RUNBOOK.md §9)."
        ),
    ]


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m deltadewa.upgrade_to_3",
        description=(
            "Convert a 2.x host's saved files to the 3.0.0 formats. A dry "
            "run unless --write is given."
        ),
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=_DEFAULT_EXPORT_DIR,
        help="The exports directory (default: exports).",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Back up, rewrite and then check the files.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Convert, or say what would be converted.

    Returns:
        ``0`` when every file is (or would be) readable by 3.0.0, ``1``
        otherwise.

    """
    args = _parse_args(argv)
    export_dir: Path = args.export_dir
    if not export_dir.is_dir():
        print(f"PROBLEM: no exports directory at {export_dir}")
        return _EXIT_FAILED
    report, rewrites = _plan(export_dir)
    wrote = args.write and not report.problems
    if wrote:
        if rewrites:
            backup = _back_up(export_dir, list(rewrites))
            print(f"backed up {len(rewrites)} file(s) to {backup}")
        for path, converted in rewrites.items():
            _rewrite(path, converted)
        report.problems.extend(_verify(export_dir))
    for line in (*report.lines(export_dir, wrote=wrote), *_ips_lines()):
        print(line)
    if not args.write:
        print("Dry run: nothing was written. Rerun with --write to convert.")
    elif not wrote:
        print("Nothing was written. Fix the problems above and rerun.")
    elif report.problems:
        print(
            f"Converted, but some files do not load. The originals are in "
            f"{export_dir / BACKUP_DIR_NAME}.",
        )
    return _EXIT_FAILED if report.problems else _EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
