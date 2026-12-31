"""Unit-test coverage must stay at or above the baseline table in TESTING.md.

The documented run measures it (see TESTING.md, Coverage):

    .venv/bin/python -m pytest -q --ignore=tests/browser --cov=app --cov-report=term-missing --cov-fail-under=95

The file name starts with `test_zz_` on purpose: pytest collects files in sorted order, so this
one runs after every other unit test and sees the whole run's coverage data. A plain run without
`--cov` has no active coverage collector and skips the floor check; the doc-sync checks still run.

The baseline table, the floor (`--cov-fail-under`, read from the documented command), CI and this
test share one source of truth in TESTING.md. Per-module percentages are compared the way
coverage.py displays them (`display_covered`). The total is checked the way pytest-cov actually
judges it, which is two different ways: its exit status rounds (`should_fail_under`) but its
summary line compares the raw float and prints FAIL when the unrounded total is below the floor.
Both must pass here, so the documented floor stays a whole point below the exact total.
"""
from __future__ import annotations

import re
from pathlib import Path

import coverage
import pytest
from coverage.results import Numbers, display_covered, should_fail_under

ROOT = Path(__file__).resolve().parents[1]
TESTING = ROOT / "TESTING.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"
COVERAGE_HEADING = "## Coverage"
_MODULE_NAME = re.compile(r"app/[A-Za-z0-9_]+\.py")


def _app_files() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "app").glob("*.py"))


def _percent(statements: int, missed: int) -> float:
    """Covered share of the statements, or 100 for a file with nothing to measure."""
    if statements == 0:
        return 100.0
    return (100.0 * (statements - missed)) / statements


def _display(percent: float) -> int:
    """Whole percent as coverage.py prints it: 0 only at truly 0, 100 only at truly 100."""
    if 0 < percent < 1:
        percent = 1.0
    elif 99 < percent < 100:
        percent = 99.0
    return int(round(percent, 0))


def _section(text: str, heading: str) -> str:
    """Return the body under a level-two heading, up to the next level-two heading."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == heading:
            body = []
            for rest in lines[i + 1:]:
                if rest.startswith("## "):
                    break
                body.append(rest)
            return "\n".join(body)
    raise ValueError(f"no {heading!r} section")


def _parse_baseline(text: str) -> tuple[dict[str, tuple[int, int, int]], tuple[int, int, int]]:
    """Read the Coverage table: ({module: (statements, missed, shown percent)}, total row).

    Raises ValueError with the offending line for anything malformed or inconsistent, so the doc
    can't quietly drift into numbers that don't add up.
    """
    section = _section(text, COVERAGE_HEADING)
    modules: dict[str, tuple[int, int, int]] = {}
    total: tuple[int, int, int] | None = None
    for raw in section.splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 4:
            raise ValueError(f"coverage table row needs 4 columns: {raw!r}")
        name_cell, stmts_cell, missed_cell, pct_cell = cells
        if stmts_cell == "Statements" or set(stmts_cell) <= set("-: "):
            continue  # header and separator
        name = name_cell.strip("*` ")
        is_total = name.lower() == "total"
        if not is_total and not _MODULE_NAME.fullmatch(name):
            raise ValueError(f"not an app module row: {raw!r}")
        bare_pct = pct_cell.strip("* ").rstrip("%")
        if not pct_cell.strip("* ").endswith("%") or not bare_pct.isdigit():
            raise ValueError(f"covered cell must be a whole percent: {raw!r}")
        try:
            stmts, missed = int(stmts_cell), int(missed_cell)
        except ValueError:
            raise ValueError(f"statements and missed must be whole numbers: {raw!r}") from None
        if stmts < 0 or missed < 0 or missed > stmts:
            raise ValueError(f"missed must be between 0 and statements: {raw!r}")
        shown = int(bare_pct)
        expected = _display(_percent(stmts, missed))
        if shown != expected:
            raise ValueError(f"{name}: {stmts} statements, {missed} missed is {expected}%, not {shown}%")
        row = (stmts, missed, shown)
        if is_total:
            if total is not None:
                raise ValueError("coverage table has more than one Total row")
            total = row
        else:
            if name in modules:
                raise ValueError(f"module listed twice: {name}")
            modules[name] = row
    if not modules:
        raise ValueError("coverage table has no module rows")
    if total is None:
        raise ValueError("coverage table has no **Total** row")
    if sum(r[0] for r in modules.values()) != total[0] or sum(r[1] for r in modules.values()) != total[1]:
        raise ValueError("Total row does not equal the sum of the module rows")
    return modules, total


def _total_fails(pc: float, floor: int) -> bool:
    """Whether pytest-cov fails a run whose exact total is `pc` against `floor`.

    pytest-cov checks the total twice, and in the last fraction of a point they disagree: the exit
    status calls coverage.py's `should_fail_under`, which rounds to whole points, while the summary
    line compares the raw float and prints "FAIL Required test coverage of N% not reached". A run
    that prints FAIL is not green, so either check failing counts as a failure.
    """
    return should_fail_under(pc, floor, 0) or pc < floor


def _compare(measured: dict[str, tuple[int, int, float]],
             baseline_modules: dict[str, tuple[int, int, int]],
             floor: int) -> tuple[bool, str]:
    """Check measured (statements, missed, percent) rows against the doc baseline and floor.

    Returns (failed, report). A module fails when its displayed percent is under its baseline;
    the total fails when either of pytest-cov's checks fires (see `_total_fails`).
    """
    failed = False
    lines = [f"{'Module':<20} {'Now':>5} {'Baseline':>9}"]
    total_stmts = total_missed = 0
    for rel in sorted(baseline_modules):
        want = baseline_modules[rel][2]
        if rel not in measured:
            failed = True
            lines.append(f"{rel:<20} {'--':>5} {want:>8}%  missing from coverage data")
            continue
        stmts, missed, pct = measured[rel]
        total_stmts += stmts
        total_missed += missed
        now = int(display_covered(pct, 0))
        if now < want:
            failed = True
            lines.append(f"{rel:<20} {now:>4}% {want:>8}%  below")
        else:
            lines.append(f"{rel:<20} {now:>4}% {want:>8}%")
    totals = Numbers(n_files=len(measured), n_statements=total_stmts, n_missing=total_missed)
    now_total = int(display_covered(totals.pc_covered, 0))
    if _total_fails(totals.pc_covered, floor):
        failed = True
        verdict = "below"
    else:
        verdict = ""
    lines.append(f"{'TOTAL':<20} {now_total:>4}% {floor:>8}%  {verdict}"
                 f"  ({total_stmts} statements, {total_missed} missed, {totals.pc_covered:.2f}% exact)")
    return failed, "\n".join(lines)


def _measure() -> dict[str, tuple[int, int, float]] | None:
    """Current in-memory coverage per app module, or None when not running under coverage."""
    cov = coverage.Coverage.current()
    if cov is None:
        return None
    rows: dict[str, tuple[int, int, float]] = {}
    for rel in _app_files():
        _, statements, _, missing, _ = cov.analysis2(str((ROOT / rel).resolve()))
        nums = Numbers(n_files=1, n_statements=len(statements), n_missing=len(missing))
        rows[rel] = (len(statements), len(missing), nums.pc_covered)
    return rows


# ---- the real files stay in step ------------------------------------------------------------


def test_testing_md_baseline_lists_every_app_module_once():
    modules, _ = _parse_baseline(TESTING.read_text(encoding="utf-8"))
    assert sorted(modules) == _app_files()


# ---- the floor: the --cov-fail-under value in the documented command -------------------------

_FLOOR_FLAG = re.compile(r"--cov-fail-under=(\d+)(?![\d.])")


def _parse_floor(text: str) -> int:
    """The coverage floor: the single whole-number --cov-fail-under value shown in TESTING.md.

    The floor is read from the documented command, not from the table's Total row: the table
    shows the whole percent the report prints (96% for 95.57%), and the floor must sit at or
    below the unrounded total so pytest-cov's summary line never prints FAIL.
    """
    section = _section(text, COVERAGE_HEADING)
    values = {int(v) for v in _FLOOR_FLAG.findall(section)}
    if len(values) != 1:
        raise ValueError("the Coverage section must show exactly one whole-number --cov-fail-under value")
    floor = values.pop()
    if not 1 <= floor <= 100:
        raise ValueError(f"--cov-fail-under must be between 1 and 100, not {floor}")
    return floor


def test_documented_command_and_ci_use_the_same_floor():
    text = TESTING.read_text(encoding="utf-8")
    _, total = _parse_baseline(text)
    floor = _parse_floor(text)
    assert floor <= total[2], "the floor cannot be above the total shown in the table"
    section = _section(text, COVERAGE_HEADING)
    for flag in (f"--cov-fail-under={floor}", "--cov=app", "--cov-report=term-missing",
                 "--ignore=tests/browser"):
        assert flag in section, f"the Coverage section of TESTING.md does not show {flag}"
    ci = CI.read_text(encoding="utf-8")
    assert f"--cov-fail-under={floor}" in ci, "CI does not use the floor from the TESTING.md command"
    assert "--cov=app" in ci, "CI does not measure app coverage"


def test_total_coverage_does_not_drop_below_baseline():
    measured = _measure()
    if measured is None:
        pytest.skip("run the unit suite with --cov=app to check the coverage baseline (see TESTING.md)")
    text = TESTING.read_text(encoding="utf-8")
    baseline_modules, _ = _parse_baseline(text)
    floor = _parse_floor(text)
    assert sorted(measured) == sorted(baseline_modules), "app modules and the TESTING.md table differ"
    failed, report = _compare(measured, baseline_modules, floor)
    if failed:
        pytest.fail(
            "Unit-test coverage fell below the baseline in TESTING.md.\n\n" + report
            + "\n\nCover the new lines, or raise the baseline in TESTING.md if the change is reviewed."
        )


# ---- the table parser: valid shapes and misuse ----------------------------------------------


def _doc(rows: str, tail: str = "\n## Next section\n\n| not | parsed | here | 1 |\n") -> str:
    return f"# Testing\n\n## Coverage\n\n{rows}\n{tail}"


GOOD_TABLE = (
    "| Module | Statements | Missed | Covered |\n"
    "| --- | ---: | ---: | ---: |\n"
    "| `app/__init__.py` | 0 | 0 | 100% |\n"
    "| `app/accounts.py` | 190 | 28 | 85% |\n"
    "| **Total** | 190 | 28 | **85%** |\n"
)


def test_parse_baseline_reads_a_valid_table_and_ignores_other_sections():
    modules, total = _parse_baseline(_doc(GOOD_TABLE))
    assert modules == {"app/__init__.py": (0, 0, 100), "app/accounts.py": (190, 28, 85)}
    assert total == (190, 28, 85)


def test_parse_baseline_accepts_zero_statements_as_100_percent():
    doc = _doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
               "| `app/__init__.py` | 0 | 0 | 100% |\n| **Total** | 0 | 0 | **100%** |\n")
    modules, total = _parse_baseline(doc)
    assert modules["app/__init__.py"] == (0, 0, 100)
    assert total == (0, 0, 100)


def test_parse_baseline_pins_coverage_rounding_at_the_edges():
    # 199 of 200 is 99.5%, which coverage prints as 99% (never 100 until truly 100).
    ok = _doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
              "| `app/clock.py` | 200 | 1 | 99% |\n| **Total** | 200 | 1 | **99%** |\n")
    assert _parse_baseline(ok)[1] == (200, 1, 99)
    bad = ok.replace("99%", "100%")
    with pytest.raises(ValueError, match="is 99%, not 100%"):
        _parse_baseline(bad)
    # 1 of 200 is 0.5%, which coverage prints as 1% (never 0 until truly 0).
    low = _doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
               "| `app/clock.py` | 200 | 199 | 1% |\n| **Total** | 200 | 199 | **1%** |\n")
    assert _parse_baseline(low)[1] == (200, 199, 1)
    with pytest.raises(ValueError, match="is 1%, not 0%"):
        _parse_baseline(low.replace("1%", "0%"))


@pytest.mark.parametrize("doc, message", [
    ("# Testing\n\n### Coverage\n\n" + GOOD_TABLE, "no '## Coverage' section"),
    (_doc(""), "no module rows"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 | 85% |\n"), "no \\*\\*Total\\*\\* row"),
    (_doc(GOOD_TABLE + "| **Total** | 190 | 28 | **85%** |\n"), "more than one Total row"),
    (_doc(GOOD_TABLE + "| `app/accounts.py` | 190 | 28 | 85% |\n"), "listed twice"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 |\n| **Total** | 190 | 28 | **85%** |\n"), "needs 4 columns"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `notes.txt` | 1 | 0 | 100% |\n| **Total** | 1 | 0 | **100%** |\n"), "not an app module"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 | 85.5% |\n| **Total** | 190 | 28 | **85%** |\n"),
     "whole percent"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 | 85 |\n| **Total** | 190 | 28 | **85%** |\n"),
     "whole percent"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190.0 | 28 | 85% |\n| **Total** | 190 | 28 | **85%** |\n"),
     "whole numbers"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 191 | 85% |\n| **Total** | 190 | 191 | **85%** |\n"),
     "between 0 and statements"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | -1 | 0 | 100% |\n| **Total** | -1 | 0 | **100%** |\n"),
     "between 0 and statements"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 | 84% |\n| **Total** | 190 | 28 | **84%** |\n"),
     "is 85%, not 84%"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/accounts.py` | 190 | 28 | 85% |\n| **Total** | 191 | 28 | **85%** |\n"),
     "sum of the module rows"),
    (_doc("| Module | Statements | Missed | Covered |\n| --- | ---: | ---: | ---: |\n"
          "| `app/x.py` | 10 | 0 | 100% |\n| `app/x.py` | 10 | 0 | 100% |\n"
          "| **Total** | 20 | 0 | **100%** |\n"), "listed twice"),
])
def test_parse_baseline_refuses_malformed_or_inconsistent_tables(doc, message):
    with pytest.raises(ValueError, match=message):
        _parse_baseline(doc)


def test_parse_baseline_ignores_hostile_text_outside_table_rows():
    doc = _doc(
        "Intro with emoji 🚀, 中文, العربية and a zero-width​ space, plus <script>alert(1)</script>.\n\n"
        + GOOD_TABLE
        + "\n> ' OR 1=1--\n"
    )
    modules, total = _parse_baseline(doc)
    assert len(modules) == 2 and total == (190, 28, 85)


def test_display_matches_coverage_py_for_every_tenth_of_a_percent():
    for tenth in range(0, 1001):
        pc = tenth / 10
        assert _display(pc) == int(display_covered(pc, 0)), pc


# ---- the comparison: boundaries and failure shapes ------------------------------------------


def _measured(**modules):
    """Build measured rows from (statements, missed) pairs."""
    return {rel: (s, m, _percent(s, m)) for rel, (s, m) in modules.items()}


def test_compare_passes_when_everything_is_at_or_above_baseline():
    base_modules = {"app/a.py": (100, 10, 90)}
    measured = _measured(**{"app/a.py": (100, 10), "app/b.py": (50, 0)})
    failed, report = _compare(measured, base_modules, 90)
    assert failed is False
    assert "app/a.py" in report and "TOTAL" in report


def test_compare_fails_when_one_module_drops_below_its_baseline():
    base_modules = {"app/a.py": (100, 10, 90), "app/b.py": (100, 0, 100)}
    measured = _measured(**{"app/a.py": (100, 11), "app/b.py": (100, 0)})
    failed, report = _compare(measured, base_modules, 94)
    assert failed is True
    assert "app/a.py" in report and "below" in report


def test_compare_fails_when_the_total_drops_even_if_each_module_holds():
    # Two modules each meet their own floor, but the weighted total is 75% against a 76% floor.
    base_modules = {"app/a.py": (100, 0, 100), "app/b.py": (100, 50, 50)}
    measured = _measured(**{"app/a.py": (100, 0), "app/b.py": (100, 50)})
    failed, report = _compare(measured, base_modules, 76)
    assert failed is True
    assert "TOTAL" in report and "below" in report


def test_compare_total_uses_both_pytest_cov_checks():
    # The measured total is 95.57% (3667 of 3837), shown as 96% by the report.
    base = {"app/a.py": (3837, 170, 96)}
    measured = _measured(**{"app/a.py": (3837, 170)})
    # Against floor 95 both of pytest-cov's checks pass: the exit status and the summary line.
    assert _compare(measured, base, 95)[0] is False
    # Against floor 96 the exit status passes (rounding) but the summary line prints FAIL because
    # the raw 95.57 is below 96. That mismatch is why the documented floor is 95.
    assert should_fail_under(measured["app/a.py"][2], 96, 0) is False
    assert _compare(measured, base, 96)[0] is True


def test_compare_total_boundary_follows_the_raw_summary_line():
    # 93.9% rounds to 94 for the exit status, but the summary line compares 93.9 against 94 and
    # prints FAIL; the comparison follows the stricter check.
    measured = _measured(**{"app/a.py": (1000, 61)})
    base = {"app/a.py": (1000, 61, 94)}
    assert should_fail_under(measured["app/a.py"][2], 94, 0) is False
    assert _compare(measured, base, 94)[0] is True
    # 93.4% is below 94 by both checks, and equals floor 93 by both.
    lower = _measured(**{"app/a.py": (1000, 66)})
    assert _compare(lower, {"app/a.py": (1000, 66, 93)}, 94)[0] is True
    assert _compare(lower, {"app/a.py": (1000, 66, 93)}, 93)[0] is False


def test_compare_fails_when_a_baseline_module_is_missing_from_the_data():
    base_modules = {"app/a.py": (100, 10, 90), "app/gone.py": (10, 0, 100)}
    measured = _measured(**{"app/a.py": (100, 10)})
    failed, report = _compare(measured, base_modules, 90)
    assert failed is True
    assert "missing from coverage data" in report


def test_parse_floor_reads_the_single_documented_flag():
    doc = ("# Testing\n\n## Coverage\n\n```sh\npytest --cov=app --cov-fail-under=95\n```\n\n"
           "## Next section\n\n`--cov-fail-under=12` is not part of Coverage.\n")
    assert _parse_floor(doc) == 95


@pytest.mark.parametrize("section, message", [
    ("```sh\npytest --cov=app\n```\n", "exactly one"),
    ("```sh\npytest --cov-fail-under=95 --cov-fail-under=96\n```\n", "exactly one"),
    ("```sh\npytest --cov-fail-under=0\n```\n", "between 1 and 100"),
    ("```sh\npytest --cov-fail-under=101\n```\n", "between 1 and 100"),
    ("```sh\npytest --cov-fail-under=95.5\n```\n", "exactly one"),
])
def test_parse_floor_refuses_missing_ambiguous_or_out_of_range_flags(section, message):
    with pytest.raises(ValueError, match=message):
        _parse_floor(f"# Testing\n\n## Coverage\n\n{section}\n## Next section\n")
