r"""Convert a 3.x host's saved files to the 4.0.0 formats, once (CU-5).

4.0.0 requires two things a 3.x file does not hold, and keeps no reader for
the old form. This module adds them and then checks that every file loads.
Run it once on the host, after building 4.0.0 and before the first digest
(RUNBOOK §9, "Upgrading 3.x to 4.0.0"):

    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_4
    docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_4 \
        --write

The first command is a dry run: it prints counts and changes nothing.
``--write`` copies the files it will change into
``<export-dir>/upgrade-backup-4.0.0/`` first, rewrites them, and then loads
every one with 4.0.0's own readers. A converted file is left as it is, so a
second run changes nothing. The output names files and counts, never a
value. A file it cannot convert is reported and nothing is written.

**Books** (``program_state.json`` and every other book in the exports
directory). An override now says why it was set. One saved with no reason
gets ``"not recorded"``. A book with no override is not touched.

**Weekly snapshots** (``reports/weekly/snapshot-*.json``). ``first_as_of``
becomes ``carry_since`` (#555), the day the carry total starts. The old key
named the run that started the total; the total covers the days before that
run too, back to the snapshot before it, or seven days back when there is
none. Each gains ``history_records`` (#445) as ``null``: no 3.x digest
counted the position history's records, so a loss before the first 4.0.0
digest cannot be seen.

A 2.x file is converted first with the script in tag ``v3.0.0``. The
position history needs no change. ``ips.yaml`` needs a ``history:``
section, by hand (RUNBOOK §9).

Delete this module once the host is converted: nothing else imports it.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml

from deltadewa.constants import ExerciseStyle
from deltadewa.persistence import FORMAT_VERSION, PortfolioSerializer
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot, snapshot_dir

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "NOT_RECORDED",
    "convert_book",
    "convert_snapshot",
    "is_book",
    "main",
]

#: The reason given to an override saved before reasons were asked for.
NOT_RECORDED: Final = "not recorded"

_DEFAULT_EXPORT_DIR: Final = Path("exports")
_SNAPSHOT_GLOB: Final = "snapshot-*.json"
BACKUP_DIR_NAME: Final = "upgrade-backup-4.0.0"

#: The days a first run counted: no snapshot before it to measure from.
_FIRST_RUN_DAYS: Final = 7

_EXIT_OK: Final = 0
_EXIT_FAILED: Final = 1


# ── Books ───────────────────────────────────────────────────────────────


def is_book(data: object) -> bool:
    """Whether a file's contents are a saved book, 3.x or 4.0.0."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("positions"), list)
        and isinstance(data.get("book"), dict)
    )


def _needs_reason(pin: object) -> bool:
    return isinstance(pin, dict) and "reason" not in pin


def _with_reason(pin: object) -> object:
    if isinstance(pin, dict) and "reason" not in pin:
        return {**pin, "reason": NOT_RECORDED}
    return pin


def _overrides_without_reason(data: dict[str, Any]) -> int:
    pins = [data["book"].get("spot_override")]
    pins.extend(lot.get("volatility_override") for lot in data["positions"])
    return sum(1 for pin in pins if _needs_reason(pin))


def convert_book(data: dict[str, Any]) -> dict[str, Any]:
    """Return a saved book's contents in the 4.0.0 format.

    Pure: *data* is not changed. A book with no override lacking a reason
    comes back equal to itself.

    Raises:
        KeyError: It is not a 3.x or 4.0.0 book.
        AttributeError: A lot is not a mapping.

    """
    if not _overrides_without_reason(data):
        return dict(data)
    book = dict(data["book"])
    book["spot_override"] = _with_reason(book.get("spot_override"))
    positions = []
    for position in data["positions"]:
        lot = dict(position)
        if _needs_reason(lot.get("volatility_override")):
            lot["volatility_override"] = _with_reason(
                lot["volatility_override"],
            )
        positions.append(lot)
    return {
        **data,
        "metadata": {**data["metadata"], "version": FORMAT_VERSION},
        "book": book,
        "positions": positions,
    }


# ── Weekly snapshots ────────────────────────────────────────────────────


def convert_snapshot(
    data: dict[str, Any],
    weeks: Sequence[date],
) -> dict[str, Any]:
    """Return a weekly snapshot's contents in the 4.0.0 format.

    Pure: *data* is not changed. A file already converted comes back equal
    to itself.

    Args:
        data: The snapshot's contents.
        weeks: The ``as_of`` of every saved snapshot, to find the one before
            the run that started this one's carry total.

    Raises:
        KeyError: It is neither a 3.x nor a 4.0.0 snapshot.
        ValueError: Its ``first_as_of`` is not a date.

    """
    converted = dict(data)
    if "carry_since" not in converted:
        started = date.fromisoformat(converted.pop("first_as_of"))
        earlier = [week for week in weeks if week < started]
        converted["carry_since"] = (
            max(earlier)
            if earlier
            else started - timedelta(days=_FIRST_RUN_DAYS)
        ).isoformat()
    # 9d.3 (#445): no 3.x snapshot counted the history's records.
    converted.setdefault("history_records", None)
    return converted


# ── The run ─────────────────────────────────────────────────────────────


@dataclass
class _Report:
    """What a run found and did: counts and file names, never values."""

    books: int = 0
    overrides: int = 0
    snapshots: int = 0
    changed: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    yaml_files: list[str] = field(default_factory=list)

    def lines(self, export_dir: Path, *, wrote: bool) -> list[str]:
        out = [
            f"books: {self.books} file(s)",
            f"overrides with no reason: {self.overrides}",
            f"weekly snapshots: {self.snapshots} file(s)",
            (
                f"{'converted' if wrote else 'would convert'}: "
                f"{len(self.changed)} file(s)"
            ),
        ]
        out.extend(f"  {path.relative_to(export_dir)}" for path in self.changed)
        if self.yaml_files:
            out.append(
                f"not converted: {len(self.yaml_files)} YAML file(s). Each "
                "holds an override with no reason, and will not import until "
                f"you add one (reason: {NOT_RECORDED}):",
            )
            out.extend(f"  {name}" for name in self.yaml_files)
        out.extend(f"PROBLEM: {problem}" for problem in self.problems)
        return out


def _read_json(path: Path) -> object:
    """Return a JSON file's contents, or ``None``: not ours to judge."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _book_paths(export_dir: Path) -> list[Path]:
    """Every saved book directly in the exports directory."""
    return [
        path
        for path in sorted(export_dir.glob("*.json"))
        if is_book(_read_json(path))
    ]


def _snapshot_paths(export_dir: Path) -> list[Path]:
    return sorted(snapshot_dir(export_dir).glob(_SNAPSHOT_GLOB))


def _weeks(paths: Sequence[Path]) -> list[date]:
    """List the ``as_of`` of every snapshot that states one."""
    weeks = []
    for path in paths:
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        try:
            weeks.append(date.fromisoformat(data["as_of"]))
        except (KeyError, TypeError, ValueError):
            continue
    return weeks


def _yaml_with_unreasoned_override(export_dir: Path) -> list[str]:
    names = []
    for pattern in ("*.yaml", "*.yml"):
        for path in export_dir.glob(pattern):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                if is_book(data) and _overrides_without_reason(data):
                    names.append(path.name)
            except (OSError, ValueError, yaml.YAMLError, AttributeError):
                continue
    return sorted(names)


def _plan(export_dir: Path) -> tuple[_Report, dict[Path, str]]:
    """Read every file and work out its converted text."""
    report = _Report()
    rewrites: dict[Path, str] = {}
    books = _book_paths(export_dir)
    snapshots = _snapshot_paths(export_dir)
    weeks = _weeks(snapshots)
    report.books = len(books)
    report.snapshots = len(snapshots)
    report.yaml_files = _yaml_with_unreasoned_override(export_dir)
    for path in (*books, *snapshots):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if path in books:
                report.overrides += _overrides_without_reason(data)
                converted = convert_book(data)
            else:
                converted = convert_snapshot(data, weeks)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            report.problems.append(
                f"{path.relative_to(export_dir)}: cannot convert "
                f"({type(exc).__name__})",
            )
            continue
        if converted != data:
            report.changed.append(path)
            rewrites[path] = json.dumps(converted, indent=2)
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
    """Load every file with 4.0.0's own readers; return what failed."""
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
            # The kind of error only: its message can quote a value.
            problems.append(
                f"{path.name}: does not load ({type(exc).__name__})",
            )
    for path in _snapshot_paths(export_dir):
        try:
            WeeklySnapshot.from_json_dict(
                json.loads(path.read_text(encoding="utf-8")),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(
                f"{path.name}: does not load ({type(exc).__name__})",
            )
    return problems


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m deltadewa.upgrade_to_4",
        description=(
            "Convert a 3.x host's saved files to the 4.0.0 formats. A dry "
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
        ``0`` when every file is (or would be) readable by 4.0.0, ``1``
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
    for line in report.lines(export_dir, wrote=wrote):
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
