"""The sentence registry: templates are linted without rendering a page.

12a.1, decision 1. A registered template has declared blanks, a length cap
and (when it carries a verdict) the verdict first. Each blank is formatted by
its kind, for a card or for a detail.
"""

from __future__ import annotations

from datetime import date

import pytest

from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.sentences import (
    DATE,
    MAX_WORDS,
    MONEY,
    MULTIPLE,
    PCT,
    PP,
    SENTENCES,
    SPAN,
    VERDICT_WITHIN,
    Context,
    Edged,
    Sentence,
    SlotSpec,
    count,
    fill,
    longest_rendering,
    phrase,
    sentence,
    slots_in,
    verdict_position,
    word,
)
from deltadewa.analysis.vocabulary import say

_DAY = date(2027, 3, 10)


class TestEveryRegisteredTemplate:
    """What the registry guarantees about all of them."""

    @pytest.mark.parametrize("key", SENTENCES)
    def test_the_blanks_are_the_declared_ones(self, key: str) -> None:
        entry = SENTENCES[key]

        assert set(slots_in(entry.text)) == set(entry.slots)
        assert len(slots_in(entry.text)) == len(set(slots_in(entry.text)))

    @pytest.mark.parametrize("key", SENTENCES)
    def test_it_is_not_longer_than_the_cap(self, key: str) -> None:
        assert longest_rendering(SENTENCES[key]) <= MAX_WORDS

    @pytest.mark.parametrize("key", SENTENCES)
    def test_a_verdict_comes_first(self, key: str) -> None:
        position = verdict_position(SENTENCES[key])

        assert position is None or position < VERDICT_WITHIN

    def test_the_key_names_where_it_is_said(self) -> None:
        for key, entry in SENTENCES.items():
            assert entry.key == key
            assert "." in key


class TestTheLintCatchesABadTemplate:
    """The checks above are not vacuous: each fails on a bad template."""

    def test_a_long_template_is_over_the_cap(self) -> None:
        long = Sentence("x.y", " ".join(["word"] * (MAX_WORDS + 1)))

        assert longest_rendering(long) > MAX_WORDS

    def test_a_phrase_counts_at_its_declared_maximum(self) -> None:
        entry = Sentence("x.y", "See {what}.", {"what": phrase(12)})

        assert longest_rendering(entry) == 13

    def test_a_status_word_counts_at_its_longest(self) -> None:
        entry = Sentence("x.y", "{level}.", {"level": word(Level)})

        longest = max(len(say(m).split()) for m in Level)
        assert longest_rendering(entry) == longest

    def test_a_verdict_late_in_the_sentence_is_found(self) -> None:
        late = Sentence(
            "x.y",
            "The carry this year is {level}.",
            {"level": word(Level)},
        )

        position = verdict_position(late)

        assert position is not None
        assert position >= VERDICT_WITHIN

    def test_a_verdict_first_is_found_at_the_start(self) -> None:
        first = Sentence("x.y", "{level}: carry.", {"level": word(Level)})

        assert verdict_position(first) == 0

    def test_a_lone_mark_of_punctuation_is_not_a_word(self) -> None:
        assert longest_rendering(Sentence("x.y", "Decide now .")) == 2


class TestSaying:
    """``sentence`` fills each blank by its kind."""

    def test_a_date_is_said_as_a_reader_reads_it(self) -> None:
        said = sentence("queue.by", context=Context.CARD, date=_DAY)

        assert said == "By 10 Mar 2027."

    def test_a_blank_with_no_value_is_refused(self) -> None:
        with pytest.raises(ValueError, match="blanks"):
            sentence("queue.by", context=Context.CARD)

    def test_an_extra_value_is_refused(self) -> None:
        with pytest.raises(ValueError, match="blanks"):
            sentence("queue.by", context=Context.CARD, date=_DAY, more=1)

    def test_an_unregistered_key_is_refused(self) -> None:
        with pytest.raises(KeyError):
            sentence("no.such", context=Context.CARD)

    def test_a_date_blank_takes_a_date(self) -> None:
        with pytest.raises(TypeError, match="date"):
            sentence("queue.by", context=Context.CARD, date="soon")


def _say(spec: SlotSpec, value: object, context: Context) -> str:
    """Say one blank."""
    return fill(spec, value, context)


class TestRounding:
    """Rule 4: a card rounds to the decision, a detail shows the figure."""

    def test_money_is_compact_on_a_card_and_full_in_a_detail(self) -> None:
        assert _say(MONEY, 1_234_567, Context.CARD) == "$1.23M"
        assert _say(MONEY, 1_234_567, Context.DETAIL) == "$1,234,567"

    def test_a_percent_is_whole_on_a_card(self) -> None:
        assert _say(PCT, 12.34, Context.CARD) == "12%"
        assert _say(PCT, 12.34, Context.DETAIL) == "12.3%"

    def test_a_reading_is_not_rounded_across_its_band_edge(self) -> None:
        shown = _say(PCT, Edged(9.96, 10.0), Context.CARD)

        assert shown == "9.96%"

    def test_a_reading_past_the_edge_rounds_normally(self) -> None:
        assert _say(PCT, Edged(14.2, 10.0), Context.CARD) == "14%"

    def test_a_reading_on_the_edge_is_the_edge(self) -> None:
        assert _say(PCT, Edged(10.0, 10.0), Context.CARD) == "10%"

    def test_a_move_between_percentages_is_in_points(self) -> None:
        assert _say(PP, 1.26, Context.DETAIL) == "+1.3 pp"
        assert _say(PP, -1.26, Context.CARD) == "-1 pp"

    def test_a_multiple_gains_a_place_in_a_detail(self) -> None:
        assert _say(MULTIPLE, 5.987, Context.CARD) == "6.0\u00d7"
        assert _say(MULTIPLE, 5.987, Context.DETAIL) == "5.99\u00d7"

    def test_a_long_span_is_about_so_many_months_on_a_card(self) -> None:
        assert _say(SPAN, 275, Context.CARD) == "about 9 months"
        assert _say(SPAN, 275, Context.DETAIL) == "275 days"
        assert _say(SPAN, 42, Context.CARD) == "42 days"

    def test_a_count_names_what_it_counts(self) -> None:
        assert _say(count("lot"), 1, Context.CARD) == "1 lot"
        assert _say(count("lot"), 5, Context.CARD) == "5 lots"

    def test_a_date_is_the_same_on_both(self) -> None:
        assert _say(DATE, _DAY, Context.CARD) == _say(
            DATE, _DAY, Context.DETAIL
        )


class TestTypedBlanks:
    """A blank holds what its kind says, and nothing else."""

    def test_a_status_word_takes_a_member_not_a_string(self) -> None:
        with pytest.raises(TypeError, match="status word"):
            _say(word(Level), "Do this", Context.CARD)

    def test_a_status_word_of_another_enum_is_refused(self) -> None:
        with pytest.raises(TypeError, match="status word"):
            _say(word(Level), ComplianceStanding.PASS, Context.CARD)

    def test_a_status_word_is_the_registry_word(self) -> None:
        assert _say(word(Level), Level.DO, Context.CARD) == say(Level.DO)

    def test_a_phrase_over_its_maximum_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at most 2 words"):
            _say(phrase(2), "one two three", Context.CARD)

    def test_a_number_blank_refuses_text(self) -> None:
        with pytest.raises(TypeError, match="number"):
            _say(MONEY, "a lot", Context.CARD)

    def test_a_flag_is_not_a_number(self) -> None:
        with pytest.raises(TypeError, match="number"):
            _say(MONEY, True, Context.CARD)
