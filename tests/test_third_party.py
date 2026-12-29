"""Every pinned requirement must be listed in THIRD_PARTY.md at the same version.

Why: licences were unrecorded and a new dependency could slip in unnoticed. This fails when
requirements*.txt and THIRD_PARTY.md drift apart, and when the doc's links stop resolving.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# A requirement line is "name[extras]==version" and nothing else. Anything looser (>=, no pin,
# markers, hashes, odd spacing) is reported as not exact rather than skipped, so it can't slip by.
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")
_EXACT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[[^\]]*\])?==([A-Za-z0-9_.+!-]+)$")


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _parse(text):
    """Return (pins, not_exact) for requirements text. Every non-blank, non-comment, non -r line counts."""
    pins, not_exact = {}, []
    for raw in text.splitlines():
        line = raw.split(" #")[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line or line.startswith(("-r ", "--requirement")):
            continue
        m = _EXACT.match(line)
        if m:
            pins[_norm(m.group(1))] = m.group(2)
        else:
            n = _NAME.match(line)
            not_exact.append((_norm(n.group(1)) if n else None, raw.strip()))
    return pins, not_exact


def _pins(name):
    return _parse((ROOT / name).read_text(encoding="utf-8"))


def _problems(pins, not_exact, rows):
    missing = sorted(n for n in pins if n not in rows)
    missing += sorted(n for n, _ in not_exact if n and n not in rows and n not in missing)
    wrong = sorted(f"{n}: pinned {v}, doc {rows[n]}" for n, v in pins.items() if n in rows and rows[n] != v)
    loose = [line for _, line in not_exact]
    return missing, wrong, loose


def _doc_rows():
    rows = {}
    for line in (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 3 and cells[1] and cells[2] and re.match(r"^\d", cells[2]):
            rows[_norm(cells[1])] = cells[2]
    return rows


def test_every_pinned_requirement_is_in_third_party_md():
    pins, not_exact = {}, []
    for f in ("requirements.txt", "requirements-dev.txt"):
        p, n = _pins(f)
        pins.update(p)
        not_exact += n
    assert pins, "no pins found: the parser is broken"
    rows = _doc_rows()
    assert rows, "no rows found in THIRD_PARTY.md: the parser is broken"
    missing, wrong, loose = _problems(pins, not_exact, rows)
    assert not loose, f"Pin these exactly as name==version (no markers, hashes or ranges): {loose}"
    assert not missing, f"Add these to THIRD_PARTY.md: {missing}"
    assert not wrong, f"Update THIRD_PARTY.md versions: {wrong}"


# The five ways QA showed a requirement could slip past the old parser , plus the good case.
_BAD_LINES = [
    "fakepkg>=1.0",
    "fakepkg",
    "fakepkg ==1.0",
    "FakePkg==1.0 ; python_version>'3'",
    "fakepkg==1.0 --hash=sha256:abc",
]


def test_parser_flags_every_loose_or_undocumented_line():
    rows = _doc_rows()
    base = "# comment\n\n-r requirements.txt\nfastapi==" + rows["fastapi"] + "\n"
    assert _problems(*_parse(base), rows) == ([], [], [])
    for bad in _BAD_LINES:
        missing, wrong, loose = _problems(*_parse(base + bad + "\n"), rows)
        assert missing or wrong or loose, f"not caught: {bad!r}"
        assert "fakepkg" in missing, f"name not read from: {bad!r}"
    missing, _, loose = _problems(*_parse(base + "fakepkg==1.0\n"), rows)
    assert missing == ["fakepkg"] and not loose


def test_third_party_md_has_a_licence_cell_for_every_row():
    for line in (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| ") and "pypi.org" in line:
            cells = [c.strip() for c in line.split("|")]
            assert cells[3], f"{cells[1]} has no licence"


def test_relative_links_in_security_and_third_party_resolve():
    for doc in ("SECURITY.md", "THIRD_PARTY.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for target in re.findall(r"\]\((?!https?:|#|mailto:)([^)#\s]+)", text):
            assert (ROOT / target).exists(), f"{doc} links to missing {target}"
