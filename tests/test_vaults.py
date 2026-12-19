"""Vaults (savings, brokerage, retirement, home, debts) and net worth. All numbers are made up."""
import pytest
from fastapi.testclient import TestClient

from app import main, vaults as V
from tests.test_api import H, client, login, make_household  # noqa: F401  (client is a fixture)

FIDELITY = """Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar
Z12345678,Individual,SPAXX**,HELD IN MONEY MARKET,,,,$1204.33,
Z12345678,Individual,VTI,VANGUARD INDEX FDS TOTAL STK MKT,62,$312.40,+$2.45,$19368.80,+$151.90
Z12345678,Individual,VXUS,VANGUARD TOTAL INTL STOCK ETF,140,$68.15,+$0.27,$9541.00,+$37.80
Z12345678,Individual,BND,VANGUARD BD INDEX FDS TOTAL BND MRKT,80,$73.22,-$0.09,$5857.60,-$7.20
Z12345678,Individual,Pending Activity,,,,,$-50.00,
X98765432,ROTH IRA,FXAIX,FIDELITY 500 INDEX FUND,10.5,$228.47,+$1.67,$2398.94,+$17.54

"The data and information in this spreadsheet is provided to you solely for your use."
"Date downloaded 12/18/2026 6:04 PM ET"
"""

VANGUARD = """Account Number,Investment Name,Symbol,Shares,Share Price,Total Value,
11223344,Vanguard Target Retirement 2055 Fund,VFFVX,1402.3,58.91,82609.49,
11223344,Vanguard Federal Money Market Fund,VMFXX,120.5,1.00,120.50,
"""

SCHWAB = '''"Positions for account Individual ...321 as of 06:04 PM ET, 12/18/2026"

"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Security Type"
"SCHB","SCHWAB US BROAD MARKET ETF","100","$25.10","$2,510.00","ETFs & Closed End Funds"
"Cash & Cash Investments","--","--","--","$310.55","Cash and Money Market"
"Account Total","--","--","--","$2,820.55","--"
'''

K401 = """Investment,Shares,Price,Balance
Fidelity 500 Index Fund,310.512,228.47,"70,942.68"
Stable Value Fund,,,"8,410.00"
"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setenv("BANKTAB_NO_PRICES", "1")   # tests never call the price service


def hconn():
    return next(iter(main._households.values()))


def put_price(symbol, price, prev):
    hconn().execute("INSERT OR REPLACE INTO prices(symbol, price, prev_close, market_time, checked_at) VALUES (?,?,?,?,?)",
                    (symbol, price, prev, 1766091600, 9e12))


def test_parse_fidelity_vanguard_schwab_401k():
    p = V.parse_positions(FIDELITY)
    assert [a["key"] for a in p["accounts"]] == ["Z12345678", "X98765432"]
    assert [a["label"] for a in p["accounts"]] == ["Individual (…5678)", "ROTH IRA (…5432)"]   # names people know
    z = [r for r in p["rows"] if r["account"] == "Z12345678"]
    assert [r["symbol"] for r in z] == [None, "VTI", "VXUS", "BND"]   # money market isn't priced
    assert z[0]["cash"] and z[0]["value_cents"] == 120433 and z[0]["label"] == "SPAXX"
    assert z[1]["shares"] == 62 and z[1]["value_cents"] == 1936880
    assert p["skipped"] >= 1   # Pending activity and the disclaimer lines

    v = V.parse_positions(VANGUARD)
    assert [(r["symbol"], r["cash"]) for r in v["rows"]] == [("VFFVX", False), (None, True)]

    s = V.parse_positions(SCHWAB)   # title line + blank line before the header, an Account Total row
    assert [(r["symbol"], r["value_cents"]) for r in s["rows"]] == [("SCHB", 251000), (None, 31055)]

    k = V.parse_positions(K401)     # no symbol column at all: values from the file
    assert [(r["symbol"], r["value_cents"]) for r in k["rows"]] == [(None, 7094268), (None, 841000)]


def test_parse_rejects_junk():
    for bad in ["", "hello,world\n1,2\n", "Symbol,Description\nVTI,thing\n", "\x00\x01\x02", "Symbol,Value\n"]:
        with pytest.raises(ValueError):
            V.parse_positions(bad)
    with pytest.raises(ValueError):
        V.parse_positions("Symbol,Value\n" + "X,1\n" * 400)
    # A formula or script in a cell is just text; odd symbols aren't priced.
    p = V.parse_positions('Symbol,Description,Value\n"=HYPERLINK(1)","<script>",5\n"VTI;DROP",x,6\n')
    assert [r["symbol"] for r in p["rows"]] == [None, None]
    assert p["rows"][0]["name"] == "<script>"


def test_vault_crud_balances_and_net_worth(client):
    login(client)
    nw = client.get("/api/networth").json()
    assert nw["vaults"] == [] and nw["total_cents"] == 0

    home = client.post("/api/vaults", headers=H, json={"name": " Home ", "kind": "property"}).json()["id"]
    mort = client.post("/api/vaults", headers=H, json={"name": "Mortgage", "kind": "debt", "where_note": "Mr. Cooper"}).json()["id"]
    assert client.post(f"/api/vaults/{home}/balance", headers=H, json={"cents": 41000000}).status_code == 200
    assert client.post(f"/api/vaults/{mort}/balance", headers=H, json={"cents": 26841255}).status_code == 200
    nw = client.get("/api/networth").json()
    assert nw["total_cents"] == 41000000 - 26841255   # a debt counts against
    assert nw["by_kind"] == {"property": 41000000, "debt": -26841255}
    assert nw["by_owner"] == {"joint": 41000000 - 26841255}
    assert nw["history"][-1]["cents"] == 41000000 - 26841255

    # Same day again replaces the balance rather than adding a second one.
    client.post(f"/api/vaults/{home}/balance", headers=H, json={"cents": 42000000})
    d = client.get(f"/api/vaults/{home}").json()
    assert d["value_cents"] == 42000000 and len(d["history"]) == 1

    assert client.put(f"/api/vaults/{home}", headers=H, json={"name": "House", "kind": "property"}).status_code == 200
    assert client.delete(f"/api/vaults/{mort}", headers=H).status_code == 200
    assert client.delete(f"/api/vaults/{mort}", headers=H).status_code == 404
    assert client.get(f"/api/vaults/{mort}").status_code == 404
    assert [v["name"] for v in client.get("/api/networth").json()["vaults"]] == ["House"]


def test_bank_never_counts_and_fund_joins(client):
    login(client)
    assert client.get("/api/networth").json()["total_cents"] == 0   # budget money isn't net worth
    client.patch("/api/household/fund", headers=H, json={"fund_cents": 1420000})
    nw = client.get("/api/networth").json()
    assert nw["vaults"][0]["id"] == "fund" and nw["total_cents"] == 1420000
    assert nw["by_kind"] == {"cash": 1420000}


def test_holdings_import_pricing_and_day_change(client):
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "Brokerage", "kind": "invest", "valued": "holdings"}).json()["id"]
    pv = client.post(f"/api/vaults/{vid}/positions/preview", headers=H, json={"csv": FIDELITY}).json()
    assert pv["needs_account"] and len(pv["accounts"]) == 2
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": FIDELITY})
    assert r.status_code == 400   # must pick an account
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": FIDELITY, "account": "nope"})
    assert r.status_code == 400
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": FIDELITY, "account": "Z12345678"}).json()
    assert r["count"] == 4 and r["total_cents"] == 120433 + 1936880 + 954100 + 585760

    # No prices yet: the file's values stand in.
    d = client.get(f"/api/vaults/{vid}").json()
    assert d["value_cents"] == r["total_cents"] and d["day_cents"] == 0 and d["price_missing"]

    put_price("VTI", 320.00, 312.40)
    put_price("VXUS", 68.15, 68.15)
    put_price("BND", 73.00, 73.22)
    d = client.get(f"/api/vaults/{vid}").json()
    assert d["value_cents"] == 120433 + 62 * 32000 + 954100 + 80 * 7300
    assert d["day_cents"] == round(62 * (320 - 312.40) * 100) + round(80 * (73.00 - 73.22) * 100)
    assert not d["price_missing"]
    assert client.get("/api/networth").json()["day_cents"] == d["day_cents"]

    # Re-import replaces, it doesn't add.
    client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": FIDELITY, "account": "X98765432"})
    assert [h["symbol"] for h in client.get(f"/api/vaults/{vid}").json()["holdings"]] == ["FXAIX"]


def test_feeding_category_counts_until_next_update(client):
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "Roth IRA", "kind": "retire", "category_id": 2}).json()["id"]
    client.post(f"/api/vaults/{vid}/balance", headers=H, json={"cents": 3000000})
    hconn().execute("UPDATE vault_balances SET set_at='2000-01-01 00:00:00'")   # typed earlier than the entry below
    ym = client.get("/api/state").json()["summary"]["ym"]
    assert client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 2, "amount_cents": 50000,
                                                              "description": "Roth contribution"}).status_code == 200
    d = client.get(f"/api/vaults/{vid}").json()
    assert d["contrib_cents"] == 50000 and d["value_cents"] == 3050000
    client.post(f"/api/vaults/{vid}/balance", headers=H, json={"cents": 3060000})   # new statement: already in it
    assert client.get(f"/api/vaults/{vid}").json()["value_cents"] == 3060000


def test_vault_misuse(client):
    login(client)
    post = lambda b: client.post("/api/vaults", headers=H, json=b)  # noqa: E731
    assert post({"name": "", "kind": "cash"}).status_code == 400
    assert post({"name": "   ", "kind": "cash"}).status_code == 400
    assert post({"name": "x" * 41, "kind": "cash"}).status_code == 422
    assert post({"name": "X", "kind": "crypto"}).status_code == 422
    assert post({"name": "X", "kind": "debt", "valued": "holdings"}).status_code == 400
    assert post({"name": "X", "kind": "cash", "owner_id": 999}).status_code == 400     # not a member
    assert post({"name": "X", "kind": "cash", "owner_id": "1"}).status_code == 422     # strict ints
    assert post({"name": "X", "kind": "cash", "category_id": 999}).status_code == 400
    assert client.post("/api/vaults", json={"name": "X", "kind": "cash"}).status_code in (400, 403)   # no CSRF header
    vid = post({"name": "Savings", "kind": "cash"}).json()["id"]
    bal = lambda c: client.post(f"/api/vaults/{vid}/balance", headers=H, json={"cents": c})  # noqa: E731
    assert bal(-5).status_code == 422 and bal(1.5).status_code == 422 and bal(10**12).status_code == 422
    # A typed vault takes no positions; a holdings vault takes no typed balance.
    assert client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": VANGUARD}).status_code == 400
    hv = post({"name": "401k", "kind": "retire", "valued": "holdings"}).json()["id"]
    assert client.post(f"/api/vaults/{hv}/balance", headers=H, json={"cents": 5}).status_code == 400
    assert client.post(f"/api/vaults/{hv}/positions", headers=H, json={"csv": "garbage"}).status_code == 400
    assert client.post(f"/api/vaults/{hv}/positions", headers=H, json={"csv": "x" * (V.MAX_CSV_BYTES + 1)}).status_code == 422
    for i in range(V.MAX_VAULTS - 2):
        post({"name": f"V{i}", "kind": "other"})
    assert post({"name": "One too many", "kind": "other"}).status_code == 400


def test_vaults_are_per_household(client, tmp_path):
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "Ours", "kind": "cash"}).json()["id"]
    make_household(tmp_path, "Other", "pat")
    other = TestClient(main.app)
    assert other.post("/api/login", headers=H, json={"username": "pat", "password": "correct horse battery"}).status_code == 200
    assert other.get("/api/networth").json()["vaults"] == []
    assert other.get(f"/api/vaults/{vid}").status_code == 404
    assert other.post(f"/api/vaults/{vid}/balance", headers=H, json={"cents": 1}).status_code == 404
    assert other.delete(f"/api/vaults/{vid}", headers=H).status_code == 404
    # Someone from another household can't be made an owner here.
    pat = main._acct.execute("SELECT id FROM users WHERE username='pat'").fetchone()[0]
    assert client.post("/api/vaults", headers=H, json={"name": "X", "kind": "cash", "owner_id": pat}).status_code == 400


def test_refresh_prices_fake_service(tmp_path):
    from app import core
    conn = core.connect(tmp_path / "h.db")
    core.init_db(conn)
    calls = []

    def fake(sym):
        calls.append(sym)
        return None if sym == "BAD" else {"price": 10.5, "prev": 10.0, "market_time": 1}
    assert V.refresh_prices(conn, ["VTI", "BAD", "VTI", "bad sym!", ""], fetch=fake, now=1000) == 1
    assert sorted(calls) == ["BAD", "VTI"]
    assert V.refresh_prices(conn, ["VTI", "BAD"], fetch=fake, now=1000 + 60) == 0   # within 30 minutes: no refetch
    assert len(calls) == 2
    row = conn.execute("SELECT price, prev_close FROM prices WHERE symbol='VTI'").fetchone()
    assert (row[0], row[1]) == (10.5, 10.0)
    assert conn.execute("SELECT price FROM prices WHERE symbol='BAD'").fetchone()[0] is None
