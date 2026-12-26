"""Where a week's full report is written and where it is served (12b.2).

The digest is four zones; the rest of the week's reading, sections 1 to 7, the
roll table by leg and each item's full card, is the **full report**. The
digest job writes it beside the digest (``exports/reports/weekly/``) from the
**same build** as the email, and the app serves that file read-only at
:data:`ROUTE`. The app never rebuilds a report: it would price on its own day
and could disagree with the email a reader holds. A day with no file reads as
a sentence, never as a traceback.

This module holds the names both sides must agree on, and nothing else, so
the job and the app can each import it without importing the other.
"""

from __future__ import annotations

import os
import re
from datetime import date
from typing import TYPE_CHECKING, Final

from deltadewa.reporting.weekly_snapshot import snapshot_dir

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "ROUTE",
    "ROUTE_PREFIX",
    "parse_report_day",
    "report_path",
    "report_url",
]

#: The prefix the app serves reports under; a day's ISO date follows it.
ROUTE_PREFIX: Final = "/report/weekly/"
#: The route's pattern for Flask.
ROUTE: Final = ROUTE_PREFIX + "<day>"

_BIND_ADDR_ENV_VAR: Final = "BIND_ADDR"
# compose.yaml's app service, both ``ports:`` and DELTADEWA_PORT.
_PORT: Final = 8050
_DAY: Final = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_report_day(text: str) -> date | None:
    """Return the day a URL names, or ``None`` if it is not a plain date.

    Only ``YYYY-MM-DD`` is a day: anything else (a path, a dot, a slash)
    cannot name a file, so a request is never turned into a path.
    """
    if _DAY.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def report_path(export_dir: Path, day: date, *, suffix: str) -> Path:
    """Return the file the report for *day* is written to, by *suffix*."""
    return snapshot_dir(export_dir) / f"report-{day.isoformat()}.{suffix}"


def report_url(day: date) -> str | None:
    """Return this deployment's link to the report for *day*, or ``None``.

    Built from ``BIND_ADDR`` as the dashboard link is (RUNBOOK §10): the one
    address the deployment is reachable at, never a loopback guess. ``None``
    when it is unset: a reader clicking a dead link is worse than a sentence
    that says where the file is.
    """
    bind_addr = os.environ.get(_BIND_ADDR_ENV_VAR)
    if not bind_addr:
        return None
    return f"http://{bind_addr}:{_PORT}{ROUTE_PREFIX}{day.isoformat()}"
