"""Every relative link and every backticked repo path in the docs must point at a real file.

Catches docs that drift from the code. External (http) links are not fetched.
Paths with wildcards or placeholders, and paths written as examples, are skipped.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "ACCESSIBILITY.md", ROOT / "README.md", ROOT / "TESTING.md", ROOT / "CHANGELOG.md",
        ROOT / "docs" / "ARCHITECTURE.md",
        *sorted((ROOT / "docs" / "DECISIONS").glob("*.md"))]
LINK = re.compile(r"\]\(([^)\s]+)\)")
CODE = re.compile(r"`((?:app|tests|tools|docs|\.github)/[A-Za-z0-9_./-]+?)(?::\d+(?:-\d+)?)?`")
# Paths named in the docs on purpose that don't exist in this repo.
ELSEWHERE: set[str] = set()


def test_docs_exist():
    for d in DOCS:
        assert d.is_file(), d


def test_relative_links_resolve():
    bad = []
    for d in DOCS:
        for target in LINK.findall(d.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            path = target.split("#")[0]
            if not (d.parent / path).exists():
                bad.append(f"{d.relative_to(ROOT)} -> {target}")
    assert not bad, bad


def test_backticked_paths_exist():
    bad = []
    for d in DOCS:
        for p in CODE.findall(d.read_text(encoding="utf-8")):
            if p in ELSEWHERE or "<" in p or "*" in p:
                continue
            if not (ROOT / p).exists():
                bad.append(f"{d.relative_to(ROOT)} -> {p}")
    assert not bad, bad


def test_cited_lines_are_inside_the_file():
    """A `file:line` citation can't point past the end of the file."""
    bad = []
    pat = re.compile(r"`((?:app|tests|tools)/[A-Za-z0-9_./-]+):(\d+)(?:-(\d+))?`")
    for d in DOCS:
        for f, a, b in pat.findall(d.read_text(encoding="utf-8")):
            p = ROOT / f
            if p.is_file():
                n = len(p.read_text(encoding="utf-8").splitlines())
                if int(b or a) > n:
                    bad.append(f"{d.relative_to(ROOT)} -> {f}:{b or a} (file has {n} lines)")
    assert not bad, bad


def test_testing_setup_works_on_a_python3_only_box():
    """Setup must use `python3` (stock Debian has no `python`) and install every tool it later runs."""
    text = (ROOT / "TESTING.md").read_text(encoding="utf-8")
    assert "python3 -m venv .venv" in text
    assert not re.search(r"(?m)^python -m venv", text)
    # The audit command must use the venv's pip-audit, and Setup must install it.
    assert ".venv/bin/pip install pip-audit" in text
    assert re.search(r"`\.venv/bin/pip-audit -r requirements\.txt -r requirements-dev\.txt`", text)
    assert not re.search(r"`pip-audit ", text)
