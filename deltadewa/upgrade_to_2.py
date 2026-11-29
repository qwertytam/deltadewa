r"""Convert a 1.x host's saved files to the 2.0.0 formats, once (#527).

2.0.0 keeps no reader for an older file format. This module rewrites the
saved files a 1.x host may hold so 2.0.0's strict readers load them, and then
checks that they do. Run it once on the host, after deploying 2.0.0 and
before the first digest (RUNBOOK, "Upgrading 1.x to 2.0.0"):

    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2
    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2 \
        --write

The first command is a dry run: it prints counts and changes nothing.
``--write`` copies the files it will change into
``<export-dir>/upgrade-backup-2.0.0/`` first, rewrites them, and then loads
every one with 2.0.0's own readers. A converted file is left as it is, so a
second run changes nothing. The output names files and counts, never a
value.

**Weekly snapshots** (``reports/weekly/snapshot-*.json``). Each missing key
gets the value 1.x's reader gave it, so a converted file reads exactly as it
did:

- ``data_quality_alarm`` (before #398): true when ``data_quality`` is
  ``STALE``, ``STATIC`` or ``UNAVAILABLE``.
- ``skew_lookback_days`` (before 8c): ``252``, the window every percentile
  was ranked over then.
- ``worst_roll_leg``, ``worst_roll_reason``, ``worst_rally_pct`` and
  ``worst_roll_action``: ``null``.
- ``expired_leg_count``: ``0``. ``rally_status``: ``"UNAVAILABLE"``.
- ``roll_now_legs``: for a 0.10.0 file (it has ``worst_roll_action``), the
  worst leg if its action was ROLL NOW, else none. For an older file,
  ``null``: no action was recorded, and the digest says a run may be longer
  than it shows.
- ``payoff_ratio`` is renamed ``payoff_vs_premium``, the field's own name.

**Books** (``program_state.json`` and every other book in the exports
directory, such as a ``/design`` export). Each missing key gets what 1.x's
reader read, under the name 2.0.0's writer uses:

- ``maturity``, ``strike`` and ``qty`` become ``maturity_date``,
  ``strike_price`` and ``quantity``. A missing quantity is ``1``, a missing
  option type ``CALL``, and an option type is upper-cased.
- ``market_parameters.underlying_quantity`` takes ``risk_metrics``' value
  where it has one, as 1.x did, else ``0``. A missing symbol is ``UNKNOWN``.
- A position with no id gets one now (1.x gave it a new one on every load).
- A leg with no volatility gets the book's. 1.x priced it there too; 2.0.0
  then reads it as the leg's own volatility.
- Missing pins (``spot_override``, ``volatility_override``) and
  ``custom_volatility`` are ``false``. Missing review stamps, entry fields,
  ``structure_id`` and ``liquidity`` are ``null``. Missing ``metadata`` is
  empty.
- ``exercise_style`` is left as it is: a leg without one still takes the
  program's style.

Delete this module once the host is converted: nothing else imports it.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from deltadewa.constants import ExerciseStyle
from deltadewa.persistence import PortfolioSerializer
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "SnapshotKind",
    "convert_book",
    "convert_snapshot",
    "is_book",
    "main",
    "snapshot_kind",
]

_DEFAULT_EXPORT_DIR: Final = Path("exports")
_WEEKLY_DIR: Final = Path("reports") / "weekly"
_SNAPSHOT_GLOB: Final = "snapshot-*.json"
BACKUP_DIR_NAME: Final = "upgrade-backup-2.0.0"

#: The grades 1.x's reader treated as an alarm for a file written before
#: #398 recorded the alarm itself.
_PRE_398_ALARM: Final = frozenset({"STALE", "STATIC", "UNAVAILABLE"})
#: The window every skew percentile was ranked over before 8c (#317).
_PRE_8C_SKEW_WINDOW: Final = 252
_ROLL_NOW: Final = "ROLL NOW"

_OLD_PAYOFF_KEY: Final = "payoff_ratio"
_PAYOFF_KEY: Final = "payoff_vs_premium"

#: Keys added after snapshots were first saved, and what 1.x read for each.
_ADDED_KEYS: Final[dict[str, Any]] = {
    "worst_roll_leg": None,
    "worst_roll_reason": None,
    "expired_leg_count": 0,
    "rally_status": "UNAVAILABLE",
    "worst_rally_pct": None,
    "skew_lookback_days": _PRE_8C_SKEW_WINDOW,
    "worst_roll_action": None,
}

#: Book keys added after books were first saved, and what 1.x read for each.
_MARKET_ADDED: Final[dict[str, Any]] = {
    "symbol": "UNKNOWN",
    "spot_as_of": None,
    "risk_free_rate_as_of": None,
    "dividend_yield_as_of": None,
    "spot_override": False,
}
_POSITION_ADDED: Final[dict[str, Any]] = {
    "custom_volatility": False,
    "volatility_override": False,
    "volatility_as_of": None,
    "liquidity": None,
    "entry_spot": None,
    "entry_date": None,
    "entry_premium": None,
    "structure_id": None,
}
_RENAMED: Final = (
    ("maturity", "maturity_date"),
    ("strike", "strike_price"),
    ("qty", "quantity"),
)

_EXIT_OK: Final = 0
_EXIT_FAILED: Final = 1


class SnapshotKind(StrEnum):
    """Which writer a snapshot file came from, told by the keys it holds."""

    CURRENT = "already 2.0.0"
    V1 = "1.x (has roll_now_legs)"
    V0_10 = "0.10.0 (worst leg's action only)"
    OLDER = "before 0.10.0 (no action recorded)"


def snapshot_kind(data: dict[str, Any]) -> SnapshotKind:
    """Say which writer produced a snapshot file's contents."""
    if _PAYOFF_KEY in data and _OLD_PAYOFF_KEY not in data:
        return SnapshotKind.CURRENT
    if "roll_now_legs" in data:
        return SnapshotKind.V1
    if "worst_roll_action" in data:
        return SnapshotKind.V0_10
    return SnapshotKind.OLDER


def _roll_now_legs(data: dict[str, Any]) -> list[str] | None:
    """Return the legs at ROLL NOW, as 1.x's reader worked them out."""
    if "roll_now_legs" in data:
        recorded = data["roll_now_legs"]
        return None if recorded is None else list(recorded)
    if "worst_roll_action" in data:
        leg = data.get("worst_roll_leg")
        if data["worst_roll_action"] == _ROLL_NOW and leg is not None:
            return [leg]
        return []
    return None


def convert_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Return a snapshot's contents in the 2.0.0 format.

    Pure: *data* is not changed. A file already in the 2.0.0 format comes
    back equal to itself.

    Raises:
        KeyError: A key every writer has always written is missing, so the
            file is not a snapshot this module knows how to convert.

    """
    if snapshot_kind(data) is SnapshotKind.CURRENT:
        return dict(data)
    converted = {
        key: value for key, value in data.items() if key != _OLD_PAYOFF_KEY
    }
    converted[_PAYOFF_KEY] = data[_OLD_PAYOFF_KEY]
    converted.setdefault(
        "data_quality_alarm",
        data["data_quality"] in _PRE_398_ALARM,
    )
    for key, value in _ADDED_KEYS.items():
        converted.setdefault(key, value)
    converted["roll_now_legs"] = _roll_now_legs(data)
    return converted


def is_book(data: object) -> bool:
    """Whether a JSON file's contents are a saved book."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("market_parameters"), dict)
        and isinstance(data.get("positions"), list)
    )


def _convert_position(
    position: dict[str, Any],
    book_volatility: float,
) -> dict[str, Any]:
    converted = dict(position)
    for old, new in _RENAMED:
        if old in converted:
            value = converted.pop(old)
            # 1.x read the current name first, then the old one.
            if converted.get(new) is None:
                converted[new] = value
    converted.setdefault("quantity", 1)
    converted["option_type"] = str(
        converted.get("option_type") or "CALL",
    ).upper()
    if not converted.get("position_id"):
        converted["position_id"] = str(uuid.uuid4())
    if converted.get("volatility") is None:
        converted["volatility"] = book_volatility
    for key, value in _POSITION_ADDED.items():
        converted.setdefault(key, value)
    return converted


def convert_book(data: dict[str, Any]) -> dict[str, Any]:
    """Return a saved book's contents in the 2.0.0 format.

    Pure: *data* is not changed. A book already in the 2.0.0 format comes
    back equal to itself.

    Raises:
        KeyError: A key every writer has always written is missing.

    """
    converted = dict(data)
    market = dict(data["market_parameters"])
    risk = data.get("risk_metrics")
    risk_underlying = (
        risk.get("underlying_quantity") if isinstance(risk, dict) else None
    )
    market["underlying_quantity"] = (
        risk_underlying
        if risk_underlying is not None
        else market.get("underlying_quantity", 0.0)
    )
    for key, value in _MARKET_ADDED.items():
        market.setdefault(key, value)
    converted["market_parameters"] = market
    converted["positions"] = [
        _convert_position(position, market["volatility"])
        for position in data["positions"]
    ]
    converted.setdefault("metadata", {})
    return converted


@dataclass
class _Report:
    """What a run found and did: counts and file names, never values."""

    kinds: dict[SnapshotKind, int] = field(default_factory=dict)
    books: int = 0
    books_to_convert: int = 0
    changed: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def lines(self, *, wrote: bool) -> list[str]:
        out = [
            f"snapshots: {sum(self.kinds.values())} file(s)",
            *(
                f"  {count} {kind.value}"
                for kind, count in self.kinds.items()
                if count
            ),
            (
                f"books: {self.books} file(s), {self.books_to_convert} not "
                "yet in the 2.0.0 format"
            ),
            (
                f"{'converted' if wrote else 'would convert'}: "
                f"{len(self.changed)} file(s)"
            ),
        ]
        out.extend(f"PROBLEM: {problem}" for problem in self.problems)
        return out


def _snapshot_paths(export_dir: Path) -> list[Path]:
    return sorted((export_dir / _WEEKLY_DIR).glob(_SNAPSHOT_GLOB))


def _book_paths(export_dir: Path) -> list[Path]:
    """Every saved book directly in the exports directory."""
    paths = []
    for path in sorted(export_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if is_book(data):
            paths.append(path)
    return paths


def _plan(export_dir: Path) -> tuple[_Report, dict[Path, dict[str, Any]]]:
    """Read every file and work out its converted contents."""
    report = _Report(kinds=dict.fromkeys(SnapshotKind, 0))
    rewrites: dict[Path, dict[str, Any]] = {}
    for path in _book_paths(export_dir):
        data = json.loads(path.read_text(encoding="utf-8"))
        try:
            converted = convert_book(data)
        except (KeyError, TypeError, ValueError) as exc:
            report.problems.append(f"{path.name}: cannot convert ({exc!r})")
            continue
        report.books += 1
        if converted != data:
            report.books_to_convert += 1
            report.changed.append(path)
            rewrites[path] = converted
    for path in _snapshot_paths(export_dir):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            kind = snapshot_kind(data)
            converted = convert_snapshot(data)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            report.problems.append(f"{path.name}: cannot convert ({exc!r})")
            continue
        report.kinds[kind] += 1
        if converted != data:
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


def _verify(export_dir: Path) -> list[str]:
    """Load every file with 2.0.0's own readers; return what failed."""
    problems: list[str] = []
    serializer = PortfolioSerializer(export_dir)
    for path in _book_paths(export_dir):
        try:
            # The style only fills a leg saved without one; this checks
            # that the book loads, not how it is priced.
            serializer.import_from_json(
                path,
                default_exercise_style=ExerciseStyle.EUROPEAN,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{path.name}: does not load ({exc!r})")
    for path in _snapshot_paths(export_dir):
        try:
            WeeklySnapshot.from_json_dict(
                json.loads(path.read_text(encoding="utf-8")),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{path.name}: does not load ({exc!r})")
    return problems


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m deltadewa.upgrade_to_2",
        description=(
            "Convert a 1.x host's saved files to the 2.0.0 formats. A dry "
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
        ``0`` when every file is (or would be) readable by 2.0.0, ``1``
        otherwise.

    """
    args = _parse_args(argv)
    export_dir: Path = args.export_dir
    report, rewrites = _plan(export_dir)
    wrote = args.write and not report.problems
    if wrote:
        if rewrites:
            backup = _back_up(export_dir, list(rewrites))
            print(f"backed up {len(rewrites)} file(s) to {backup}")
        for path, converted in rewrites.items():
            path.write_text(json.dumps(converted, indent=2), encoding="utf-8")
        report.problems.extend(_verify(export_dir))
    for line in report.lines(wrote=wrote):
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
