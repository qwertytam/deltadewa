"""Boot-wiring assertions composed into ``/health`` (#309).

``/health`` (``app/factory.py``'s ``_health``) previously asserted only
*presence* — ``state_loaded``, a market-data source/as_of. That could not
see #295: ``ips_config`` loaded, ``state.portfolio`` was never ``None``, and
the endpoint read healthy for weeks while ``default_exercise_style`` was
never actually wired from it, dead-panelling two surfaces. This module is
the fix's shape, not a general config auditor: a small, explicit set of
runtime assertions on the objects the *real* boot path already built,
composed once per request.

**Six checks, not 49.** ``boot-wiring-checker`` inventoried the full IPS —
1 UNWIRED (``pricing.exercise_style``, fixed by #295/#361), 1 ORPHAN
(``triggers.rally_rebalance_pct``, since built and replaced by 5a's four
rally bands, #297), the rest READ-ONLY-CONSUMER. Reporting all of them
from ``/health`` would be noise; the filter applied to pick these six:
*does this key's absence make a rendered surface show nothing, or a number
the operator did not configure?*

- ``ips_loaded`` — ``load_ips_config`` is all-or-nothing (any invalid
  required section raises, caught into ``ips_config=None`` by
  ``ProgramState.load``), so this one boolean covers every *required*
  section at once; there is nothing to gain from checking
  budget/convexity/drawdown/triggers/monetization individually — they
  cannot be individually absent. It also says, without grading it, when the
  loaded file still carries the template's ``EXAMPLE VALUE`` markers (#459).
- ``exercise_style_wired`` — #295 itself: ``state.portfolio.
  default_exercise_style`` is object-*materialized*, not merely present.
  ``state.portfolio`` was never ``None`` throughout #295; the gap was one
  field on it never getting set, which a presence check cannot see.
- ``state_persisted`` — ``state.dirty`` should be ``False`` once quiescent;
  ``True`` means an autosave *failed*, so in-memory edits would be lost on
  restart. Free, currently invisible.
- ``state_file_undisturbed`` — #355: whether another process (the CLI
  importer) wrote the shared state file since this worker last loaded or
  saved it.
- ``cache_dir_writable`` — #300: a real write-then-unlink against the
  resolved market-data cache directory, not ``os.access()`` (permission
  bits don't catch a full disk or a remounted-read-only filesystem, both
  live droplet failure modes, and lie under root).
- ``cache_manifest_matches`` — #377/#378: reads the manifest the refresh
  job writes on every run and compares its recorded ``cache_dir`` against
  what this app process itself resolved. ``default_cache_dir()``'s
  resolution *logic* is shared between ``app`` and ``jobs``, but nothing
  previously verified the two processes' resolved paths actually agree
  at runtime — a silent divergence there would mean the refresh job
  keeps a cache warm that this app never reads. ``compose.yaml``
  hardcodes both ``DELTADEWA_CACHE_DIR`` literals identically today, so
  this is a detector for future drift (#378 is scoped P2), not evidence
  of a divergence happening now.

**Not checked: the rally bands (#297).** The orphan this paragraph used
to name — ``triggers.rally_rebalance_pct`` — is gone: 5a replaced it with
the handbook's four named bands and built the trigger, so the key count is
no longer 1 UNWIRED / 1 ORPHAN / 46 READ-ONLY-CONSUMER but 0 / 0 / 49-plus.

The bands are deliberately still not checked here, for a different reason
than before. They are now ordinary READ-ONLY-CONSUMERs, and the filter
above ("does this key's absence make a rendered surface show nothing, or a
number the operator did not configure?") answers no: all four are required
with no default, so ``load_ips_config`` raises on absence and
``ips_loaded`` already covers them. There is no DEFAULT-MASKED
silent-fallback case to catch, and adding a check would be exactly the
noise "seven checks, not 49" exists to refuse.

The general orphan class still needs static consumer tracing in CI rather
than an endpoint assertion — an orphan key never *fails* at boot, it just
does nothing, so conflating the two would produce either a permanently-red
``/health`` or a check that can never fire.

**Object-materialized, not file-materialized.** None of these checks
re-read ``ips.yaml`` from disk — every one reads an attribute already set
on the objects the real boot path constructed. A check that re-parsed the
file would describe *the file*, possibly edited since boot, while claiming
to describe the *running* config — exactly the false-green shape this
batch exists to remove.

**Every check here is O(1)**: attribute reads, one ``Path.stat()``, or one
``mkdir``+write+unlink. None fetches over the network and none prices the
book — ``/health``'s own existing comment (``factory.py``) forbids both,
since this backs a dead-man's-switch ping, not a page render.

What ``status`` degrades on, and what it stays quiet about
----------------------------------------------------------

``status`` covers three things: the boot wiring above, the pricing feed
and the position history. For the feed there is **one rule** (A3,
replacing #398's two channels): ``status`` degrades iff the feed alarm
fires, graded at the time of the request by
``analysis.pricing_resolution.feed_alarm``, the rule the pages' header
and the digest read. It fires when the priced
session is more than ``pricing_feed.feed_down_after_sessions`` behind,
there is no chain close at all, or nothing is priced.

Deliberately quiet, because each is either normal or a scheduled review
rather than a stopped machine, and a permanently degraded dead-man's
switch is a false green from the other side:

- the market-environment series (VIX term structure, SKEW) going stale:
  they do not price the book;
- the dividend yield being due for confirmation, and any active override:
  both are shown on every page and in the digest;
- last good prices inside the limit;
- one lot on a quote or fill past the limit while the other prices are
  newer: ``pricing.lots_on_old_quotes`` counts it.

For the position history (9d.3, #445) the rule is
``analysis.history_health``'s, the one the action queue reads:
``status`` degrades iff a history finding degrades, that is, a history
file cannot be read (UNREADABLE), holds fewer records than the last weekly
snapshot counted (LOST), has trades and no mark file (NO MARK), records one
thing twice (DUPLICATE), disagrees
with the saved book (UNEXPLAINED), or the newest mark is older than
``history.mark_late_after_days`` (MARK LATE). A gap between two marks is
said and stays quiet: it is history, and the next week cannot mend it. A
history not started yet is quiet too, and so is a weekly snapshot that
could not be read (``SNAPSHOT SKIPPED``): its week counts as not recorded,
the queue says so beside its items, and a backup restores it. So is a past
period that cannot be reconciled (``PERIOD NOT RECONCILED``, #603). The
findings are in ``history``; a fault in assessing them is
``history_error``, and degrades. The files
are read only when one of them, a weekly snapshot, the saved book or the
day has changed since the last request
(``reporting.history_check.HistoryHealthCache``); otherwise the check is
a ``stat`` per file.

A resolver fault and a candidate-surface fault degrade ``status`` through
their own fields.

**Still two status words, not three.** A watcher that greps only
``status`` cannot tell a wiring fault from a freshness one, by design:
the field answers one question — *should a human look at this program
now?* — and both answers want the same first action, which is to open
the payload. The distinguishing detail lives in sibling nullable fields:
``provenance_error`` (#381) and ``boot_wiring_error`` (#395) name a *fault
in assessing*, and ``freshness_reason`` names a *condition successfully
assessed*. Hence "reason", not "error".

**This endpoint is not the program's dead-man's switch.** The three
heartbeats (refresh, digest, backup) are pinged by the cron jobs
themselves on their own exit-code contracts; nothing pings or polls
``/health``. So the freshness verdict here is a *cross-check* — a second,
independent read from inside the app, whose distinctive value is the
case where the refresh job pings healthy while this process reads a
stale or different cache (the shape ``cache_manifest_matches`` covers).
A dead pipeline is caught earlier and more reliably by the refresh
heartbeat, which is what lets this rule afford to be conservative. Any
"the system is down" promise made to a reader — the digest footer's, for
instance — must stay anchored to the digest's own arrival, which is
pinged only on a confirmed send, never to ``/health`` reading ``ok``
from inside the process that would also be the thing failing.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from deltadewa.clock import describe_stamp, program_now
from deltadewa.formatters.values import format_count, format_hours_ago
from deltadewa.ips_config import example_value_sentence
from deltadewa.marketdata import read_cache_manifest

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import tzinfo
    from pathlib import Path

    from deltadewa.state import ProgramState

_PROBE_FILENAME = ".health-probe"

# The explicit registry #309's own comment asks for — grows one entry at a
# time as new object-materialized keys are wired, rather than something
# inferred from whatever run_checks() happens to call.
BOOT_WIRING_CHECKS: Final[tuple[str, ...]] = (
    "ips_loaded",
    "exercise_style_wired",
    "state_persisted",
    "state_file_undisturbed",
    "cache_dir_writable",
    "cache_manifest_matches",
)


@dataclass(frozen=True)
class CheckResult:
    """One boot-wiring assertion's outcome.

    Attributes:
        name: One of ``BOOT_WIRING_CHECKS``.
        ok: Whether the check passed.
        detail: Human-readable explanation, safe to render as-is.
        value: Optional structured payload (e.g. the resolved cache
            directory path).

    """

    name: str
    ok: bool
    detail: str
    value: Any | None = None


def check_ips_loaded(state: ProgramState) -> CheckResult:
    """Whether ``ips.yaml`` loaded at all, and whose policy it holds.

    A file copied from the template loads without complaint, so the check
    also says when it still carries the template's ``EXAMPLE VALUE``
    placeholders (#459). That is said, not graded: ``ok`` stays true, the
    way a due dividend or an active override is said and never alarmed.
    """
    loaded = state.ips_config is not None
    if not loaded:
        return CheckResult(
            name="ips_loaded",
            ok=False,
            detail=(
                "ips.yaml did not load — /monitor and /design both render "
                "'No IPS policy is loaded' in place of their real content"
            ),
        )
    example_lines = state.ips_example_value_lines
    if example_lines:
        return CheckResult(
            name="ips_loaded",
            ok=True,
            detail=f"ips.yaml loaded. {example_value_sentence(example_lines)}",
            value={"example_value_lines": example_lines},
        )
    return CheckResult(name="ips_loaded", ok=True, detail="ips.yaml loaded")


def check_exercise_style_wired(state: ProgramState) -> CheckResult:
    """#295's own class: ``default_exercise_style`` must reach the portfolio.

    A presence check on the priced book alone would have passed throughout
    #295: the gap was one field on it never getting set. Without it,
    ``add_position()`` raises for any leg with no explicit
    ``exercise_style`` (``portfolio/core.py``). With nothing priced there is
    no priced book, so the style the state would build it with is checked,
    and the detail says so.
    """
    if state.priced:
        style = state.portfolio.default_exercise_style
        where = ""
    else:
        style = state.default_exercise_style
        where = " (nothing is priced: checked on the state)"
    wired = style is not None
    detail = (
        f"default_exercise_style={style.value}{where}"
        if style is not None
        else (
            "default_exercise_style is unset — add_position() will raise "
            f"for any leg with no explicit style{where}"
        )
    )
    return CheckResult(name="exercise_style_wired", ok=wired, detail=detail)


def check_state_persisted(state: ProgramState) -> CheckResult:
    """Whether the last autosave actually succeeded.

    ``ProgramState.dirty`` is normally ``False`` immediately after every
    mutator — it only stays ``True`` when an autosave attempt itself
    failed, meaning an operator's edits would be lost on restart.
    """
    persisted = not state.dirty
    detail = (
        "no unsaved changes"
        if persisted
        else (
            "the last autosave failed — in-memory changes would be lost "
            "on restart"
        )
    )
    return CheckResult(name="state_persisted", ok=persisted, detail=detail)


def check_state_file_undisturbed(state: ProgramState) -> CheckResult:
    """#355: whether another process wrote the shared state file.

    Backed by ``ProgramState.external_write_detected()`` — one unlocked
    ``Path.stat()``, no lock, no reprice. This is a signal for a human to
    decide whether a restart is warranted, not proof anything is wrong:
    the CLI importer writes with ``confirm=True`` by design.
    """
    disturbed = state.external_write_detected()
    zone = state.program_timezone
    detail = (
        "state file matches what this worker last loaded or saved"
        if not disturbed
        else (
            f"{state.state_path} has changed since this worker last read "
            "it (this worker's own last known write: "
            f"written by {state.written_by}, "
            f"loaded {_said_stamp(state.loaded_at or 'never', zone)}) — this "
            "worker has not reloaded; a restart is required to pick up "
            "whatever wrote it"
        )
    )
    return CheckResult(
        name="state_file_undisturbed",
        ok=not disturbed,
        detail=detail,
    )


def check_cache_dir_writable(cache_dir: Path) -> CheckResult:
    """#300: prove the market-data cache directory is actually writable.

    A real write-then-unlink, not ``os.access()`` — permission bits don't
    catch a full disk (``ENOSPC``) or a filesystem remounted read-only,
    both live droplet failure modes and both the "cache existed Sunday,
    gone Thursday" shape #300 describes; ``os.access`` also lies under
    root.

    The app itself runs ``read_only=True`` and never writes this
    directory — this is a proxy for the ``jobs`` service, which runs as
    the same UID against the same bind mount (``compose.yaml``) and does
    write it. The resolved path is reported so a divergence between what
    ``app`` and ``jobs`` each resolve for ``DELTADEWA_CACHE_DIR`` is
    visible by diffing against it directly.

    Fixed probe filename, unlinked in a ``finally``: ``exports/`` is its
    own git repo pushed offsite nightly (``ops/backup-exports.sh``), so a
    randomly named probe left behind on a crash would accumulate commits;
    a fixed name caps the damage at one stray file, committed once.
    """
    probe_path = cache_dir / _PROBE_FILENAME
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        probe_path.write_text("ok", encoding="utf-8")
        entry_count = sum(1 for _ in cache_dir.iterdir())
    except OSError as exc:
        return CheckResult(
            name="cache_dir_writable",
            ok=False,
            detail=f"{cache_dir} is not writable: {exc}",
            value=str(cache_dir),
        )
    finally:
        # missing_ok=True only swallows "the file doesn't exist" — it does
        # not cover a mkdir() that itself failed (e.g. a path component
        # exists as a plain file, not a directory), which raises
        # NotADirectoryError here too. Cleanup must never turn a reported
        # failure into an unhandled 500 on top of it.
        with contextlib.suppress(OSError):
            probe_path.unlink(missing_ok=True)
    entries = format_count(entry_count, "cache entry", plural="cache entries")
    return CheckResult(
        name="cache_dir_writable",
        ok=True,
        detail=f"{cache_dir} is writable ({entries})",
        value=str(cache_dir),
    )


def check_cache_manifest_matches(
    cache_dir: Path,
    zone: tzinfo,
    *,
    resolved_at: datetime | None = None,
) -> CheckResult:
    """#377/#378: confirm the refresh job's manifest matches this resolution.

    One small file read plus one ``Path.exists()`` — no fetch, no
    reprice, O(1) like every other check here (see the module docstring).

    ``default_cache_dir()``'s resolution *logic* is shared between
    ``app`` and ``jobs``, but the two ``compose.yaml`` literals that
    actually feed each process's ``DELTADEWA_CACHE_DIR`` are not verified
    to agree by anything at runtime — this check is that runtime
    cross-check. It reads the manifest ``marketdata.refresh`` writes on
    every run and compares its recorded ``cache_dir`` against what this
    app process itself resolved.

    ``compose.yaml`` hardcodes both literals identically today, so a
    mismatch is not a live failure mode — this is a detector for future
    drift (#378 is scoped P2), not evidence of one happening now.

    It grades the file and where it is, never the prices (#675): a manifest
    written *after* the app read its prices (*resolved_at*) is said so, in
    words, and does not fail the check, since the pages already ask for the
    restart.
    """
    manifest = read_cache_manifest(cache_dir)
    if manifest is None:
        return CheckResult(
            name="cache_manifest_matches",
            ok=False,
            detail=(
                f"no refresh manifest found at {cache_dir} — either the "
                "refresh job (#378) has not run against this cache_dir "
                "yet, or it resolved a different DELTADEWA_CACHE_DIR "
                "than this app process did; this check cannot "
                "distinguish the two"
            ),
            value={
                "recorded_cache_dir": None,
                "written_at": None,
                "resolved_cache_dir": str(cache_dir),
            },
        )

    matches = manifest.cache_dir == str(cache_dir)
    if matches:
        detail = (
            "refresh manifest matches this app's resolved cache_dir "
            f"(written {_said_stamp(manifest.written_at, zone)}"
            f"{_age_suffix(manifest.written_at)})"
            f"{_after_start(manifest.written_at, resolved_at)}"
        )
    else:
        # Quoted literally, not via !r: repr() of a Windows path doubles
        # every backslash ('C:\\Users\\...'), which both reads worse for
        # an operator and breaks a plain `str(path) in detail` check —
        # the other two path-valued !r uses in this module (written_by,
        # loaded_at) are plain labels with no backslashes to mangle, so
        # they keep repr's quoting.
        detail = (
            f"refresh manifest recorded cache_dir='{manifest.cache_dir}' "
            f"but this app process resolved cache_dir='{cache_dir}' "
            "— app and jobs may be resolving DELTADEWA_CACHE_DIR "
            "differently"
        )
    return CheckResult(
        name="cache_manifest_matches",
        ok=matches,
        detail=detail,
        value={
            "recorded_cache_dir": manifest.cache_dir,
            "written_at": manifest.written_at,
            "resolved_cache_dir": str(cache_dir),
        },
    )


#: Said beside a manifest the refresh wrote after the app read its prices.
WRITTEN_AFTER_START: Final = (
    "; written after the app started: restart to price on it"
)


def _after_start(written_at: str, resolved_at: datetime | None) -> str:
    """Return :data:`WRITTEN_AFTER_START` when the manifest is newer, or ``""``.

    The prices are read once, at start (RUNBOOK §9), so a manifest written
    since is a refresh the app has not priced on. A stamp that will not
    parse says nothing.
    """
    if resolved_at is None:
        return ""
    try:
        parsed = datetime.fromisoformat(written_at)
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return WRITTEN_AFTER_START if parsed > resolved_at else ""


def _said_stamp(written_at: str, zone: tzinfo) -> str:
    """Say a manifest's ``written_at`` as a reader reads an instant.

    A stamp that will not parse is quoted as written: it is evidence.
    """
    try:
        parsed = datetime.fromisoformat(written_at)
    except ValueError:
        return written_at
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return describe_stamp(parsed, zone)


def _age_suffix(written_at: str) -> str:
    """Render ``", about N hours ago"`` for a manifest's ``written_at``.

    The instant comes from ``clock.program_now`` (the program's one clock,
    so a pinned program day pins this age too), and the result is a
    duration of wall time, not a count of program days. Returns ``""``
    when there is nothing to show. Never raises: a malformed
    ``written_at`` (the manifest file itself is only tolerantly parsed, not
    validated) degrades to no age shown rather than a broken ``/health``. One
    with no offset is read as UTC, the zone ``write_cache_manifest`` writes
    in (#597).
    """
    try:
        parsed = datetime.fromisoformat(written_at)
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    age_hours = (program_now(UTC) - parsed).total_seconds() / 3600
    # Wall time since a file was written, not a count of program days.
    return f", {format_hours_ago(age_hours)}"


def run_checks(
    state: ProgramState,
    *,
    cache_dir: Path,
) -> tuple[CheckResult, ...]:
    """Run every boot-wiring check, in ``BOOT_WIRING_CHECKS`` order.

    Args:
        state: The app's shared ``ProgramState``.
        cache_dir: The resolved market-data cache directory (the same
            resolution ``wsgi.py`` uses to construct the live provider).

    Returns:
        One ``CheckResult`` per name in ``BOOT_WIRING_CHECKS``.

    """
    return (
        check_ips_loaded(state),
        check_exercise_style_wired(state),
        check_state_persisted(state),
        check_state_file_undisturbed(state),
        check_cache_dir_writable(cache_dir),
        check_cache_manifest_matches(
            cache_dir,
            state.program_timezone,
            resolved_at=state.resolution.resolved_at,
        ),
    )


#: What each top-level ``/health`` object grades, in one line (#675).
#: ``/health`` grades files, ages and wiring: it is the dead-man's switch's
#: reader. What the book is priced on is graded by the one feed alarm
#: (``freshness_reason``), never by a second check here.
GRADES: Final[dict[str, str]] = {
    "market_data": (
        "the age of the cached market readings and feed series; "
        "not the prices the book started on"
    ),
    "pricing": (
        "what the book was priced on at start, and its age; "
        "the feed alarm grades it"
    ),
    "state": "who last wrote the saved book; not what it holds",
    "boot_wiring": "that the app is wired as booted; not any price",
    "history": (
        "that the history's records are whole; "
        "not the prices a mark was taken on"
    ),
}


def summarize(
    results: Iterable[CheckResult],
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Roll ``CheckResult`` s into ``/health``'s ``status`` + payload.

    ``status`` is ``"degraded"`` if any check failed, ``"ok"`` otherwise —
    HTTP still returns 200 either way (``/health`` stays a liveness probe;
    a degraded check must never look like a reason to restart-loop a
    working container).

    Returns:
        ``(status, boot_wiring)`` — ``boot_wiring`` is keyed by check
        name, each value a ``{"ok", "detail"}`` mapping plus ``"value"``
        when the check carried one.

    """
    results = tuple(results)
    status = "ok" if all(result.ok for result in results) else "degraded"
    boot_wiring = {
        result.name: {
            "ok": result.ok,
            "detail": result.detail,
            **({"value": result.value} if result.value is not None else {}),
        }
        for result in results
    }
    return status, boot_wiring
