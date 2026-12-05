"""The IPS compliance rows: the one definition of "in policy" (#298, #433).

A report, a page and the action queue all need to know which banded metrics
are in policy, which are breached and which could not be read. They read it
from the rows defined here, never from a second comparison of a reading to a
band. The rows live in ``analysis/`` rather than ``reporting/`` because the
action queue (``analysis/action_queue.py``) reads them, and ``analysis/``
never imports ``reporting/``.

A row's ``passes`` is ``True`` (in policy), ``False`` (a breach) or ``None``
(**unmeasured**: neither). A breached row also says which way the book would
have to move to fix it: its :class:`HedgeDirection`. That direction is set
where the row's ``passes`` is decided, from the same grade, so the queue
never regrades a reading to find it out (9c.4, B2).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from deltadewa.portfolio.decisions import BreachDirection

__all__ = [
    "ComplianceStanding",
    "HedgeDirection",
    "IpsComplianceRow",
    "IpsComplianceSection",
]


class ComplianceStanding(StrEnum):
    """The IPS compliance section's overall verdict (#433)."""

    PASS = "PASS"  # ruff: ignore[hardcoded-password-string]  # a verdict word, not a credential
    FAIL = "FAIL"
    INCOMPLETE = "INCOMPLETE"


class HedgeDirection(StrEnum):
    """Which way a breached row asks the hedge to move (9c.4, B2).

    ``ADD`` for a reading below its floor (the book is under-hedged or has
    too little vega); ``REDUCE`` for one above its ceiling, or over the carry
    budget. Two rows that point opposite ways cannot both be satisfied by
    one change to the hedge, which is what the queue then says.
    """

    ADD = "ADD"
    REDUCE = "REDUCE"


@dataclass(frozen=True)
class IpsComplianceRow:
    """One row in the IPS compliance summary table.

    Attributes:
        metric: The row's name.
        target: The band or ceiling, as text.
        actual: The reading, as text.
        passes: ``True``, ``False`` or ``None`` (unmeasured).
        action: Recommended remediation when this row fails: ``None``
            exactly when ``passes`` is not True. Set by ``build_ips_compliance``
            from the same ``CostSection``/``ProtectionSection`` fields that
            already decided ``passes``; it explains an already-decided
            failure, it never re-decides one (#307).
        direction: Which way the hedge would have to move to bring a
            breached row back in policy; ``None`` for a row that is in
            policy or unmeasured, and for a breach with no side to name (no
            convexity policy loaded). Set with ``passes``, from the same
            grade (9c.4).
        band_key: The ``ips.yaml`` key of the edge a breached row is beyond,
            which amending the band would change.
        beyond: The edge a breached row is beyond, set only where that does
            not follow from ``direction``: a loss over a ceiling asks the
            hedge to *add* (#547). Read it through :attr:`side`.
        reading: The row's number, in its band's units; ``None`` when it
            could not be taken or there is no band.
        floor: The band's lower edge, or ``None`` when it has none.
        ceiling: The band's upper edge, or ``None`` when it has none.
            ``reading``, ``floor`` and ``ceiling`` are what a recorded
            decision keeps (9c.6): to tell later that the band moved or the
            reading got worse. Nothing grades a row from them.
        remedy: How big a change would clear a breached row, or that this is
            not worked out; ``None`` where there is nothing to size (#556).

    """

    metric: str
    target: str
    actual: str
    passes: bool | None
    action: str | None = None
    direction: HedgeDirection | None = None
    reading: float | None = None
    floor: float | None = None
    ceiling: float | None = None
    band_key: str | None = None
    beyond: BreachDirection | None = None
    remedy: str | None = None

    @property
    def side(self) -> BreachDirection | None:
        """Which edge a breached row is beyond, or ``None``.

        For a band on the hedge itself it is read off :attr:`direction`, so
        it is the same grade: a hedge to reduce is a reading above its
        ceiling, one to add to is below its floor. A row where that does not
        hold says its edge in :attr:`beyond`. Nothing may take two rows'
        sides to mean they ask for opposite changes: that is
        :attr:`direction`'s question.
        """
        if self.beyond is not None:
            return self.beyond
        if self.direction is None:
            return None
        if self.direction is HedgeDirection.REDUCE:
            return BreachDirection.ABOVE
        return BreachDirection.BELOW


@dataclass(frozen=True)
class IpsComplianceSection:
    """IPS compliance summary table.

    A row's ``passes`` is ``True`` (in policy), ``False`` (a breach) or
    ``None`` (**unmeasured**: the reading could not be taken, which is
    neither; #433). The section's verdict has three states for the same
    reason: :attr:`standing` is ``FAIL`` if any row is breached, otherwise
    ``INCOMPLETE`` if any row is unmeasured, otherwise ``PASS``. An
    unmeasured row never turns a PASS into a FAIL, and never lets the
    section read PASS either.

    Attributes:
        rows: One row per compliance metric.
        all_pass: True only when every row passes (so ``False`` for both
            ``FAIL`` and ``INCOMPLETE``; use :attr:`standing` to tell them
            apart).

    """

    rows: tuple[IpsComplianceRow, ...]
    all_pass: bool

    @property
    def failing_metrics(self) -> tuple[str, ...]:
        """The metrics that are breached (not the unmeasured ones)."""
        return tuple(r.metric for r in self.rows if r.passes is False)

    @property
    def unmeasured_metrics(self) -> tuple[str, ...]:
        """The metrics whose reading could not be taken."""
        return tuple(r.metric for r in self.rows if r.passes is None)

    @property
    def standing(self) -> ComplianceStanding:
        """The overall verdict: FAIL on a breach, else INCOMPLETE if unmeasured.

        PASS only when every row is in policy: an unmeasured row never
        reads as a pass.
        """
        if self.failing_metrics:
            return ComplianceStanding.FAIL
        if self.unmeasured_metrics:
            return ComplianceStanding.INCOMPLETE
        return ComplianceStanding.PASS
