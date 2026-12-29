"""Every environment variable the code reads must be documented in .env.example.

Why: the docs drifted before (undocumented settings, a wrong default). This fails the build
when someone adds os.environ/getenv without documenting it.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Variables that don't belong in .env.example, with the reason.
ALLOWLIST: set[str] = set()


def _read_in_code() -> set[str]:
    found = set()
    for folder in ("app", "tools"):
        for f in (ROOT / folder).rglob("*.py"):
            text = f.read_text(encoding="utf-8")
            found |= set(re.findall(r"(?:environ(?:\.get)?|getenv)\(?\[?\s*[\"']([A-Z][A-Z0-9_]+)[\"']", text))
    return found


def test_every_env_var_is_documented():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    used = _read_in_code()
    assert used, "scan found nothing: the regex is broken"
    missing = sorted(v for v in used - ALLOWLIST if v not in example or v not in readme)
    assert not missing, f"Document these in .env.example and README.md: {missing}"


def test_base_url_not_set_in_example():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert not [l for l in lines if l.startswith("BUDGET_BASE_URL=")], "a copied .env would break invite links"
