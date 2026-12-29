"""Strict money input: the server's search rule matches the browser's parseMoney, the
non-two-decimal currencies are refused, and nothing already stored changes."""
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app import accounts, main
from tests.test_api import H, client, login  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]

# (typed text, range or None). Same table as tests/js/money.test.mjs, for the search box.
TABLE = [
    ("12", (1200, 1299)), ("12.5", (1250, 1259)), ("12.50", (1250, 1250)), ("1,000", (100000, 100099)), ("1,000.50", (100050, 100050)),
    ("$5", (500, 599)), ("€12.50", (1250, 1250)), ("£3", (300, 399)), ("-5", (500, 599)), ("$-5", (500, 599)), ("-$5", (500, 599)),
    (".5", (50, 59)), ("5.", (500, 599)), ("-0", (0, 99)), ("0", (0, 99)), (" 12.50 ", (1250, 1250)),
    ("12,50", None), ("1,5", None), ("1,00", None), ("1,2345", None), ("12.345", None), ("1e3", None), ("0x10", None),
    ("١٢٣", None), ("１２３", None), ("१२३", None), ("12abc", None), ("1.2.3", None), ("5 - 3", None), ("😀", None),
    ("1​2", None), ("9" * 400, None), ("9" * 11, None), ("", None), (".", None), ("$", None), ("--5", None), ("-$-5", None),
    ("1 000", None), ("<img src=x onerror=alert(1)>", None), ("' OR 1=1--", None), ("../../etc/passwd", None),
]


@pytest.mark.parametrize("text,want", TABLE)
def test_amount_range_table(text, want):
    assert main.amount_range(text) == want


def test_amount_range_none_input():
    assert main.amount_range(None) is None


def test_non_two_decimal_currency_is_refused(client):  # noqa: F811
    login(client)
    for code in ["JPY", "KRW", "VND", "CLP", "BHD", "KWD", "CLF", "XXX"]:
        r = client.patch("/api/household", headers=H, json={"currency": code})
        assert r.status_code == 422, code
        assert "two decimal" in r.json()["detail"]
    assert client.get("/api/state").json()["household"]["currency"] == "USD"
    for code in ["EUR", "GBP", "CAD", "USD"]:
        assert client.patch("/api/household", headers=H, json={"currency": code}).status_code == 200


def test_existing_jpy_household_is_left_alone(client):  # noqa: F811
    """A household that already has JPY keeps working: nothing is rewritten, other settings can change."""
    login(client)
    hid = client.get("/api/state").json()["household"]["id"]
    main._acct.execute("UPDATE households SET currency='JPY' WHERE id=?", (hid,))
    main._acct.commit()
    assert client.get("/api/state").json()["household"]["currency"] == "JPY"
    assert client.patch("/api/household", headers=H, json={"name": "Renamed"}).status_code == 200
    assert client.get("/api/state").json()["household"]["currency"] == "JPY"


def test_not_two_decimals_list_matches_iso_4217():
    """ISO 4217 (SIX list-one.xml, 2026-09-17): every code whose minor unit isn't 2 is refused."""
    iso_not_two = set("BHD BIF CLF CLP DJF GNF IQD ISK JOD JPY KMF KRW KWD LYD OMR PYG RWF TND UGX UYI UYW VND VUV XAF XOF XPF".split())
    assert iso_not_two <= main.NOT_TWO_DECIMALS
    assert not {"USD", "EUR", "GBP", "CAD", "AUD", "NZD", "MXN", "CHF", "SEK", "NOK", "DKK", "PLN", "INR", "BRL", "ZAR", "SGD"} & main.NOT_TWO_DECIMALS


def test_server_and_browser_lists_match():
    js = (ROOT / "app/static/money.js").read_text(encoding="utf8")
    m = re.search(r'NOT_TWO_DECIMALS = new Set\(\s*"([^"]+)"', js)
    assert set(m.group(1).split()) == set(main.NOT_TWO_DECIMALS)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_js_parser_table():
    r = subprocess.run(["node", "--test", "tests/js/money.test.mjs"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-1000:]


def _sums(db: Path) -> dict:
    """Every stored *_cents column summed, per table, for every household database under `db`."""
    out = {}
    for f in sorted(db.rglob("*.db")):
        c = sqlite3.connect(f)
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for col in [r[1] for r in c.execute(f'PRAGMA table_info("{t}")') if r[1].endswith("_cents")]:
                out[(f.name, t, col)] = c.execute(f'SELECT COUNT(*), COALESCE(SUM("{col}"),0) FROM "{t}"').fetchone()
        c.close()
    return out


def test_demo_database_cents_unchanged_by_this_branch(tmp_path):
    """Storage doesn't change: build the demo data, copy it, open the copy with the current code (migrations
    run), and every *_cents count and sum is identical. The only write path is the typed-amount parser."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("banktab_demo", ROOT / "tools" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    src = tmp_path / "demo"
    src.mkdir()
    demo.build(src, months=4, seed=7)
    before = _sums(src)
    assert before, "demo data has money columns"
    copy = tmp_path / "copy"
    shutil.copytree(src, copy)
    acct = accounts.open_accounts(copy)
    for (hid,) in acct.execute("SELECT id FROM households").fetchall():
        accounts.open_household(copy, hid).close()
    acct.close()
    assert _sums(copy) == before
