"""Weekly comparison baseline for the M2.6 digest — persisted, diffable.

A tail hedge moves slowly: 52 near-identical program reports would train an
operator to stop reading them. ``WeeklySnapshot`` is the small, JSON-
serializable subset of a ``ProgramReport`` (plus the verdicts a report
doesn't carry — decision and roll) that this week's run compares against
last week's, so the digest can lead with what changed rather than repeat
the whole report.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.hedge_triggers import TriggerStatus
from deltadewa.analysis.market_environment import describe_lookback
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.runs import SkippedSnapshot
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    format_count,
    format_ordinal_percentile,
    format_pct,
    format_pp,
    format_vix_level,
    format_vol_points,
)
from deltadewa.history_store import HistoryRecords

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from enum import StrEnum

    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.reporting.program_report import ProgramReport

# Noise floors: a move smaller than these is real but not worth a line in
# a digest an operator is meant to actually read every week.
#
# Presentation constants, deliberately not IPS keys (#474): they decide only
# which changes get a line in the digest's "What changed" section. None of
# them makes a queue item, a compliance row or a verdict, so none of them is
# policy about the book.
_CONVEXITY_MATERIAL_MOVE_PP: Final[float] = 0.5
_VIX_MATERIAL_MOVE_PTS: Final[float] = 3.0
_CARRY_MATERIAL_MOVE_REL: Final[float] = 0.05
_SKEW_MATERIAL_MOVE_FRACTION: Final[float] = 0.10
_NO_PLAN_ACTION: Final = "no plan action"


@dataclass(frozen=True)
class WeeklySnapshot:  # pylint: disable=too-many-instance-attributes  # one field per persisted key
    """One week's comparison baseline.

    Attributes:
        as_of: The report date this snapshot was taken for.
        carry_since: Where ``cumulative_carry_cost`` starts (#555): the day
            the first integrated week began, which is before the ``as_of``
            of the snapshot that integrated it. Carried forward on every run
            until a week with a lot unpriced, after which the total starts
            again.
        market_readings_quality: ``MarketContextSection.
            market_readings_quality``: the grade of the VIX, term-structure
            and SKEW readings. ``None`` on a snapshot converted from 2.x,
            which did not record it.
        feed_alarm: Whether PRICING FEED DOWN was showing. ``None`` on a
            snapshot converted from 2.x, whose alarm followed another rule.
        carry_pct_of_notional: ``CostSection.carry_pct_of_notional``.
        within_budget: ``CostSection.within_budget``.
        convexity_pct: ``ProtectionSection.convexity_pct``.
        payoff_vs_premium: ``ProtectionSection.payoff_vs_premium`` (see
            ``analysis.crash_payoff``'s module docstring for the name).
        meets_target: ``ProtectionSection.meets_target``.
        vix: ``MarketContextSection.vix``.
        skew_percentile: ``MarketContextSection.skew_percentile`` (0-1
            fraction).
        skew_lookback_days: The session window ``skew_percentile`` was
            ranked over (#317). Two weeks ranked over different windows
            are not comparable, so the week-over-week diff reports the
            window change instead of a move. ``None`` when the market feed
            gave no percentile.
        regime_label: ``MarketContextSection.regime_label``.
        hedge_cost_verdict: ``MarketContextSection.hedge_cost_verdict``.
        decision_verdict: ``DecisionResult.verdict`` — not part of
            ``ProgramReport``, computed separately by the caller.
        worst_roll_verdict: The worst ``RollVerdict`` across every
            position's ``RollStatusRecord`` (HOLD < MONITOR < REVIEW <
            ROLL), or, when no leg has one, the reason in words: ``"no
            positions"``, ``"all legs expired"`` (#373), or
            ``"nothing priced"``.
            The **only** roll field that is diffed week over week.
        worst_roll_leg: Which leg earned ``worst_roll_verdict``, e.g.
            ``"PUT 4150"`` — ``None`` when there is none (#374).
        worst_roll_reason: That leg's plain-language trigger reason.
            ``None`` when there is no worst leg (#374).
        worst_roll_action: The roll plan's action for that leg, in the
            plan's own words (``"ROLL BY 2026-10-23"``, ``"ROLL NOW"``), or
            ``None`` when there is no worst leg or the plan makes no
            recommendation for it (#461).

            These three are carried for *rendering* and deliberately **not**
            diffed. ``worst_roll_reason`` embeds a live day count, so
            diffing it would fire a threshold crossing every single week as
            the clock ticks — a phantom change on a book that had not
            moved. The verdict word is the thing that genuinely crosses;
            these two explain it.
        roll_now_keys: The item key (``analysis.runs.roll_key``) of every
            roll whose plan action is ROLL NOW, and beside a structure's the
            key of each of its lots (#571); ``()`` when none is; ``None``
            when no action was recorded (a digest assembled without the IPS,
            which decides none, or a snapshot converted from before the keys
            were kept, which can say only that *some* leg was at ROLL NOW).
            A key names a structure or a leg, so two expiries at one strike
            are two keys; the worst leg alone cannot say this (#472).
        rally_status: The book-level handbook Rule 2 reading
            (``OK``/``MONITOR``/``ACTION``/``UNAVAILABLE``) — diffed as a
            crossing (#297).
        worst_rally_pct: The most-rallied long put's move since its own
            entry spot, carried for rendering and reported as a material
            move rather than a crossing. ``None`` when no long put has a
            recorded entry spot — unavailable, not zero.
        expired_leg_count: How many legs are already past maturity
            (#373). Diffed as a **crossing**, not a material move: an
            expired leg is excluded from ``worst_roll_verdict``, so
            without this a book whose only live leg expires would report
            ``ROLL`` to ``all legs expired`` and read as though the problem
            resolved itself. The two lines together tell the truth.
        ips_compliance_all_pass: ``IpsComplianceSection.all_pass``.
        ips_compliance_rows: ``(metric, passes)`` per compliance row, where
            ``passes`` is ``None`` for an unmeasured reading (#433), in
            report order.
        breach_readings: ``(metric, side, reading)`` per breached row with
            a side to name: ``"BELOW"`` or ``"ABOVE"`` its band. What a
            recorded breach decision is re-checked against each week (9c.6).
        premium_paid_point_in_time: ``ProtectionSection.premium_paid`` —
            the *current* book's cost basis, a stock, not a flow. Shown for
            context only; never summed across snapshots (a roll would show
            as a jump, not an accumulation — see ``cumulative_carry_cost``
            for the genuine flow this digest tracks instead).
        unpriced_lots: How many held lots nothing priced that week. No
            roll verdict is given for one, so neither ``worst_roll_verdict``
            nor ``roll_now_keys`` could see it.
        cumulative_carry_cost: Running dollar total of carry (theta) cost
            consumed since ``carry_since`` — a genuine flow, integrated
            week over week from ``CostSection.total_theta_annual``.
        history_records: How many records each position-history file held
            when the digest ran (9d.3, #445), so a file that later holds
            fewer is seen to have lost some. ``None`` when there was no
            history to count, or in a snapshot written before 4.0.0.

    """

    as_of: date
    carry_since: date
    market_readings_quality: str | None
    feed_alarm: bool | None
    carry_pct_of_notional: float
    within_budget: bool | None
    convexity_pct: float | None
    payoff_vs_premium: float | None
    meets_target: bool | None
    vix: float | None
    skew_percentile: float | None
    regime_label: str | None
    hedge_cost_verdict: str | None
    decision_verdict: str
    worst_roll_verdict: str
    worst_roll_leg: str | None
    worst_roll_reason: str | None
    expired_leg_count: int
    rally_status: str
    worst_rally_pct: float | None
    ips_compliance_all_pass: bool
    ips_compliance_rows: tuple[tuple[str, bool | None], ...]
    premium_paid_point_in_time: float
    cumulative_carry_cost: float
    skew_lookback_days: int | None
    worst_roll_action: str | None
    roll_now_keys: tuple[str, ...] | None
    unpriced_lots: int
    breach_readings: tuple[tuple[str, str, float], ...] = ()
    history_records: HistoryRecords | None = None

    def to_json_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict (dates as ISO strings).

        Every key is the field's own name, and every field is written.
        """
        return {
            "as_of": self.as_of.isoformat(),
            "carry_since": self.carry_since.isoformat(),
            "market_readings_quality": self.market_readings_quality,
            "feed_alarm": self.feed_alarm,
            "carry_pct_of_notional": self.carry_pct_of_notional,
            "within_budget": self.within_budget,
            "convexity_pct": self.convexity_pct,
            "payoff_vs_premium": self.payoff_vs_premium,
            "meets_target": self.meets_target,
            "vix": self.vix,
            "skew_percentile": self.skew_percentile,
            "regime_label": self.regime_label,
            "hedge_cost_verdict": self.hedge_cost_verdict,
            "decision_verdict": self.decision_verdict,
            "worst_roll_verdict": self.worst_roll_verdict,
            "worst_roll_leg": self.worst_roll_leg,
            "worst_roll_reason": self.worst_roll_reason,
            "expired_leg_count": self.expired_leg_count,
            "rally_status": self.rally_status,
            "worst_rally_pct": self.worst_rally_pct,
            "ips_compliance_all_pass": self.ips_compliance_all_pass,
            "ips_compliance_rows": [
                list(row) for row in self.ips_compliance_rows
            ],
            "premium_paid_point_in_time": self.premium_paid_point_in_time,
            "cumulative_carry_cost": self.cumulative_carry_cost,
            "skew_lookback_days": self.skew_lookback_days,
            "worst_roll_action": self.worst_roll_action,
            "roll_now_keys": (
                None if self.roll_now_keys is None else list(self.roll_now_keys)
            ),
            "unpriced_lots": self.unpriced_lots,
            "breach_readings": [list(row) for row in self.breach_readings],
            "history_records": (
                None
                if self.history_records is None
                else self.history_records.to_json()
            ),
        }

    @classmethod
    def from_json_dict(cls, data: dict[str, Any]) -> WeeklySnapshot:
        """Deserialize from ``to_json_dict``'s output.

        Every key is required: a file missing one raises ``KeyError``.
        There is no reader for a file 1.x saved. Every value is checked
        against its field's type (#548), so a file that parses but holds,
        say, ``null`` where a number belongs raises ``TypeError`` here and
        is skipped and named by the loader, rather than reaching the
        digest's comparison.
        """
        _check_types(data)
        roll_now_keys = data["roll_now_keys"]
        records = data["history_records"]
        return cls(
            as_of=date.fromisoformat(data["as_of"]),
            carry_since=date.fromisoformat(data["carry_since"]),
            market_readings_quality=data["market_readings_quality"],
            feed_alarm=data["feed_alarm"],
            carry_pct_of_notional=data["carry_pct_of_notional"],
            within_budget=data["within_budget"],
            convexity_pct=data["convexity_pct"],
            payoff_vs_premium=data["payoff_vs_premium"],
            meets_target=data["meets_target"],
            vix=data["vix"],
            skew_percentile=data["skew_percentile"],
            regime_label=data["regime_label"],
            hedge_cost_verdict=data["hedge_cost_verdict"],
            decision_verdict=data["decision_verdict"],
            worst_roll_verdict=data["worst_roll_verdict"],
            worst_roll_leg=data["worst_roll_leg"],
            worst_roll_reason=data["worst_roll_reason"],
            expired_leg_count=data["expired_leg_count"],
            rally_status=data["rally_status"],
            worst_rally_pct=data["worst_rally_pct"],
            ips_compliance_all_pass=data["ips_compliance_all_pass"],
            ips_compliance_rows=tuple(
                (row[0], row[1]) for row in data["ips_compliance_rows"]
            ),
            premium_paid_point_in_time=data["premium_paid_point_in_time"],
            cumulative_carry_cost=data["cumulative_carry_cost"],
            skew_lookback_days=data["skew_lookback_days"],
            worst_roll_action=data["worst_roll_action"],
            roll_now_keys=(
                None if roll_now_keys is None else tuple(roll_now_keys)
            ),
            unpriced_lots=data["unpriced_lots"],
            breach_readings=tuple(
                (row[0], row[1], float(row[2]))
                for row in data["breach_readings"]
            ),
            history_records=(
                None if records is None else HistoryRecords.from_json(records)
            ),
        )


_NUMBER: Final = (int, float)
_STR: Final = (str,)
_BOOL: Final = (bool,)
_INT: Final = (int,)
_LIST: Final = (list,)

#: Each scalar field's accepted JSON types, and whether ``null`` is allowed.
_FIELD_TYPES: Final[dict[str, tuple[tuple[type, ...], bool]]] = {
    "as_of": (_STR, False),
    "carry_since": (_STR, False),
    "market_readings_quality": (_STR, True),
    "feed_alarm": (_BOOL, True),
    "carry_pct_of_notional": (_NUMBER, False),
    "within_budget": (_BOOL, True),
    "convexity_pct": (_NUMBER, True),
    "payoff_vs_premium": (_NUMBER, True),
    "meets_target": (_BOOL, True),
    "vix": (_NUMBER, True),
    "skew_percentile": (_NUMBER, True),
    "regime_label": (_STR, True),
    "hedge_cost_verdict": (_STR, True),
    "decision_verdict": (_STR, False),
    "worst_roll_verdict": (_STR, False),
    "worst_roll_leg": (_STR, True),
    "worst_roll_reason": (_STR, True),
    "expired_leg_count": (_INT, False),
    "rally_status": (_STR, False),
    "worst_rally_pct": (_NUMBER, True),
    "ips_compliance_all_pass": (_BOOL, False),
    "ips_compliance_rows": (_LIST, False),
    "premium_paid_point_in_time": (_NUMBER, False),
    "cumulative_carry_cost": (_NUMBER, False),
    "skew_lookback_days": (_INT, True),
    "worst_roll_action": (_STR, True),
    "roll_now_keys": (_LIST, True),
    "unpriced_lots": (_INT, False),
    "breach_readings": (_LIST, False),
}


def _check_types(data: dict[str, Any]) -> None:
    """Refuse a snapshot whose values are not its fields' types (#548).

    Raises:
        KeyError: A field is missing.
        TypeError: A value has the wrong type. ``True`` is not a number
            here, though Python counts it as one.

    """
    for key, (kinds, nullable) in _FIELD_TYPES.items():
        value = data[key]
        if value is None and nullable:
            continue
        is_bool = isinstance(value, bool)
        if not isinstance(value, kinds) or (is_bool and bool not in kinds):
            raise TypeError(
                f"snapshot field {key!r} holds {value!r}, not a "
                f"{' or '.join(kind.__name__ for kind in kinds)}",
            )
    for row in data["ips_compliance_rows"]:
        if not (
            isinstance(row, list)
            and len(row) == 2  # (metric, passes)
            and isinstance(row[0], str)
            and (row[1] is None or isinstance(row[1], bool))
        ):
            raise TypeError(f"a compliance row is malformed: {row!r}")
    for row in data["breach_readings"]:
        if not (
            isinstance(row, list)
            and len(row) == 3  # (metric, side, reading)
            and isinstance(row[0], str)
            and isinstance(row[1], str)
            and isinstance(row[2], int | float)
            and not isinstance(row[2], bool)
        ):
            raise TypeError(f"a breach reading is malformed: {row!r}")
    keys = data["roll_now_keys"]
    if keys is not None and not all(isinstance(k, str) for k in keys):
        raise TypeError(f"roll_now_keys must be strings: {keys!r}")


_logger = logging.getLogger(__name__)

_WEEKLY_DIR_NAME: Final[str] = "reports/weekly"

#: How much of an error a skipped snapshot's reason keeps.
_WHY_LIMIT: Final[int] = 160


def snapshot_dir(export_dir: Path) -> Path:
    """Return where the weekly digests and snapshots live under *export_dir*."""
    return export_dir / _WEEKLY_DIR_NAME


@dataclass(frozen=True)
class SnapshotRead:
    """What reading the weekly snapshots found (9d.3, #548).

    Attributes:
        snapshots: Every readable snapshot before the cut-off, oldest first.
        skipped: Each file that could not be read, by name. Its date is
            unknown, so it is listed whatever the cut-off.

    """

    snapshots: tuple[WeeklySnapshot, ...]
    skipped: tuple[SkippedSnapshot, ...]


def load_snapshot_history(
    export_dir: Path,
    *,
    before: date,
) -> tuple[WeeklySnapshot, ...]:
    """Return every snapshot strictly before *before*, oldest first.

    The snapshots alone; a surface that must say which files were skipped
    calls :func:`read_snapshot_history`.
    """
    return read_snapshot_history(export_dir, before=before).snapshots


def read_snapshot_history(
    export_dir: Path,
    *,
    before: date,
) -> SnapshotRead:
    """Return every snapshot strictly before *before*, and the files skipped.

    Reads every snapshot file's own ``as_of`` field rather than trusting
    the filename, so a renamed or hand-copied file is still read
    correctly. ``build_weekly_digest``'s ``history`` parameter takes this
    return value directly; ``history[-1]`` is the prior snapshot. The pages
    read the same history, through the same function, to count how long
    each item has stood (``analysis/runs.py``).
    """
    weekly_dir = snapshot_dir(export_dir)
    if not weekly_dir.exists():
        return SnapshotRead(snapshots=(), skipped=())

    candidates: list[WeeklySnapshot] = []
    skipped: list[SkippedSnapshot] = []
    for path in sorted(weekly_dir.glob("snapshot-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            snapshot = WeeklySnapshot.from_json_dict(data)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            _logger.warning("Skipping unreadable snapshot %s: %s", path, exc)
            skipped.append(
                SkippedSnapshot(
                    file=path.name,
                    why=f"{type(exc).__name__}: {exc}"[:_WHY_LIMIT],
                ),
            )
            continue
        if snapshot.as_of < before:
            candidates.append(snapshot)

    return SnapshotRead(
        snapshots=tuple(sorted(candidates, key=lambda snap: snap.as_of)),
        skipped=tuple(skipped),
    )


def breach_readings(
    rows: Sequence[IpsComplianceRow],
) -> tuple[tuple[str, str, float], ...]:
    """Return each breached row's side and reading, as a snapshot keeps it."""
    return tuple(
        (row.metric, row.side.value, row.reading)
        for row in rows
        if row.passes is False
        and row.side is not None
        and row.reading is not None
    )


def snapshot_from_report(  # pylint: disable=too-many-arguments  # every argument is a distinct snapshot field the caller computes
    report: ProgramReport,
    *,
    decision_verdict: str,
    worst_roll_verdict: str,
    worst_roll_leg: str | None,
    worst_roll_reason: str | None,
    expired_leg_count: int,
    rally_status: str,
    worst_rally_pct: float | None,
    carry_since: date,
    cumulative_carry_cost: float,
    worst_roll_action: str | None = None,
    roll_now_keys: tuple[str, ...] | None = None,
    history_records: HistoryRecords | None = None,
) -> WeeklySnapshot:
    """Build a ``WeeklySnapshot`` from a ``ProgramReport`` plus verdicts.

    ``decision_verdict`` and ``worst_roll_verdict`` aren't part of
    ``ProgramReport`` — they come from ``decision_matrix`` and
    ``evaluate_roll_status``, computed alongside the report by the caller.

    Bool fields are coerced with ``bool(...)`` here rather than trusted
    as-is: pandas/numpy-derived values upstream (e.g. ``carry_vs_budget``'s
    ``within_budget``) can arrive as ``numpy.bool_``, which duck-types as a
    bool everywhere *except* ``json.dumps`` — where it raises. Normalizing
    at construction, not just at serialization, keeps every consumer of a
    ``WeeklySnapshot`` (comparisons, rendering, not just JSON) on native
    types.
    """
    c = report.cost
    p = report.protection
    mc = report.market_context
    ic = report.ips_compliance
    return WeeklySnapshot(
        as_of=report.header.as_of,
        carry_since=carry_since,
        market_readings_quality=mc.market_readings_quality,
        feed_alarm=mc.alarm is not None,
        carry_pct_of_notional=c.carry_pct_of_notional,
        within_budget=(
            None if c.within_budget is None else bool(c.within_budget)
        ),
        convexity_pct=p.convexity_pct,
        payoff_vs_premium=p.payoff_vs_premium,
        meets_target=(
            bool(p.meets_target) if p.meets_target is not None else None
        ),
        vix=mc.vix,
        skew_percentile=mc.skew_percentile,
        skew_lookback_days=mc.skew_lookback_days,
        regime_label=mc.regime_label,
        hedge_cost_verdict=mc.hedge_cost_verdict,
        decision_verdict=decision_verdict,
        worst_roll_verdict=worst_roll_verdict,
        worst_roll_leg=worst_roll_leg,
        worst_roll_reason=worst_roll_reason,
        expired_leg_count=expired_leg_count,
        rally_status=rally_status,
        worst_rally_pct=worst_rally_pct,
        ips_compliance_all_pass=bool(ic.all_pass),
        # ``bool()`` because a numpy comparison upstream can leave a numpy
        # bool, which json cannot serialise; ``None`` (unmeasured) is kept.
        ips_compliance_rows=tuple(
            (row.metric, None if row.passes is None else bool(row.passes))
            for row in ic.rows
        ),
        premium_paid_point_in_time=p.premium_paid,
        cumulative_carry_cost=cumulative_carry_cost,
        worst_roll_action=worst_roll_action,
        roll_now_keys=roll_now_keys,
        unpriced_lots=c.unpriced_lots,
        breach_readings=breach_readings(ic.rows),
        history_records=history_records,
    )


@dataclass(frozen=True)
class SnapshotChange:
    """One reported change — a threshold crossing or a material move.

    Attributes:
        label: What moved.
        detail: How, in words.
        carried_by: The key of the zone-2 reading that already says this
            move with its week-over-week figure (12b.2), or ``None`` when no
            reading does. A move zone 2 carries is said there alone.

    """

    label: str
    detail: str
    carried_by: str | None = None


@dataclass(frozen=True)
class SnapshotDiff:
    """The result of comparing this week's snapshot against last week's.

    Attributes:
        is_first_run: True when there was no prior snapshot to compare
            against — the digest must say so explicitly rather than
            fabricate a delta.
        prior_as_of: The prior snapshot's ``as_of``, or ``None`` on a
            first run.
        crossings: Verdict flips, band exits, and compliance-row
            pass/fail flips — always listed, first, in the digest.
        material_moves: Numeric moves past a noise floor that didn't
            cross a threshold — listed, but not as loudly as a crossing.
        error: Why the comparison could not be made, when it raised
            (9d.3, #548); the digest says so rather than a quiet week.

    """

    is_first_run: bool
    prior_as_of: date | None
    crossings: tuple[SnapshotChange, ...]
    material_moves: tuple[SnapshotChange, ...]
    error: str | None = None


def _row_word(passes: bool | None) -> str:
    """Name a compliance row's state: pass, fail, or not measured (#433)."""
    if passes is None:
        return NOT_MEASURED
    return "pass" if passes else "fail"


def _any_row_failing(snapshot: WeeklySnapshot) -> bool:
    """Whether any compliance row is breached (unmeasured does not count)."""
    return any(passed is False for _, passed in snapshot.ips_compliance_rows)


def _bool_crossing(
    label: str,
    prior: bool,
    current: bool,
    *,
    true_word: str,
    false_word: str,
) -> SnapshotChange | None:
    if prior == current:
        return None
    return SnapshotChange(
        label=label,
        detail=f"{true_word if prior else false_word} "
        f"→ {true_word if current else false_word}",
    )


def _optional_bool_crossing(
    label: str,
    prior: bool | None,
    current: bool | None,
    *,
    true_word: str,
    false_word: str,
) -> SnapshotChange | None:
    if prior is None or current is None or prior == current:
        return None
    return _bool_crossing(
        label,
        prior,
        current,
        true_word=true_word,
        false_word=false_word,
    )


def said_word(enum: type[StrEnum], stored: str) -> str:
    """Return the word for a stored enum value, or the value if it is none."""
    return say(enum(stored)) if stored in set(enum) else stored


def _str_crossing(
    label: str,
    prior: str,
    current: str,
) -> SnapshotChange | None:
    if prior == current:
        return None
    return SnapshotChange(label=label, detail=f"{prior} → {current}")


def _material_move(
    label: str,
    prior: float | None,
    current: float | None,
    *,
    floor: float,
    level: Callable[[float], str],
    move: Callable[[float], str],
    carried_by: str | None = None,
) -> SnapshotChange | None:
    """Return a move that reaches *floor*, each part in its own unit.

    The levels and the move are worded by the caller: a move between two
    percentages is in percentage points (``format_pp``), not in percent.
    """
    if prior is None or current is None:
        return None
    delta = current - prior
    if abs(delta) < floor:
        return None
    return SnapshotChange(
        label=label,
        detail=f"{level(prior)} → {level(current)} ({move(delta)})",
        carried_by=carried_by,
    )


def _pct_level(value: float) -> str:
    """Return a percentage level at two places, its basis in the label."""
    return format_pct(value, of=None, places=2)


def _pp_move(delta: float) -> str:
    """Return a move between two percentages, in percentage points."""
    return format_pp(delta, places=2)


def _relative_material_move(
    label: str,
    prior: float,
    current: float,
    *,
    rel_floor: float,
    carried_by: str | None = None,
) -> SnapshotChange | None:
    if prior == 0:
        return None
    if abs((current - prior) / prior) < rel_floor:
        return None
    before = format_pct(prior, of=None, places=2)
    after = format_pct(current, of=None, places=2)
    moved = format_pp(current - prior, places=2)
    return SnapshotChange(
        label=label,
        detail=f"{before} → {after} ({moved})",
        carried_by=carried_by,
    )


def _skew_percentile_move(
    prior: WeeklySnapshot,
    current: WeeklySnapshot,
) -> SnapshotChange | None:
    """Return the SKEW-percentile material move, or the window change.

    A percentile ranked over a different window is a different number, not
    a moved one (#317): the week the IPS window changes (e.g. 252 → 1260
    sessions), a 90.5 → 87.6 "move" would be the window, not the market.
    So when the windows differ this reports the change of window and
    deliberately no delta. A missing window on either side (an
    unavailable environment) compares as before — ``_material_move``
    already returns ``None`` when either reading is missing.
    """
    prior_window = prior.skew_lookback_days
    current_window = current.skew_lookback_days
    if (
        prior_window is not None
        and current_window is not None
        and prior_window != current_window
    ):
        return SnapshotChange(
            label="SKEW percentile",
            detail=(
                f"window changed {describe_lookback(prior_window)}"
                f" → {describe_lookback(current_window)}"
                " — not comparable week over week"
            ),
        )
    window = (
        describe_lookback(current_window)
        if current_window is not None
        else "window not recorded"
    )
    return _material_move(
        "SKEW percentile",
        (
            prior.skew_percentile * 100
            if prior.skew_percentile is not None
            else None
        ),
        (
            current.skew_percentile * 100
            if current.skew_percentile is not None
            else None
        ),
        floor=_SKEW_MATERIAL_MOVE_FRACTION * 100,
        level=lambda value: (
            f"{format_ordinal_percentile(value / 100)} percentile"
        ),
        move=lambda delta: f"{_pp_move(delta)}, {window}",
        carried_by="skew",
    )


def _worst_roll_crossing(
    prior: WeeklySnapshot,
    current: WeeklySnapshot,
) -> SnapshotChange | None:
    """Build the worst-leg crossing, printing its plan action (#374, 9e.6).

    The change is *found* on the verdict word, which is stable week to week,
    but it is *said* as the plan's action for the worst leg: "ROLL" alone
    was a word two things shared (a leg's own trigger, and the book's
    convexity shortfall, which is ROLL IF ADDING), and a reader of the
    digest needs what to do, not a grade. The leg and the reason are
    attached, because the digest is the surface a non-technical partner
    reads and per-leg detail existed only on ``/monitor``.

    Only the verdict word is compared. The action is not: a ROLL BY date
    moves with the window and ``worst_roll_reason`` carries a live day
    count, so comparing either would fire a crossing every week on a book
    that had not moved. A leg the plan makes no recommendation for prints
    as "no plan action".

    Where either week left a lot unpriced, the change says so: the word is
    then the worst of the others, and a fall may be the lot going unpriced
    rather than its roll being resolved.
    """
    if prior.worst_roll_verdict == current.worst_roll_verdict:
        return None
    before = prior.worst_roll_action or _NO_PLAN_ACTION
    now = current.worst_roll_action or _NO_PLAN_ACTION
    detail = now if before == now else f"{before} → {now}"
    if current.worst_roll_leg is not None:
        attribution = current.worst_roll_leg
        if current.worst_roll_reason:
            attribution = f"{attribution}, {current.worst_roll_reason}"
        detail = f"{detail} ({attribution})"
    for when, count in (
        ("this week", current.unpriced_lots),
        ("the week before", prior.unpriced_lots),
    ):
        if count:
            detail = (
                f"{detail}; {when} {lots_not_priced(count)}, so its roll "
                "verdict is not among these"
            )
    return SnapshotChange(label="Worst leg's plan action", detail=detail)


def _expired_leg_crossing(
    prior: WeeklySnapshot,
    current: WeeklySnapshot,
) -> SnapshotChange | None:
    """Report any change in the expired-leg count, as a crossing (#373).

    A crossing rather than a material move, and deliberately with no noise
    floor: one leg going from live to expired is exactly the event that
    makes ``worst_roll_verdict`` fall (an expired leg is excluded from
    that reduction), so it must be reported as loudly as the fall itself
    or the digest reads as though a roll trigger resolved on its own.
    """
    if prior.expired_leg_count == current.expired_leg_count:
        return None
    return SnapshotChange(
        label="Expired legs",
        detail=(
            f"{format_count(prior.expired_leg_count, 'leg')} → "
            f"{format_count(current.expired_leg_count, 'leg')} past maturity"
        ),
    )


def diff_snapshots(
    prior: WeeklySnapshot | None,
    current: WeeklySnapshot,
) -> SnapshotDiff:
    """Compare *current* against *prior*, never fabricating a delta.

    ``prior=None`` (no baseline exists yet — the first run) returns a
    ``SnapshotDiff`` with ``is_first_run=True`` and empty crossings/moves;
    the caller states that explicitly rather than inventing a comparison.
    """
    if prior is None:
        return SnapshotDiff(
            is_first_run=True,
            prior_as_of=None,
            crossings=(),
            material_moves=(),
        )

    verdict_and_band_candidates = (
        _str_crossing(
            "Market timing verdict",
            said_word(DecisionVerdict, prior.decision_verdict),
            said_word(DecisionVerdict, current.decision_verdict),
        ),
        _worst_roll_crossing(prior, current),
        _expired_leg_crossing(prior, current),
        _str_crossing(
            "Rally trigger (since entry)",
            said_word(TriggerStatus, prior.rally_status),
            said_word(TriggerStatus, current.rally_status),
        ),
        _optional_bool_crossing(
            "Convexity band",
            prior.meets_target,
            current.meets_target,
            true_word="in band",
            false_word="out of band",
        ),
        _optional_bool_crossing(
            "Carry budget",
            prior.within_budget,
            current.within_budget,
            true_word=say(ComplianceStanding.PASS),
            false_word=say(ComplianceStanding.FAIL),
        ),
        _bool_crossing(
            "IPS compliance (overall)",
            prior.ips_compliance_all_pass,
            current.ips_compliance_all_pass,
            true_word="all pass",
            # An unmeasured metric also makes "all pass" false (#433), but
            # nothing is *failing*: say which it is.
            false_word=(
                "a metric failing"
                if _any_row_failing(current) or not current.ips_compliance_rows
                else f"a metric {NOT_MEASURED}"
            ),
        ),
    )
    crossings: list[SnapshotChange] = [
        change for change in verdict_and_band_candidates if change is not None
    ]

    prior_rows = dict(prior.ips_compliance_rows)
    for metric, passes in current.ips_compliance_rows:
        # A metric absent from the prior snapshot (a newly-added compliance
        # row) has nothing to compare against — not a crossing. Absent is
        # not the same as unmeasured (``None``): that one is a state.
        if metric not in prior_rows or prior_rows[metric] == passes:
            continue
        crossings.append(
            SnapshotChange(
                label=f"IPS compliance: {metric}",
                detail=f"{_row_word(prior_rows[metric])} → {_row_word(passes)}",
            ),
        )

    feed = _optional_bool_crossing(
        "Pricing feed",
        prior.feed_alarm,
        current.feed_alarm,
        true_word="down",
        false_word="current",
    )
    if feed is not None:
        crossings.append(feed)

    material_move_candidates = (
        _material_move(
            "Convexity",
            prior.convexity_pct,
            current.convexity_pct,
            floor=_CONVEXITY_MATERIAL_MOVE_PP,
            level=_pct_level,
            move=_pp_move,
            carried_by="convexity",
        ),
        _material_move(
            "VIX",
            prior.vix,
            current.vix,
            floor=_VIX_MATERIAL_MOVE_PTS,
            level=format_vix_level,
            move=lambda delta: format_vol_points(delta, places=2, signed=True),
            carried_by="vix",
        ),
        _material_move(
            "Rally since entry (worst leg)",
            prior.worst_rally_pct,
            current.worst_rally_pct,
            floor=1.0,
            level=_pct_level,
            move=_pp_move,
        ),
        _skew_percentile_move(prior, current),
        # A week that left a lot out of carry is not comparable with one
        # that did not.
        None
        if prior.within_budget is None or current.within_budget is None
        else _relative_material_move(
            "Carry as % of notional",
            prior.carry_pct_of_notional,
            current.carry_pct_of_notional,
            rel_floor=_CARRY_MATERIAL_MOVE_REL,
            carried_by="carry",
        ),
    )
    material_moves: list[SnapshotChange] = [
        move for move in material_move_candidates if move is not None
    ]

    return SnapshotDiff(
        is_first_run=False,
        prior_as_of=prior.as_of,
        crossings=tuple(crossings),
        material_moves=tuple(material_moves),
    )
