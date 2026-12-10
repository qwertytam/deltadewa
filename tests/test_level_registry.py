"""Every status word has a level and a gloss, and surfaces use no other (9c.5).

Two halves. The first walks the package: a ``StrEnum`` is either classified in
:mod:`deltadewa.analysis.vocabulary`, member by member, or listed there as not
a status word. The second renders ``/monitor``, ``/design`` and the digest for
an invented book, feed up and feed down, and fails on any capitalised word that
is neither a registered one nor a known term.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import deltadewa
from deltadewa.analysis.history_health import HistoryCondition
from deltadewa.analysis.liquidity import OpenInterestGrade, SpreadGrade
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.vocabulary import (
    LEGEND,
    NO_LIMIT,
    NO_WORD,
    NOT_STATUS,
    TERMS,
    VOCABULARY,
    legend_lines,
    level_of,
    say,
    terms_in,
    word_key,
)
from deltadewa.app.legend import word_key_block
from deltadewa.reporting.weekly_report import _footer_facts
from tests.feed_fixtures import FedProvider, make_provider, write_book
from tests.test_queue_surfaces_agree import _Seen, _walk

_PACKAGE = Path(deltadewa.__file__).parent


def _str_enums() -> set[str]:
    """Return the name of every ``StrEnum`` defined in the package."""
    return {
        node.name
        for path in _PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef)
        and any(getattr(base, "id", None) == "StrEnum" for base in node.bases)
    }


class TestEveryStatusHasALevelAndAGloss:
    def test_every_str_enum_is_classified(self) -> None:
        classified = {cls.__name__ for cls in VOCABULARY} | set(NOT_STATUS)

        assert _str_enums() - classified == set()

    def test_nothing_classified_has_gone(self) -> None:
        classified = {cls.__name__ for cls in VOCABULARY} | set(NOT_STATUS)

        assert classified - _str_enums() == set()

    def test_nothing_is_both(self) -> None:
        assert {cls.__name__ for cls in VOCABULARY} & set(NOT_STATUS) == set()

    @pytest.mark.parametrize("enum", VOCABULARY, ids=lambda e: e.__name__)
    def test_every_member_has_a_word(self, enum: type) -> None:
        assert set(VOCABULARY[enum]) == set(enum)
        for member, word in VOCABULARY[enum].items():
            assert word.gloss, member

    def test_the_legend_explains_all_three_levels(self) -> None:
        assert {level for level, _ in LEGEND} == set(Level)
        assert len(legend_lines()) == len(Level)


# ── No surface says a word the registry does not hold ───────────────────

#: Capitalised terms that are not status words: instruments, indices, files,
#: the headline's own spelling of the levels and the alarm, the record words
#: a trade is entered with, and section names in prose.
_TERMS = frozenset(
    {
        "ATM",
        "CALL",
        "CBOE",
        "DGS",
        "DTE",
        "EUROPEAN",
        "AMERICAN",
        "FRED",
        "GBM",
        "IPS",
        "ITM",
        "OTM",
        "PUT",
        "RUNBOOK",
        "SKEW",
        "SPX",
        "SPXW",
        "VII",
        "VIX",
        "VIXCLS",
        "DOWN",
        "FEED",
        "PRICING",
        "NOTHING",
        "THIS",
        "MONETIZATION",
        "ROUTINE",
        "EXPLORATION",
        "PLANNING",
        "BOOK",
        "NET",
    },
)

_CAPITALS = re.compile(r"\b[A-Z]{3,}\b")


def _registered() -> frozenset[str]:
    return frozenset(
        token
        for words in VOCABULARY.values()
        for word in words.values()
        for token in _CAPITALS.findall(word.text)
    )


def _strings(page: object) -> str:
    found: list[str] = []
    for node in _walk(page):
        children = getattr(node, "children", None)
        listed = children if isinstance(children, list) else [children]
        found.extend(child for child in listed if isinstance(child, str))
        for attribute in ("label", "title"):
            value = getattr(node, attribute, None)
            if isinstance(value, str):
                found.append(value)
    return " | ".join(found)


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@pytest.mark.parametrize("feed", ["up", "down"])
def test_no_surface_says_an_unregistered_word(
    tmp_path: Path,
    feed: str,
) -> None:
    write_book(tmp_path)
    seen = _Seen(
        tmp_path,
        make_provider() if feed == "up" else FedProvider(chains={}, rates={}),
    )
    known = _registered() | _TERMS

    for name, text in (
        ("/monitor", _strings(seen.monitor)),
        ("/design", _strings(seen.design)),
        ("digest", seen.digest),
    ):
        assert set(_CAPITALS.findall(text)) - known == set(), name


class TestTheWordKey:
    """A word a table prints is explained somewhere a reader can open."""

    def test_every_printed_word_has_a_row(self) -> None:
        # One row per word, however a table capitalises it.
        listed = {word.casefold() for word, _levels, _meaning in word_key()}

        for enum, words in VOCABULARY.items():
            if enum is Level:
                continue
            for word in words.values():
                if word.text not in {"", NO_WORD}:
                    assert word.text.casefold() in listed, word.text

    def test_both_pages_carry_it_closed(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        seen = _Seen(tmp_path, make_provider())

        for page in (seen.monitor, seen.design):
            (key,) = [
                n
                for n in _walk(page)
                if getattr(n, "className", None) == "word-key"
            ]
            assert not getattr(key, "open", False)


class TestTheTerms:
    """Jargon is glossed once; the page key and the digest share it (#649)."""

    def test_every_term_has_a_gloss_a_reader_can_read(self) -> None:
        assert len({term.word for term in TERMS}) == len(TERMS)
        for term in TERMS:
            assert term.gloss.strip(), term.word

    def test_the_page_key_lists_every_term(self) -> None:
        text = _strings(word_key_block())

        for term in TERMS:
            assert term.word in text, term.word
            assert term.gloss in text, term.word

    def test_the_digest_says_the_same_gloss_for_a_shared_term(self) -> None:
        printed = " ".join(term.word for term in TERMS)

        footer = "\n".join(_footer_facts(printed=printed))

        for term in terms_in(printed):
            assert term.gloss in footer, term.word

    def test_the_digest_explains_only_what_it_printed(self) -> None:
        footer = "\n".join(_footer_facts(printed="Convexity only."))

        assert "Convexity:" in footer
        assert "Vega:" not in footer


@pytest.mark.parametrize("feed", ["up", "down"])
def test_no_surface_says_graded(tmp_path: Path, feed: str) -> None:
    """Found by the 9c.5 field test: a reader does not know the word.

    "Grade" is the program's own name for checking a reading against a policy
    line. A screen says what was checked, or that nothing passes or fails.
    """
    write_book(tmp_path)
    seen = _Seen(
        tmp_path,
        make_provider() if feed == "up" else FedProvider(chains={}, rates={}),
    )

    for name, text in (
        ("/monitor", _strings(seen.monitor)),
        ("/design", _strings(seen.design)),
        ("digest", seen.digest),
        ("word key", " ".join(meaning for _w, _l, meaning in word_key())),
    ):
        assert not re.search(r"(?i)\b(un)?grad(e|ed|es|ing)\b", text), name


class TestOneWordPerState:
    """B10 PR 4: two states of one enum never print as the same word."""

    @pytest.mark.parametrize("enum", VOCABULARY, ids=lambda e: e.__name__)
    def test_no_two_members_share_a_word(self, enum: type) -> None:
        if enum is Level:
            return
        words = [word.text for word in VOCABULARY[enum].values()]
        # A grade that prints nothing is the empty word; the dash is the
        # roll plan's "nothing to do". Neither is a status word.
        said = [text for text in words if text not in {"", NO_WORD}]

        assert len(said) == len(set(said)), enum.__name__

    def test_ungraded_says_something(self) -> None:
        for enum in (SpreadGrade, OpenInterestGrade):
            assert VOCABULARY[enum][enum.UNGRADED].text == NO_LIMIT

    def test_a_history_with_trades_and_no_mark_is_not_a_lost_file(self) -> None:
        assert say(HistoryCondition.NO_MARK) != say(HistoryCondition.LOST)
        assert level_of(HistoryCondition.NO_MARK) is Level.DO


class TestTheWordsAddedForTheColdRead:
    """B10: a gloss a reader depends on is pinned, not only present."""

    def test_fail_says_it_goes_quiet_once_accepted(self) -> None:
        rows = {word: meaning for word, _l, meaning in word_key()}

        assert rows["FAIL"] == "outside policy; once accepted, listed quietly"

    def test_the_feed_alarm_is_in_the_key_as_do_this(self) -> None:
        rows = {word: (levels, meaning) for word, levels, meaning in word_key()}

        levels, meaning = rows["PRICING FEED DOWN"]
        assert levels == (Level.DO,)
        assert "last good close" in meaning
        assert "rate" in meaning
