"""Formatting utilities for the DeltaDewa options dashboard.

This package provides consistent styling and formatting functions for:
- Reader-facing dates and figures (``values.py``, the one place, #594)
- DataFrame display formatting and styling

The HTML badge/metric builders (``html.py``) and the matplotlib gradient
helpers (``gradients.py``) were retired with the Jupyter layer in #279: they
emitted strings and Styler colourings for ``ipywidgets``, and the Dash pages
build ``html.Span`` components with CSS classes instead. The matplotlib axis
formatter factories and the Styler gradient functions went with the matplotlib
charts in #312.

Re-exports have been removed — import from submodules directly, for example:

    from deltadewa.formatters.values import format_money
    from deltadewa.formatters.dataframes import format_risk_metrics_dataframe

This file intentionally contains no re-exported symbols.
"""
