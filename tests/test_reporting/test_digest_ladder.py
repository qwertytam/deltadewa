"""The digest after a review: the same ladder the pages show (9c.6).

An invented book, priced on an invented chain.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.queue_items import ActionQueue, Level
from deltadewa.clock import program_now, program_trading_date
from deltadewa.portfolio.decisions import (
    BreachChoice,
    DecisionDraft,
    ReviewSubmission,
)
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.weekly_report import build_and_render
from deltadewa.reporting.weekly_snapshot import (
    load_snapshot_history,
    snapshot_dir,
)
from tests.feed_fixtures import DIVIDEND, make_provider
from tests.review_helpers import review_state

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _render(state: ProgramState, export_dir: Path):  # type: ignore[no-untyped-def]
    ips = state.ips_config
    assert ips is not None
    return build_and_render(
        state=state,
        ips_config=ips,
        as_of=program_trading_date(ips.program.timezone).date(),
        period_label="invented",
        export_dir=export_dir,
    )


def _accept_all(state: ProgramState, rendered) -> list[str]:  # type: ignore[no-untyped-def]
    queue = rendered.digest.queue
    rows = {row.metric: row for row in queue.compliance_rows}
    drafts = []
    for standing in queue.breaches:
        row = rows[standing.metric]
        assert row.side is not None
        assert row.reading is not None
        drafts.append(
            DecisionDraft(
                metric=row.metric,
                direction=row.side,
                choice=BreachChoice.ACCEPT,
                reason="an invented reason",
                revisit_if="something invented",
                act_by=None,
                band=(row.floor, row.ceiling),
                reading=row.reading,
            ),
        )
    state.record_review(
        ReviewSubmission(dividend_yield=DIVIDEND, decisions=tuple(drafts)),
        confirm=True,
    )
    return [draft.metric for draft in drafts]


class TestAnAcceptedBreachInTheDigest:
    def test_it_is_quiet_and_still_fail(self, tmp_path: Path) -> None:
        state = review_state(tmp_path)
        metrics = _accept_all(state, _render(state, tmp_path))
        assert metrics, "the invented book must breach something"

        after = _render(state, tmp_path)

        queue = after.digest.queue
        quiet = [i for i in queue.items if i.level is Level.NOTHING]
        assert len(quiet) == len(metrics)
        assert not any(m in after.digest.headline for m in metrics)
        for metric in metrics:
            assert f"{metric} outside policy, accepted" in after.markdown
        # Section 6 of the full report and zone 2 both still fail the row.
        assert after.report_markdown is not None
        assert after.report_html is not None
        assert "✗ FAIL (accepted " in after.report_markdown
        glance = after.markdown.split("## Where does the program stand?")[1]
        assert "FAIL accepted " in glance
        assert "Recommended action — " + metrics[0] not in (
            after.report_markdown
        )
        assert "(accepted " in after.report_html
        assert "FAIL accepted " in after.html

    def test_the_snapshot_records_what_a_re_arm_reads(
        self,
        tmp_path: Path,
    ) -> None:
        state = review_state(tmp_path)

        rendered = _render(state, tmp_path)

        recorded = {
            m: (s, r) for m, s, r in rendered.digest.snapshot.breach_readings
        }
        rows = rendered.digest.queue.compliance_rows
        assert recorded == {
            row.metric: (row.side.value, row.reading)
            for row in rows
            if row.passes is False and row.side is not None
        }


class TestTheDigestAndALaterPageCountTheSame:
    """One breach age, whichever surface is read (9c.6)."""

    # Snapshots on and off the weekly rhythm: the first case is the one the
    # two used to count differently.
    @pytest.mark.parametrize(
        "days_ago",
        [(3, 7, 14), (7, 14), (1, 8), (6, 13, 20), (10,)],
    )
    def test_the_weeks_and_the_standings_agree(
        self,
        tmp_path: Path,
        days_ago: tuple[int, ...],
    ) -> None:
        state = review_state(tmp_path)
        ips = state.ips_config
        assert ips is not None
        today = program_trading_date(ips.program.timezone).date()
        first = _render(state, tmp_path).digest.snapshot
        folder = snapshot_dir(tmp_path)
        folder.mkdir(parents=True, exist_ok=True)

        def _write(snapshot) -> None:  # type: ignore[no-untyped-def]
            path = folder / f"snapshot-{snapshot.as_of.isoformat()}.json"
            path.write_text(json.dumps(snapshot.to_json_dict()))

        for days in days_ago:
            _write(replace(first, as_of=today - timedelta(days=days)))
        digest = _render(state, tmp_path).digest
        _write(digest.snapshot)

        page = assemble_queue(
            PageReadings(
                state,
                ips,
                market_env=lambda: assess_market_environment(
                    make_provider(),
                    ips.market_environment,
                ),
                as_of=today,
                now=program_now(ips.program.timezone),
            ),
            history=load_snapshot_history(tmp_path, before=date.max),
        )

        assert isinstance(page, ActionQueue)
        assert isinstance(digest.queue, ActionQueue)
        breaches = {
            item.key: (item.weeks, item.what)
            for item in digest.queue.items
            if item.key.startswith("breach:")
        }
        assert breaches, "the invented book must breach something"
        assert breaches == {
            item.key: (item.weeks, item.what)
            for item in page.items
            if item.key.startswith("breach:")
        }
        assert digest.queue.breaches == page.breaches
