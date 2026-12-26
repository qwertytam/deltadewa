"""Every status word the program says, its level and what it means (9c.5, B3).

Three levels rank everything a reader meets (:class:`Level`): **Do this**,
**Worth a look** and **Nothing needs you**. Detail tables keep their precise
words (``ROLL NOW``, ``INCOMPLETE``, ``CONTANGO``); this module says what each
one is, once, and every surface asks it rather than printing an enum value.

It lives in ``analysis/`` because the weekly digest needs the same words and
legend as the pages, and ``reporting/`` never imports ``app/``.

A word with no level of its own (``level=None``) is a **detail reading**: it
describes something (the term-structure shape, a spread's width, where a
trigger's reading sits in its band) and asks nothing. Whatever it implies for
the program reaches a level through a compliance row or a queue item: the
queue alone says how urgent anything is (#583).

``tests/test_level_registry.py`` fails when a ``StrEnum`` in the package is
neither classified here nor listed in :data:`NOT_STATUS`, so a new status
cannot reach a screen without a level and a gloss.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import (
    ACCEPTED_WORD,
    OUTSIDE_POLICY_WORD,
    BreachState,
)
from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import (
    COULD_NOT_BE_MEASURED,
    NOT_MEASURED,
    ConvexityGrade,
)
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.hedge_triggers import TriggerStatus
from deltadewa.analysis.history_health import HistoryCondition
from deltadewa.analysis.liquidity import OpenInterestGrade, SpreadGrade
from deltadewa.analysis.market_environment import (
    DataQuality,
    HedgeCostVerdict,
    RegimeLabel,
    TermShape,
    VixBand,
)
from deltadewa.analysis.pricing_resolution import (
    FEED_DOWN_WORD,
    NOTHING_CACHED_WORD,
    InputOrigin,
)
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.roll_planner import ROLL_IF_ADDING, RollAction
from deltadewa.analysis.roll_status import RollVerdict
from deltadewa.marketdata import Source
from deltadewa.portfolio.decisions import BreachChoice

if TYPE_CHECKING:
    from enum import StrEnum

    from deltadewa.analysis.roll_status import RollStatusRecord

__all__ = [
    "FEED_DOWN_WORD",
    "LEGEND",
    "NOTHING_CACHED_WORD",
    "NOT_STATUS",
    "NO_WORD",
    "PARTLY_UNMEASURED",
    "TERMS",
    "VOCABULARY",
    "Term",
    "Word",
    "leg_word",
    "legend_lines",
    "level_of",
    "say",
    "terms_in",
    "word_key",
    "words_in",
]

#: What a surface prints when there is nothing to show. "Not measured" is
#: different: it means the program tried and could not.
NO_WORD: Final = "—"

#: What a reading says when ips.yaml sets no line to check it against.
NO_LIMIT: Final = "no limit set"

#: What a roll verdict carries when one of its triggers could not be read.
PARTLY_UNMEASURED: Final = "not fully checked"


@dataclass(frozen=True)
class Word:
    """One word as a reader meets it.

    Attributes:
        text: The word as printed.
        level: What it asks of the reader, or ``None`` for a detail reading
            that asks nothing by itself.
        gloss: What it means, in a clause.

    """

    text: str
    level: Level | None
    gloss: str


#: The one shared legend: the three levels, most urgent first.
LEGEND: Final[tuple[tuple[Level, str], ...]] = (
    (
        Level.DO,
        (
            "something needs a decision or an action, by its date where one "
            "is shown."
        ),
    ),
    (
        Level.LOOK,
        "something changed or is coming due; it can wait.",
    ),
    (
        Level.NOTHING,
        (
            "nothing is asked of you. A breach you accepted is still listed, "
            "and is still outside policy."
        ),
    ),
)

_DO: Final = Level.DO
_LOOK: Final = Level.LOOK
_QUIET: Final = Level.NOTHING

_MARKET_QUALITY: Final[dict[str, Word]] = {
    "LIVE": Word(
        "LIVE",
        _QUIET,
        "a market reading fetched over the network just now",
    ),
    "CACHED": Word(
        "CACHED",
        _QUIET,
        "a market reading fetched earlier, still in its time",
    ),
    "STALE": Word(
        "STALE",
        _LOOK,
        "a market reading kept past its time",
    ),
    "STATIC": Word(
        "STATIC",
        _LOOK,
        "a made-up reading, not from a market",
    ),
}

#: Every status enum, member by member. The word, its level and its gloss.
VOCABULARY: Final[dict[type[StrEnum], dict[StrEnum, Word]]] = {
    Level: {
        member: Word(member.value, member, gloss) for member, gloss in LEGEND
    },
    # Where a breached compliance row stands (9c.6). The row itself still
    # reads FAIL in every one of these.
    BreachState: {
        BreachState.BREACH: Word(
            OUTSIDE_POLICY_WORD,
            _DO,
            "a compliance row's reading is past a line the IPS sets",
        ),
        BreachState.DECISION_NEEDED: Word(
            "Decision needed",
            _DO,
            "a breach has stood long enough, or pulls against another: act, "
            "amend the band or accept it",
        ),
        BreachState.ACCEPTED: Word(
            ACCEPTED_WORD,
            _QUIET,
            f"{OUTSIDE_POLICY_WORD}, and you recorded that you accept it "
            "until the next review is overdue",
        ),
        BreachState.ACTING: Word(
            "act, as you decided",
            _DO,
            f"{OUTSIDE_POLICY_WORD}; you decided to act by the date you "
            "recorded",
        ),
        BreachState.ACT_OVERDUE: Word(
            "past your act-by date",
            _DO,
            f"still {OUTSIDE_POLICY_WORD} after the date you set to act",
        ),
        BreachState.AMENDING: Word(
            "amend, as you decided",
            _DO,
            f"{OUTSIDE_POLICY_WORD} until the change you recorded is made in "
            "ips.yaml",
        ),
    },
    # A choice a reader makes, not a reading: no level of its own.
    BreachChoice: {
        BreachChoice.ACCEPT: Word(
            "Accept",
            None,
            "live with the breach until the next review is overdue",
        ),
        BreachChoice.ACT: Word(
            "Act",
            None,
            "change the hedge by a date you set",
        ),
        BreachChoice.AMEND: Word(
            "Amend",
            None,
            "change the band in ips.yaml, with a written rationale",
        ),
    },
    # A leg's grade, said in words about its triggers. What to do, and how
    # soon, is the roll plan's action and the queue's level (#583).
    RollVerdict: {
        RollVerdict.HOLD: Word(
            "HOLD",
            None,
            "no trigger has fired; one that cannot be measured does not fire",
        ),
        RollVerdict.MONITOR: Word(
            "MONITOR",
            None,
            "near a trigger, or over the convexity band",
        ),
        RollVerdict.REVIEW: Word("REVIEW", None, "a trigger has fired"),
        RollVerdict.ROLL: Word(
            "ROLL",
            None,
            "a trigger is past its roll line",
        ),
        RollVerdict.EXPIRED: Word(
            "EXPIRED",
            _DO,
            "past maturity: record its settlement",
        ),
    },
    RollAction: {
        RollAction.ROLL_NOW: Word("ROLL NOW", _DO, "replace the leg now"),
        RollAction.ROLL_BY: Word(
            "ROLL BY",
            _LOOK,
            "replace the leg by its date; not ROLL NOW until its window can "
            "be traded",
        ),
        RollAction.DELAY: Word(
            "DELAY",
            _LOOK,
            "a roll is warranted but not worth making yet",
        ),
        RollAction.ON_BREACH: Word(
            ROLL_IF_ADDING,
            _QUIET,
            "no roll of its own: roll it only if you decide to add crash "
            "convexity, which is decided once on that breach",
        ),
        RollAction.CHECKED: Word(
            "CHECKED",
            _QUIET,
            "a trigger asked for a check; no roll is needed",
        ),
        RollAction.HOLD: Word(NO_WORD, _QUIET, "nothing to do"),
    },
    ComplianceStanding: {
        ComplianceStanding.PASS: Word("PASS", _QUIET, "inside policy"),
        ComplianceStanding.FAIL: Word(
            "FAIL",
            _DO,
            "outside policy; once accepted, listed quietly",
        ),
        ComplianceStanding.INCOMPLETE: Word(
            "INCOMPLETE",
            _LOOK,
            f"nothing breached, but something {COULD_NOT_BE_MEASURED}",
        ),
    },
    # Detail readings: the compliance row built on a grade carries the
    # level, and a candidate graded "below" asks nothing.
    ConvexityGrade: {
        ConvexityGrade.WITHIN: Word("within", None, "inside the band"),
        ConvexityGrade.BELOW: Word("below", None, "under the band"),
        ConvexityGrade.ABOVE: Word("above", None, "over the band"),
        ConvexityGrade.UNMEASURED: Word(
            NOT_MEASURED,
            None,
            COULD_NOT_BE_MEASURED,
        ),
    },
    # Where a rebalance trigger's reading sits. Its queue item, when it has
    # one, carries the level (#583).
    TriggerStatus: {
        TriggerStatus.OK: Word("inside its band", None, "inside both lines"),
        TriggerStatus.MONITOR: Word(
            "past its inner line",
            None,
            "past the nearer of the trigger's two lines",
        ),
        TriggerStatus.ACTION: Word(
            "past its outer line",
            None,
            "past the further of the trigger's two lines: worth reviewing a "
            "rebalance; not a policy limit",
        ),
        TriggerStatus.UNAVAILABLE: Word(
            NOT_MEASURED,
            None,
            COULD_NOT_BE_MEASURED,
        ),
    },
    DecisionVerdict: {
        DecisionVerdict.MAINTAIN: Word(
            "MAINTAIN",
            _QUIET,
            "market timing: keep what is held",
        ),
        DecisionVerdict.MONETIZE: Word(
            "MONETIZE",
            _LOOK,
            "market timing: there are gains that could be taken",
        ),
        DecisionVerdict.BUY: Word(
            "BUY",
            None,
            "market timing: protection is worth buying now",
        ),
        DecisionVerdict.AVOID: Word(
            "AVOID",
            None,
            "market timing: protection is expensive now",
        ),
        DecisionVerdict.INSUFFICIENT_DATA: Word(
            "INSUFFICIENT DATA",
            _LOOK,
            "market timing could not be judged",
        ),
    },
    EfficiencyVerdict: {
        EfficiencyVerdict.POOR: Word(
            "POOR",
            None,
            "payoff per dollar of carry is under its band",
        ),
        EfficiencyVerdict.ACCEPTABLE: Word(
            "ACCEPTABLE",
            None,
            "payoff per dollar of carry is inside its band",
        ),
        EfficiencyVerdict.ATTRACTIVE: Word(
            "ATTRACTIVE",
            None,
            "payoff per dollar of carry is over its band",
        ),
    },
    RegimeLabel: {
        RegimeLabel.LOW: Word("LOW", None, "skew percentile under its band"),
        RegimeLabel.NORMAL: Word(
            "NORMAL", None, "skew percentile inside its band"
        ),
        RegimeLabel.HIGH: Word("HIGH", None, "skew percentile over its band"),
    },
    VixBand: {
        VixBand.BELOW: Word("below the band", None, "VIX under the IPS band"),
        VixBand.INSIDE: Word(
            "inside the band", None, "VIX inside the IPS band"
        ),
        VixBand.ABOVE: Word("above the band", None, "VIX over the IPS band"),
    },
    TermShape: {
        TermShape.CONTANGO: Word(
            "CONTANGO",
            None,
            "later volatility priced above near",
        ),
        TermShape.FLAT: Word("FLAT", None, "near and later about equal"),
        TermShape.BACKWARDATION: Word(
            "BACKWARDATION",
            None,
            "near volatility priced above later",
        ),
    },
    HedgeCostVerdict: {
        HedgeCostVerdict.CHEAP: Word(
            "CHEAP",
            None,
            "protection costs little: volatility and skew are low and the "
            "term structure slopes up",
        ),
        HedgeCostVerdict.FAIR: Word(
            "FAIR",
            None,
            "neither cheap nor expensive: the readings do not all agree",
        ),
        HedgeCostVerdict.EXPENSIVE: Word(
            "EXPENSIVE",
            None,
            "protection costs a lot: volatility and skew are high and the "
            "term structure is inverted",
        ),
    },
    DataQuality: {
        **{DataQuality(key): word for key, word in _MARKET_QUALITY.items()},
        DataQuality.UNAVAILABLE: Word(
            "UNAVAILABLE",
            _LOOK,
            "the provider returned nothing",
        ),
    },
    Source: {Source(key): word for key, word in _MARKET_QUALITY.items()},
    # Where a price came from: a detail. How old is too old is the feed
    # alarm's to say, so no origin carries a level of its own.
    InputOrigin: {
        InputOrigin.FETCHED: Word("Fetched", None, "from the feed"),
        InputOrigin.LAST_GOOD: Word(
            "Last good",
            None,
            "the last close the feed gave; a mark or PRICING FEED DOWN says "
            "when it is too old",
        ),
        InputOrigin.FILL: Word(
            "From your fill",
            None,
            "never quoted, so solved from its opening price",
        ),
        InputOrigin.OVERRIDE: Word(
            "Override",
            None,
            "a value you set in place of the feed's",
        ),
        InputOrigin.EXPIRED: Word(
            "Expired",
            None,
            "priced at intrinsic value until settled",
        ),
        InputOrigin.UNMEASURED: Word(
            NOT_MEASURED,
            None,
            "nothing can price it",
        ),
    },
    SpreadGrade: {
        SpreadGrade.OK: Word("OK", None, "spread inside the IPS line"),
        SpreadGrade.WIDE: Word("Over limit", None, "spread over the IPS line"),
        SpreadGrade.UNGRADED: Word(
            NO_LIMIT,
            None,
            "the spread is shown, and ips.yaml sets no liquidity line to "
            "check it against",
        ),
    },
    OpenInterestGrade: {
        OpenInterestGrade.OK: Word(
            "OK", None, "open interest meets the minimum"
        ),
        OpenInterestGrade.THIN: Word(
            "Thin", None, "open interest below the minimum"
        ),
        OpenInterestGrade.UNGRADED: Word(
            NO_LIMIT,
            None,
            "the open interest is shown, and ips.yaml sets no liquidity line "
            "to check it against",
        ),
    },
    HistoryCondition: {
        HistoryCondition.UNREADABLE: Word(
            "UNREADABLE",
            _DO,
            "a position-history file cannot be read",
        ),
        HistoryCondition.LOST: Word(
            "LOST",
            _DO,
            "a position-history file holds fewer records than the last weekly "
            "digest counted",
        ),
        HistoryCondition.NO_MARK: Word(
            "NO MARK",
            _DO,
            "trades are recorded and the position history has no weekly mark "
            "at all: its marks file is missing, or it was never started",
        ),
        HistoryCondition.LOSS_UNCHECKED: Word(
            "LOSS UNCHECKED",
            None,
            "no weekly record count to compare with: a lost record would "
            "not be seen",
        ),
        HistoryCondition.DUPLICATE: Word(
            "DUPLICATE",
            _DO,
            "one record is in the position history twice",
        ),
        HistoryCondition.UNEXPLAINED: Word(
            "UNEXPLAINED",
            _DO,
            "the position history does not explain a lot the book holds",
        ),
        HistoryCondition.PERIOD_NOT_RECONCILED: Word(
            "PERIOD NOT RECONCILED",
            None,
            "a past period cannot be tied to statements: said, the files are "
            "not at fault",
        ),
        HistoryCondition.MARK_LATE: Word(
            "MARK LATE",
            _DO,
            "the weekly mark is overdue",
        ),
        HistoryCondition.GAP: Word(
            "GAP",
            None,
            "weeks with no mark, in the past: said, cannot be mended",
        ),
        HistoryCondition.SNAPSHOT_SKIPPED: Word(
            "SNAPSHOT SKIPPED",
            None,
            "a weekly snapshot could not be read: its week counts as not "
            "recorded",
        ),
        HistoryCondition.NOT_STARTED: Word(
            "NOT STARTED",
            _QUIET,
            "the position history has not been started",
        ),
    },
}

#: ``StrEnum`` classes that are not status words, and why. A new enum is
#: either here or in :data:`VOCABULARY`.
NOT_STATUS: Final[dict[str, str]] = {
    "BreachDirection": "internal: the row prints its reading and its band",
    "BreakKind": "internal: the heading a group of reasons is printed under",
    "CloseReason": "recorded by the operator on a trade",
    "Context": "internal: where a sentence's figures are rounded for",
    "CostStatus": "internal: printed as sentences by cost_lines",
    "EditKind": "what a book edit was",
    "EntryKind": "which form an entry came from",
    "ExerciseStyle": "a contract's terms",
    "ExpiryBucketLabel": "internal: the panel prints plain phrases",
    "HedgeAdequacy": "internal: the decision's prose says it",
    "HedgeDirection": "internal: the queue says Add or Reduce",
    "FillKind": "what a trade was",
    "ItemSource": "internal: where a queue item came from",
    "Lapse": "internal: the queue says why in a sentence",
    "LadderSource": "internal: where a ladder's rungs came from",
    "MarkBasis": "how a mark was priced",
    "MatchFlag": "internal: printed as prose by describe_flags",
    "NoticeKind": "internal: how a notice is styled",
    "OptionType": "a contract's terms",
    "OverrideKind": "internal: which input an override replaces",
    "PremiumBasis": "internal: which premium a figure used",
    "RealizedStatus": "internal: printed as sentences",
    "RunStart": "internal: worded by describe_weeks and the queue's run line",
    "Slot": "internal: what a sentence template's blank holds",
    "VolOrigin": "internal: printed as prose by vol_source",
}


def say(member: StrEnum) -> str:
    """Return the word a surface prints for *member*.

    Raises:
        KeyError: If *member*'s enum is not a status enum.

    """
    return VOCABULARY[type(member)][member].text


@dataclass(frozen=True)
class Term:
    """A word of jargon a reader may not know, and what it means here.

    Not a status: it has no level and no member. The page key and the
    digest's footer print the same gloss (#649).

    Attributes:
        word: The term as the key lists it.
        gloss: What it means, in one sentence.
        regex: How a printed string shows it (matched without regard to
            case), for the digest to explain only what it printed.

    """

    word: str
    gloss: str
    regex: str


def _term(word: str, gloss: str, regex: str | None = None) -> Term:
    return Term(
        word,
        gloss,
        regex if regex is not None else rf"\b{re.escape(word)}\b",
    )


#: The jargon the pages and the digest print, glossed once. The first four are
#: the digest's long-standing glossary; the rest were met unexplained (#649).
TERMS: Final[tuple[Term, ...]] = (
    _term(
        "Theta",
        "the ongoing daily cost of holding this hedge in a normal market, "
        "like an insurance premium",
    ),
    _term(
        "Convexity",
        "how much value the hedge itself gains if a crash happens, the "
        "reason it is held",
    ),
    _term(
        "Days and sessions",
        "a day is a calendar day; a session is a trading day, the unit a "
        "price's age is counted in",
        # A count of them: the word on its own is ordinary prose.
        r"\d\s+(?:days?|sessions?)\b",
    ),
    _term(
        "IPS",
        "Investment Policy Statement, this program's own written rules "
        f"behind every {say(ComplianceStanding.PASS)}/"
        f"{say(ComplianceStanding.FAIL)}",
        r"\bIPS\b",
    ),
    _term(
        "Vega",
        "how much a lot's value changes for each point of change in implied "
        "volatility",
    ),
    _term(
        "Gamma",
        "how fast a lot's delta changes as the index moves; it is largest "
        "for a put near the index close to expiry",
    ),
    _term(
        "Delta",
        "how much a lot's value moves for a move in the index; a long put's "
        "is negative",
        # Not "net delta", "delta-ratio" or "delta drift": each is its own.
        r"(?<!net )\bdelta\b(?![- ]ratio)(?!\s+drift)",
    ),
    _term(
        "Net delta",
        "the delta of the whole book, every long and short lot added together",
    ),
    _term(
        "Delta-ratio target",
        "the share of the equity's delta the book keeps after the hedge; "
        "the hedge offsets the rest",
        r"\bdelta[- ]ratio\b",
    ),
    _term(
        "Notional",
        "the value of what the book protects: the base a percentage is a "
        "share of",
    ),
    _term(
        "IV",
        "implied volatility: the volatility an option's price implies, "
        "solved from its quote",
        r"\bIV\b",
    ),
    _term(
        "Chain",
        "the list of every option contract quoted on one day, with its "
        "bid, ask and open interest",
    ),
    _term(
        "Mid",
        "halfway between a quote's bid and ask",
        r"(?<![\w-])mid(?![\w-])",
    ),
    _term(
        "OTM",
        "out of the money: a put whose strike is below the index (a call, "
        "above it)",
        r"\bOTM\b",
    ),
    _term(
        "DTE",
        "days to expiry",
        r"\bDTE\b",
    ),
    _term(
        "Runway",
        "the days left before the nearest long put reaches the high-gamma "
        "window, where its convexity decays quickly",
    ),
    _term(
        "High-gamma window",
        "the last stretch before expiry, where a put's value turns "
        "sharply with the index and its convexity fades",
        r"\bhigh-gamma\b",
    ),
    _term(
        "Roll window",
        "the span before expiry in which the policy asks a leg to be "
        "rolled; it opens on the date shown",
        r"\broll windows?\b",
    ),
    _term(
        "A closed day",
        "a day the market is shut, a weekend or a holiday; a roll window "
        "that opens on one is to be rolled by the last trading day before "
        "it",
        r"\bclosed day\b",
    ),
    _term(
        "Task",
        "something to do that needs no judgment, such as recording a "
        "settlement; a decision is the other kind of item",
        r"\btasks?\b",
    ),
    _term(
        "As held",
        "at the contract count held now for the leg or structure being "
        "rolled, before any resize",
        r"\bas held\b",
    ),
    _term(
        "Covering count",
        "the contract count that covers the crash offset with the other "
        "lots as held",
        r"\bcovering count\b",
    ),
    _term(
        "Weekly mark",
        "the program's record of the book's value at the close of a week, "
        "taken by Monday's digest; the realized cost is what was lost "
        "between two of them",
        r"\bweekly marks?\b",
    ),
    _term(
        "(Nth week)",
        'how many weekly digests in a row have shown an item; "new" '
        "marks its first",
        r"\(\d+(?:st|nd|rd|th) week\)|new this week|new since the last weekly "
        r"digest|new, no weekly digest yet",
    ),
    _term(
        "Tenor",
        "the time left until a contract expires, or the life a new one is "
        "bought with",
    ),
    _term(
        "Tranche",
        "the lots bought together as one layer of the hedge; each has its "
        "own entry, window and roll date",
    ),
    _term(
        "Rung",
        "one put in a ladder: a strike, set by how far out of the money it "
        "is, and its share of the contracts",
    ),
    _term(
        "Gross",
        "before the premium paid is taken off",
    ),
    _term(
        "pp",
        "percentage points: the gap between two percentages",
        r"\bpp\b",
    ),
    _term(
        "Net loss",
        "what the book loses in the IPS crash once the hedge has paid: the "
        "underlying's fall less the hedge's gain",
    ),
    _term(
        "Efficiency",
        "how many times a year's carry the hedge's gain in the IPS crash "
        "is; above the band it is cheap for a book that may be too small, "
        "below it the hedge costs too much for what it pays",
    ),
    _term(
        "Vol shock",
        "the rise in implied volatility assumed alongside a fall in the "
        "index, in volatility points",
    ),
    _term(
        "Crash-skew basis",
        "priced with the volatility skew steepened at the crash, as the "
        "IPS sets it, rather than at today's flat quote",
        r"\bcrash-skew\b",
    ),
    _term(
        "Payoff-vs-premium multiple",
        "the hedge's payoff in the crash divided by the premium paid for it",
        r"\bpayoff-vs-premium\b",
    ),
    _term(
        "GBM",
        "geometric Brownian motion: the random walk the Monte Carlo draws "
        "index paths from",
        r"\bGBM\b",
    ),
    _term(
        "VaR",
        "value at risk: the loss that a stated share of the simulated paths "
        "stay inside",
        r"\bVaR\b",
    ),
    _term(
        "CVaR",
        "the average loss over the simulated paths that end worse than the "
        "VaR line",
        r"\bCVaR\b",
    ),
    _term(
        "VIXCLS",
        "the FRED series for the VIX's daily close",
        r"\bVIXCLS\b",
    ),
    _term(
        "DGS1",
        "the FRED series the IPS names for the book's one rate: by default "
        "the one-year Treasury yield",
        r"\bDGS1\b",
    ),
)


def terms_in(text: str) -> tuple[Term, ...]:
    """Return the :data:`TERMS` that *text* prints, in the table's order."""
    return tuple(
        term for term in TERMS if re.search(term.regex, text, re.IGNORECASE)
    )


def leg_word(record: RollStatusRecord, action: str | None) -> str:
    """Return the one word a surface says of a leg (#583).

    ``EXPIRED`` for a lot to settle, else the roll plan's *action* (from
    ``roll_planner.leg_action_label``), else nothing. A trigger's grade is not
    said: it is not an urgency. A trigger that cannot be read does not fire,
    so the word also says when it rests on less than all of them.
    """
    if record.verdict is RollVerdict.EXPIRED:
        word = say(record.verdict)
    else:
        word = NO_WORD if action is None else action
    if record.partly_unmeasured:
        return f"{word}, {PARTLY_UNMEASURED}"
    return word


def level_of(member: StrEnum) -> Level | None:
    """Return what *member* asks of a reader; ``None`` for a detail word.

    Raises:
        KeyError: If *member*'s enum is not a status enum.

    """
    return VOCABULARY[type(member)][member].level


def word_key() -> tuple[tuple[str, tuple[Level | None, ...], str], ...]:
    """Return every printed word once, with its level and what it means.

    A word two enums share (``OK``, ``MONITOR``) is one row carrying both
    meanings. A word that prints as nothing, or as the dash, has no row, and
    the three levels are the legend's.

    Returns:
        ``(word, levels, meaning)`` rows in alphabetical order.

    """
    spelt: dict[str, str] = {}
    levels: dict[str, dict[Level | None, None]] = {}
    glosses: dict[str, dict[str, None]] = {}
    for enum, words in VOCABULARY.items():
        if enum is Level:
            continue
        for word in words.values():
            if word.text in {"", NO_WORD}:
                continue
            key = word.text.casefold()
            spelt.setdefault(key, word.text)
            levels.setdefault(key, {})[word.level] = None
            glosses.setdefault(key, {})[word.gloss] = None
    # Said after a roll verdict rather than instead of one.
    spelt[PARTLY_UNMEASURED] = PARTLY_UNMEASURED
    levels[PARTLY_UNMEASURED] = {None: None}
    glosses[PARTLY_UNMEASURED] = {
        "one of the leg's triggers could not be read, so what is said of the "
        "leg rests on the others": None,
    }
    # The one freshness alarm: a banner and a headline prefix, not a status
    # of any table row, so the registry has no member for it (B10).
    alarm = FEED_DOWN_WORD
    spelt[alarm.casefold()] = alarm
    levels[alarm.casefold()] = {_DO: None}
    glosses[alarm.casefold()] = {
        "the feed has not delivered a new close or rate inside the policy "
        "limit, or nothing can be priced. The book is still priced on the "
        "last good close, and every verdict says its prices are old": None,
    }
    # ``/health``'s word for a feed series the cache holds nothing of: read
    # from the cache on each request, so it is not the alarm above, which
    # reads the prices the app started with.
    empty = NOTHING_CACHED_WORD
    spelt[empty.casefold()] = empty
    levels[empty.casefold()] = {None: None}
    glosses[empty.casefold()] = {
        "``/health`` finds nothing cached for this series right now; the "
        "alarm reads the prices the app started with, so the two can differ "
        "until the app restarts": None,
    }
    return tuple(
        (spelt[key], tuple(levels[key]), "; or ".join(glosses[key]))
        for key in sorted(spelt)
    )


def words_in(
    text: str,
) -> tuple[tuple[str, tuple[Level | None, ...], str], ...]:
    """Return the :func:`word_key` rows for the words *text* prints.

    A word counts when it appears in *text* as a whole word in the
    registry's own spelling, so a glossary built from it explains what a
    reader met and no more. The longest words are matched first and blanked
    out, so ``ROLL NOW`` does not also say ``ROLL``. A bare lower-case detail
    word (``within``, ``below``) is skipped: it is ordinary prose as often as
    it is a status.
    """
    rows = sorted(word_key(), key=lambda row: len(row[0]), reverse=True)
    remaining = text
    found = []
    for row in rows:
        word, levels, _ = row
        plain = word.islower() and word.isalpha()
        if plain and all(level is None for level in levels):
            continue
        first = word[0]
        lead = f"[{first.upper()}{first}]" if first.islower() else first
        pattern = re.compile(
            rf"(?<![\w-]){lead}{re.escape(word[1:])}(?![\w-])",
        )
        if pattern.search(remaining):
            found.append(row)
            remaining = pattern.sub(" ", remaining)
    return tuple(sorted(found, key=lambda row: row[0].casefold()))


def legend_lines() -> tuple[str, ...]:
    """Return the legend, one line per level: ``Do this — …``."""
    return tuple(f"{level.value} — {meaning}" for level, meaning in LEGEND)
