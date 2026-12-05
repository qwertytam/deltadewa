"""Market timing says whether to buy; entry timing says only how (N14)."""

from __future__ import annotations

import pytest

from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.timing_answer import timing_answer

_HOW = "Normal accumulation pace"
_HOLD_BACK = "Buy selectively or defer — deep OTM puts expensive vs history"


@pytest.mark.parametrize("verdict", list(DecisionVerdict))
def test_every_answer_names_which_governs_and_gives_the_how(
    verdict: DecisionVerdict,
) -> None:
    said = timing_answer(verdict, _HOW, should_enter=True)

    assert said.startswith("Market timing")
    assert verdict.value.replace("_", " ") in said
    assert said.endswith(f"{_HOW}.")


def test_buy_with_entry_timing_holding_back_says_which_wins() -> None:
    said = timing_answer(
        DecisionVerdict.BUY,
        _HOLD_BACK,
        should_enter=False,
    )

    assert said.startswith("Market timing decides whether: BUY.")
    assert "would hold back" in said
    assert "how much and how fast" in said


@pytest.mark.parametrize(
    ("verdict", "nothing"),
    [
        (DecisionVerdict.MAINTAIN, "asks for no new purchase"),
        (DecisionVerdict.AVOID, "asks for no new purchase"),
        (DecisionVerdict.MONETIZE, "asks to take gains, not to buy"),
    ],
)
def test_an_eager_entry_timing_never_turns_into_a_buy(
    verdict: DecisionVerdict,
    nothing: str,
) -> None:
    said = timing_answer(
        verdict,
        "Accumulate aggressively — protection historically cheap",
        should_enter=True,
    )

    assert nothing in said
    assert "says only how, if a roll or a purchase comes up anyway" in said


def test_a_missing_reading_is_said_in_words() -> None:
    said = timing_answer(
        DecisionVerdict.BUY,
        "INSUFFICIENT_DATA",
        should_enter=False,
    )

    assert "INSUFFICIENT_DATA" not in said
    assert "a reading is missing" in said
