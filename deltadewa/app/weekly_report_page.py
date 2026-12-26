"""Serve a week's full report, read-only (12b.2).

The digest job writes ``report-<date>.html`` from the same build as the
email; this serves that file and nothing else. It builds nothing: a report
rebuilt by the app would price on the app's own day and could disagree with
the email a reader already holds. A request is never turned into a path: only
a plain ``YYYY-MM-DD`` names a file, and the file's directory is fixed.
"""

from __future__ import annotations

import logging
from html import escape
from typing import TYPE_CHECKING

from flask import Response

from deltadewa.analysis.sentences import Context, sentence
from deltadewa.reporting.program_report import HTML_STYLE
from deltadewa.reporting.report_files import parse_report_day, report_path

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["serve_weekly_report"]

_logger = logging.getLogger(__name__)

_OK = 200
_NOT_FOUND = 404
_SERVER_ERROR = 500


def _page(title: str, body: str, status: int) -> tuple[Response, int]:
    """Return a small page saying *body*, with *status*."""
    html = (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{HTML_STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1><p>{escape(body)}</p></body></html>"
    )
    return Response(html, mimetype="text/html"), status


def serve_weekly_report(export_dir: Path, day: str) -> tuple[Response, int]:
    """Return the full report for *day*, or a sentence saying why not.

    Args:
        export_dir: The shared exports directory the digest job writes to.
        day: The URL's last part; a report is named by its date.

    Returns:
        The report page and ``200``; or a sentence and ``404`` for a name
        that is not a date or a day with no file; or ``500`` when the file
        exists and cannot be read.

    """
    parsed = parse_report_day(day)
    title = "Weekly report"
    if parsed is None:
        said = sentence("report.bad_name", context=Context.CARD)
        return _page(title, said, _NOT_FOUND)
    path = report_path(export_dir, parsed, suffix="html")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        said = sentence("report.missing", context=Context.CARD, date=parsed)
        return _page(title, said, _NOT_FOUND)
    except (OSError, UnicodeDecodeError):
        _logger.exception("weekly report: reading %s FAILED", path.name)
        said = sentence("report.unreadable", context=Context.CARD, date=parsed)
        return _page(title, said, _SERVER_ERROR)
    return Response(text, mimetype="text/html"), _OK
