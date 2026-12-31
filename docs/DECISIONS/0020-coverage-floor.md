# 0020: Coverage baseline lives in TESTING.md and a last-collected test enforces it

Date: 2026-12-30 · Status: accepted

## Problem
Coverage was measured by hand with a locally installed `pytest-cov`: numbers were quoted in reviews,
but `pytest-cov` was not pinned, and nothing failed the build when total coverage dropped. A floor
also needs to be visible where people read about testing, not hidden in a CI flag.

## Decision
- Pin `pytest-cov==7.1.0` in `requirements-dev.txt` (its dependency `coverage==7.18.1` comes with
  it; both are dev-only and listed in `THIRD_PARTY.md`).
- **The baseline table in `TESTING.md` is the single source of truth**: statements, missed and
  covered percent per `app/*.py` module, plus the total, with the floor read from the
  `--cov-fail-under` flag in the documented command. `tests/test_zz_coverage_floor.py` reads both
  from the doc instead of keeping its own copy, and fails when the table or floor drifts from the
  files on disk, from the documented command, or from the CI workflow.
- **The floor is a whole percent below the exact total** (95% against 95.57%). pytest-cov judges
  the total twice and the two checks disagree in the last fraction of a point: its exit status
  calls coverage.py's `should_fail_under`, which rounds to whole points, while its summary line
  compares the raw float and prints `FAIL Required test coverage of N% not reached`. Setting the
  floor to the rounded-up percent (96 against 95.57%) makes the run exit 0 while printing FAIL.
  Instead the floor sits at or below the unrounded total, so both checks agree, and the floor
  test applies both checks so the doc can never promise a green log that prints `FAIL`.
- Two gates use that floor:
  - `--cov-fail-under=95` in the documented command and in the CI `test` job. It needs no test
    ordering and is the backstop.
  - The floor test. Its file name starts with `test_zz_` so pytest collects it after every other
    unit test and it sees the whole run's data from the active coverage collector. Plain runs
    without `--cov` skip it; a focused `--cov` run on one file does not collect it, so partial data
    never trips it.
- **Per-module floors as well as the total.** A module dropping below its row fails the test even
  when the total holds, because coverage moving from one file to another is not an improvement.
  When coverage genuinely rises, update the table and the `--cov-fail-under` value in the same
  change; both are checked against each other, and the floor may not exceed the displayed total
  or the exact measured total.
- The CI `test` job installs the test-only pins it needs (`hypothesis`, `pytest-cov`) instead of
  all of `requirements-dev.txt`, so it stays without Playwright.

## Consequences
- The unit suite under coverage takes about 11 minutes instead of 9, locally and in CI. Focused
  coverage runs on one file stay fast and are the normal tool while developing.
- A refactor that moves lines between modules can need a baseline update in the same pull request.
  That is deliberate: the diff shows the reviewer the new number.
- `tests/test_zz_coverage_floor.py` imports `coverage`, so running the unit suite now requires
  `pytest-cov` from `requirements-dev.txt`.

## Reversing it
Revert the commit. Nothing in the shipped app imports `pytest-cov` or `coverage`; the baseline
table in `TESTING.md` can stay as plain documentation.
