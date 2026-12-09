"""The cold-read dump drives both pages, the review and its confirm (#558)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests import cold_read

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from playwright.sync_api import Page


def test_the_dump_reaches_a_recorded_review(
    page: Page,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A change to the form that the dump cannot drive fails here."""
    root = tmp_path / "book"
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(root / "cache"))
    built = cold_read.build(root, "healthy")
    out = tmp_path / "pages"

    with (
        cold_read.program_day(cold_read.READ_ON),
        cold_read.serve(built.app) as url,
    ):
        cold_read.dump(
            page,
            url,
            out,
            cold_read._next_roll_day(built.state),
        )

    after = (out / "design-after-confirm.txt").read_text(encoding="utf-8")
    assert "Review recorded." in after
    assert "[box:" in (out / "design-after-review.txt").read_text(
        encoding="utf-8",
    )
