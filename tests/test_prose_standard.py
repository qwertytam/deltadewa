"""The prose standard, checked on the four cold-read states (12a.1).

``docs/style-guide.md`` sets the rules; ``prose-auditor`` grades all of them.
Two are tests, because they can be counted on rendered text without judgement:

* **Say it once** (rule 3): a sentence of six words or more printed twice on
  one surface. A ratchet at the 12a.1 baseline. Each layout PR lowers
  :data:`_REPEATED`; a count that falls fails too, until the table is
  lowered, so it can only move toward zero (the same shape as
  ``tests/test_reader_formats.py``).
* **One word for one thing** (#658): the retired synonyms are not printed.

The surfaces are ``/monitor`` and ``/design`` as built, with every section in
the tree whether open or closed, last Monday's digest (its four zones) and
the full report it links to.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Final

import pytest

from deltadewa.app.pages import design, monitor
from tests import cold_read

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SURFACES: Final = ("monitor", "design", "digest", "report")

#: Extra copies of a repeated sentence, by (state, surface), at 12a.1. Lower it
#: when a layout PR removes a repeat; it never goes up. 12b.1 took
#: ``monitor`` from 3/12/3/3 to 1/10/1/1 (what is left is a table cell two
#: lots share and the feed-down sentences, which 12c.3 and 12e own); 12b.2
#: takes the digest to zero and moves what it repeated to ``report``, the full
#: report it links to (the queue's cards and sections 1 to 7, unchanged in
#: wording); 12c.3 takes ``design``.
_REPEATED: Final[dict[tuple[str, str], int]] = {
    ("healthy", "monitor"): 1,
    ("healthy", "design"): 33,
    ("healthy", "digest"): 0,
    ("healthy", "report"): 6,
    ("down", "monitor"): 10,
    ("down", "design"): 44,
    ("down", "digest"): 0,
    ("down", "report"): 9,
    ("override", "monitor"): 1,
    ("override", "design"): 35,
    ("override", "digest"): 0,
    ("override", "report"): 8,
    ("rolled", "monitor"): 1,
    ("rolled", "design"): 30,
    ("rolled", "digest"): 0,
    ("rolled", "report"): 6,
}

#: The shortest sentence that counts as one (rule 3 is about sentences, not
#: about a label that two panels share).
_MIN_WORDS: Final = 6

#: Words a reader must no longer meet, each now said another way (#658).
_RETIRED: Final = (
    "outside its band",
    "Due by",
    "Due now",
    "due now",
    "weekly email",
    "Protection to buy now",
    "Current book (as held)",
)

_SPLIT = re.compile(r"(?<=[.!?])\s+|\s*\|\s*|\n")


def _strings(node: object) -> Iterator[str]:
    """Yield every string a Dash component tree shows a reader."""
    if node is None:
        return
    if isinstance(node, str):
        yield node
        return
    if isinstance(node, list | tuple):
        for child in node:
            yield from _strings(child)
        return
    for attribute in ("label", "title"):
        value = getattr(node, attribute, None)
        if isinstance(value, str):
            yield value
    yield from _strings(getattr(node, "children", None))


def _sentences(strings: Iterator[str] | list[str]) -> list[str]:
    return [
        part.strip()
        for text in strings
        for part in _SPLIT.split(text)
        if len(part.split()) >= _MIN_WORDS
    ]


def _extra_copies(strings: list[str]) -> int:
    counts = Counter(_sentences(strings))
    return sum(n - 1 for n in counts.values() if n > 1)


@pytest.fixture(params=cold_read.STATES)
def surfaces(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, dict[str, list[str]]]:
    """Build one state and return the text of each surface."""
    name: str = request.param
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    built = cold_read.build(tmp_path / name, name)
    with cold_read.program_day(cold_read.READ_ON):
        text = {
            "monitor": list(_strings(monitor.render(built.app))),
            "design": list(_strings(design.render(built.app))),
        }
    text["digest"] = built.digest.splitlines()
    text["report"] = built.report.splitlines()
    return name, text


def test_every_state_and_surface_has_a_baseline() -> None:
    assert set(_REPEATED) == {
        (state, surface) for state in cold_read.STATES for surface in _SURFACES
    }


@pytest.mark.parametrize("surface", _SURFACES)
def test_no_surface_says_a_sentence_more_often_than_its_baseline(
    surface: str,
    surfaces: tuple[str, dict[str, list[str]]],
) -> None:
    state, text = surfaces

    found = _extra_copies(text[surface])

    assert found == _REPEATED[state, surface], (
        f"{surface} in the {state} state repeats {found} sentences; the "
        "baseline says "
        f"{_REPEATED[state, surface]}. A rise is a new repeat (say it "
        "once: docs/style-guide.md rule 3); a fall means lower _REPEATED."
    )


@pytest.mark.parametrize("surface", _SURFACES)
def test_a_retired_word_is_not_printed(
    surface: str,
    surfaces: tuple[str, dict[str, list[str]]],
) -> None:
    state, text = surfaces
    joined = "\n".join(text[surface])

    found = [word for word in _RETIRED if word in joined]

    assert found == [], f"{surface} ({state}) still says {found}"
