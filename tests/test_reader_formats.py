"""Reader-facing dates and figures go through one module (#594, #584).

``deltadewa/formatters/values.py`` is the only place that words a date or a
figure for a person. A date built by hand (``strftime``, ``isoformat``, a
bare date in an f-string) reads one way here and another way there, and a
number built with its own format spec drops its unit or its basis. This
test reads every module of the package and fails on a new one.

It is default-deny: a module is scanned unless it is in :data:`_STORAGE`
(the two files whose whole job is to write ISO to disk). A function in any
other module that writes storage is listed in :data:`_DATE_CALLS` by name.
Four rules, each with a test
of the rule itself further down:

A. **No ``strftime``, ``isoformat`` or ``%``-date spec** outside
   ``formatters/values.py`` and ``clock.py``. A site that is not for a reader
   (a stored value, a form input, a key, a filename, a log or console line)
   is listed in :data:`_DATE_CALLS` by file and function, with its reason.
B. **No date-named value in an f-string with no format spec.** The name is
   a heuristic (``expiry``, ``as_of``, ``session`` ...), so a site that
   formats a name that is not a date, or a date already turned to words, is
   listed in :data:`_DATE_FIELDS` with its reason.
C. **A numeric format spec** (``:.2f``, ``:,``) outside the formatters is
   counted per file against :data:`_NUMERIC_SPECS`. A count that rises
   fails; a count that falls fails too, until the table is lowered, so the
   table can only move toward zero. ``format_auditor`` is the other half:
   the AST cannot see a unit.
D. **No unit written by hand beside a number**: no inline ``%``, ``pp``,
   ``days``, ``d``, ``vol points`` or ``years`` after a formatted value,
   or added to a string (``x + "%"``). A fixed label that names a unit with
   a literal figure ("95% VaR", "a 5% fall") is a name, not a reading.
   ``format_pct``, ``format_pp``, ``format_days`` and the rest write the
   unit. A site that is not for a reader is listed in :data:`_UNIT_LITERALS`
   (by file and function) or :data:`_UNIT_MODULES` (whole file), with its
   reason. It starts at zero outside those.

The scan is of source text; it never imports the package. It cannot see a
unit, a plural or a float in an f-string with no spec, so run
``format-auditor`` on every surface a PR touches and over the whole package
before each release (``docs/RELEASING.md``).
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path
from typing import Final

import pytest

_ROOT: Final = Path(__file__).parent.parent / "deltadewa"

#: Files and folders that write storage, not text for a reader.
_STORAGE: Final = (
    "persistence.py",
    "history_store.py",
)

#: The formatters themselves: rule A and C do not apply to them.
_FORMATTERS: Final = ("formatters/values.py", "clock.py")

_DATE_NAME: Final = re.compile(
    r"(^|_)(date|day|expiry|since|as_of|start|end|due|until|maturity"
    r"|session|observed)$|_(by|at|on)$",
)
_DATE_SPEC: Final = re.compile(r"%[YmdHMbBaAjy]")
_NUMBER_SPEC: Final = re.compile(r"[0-9.,]*[fFeEgGd%,]$")
#: A unit written by hand straight after a formatted value: ``{x}%``,
#: ``{x} pp``, ``{n} days``, ``{n}d``, ``{x} vol points``, ``{x} years``,
#: ``{n}y``, ``{n}-session``, ``{x} per share``, ``{x} of notional``.
_UNIT_AFTER: Final = re.compile(
    r"^(%|\s?pp\b|\s?days?\b|-days?\b|d\b|\s?vol[ -]points?\b"
    r"|\s?hours?\b|\s?years?\b|y\b|-sessions?\b"
    r"|\s?per share\b|\s?of notional\b)",
)

_Key = tuple[str, str]

#: A ``strftime``/``isoformat`` call that is not for a reader, by
#: (file, function). The reason says which of: stored, input, key,
#: filename, log or console, data.
_DATE_CALLS: Final[dict[_Key, str]] = {
    ("analysis/cache.py", "create_scenario_cache_key"): (
        "key: a cache key, never shown"
    ),
    ("analysis/cache.py", "get_portfolio_state_hash"): (
        "key: a cache key, never shown"
    ),
    ("analysis/queue_sources.py", "expiry_items"): (
        "key: the run key `expiry:<date>`"
    ),
    (
        "analysis/recommendations.py",
        "RecommendationsMixin._calculate_option_alternatives",
    ): ("data: a dict field no page or digest renders"),
    ("app/factory.py", "_iso"): ("data: the /health JSON"),
    ("app/factory.py", "_market_data_payload"): ("data: the /health JSON"),
    ("app/factory.py", "_pricing_payload"): ("data: the /health JSON"),
    ("app/factory.py", "_feed_payload"): ("data: the /health JSON"),
    ("app/pages/design/book.py", "_export_logic"): (
        "filename: the export's timestamp"
    ),
    ("app/pages/design/planning/fill_correction.py", "correction_inputs"): (
        "input: a date field's value"
    ),
    ("app/pages/design/planning/roll_status.py", "_item_keys"): (
        "key: the run key `expiry:<date>`"
    ),
    ("app/pages/design/review_form.py", "_breach"): (
        "input: a date field's value"
    ),
    ("app/pages/design/trades.py", "review_trade"): (
        "input: a date field's value"
    ),
    ("marketdata/_policy.py", "write_cache_manifest"): (
        "stored: the cache manifest"
    ),
    ("marketdata/cboe_fred_provider.py", "_DiskCache.set"): (
        "stored: the disk cache"
    ),
    ("marketdata/chain_history.py", "_row"): "stored: the chain history",
    ("marketdata/chain_history.py", "_rate_row"): ("stored: the chain history"),
    ("marketdata/chain_history.py", "append_daily_record"): (
        "stored: the chain history"
    ),
    ("marketdata/marketdata_chain.py", "_request"): (
        "data: the vendor's query string"
    ),
    ("marketdata/marketdata_chain.py", "fetch_marketdata_chain"): (
        "stored: the cached payload's session date"
    ),
    ("portfolio/core.py", "OptionPortfolioBase.to_dataframe"): (
        "data: a column read by analysis, never shown"
    ),
    ("portfolio/decisions.py", "BreachDecision.to_json"): (
        "stored: decisions.jsonl"
    ),
    ("portfolio/decisions.py", "ReviewRecord.to_json"): (
        "stored: decisions.jsonl"
    ),
    ("portfolio/history.py", "_optional_date_iso"): (
        "stored: the history's JSON"
    ),
    ("portfolio/history.py", "ContractTerms.to_json"): (
        "stored: the history's JSON"
    ),
    ("portfolio/history.py", "Fill.to_json"): ("stored: the history's JSON"),
    ("portfolio/history.py", "BookEdit.to_json"): (
        "stored: the history's JSON"
    ),
    ("portfolio/history.py", "BookMark.to_json"): (
        "stored: the history's JSON"
    ),
    ("reporting/report_files.py", "report_path"): (
        "filename: report-<date>.html"
    ),
    ("reporting/report_files.py", "report_url"): (
        "key: the report's address, which is its date"
    ),
    ("reporting/weekly_report.py", "_write_snapshot"): (
        "filename: snapshot-<date>.json"
    ),
    ("reporting/weekly_report.py", "main"): ("filename: digest-<date>.md"),
    ("reporting/weekly_snapshot.py", "WeeklySnapshot.to_json_dict"): (
        "stored: the weekly snapshot"
    ),
    ("state.py", "ProgramState.save_if_dirty"): (
        "data: loaded_at, an identifier compared byte for byte"
    ),
    ("valuation.py", "OptionValuation.__repr__"): ("log: a developer repr"),
}

#: A date-named value in a spec-less f-string that is not a bare date, by
#: (file, function).
_DATE_FIELDS: Final[dict[_Key, str]] = {
    ("marketdata/_observation.py", "Observation.__post_init__"): (
        "log: a developer error naming the stamps with !r, never shown"
    ),
    ("analysis/roll_target.py", "_figures"): (
        "already words: `session` is built with format_date above"
    ),
    ("app/health_checks.py", "check_state_file_undisturbed"): (
        "not a date: the stamp goes through _said_stamp; written_by is a label"
    ),
    ("app/import_portfolio.py", "_report_live_divergence"): (
        "not a date: written_by is a label; loaded_at is an identifier "
        "compared byte for byte"
    ),
    ("app/pages/design/exploration/monte_carlo.py", "_diffusion_vol"): (
        "already words: `observed` is built with format_date above"
    ),
    ("app/pages/design/review_form.py", "_breach"): (
        "already words: holds_until is a sentence"
    ),
    ("app/pages/design/trades.py", "_maturity_field"): (
        "already words: no_expiry is a sentence"
    ),
    ("app/review_entry.py", "BreachRow.lapsed"): (
        "already words: act_by is built with format_date above"
    ),
    ("reporting/program_cost.py", "_since"): (
        "already words: since and to are built with format_date above"
    ),
    ("reporting/program_cost.py", "_cost_lines"): (
        "already words: since is built with format_date above"
    ),
    ("reporting/program_report.py", "_measured_rows"): (
        "already words: start is built with format_date above"
    ),
    ("reporting/queue_render.py", "on_breach_sentence"): (
        "already words: waits_on is a sentence"
    ),
    ("valuation.py", "OptionValuation._closed_form_accuracy_message"): (
        "not a date: a day count of the pricing engine's own warning"
    ),
}

#: Numeric format specs outside the formatters, per file. Lower it, never
#: raise it: a new figure goes through ``formatters/values.py``.
_NUMERIC_SPECS: Final[dict[str, tuple[int, str]]] = {
    "app/pages/design/planning/ladder_composer.py": (
        1,
        (
            "input: the rungs text field's own round trip "
            "(pct@years:weight), which is parsed back, not read"
        ),
    ),
    "portfolio/core.py": (
        1,
        "log: OptionPortfolioBase.__repr__, a developer repr",
    ),
    "reporting/console.py": (
        1,
        "console: the progress bar's own percent, not a report",
    ),
    "valuation.py": (
        9,
        (
            "log: the pricing engine's closed-form accuracy warning, a "
            "Python warning that no page, digest or /health carries"
        ),
    ),
}


#: Whole files where a unit beside a number is not for a reader, with why.
_UNIT_MODULES: Final[dict[str, str]] = {
    "app/bands.py": "CSS left and width offsets in percent, not text",
    "reporting/console.py": "the console progress bar, not a report",
    "valuation.py": "the engine's own warning text, logged, not a panel",
}

#: A unit beside a number in one function, by (file, function), with why.
_UNIT_LITERALS: Final[dict[_Key, str]] = {}


def _modules() -> list[tuple[str, ast.Module]]:
    """Parse every scanned module, as (path relative to the package, tree)."""
    found = []
    for path in sorted(_ROOT.rglob("*.py")):
        rel = path.relative_to(_ROOT).as_posix()
        if any(rel == s or rel.startswith(s) for s in _STORAGE):
            continue
        found.append((rel, ast.parse(path.read_text(encoding="utf-8"))))
    return found


def _functions(tree: ast.AST) -> dict[ast.AST, str]:
    """Map each node to the qualified name of the function holding it."""
    owner: dict[ast.AST, str] = {}

    def walk(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(
                child,
                (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
            ):
                inner = f"{scope}.{child.name}" if scope else child.name
            owner[child] = inner or "<module>"
            walk(child, inner)

    walk(tree, "")
    return owner


def _spec_text(spec: ast.JoinedStr) -> str:
    """Return a format spec's literal text, with a hole for each field."""
    return "".join(
        v.value if isinstance(v, ast.Constant) else "{}" for v in spec.values
    )


def _field_name(value: ast.expr) -> str | None:
    """Return the last name of the expression an f-string field formats."""
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Attribute):
        return value.attr
    return None


def _hand_written_unit(node: ast.AST) -> bool:
    """Whether *node* writes a unit beside a number by hand (rule D)."""
    if isinstance(node, ast.JoinedStr):
        pairs = zip(node.values, node.values[1:], strict=False)
        return any(
            isinstance(a, ast.FormattedValue)
            and isinstance(b, ast.Constant)
            and isinstance(b.value, str)
            and _UNIT_AFTER.match(b.value)
            for a, b in pairs
        )
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Add):
            right = node.right
            return (
                isinstance(right, ast.Constant)
                and isinstance(right.value, str)
                and bool(_UNIT_AFTER.match(right.value))
            )
        return (
            isinstance(node.op, ast.Mod)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
            and "%" in node.left.value
        )
    return False


def scan(rel: str, tree: ast.Module) -> dict[str, list[tuple[str, int]]]:
    """Return one module's violations as rule -> [(function, line)]."""
    owner = _functions(tree)
    found: dict[str, list[tuple[str, int]]] = {
        "A": [],
        "B": [],
        "C": [],
        "D": [],
    }
    for node in ast.walk(tree):
        where = owner.get(node, "<module>")
        if _hand_written_unit(node):
            found["D"].append((where, node.lineno))
        if isinstance(node, ast.Call) and isinstance(
            node.func,
            ast.Attribute,
        ):
            if node.func.attr in ("strftime", "isoformat"):
                found["A"].append((where, node.lineno))
        elif isinstance(node, ast.FormattedValue):
            if node.format_spec is None:
                name = _field_name(node.value)
                if name is not None and _DATE_NAME.search(name):
                    found["B"].append((where, node.lineno))
                continue
            spec = _spec_text(node.format_spec)  # type: ignore[arg-type]
            if _DATE_SPEC.search(spec):
                found["A"].append((where, node.lineno))
            elif _NUMBER_SPEC.search(spec) or "," in spec:
                found["C"].append((where, node.lineno))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "format"
            and len(node.args) == 2
        ):
            found["C"].append((where, node.lineno))
    return found


def _violations() -> dict[str, dict[str, list[tuple[str, int]]]]:
    return {rel: scan(rel, tree) for rel, tree in _modules()}


# --- the rules, on the package ---------------------------------------------


def test_no_date_is_worded_outside_the_formatters() -> None:
    """Rule A: a date reaches a reader only through ``format_date``."""
    loose = sorted(
        f"{rel}:{line} in {where}"
        for rel, found in _violations().items()
        if rel not in _FORMATTERS
        for where, line in found["A"]
        if (rel, where) not in _DATE_CALLS
    )

    assert not loose, (
        "a date for a reader goes through deltadewa.formatters.values."
        "format_date; a site that is not for a reader is listed in "
        "_DATE_CALLS with its reason:\n" + "\n".join(loose)
    )


def test_no_date_named_value_is_left_bare_in_text() -> None:
    """Rule B: a date in a sentence is worded by ``format_date``."""
    loose = sorted(
        f"{rel}:{line} in {where}"
        for rel, found in _violations().items()
        if rel not in _FORMATTERS
        for where, line in found["B"]
        if (rel, where) not in _DATE_FIELDS
    )

    assert not loose, (
        "a date-named value formatted with no spec reads as ISO; use "
        "format_date, or list it in _DATE_FIELDS if it is not a date:\n"
        + "\n".join(loose)
    )


def test_the_numeric_spec_count_only_moves_toward_zero() -> None:
    """Rule C: a figure is worded by the formatters, not a format spec."""
    assert all(why for _, why in _NUMERIC_SPECS.values()), (
        "every file in _NUMERIC_SPECS says why its specs are not for a reader"
    )
    counted = Counter(
        {
            rel: len(found["C"])
            for rel, found in _violations().items()
            if rel not in _FORMATTERS and found["C"]
        },
    )

    assert dict(counted) == {
        rel: count for rel, (count, _) in _NUMERIC_SPECS.items()
    }, (
        "a figure for a reader goes through formatters/values.py. If a "
        "count fell, lower _NUMERIC_SPECS to it; if one rose, use a "
        "formatter."
    )


def test_no_unit_is_written_by_hand_beside_a_number() -> None:
    """Rule D: ``%``, ``pp`` and ``days`` come from the formatters."""
    loose = sorted(
        f"{rel}:{line} in {where}"
        for rel, found in _violations().items()
        if rel not in _FORMATTERS and rel not in _UNIT_MODULES
        for where, line in found["D"]
        if (rel, where) not in _UNIT_LITERALS
    )

    assert not loose, (
        "a figure and its unit go through formatters/values.py "
        "(format_pct, format_pp, format_days ...); a site that is not for a "
        "reader is listed in _UNIT_MODULES or _UNIT_LITERALS with its "
        "reason:\n" + "\n".join(loose)
    )


def test_every_exemption_still_matches_a_site() -> None:
    """A stale entry is a hole: the site it excused is gone."""
    seen: dict[str, set[_Key]] = {"A": set(), "B": set(), "D": set()}
    for rel, found in _violations().items():
        for rule in ("A", "B", "D"):
            seen[rule].update((rel, where) for where, _ in found[rule])

    assert set(_UNIT_LITERALS) <= seen["D"], set(_UNIT_LITERALS) - seen["D"]
    assert {rel for rel, _ in seen["D"]} >= set(_UNIT_MODULES)
    assert all(_UNIT_LITERALS.values()), "every exemption states its reason"
    assert all(_UNIT_MODULES.values()), "every exemption states its reason"

    assert set(_DATE_CALLS) <= seen["A"], set(_DATE_CALLS) - seen["A"]
    assert set(_DATE_FIELDS) <= seen["B"], set(_DATE_FIELDS) - seen["B"]
    assert all(_DATE_CALLS.values()), "every exemption states its reason"
    assert all(_DATE_FIELDS.values()), "every exemption states its reason"


# --- the guard itself --------------------------------------------------------


def _scan_source(source: str) -> dict[str, list[tuple[str, int]]]:
    return scan("pretend.py", ast.parse(source))


@pytest.mark.parametrize(
    "source",
    [
        "def f(d):\n    return d.strftime('%d %b')\n",
        "def f(d):\n    return d.isoformat()\n",
        "def f(d):\n    return f'{d:%Y-%m-%d}'\n",
        "def f(d):\n    return f'{d:%H:%M}'\n",
    ],
    ids=["strftime", "isoformat", "date-spec", "time-spec"],
)
def test_rule_a_sees_a_hand_built_date(source: str) -> None:
    assert _scan_source(source)["A"] == [("f", 2)]


@pytest.mark.parametrize(
    "source",
    [
        "def f(expiry):\n    return f'ends {expiry}'\n",
        "def f(p):\n    return f'on {p.mark_date}'\n",
        "def f(p):\n    return f'seen {p.session}'\n",
        "def f(p):\n    return f'by {p.act_by}'\n",
    ],
    ids=["name", "attribute", "session", "by"],
)
def test_rule_b_sees_a_bare_date_in_a_sentence(source: str) -> None:
    assert _scan_source(source)["B"] == [("f", 2)]


@pytest.mark.parametrize(
    "source",
    [
        "def f(n):\n    return f'{n:.2f}'\n",
        "def f(n):\n    return f'{n:,.0f}'\n",
        "def f(n):\n    return f'{n:+.1%}'\n",
        "def f(n):\n    return f'{n:,}'\n",
        "def f(n):\n    return format(n, '.2f')\n",
    ],
    ids=["fixed", "grouped", "percent", "comma", "format-call"],
)
def test_rule_c_sees_a_numeric_spec(source: str) -> None:
    assert _scan_source(source)["C"] == [("f", 2)]


@pytest.mark.parametrize(
    "source",
    [
        "def f(n):\n    return f'{n}%'\n",
        "def f(n):\n    return f'moved {n} pp'\n",
        "def f(n):\n    return f'{n} days to go'\n",
        "def f(n):\n    return f'in {n}d'\n",
        "def f(n):\n    return f'{n} vol points'\n",
        "def f(n):\n    return f'{n} years'\n",
        "def f(n):\n    return str(n) + '%'\n",
        "def f(n):\n    return '%.1f%%' % n\n",
    ],
    ids=[
        "percent",
        "pp",
        "days",
        "d",
        "vol-points",
        "years",
        "concatenated",
        "percent-operator",
    ],
)
def test_rule_d_sees_a_unit_written_by_hand(source: str) -> None:
    assert _scan_source(source)["D"] == [("f", 2)]


@pytest.mark.parametrize(
    "source",
    [
        "def f(n):\n    return f'{format_pct(n, of=None)}'\n",
        "def f(n):\n    return f'{n} contracts, {n} legs'\n",
        'def f():\n    """Say 5% or 3 days in a docstring."""\n',
        "def f(n):\n    return f'95% VaR {n}'\n",
        "def f(n):\n    return f'{n}-' + 'x'\n",
    ],
    ids=["formatter", "other-units", "docstring", "fixed-label", "dash"],
)
def test_rule_d_passes_a_formatted_value_and_a_fixed_label(
    source: str,
) -> None:
    assert _scan_source(source)["D"] == []


def test_a_formatted_value_passes_all_four_rules() -> None:
    source = "def f(d, n):\n    return f'{format_date(d)} {format_money(n)}'\n"

    assert _scan_source(source) == {"A": [], "B": [], "C": [], "D": []}


def test_a_name_that_is_not_a_date_is_not_flagged() -> None:
    source = "def f(update, wound):\n    return f'{update} {wound}'\n"

    assert _scan_source(source)["B"] == []


def test_the_function_is_named_so_an_exemption_is_narrow() -> None:
    source = (
        "class A:\n"
        "    def one(self, d):\n"
        "        return d.isoformat()\n"
        "def two(d):\n"
        "    return d.isoformat()\n"
    )

    found = _scan_source(source)["A"]

    assert sorted(w for w, _ in found) == ["A.one", "two"]


def test_storage_modules_are_the_only_ones_skipped() -> None:
    scanned = {rel for rel, _ in _modules()}

    assert "formatters/values.py" in scanned
    assert "app/pages/monitor.py" in scanned
    # 12a.2 (#631): the vendor error text and LegRecord.label() were reader
    # text inside a whole-folder exemption. Only the writers are skipped now.
    assert "marketdata/cboe_fred_provider.py" in scanned
    assert "portfolio/book_record.py" in scanned
    assert "persistence.py" not in scanned
    assert "history_store.py" not in scanned
