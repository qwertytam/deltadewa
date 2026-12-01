"""Read a Dash component tree in a test, without rendering it."""

from __future__ import annotations

from dash.development.base_component import Component


def collect_text(node: object) -> str:
    """Concatenate every string leaf under a component tree.

    For asserting that a figure or a reason appears somewhere under a
    component, without pinning its markup.
    """
    if isinstance(node, str):
        return node
    if isinstance(node, Component):
        return collect_text(getattr(node, "children", None))
    if isinstance(node, (list, tuple)):
        return " ".join(collect_text(child) for child in node)
    return ""


def find_by_class(node: object, class_name: str) -> Component | None:
    """Return the first component whose ``className`` is *class_name*."""
    if isinstance(node, Component):
        if getattr(node, "className", None) == class_name:
            return node
        return find_by_class(getattr(node, "children", None), class_name)
    if isinstance(node, (list, tuple)):
        for child in node:
            found = find_by_class(child, class_name)
            if found is not None:
                return found
    return None
