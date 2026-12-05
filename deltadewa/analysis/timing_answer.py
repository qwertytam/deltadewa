"""The one answer from the market-timing and entry-timing reads (N14).

``/design``'s market environment panel and the digest's §7 both showed the
two side by side, and nothing said which governed when they differed.
Both now print :func:`timing_answer`.
"""

from __future__ import annotations

from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.vocabulary import say

__all__ = ["timing_answer"]


def timing_answer(
    verdict: DecisionVerdict,
    entry_recommendation: str,
    *,
    should_enter: bool,
) -> str:
    """Give one answer from the two timing reads (N14).

    Market timing says **whether** to buy: it weighs what the book already
    holds. Entry timing reads the market alone, so it says only **how**, and
    never overrides the first. Neither speaks for the program as a whole,
    which is the action queue's.

    Args:
        verdict: The market-timing verdict.
        entry_recommendation: :class:`EntryTimingResult`'s recommendation.
        should_enter: Its ``should_enter``.

    Returns:
        Two or three sentences, the same on every surface.

    """
    if entry_recommendation == "INSUFFICIENT_DATA":
        how = "it cannot be said, as a reading is missing"
    else:
        how = entry_recommendation.rstrip(".")
    said = say(verdict)
    if verdict is DecisionVerdict.BUY:
        if should_enter:
            return f"Market timing decides whether: {said}. How to buy: {how}."
        return (
            f"Market timing decides whether: {said}. Entry timing, which "
            "does not know what the book holds, would hold back. Market "
            "timing governs: take from entry timing only how much and how "
            f"fast. It says: {how}."
        )
    if verdict is DecisionVerdict.INSUFFICIENT_DATA:
        return (
            f"Market timing, which decides whether to buy: {said}, so whether "
            "is not known. Entry timing says only how, if a purchase is "
            f"decided: {how}."
        )
    nothing = (
        "it asks for no new purchase"
        if verdict is not DecisionVerdict.MONETIZE
        else "it asks to take gains, not to buy"
    )
    return (
        f"Market timing decides whether: {said}, so {nothing}. Entry timing "
        f"says only how, if a roll or a purchase comes up anyway: {how}."
    )
