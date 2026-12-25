"""Shared server-side program state, backed by ``exports/``.

One hedge program, one shared saved book + ``IpsConfig`` — not
per-browser-session state. Both viewers of the dashboard must see the same
book, and a single shared instance is what makes autosave meaningful: there
is exactly one file to keep in sync.

Persistence stays in :mod:`deltadewa.persistence`
(``PortfolioSerializer.export_to_json`` / ``import_portfolio``); this module
is the owner above it — it decides *when* to read and write, keeps the
in-memory portfolio authoritative between saves, and closes off two ways a
caller could silently lose work: an autosave nobody remembered to call, and a
destructive edit or import applied over unsaved changes. Every mutator on
``ProgramState`` marks the state dirty and immediately autosaves itself, and
the two destructive operations (``remove_position``, ``clear_positions``) and
``import_portfolio`` require an explicit ``confirm=True`` — there is no
context-manager or other path that hands back the live book for unguarded
mutation: the saved record is immutable, and the priced book is rebuilt
from it.

``ProgramState.portfolio`` returns the live priced book — read it fresh
each time rather than caching a reference, since every edit rebuilds it.

The saved record and the priced book (9c.3)
-------------------------------------------
The state holds a :class:`~deltadewa.portfolio.book_record.BookRecord`, which
is what a human recorded and what ``save_if_dirty`` writes, and the **priced
book** built from it, which :attr:`ProgramState.portfolio` returns and which
is never saved. The record carries no market input: spot, the rate and every
held option's IV come from the feed
(:mod:`deltadewa.analysis.pricing_resolution`), priced by
:func:`~deltadewa.analysis.priced_book.price_book`. A fetched number
therefore cannot be saved or journaled as a trade. With nothing to price the
book on, there is no priced book: :attr:`ProgramState.priced` is ``False``
and :attr:`ProgramState.portfolio` raises :class:`UnpricedBookError`. The
feed is read **once**, when the process starts; an edit re-resolves from that
same reading, so a page never sees two chains, and a page reload does not
read new prices (only a restart does).

Concurrency (#299)
------------------
The server runs one worker with four threads (``Dockerfile``'s ``CMD``:
``--workers 1 --worker-class gthread --threads 4``) — deliberately, so that
this stays one shared in-memory instance rather than forking into several
independently-drifting books. Four request threads therefore share it.

One ``threading.RLock`` guards every mutator, both saves, and the
``import_portfolio`` book replacement. It is an ``RLock`` because the
call graph nests: ``import_portfolio`` → ``_mutate_and_save`` →
``save_if_dirty``; a plain ``Lock`` deadlocks on the first mutation.

What the lock is *for* is easy to mistake.
``PortfolioSerializer.export_to_json`` already writes tmp-then-rename, so the
state file is never torn and never half-read. The unprotected failure was a
**lost update**: building the export data prices every position (slow), so a
thread could snapshot the book, have a second thread mutate *and* fully save
underneath it, then land its own older snapshot on top — reverting the second
change and clearing ``dirty``, so nothing would ever re-save it. Both writes
were individually atomic; what was missing is that snapshot-then-write is one
unit and the write order must be total. Holding the lock across both provides
that.

**Readers do not take the lock**, and that is what keeps a coarse lock from
becoming a latency bug: a page render prices the whole book, so a locked
reader would put mutators behind renders and renders behind saves. See
:attr:`ProgramState.portfolio` for the accepted-stale contract that buys.
:attr:`ProgramState.record` is immutable, so a caller that needs a
consistent list of lots reads it once.

What this module still does not do (#355)
------------------------------------------
There is no reload path, and this is deliberate rather than an omission.
``self._record`` is rebound by the mutators (in-process, under the lock)
and by the revert after a failed journal write, and nowhere else; the
priced book is rebuilt after each. A file
watcher or an admin reload endpoint would rebind it from *outside* a
request, mid-render: a page callback reads :attr:`ProgramState.portfolio`
more than once, so half the panels would price the book a reload swapped in
underneath them and half would price the one from before it, with the
header disagreeing with the table. That is a new failure mode, worse than
the accepted-stale one above, not a variant of it.

Instead, :meth:`ProgramState.external_write_detected` lets a caller (the
importer CLI, or ``/health``) learn that ``program_state.json`` was written
by a process other than this one, so a human can decide to restart rather
than the app silently swapping its own book. That check is a single
``Path.stat()`` compared against an mtime recorded at ``load()``/save time —
it deliberately does **not** take the lock, for the same reason
``portfolio`` doesn't: it must stay cheap enough for a liveness probe, and a
stale read of it costs at most one late warning, never a torn book.

Position history (#313)
-----------------------
Every change to the book is also journaled to ``exports/history/``
(:mod:`deltadewa.history_store`), so realized carry can be measured. The
mutator decides which record:

* a trade method (``open_position``, ``close_position``,
  ``settle_position``, ``roll_structure``) writes a
  :class:`~deltadewa.portfolio.history.Fill` with its price and fees. These
  are what ``/design``'s Add, Close, Settle and Roll forms call (#446).
  A new lot's opening fill is also what prices it until the chain quotes it;
* ``remove_position``, ``clear_positions`` and ``import_portfolio``
  change the book without a fill, so they write a
  :class:`~deltadewa.portfolio.history.BookEdit`. Any period containing
  one reports itself as not reconcilable, naming the edit;
* ``correct_fill`` appends a fill that supersedes one already recorded,
  and makes the held lot agree with it (#487). Nothing is edited in place;
* ``group_structure`` and ``ungroup_structure`` set or remove lots'
  structure tag. They write a ``GROUP`` book edit per lot, which moves no
  contract and is no break (#565).

The dividend yield and the overrides write nothing: they move the marks,
not the book.

The order is **mutate, then journal, then save**, under the same lock.
Journaling first would record an edit that never happened every time the
mutation's own validation refused it, and that is the common failure: a
mistyped strike or an expired maturity. So the history is read once
before mutating, which fails fast on a corrupt file. If the append itself
then fails, the in-memory book is reverted to its last save, but only
when the file on disk is provably that save (same mtime, nothing
unsaved). Otherwise the change is left unsaved and marked dirty, and
``analysis.realized_carry.reconcile_book`` will name the lot the history
does not explain. Either way, the error is raised.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.priced_book import price_book
from deltadewa.analysis.pricing_resolution import (
    BookInputs,
    FeedInputs,
    OpeningFill,
    OverrideKind,
    ResolvedInputs,
    leg_terms,
    read_feed,
    resolve_safely,
)
from deltadewa.analysis.quarterly_review import review_by
from deltadewa.analysis.vol_source import ChainVolSource
from deltadewa.clock import (
    DEFAULT_PROGRAM_TIMEZONE,
    program_now,
    program_trading_date,
)
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_number,
)
from deltadewa.history_store import HISTORY_DIRNAME, HistoryStore
from deltadewa.ips_config import (
    IpsConfigError,
    count_example_value_lines,
    load_ips_config,
)
from deltadewa.marketdata.chain_history import read_recent_sessions
from deltadewa.persistence import PortfolioSerializer
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
    Override,
    new_position_id,
)
from deltadewa.portfolio.decisions import (
    BreachDecision,
    ReviewRecord,
    new_record_id,
)
from deltadewa.portfolio.history import (
    BookEdit,
    CloseReason,
    ContractTerms,
    EditKind,
    Fill,
    FillKind,
    new_event_id,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from zoneinfo import ZoneInfo

    from deltadewa.constants import ExerciseStyle
    from deltadewa.ips_config import IpsConfig
    from deltadewa.marketdata import MarketDataProvider
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.decisions import (
        DecisionDraft,
        ReviewLog,
        ReviewSubmission,
    )
    from deltadewa.portfolio.history import (
        FillCorrection,
        OpenOrder,
        PositionHistory,
        RollLeg,
    )

STATE_FILENAME: Final = "program_state.json"

#: Where the refresh job records each session's chain, under the exports
#: directory (``marketdata.refresh``): the source of last good prices.
CHAIN_HISTORY_DIRNAME: Final = "chain-history"

# #325: the /design import picker's second source, alongside a state's own
# export directory — bundled example portfolios, not operator data. Shipped
# into the production image at this same relative path (Dockerfile).
_DEFAULT_EXAMPLES_DIR: Final = Path("examples/portfolios")

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImportCandidate:
    """One server-side file :meth:`ProgramState.list_import_candidates` offers.

    Just enough to render one `/design` import-picker option: a path to
    pass back in as the import target, and a modified time to tell two
    same-named-looking files apart (or, more often, to show which export
    is newest).
    """

    path: Path
    modified_at: datetime


class ConfirmationRequiredError(RuntimeError):
    """A destructive operation or an unsafe import was attempted.

    Raised when a destructive mutator is called without ``confirm=True``, or
    when ``import_portfolio`` would discard unsaved changes.
    """


class UnpricedBookError(RuntimeError):
    """Nothing prices the book, so there is no priced portfolio to read.

    There is no spot or no rate from the feed or its recorded history (a new
    host before its first refresh), or no policy loaded. Every surface checks
    :attr:`ProgramState.priced` and says so instead of reading figures.
    """


def _read_feed_once(
    factory: Callable[[IpsConfig | None], MarketDataProvider] | None,
    ips_config: IpsConfig | None,
    history_dir: Path,
) -> tuple[MarketDataProvider | None, FeedInputs, str | None]:
    """Build the provider and read the feed once, containing any failure.

    A provider that cannot be built, or a cache that cannot be read, must
    not stop the *load*: the failure becomes an error string, the book is
    priced from the recorded history alone, and ``/health`` and the pages
    say why. Only ``MarketDataError`` is an expected "nothing cached"
    (``read_feed`` turns it into an empty reading); anything else here is a
    fault, logged with its traceback.
    """
    provider: MarketDataProvider | None = None
    try:
        if factory is not None:
            provider = factory(ips_config)
        return provider, read_feed(provider, ips_config, history_dir), None
    except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: priced from the history, and reported
        _logger.exception(
            "reading the pricing feed failed; pricing from the recorded "
            "history",
        )
        error = f"reading the pricing feed failed: {type(exc).__name__}: {exc}"
    try:
        history = read_recent_sessions(history_dir)
    except Exception:  # pylint: disable=broad-exception-caught  # contained: reported as unpriced
        _logger.exception("reading the chain history failed too")
        history = ()
    return provider, FeedInputs(history=history), error


@dataclass(frozen=True)
class FailedWrite:
    """A change the book holds that was not saved (#573).

    Attributes:
        in_history: Whether the position history records it.

    """

    in_history: bool


class ProgramState:  # pylint: disable=too-many-public-methods
    # A lock-wrapped facade over the saved record: one public method per
    # change an operator can make, so the count tracks the book's own
    # mutator surface rather than growing responsibilities.
    """Owns the one shared saved book, its priced form, and ``IpsConfig``.

    Construct via :meth:`load`, not directly — the constructor takes
    already-resolved objects so ``load`` can keep all the "file missing /
    invalid" fallback logic in one place.
    """

    def __init__(  # pylint: disable=too-many-arguments
        self,
        *,
        record: BookRecord,
        valuation_date: datetime,
        loaded_from: Path | None,
        ips_config: IpsConfig | None,
        serializer: PortfolioSerializer,
        default_exercise_style: ExerciseStyle | None,
        state_path: Path,
        ips_path: Path,
        ips_load_error: str | None = None,
        ips_example_value_lines: int = 0,
        written_by: str | None = None,
        loaded_at: str | None = None,
        loaded_mtime: float | None = None,
        history: HistoryStore | None = None,
        market_data: MarketDataProvider | None = None,
        feed: FeedInputs | None = None,
        feed_error: str | None = None,
        follows_program_day: bool = False,
    ) -> None:
        """Wrap already-resolved state; prefer :meth:`load`.

        ``history`` is ``None`` only for a state constructed directly,
        e.g. in a test; :meth:`load` always attaches one. Without it,
        nothing is journaled.

        ``market_data`` and ``feed`` are the provider and what it held when
        the process started (9b); without them the book is not priced.
        ``feed_error`` says why reading the feed failed, when it did.

        ``follows_program_day`` is set by :meth:`load`: a process that outlives
        midnight in the program's zone prices on the new day from then on
        (:meth:`_follow_program_day`). A state built directly, as a test does,
        keeps the date it was given.
        """
        self._history = history
        self._record = record
        self._valuation_date = valuation_date
        self._follows_program_day = follows_program_day
        self._loaded_from = loaded_from
        self._ips_config = ips_config
        self._ips_path = ips_path
        self._ips_load_error = ips_load_error
        self._ips_example_value_lines = ips_example_value_lines
        self._serializer = serializer
        self._default_exercise_style = default_exercise_style
        self._dirty = False
        self._failed_write: FailedWrite | None = None
        # RLock, not Lock: the mutators nest into _mutate_and_save() ->
        # save_if_dirty(), and import_portfolio() nests into both, so a
        # non-reentrant lock would deadlock on the first mutation (#299).
        self._lock = threading.RLock()
        # #355: where the shared state file lives, and what this instance
        # last knew about it — who wrote it, and its mtime at that moment.
        # _own_mtime is updated on every write this instance makes (see
        # _mutate_and_save), so external_write_detected() only fires on a
        # change *this* process didn't make.
        self._state_path = state_path
        self._written_by = written_by
        self._loaded_at = loaded_at
        self._own_mtime = loaded_mtime
        # The record above is what is saved. The priced book below is what
        # every reader sees. Prices are read once, here, at process start.
        self._market_data = market_data
        self._feed = feed if feed is not None else FeedInputs()
        self._feed_error = feed_error
        self._resolved_at = program_now(self._timezone())
        self._resolution: ResolvedInputs
        self._view: OptionPortfolio | None
        self._rebuild_view()

    @classmethod
    def load(
        cls,
        export_dir: Path,
        *,
        ips_path: str | Path = Path("config/ips.yaml"),
        default_exercise_style: ExerciseStyle | None = None,
        writer_label: str = "app",
        examples_dir: Path | None = None,
        history_dir: Path | None = None,
        market_data: Callable[[IpsConfig | None], MarketDataProvider]
        | None = None,
    ) -> ProgramState:
        """Load the shared program state from ``export_dir``.

        Reads ``export_dir/program_state.json`` if present; otherwise starts
        an empty book and says so via a log record — startup never
        fabricates an empty portfolio silently.

        Args:
            export_dir: Directory holding the shared state file (and where
                autosaves are written).
            ips_path: Path to the hedge program policy file; ``str`` or
                ``Path``, matching ``load_ips_config`` (#182). If missing or
                invalid, ``ips_config`` is ``None`` and loading still
                succeeds — this never raises for that reason.
            examples_dir: The `/design` import picker's second listed
                source (#325), alongside *export_dir* itself. Defaults to
                ``_DEFAULT_EXAMPLES_DIR``; pass an explicit (e.g. empty)
                directory in a test to isolate it from the repo's real
                example portfolios.
            default_exercise_style: Exercise style applied to positions in
                the loaded file that have no explicit ``exercise_style``.
                When ``None`` (the default) and an IPS loaded, this is
                taken from ``ips_config.pricing.exercise_style`` (#295) —
                pass an explicit value only to override the program's own
                policy.
            writer_label: Identifies this process in every export it
                writes from here on (#355) — e.g. ``"app"`` for the live
                worker, ``"import_portfolio_cli"`` for the importer.
                Every history record this instance writes carries it too.
            history_dir: Where the position history lives (#313).
                Defaults to ``export_dir/history``, which is what puts
                it inside the nightly offsite backup.
            market_data: Builds the read-only provider from the loaded IPS
                (its TTL is policy, so it cannot be built before the IPS is
                read), e.g. ``read_only_provider_for``. The process reads
                the feed once, here; the book file is never changed by it.
                A provider that cannot be built, or a feed that cannot be
                read, never stops the load: the book is priced from the
                recorded history, or not at all, and :attr:`resolution` says
                why. (The pages still need a provider to read market data
                through, so a caller that gets none back builds its own, as
                ``wsgi`` and the digest do.)

        Returns:
            A ready-to-use ``ProgramState``.

        """
        resolved_examples_dir = (
            examples_dir if examples_dir is not None else _DEFAULT_EXAMPLES_DIR
        )
        serializer = PortfolioSerializer(
            export_dir=export_dir,
            examples_dir=resolved_examples_dir,
            writer_label=writer_label,
        )
        state_path = export_dir / STATE_FILENAME

        # Policy is read before the book, because the book's valuation date
        # depends on it: `program.timezone` decides which day's close the
        # positions are priced against (#182). Without an IPS the program
        # falls back to the US equity calendar, not to the server's UTC.
        ips_path = Path(ips_path)
        ips_load_error: str | None = None
        try:
            ips_config = load_ips_config(ips_path)
        except IpsConfigError as exc:
            _logger.warning(
                "ips.yaml unavailable, continuing without it: %s",
                exc,
            )
            ips_config = None
            # #385: carried forward, not discarded. IpsConfigError's own
            # messages are already written to be operator-readable
            # (ips_config.py's _require_field / band checks), and the
            # operator meeting this failure is looking at a page, not a
            # terminal — reaching the log meant an SSH hop plus
            # `docker compose logs app` for one str(exc).
            ips_load_error = str(exc)

        # #295: an explicit caller override always wins; otherwise the
        # program's own policy sets the style positions get when they don't
        # carry one of their own. Before this, every real boot path (wsgi.py,
        # weekly_report.py, import_portfolio.py's initial ProgramState.load()
        # call) left this None regardless of what pricing.exercise_style
        # said, because ips_config was loaded here and then never consulted
        # for it — only unit tests that constructed the portfolio directly
        # (or passed default_exercise_style= explicitly) exercised the wired
        # case, so the gap shipped with a green suite.
        if default_exercise_style is None and ips_config is not None:
            default_exercise_style = ips_config.pricing.exercise_style

        as_of = program_trading_date(
            ips_config.program.timezone if ips_config is not None else None,
        )

        loaded_from: Path | None
        written_by: str | None = None
        loaded_at: str | None = None
        loaded_mtime: float | None = None
        if state_path.exists():
            result = serializer.import_from_json(
                state_path,
                default_exercise_style=default_exercise_style,
            )
            record = result["record"]
            loaded_from = state_path
            metadata = result.get("metadata") or {}
            written_by = metadata.get("written_by")
            loaded_at = metadata.get("exported_at")
            loaded_mtime = state_path.stat().st_mtime
            # #355: a file written by a different process than this one is
            # exactly the field-test near-miss — surface it at boot, since
            # that's when the wrong value would silently become live.
            if written_by is not None and written_by != writer_label:
                _logger.warning(
                    "Loaded shared program state from %s, written by "
                    "'%s' at %s — not this process ('%s'). If that write "
                    "happened after this worker last saved, this boot "
                    "picked up whatever that other process wrote.",
                    state_path,
                    written_by,
                    loaded_at,
                    writer_label,
                )
            else:
                _logger.info(
                    "Loaded shared program state from %s",
                    state_path,
                )
        else:
            record = BookRecord(
                symbol=(
                    ips_config.program.instrument
                    if ips_config is not None
                    else "SPX"
                ),
            )
            loaded_from = None
            _logger.info(
                "No saved state at %s — starting an empty book",
                state_path,
            )

        provider, feed, feed_error = _read_feed_once(
            market_data,
            ips_config,
            export_dir / CHAIN_HISTORY_DIRNAME,
        )

        return cls(
            record=record,
            valuation_date=as_of,
            loaded_from=loaded_from,
            ips_config=ips_config,
            serializer=serializer,
            default_exercise_style=default_exercise_style,
            state_path=state_path,
            ips_path=ips_path,
            ips_load_error=ips_load_error,
            ips_example_value_lines=(
                count_example_value_lines(ips_path)
                if ips_config is not None
                else 0
            ),
            written_by=written_by,
            loaded_at=loaded_at,
            loaded_mtime=loaded_mtime,
            history=HistoryStore(
                history_dir
                if history_dir is not None
                else export_dir / HISTORY_DIRNAME,
            ),
            market_data=provider,
            feed=feed,
            feed_error=feed_error,
            follows_program_day=True,
        )

    @property
    def history(self) -> HistoryStore | None:
        """The position-history store this state journals to (#313)."""
        return self._history

    def _follow_program_day(self) -> None:
        """Price on the program's day when midnight has passed since start.

        The feed is read once, at start, and stays that reading: only the
        *date* moves. Without this the queue, which judges expiry on the
        program's day, said "Settle" for a lot the roll records, the Roll
        plan and the Decisions list, which read the date the process
        started on, still called ROLL NOW, until the nightly restart (#578).
        The rebuild re-resolves from the readings the process already holds,
        as an edit does, and reads no price.
        """
        if not self._follows_program_day:
            return
        today = program_trading_date(self._timezone())
        if today.date() <= self._valuation_date.date():
            return
        with self._lock:
            if today.date() <= self._valuation_date.date():
                return  # another thread moved it first
            self._valuation_date = today
            self._rebuild_view()

    @property
    def priced(self) -> bool:
        """Whether there is a priced book to read."""
        self._follow_program_day()
        return self._view is not None

    @property
    def portfolio(self) -> OptionPortfolio:
        """The live priced book. **Deliberately unlocked** (#299).

        Reading the attribute is a single load, so this never hands back a
        torn *reference* — even mid-``import_portfolio``, a caller gets
        either the old book or the new one. What it does not promise is
        that the object's *interior* holds still: an edit on another thread
        rebuilds it.

        That is the accepted trade, not an oversight. Taking the lock here
        would be the real regression — a page render prices the whole book
        while holding the portfolio, so a locked reader would queue
        mutators behind renders and renders behind saves. Renders tolerate
        a slightly stale book; they do not tolerate blocking.

        Built from :attr:`record` and :attr:`resolution`. A lot no price
        could be found for is not among its ``positions`` but in its
        ``unpriced_legs``. It is never saved.

        Priced on the program's day: after midnight in the program's zone the
        date moves on without a restart, and the prices stay the ones read at
        start (#578).

        Raises:
            UnpricedBookError: Nothing prices the book (:attr:`priced`).

        """
        self._follow_program_day()
        view = self._view
        if view is None:
            reason = (
                self._resolution.error or "no spot or no rate from the feed"
            )
            raise UnpricedBookError(f"the book is not priced: {reason}")
        return view

    @property
    def record(self) -> BookRecord:
        """The saved book: immutable, so safe to read from any thread."""
        return self._record

    @property
    def valuation_date(self) -> datetime:
        """The program date the book is priced on.

        The day the process started on, until midnight in the program's zone
        passes: then the new day (#578).
        """
        self._follow_program_day()
        return self._valuation_date

    @property
    def feed(self) -> FeedInputs:
        """What the feed held when the process read it."""
        return self._feed

    @property
    def resolution(self) -> ResolvedInputs:
        """Each effective input and where it came from (9b).

        Decided once, when the process started, and re-derived from the
        same readings after an edit. A reload of a page does **not** read
        new prices: only a restart does. Its ages are the start-up ones; ask
        ``feed_alarm``/``sessions_behind`` for the age now.
        """
        self._follow_program_day()
        return self._resolution

    @property
    def market_data(self) -> MarketDataProvider | None:
        """The provider the feed was read through, or ``None`` (9b)."""
        return self._market_data

    @property
    def default_exercise_style(self) -> ExerciseStyle | None:
        """The style the priced book is built with (#295)."""
        return self._default_exercise_style

    @property
    def ips_config(self) -> IpsConfig | None:
        """The hedge program policy, loaded once at startup. Read-only."""
        return self._ips_config

    @property
    def ips_path(self) -> Path:
        """The policy file this instance was loaded with (#385).

        Recorded whether or not it loaded — ``load`` previously took this
        and discarded it, so nothing said *which* file was tried. The
        pages name it when reporting a load failure, since the operator's
        first question is which ``ips.yaml`` this is.
        """
        return self._ips_path

    @property
    def ips_load_error(self) -> str | None:
        """Why ``ips.yaml`` did not load, or ``None`` if it did (#385).

        The ``IpsConfigError`` message itself, carried structurally from
        the ``except`` block in :meth:`load` — never re-derived from log
        text. ``None`` covers both "it loaded" and "no policy file was
        involved at all" (a test constructing this directly); callers
        distinguish those via :attr:`ips_config`.
        """
        return self._ips_load_error

    @property
    def ips_example_value_lines(self) -> int:
        """How many lines of the loaded ``ips.yaml`` still say EXAMPLE VALUE.

        Counted once, when the file was read, so it describes the policy
        this process runs on and not whatever the file says now. ``0`` when
        no policy loaded: that case has its own message.
        """
        return self._ips_example_value_lines

    @property
    def dirty(self) -> bool:
        """Whether the in-memory portfolio differs from the last save.

        Normally ``False`` immediately after any mutation, since every
        mutator autosaves itself. Becomes ``True`` only when an autosave
        attempt itself fails.

        Program-wide, not per-caller: one shared book means one flag. Under
        concurrency that has a visible consequence — a failed save on one
        thread leaves this ``True``, which makes another thread's
        ``import_portfolio`` refuse until it passes ``confirm=True``. The
        refusal is correct (there really are unsaved changes) even though
        the second operator did not cause them.
        """
        return self._dirty

    @property
    def loaded_from(self) -> Path | None:
        """The state file this instance was loaded from, or ``None``."""
        return self._loaded_from

    @property
    def state_path(self) -> Path:
        """Where this instance's shared state file lives (#355).

        Set at construction whether or not the file existed yet — this is
        the path a save would write to, not just one it has read from.
        """
        return self._state_path

    @property
    def written_by(self) -> str | None:
        """Who wrote the state file this instance last knew about (#355).

        The ``metadata.written_by`` label from the load, updated after
        every save this instance makes. ``None`` for a fresh book with no
        file yet, or a file that predates this field.
        """
        return self._written_by

    @property
    def loaded_at(self) -> str | None:
        """When the known-about state file was last written (#355).

        The ``metadata.exported_at`` timestamp from the load, updated
        after every save this instance makes. ``None`` for a fresh book.
        """
        return self._loaded_at

    def external_write_detected(self) -> bool:
        """Whether ``state_path`` changed since this instance last knew.

        True when the file's on-disk mtime no longer matches what this
        instance last loaded or wrote — i.e. another process (the CLI
        importer, most likely) has written it since. **Deliberately
        unlocked**, like :attr:`portfolio` (#299/#355): this is a liveness
        signal, not a mutation, so it must stay cheap enough to sit behind
        ``/health`` — one ``Path.stat()``, no lock, no reprice. A stale
        read costs at most one late warning, never a torn book.

        Returns:
            ``False`` if the file doesn't exist, or its mtime matches what
            this instance last recorded. ``True`` otherwise.

        """
        try:
            current_mtime = self._state_path.stat().st_mtime
        except FileNotFoundError:
            return False
        if self._own_mtime is None:
            return True
        return current_mtime != self._own_mtime

    @property
    def failed_write(self) -> FailedWrite | None:
        """The latest change left unsaved by a failed write, if any.

        A new object per failure, so a caller compares it with what it read
        before its own write.
        """
        return self._failed_write

    def save_if_dirty(self) -> bool:
        """Atomically persist to ``exports/program_state.json`` if dirty.

        Holds the state lock across the whole check-build-write-clear
        sequence, not just the flag (#299). The write itself was already
        atomic; what needed protecting is that a slow snapshot could
        otherwise land on top of a newer one and clear ``dirty`` with the
        newer change missing.

        Returns:
            Whether a write happened.

        """
        with self._lock:
            if not self._dirty:
                return False
            self._serializer.export_to_json(
                self._record,
                filename=STATE_FILENAME,
            )
            self._dirty = False
            # #355: this instance just became the file's most recent
            # writer — record that so a later external_write_detected()
            # only fires on a change this instance didn't make itself.
            mtime = self._state_path.stat().st_mtime
            self._own_mtime = mtime
            self._written_by = self._serializer.writer_label
            self._loaded_at = datetime.fromtimestamp(
                mtime,
                tz=UTC,
            ).isoformat()
            return True

    def export_snapshot(self, filename: str, *, fmt: str = "json") -> Path:
        """Write a point-in-time copy of the saved book to *filename*.

        Unlike the mutators, this never touches ``dirty`` — it's a
        read-only snapshot for the operator to download, not a change to
        the live book, and it goes through this class's own serializer rather
        than a second ``PortfolioSerializer`` pointed at the same directory,
        so it stays inside the guarded session layer.

        Takes the same lock as the mutators (#299) — an operator must never
        download a book that never existed — but still never touches
        ``dirty``, since this is a copy, not a change to the live book. The
        cost is that an export blocks a concurrent edit for its duration;
        that is the point of a point-in-time snapshot, not a side effect.

        Args:
            filename: Name of the file to write under this state's
                export directory. Should not be ``STATE_FILENAME`` — a
                snapshot is a separate artifact, not the autosave slot.
            fmt: ``"json"`` (default) or ``"yaml"`` (#325) — YAML matches
                the hand-edited/example files an operator actually diffs
                an export against. The two share one importable shape
                (``PortfolioSerializer._build_export_data``), so which one
                is written is presentation, not a round-trip concern.

        Returns:
            Path to the written file.

        Raises:
            ValueError: ``fmt="yaml"`` but PyYAML isn't installed
                (defensive — it's a main-group dependency, so this
                shouldn't fire in practice).

        """
        with self._lock:
            if fmt == "yaml":
                path = self._serializer.export_to_yaml(
                    self._record,
                    filename=filename,
                )
                if path is None:
                    raise ValueError(
                        "PyYAML not installed; cannot export to YAML.",
                    )
                return path
            return self._serializer.export_to_json(
                self._record,
                filename=filename,
            )

    def list_import_candidates(self) -> list[ImportCandidate]:
        """List server-side files `/design`'s import picker can offer.

        Sources: this state's own export directory (autosaves and prior
        snapshot exports) and ``examples_dir`` (bundled example
        portfolios) — the two sources #325 asks for — each via the
        serializer's own directory listing
        (:meth:`PortfolioSerializer.list_available_files`). The live
        autosave file (``STATE_FILENAME``) is excluded: re-importing the
        running book onto itself isn't a meaningful choice. Sorted
        newest-first.

        Read-only, and deliberately takes no lock — same posture as
        :attr:`portfolio` and :meth:`external_write_detected`: a listing
        that's a moment stale costs nothing, since the confirm-gated
        import that follows re-reads the chosen file fresh.
        """
        candidates: list[ImportCandidate] = []
        for directory in (
            self._serializer.export_dir,
            self._serializer.examples_dir,
        ):
            if directory is None:
                continue
            available = self._serializer.list_available_files(directory)
            for path in [*available["json"], *available["yaml"]]:
                if path.name == STATE_FILENAME:
                    continue
                candidates.append(
                    ImportCandidate(
                        path=path,
                        modified_at=datetime.fromtimestamp(
                            path.stat().st_mtime,
                            tz=UTC,
                        ),
                    ),
                )
        candidates.sort(key=lambda c: c.modified_at, reverse=True)
        return candidates

    def _mutate_and_save(self) -> None:
        """Reprice the changed record, then save it.

        In that order: a save that raises leaves the record changed and
        ``dirty``, and the priced book must already show the same lots.
        """
        with self._lock:
            self._dirty = True
            self._rebuild_view()
            self.save_if_dirty()

    def _opening_fills(self) -> tuple[dict[str, OpeningFill], str | None]:
        """Read each lot's opening fill from the history. Never raises.

        Returns:
            The fills by ``position_id``, and why the history could not be
            read, or ``None``.

        """
        if self._history is None:
            return {}, None
        try:
            fills = self._history.load().fills
        except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: only the fill rung needs it
            _logger.exception("reading the position history for fills failed")
            return {}, (
                "the position history could not be read, so no lot is priced "
                f"from its fill: {type(exc).__name__}: {exc}"
            )
        return {
            fill.position_id: OpeningFill(
                position_id=fill.position_id,
                price_per_share=fill.price_per_share,
                session=fill.trade_date,
            )
            for fill in fills
            if fill.kind is FillKind.OPEN and fill.price_per_share is not None
        }, None

    def _rebuild_view(self) -> None:
        """Re-resolve the inputs and rebuild the priced book. Never raises.

        Called once at construction and at the tail of every change to the
        record. The feed is **not** read again: a re-resolution after an
        edit uses the readings the process took at start, so a page can
        never see two chains. A resolver fault is retried on the recorded
        history alone; if nothing can price the book there is no priced book,
        and :attr:`resolution` says why.
        """
        with self._lock:
            self._resolution, self._view = self._price_record(self._record)

    def _price_record(
        self,
        record: BookRecord,
    ) -> tuple[ResolvedInputs, OptionPortfolio | None]:
        """Price *record* on the feed read at start. Never raises.

        The one route from a record to a priced book: :meth:`_rebuild_view`
        keeps the result, and :meth:`priced_after_review` shows it to a
        reader before Confirm without keeping it (#674).

        Returns:
            What the record resolves to, and the priced book, or ``None``
            when nothing prices it.

        """
        with self._lock:
            policy = (
                self._ips_config.pricing_feed
                if self._ips_config is not None
                else None
            )
            fills, history_error = self._opening_fills()
            book = BookInputs.from_record(record)
            legs = leg_terms(record)
            resolution, fault = resolve_safely(
                book=book,
                legs=legs,
                fills=fills,
                policy=policy,
                feed=self._feed,
                program_date=self._valuation_date.date(),
                resolved_at=self._resolved_at,
            )
            if fault is not None:
                _logger.error(
                    "resolving the pricing inputs failed",
                    exc_info=fault,
                )
            for extra in (self._feed_error, history_error):
                if extra is not None:
                    resolution = replace(
                        resolution,
                        error=(
                            extra
                            if resolution.error is None
                            else f"{resolution.error}; {extra}"
                        ),
                    )
            try:
                view = price_book(
                    record,
                    resolution,
                    valuation_date=self._valuation_date,
                    default_exercise_style=self._default_exercise_style,
                )
            except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: reported as unpriced
                _logger.exception("building the priced book failed")
                resolution = ResolvedInputs.unpriced(
                    book,
                    resolved_at=self._resolved_at,
                    error=f"{type(exc).__name__}: {exc}",
                    legs=legs,
                )
                view = None
            if view is not None:
                view.vol_source, surface_error = self._candidate_vol_source(
                    view,
                )
                if surface_error is not None:
                    resolution = replace(
                        resolution,
                        surface_error=surface_error,
                    )
            return resolution, view

    def priced_after_review(
        self,
        submission: ReviewSubmission,
    ) -> OptionPortfolio | None:
        """Price the book as confirming *submission* would leave it (#674).

        A shadow: the saved record, the priced book and the resolution are
        untouched, and nothing is journaled. It is the same record
        :meth:`record_review` would write, priced by the same route.

        Returns:
            The book Confirm would price, or ``None`` when nothing could
            price it (the feed cannot supply what the override stood in
            for).

        """
        with self._lock:
            shadow = self._reviewed(
                self._record,
                submission,
                program_now(self._timezone()),
            )
            return self._price_record(shadow)[1]

    def _candidate_vol_source(
        self,
        view: OptionPortfolio,
    ) -> tuple[ChainVolSource | None, str | None]:
        """Build where candidates get their volatility, or ``None`` (D3).

        The newest **cached** chain's smile, at the rate and yield the book
        is priced on, so a candidate at a held strike and expiry gets exactly
        the held leg's IV. With no cached chain, candidates are unmeasured.
        Never raises: a failure is logged **and returned as a message**, so
        the pages say why candidates are not priced.

        Returns:
            ``(surface, error)``: the surface or ``None``, and why it could
            not be built, or ``None`` when there was nothing to build or it
            was built.

        """
        policy = (
            self._ips_config.pricing_feed
            if self._ips_config is not None
            else None
        )
        chain = self._feed.chain
        if policy is None or chain is None:
            return None, None
        try:
            return (
                ChainVolSource(
                    chain.value,
                    risk_free_rate=view.risk_free_rate,
                    dividend_yield=view.dividend_yield,
                    feed=policy,
                    now=self._resolved_at,
                ),
                None,
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: candidates are unmeasured
            _logger.exception(
                "building the candidate volatility surface failed"
            )
            return None, f"{type(exc).__name__}: {exc}"

    # ── Position history (#313) ─────────────────────────────────────────

    @property
    def program_timezone(self) -> ZoneInfo:
        """The program's zone: the IPS's, or the exchange's with no IPS.

        What every instant a reader sees is shown in, so a surface asks the
        state rather than reaching for a module default.
        """
        return self._timezone() or DEFAULT_PROGRAM_TIMEZONE

    def _timezone(self) -> ZoneInfo | None:
        if self._ips_config is None:
            return None
        return self._ips_config.program.timezone

    def _program_date(self, instant: datetime | None = None) -> date:
        """Return the program trading date, of *instant* or of now."""
        if instant is not None and instant.tzinfo is None:
            return instant.date()
        return program_trading_date(self._timezone(), now=instant).date()

    def _check_history_readable(self) -> None:
        """Fail before mutating if the history cannot take a record."""
        if self._history is not None:
            self._history.load()

    def _journal_and_save(
        self,
        records: Sequence[Fill | BookEdit],
        *,
        previous: BookRecord,
    ) -> None:
        """Journal *records* for a mutation already applied, then save.

        Called under the lock, after the in-memory book has changed. See
        the module docstring's "Position history" for why the order is
        mutate, journal, save, and what happens when the journal write
        fails.
        """
        if self._history is not None:
            try:
                self._history.append_events(records)
            except Exception:
                if not self._revert_unjournaled_change(previous):
                    self._failed_write = FailedWrite(in_history=False)
                raise
        # The change is applied and unsaved until the save clears this, so
        # nothing that raises below can read as saved.
        self._dirty = True
        try:
            self._mutate_and_save()
        except Exception:
            if not self._dirty:
                # The file was written: only the bookkeeping after it failed.
                _logger.exception("The book was saved, then an error followed")
                return
            self._failed_write = FailedWrite(
                in_history=self._history is not None,
            )
            raise

    def _revert_unjournaled_change(self, previous: BookRecord) -> bool:
        """Put the book back to its last save after a failed journal write.

        Only when the state file on disk is exactly what this instance
        last wrote or loaded, and nothing was unsaved before: then
        *previous* **is** that save, and restoring it undoes the change
        cleanly. Otherwise restoring would lose something, so the change is
        kept, marked unsaved, and left for ``reconcile_book`` to report.

        **Never raises.** This runs inside the caller's ``except``, so a
        raise here would replace the journal error the operator needs to see
        — and skip the ``dirty`` flag below, leaving ``/health`` reporting
        "no unsaved changes" over a book that holds one.

        Returns:
            Whether the change was undone.

        """
        try:
            on_disk: float | None = self._state_path.stat().st_mtime
        except OSError:
            on_disk = None
        if (
            not self._dirty
            and on_disk is not None
            and on_disk == self._own_mtime
        ):
            self._record = previous
            self._rebuild_view()
            _logger.error(
                "Position history write failed; the book was reverted to "
                "its last save so the two still agree",
            )
            return True
        self._dirty = True
        self._rebuild_view()
        _logger.error(
            "Position history write failed and the book could not be "
            "reverted safely; the change is unsaved and the history does "
            "not record it",
        )
        return False

    def _edit(  # pylint: disable=too-many-arguments
        self,
        kind: EditKind,
        *,
        position_id: str | None,
        before: tuple[ContractTerms, int] | None,
        after: tuple[ContractTerms, int] | None,
        detail: str,
    ) -> BookEdit:
        return BookEdit(
            event_id=new_event_id(),
            kind=kind,
            effective_date=self._program_date(),
            recorded_at=program_now(self._timezone()),
            written_by=self._serializer.writer_label,
            position_id=position_id,
            before=before[0] if before else None,
            after=after[0] if after else None,
            quantity_before=before[1] if before else None,
            quantity_after=after[1] if after else None,
            detail=detail,
        )

    def _fill(  # pylint: disable=too-many-arguments
        self,
        kind: FillKind,
        leg: LegRecord,
        *,
        quantity: int,
        price_per_share: float | None,
        fees: float | None,
        trade_date: date,
        reason: CloseReason | None = None,
        roll_id: str | None = None,
        note: str | None = None,
    ) -> Fill:
        return Fill(
            event_id=new_event_id(),
            kind=kind,
            trade_date=trade_date,
            recorded_at=program_now(self._timezone()),
            written_by=self._serializer.writer_label,
            position_id=leg.position_id,
            terms=ContractTerms.from_leg(leg),
            quantity=quantity,
            price_per_share=price_per_share,
            fees=fees,
            reason=reason,
            roll_id=roll_id,
            note=note,
        )

    @staticmethod
    def _lot(leg: LegRecord) -> tuple[ContractTerms, int]:
        return ContractTerms.from_leg(leg), int(leg.quantity)

    @staticmethod
    def _describe_lot(lot: tuple[ContractTerms, int]) -> str:
        terms, quantity = lot
        size = format_number(quantity, signed=True)
        return f"{size} x {terms.describe()}"

    # ── Mutators ────────────────────────────────────────────────────────

    def set_underlying_quantity(self, underlying_quantity: float) -> None:
        """Record the underlying notional position being hedged."""
        with self._lock:
            self._record = replace(
                self._record,
                underlying_quantity=underlying_quantity,
            )
            self._mutate_and_save()

    def set_dividend_yield(
        self,
        value: float,
        *,
        confirm: bool = False,
    ) -> None:
        """Set the typed dividend yield, and record it as confirmed now.

        The one pricing input a person types. Confirm-gated: it changes what
        every number on every page is priced on. Not journaled: it moves the
        marks, not the book.

        Args:
            value: The continuous yield, as a fraction.
            confirm: Must be ``True``.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If *value* is not a finite number.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "the dividend yield changes what the book is priced on; pass "
                "confirm=True",
            )
        with self._lock:
            self._record = replace(
                self._record,
                dividend_yield=DividendYield(
                    value,
                    confirmed_at=program_now(self._timezone()),
                ),
            )
            self._mutate_and_save()

    def record_review(
        self,
        submission: ReviewSubmission,
        *,
        confirm: bool = False,
    ) -> ReviewRecord:
        """Record a quarterly review: one confirm for everything in it (B7).

        Stamps the dividend yield as confirmed (changing it if the
        submission does), stamps each kept override as reviewed, removes the
        cleared ones, and journals one :class:`ReviewRecord` with one
        :class:`BreachDecision` per decision. Mutate, journal, save: a
        failed journal write puts the book back, as a trade's does.

        Args:
            submission: What the operator confirmed.
            confirm: Must be ``True``.

        Returns:
            The review as recorded.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If this program keeps no history or has no policy,
                the overrides named are not exactly those active, or a
                decision is incomplete or dated in the past.
            HistoryCorruptError: If the existing record cannot be read.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "a review changes what is confirmed and decided; pass "
                "confirm=True",
            )
        with self._lock:
            history = self._history
            policy = self._ips_config
            if history is None or policy is None:
                raise ValueError(
                    "a review needs a policy and a history to record it in",
                )
            log = history.load_reviews()
            self._check_overrides_named(submission)
            now = program_now(self._timezone())
            today = self._program_date(now)
            decisions = tuple(
                self._decision(draft, log, policy=policy, now=now)
                for draft in submission.decisions
            )
            for decision in decisions:
                if decision.act_by is not None and decision.act_by < today:
                    raise ValueError(
                        f"{decision.metric}: the act-by date is in the past",
                    )
            previous = self._record
            record = ReviewRecord(
                review_id=new_record_id(),
                reviewed_at=now,
                written_by=self._serializer.writer_label,
                dividend_before=previous.dividend_yield.value,
                dividend_after=submission.dividend_yield,
                overrides_kept=tuple(sorted(submission.keep_overrides)),
                overrides_cleared=tuple(sorted(submission.clear_overrides)),
                decision_ids=tuple(d.decision_id for d in decisions),
            )
            self._record = self._reviewed(previous, submission, now)
            try:
                history.append_review(record, decisions)
            except Exception:
                self._revert_unjournaled_change(previous)
                raise
            self._mutate_and_save()
            return record

    def _check_overrides_named(self, submission: ReviewSubmission) -> None:
        """Refuse a review that does not name exactly the active overrides."""
        active = set()
        if self._record.spot_override is not None:
            active.add("book.spot")
        active |= {
            f"leg.{leg.position_id}.iv"
            for leg in self._record.legs
            if leg.volatility_override is not None
        }
        named = submission.keep_overrides | submission.clear_overrides
        if (
            named != active
            or submission.keep_overrides & submission.clear_overrides
        ):
            raise ValueError(
                "the overrides have changed since this review was drawn; "
                "reload the page and review them again",
            )

    def _decision(
        self,
        draft: DecisionDraft,
        log: ReviewLog,
        *,
        policy: IpsConfig,
        now: datetime,
    ) -> BreachDecision:
        """Turn one choice on the form into the record of it."""
        standing = log.standing_decision(draft.metric)
        return BreachDecision(
            decision_id=new_record_id(),
            metric=draft.metric,
            direction=draft.direction,
            choice=draft.choice,
            decided_at=now,
            written_by=self._serializer.writer_label,
            reason=draft.reason.strip(),
            revisit_if=draft.revisit_if.strip(),
            review_by=review_by(self._program_date(now), policy.review),
            act_by=draft.act_by,
            band_at_decision=draft.band,
            reading_at_decision=draft.reading,
            supersedes=None if standing is None else standing.decision_id,
        )

    @staticmethod
    def _reviewed(
        record: BookRecord,
        submission: ReviewSubmission,
        now: datetime,
    ) -> BookRecord:
        """Return *record* as the review leaves it."""

        def _kept(key: str, pin: Override | None) -> Override | None:
            if pin is None or key in submission.clear_overrides:
                return None
            return replace(pin, reviewed_at=now)

        record = replace(
            record,
            dividend_yield=DividendYield(
                submission.dividend_yield,
                confirmed_at=now,
            ),
            spot_override=_kept("book.spot", record.spot_override),
        )
        for leg in record.legs:
            if leg.volatility_override is None:
                continue
            record = record.replace_leg(
                replace(
                    leg,
                    volatility_override=_kept(
                        f"leg.{leg.position_id}.iv",
                        leg.volatility_override,
                    ),
                ),
            )
        return record

    def set_input_override(
        self,
        kind: OverrideKind,
        value: float,
        *,
        reason: str,
        position_id: str | None = None,
        confirm: bool = False,
    ) -> None:
        """Pin your own spot or one option's IV above the feed (9b, D7).

        An emergency tool, for when the feed's number is wrong. The feed's
        value stops pricing that input until :meth:`clear_input_override`.
        Lasts until cleared; every surface lists it while it does. Not
        journaled: it moves the marks, not the book.

        Args:
            kind: ``SPOT``, or ``VOLATILITY`` for one option.
            value: Your value: an index level, or an IV as a fraction.
            reason: Why the feed's number is not being used; required, and
                said wherever the override is.
            position_id: The option, for ``VOLATILITY``.
            confirm: Must be ``True``. An override changes what every
                number on every page is priced on, so it is a deliberate act
                (the page asks first).

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If the value is not sensible, the reason is blank,
                or *position_id* is missing or unknown.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "an override changes what the book is priced on; pass "
                "confirm=True",
            )
        with self._lock:
            pin = Override(
                value,
                set_at=program_now(self._timezone()),
                reason=reason,
            )
            if kind is OverrideKind.SPOT:
                self._record = replace(self._record, spot_override=pin)
            else:
                leg = self._require_leg(position_id)
                self._record = self._record.replace_leg(
                    replace(leg, volatility_override=pin),
                )
            self._mutate_and_save()

    def clear_input_override(
        self,
        kind: OverrideKind,
        *,
        position_id: str | None = None,
        confirm: bool = False,
    ) -> None:
        """Let the feed price this input again (9b, D7).

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If *position_id* is missing or unknown.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "clearing an override changes what the book is priced on; "
                "pass confirm=True",
            )
        with self._lock:
            if kind is OverrideKind.SPOT:
                self._record = replace(self._record, spot_override=None)
            else:
                leg = self._require_leg(position_id)
                self._record = self._record.replace_leg(
                    replace(leg, volatility_override=None),
                )
            self._mutate_and_save()

    def _require_leg(self, position_id: str | None) -> LegRecord:
        """Return the held lot *position_id* names, else raise."""
        if position_id is None:
            raise ValueError("an IV override names the option it is for")
        try:
            return self._record.leg(position_id)
        except KeyError:
            raise ValueError(
                "that option is no longer in the book; pick it again",
            ) from None

    def remove_position(self, index: int, *, confirm: bool = False) -> None:
        """Remove a lot by its place in the book. Destructive: confirm=True.

        Journaled as a ``DELETE`` book edit: the lot leaves with no
        proceeds recorded. To record the cash, use :meth:`close_position`
        or :meth:`settle_position` instead.
        """
        if not confirm:
            raise ConfirmationRequiredError(
                "remove_position is destructive; pass confirm=True",
            )
        with self._lock:
            self._check_history_readable()
            previous = self._record
            if not 0 <= index < len(previous.legs):
                raise IndexError("Position index out of range")
            target = previous.legs[index]
            lot = self._lot(target)
            self._record = previous.without_leg(target.position_id)
            self._journal_and_save(
                [
                    self._edit(
                        EditKind.DELETE,
                        position_id=target.position_id,
                        before=lot,
                        after=None,
                        detail=(
                            f"{self._describe_lot(lot)} removed with no "
                            "proceeds recorded"
                        ),
                    ),
                ],
                previous=previous,
            )

    def clear_positions(self, *, confirm: bool = False) -> None:
        """Remove every lot. Destructive — requires confirm=True.

        Journaled as one ``DELETE`` book edit per lot.
        """
        if not confirm:
            raise ConfirmationRequiredError(
                "clear_positions is destructive; pass confirm=True",
            )
        with self._lock:
            self._check_history_readable()
            previous = self._record
            lots = [(leg.position_id, self._lot(leg)) for leg in previous.legs]
            self._record = replace(previous, legs=())
            self._journal_and_save(
                [
                    self._edit(
                        EditKind.DELETE,
                        position_id=position_id,
                        before=lot,
                        after=None,
                        detail=(
                            f"{self._describe_lot(lot)} removed by clearing "
                            "the book, with no proceeds recorded"
                        ),
                    )
                    for position_id, lot in lots
                ],
                previous=previous,
            )

    def import_portfolio(
        self,
        filepath: Path,
        *,
        default_exercise_style: ExerciseStyle | None = None,
        confirm: bool = False,
    ) -> None:
        """Replace the saved book from *filepath*.

        Refuses when there are unsaved changes unless ``confirm=True`` — an
        import would otherwise silently discard whatever hasn't been
        autosaved yet.

        The lock is held across the whole method, the parse of *filepath*
        included (#299). That is deliberate rather than merely simple: the
        ``dirty`` check and the book replacement have to be one atomic
        unit or another thread can dirty the book in the gap, and an import
        in flight *should* block concurrent edits — those edits are about to
        be discarded anyway. The cost is that a large or slow source file
        blocks mutators for the duration of the read.

        Journaled as one ``REPLACE`` book edit: the whole book changed
        with no fill, so lot-level reconciliation restarts at the next
        mark.

        Args:
            filepath: Path to a JSON or YAML book.
            default_exercise_style: Exercise style applied to positions with
                no explicit ``exercise_style``. Defaults to the style this
                ``ProgramState`` was loaded with.
            confirm: Must be ``True`` if ``dirty`` is currently ``True``.

        Raises:
            ConfirmationRequiredError: If ``dirty`` and not ``confirm``.

        """
        with self._lock:
            if self._dirty and not confirm:
                raise ConfirmationRequiredError(
                    "unsaved changes would be discarded; pass confirm=True",
                )
            self._check_history_readable()
            style = (
                default_exercise_style
                if default_exercise_style is not None
                else self._default_exercise_style
            )
            result = self._serializer.import_portfolio(
                filepath,
                default_exercise_style=style,
            )
            previous = self._record
            self._record = result["record"]
            self._journal_and_save(
                [
                    self._edit(
                        EditKind.REPLACE,
                        position_id=None,
                        before=None,
                        after=None,
                        detail=(
                            f"book replaced from {Path(filepath).name}: "
                            f"{format_count(len(previous.legs), 'lot')} "
                            "before, "
                            f"{len(self._record.legs)} after"
                        ),
                    ),
                ],
                previous=previous,
            )

    # ── Structures: which lots roll together (#565) ─────────────────────

    def group_structure(
        self,
        position_ids: Sequence[str],
        tag: str,
        *,
        confirm: bool = False,
    ) -> None:
        """Give held lots one structure tag, so they roll as one.

        No cash moves, and no lot's identity, contract, quantity or entry
        data changes. Journaled as one ``GROUP`` edit per lot, all or none.

        Args:
            position_ids: Two or more lots, none already in a structure.
            tag: The structure's name; no held lot may carry it.
            confirm: Must be ``True``.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            KeyError: If a lot is not in the book.
            ValueError: If the lots or the tag are refused. Nothing has
                changed.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "group_structure changes which lots roll together; pass "
                "confirm=True",
            )
        name = tag.strip()
        if not name:
            raise ValueError("a structure needs a tag")
        if len(set(position_ids)) != len(position_ids):
            raise ValueError("a lot is named twice")
        if len(position_ids) < 2:
            raise ValueError("a structure needs at least two lots")
        with self._lock:
            self._check_history_readable()
            previous = self._record
            legs = [previous.leg(position_id) for position_id in position_ids]
            tagged = [leg for leg in legs if leg.structure_id is not None]
            if tagged:
                raise ValueError(
                    f"{tagged[0].label()} is already in structure "
                    f"{tagged[0].structure_id!r}: ungroup it first",
                )
            if any(leg.structure_id == name for leg in previous.legs):
                raise ValueError(f"structure tag {name!r} is already in use")
            self._retag(legs, name, previous=previous)

    def ungroup_structure(self, tag: str, *, confirm: bool = False) -> None:
        """Remove a structure tag from every lot that carries it.

        The undo for a wrong grouping. All legs of the tag at once, so no
        part of a structure is left behind.

        Args:
            tag: The structure's name.
            confirm: Must be ``True``.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If no held lot carries *tag*.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "ungroup_structure changes which lots roll together; pass "
                "confirm=True",
            )
        with self._lock:
            self._check_history_readable()
            previous = self._record
            legs = [leg for leg in previous.legs if leg.structure_id == tag]
            if not legs:
                raise ValueError(f"no lot is in structure {tag!r}")
            self._retag(legs, None, previous=previous)

    def _retag(
        self,
        legs: Sequence[LegRecord],
        tag: str | None,
        *,
        previous: BookRecord,
    ) -> None:
        """Set *legs*' structure tag and journal it. Called under the lock."""
        record = previous
        edits: list[Fill | BookEdit] = []
        for leg in legs:
            record = record.replace_leg(replace(leg, structure_id=tag))
            lot = self._lot(leg)
            said = (
                f"grouped into structure {tag!r}"
                if tag is not None
                else f"removed from structure {leg.structure_id!r}"
            )
            edits.append(
                self._edit(
                    EditKind.GROUP,
                    position_id=leg.position_id,
                    before=lot,
                    after=lot,
                    detail=f"{self._describe_lot(lot)} {said}; no cash moved",
                ),
            )
        self._record = record
        self._journal_and_save(edits, previous=previous)

    # ── Trades, recorded with their cash (#313) ─────────────────────────

    def open_position(
        self,
        order: OpenOrder,
        *,
        trade_date: date | None = None,
        roll_id: str | None = None,
        note: str | None = None,
    ) -> LegRecord:
        """Open a lot and record the trade as an ``OPEN`` fill.

        Until the chain quotes the contract, the lot is priced at the IV
        this fill's price implies.

        Args:
            order: The contract, quantity, fill price and fees.
            trade_date: When it traded; today's program date if ``None``.
            roll_id: Links this open to the close it rolls from.
            note: Free text kept with the fill.

        Returns:
            The new lot.

        Raises:
            ValueError: The order names no contract this book can hold, e.g.
                an expired maturity. Nothing has changed.

        """
        with self._lock:
            self._check_history_readable()
            previous = self._record
            leg = self._leg_from_order(order, trade_date=trade_date)
            fill = self._open_fill(
                leg,
                order,
                trade_date=trade_date,
                roll_id=roll_id,
                note=note,
            )
            self._record = previous.with_leg(leg)
            self._journal_and_save([fill], previous=previous)
            return leg

    def close_position(  # pylint: disable=too-many-arguments
        self,
        position_id: str,
        *,
        contracts: int,
        price_per_share: float,
        fees: float,
        reason: CloseReason,
        trade_date: date | None = None,
        note: str | None = None,
        confirm: bool = False,
    ) -> None:
        """Close all or part of a lot and record the proceeds.

        Args:
            position_id: The lot.
            contracts: How many contracts to close, as a positive count.
                The direction comes from the lot: closing a long lot
                sells, closing a short lot buys back.
            price_per_share: The fill price.
            fees: Commissions and fees, ``>= 0``.
            reason: ``ROUTINE`` or ``MONETIZATION``: whether the proceeds
                reduce gross carry or are reported as a harvested gain.
            trade_date: When it traded; today's program date if ``None``.
            note: Free text kept with the fill.
            confirm: Must be ``True``; this removes contracts from the book.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            KeyError: If no lot has *position_id*.
            ValueError: If *contracts* is not between 1 and the lot size.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "close_position removes contracts; pass confirm=True",
            )
        with self._lock:
            self._check_history_readable()
            previous = self._record
            leg = previous.leg(position_id)
            held = int(leg.quantity)
            if not 0 < contracts <= abs(held):
                raise ValueError(
                    f"cannot close {contracts} of a {abs(held)}-contract lot",
                )
            direction = 1 if held > 0 else -1
            fill = self._fill(
                FillKind.CLOSE,
                leg,
                quantity=-direction * contracts,
                price_per_share=price_per_share,
                fees=fees,
                trade_date=trade_date or self._program_date(),
                reason=reason,
                note=note,
            )
            self._record = (
                previous.without_leg(position_id)
                if contracts == abs(held)
                else previous.replace_leg(
                    replace(leg, quantity=held - direction * contracts),
                )
            )
            self._journal_and_save([fill], previous=previous)

    def settle_position(  # pylint: disable=too-many-arguments
        self,
        position_id: str,
        *,
        settlement_per_share: float,
        fees: float,
        trade_date: date | None = None,
        note: str | None = None,
        confirm: bool = False,
    ) -> None:
        """Settle an expired lot and record the settlement cash.

        SPX options are European and cash-settled, so expiry, exercise and
        assignment are all settlements. A worthless expiry settles at
        ``0.0``. The lot leaves the book.

        Args:
            position_id: The lot.
            settlement_per_share: Intrinsic value per share at the
                settlement price; ``0.0`` when it expired worthless.
            fees: Commissions and fees, ``>= 0``.
            trade_date: The settlement date; today's program date if
                ``None``. Must be on or after the lot's expiry.
            note: Free text kept with the fill.
            confirm: Must be ``True``; this removes the lot from the book.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            KeyError: If no lot has *position_id*.
            ValueError: If *trade_date* is before the lot's expiry.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "settle_position removes the lot; pass confirm=True",
            )
        with self._lock:
            self._check_history_readable()
            previous = self._record
            leg = previous.leg(position_id)
            settled_on = trade_date or self._program_date()
            if settled_on < leg.expiry:
                raise ValueError(
                    f"lot expires {format_date(leg.expiry)}; it cannot "
                    f"settle on {format_date(settled_on)}",
                )
            fill = self._fill(
                FillKind.SETTLE,
                leg,
                quantity=-int(leg.quantity),
                price_per_share=settlement_per_share,
                fees=fees,
                trade_date=settled_on,
                reason=CloseReason.ROUTINE,
                note=note,
            )
            self._record = previous.without_leg(position_id)
            self._journal_and_save([fill], previous=previous)

    def correct_fill(
        self,
        event_id: str,
        correction: FillCorrection,
        *,
        confirm: bool = False,
    ) -> Fill:
        """Replace what a recorded fill says, and make the lot agree.

        History is append-only: this adds a fill that supersedes the one
        named, which stays on record. A held lot takes the corrected entry
        premium and date and, where the contract may still be fixed
        (``PositionHistory.contract_fix_refusal``), the corrected strike,
        expiry and quantity. The spot recorded at entry is not changed.

        Args:
            event_id: The fill in force that is wrong.
            correction: What it should have said.
            confirm: Must be ``True``; this changes recorded cash.

        Returns:
            The correcting fill.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            ValueError: If the fill is not in force, nothing would change,
                or the correction is refused. Nothing has changed.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "correct_fill changes what was recorded; pass confirm=True",
            )
        with self._lock:
            if self._history is None:
                raise ValueError("there is no position history to correct")
            history = self._history.load()
            previous = self._record
            fixed = self.corrected_fill(history, event_id, correction)
            record = previous
            held = [
                leg
                for leg in previous.legs
                if leg.position_id == fixed.position_id
            ]
            if held and fixed.kind is FillKind.OPEN:
                (old,) = (f for f in history.fills if f.event_id == event_id)
                record = previous.replace_leg(
                    self._lot_after_correction(held[0], old, fixed),
                )
            self._record = record
            self._journal_and_save([fixed], previous=previous)
            return fixed

    def corrected_fill(
        self,
        history: PositionHistory,
        event_id: str,
        correction: FillCorrection,
    ) -> Fill:
        """Build and check the fill :meth:`correct_fill` would append.

        Changes nothing, so a form can review a correction through the same
        rules that will accept or refuse it.

        Raises:
            ValueError: As :meth:`correct_fill`.

        """
        old = next(
            (f for f in history.fills if f.event_id == event_id),
            None,
        )
        if old is None:
            raise ValueError(
                "that fill is no longer in force (it has been corrected "
                "since): pick it again",
            )
        now = program_now(self._timezone())
        applied = correction.applied_to(old)
        if applied == old:
            raise ValueError("nothing would change")
        fixed = replace(
            applied,
            event_id=new_event_id(),
            recorded_at=now,
            written_by=self._serializer.writer_label,
            supersedes=old.event_id,
        )
        self._check_corrected_dates(history, fixed)
        if (fixed.terms, fixed.quantity) != (old.terms, old.quantity):
            refusal = history.contract_fix_refusal(old, at=now)
            if refusal is not None:
                raise ValueError(
                    "strike, expiry and quantity can no longer be "
                    f"corrected: {refusal}",
                )
            if all(
                leg.position_id != old.position_id for leg in self._record.legs
            ):
                raise ValueError("the lot is no longer in the book")
            if (
                fixed.terms.expiry != old.terms.expiry
                and fixed.terms.expiry <= self.valuation_date.date()
            ):
                raise ValueError(
                    f"expiry {format_date(fixed.terms.expiry)} is at or before "
                    "the book's valuation date",
                )
            if fixed.terms.strike <= 0:
                raise ValueError("strike must be > 0")
        return fixed

    def _check_corrected_dates(
        self,
        history: PositionHistory,
        fixed: Fill,
    ) -> None:
        """Refuse a date no trade of this lot could have had."""
        day = fixed.trade_date
        if day > self._program_date():
            raise ValueError(f"trade date {format_date(day)} is in the future")
        others = [
            f
            for f in history.fills
            if f.position_id == fixed.position_id
            and f.event_id != fixed.supersedes
        ]
        if fixed.kind is FillKind.SETTLE and day < fixed.terms.expiry:
            raise ValueError(
                f"lot expires {format_date(fixed.terms.expiry)}; it cannot "
                f"settle on {format_date(day)}",
            )
        if fixed.kind is FillKind.OPEN:
            if day > fixed.terms.expiry:
                raise ValueError(
                    f"lot expires {format_date(fixed.terms.expiry)}; it "
                    f"cannot open on {format_date(day)}",
                )
            ends = [f.trade_date for f in others if f.kind is not FillKind.OPEN]
            if ends and day > min(ends):
                raise ValueError(
                    f"the lot was traded out on {format_date(min(ends))}; it "
                    "cannot open "
                    f"on {format_date(day)}",
                )
            return
        opened = [f.trade_date for f in others if f.kind is FillKind.OPEN]
        if opened and day < opened[0]:
            raise ValueError(
                f"the lot was opened on {format_date(opened[0])}; it cannot "
                f"close on {format_date(day)}",
            )

    def _lot_after_correction(
        self,
        lot: LegRecord,
        old: Fill,
        fixed: Fill,
    ) -> LegRecord:
        """Return the held *lot* as the corrected opening fill describes it."""
        changes: dict[str, object] = {}
        if fixed.price_per_share != old.price_per_share:
            changes["entry_premium"] = fixed.price_per_share
        if fixed.trade_date != old.trade_date:
            changes["entry_date"] = self._entry_date(fixed.trade_date)
        if fixed.terms.strike != old.terms.strike:
            changes["strike_price"] = fixed.terms.strike
        if fixed.terms.expiry != old.terms.expiry:
            changes["maturity_date"] = lot.maturity_date.replace(
                year=fixed.terms.expiry.year,
                month=fixed.terms.expiry.month,
                day=fixed.terms.expiry.day,
            )
        if fixed.quantity != old.quantity:
            changes["quantity"] = fixed.quantity
        return replace(lot, **changes)  # type: ignore[arg-type]

    def _entry_date(self, traded: date) -> datetime:
        """Return *traded* as the program records a lot's entry date."""
        return program_trading_date(self._timezone()).replace(
            year=traded.year,
            month=traded.month,
            day=traded.day,
        )

    def roll_structure(  # pylint: disable=too-many-arguments,too-many-locals
        self,
        legs: Sequence[RollLeg],
        *,
        reason: CloseReason,
        trade_date: date | None = None,
        note: str | None = None,
        confirm: bool = False,
    ) -> tuple[LegRecord, ...]:
        """Roll several lots as one decision, each leg as two linked fills.

        A put spread is rolled as one package, and a half-rolled spread is
        not a book anyone holds: the roll plan would group the new long
        leg with the old short one. So every leg is validated and every new
        lot and fill built before the book changes, under one lock, and the
        ``2 x len(legs)`` fills are journaled in one write, or none of it
        happens.

        The handbook's rule is unchanged by the batching: each leg is a
        roll of its own, a ``CLOSE`` and an ``OPEN`` at their own fill
        prices and fees sharing that leg's own ``roll_id``. No ``roll_id``
        spans legs, so nothing that pairs a roll's two fills can pair a
        close with another leg's open.

        Args:
            legs: The legs, one per lot rolled out of. A lot may appear
                once.
            reason: The closes' reason. Required: it decides whether the
                proceeds reduce gross carry, and is never inferred.
            trade_date: When it traded; today's program date if ``None``.
            note: Free text kept with every fill.
            confirm: Must be ``True``; this removes the old lots.

        Returns:
            The new lots, in the order of *legs*.

        Raises:
            ConfirmationRequiredError: If not ``confirm``.
            KeyError: If a leg names a lot that is not in the book.
            ValueError: If *legs* is empty or names a lot twice, or a new
                lot is refused (an expired maturity, say). Nothing has
                changed when this is raised.

        """
        if not confirm:
            raise ConfirmationRequiredError(
                "roll_structure removes the old lots; pass confirm=True",
            )
        if not legs:
            raise ValueError("a roll needs at least one leg")
        ids = [leg.position_id for leg in legs]
        if len(set(ids)) != len(ids):
            raise ValueError("a lot can be rolled once in one action")
        with self._lock:
            self._check_history_readable()
            previous = self._record
            olds = [previous.leg(position_id) for position_id in ids]
            traded = trade_date or self._program_date()
            roll_ids = [new_event_id() for _ in legs]
            closes = [
                self._fill(
                    FillKind.CLOSE,
                    old,
                    quantity=-int(old.quantity),
                    price_per_share=leg.close_price_per_share,
                    fees=leg.close_fees,
                    trade_date=traded,
                    reason=reason,
                    roll_id=roll_id,
                    note=note,
                )
                for leg, old, roll_id in zip(legs, olds, roll_ids, strict=True)
            ]
            news = [
                self._leg_from_order(leg.into, trade_date=traded)
                for leg in legs
            ]
            opens = [
                self._open_fill(
                    new,
                    leg.into,
                    trade_date=traded,
                    roll_id=roll_id,
                    note=note,
                )
                for leg, new, roll_id in zip(legs, news, roll_ids, strict=True)
            ]
            record = previous
            for old in olds:
                record = record.without_leg(old.position_id)
            for new in news:
                record = record.with_leg(new)
            self._record = record
            # Each leg's open follows its own close.
            records: list[Fill | BookEdit] = []
            for close, opened in zip(closes, opens, strict=True):
                records.extend((close, opened))
            self._journal_and_save(records, previous=previous)
            return tuple(news)

    def _leg_from_order(
        self,
        order: OpenOrder,
        *,
        trade_date: date | None,
    ) -> LegRecord:
        """Build the lot an order opens, refusing an expired contract."""
        today = self._program_date()
        traded = trade_date or today
        entry_date = self._entry_date(traded)
        style = order.exercise_style or self._default_exercise_style
        if style is None:
            raise ValueError(
                "exercise_style cannot be resolved: neither the order nor "
                "ips.yaml's pricing.exercise_style sets one",
            )
        valuation_day = self.valuation_date.date()
        if order.maturity_date.date() <= valuation_day:
            raise ValueError(
                f"maturity {format_date(order.maturity_date)} is at or before "
                f"the book's valuation date {format_date(valuation_day)} — "
                "refusing to add an already-expired position",
            )
        view = self._view
        return LegRecord(
            position_id=new_position_id(),
            option_type=order.option_type,
            strike_price=order.strike_price,
            maturity_date=order.maturity_date,
            quantity=order.quantity,
            contract_size=(
                order.contract_size
                if order.contract_size is not None
                else self._record.contract_size
            ),
            exercise_style=style,
            # The spot the book is priced on: a lot's rally trigger is
            # measured from the spot it was opened at. Unknown when the book
            # is not priced.
            entry_spot=None if view is None else view.spot_price,
            entry_date=entry_date,
            entry_premium=order.price_per_share,
            structure_id=order.structure_id,
        )

    def _open_fill(
        self,
        leg: LegRecord,
        order: OpenOrder,
        *,
        trade_date: date | None,
        roll_id: str | None,
        note: str | None,
    ) -> Fill:
        return self._fill(
            FillKind.OPEN,
            leg,
            quantity=order.quantity,
            price_per_share=order.price_per_share,
            fees=order.fees,
            trade_date=trade_date or self._program_date(),
            roll_id=roll_id,
            note=note,
        )
