"""The records a quarterly review writes: decisions and the review itself.

Pure records, like :mod:`deltadewa.portfolio.history`. A
:class:`BreachDecision` says what the operator decided about one breached
compliance row, why, and when to look again (the accepted-risk pattern of
SECURITY.md, #245). A :class:`ReviewRecord` says that a review happened and
what it confirmed. Both are appended to ``exports/history/decisions.jsonl``
(:meth:`~deltadewa.history_store.HistoryStore.append_review`) and never
edited: a new decision supersedes an old one by id.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "DECISIONS_SCHEMA_VERSION",
    "BreachChoice",
    "BreachDecision",
    "BreachDirection",
    "DecisionDraft",
    "DecisionSchemaError",
    "ReviewLog",
    "ReviewRecord",
    "ReviewSubmission",
    "decision_record_from_json",
    "new_record_id",
]

#: On-disk version of a line in ``decisions.jsonl``.
DECISIONS_SCHEMA_VERSION: Final = 1


class DecisionSchemaError(ValueError):
    """A stored decision or review is malformed or of an unknown version."""


class BreachChoice(StrEnum):
    """What the operator decided to do about a breach."""

    ACCEPT = "ACCEPT"
    ACT = "ACT"
    AMEND = "AMEND"


class BreachDirection(StrEnum):
    """Which edge of its band a breached row is on."""

    BELOW = "BELOW"
    ABOVE = "ABOVE"


def new_record_id() -> str:
    """Return a fresh, unique id for a decision or a review."""
    return str(uuid.uuid4())


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware, got {value!r}")


def _optional_number(value: object) -> float | None:
    return None if value is None else float(value)  # type: ignore[arg-type]


@dataclass(frozen=True)
class BreachDecision:  # pylint: disable=too-many-instance-attributes  # one field per thing recorded
    """One decision about one breached compliance row.

    Attributes:
        decision_id: Unique id.
        metric: The compliance row's name.
        direction: Which edge the row had broken when it was decided.
        choice: Accept it, act on it, or amend the band.
        decided_at: When (timezone-aware).
        written_by: The writing process's label (#355).
        reason: Why; required.
        revisit_if: What would reopen it; required.
        review_by: The day it lapses unless a review renews it.
        act_by: The operator's own deadline; ``ACT`` only, else ``None``.
        band_at_decision: The row's ``(floor, ceiling)`` then; ``None`` on a
            side the band does not have.
        reading_at_decision: The row's reading then, in the band's units.
        supersedes: The decision this one replaces, or ``None``.

    """

    decision_id: str
    metric: str
    direction: BreachDirection
    choice: BreachChoice
    decided_at: datetime
    written_by: str
    reason: str
    revisit_if: str
    review_by: date
    act_by: date | None
    band_at_decision: tuple[float | None, float | None]
    reading_at_decision: float
    supersedes: str | None = None

    def __post_init__(self) -> None:
        """Refuse a decision that records no reason, or a date amiss."""
        _require_aware(self.decided_at, "decided_at")
        if not self.reason.strip():
            raise ValueError(f"{self.metric}: a decision needs a reason")
        if not self.revisit_if.strip():
            raise ValueError(
                f"{self.metric}: a decision needs a 'revisit if' condition",
            )
        if (self.choice is BreachChoice.ACT) != (self.act_by is not None):
            raise ValueError(
                f"{self.metric}: an act-by date goes with ACT, and only ACT",
            )
        if not math.isfinite(self.reading_at_decision):
            raise ValueError(f"{self.metric}: the reading must be a number")

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe record."""
        return {
            "schema": DECISIONS_SCHEMA_VERSION,
            "record": "decision",
            "decision_id": self.decision_id,
            "metric": self.metric,
            "direction": self.direction.value,
            "choice": self.choice.value,
            "decided_at": self.decided_at.isoformat(),
            "written_by": self.written_by,
            "reason": self.reason,
            "revisit_if": self.revisit_if,
            "review_by": self.review_by.isoformat(),
            "act_by": None if self.act_by is None else self.act_by.isoformat(),
            "band_at_decision": list(self.band_at_decision),
            "reading_at_decision": self.reading_at_decision,
            "supersedes": self.supersedes,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BreachDecision:
        """Deserialize from :meth:`to_json`'s output."""
        floor, ceiling = data["band_at_decision"]
        act_by = data["act_by"]
        return cls(
            decision_id=data["decision_id"],
            metric=data["metric"],
            direction=BreachDirection(data["direction"]),
            choice=BreachChoice(data["choice"]),
            decided_at=datetime.fromisoformat(data["decided_at"]),
            written_by=data["written_by"],
            reason=data["reason"],
            revisit_if=data["revisit_if"],
            review_by=date.fromisoformat(data["review_by"]),
            act_by=None if act_by is None else date.fromisoformat(act_by),
            band_at_decision=(
                _optional_number(floor),
                _optional_number(ceiling),
            ),
            reading_at_decision=float(data["reading_at_decision"]),
            supersedes=data["supersedes"],
        )


@dataclass(frozen=True)
class ReviewRecord:  # pylint: disable=too-many-instance-attributes  # one field per thing recorded
    """That a review was held, and what it confirmed.

    Attributes:
        review_id: Unique id.
        reviewed_at: When (timezone-aware).
        written_by: The writing process's label (#355).
        dividend_before: The dividend yield before, as a fraction.
        dividend_after: The yield confirmed, which may be the same.
        overrides_kept: Keys of the overrides kept.
        overrides_cleared: Keys of the overrides removed.
        decision_ids: The decisions recorded with this review.

    """

    review_id: str
    reviewed_at: datetime
    written_by: str
    dividend_before: float
    dividend_after: float
    overrides_kept: tuple[str, ...] = ()
    overrides_cleared: tuple[str, ...] = ()
    decision_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a naive stamp."""
        _require_aware(self.reviewed_at, "reviewed_at")

    def to_json(self) -> dict[str, Any]:
        """Serialize to a JSON-safe record."""
        return {
            "schema": DECISIONS_SCHEMA_VERSION,
            "record": "review",
            "review_id": self.review_id,
            "reviewed_at": self.reviewed_at.isoformat(),
            "written_by": self.written_by,
            "dividend_before": self.dividend_before,
            "dividend_after": self.dividend_after,
            "overrides_kept": list(self.overrides_kept),
            "overrides_cleared": list(self.overrides_cleared),
            "decision_ids": list(self.decision_ids),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ReviewRecord:
        """Deserialize from :meth:`to_json`'s output."""
        return cls(
            review_id=data["review_id"],
            reviewed_at=datetime.fromisoformat(data["reviewed_at"]),
            written_by=data["written_by"],
            dividend_before=float(data["dividend_before"]),
            dividend_after=float(data["dividend_after"]),
            overrides_kept=tuple(data["overrides_kept"]),
            overrides_cleared=tuple(data["overrides_cleared"]),
            decision_ids=tuple(data["decision_ids"]),
        )


@dataclass(frozen=True)
class DecisionDraft:
    """One choice made on the review form, not yet recorded.

    The row's side, band and reading are what the operator was shown, and
    are what the record keeps; the stamp, the review date and the id are
    given when it is recorded.
    """

    metric: str
    direction: BreachDirection
    choice: BreachChoice
    reason: str
    revisit_if: str
    act_by: date | None
    band: tuple[float | None, float | None]
    reading: float


@dataclass(frozen=True)
class ReviewSubmission:
    """What one confirmed review says.

    Attributes:
        dividend_yield: The yield confirmed, as a fraction.
        keep_overrides: Keys of the overrides to keep (``book.spot`` or
            ``leg.<position_id>.iv``).
        clear_overrides: Keys of the overrides to remove. With the kept
            ones, these must be every active override, so that one pinned
            after the form was drawn is never cleared unseen.
        decisions: The breach decisions made, possibly none.

    """

    dividend_yield: float
    keep_overrides: frozenset[str] = frozenset()
    clear_overrides: frozenset[str] = frozenset()
    decisions: tuple[DecisionDraft, ...] = ()


@dataclass(frozen=True)
class ReviewLog:
    """Every review and decision recorded, in the order they were written."""

    reviews: tuple[ReviewRecord, ...] = ()
    decisions: tuple[BreachDecision, ...] = ()

    @property
    def last_review(self) -> ReviewRecord | None:
        """The most recently written review, or ``None``."""
        return self.reviews[-1] if self.reviews else None

    def standing_decision(self, metric: str) -> BreachDecision | None:
        """Return the newest decision about *metric*, or ``None``."""
        for decision in reversed(self.decisions):
            if decision.metric == metric:
                return decision
        return None


def decision_record_from_json(
    data: object,
) -> ReviewRecord | BreachDecision:
    """Decode one stored line, refusing anything not written as one.

    Raises:
        DecisionSchemaError: If *data* is not a mapping, is of another
            version or type, or is missing or mistyping a field.

    """
    if not isinstance(data, dict):
        raise DecisionSchemaError(
            f"decision record must be a mapping, got {type(data).__name__}",
        )
    if data.get("schema") != DECISIONS_SCHEMA_VERSION:
        raise DecisionSchemaError(
            f"decision record schema {data.get('schema')!r} is not "
            f"{DECISIONS_SCHEMA_VERSION}; refusing to guess",
        )
    kinds: dict[
        str,
        Callable[[dict[str, Any]], ReviewRecord | BreachDecision],
    ] = {
        "review": ReviewRecord.from_json,
        "decision": BreachDecision.from_json,
    }
    decode = kinds.get(str(data.get("record")))
    if decode is None:
        raise DecisionSchemaError(
            f"unknown decision record type {data.get('record')!r}",
        )
    try:
        return decode(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise DecisionSchemaError(f"malformed decision record: {exc}") from exc
