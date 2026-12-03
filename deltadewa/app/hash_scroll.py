"""Land a ``#section-...`` link on its section after the page has filled in.

The pages are empty shells until the routing callback fills them, so a
browser following ``/design#section-compliance`` from ``/monitor`` looks for
the anchor before it exists and stays at the top. Only the browser knows the
fragment (it is never sent to the server), so this is one inline
``clientside_callback``, not an ``assets/*.js`` file, and
``tests/test_app/test_hash_scroll_browser.py`` is what checks it.

It also opens whatever closed section holds the target (9c.5): the zones and
panels are collapsed by default, and not every browser opens a disclosure for
a fragment link by itself, so a contents link could otherwise land on
nothing. That happens on arrival and on every later fragment change.

It is not a scroll-spy (see :mod:`deltadewa.app.section_nav`). On arrival it
keeps the section in place while the panels above it are still filling in,
and stops at the reader's first wheel, touch, key or click, or after a few
seconds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, dcc

if TYPE_CHECKING:
    from deltadewa.app.factory import ProgramDashApp

__all__ = ["register", "store"]

#: A callback needs an output; this one is never written.
_STORE_ID: Final = "hash-scroll"

_SCRIPT: Final = """
function(children) {
    const reveal = () => {
        const id = window.location.hash.slice(1);
        const target = id ? document.getElementById(id) : null;
        if (!target) {
            return null;
        }
        for (let node = target; node; node = node.parentElement) {
            if (node.tagName === "DETAILS") {
                node.open = true;
            }
        }
        target.querySelectorAll(":scope > details").forEach((d) => {
            d.open = true;
        });
        return target;
    };
    if (!window.deltadewaReveal) {
        window.deltadewaReveal = true;
        window.addEventListener("hashchange", () => {
            const target = reveal();
            if (target) {
                target.scrollIntoView();
            }
        });
        document.addEventListener("click", (event) => {
            if (event.target.closest("a[href^='#']")) {
                window.setTimeout(reveal, 0);
            }
        });
    }
    const id = window.location.hash.slice(1);
    if (!children || !id) {
        return window.dash_clientside.no_update;
    }
    const events = ["wheel", "touchstart", "keydown", "mousedown"];
    const align = () => {
        const target = reveal();
        if (target) {
            target.scrollIntoView();
        }
    };
    const observer = new ResizeObserver(align);
    const stop = () => {
        observer.disconnect();
        events.forEach((e) => window.removeEventListener(e, stop, true));
    };
    events.forEach((e) =>
        window.addEventListener(e, stop, {capture: true, passive: true}));
    observer.observe(document.body);
    window.setTimeout(stop, 10000);
    align();
    return window.dash_clientside.no_update;
}
"""


def store() -> dcc.Store:
    """Return the element the app layout must hold for the callback."""
    return dcc.Store(id=_STORE_ID)


def register(app: ProgramDashApp) -> None:
    """Wire the scroll to the arrival of a page's content."""
    # dash has no stub for clientside_callback.
    app.clientside_callback(  # type: ignore[no-untyped-call]
        _SCRIPT,
        Output(_STORE_ID, "data"),
        Input("page-content", "children"),
    )
