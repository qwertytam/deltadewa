"""The cold-read dump drives both pages, the review and its confirm (#558)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from deltadewa.formatters.values import format_date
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

    # #645: the operator's words, which no page holds, are in a brief written
    # from the values the dump typed, and it names every breach the form
    # listed.
    brief = (out / "operator-brief.txt").read_text(encoding="utf-8")
    breaches = [
        line
        for line in brief.splitlines()[2:]
        if line.strip() and not line.startswith(cold_read._OVERRIDE_HEAD)
    ]
    assert breaches, "the invented book must have a breach to decide"
    form = (out / "design-after-review.txt").read_text(encoding="utf-8")
    for line in breaches:
        assert cold_read._REASON in line
        assert cold_read._REVISIT in line
        assert line.split(": ")[0] in form
    assert f"{cold_read._OVERRIDE_HEAD} none was active." in brief


def test_the_brief_says_the_override_decision(
    page: Page,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#667: the form shows neither choice, so the brief names the one typed."""
    root = tmp_path / "book"
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(root / "cache"))
    built = cold_read.build(root, "override")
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

    brief = (out / "operator-brief.txt").read_text(encoding="utf-8")
    decided = [
        line
        for line in brief.splitlines()
        if line.startswith(cold_read._OVERRIDE_HEAD)
    ]
    assert decided, "the override state must list its override"
    assert all(line.endswith("Chosen: Clear it.") for line in decided), decided
    assert "none was active" not in brief
    form = (out / "design-after-review.txt").read_text(encoding="utf-8")
    sentence = decided[0].removeprefix(cold_read._OVERRIDE_HEAD).strip()
    assert sentence.removesuffix(" Chosen: Clear it.") in form


def test_the_published_yield_is_dated_and_names_its_page() -> None:
    """#645: a reader can call the figure current, and knows where from."""
    text = cold_read.published_yield_text()

    assert format_date(cold_read.READ_ON) in text
    assert "S&P Dow Jones Indices" in text
