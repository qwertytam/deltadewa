"""A console summary of a DataFrame, for a developer at a terminal.

``create_diverging_style`` and ``apply_table_preset`` were retired with the
Jupyter layer in #279 — both were reached only from that layer.
``apply_gradient_style``, ``format_portfolio_dataframe``,
``format_greeks_dataframe``, ``format_scenario_dataframe`` and
``format_pivot_table`` followed in #312: each coloured a Styler with
``background_gradient``, which imports matplotlib when called. None had a
product caller or a test, and matplotlib is a dev-only dependency that was
never in the production image, so they could not have run there.
``prepare_dataframe_display``, ``apply_format_dict``,
``format_risk_metrics_dataframe``, ``highlight_negative_values``,
``highlight_max_min`` and ``to_excel_styled`` followed in 12a.2 (#448): no
caller, no test, and the last of them read ``openpyxl``, which is not
installed.

What stays is ``display_dataframe_summary`` and the ``IPYTHON_AVAILABLE``
fallback, which has a test and keeps this module importable without IPython.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd

# Try to import IPython display for notebook environments
try:
    from IPython.display import display

    IPYTHON_AVAILABLE = True
except ImportError:
    IPYTHON_AVAILABLE = False


def display_dataframe_summary(df: pd.DataFrame, max_rows: int = 10) -> None:
    """Display a summary of a DataFrame (first/last rows, shape, dtypes).

    Args:
        df: DataFrame to summarize
        max_rows: Maximum number of rows to display from each end

    """
    print(f"\nDataFrame Shape: {df.shape[0]} rows x {df.shape[1]} columns")
    print("\nColumn Data Types:")
    print(df.dtypes)

    if len(df) > max_rows * 2:
        print(f"\nFirst {max_rows} rows:")
        if IPYTHON_AVAILABLE:
            display(df.head(max_rows))
        else:
            print(df.head(max_rows))

        print(f"\nLast {max_rows} rows:")
        if IPYTHON_AVAILABLE:
            display(df.tail(max_rows))
        else:
            print(df.tail(max_rows))
    else:
        print("\nFull DataFrame:")
        if IPYTHON_AVAILABLE:
            display(df)
        else:
            print(df)


__all__ = [
    "display_dataframe_summary",
]
