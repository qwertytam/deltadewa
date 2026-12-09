r"""Convert a 4.x ``ips.yaml`` to the 5.0.0 policy, once (#587).

5.0.0 removes every code default for a policy key and retires the theta cost
bands. A 4.x file that left a key out was running on the code's value, and a
5.0.0 file must say it. This module writes each missing key with the value
4.x ran it on, so the policy the program loads does not move, and removes the
two keys 5.0.0 no longer reads. Run it once on the host, after building 5.0.0
and before the first digest (RUNBOOK §9, "Upgrading 4.x to 5.0.0"):

    docker compose run --rm --no-deps -v "$PWD/config:/app/config" jobs \
        python -m deltadewa.upgrade_to_5
    docker compose run --rm --no-deps -v "$PWD/config:/app/config" jobs \
        python -m deltadewa.upgrade_to_5 --write

The mount matters: the image holds only a baked copy of ``config/``, so
without it the converter edits the container's copy and the host file stays
as it was.

The first command is a dry run: it names the keys it would add and remove and
changes nothing. ``--write`` copies the file to
``<its folder>/upgrade-backup-5.0.0/`` first, edits it as text (so your
comments stay), and then loads it with 5.0.0's own loader. A file already
converted is left as it is, so a second run changes nothing. The output names
keys and counts, never a value. A file it cannot convert is reported and
nothing is written.

It does not choose policy: a key it adds holds the number 4.x used when the
file said nothing, which is not necessarily the number you want. The shipped
``config/ips.example.yaml`` shows a starting point for each, and some differ
(``convexity.skew_steepening`` is ``0.0`` here and ``0.08`` there). Read the
keys it names and set each on purpose.

Delete this module once the host is converted: nothing else imports it.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml

from deltadewa.ips_config import IpsConfigError, load_ips_config

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = ["BACKUP_DIR_NAME", "CannotConvertError", "convert_text", "main"]

_DEFAULT_IPS_PATH: Final = Path("config/ips.yaml")
BACKUP_DIR_NAME: Final = "upgrade-backup-5.0.0"

_EXIT_OK: Final = 0
_EXIT_FAILED: Final = 1

_TOP_LEVEL: Final = re.compile(r"^[^\s#]")
_KEY_LINE: Final = re.compile(r"^(?P<indent>[ \t]+)(?P<key>[A-Za-z_]\w*)\s*:")
_ADDED_NOTE: Final = "# added by upgrade_to_5: the value 4.x ran on"


class CannotConvertError(Exception):
    """The file is not shaped as this converter expects."""


@dataclass
class _Edit:
    """A file's lines, its parsed policy, and what has been done to them."""

    lines: list[str]
    data: dict[str, Any]
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def _section_lines(self, section: str) -> tuple[int, int]:
        """Return the first line after a section's header and its end."""
        header = re.compile(rf"^{re.escape(section)}\s*:\s*(#.*)?$")
        for index, line in enumerate(self.lines):
            if header.match(line):
                end = index + 1
                while end < len(self.lines) and not _TOP_LEVEL.match(
                    self.lines[end],
                ):
                    end += 1
                return index + 1, end
        raise CannotConvertError(
            f"section '{section}' is not written as a block at the top level",
        )

    def _section_keys(self, section: str) -> dict[str, Any]:
        body = self.data.get(section)
        if not isinstance(body, dict):
            raise CannotConvertError(f"section '{section}' is not a mapping")
        return body

    def add(self, section: str, key: str, value: str) -> None:
        """Write ``key: value`` into *section* unless it is already there."""
        if key in self._section_keys(section):
            return
        start, end = self._section_lines(section)
        indent = ""
        last = None
        for index in range(start, end):
            text = self.lines[index]
            match = _KEY_LINE.match(text)
            if match and not indent:
                indent = match["indent"]
            if text.strip() and not text.lstrip().startswith("#"):
                last = index
        if last is None or not indent:
            raise CannotConvertError(
                f"section '{section}' has no key to place '{key}' beside",
            )
        self.lines.insert(last + 1, f"{indent}{key}: {value}  {_ADDED_NOTE}")
        self.added.append(f"{section}.{key}")

    def remove(self, section: str, key: str) -> None:
        """Delete ``key``'s line from *section* if it is there."""
        if key not in self._section_keys(section):
            return
        start, end = self._section_lines(section)
        pattern = re.compile(rf"^[ \t]+{re.escape(key)}\s*:")
        for index in range(start, end):
            if pattern.match(self.lines[index]):
                del self.lines[index]
                self.removed.append(f"{section}.{key}")
                return
        raise CannotConvertError(
            f"'{section}.{key}' is not on a line of its own"
        )


# ── One conversion per key ──────────────────────────────────────────────
#
# Each adds a key 4.x filled from a code default, with that default. The
# numbers are 4.x's own and are written down here because the constants they
# came from are deleted.


def _crash_vol_shock(edit: _Edit) -> None:
    edit.add("convexity", "crash_vol_shock", "0.15")


def _skew_steepening(edit: _Edit) -> None:
    edit.add("convexity", "skew_steepening", "0.0")


def _skew_reference_delta(edit: _Edit) -> None:
    edit.add("convexity", "skew_reference_delta", "0.10")


def _crash_floor_reported(edit: _Edit) -> None:
    edit.add("convexity", "crash_floor_reported", "true")


def _efficiency_min_ratio(edit: _Edit) -> None:
    edit.add("convexity", "efficiency_min_ratio", "3.0")


def _efficiency_max_ratio(edit: _Edit) -> None:
    edit.add("convexity", "efficiency_max_ratio", "6.0")


def _target_delta_ratio_pct(edit: _Edit) -> None:
    edit.add("triggers", "target_delta_ratio_pct", "90.0")


def _expiry_urgent_days(edit: _Edit) -> None:
    edit.add("triggers", "expiry_urgent_days", "7")


def _expiry_soon_days(edit: _Edit) -> None:
    edit.add("triggers", "expiry_soon_days", "21")


def _gamma_drift_moderate_pct(edit: _Edit) -> None:
    edit.add("triggers", "gamma_drift_moderate_pct", "2.0")


def _gamma_drift_high_pct(edit: _Edit) -> None:
    edit.add("triggers", "gamma_drift_high_pct", "5.0")


def _theta_cost_excellent_pct(edit: _Edit) -> None:
    edit.remove("triggers", "theta_cost_excellent_pct")


def _theta_cost_acceptable_pct(edit: _Edit) -> None:
    edit.remove("triggers", "theta_cost_acceptable_pct")


_CONVERSIONS: Final[tuple[Callable[[_Edit], None], ...]] = (
    _crash_vol_shock,
    _skew_steepening,
    _skew_reference_delta,
    _crash_floor_reported,
    _efficiency_min_ratio,
    _efficiency_max_ratio,
    _target_delta_ratio_pct,
    _expiry_urgent_days,
    _expiry_soon_days,
    _gamma_drift_moderate_pct,
    _gamma_drift_high_pct,
    _theta_cost_excellent_pct,
    _theta_cost_acceptable_pct,
)


@dataclass(frozen=True)
class Converted:
    """What converting a file's text did: the new text and the keys touched."""

    text: str
    added: tuple[str, ...]
    removed: tuple[str, ...]


def convert_text(text: str) -> Converted:
    """Return an ``ips.yaml``'s text in the 5.0.0 form.

    Pure. A file already converted comes back equal to itself.

    Raises:
        CannotConvertError: The file is not a mapping, or a section is not a
            block the converter can place a key in.
        yaml.YAMLError: The file is not YAML.

    """
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise CannotConvertError("the file is not a mapping")
    edit = _Edit(lines=text.split("\n"), data=data)
    for convert in _CONVERSIONS:
        convert(edit)
    return Converted(
        text="\n".join(edit.lines),
        added=tuple(edit.added),
        removed=tuple(edit.removed),
    )


def _verify(path: Path) -> list[str]:
    """Load the file with 5.0.0's own loader; return what failed."""
    try:
        load_ips_config(path)
    except (IpsConfigError, OSError, ValueError) as exc:
        # The kind only: its message can quote a policy value.
        return [
            (
                f"{path.name}: does not load ({type(exc).__name__}); run "
                f"`python -m deltadewa.ips_config --check {path}` to read why"
            ),
        ]
    return []


def _back_up(path: Path) -> Path:
    backup = path.parent / BACKUP_DIR_NAME / path.name
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        # A second run must not replace the original with a converted copy.
        shutil.copy2(path, backup)
    return backup


def _rewrite(path: Path, text: str) -> None:
    """Replace *path*'s contents whole: never a half-written file."""
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    shutil.copymode(path, tmp_path)
    tmp_path.replace(path)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m deltadewa.upgrade_to_5",
        description=(
            "Convert a 4.x ips.yaml to the 5.0.0 policy. A dry run unless "
            "--write is given."
        ),
    )
    parser.add_argument(
        "--ips",
        type=Path,
        default=_DEFAULT_IPS_PATH,
        help=f"The policy file (default: {_DEFAULT_IPS_PATH}).",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Back up, rewrite and then load the file.",
    )
    return parser.parse_args(argv)


def _say(label: str, keys: Sequence[str]) -> None:
    print(f"{label}: {len(keys)} key(s)")
    for key in keys:
        print(f"  {key}")


def main(argv: Sequence[str] | None = None) -> int:
    """Convert, or say what would be converted.

    Returns:
        ``0`` when the file is (or would be) readable by 5.0.0, ``1``
        otherwise.

    """
    args = _parse_args(argv)
    path: Path = args.ips
    try:
        text = path.read_text(encoding="utf-8")
        converted = convert_text(text)
    except (OSError, yaml.YAMLError, CannotConvertError) as exc:
        kind = (
            str(exc)
            if isinstance(exc, CannotConvertError)
            else type(exc).__name__
        )
        print(f"PROBLEM: {path.name}: cannot convert ({kind})")
        print("Nothing was written. Fix the problem above and rerun.")
        return _EXIT_FAILED
    _say("keys added" if args.write else "keys to add", converted.added)
    _say(
        "keys removed" if args.write else "keys to remove",
        converted.removed,
    )
    if converted.text == text:
        print("Nothing to convert: the file is already in the 5.0.0 form.")
    if not args.write:
        print("Dry run: nothing was written. Rerun with --write to convert.")
        return _EXIT_OK
    if converted.text != text:
        try:
            backup = _back_up(path)
            print(f"backed up the file to {backup}")
            _rewrite(path, converted.text)
        except OSError as exc:
            print(f"PROBLEM: {path.name}: cannot write ({type(exc).__name__})")
            print(
                "Nothing was converted. Check that the folder is writable "
                "by the app's user (RUNBOOK §1).",
            )
            return _EXIT_FAILED
    problems = _verify(path)
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if problems:
        print(
            "Converted, but the file does not load. The original is in "
            f"{path.parent / BACKUP_DIR_NAME}.",
        )
    return _EXIT_FAILED if problems else _EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
