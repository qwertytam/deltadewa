"""When the quarterly review falls due (9c.6, B7).

One rule, read by the action queue and by the decision a review records: a
review falls due ``review.interval_days`` after the last one, is Worth a look
for ``review.grace_days``, and is Do this after that. A breach decision
recorded at a review lapses on that same later day (:func:`review_by`), unless
a later review renews it.

Pure: the program's day is passed in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from deltadewa.analysis.queue_items import Level

if TYPE_CHECKING:
    from datetime import date

    from deltadewa.ips_config import IpsReview
    from deltadewa.portfolio.decisions import ReviewLog

__all__ = ["ReviewStatus", "review_by", "review_status"]


@dataclass(frozen=True)
class ReviewStatus:
    """Where the quarterly review stands.

    Attributes:
        last: The day of the last recorded review, or ``None`` if none ever.
        due: The day the next one falls due, or ``None`` with none recorded.
        overdue_after: The last day it can be done without being overdue.
        level: What it asks today.

    """

    last: date | None
    due: date | None
    overdue_after: date | None
    level: Level


def review_by(held_on: date, review: IpsReview) -> date:
    """Return the day by which the review after one held *held_on* is due."""
    return held_on + timedelta(days=review.interval_days + review.grace_days)


def review_status(
    log: ReviewLog,
    review: IpsReview,
    *,
    as_of: date,
) -> ReviewStatus:
    """Say whether the quarterly review is done, due or overdue on *as_of*.

    With no review ever recorded it is Do this: nothing has been confirmed.
    """
    last = log.last_review
    if last is None:
        return ReviewStatus(None, None, None, Level.DO)
    held = last.reviewed_at.date()
    due = held + timedelta(days=review.interval_days)
    overdue_after = review_by(held, review)
    if as_of < due:
        level = Level.NOTHING
    elif as_of <= overdue_after:
        level = Level.LOOK
    else:
        level = Level.DO
    return ReviewStatus(held, due, overdue_after, level)
