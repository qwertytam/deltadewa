"""An invented book whose breaches ask for a decision at once (9c.6).

The feed tests' book and chain, with the example IPS changed so that any
breach asks for a decision in its first week.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.feed_fixtures import feed_ips, load_state, make_provider, write_book

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.portfolio.book_record import BookRecord
    from deltadewa.state import ProgramState


def one_week_ips(tmp_path: Path) -> Path:
    """Write the example IPS asking for a decision from the first week."""
    path = feed_ips(tmp_path)
    old = "  decision_needed_after_weeks: 3"
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, "  decision_needed_after_weeks: 1"))
    return path


def review_state(
    tmp_path: Path,
    record: BookRecord | None = None,
) -> ProgramState:
    """Load the invented book, priced, with a position history."""
    write_book(tmp_path, record)
    return load_state(tmp_path, one_week_ips(tmp_path), make_provider())
