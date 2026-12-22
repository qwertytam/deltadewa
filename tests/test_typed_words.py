"""A status word is printed through ``say()``, never typed again (B10 PR 4).

``deltadewa/analysis/vocabulary.py`` holds every status word, its level and its
gloss. A second copy of one, typed into a sentence, can drift from the first
and read as a different word. This test walks every string in the package and
fails on a registry word spelt the way the registry spells it, unless the
string is in :data:`_EXCEPTIONS` with the reason it stays.

It covers the words the queue, the origin panel, the header, the verdicts and
the digest print. The roll plan's own words (``ROLL NOW`` and its kin), a
rebalance trigger's grade and a convexity grade are named in prose throughout
the roll planner's explanations and are left (``docs/part-x-coverage.md``,
"The vocabulary registry"). The guard starts at zero outside the table.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import deltadewa
from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.history_health import HistoryCondition
from deltadewa.analysis.liquidity import OpenInterestGrade, SpreadGrade
from deltadewa.analysis.market_environment import (
    DataQuality,
    HedgeCostVerdict,
    RegimeLabel,
    TermShape,
)
from deltadewa.analysis.pricing_resolution import (
    FEED_DOWN_WORD,
    NOTHING_CACHED_WORD,
    InputOrigin,
)
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.vocabulary import (
    NO_LIMIT,
    PARTLY_UNMEASURED,
    VOCABULARY,
    say,
)
from deltadewa.marketdata import Source
from deltadewa.portfolio.decisions import BreachChoice

_PACKAGE = Path(deltadewa.__file__).parent
_REGISTRY = "deltadewa/analysis/vocabulary.py"

#: The enums whose words are guarded.
_GUARDED = (
    BreachState,
    BreachChoice,
    ComplianceStanding,
    DataQuality,
    DecisionVerdict,
    EfficiencyVerdict,
    HedgeCostVerdict,
    HistoryCondition,
    InputOrigin,
    Level,
    OpenInterestGrade,
    RegimeLabel,
    Source,
    SpreadGrade,
    TermShape,
)

#: Words that are other things as well, and stay out of the guarded set.
_NOT_GUARDED = frozenset(
    {"OK", "Accept", "Act", "Amend", "Override", "Expired"}
)


def _guarded_words() -> frozenset[str]:
    """Return the registry words that are multi-word or in capitals."""
    found = {FEED_DOWN_WORD, NOTHING_CACHED_WORD, PARTLY_UNMEASURED, NO_LIMIT}
    for enum in _GUARDED:
        for word in VOCABULARY[enum].values():
            text = word.text
            if text in _NOT_GUARDED or text in {"", "—"}:
                continue
            if " " in text or "," in text or (text.isupper() and len(text) > 2):
                found.add(text)
    return frozenset(found)


@dataclass(frozen=True)
class Site:
    """One string in the package that holds a guarded word."""

    path: str
    word: str


def _pattern(word: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])")


def _skipped_ids(tree: ast.AST) -> set[int]:
    """Return the nodes that are not a printed string.

    Docstrings, and the value on the right of a member of a ``StrEnum`` (the
    enum is where a word's machine value is defined, not where it is printed).
    """
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                skip.add(id(first.value))
        if isinstance(node, ast.ClassDef) and any(
            getattr(base, "id", None) == "StrEnum" for base in node.bases
        ):
            for statement in node.body:
                if isinstance(statement, ast.Assign):
                    skip.update(id(n) for n in ast.walk(statement.value))
    return skip


def _typed_sites(
    source: str,
    path: str,
    words: frozenset[str],
) -> list[Site]:
    """Return each ``(path, word)`` typed in a string of *source*."""
    tree = ast.parse(source)
    skip = _skipped_ids(tree)
    patterns = {word: _pattern(word) for word in words}
    found: dict[tuple[str, str], Site] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
        ):
            for word, pattern in patterns.items():
                if pattern.search(node.value):
                    found[path, word] = Site(path, word)
    return list(found.values())


def _package_sites() -> list[Site]:
    words = _guarded_words()
    sites: list[Site] = []
    for file in sorted(_PACKAGE.rglob("*.py")):
        rel = file.relative_to(_PACKAGE.parent).as_posix()
        if rel == _REGISTRY:
            continue
        sites.extend(_typed_sites(file.read_text(encoding="utf-8"), rel, words))
    return sites


#: Every place a guarded word is typed on purpose, and why. A site not in this
#: table fails the test; an entry that no longer matches a site fails it too.
_EXCEPTIONS: dict[tuple[str, str], str] = {
    (
        "deltadewa/analysis/decision_matrix.py",
        "LIVE",
    ): "an internal gate message naming the qualities that let a verdict "
    "through; the registry imports this module, so it cannot import it back",
    (
        "deltadewa/analysis/decision_matrix.py",
        "CACHED",
    ): "the same gate message as LIVE",
    (
        "deltadewa/analysis/hedge_triggers.py",
        "LOW",
    ): "the console printer's risk label, which no page or digest reads "
    "(dead console code, see test_reader_formats)",
    (
        "deltadewa/analysis/hedge_triggers.py",
        "HIGH",
    ): "the console printer's risk label, as for LOW",
    (
        "deltadewa/analysis/pricing_resolution.py",
        "PRICING FEED DOWN",
    ): "where the alarm's word is defined (FEED_DOWN_WORD); the registry "
    "imports this module and re-exports it",
    (
        "deltadewa/analysis/pricing_resolution.py",
        "NOTHING CACHED",
    ): "where /health's empty-cache word is defined (NOTHING_CACHED_WORD); "
    "the registry imports this module and re-exports it",
    (
        "deltadewa/analysis/pricing_resolution.py",
        "CACHED",
    ): "the last word of NOTHING_CACHED_WORD, which is a different word "
    "from the quality CACHED and is where it is defined",
    (
        "deltadewa/analysis/breach_escalation.py",
        "outside policy",
    ): "where the word is defined (OUTSIDE_POLICY_WORD); breach_text, "
    "queue_sources and the registry import it from here",
    (
        "deltadewa/analysis/convexity_band.py",
        "not measured",
    ): "where the word is defined (NOT_MEASURED); every surface imports it "
    "from here and the registry's words use it",
    (
        "deltadewa/app/pages/design/planning/book_changes.py",
        "not measured",
    ): "a sentence that says realized carry is not measured until a mark "
    "exists: the phrase as plain English, beside no status word",
    (
        "deltadewa/analysis/recommendations.py",
        "BUY",
    ): "the side of an underlying trade (buy or sell shares), not the "
    "market-timing verdict BUY",
    (
        "deltadewa/app/pages/design/planning/ladder_composer.py",
        "FAIL",
    ): "prose that names the compliance word a reader sees beside this "
    "panel, in a caveat about what it means for a ladder",
    (
        "deltadewa/ips_config.py",
        "STALE",
    ): "a configuration error message explaining a zero cache time to the "
    "operator; the registry imports the modules that load this",
    (
        "deltadewa/marketdata/_observation.py",
        "STATIC",
    ): "an exception message about the STATIC source's own invariant, "
    "raised in the data layer below the registry",
    (
        "deltadewa/marketdata/refresh.py",
        "STALE",
    ): "the refresh job's log line and help text, read by the operator in a "
    "log, not on a page or in the digest",
    (
        "deltadewa/marketdata/refresh.py",
        "CACHED",
    ): "the refresh job's help text, as for STALE",
}


def test_no_status_word_is_typed_outside_the_registry() -> None:
    sites = {(site.path, site.word) for site in _package_sites()}

    assert sites - set(_EXCEPTIONS) == set()


def test_every_exception_still_matches_a_site() -> None:
    sites = {(site.path, site.word) for site in _package_sites()}

    assert set(_EXCEPTIONS) - sites == set()


def test_every_exception_says_why() -> None:
    assert all(len(reason) > 20 for reason in _EXCEPTIONS.values())


class TestTheGuardItself:
    """The scan fails a hand-typed copy and passes a printed one."""

    _WORDS = frozenset({"Decision needed", "FAIL", "PRICING FEED DOWN"})

    def test_a_typed_word_is_found(self) -> None:
        source = 'title = f"Decision needed: the hedge {x}"\n'

        sites = _typed_sites(source, "a.py", self._WORDS)

        assert sites == [Site("a.py", "Decision needed")]

    def test_a_word_in_capitals_is_found_whole(self) -> None:
        sites = _typed_sites('x = "row reads FAIL"\n', "a.py", self._WORDS)

        assert [site.word for site in sites] == ["FAIL"]

    def test_a_word_inside_another_word_is_not(self) -> None:
        sites = _typed_sites('x = "FAILURE"\n', "a.py", self._WORDS)

        assert sites == []

    def test_a_say_call_is_not_a_typed_word(self) -> None:
        source = 'x = f"{say(BreachState.DECISION_NEEDED)}: the hedge"\n'

        assert _typed_sites(source, "a.py", self._WORDS) == []

    def test_a_docstring_is_not_printed(self) -> None:
        source = '"""Decision needed."""\n\ndef f() -> None:\n    """FAIL."""\n'

        assert _typed_sites(source, "a.py", self._WORDS) == []

    def test_an_enum_value_is_where_the_word_is_defined(self) -> None:
        source = (
            "class Standing(StrEnum):\n"
            '    """A standing."""\n\n'
            '    FAIL = "FAIL"\n'
        )

        assert _typed_sites(source, "a.py", self._WORDS) == []

    def test_a_word_in_a_formatted_string_is_found(self) -> None:
        sites = _typed_sites(
            'x = f"{n} rows {w}: PRICING FEED DOWN"\n', "a.py", self._WORDS
        )

        assert [site.word for site in sites] == ["PRICING FEED DOWN"]


class TestTheWordsAreStillThose:
    """The guard's set is built from the registry, so it moves with it."""

    def test_the_set_holds_the_words_decision_12_names(self) -> None:
        words = _guarded_words()

        for named in (
            say(BreachState.DECISION_NEEDED),
            say(BreachState.BREACH),
            say(BreachState.ACTING),
            say(BreachState.AMENDING),
            say(BreachState.ACT_OVERDUE),
            say(InputOrigin.LAST_GOOD),
            say(InputOrigin.FILL),
            say(ComplianceStanding.FAIL),
            say(HistoryCondition.NO_MARK),
            FEED_DOWN_WORD,
        ):
            assert named in words

    def test_a_quality_word_is_its_value(self) -> None:
        """``decision_matrix`` prints ``.value``; it cannot import ``say``."""
        for quality in DataQuality:
            assert say(quality) == quality.value
