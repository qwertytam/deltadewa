"""Nothing printed on top of something else, checked in a browser.

A unit test cannot see layout. These measure the boxes a reader sees: the
band bars' labels (#546) and the crash chart's legend against its
right-hand axis (#552).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.test_app.conftest import open_sections

if TYPE_CHECKING:
    from playwright.sync_api import Page

_LOAD_MS = 60_000
#: The pages' normal width, and a narrow one.
_WIDTHS = (1280, 700)

#: Every pair of labels in one bar whose boxes intersect.
_OVERLAPPING_LABELS = """() => {
  const found = [];
  let bars = 0;
  document.querySelectorAll('.band-bar').forEach(bar => {
    const labels = [...bar.querySelectorAll(
      '.band-label, .band-value-label')].filter(e => e.offsetParent);
    if (!labels.length) return;
    bars += 1;
    for (let i = 0; i < labels.length; i++) {
      for (let j = i + 1; j < labels.length; j++) {
        const a = labels[i].getBoundingClientRect();
        const b = labels[j].getBoundingClientRect();
        if (a.left < b.right - 0.5 && b.left < a.right - 0.5 &&
            a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5) {
          found.push(labels[i].textContent + ' over ' + labels[j].textContent);
        }
      }
    }
  });
  return {bars: bars, found: found};
}"""

#: The legend, the right axis's title and ticks, and the figure's own box.
_CHART_BOXES = """() => {
  const box = e => {
    const r = e.getBoundingClientRect();
    return {left: r.left, right: r.right, top: r.top, bottom: r.bottom};
  };
  const chart = document.querySelector('#payoff-curve');
  const axis = [...chart.querySelectorAll('.y2title, .y2tick text')];
  return {
    legend: box(chart.querySelector('.legend')),
    axis: axis.map(box),
    chart: box(chart.querySelector('.main-svg')),
  };
}"""


def _open(page: Page, url: str, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(url, timeout=_LOAD_MS)
    page.wait_for_selector(".page-footer", timeout=_LOAD_MS)
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize("width", _WIDTHS)
@pytest.mark.parametrize("path", ["monitor", "design"])
def test_no_band_bar_label_sits_on_another(
    page: Page,
    live_app_with_ips_url: str,
    path: str,
    width: int,
) -> None:
    _open(page, f"{live_app_with_ips_url}/{path}", width)
    if path == "monitor":
        open_sections(page)
    page.wait_for_selector(".band-bar .band-value-label", timeout=_LOAD_MS)

    result = page.evaluate(_OVERLAPPING_LABELS)

    assert result["bars"] > 1
    assert result["found"] == []


@pytest.mark.parametrize("width", _WIDTHS)
def test_the_legend_leaves_the_offset_ratio_axis_readable(
    page: Page,
    live_app_with_ips_url: str,
    width: int,
) -> None:
    _open(page, f"{live_app_with_ips_url}/monitor", width)
    open_sections(page)
    page.wait_for_selector("#payoff-curve .y2tick", timeout=_LOAD_MS)
    # The chart is drawn at no size while its section is closed.
    page.wait_for_timeout(1500)

    boxes = page.evaluate(_CHART_BOXES)

    legend, chart = boxes["legend"], boxes["chart"]
    assert len(boxes["axis"]) > 1
    for part in boxes["axis"]:
        apart = (
            part["left"] >= legend["right"]
            or legend["left"] >= part["right"]
            or part["top"] >= legend["bottom"]
            or legend["top"] >= part["bottom"]
        )
        assert apart, "the legend covers the offset-ratio axis"
        assert part["right"] <= chart["right"] + 0.5, "an axis label is cut off"
    assert legend["bottom"] <= chart["bottom"] + 0.5, "the legend is cut off"
