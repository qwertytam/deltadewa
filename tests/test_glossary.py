"""One glossary: every jargon term lives in ``TERMS``, and matches narrowly.

12a.1 (#658): the pages' word key and the digest footer used to read two
tables (``_TERMS`` and ``TERMS``), and ``TERMS``' patterns matched ordinary
prose. These pin the fold and the patterns, each with a phrase it must match
and one it must leave alone.
"""

from __future__ import annotations

import pytest

from deltadewa.analysis import vocabulary
from deltadewa.analysis.vocabulary import TERMS, terms_in, word_key, words_in

#: ``(term, a phrase it glosses, a phrase it must not gloss)``.
_NARROW = (
    ("Days and sessions", "priced 3 sessions old", "a day trader"),
    ("Days and sessions", "42 days to expiry", "on the day of the roll"),
    ("Delta", "the lot's delta is negative", "the delta-ratio target"),
    ("Delta", "a delta of -0.2", "the net delta of the book"),
    ("Delta", "a delta of -0.2", "see Delta drift"),
    ("Mid", "the mid of the quote", "a mid-way point"),
    ("Weekly mark", "the weekly mark was taken", "a weekly review"),
    ("(Nth week)", "stood since 3 Jan (3rd week)", "in the third week"),
    ("(Nth week)", "Standing since 3 Jan (new this week)", "a new weekly plan"),
    (
        "(Nth week)",
        "(new since the last weekly digest)",
        "the last weekly digest",
    ),
    ("pp", "up 2 pp", "a ppm figure"),
    ("Tenor", "a tenor of 2 years", "a tenorless book"),
    ("Net loss", "the net loss in the crash", "a net gain"),
    ("Efficiency", "Efficiency 4.5\u00d7", "an efficient market"),
)


def _glossed(phrase: str) -> set[str]:
    return {term.word for term in terms_in(phrase)}


class TestOneTable:
    """There is one glossary, and both readers read it."""

    def test_no_second_table_is_left(self) -> None:
        assert not hasattr(vocabulary, "_TERMS")
        assert not hasattr(vocabulary, "_TERM_PATTERNS")

    def test_the_word_key_rows_are_status_words_only(self) -> None:
        rows = {word.casefold() for word, _levels, _meaning in word_key()}

        for term in TERMS:
            assert term.word.casefold() not in rows, term.word

    def test_the_folded_terms_are_in_the_table(self) -> None:
        words = {term.word for term in TERMS}

        assert {"Weekly mark", "(Nth week)"} <= words

    def test_the_footer_glosses_a_term_once(self) -> None:
        printed = "the weekly mark stood (2nd week)"

        found = [term.word for term in terms_in(printed)]
        keyed = [word for word, _l, _m in words_in(printed)]

        assert found == ["Weekly mark", "(Nth week)"]
        assert keyed == []


class TestNarrowPatterns:
    """A term glosses what it names, and not the prose around it."""

    @pytest.mark.parametrize(("term", "matches", "_"), _NARROW)
    def test_it_matches_its_own_phrase(
        self,
        term: str,
        matches: str,
        _: str,
    ) -> None:
        assert term in _glossed(matches)

    @pytest.mark.parametrize(("term", "_", "leaves"), _NARROW)
    def test_it_leaves_other_prose_alone(
        self,
        term: str,
        _: str,
        leaves: str,
    ) -> None:
        assert term not in _glossed(leaves)

    def test_every_term_matches_its_own_name(self) -> None:
        # A pattern that cannot find the word it glosses never explains it.
        for term in TERMS:
            if term.word in {"Days and sessions", "(Nth week)"}:
                continue  # printed as a count, not as the name
            printed = f"the {term.word.lower()} here"
            assert term in terms_in(printed), term.word


class TestTheWordsAColdReaderNamed:
    """#670: each word readers named as not understood has a gloss."""

    @pytest.mark.parametrize(
        "word",
        [
            "Tenor",
            "Tranche",
            "Rung",
            "Gross",
            "pp",
            "Net loss",
            "Vol shock",
            "Crash-skew basis",
            "Payoff-vs-premium multiple",
            "GBM",
            "VaR",
            "CVaR",
            "VIXCLS",
            "DGS1",
            "Covering count",
            "Runway",
        ],
    )
    def test_it_is_glossed(self, word: str) -> None:
        assert word in {term.word for term in TERMS}


class TestRunwayIsTheNearestPut:
    """#673: the word key and the cliff panel measure the same put."""

    def test_the_gloss_says_nearest(self) -> None:
        (runway,) = [term for term in TERMS if term.word == "Runway"]

        assert "nearest long put" in runway.gloss
        assert "longest" not in runway.gloss


#: ``(term, what its gloss must say)``: each term of #670, pinned to its
#: meaning so a rewrite that loses the point fails.
_MEANINGS = (
    ("Tenor", "time left until a contract expires"),
    ("Tranche", "lots bought together"),
    ("Rung", "one put in a ladder"),
    ("Gross", "before the premium paid is taken off"),
    ("Net loss", "once the hedge has paid"),
    ("Vol shock", "implied volatility"),
    ("Crash-skew basis", "skew steepened at the crash"),
    ("GBM", "geometric Brownian motion"),
    ("VaR", "value at risk"),
    ("CVaR", "worse than the VaR line"),
    ("VIXCLS", "daily close"),
    ("DGS1", "one-year Treasury"),
)


class TestEachGlossSaysWhatItMeans:
    """#670: a term is registered with its meaning, not just its name."""

    @pytest.mark.parametrize(("word", "meaning"), _MEANINGS)
    def test_the_gloss_says_it(self, word: str, meaning: str) -> None:
        (term,) = [t for t in TERMS if t.word == word]

        assert meaning in term.gloss

    @pytest.mark.parametrize("member", ["LIVE", "STALE", "STATIC"])
    def test_a_data_state_names_a_reading(self, member: str) -> None:
        """#664: LIVE, STALE and STATIC each say they describe a reading."""
        glosses = [
            word.gloss
            for table in vocabulary.VOCABULARY.values()
            for key, word in table.items()
            if key.name == member
        ]

        assert glosses
        assert all("reading" in gloss for gloss in glosses)


class TestAnOuterLineIsNotALimit:
    """#671: a reader is told why a trigger past its line can wait."""

    def test_the_word_says_so(self) -> None:
        from deltadewa.analysis.hedge_triggers import TriggerStatus
        from deltadewa.analysis.vocabulary import VOCABULARY

        gloss = VOCABULARY[TriggerStatus][TriggerStatus.ACTION].gloss

        assert "not a policy limit" in gloss
