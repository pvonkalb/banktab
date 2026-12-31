import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import accounts, core, main

H = {"X-Budget": "1"}


def reset_app(monkeypatch, data_dir):
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "_acct", None)
    monkeypatch.setattr(main, "_households", {})
    monkeypatch.setattr(main, "_synced", set())
    monkeypatch.setattr(main, "BACKUP_KEEP", 0)
    monkeypatch.setattr(main, "_setup_code", None)
    monkeypatch.setattr(main, "_creators_filled", set())
    main._hits.clear()


def make_household(data_dir, name, username, password="correct horse battery", hid_cats=True):
    acct = accounts.open_accounts(data_dir)
    hid = accounts.create_household(acct, data_dir, name, setup_done=True)
    uid = acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,'owner')",
                       (username, username.title(), accounts.hash_password(password), hid)).lastrowid
    acct.close()
    conn = accounts.open_household(data_dir, hid)
    if hid_cats:
        conn.execute("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (1,'Food/Drink','Needs',1,120000)")
        conn.execute("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (2,'Misc','Fun',2,44000)")
        conn.execute("INSERT INTO income(name, amount_cents) VALUES ('work', 500000)")
    conn.close()
    return hid, uid


@pytest.fixture
def client(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Sam & Alex", "sam")
    c = TestClient(main.app)
    yield c
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def login(c):
    r = c.post("/api/login", headers=H, json={"username": "sam", "password": "correct horse battery"})
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()


def test_requires_login(client):
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/entries", json={}, headers=H).status_code == 401


def test_wrong_password_and_throttle(client):
    for _ in range(5):
        assert client.post("/api/login", headers=H, json={"username": "sam", "password": "nope"}).status_code == 401
    r = client.post("/api/login", headers=H, json={"username": "sam", "password": "correct horse battery"})
    assert r.status_code == 429


def test_writes_need_custom_header(client):
    login(client)
    st = client.get("/api/state").json()
    ym = st["summary"]["ym"]
    body = {"ym": ym, "category_id": 1, "amount_cents": 1234, "description": "costco"}
    assert client.post("/api/entries", json=body).status_code == 403
    assert client.post("/api/entries", json=body, headers=H).status_code == 200


def test_full_flow(client):
    login(client)
    st = client.get("/api/state").json()
    ym = st["summary"]["ym"]
    assert st["summary"]["unassigned"] == 500000 - 164000

    r = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 5000,
                                                     "description": "grocer", "intent": "need"})
    tid = r.json()["id"]
    client.post("/api/moves", headers=H, json={"ym": ym, "from_id": 2, "to_id": 1, "amount_cents": 1000})
    client.post("/api/entries", headers=H, json={"kind": "add", "ym": ym, "category_id": 2, "amount_cents": 40000,
                                                 "description": "gift"})
    cats = {c["name"]: c for c in client.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    assert cats["Food/Drink"]["left"] == 120000 - 5000 + 1000
    assert cats["Misc"]["left"] == 44000 - 1000 + 40000

    assert client.patch(f"/api/entries/{tid}", headers=H, json={"amount_cents": 6000}).status_code == 200
    assert client.get(f"/api/entries/{tid}").json()["amount_cents"] == 6000

    txs = client.get(f"/api/transactions?ym={ym}").json()
    assert len(txs) == 4
    assert client.get("/api/suggestions").json()[0]["category_id"] in (1, 2)

    # tags + tracking-only record + CSV
    tag = client.post("/api/tags", headers=H, json={"name": "Medical", "kind": "tax"}).json()["id"]
    client.post("/api/records", headers=H, json={"amount_cents": 12500, "description": "clinic", "tag_ids": [tag],
                                                 "date": "2026-03-02"})
    client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": [tag], "reimbursed": True})
    t = next(x for x in client.get("/api/tags").json() if x["id"] == tag)
    assert t["total"] == 12500 + 6000 and t["n"] == 2
    csv = client.post(f"/api/tags/{tag}/export.csv", headers=H, json={"password": PW}).text
    assert "clinic" in csv and "125.00" in csv

    # month budget override for this month only
    client.put(f"/api/months/{ym}/budgets/1", headers=H, json={"amount_cents": 100000})
    cats = {c["name"]: c for c in client.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    assert cats["Food/Drink"]["budget"] == 100000

    # a month that hasn't started can't be closed
    nxt = f"{int(ym[:4]) + (ym[5:] == '12')}-{int(ym[5:]) % 12 + 1:02d}"
    assert client.post(f"/api/months/{nxt}/close", headers=H).status_code == 400


def test_security_headers_and_spa(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/api/nope").status_code in (401, 404)


def test_tracker_years_and_delete(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    tag = client.post("/api/tags", headers=H, json={"name": "House repairs", "kind": "tax"}).json()["id"]
    other = client.post("/api/tags", headers=H, json={"name": "Remodel"}).json()["id"]
    # records from different years (the app also stamps each record with the current year)
    for d, amt in [("2023-05-01", 100), ("2024-06-01", 200), ("2025-07-01", 300)]:
        client.post("/api/records", headers=H, json={"amount_cents": amt, "date": d, "tag_ids": [tag]})
    shared = client.post("/api/records", headers=H, json={"amount_cents": 50, "date": "2025-01-01",
                                                          "tag_ids": [tag, other]}).json()["id"]
    spend = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 999,
                                                         "description": "lowes", "tag_ids": [tag]}).json()["id"]
    t = next(x for x in client.get("/api/tags").json() if x["id"] == tag)
    assert {y["year"]: y["total"] for y in t["years"]} == {"2023": 100, "2024": 200, "2025": 350, ym[:4]: 999}

    # close (archive) and reopen
    client.put(f"/api/tags/{tag}", headers=H, json={"name": "House repairs", "kind": "tax", "archived": True})
    assert next(x for x in client.get("/api/tags").json() if x["id"] == tag)["archived"]

    # delete: its own records go, shared record and envelope purchase stay
    assert client.delete(f"/api/tags/{tag}").status_code == 403  # needs X-Budget header
    r = client.delete(f"/api/tags/{tag}", headers=H).json()
    assert r["records_deleted"] == 3
    assert all(x["id"] != tag for x in client.get("/api/tags").json())
    assert client.get(f"/api/entries/{shared}").status_code == 200
    assert client.get(f"/api/entries/{spend}").json()["amount_cents"] == 999
    assert next(x for x in client.get("/api/tags").json() if x["id"] == other)["total"] == 50
    assert client.delete(f"/api/tags/{tag}", headers=H).status_code == 404


def test_reports(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 5000, "description": "grocer", "intent": "need"})
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 700, "description": "x"})
    client.post("/api/entries", headers=H, json={"kind": "add", "ym": ym, "category_id": 2, "amount_cents": 40000, "description": "gift"})
    client.post("/api/moves", headers=H, json={"ym": ym, "from_id": 2, "to_id": 1, "amount_cents": 1000})
    r = client.get(f"/api/reports?start={ym}&end={ym}").json()
    rows = {x["category_id"]: x for x in r["rows"]}
    # the move isn't spending; it shows as moved (positive = in)
    assert rows[1] == {"ym": ym, "category_id": 1, "budget": 120000, "spent": 5700, "added": 0, "moved": 1000, "to_fund": 0}
    assert rows[2]["spent"] == 0 and rows[2]["added"] == 40000 and rows[2]["moved"] == -1000
    # the bank line ends where the dashboard's bank total is
    assert r["bank"][-1] == {"ym": ym, "bank": client.get(f"/api/state?ym={ym}").json()["summary"]["bank_total"]}
    assert {x["intent"]: x["spent"] for x in r["intents"]} == {"need": 5000, "": 700}
    assert client.get(f"/api/reports?start={ym}&end=2001-01").status_code == 400
    assert client.get("/api/reports?start=nope&end=2001-01").status_code == 400


def test_split_move_is_all_or_nothing(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    cid = client.post("/api/categories", headers=H, json={"name": "Gas", "grp": "Needs", "default_budget_cents": 20000}).json()["id"]
    left = lambda: {c["name"]: (c["left"], c["moved"]) for c in client.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    before = left()
    # $12.40 into Gas: $7.40 from Food/Drink and $5.00 from Misc, in one save
    r = client.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": cid, "sources": [
        {"from_id": 1, "amount_cents": 740}, {"from_id": 2, "amount_cents": 500}]})
    assert r.status_code == 200 and len(r.json()["move_ids"]) == 2
    after = left()
    assert after["Gas"] == (before["Gas"][0] + 1240, 1240)
    assert after["Food/Drink"] == (before["Food/Drink"][0] - 740, -740)
    assert after["Misc"] == (before["Misc"][0] - 500, -500)
    # a bad second source (unknown category) saves nothing, not even the good first one
    r = client.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": cid, "sources": [
        {"from_id": 1, "amount_cents": 100}, {"from_id": 999, "amount_cents": 100}]})
    assert r.status_code == 400 and left() == after
    # same category twice, moving into itself, empty, and zero amounts are refused
    for sources in ([{"from_id": 1, "amount_cents": 100}, {"from_id": 1, "amount_cents": 100}],
                    [{"from_id": cid, "amount_cents": 100}], []):
        assert client.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": cid, "sources": sources}).status_code in (400, 422)
    assert client.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": cid, "sources": [
        {"from_id": 1, "amount_cents": 0}]}).status_code == 422
    assert left() == after


def test_frequent_categories(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    assert client.get("/api/categories/frequent").json() == {"spend": [], "add": []}
    import datetime as dt
    today = dt.date.today().isoformat()
    c3 = client.post("/api/categories", headers=H, json={"name": "Gas", "grp": "Needs"}).json()["id"]
    for cat, n in ((2, 3), (1, 2), (c3, 1)):   # used once isn't "frequent"
        for _ in range(n):
            client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cat, "amount_cents": 100, "kind": "spend", "date": today})
    for _ in range(2):
        r = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": c3, "amount_cents": 100, "kind": "add", "date": today})
        assert r.status_code == 200, r.text
    assert client.get("/api/categories/frequent").json() == {"spend": [2, 1], "add": [c3]}
    # long-ago entries don't count
    old = (dt.date.today() - dt.timedelta(days=120)).isoformat()
    for _ in range(5):
        client.post("/api/entries", headers=H, json={"ym": ym, "category_id": c3, "amount_cents": 100, "kind": "spend", "date": old})
    assert client.get("/api/categories/frequent").json()["spend"] == [2, 1]


def test_household_buffer_setting(client):
    login(client)
    assert client.get("/api/state").json()["household"]["buffer_cents"] is None
    assert client.patch("/api/household", headers=H, json={"buffer_cents": 2500}).status_code == 200
    assert client.get("/api/state").json()["household"]["buffer_cents"] == 2500
    client.patch("/api/household", headers=H, json={"name": "Renamed"})          # other edits leave it alone
    assert client.get("/api/state").json()["household"]["buffer_cents"] == 2500
    client.patch("/api/household", headers=H, json={"buffer_cents": 0})          # 0 = off
    assert client.get("/api/state").json()["household"]["buffer_cents"] is None
    assert client.patch("/api/household", headers=H, json={"buffer_cents": -5}).status_code == 422



def test_emergency_fund_balance(client):
    login(client)
    hh = lambda: client.get("/api/state").json()["household"]
    assert hh()["fund_cents"] is None and hh()["fund_as_of"] is None
    r = client.patch("/api/household/fund", headers=H, json={"fund_cents": 1420000})
    assert r.status_code == 200 and r.json() == {"fund_cents": 1420000, "fund_as_of": dt.date.today().isoformat()}
    assert hh()["fund_cents"] == 1420000 and hh()["fund_as_of"] == dt.date.today().isoformat()
    client.patch("/api/household", headers=H, json={"buffer_cents": 2500})        # other settings leave it alone
    assert hh()["fund_cents"] == 1420000
    assert client.patch("/api/household/fund", headers=H, json={"fund_cents": 0}).status_code == 200   # $0 is a real balance
    assert hh()["fund_cents"] == 0
    for bad in (-1, 10**10, 12.5, "100", True):
        assert client.patch("/api/household/fund", headers=H, json={"fund_cents": bad}).status_code == 422, bad
    assert client.patch("/api/household/fund", headers=H, json={}).status_code == 422          # must say what to set
    assert client.patch("/api/household/fund", json={"fund_cents": 5}).status_code == 403     # CSRF header required
    assert hh()["fund_cents"] == 0
    client.patch("/api/household/fund", headers=H, json={"fund_cents": None})                  # clear
    assert hh()["fund_cents"] is None and hh()["fund_as_of"] is None
    # never touches the budget
    s = client.get("/api/state").json()["summary"]
    client.patch("/api/household/fund", headers=H, json={"fund_cents": 999})
    assert client.get("/api/state").json()["summary"] == s



def test_emergency_fund_transfers(client, monkeypatch):
    login(client)
    st = client.get("/api/state").json(); ym = st["summary"]["ym"]
    post = lambda **kw: client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, **kw})
    fund = lambda: client.get("/api/fund").json()
    before = client.get(f"/api/state?ym={ym}").json()["summary"]
    # logged before any balance is entered: counted, but there's no estimate to add it to
    early = post(amount_cents=30000, fund=True, description="early").json()["id"]
    assert fund() == {"entered": None, "as_of": None, "estimate": None, "transfers": [], "logged": 1}
    assert client.get(f"/api/entries/{early}").json()["fund"] == 1
    # the flag never changes budget maths: same summary as an unflagged spend
    plain = post(amount_cents=30000).json()["id"]
    s1 = client.get(f"/api/state?ym={ym}").json()["summary"]
    cat1 = lambda s: next(c for c in s["categories"] if c["id"] == 1)
    assert cat1(s1)["spent"] == cat1(before)["spent"] + 60000
    client.delete(f"/api/entries/{plain}", headers=H)
    # entering a balance: the earlier transfer is already in it
    import time; time.sleep(1.1)
    client.patch("/api/household/fund", headers=H, json={"fund_cents": 1000000})
    assert fund()["estimate"] == 1000000 and fund()["transfers"] == []
    time.sleep(1.1)
    to = post(amount_cents=100000, fund=True, description="to hysa").json()["id"]
    back = post(kind="add", amount_cents=25000, fund=True, description="from hysa").json()["id"]
    post(amount_cents=999, description="not a transfer")
    f = fund()
    assert f["estimate"] == 1000000 + 100000 - 25000 and [t["change"] for t in f["transfers"]] == [100000, -25000]
    assert f["logged"] == 3
    # editing / unflagging / deleting a transfer updates the estimate live
    client.patch(f"/api/entries/{to}", headers=H, json={"amount_cents": 120000})
    assert fund()["estimate"] == 1000000 + 120000 - 25000
    client.patch(f"/api/entries/{back}", headers=H, json={"fund": False})
    assert fund()["estimate"] == 1120000
    # switching the kind without saying clears the flag instead of flipping its meaning
    client.patch(f"/api/entries/{to}", headers=H, json={"kind": "add", "amount_cents": 120000})
    assert client.get(f"/api/entries/{to}").json()["fund"] == 0 and fund()["estimate"] == 1000000
    client.patch(f"/api/entries/{to}", headers=H, json={"kind": "spend", "amount_cents": 120000, "fund": True})
    client.delete(f"/api/entries/{back}", headers=H)
    assert fund()["estimate"] == 1120000
    # typing a new balance resets the starting point (nothing counted twice)
    time.sleep(1.1)
    client.patch("/api/household/fund", headers=H, json={"fund_cents": 1125000})
    assert fund()["estimate"] == 1125000 and fund()["transfers"] == []
    # bad values
    assert post(amount_cents=100, fund="yes").status_code == 422
    assert client.patch(f"/api/entries/{to}", headers=H, json={"fund": 1}).status_code == 422
    # Reports: to_fund is part of spent
    r = client.get(f"/api/reports?start={ym}&end={ym}").json()["rows"]
    row = next(x for x in r if x["category_id"] == 1)
    assert row["to_fund"] == 30000 + 120000 and row["spent"] >= row["to_fund"]
    # CSV export column
    csv_text = client.post("/api/export.csv", headers=H, json={"password": PW}).text
    assert csv_text.splitlines()[0].endswith(",emergency_fund") and "to hysa" in csv_text
    line = next(l for l in csv_text.splitlines() if "to hysa" in l)
    assert line.endswith(",to")


def test_batch_entries(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    rows = [{"ym": ym, "category_id": 1, "amount_cents": 4210, "description": "costco"},
            {"ym": ym, "category_id": 1, "amount_cents": 1899, "description": "grocer", "date": f"{ym}-02"},
            {"ym": ym, "category_id": 2, "amount_cents": -40000, "description": "gift"}]
    r = client.post("/api/entries/batch", headers=H, json={"rows": rows})
    assert len(r.json()["ids"]) == 3
    cats = {c["name"]: c for c in client.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    assert cats["Food/Drink"]["spent"] == 4210 + 1899
    # money added isn't negative spending: it shows as added, and still raises what's left
    assert cats["Misc"]["spent"] == 0 and cats["Misc"]["added"] == 40000
    assert cats["Misc"]["left"] == cats["Misc"]["budget"] + 40000
    txs = {t["description"]: t for t in client.get(f"/api/transactions?ym={ym}").json()}
    assert txs["gift"]["kind"] == "add" and txs["grocer"]["date"] == f"{ym}-02" and txs["costco"]["date"] is None
    # one bad row -> nothing saved, error names the row
    bad = client.post("/api/entries/batch", headers=H, json={"rows": [
        {"ym": ym, "category_id": 1, "amount_cents": 100, "description": "fine"},
        {"ym": ym, "category_id": 99, "amount_cents": 100, "description": "bad"}]})
    assert bad.status_code == 400 and bad.json()["detail"].startswith("Row 2")
    assert "fine" not in {t["description"] for t in client.get(f"/api/transactions?ym={ym}").json()}


def test_goal_progress_math():
    g = core.goal_progress
    # no date: how long at the current budget
    r = g(balance=50000, budget=25000, goal_cents=200000, goal_ym=None, ym="2026-11")
    assert (r["status"], r["need"], r["eta_ym"], r["pct"]) == ("open", 150000, "2027-05", 0.25)
    # dated: months after the viewed month count; per month rounds up to the cent
    r = g(balance=0, budget=10000, goal_cents=100000, goal_ym="2027-02", ym="2026-11")
    assert (r["months_left"], r["per_month"], r["status"]) == (3, 33334, "behind")
    assert g(balance=0, budget=40000, goal_cents=100000, goal_ym="2027-02", ym="2026-11")["status"] == "on_track"
    # goal month reached and still short; reached goal
    assert g(balance=10, budget=0, goal_cents=100, goal_ym="2026-11", ym="2026-11")["status"] == "due"
    r = g(balance=300, budget=0, goal_cents=100, goal_ym="2026-11", ym="2026-11")
    assert (r["status"], r["need"], r["pct"]) == ("done", 0, 1.0)
    # a negative bank never shows negative progress
    assert g(balance=-500, budget=0, goal_cents=1000, goal_ym=None, ym="2026-11")["pct"] == 0.0


def test_savings_goal_api(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    goal_ym = core.add_months(ym, 4)
    assert client.patch("/api/categories/2", headers=H, json={"goal_cents": 500000, "goal_ym": goal_ym}).status_code == 200
    st = client.get("/api/state").json()
    misc = next(c for c in st["summary"]["categories"] if c["id"] == 2)
    # Misc budgets 440.00 a month, so it holds 440.00 now and needs 4,560.00 over 4 more months
    assert misc["goal"]["need"] == 500000 - 44000 and misc["goal"]["months_left"] == 4
    assert misc["goal"]["per_month"] == 114000 and misc["goal"]["status"] == "behind"
    assert next(c for c in st["categories"] if c["id"] == 2)["goal_ym"] == goal_ym
    food = next(c for c in st["summary"]["categories"] if c["id"] == 1)
    assert food["goal"] is None
    # bad month and non-positive amounts are rejected
    assert client.patch("/api/categories/2", headers=H, json={"goal_ym": "2027-13"}).status_code == 400
    assert client.patch("/api/categories/2", headers=H, json={"goal_cents": 0}).status_code == 422
    # date only can be cleared; removing the amount removes the whole goal
    client.patch("/api/categories/2", headers=H, json={"goal_ym": None})
    assert next(c for c in client.get("/api/state").json()["categories"] if c["id"] == 2)["goal_ym"] is None
    client.patch("/api/categories/2", headers=H, json={"goal_cents": None})
    misc = next(c for c in client.get("/api/state").json()["summary"]["categories"] if c["id"] == 2)
    assert misc["goal"] is None


def test_goal_columns_added_to_older_databases(tmp_path):
    conn = core.connect(tmp_path / "old.db")
    old = core.SCHEMA.read_text(encoding="utf-8").replace(
        "    is_investment        INTEGER NOT NULL DEFAULT 0,  -- reports count it as invested, not spent\n"
        "    goal_cents           INTEGER,           -- savings goal: target bank balance (NULL = no goal)\n"
        "    goal_ym              TEXT,              -- optional target month 'YYYY-MM' for the goal\n"
        "    track                TEXT NOT NULL DEFAULT 'spending'  -- how the dashboard judges it:\n"
        "                         CHECK (track IN ('spending', 'bill', 'saving', 'payback'))  -- pace / paid or not / saving / someone else's money\n",
        "    is_investment        INTEGER NOT NULL DEFAULT 0\n")
    assert "goal_cents" not in old and "DEFAULT 'spending'" not in old
    conn.executescript(old)
    conn.executemany("INSERT INTO categories(name, is_investment) VALUES (?,?)",
                     [("Groceries", 0), ("Roth IRA", 1), ("Internet", 0)])
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('ISP', 6000, 'monthly', 3)")
    core.init_db(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(categories)")}
    assert {"goal_cents", "goal_ym", "track"} <= cols
    # starting guess: investments and categories with bills are bills, the rest spending
    assert dict(conn.execute("SELECT name, track FROM categories").fetchall()) == {
        "Groceries": "spending", "Roth IRA": "bill", "Internet": "bill"}
    conn.close()


# ---------------------------------------------------------------- two-step login

from app import totp  # noqa: E402

PW = "correct horse battery"


def _turn_on_2fa(c):
    assert c.post("/api/account/2fa/start", headers=H, json={"password": "wrong"}).status_code == 400
    r = c.post("/api/account/2fa/start", headers=H, json={"password": PW}).json()
    assert r["qr"].startswith("data:image/svg+xml") and r["uri"].startswith("otpauth://totp/Banktab%3Asam?")
    secret = r["secret"]
    assert c.post("/api/account/2fa/enable", headers=H, json={"code": "000000"}).status_code == 400
    step = totp.current_step()
    codes = c.post("/api/account/2fa/enable", headers=H, json={"code": totp.code_at(secret, step)}).json()["recovery_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    return secret, step, codes


def test_two_step_login(client):
    login(client)
    other = TestClient(main.app)
    login(other)  # a second device, signed in before 2FA was turned on
    secret, step, codes = _turn_on_2fa(client)
    assert client.get("/api/state").json()["user"]["twofa"] is True
    assert other.get("/api/state").status_code == 401           # other devices were signed out
    assert client.get("/api/account/2fa").json()["recovery_left"] == 10

    # password alone no longer logs in
    fresh = TestClient(main.app)
    r = fresh.post("/api/login", headers=H, json={"username": "sam", "password": PW}).json()
    assert r["twofa"] is True and "ticket" in r
    assert fresh.get("/api/state").status_code == 401
    # the code used to turn it on can't be replayed
    bad = fresh.post("/api/login/2fa", headers=H, json={"ticket": r["ticket"], "code": totp.code_at(secret, step)})
    assert bad.status_code == 401
    ok = fresh.post("/api/login/2fa", headers=H, json={"ticket": r["ticket"], "code": totp.code_at(secret, step + 1)})
    assert ok.status_code == 200 and fresh.get("/api/state").status_code == 200
    # a ticket works once
    assert fresh.post("/api/login/2fa", headers=H, json={"ticket": r["ticket"], "code": "123456"}).status_code == 401

    # recovery codes: any formatting, one use each
    c2 = TestClient(main.app)
    t = c2.post("/api/login", headers=H, json={"username": "sam", "password": PW}).json()["ticket"]
    r = c2.post("/api/login/2fa", headers=H, json={"ticket": t, "code": " " + codes[0].upper().replace("-", " ") + " "})
    assert r.status_code == 200 and r.json()["recovery_left"] == 9
    c3 = TestClient(main.app)
    t = c3.post("/api/login", headers=H, json={"username": "sam", "password": PW}).json()["ticket"]
    assert c3.post("/api/login/2fa", headers=H, json={"ticket": t, "code": codes[0]}).status_code == 401


def test_two_step_wrong_codes_end_the_attempt(client):
    login(client)
    _turn_on_2fa(client)
    c = TestClient(main.app)
    t = c.post("/api/login", headers=H, json={"username": "sam", "password": PW}).json()["ticket"]
    for i in range(4):
        r = c.post("/api/login/2fa", headers=H, json={"ticket": t, "code": "000000"})
        assert r.status_code == 401 and "isn't right" in r.json()["detail"]
    r = c.post("/api/login/2fa", headers=H, json={"ticket": t, "code": "000000"})
    assert "Log in again" in r.json()["detail"]
    assert c.post("/api/login/2fa", headers=H, json={"ticket": t, "code": "000000"}).json()["detail"].startswith("That took too long")


def test_reset_link_does_not_skip_two_step(client, tmp_path):
    login(client)
    _turn_on_2fa(client)
    conn = accounts.open_accounts(tmp_path)
    uid = conn.execute("SELECT id FROM users WHERE username='sam'").fetchone()[0]
    token = accounts.make_token(conn, "reset", user_id=uid)
    conn.close()
    c = TestClient(main.app)
    r = c.post("/api/reset", headers=H, json={"token": token, "password": "a brand new passphrase"})
    assert r.json() == {"ok": True, "login": True}
    assert c.get("/api/state").status_code == 401
    assert c.post("/api/login", headers=H, json={"username": "sam", "password": "a brand new passphrase"}).json()["twofa"] is True


def test_turn_off_and_new_codes_need_password_and_code(client):
    login(client)
    secret, step, codes = _turn_on_2fa(client)
    assert client.post("/api/account/2fa/disable", headers=H, json={"password": PW, "code": "000000"}).status_code == 400
    assert client.post("/api/account/2fa/disable", headers=H, json={"password": "nope", "code": codes[1]}).status_code == 400
    new = client.post("/api/account/2fa/recovery-codes", headers=H, json={"password": PW, "code": codes[1]}).json()["recovery_codes"]
    assert len(new) == 10 and codes[2] not in new
    assert client.post("/api/account/2fa/disable", headers=H, json={"password": PW, "code": codes[2]}).status_code == 400  # old set is gone
    assert client.post("/api/account/2fa/disable", headers=H, json={"password": PW, "code": new[0]}).status_code == 200
    assert client.get("/api/state").json()["user"]["twofa"] is False
    assert client.post("/api/login", headers=H, json={"username": "sam", "password": PW}).json() == {"ok": True}


def test_totp_rfc6238_vectors():
    import base64
    s = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    for t, want in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")):
        assert totp.code_at(s, t // 30) == want
        assert totp.verify(s, want, now=t) == t // 30
        assert totp.verify(s, want, now=t, last_step=t // 30) is None


# ---------------------------------------------------------------- recurring bills (tap to log)

def test_parse_renews_and_due_rules():
    assert core.parse_renews("Dec") == (12, None)
    assert core.parse_renews("aug 31st") == (8, 31)
    assert core.parse_renews("sept") == (9, None)
    assert core.parse_renews("April") == (4, None)
    assert core.parse_renews("the 15th") == (None, 15)
    assert core.parse_renews("") == (None, None)
    b = lambda f, m=None, d=None: {"frequency": f, "due_month": m, "due_day": d}
    assert core.bill_due_in(b("monthly"), "2026-11") is True
    assert core.bill_due_in(b("yearly"), "2026-11") is None                      # month unknown
    assert core.bill_due_in(b("yearly", 11), "2026-11") and not core.bill_due_in(b("yearly", 12), "2026-11")
    assert [m for m in range(1, 13) if core.bill_due_in(b("quarterly", 2), f"2026-{m:02d}")] == [2, 5, 8, 11]
    assert core.bill_due_date(b("monthly", None, 31), "2027-02") == "2027-02-28"
    assert core.bill_due_date(b("monthly"), "2026-11") == "2026-11-01"


def test_log_skip_and_due_list(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    m = int(ym[5:])
    add = lambda **b: client.post("/api/bills", headers=H, json={"renews": "", "notes": "", "active": True, **b}).json()["id"]
    phone = add(name="Phone", amount_cents=6000, frequency="monthly", category_id=1, due_day=15)
    yearly = add(name="Domain", amount_cents=1200, frequency="yearly", category_id=2, due_month=m)
    other = add(name="Insurance", amount_cents=50000, frequency="yearly", category_id=2, due_month=m % 12 + 1)
    unknown = add(name="Mystery", amount_cents=900, frequency="quarterly", category_id=2)
    nocat = add(name="Gym", amount_cents=3000, frequency="monthly", due_day=3)

    d = client.get(f"/api/bills/due?ym={ym}").json()
    assert [x["name"] for x in d["due"]] == ["Gym", "Phone", "Domain"]          # by due day, unset last
    assert d["needs_month"] == [{"id": unknown, "name": "Mystery", "frequency": "quarterly"}]
    assert all(x["logged"] is None and not x["skipped"] for x in d["due"])
    assert next(x for x in d["due"] if x["name"] == "Phone")["due_date"] == f"{ym}-15"

    # log with an edited amount; it becomes a normal spend entry linked to the bill
    r = client.post(f"/api/bills/{phone}/log", headers=H, json={"ym": ym, "amount_cents": 6150})
    assert r.status_code == 200
    tx = client.get(f"/api/entries/{r.json()['id']}").json()
    assert (tx["description"], tx["amount_cents"], tx["category_id"], tx["date"]) == ("Phone", 6150, 1, f"{ym}-15")
    assert client.post(f"/api/bills/{phone}/log", headers=H, json={"ym": ym, "amount_cents": 6000}).status_code == 400
    # a bill without a category needs one picked
    assert client.post(f"/api/bills/{nocat}/log", headers=H, json={"ym": ym, "amount_cents": 3000}).status_code == 400
    assert client.post(f"/api/bills/{nocat}/log", headers=H, json={"ym": ym, "amount_cents": 3000, "category_id": 2}).status_code == 200
    # skip and un-skip
    client.post(f"/api/bills/{yearly}/skip", headers=H, json={"ym": ym})
    d = {x["name"]: x for x in client.get(f"/api/bills/due?ym={ym}").json()["due"]}
    assert d["Phone"]["logged"]["logged_cents"] == 6150 and d["Domain"]["skipped"] is True
    client.post(f"/api/bills/{yearly}/skip", headers=H, json={"ym": ym, "skip": False})
    assert {x["name"]: x for x in client.get(f"/api/bills/due?ym={ym}").json()["due"]}["Domain"]["skipped"] is False
    # deleting the entry makes the bill due again; deleting the bill keeps the entry
    client.delete(f"/api/entries/{r.json()['id']}", headers=H)
    assert {x["name"]: x for x in client.get(f"/api/bills/due?ym={ym}").json()["due"]}["Phone"]["logged"] is None
    gym_tx = {x["name"]: x for x in client.get(f"/api/bills/due?ym={ym}").json()["due"]}["Gym"]["logged"]["tx_id"]
    client.delete(f"/api/bills/{nocat}", headers=H)
    assert client.get(f"/api/entries/{gym_tx}").json()["bill_id"] is None
    assert other not in [x["id"] for x in client.get(f"/api/bills/due?ym={ym}").json()["due"]]


def test_bill_columns_added_to_older_databases(tmp_path):
    conn = core.connect(tmp_path / "old.db")
    s = core.SCHEMA.read_text(encoding="utf-8")
    s = s.replace("    bill_id      INTEGER REFERENCES bills(id) ON DELETE SET NULL,  -- logged from the bills' due list\n", "")
    s = s.replace("    active       INTEGER NOT NULL DEFAULT 1,\n    due_day      INTEGER CHECK (due_day BETWEEN 1 AND 31),    -- day of the month it's paid (optional)\n"
                  "    due_month    INTEGER CHECK (due_month BETWEEN 1 AND 12)   -- quarterly/yearly: a month it's due in\n",
                  "    active       INTEGER NOT NULL DEFAULT 1\n")
    assert "due_day      INTEGER" not in s and "bill_id      INTEGER" not in s
    conn.executescript(s)
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, renews) VALUES ('Domain', 1200, 'yearly', 'aug 31st')")
    core.init_db(conn)
    assert {"bill_id"} <= {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    assert tuple(conn.execute("SELECT due_month, due_day FROM bills").fetchone()) == (8, 31)
    conn.close()


# ---------------------------------------------------------------- display keys (kitchen dashboard)
def _display_key(hid=1, name="Kitchen"):
    key = "bt_disp_testkey"
    main._acct.execute("INSERT INTO display_keys(token_hash, household_id, name) VALUES (?,?,?)",
                       (main.sha(key), hid, name))
    return key


def test_display_summary_needs_a_valid_key(client):
    client.get("/api/health")                                   # opens the accounts db
    assert client.get("/api/display/summary").status_code == 401
    assert client.get("/api/display/summary", headers={"Authorization": "Bearer nope"}).status_code == 401
    # a login session is not enough: this endpoint only takes display keys
    login(client)
    assert client.get("/api/display/summary").status_code == 401


def test_display_summary_shows_totals_only(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 125050,
                                                 "description": "secret store name"})
    key = _display_key()
    client.cookies.clear()
    r = client.get("/api/display/summary", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"ym", "month", "budgeted", "spent", "left", "percent_spent", "days_left", "over_budget"}
    assert d["ym"] == ym and d["spent"] == 1250.50
    assert d["left"] == round(d["budgeted"] - d["spent"], 2)
    assert "Food/Drink" in d["over_budget"]                     # 1,250.50 spent of 1,200 budgeted
    assert "secret store name" not in r.text                    # no transaction details leak
    assert 1 <= d["days_left"] <= 31
    row = main._acct.execute("SELECT last_used_at FROM display_keys").fetchone()
    assert row["last_used_at"] is not None


def test_display_key_bad_tries_are_rate_limited(client):
    client.get("/api/health")
    for _ in range(30):
        client.get("/api/display/summary", headers={"Authorization": "Bearer wrong"})
    assert client.get("/api/display/summary", headers={"Authorization": "Bearer wrong"}).status_code == 429


def test_misuse_gets_clear_errors_not_crashes(client):
    """Things a person could send even though the screens don't: each gets a plain 4xx, never a 500,
    and nothing is half-saved."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    count = lambda: len(client.get(f"/api/transactions?ym={ym}").json())
    n = count()
    base = {"ym": ym, "category_id": 1, "amount_cents": 1234, "kind": "spend"}
    # amounts must be real whole cents: not text, not true/false, not fractions
    for v in ("12", True, 12.5, 0, -1, 10**10):
        assert client.post("/api/entries", headers=H, json={**base, "amount_cents": v}).status_code == 422, v
    # a tracker that doesn't exist
    r = client.post("/api/entries", headers=H, json={**base, "tag_ids": [99999]})
    assert r.status_code == 400 and "tracker" in r.json()["detail"]
    assert count() == n
    # category names: blank, duplicate (any case), rename onto another
    assert client.post("/api/categories", headers=H, json={"name": "   ", "grp": "Needs"}).status_code == 400
    r = client.post("/api/categories", headers=H, json={"name": "food/DRINK", "grp": "Needs"})
    assert r.status_code == 400 and "already a category" in r.json()["detail"]
    assert client.patch("/api/categories/2", headers=H, json={"name": "Food/Drink"}).status_code == 400
    assert client.patch("/api/categories/2", headers=H, json={"name": "  "}).status_code == 400
    assert client.patch("/api/categories/2", headers=H, json={"name": "misc"}).status_code == 200   # its own name, new case
    assert client.patch("/api/categories/99999", headers=H, json={"name": "x"}).status_code == 404
    # trackers: blank and duplicate names, unknown id
    assert client.post("/api/tags", headers=H, json={"name": "Trip"}).status_code == 200
    assert client.post("/api/tags", headers=H, json={"name": "trip"}).status_code == 400
    assert client.post("/api/tags", headers=H, json={"name": " "}).status_code == 400
    assert client.put("/api/tags/99999", headers=H, json={"name": "x"}).status_code == 404


def test_import_duplicate_check_matches_each_logged_entry_once(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    day = f"{ym}-10"
    # one $5.00 coffee already logged; the bank file has two that day
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 500, "description": "coffee", "date": day})
    rows = [{"date": day, "description": "COFFEE SHOP", "amount_cents": 500},
            {"date": day, "description": "COFFEE SHOP", "amount_cents": 500},
            {"date": day, "description": "REFUND", "amount_cents": -500},        # money in: not the same thing
            {"date": "not-a-date", "description": "junk", "amount_cents": 500}]
    out = client.post("/api/import/check", headers=H, json={"rows": rows}).json()
    assert [bool(o["duplicate_of"]) for o in out] == [True, False, False, False]
    # committing is all or nothing: one bad row (unknown category) saves none
    n = len(client.get(f"/api/transactions?ym={ym}").json())
    bad = [{"date": day, "description": "a", "amount_cents": 700, "category_id": 1, "ym": ym},
           {"date": day, "description": "b", "amount_cents": 800, "category_id": 99999, "ym": ym}]
    assert client.post("/api/import/commit", headers=H, json={"rows": bad}).status_code == 400
    assert len(client.get(f"/api/transactions?ym={ym}").json()) == n
    good = [{"date": day, "description": "a", "amount_cents": 700, "category_id": 1, "ym": ym},
            {"date": day, "description": "refund", "amount_cents": -300, "category_id": 1, "ym": ym}]
    assert client.post("/api/import/commit", headers=H, json={"rows": good}).json() == {"added": 2}
    kinds = {t["description"]: (t["kind"], t["amount_cents"]) for t in client.get(f"/api/transactions?ym={ym}").json()}
    assert kinds["a"] == ("spend", 700) and kinds["refund"] == ("add", -300)


def test_statement_check_month_edge_and_split_charges(client):
    """A real statement: bought on the 31st but logged (month only, like the old sheet) with the next
    month; and an Amazon order logged once for $107.47 but charged as $42.17 + $65.30."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    first = dt.date.fromisoformat(f"{ym}-01")
    eve = (first - dt.timedelta(days=1)).isoformat()            # last day of the month before
    mk = lambda cents, desc, date=None: client.post("/api/entries", headers=H, json={
        "ym": ym, "category_id": 1, "amount_cents": cents, "description": desc, **({"date": date} if date else {})}).json()["id"]
    costco = mk(7567, "costco")                                 # no date: counts by month only
    amazon = mk(10747, "amazon", f"{ym}-07")
    check = lambda rows: client.post("/api/import/check", headers=H, json={"rows": rows}).json()
    out = check([{"date": eve, "description": "COSTCO WHSE #1030", "amount_cents": 7567},
                 {"date": f"{ym}-07", "description": "AMAZON MKTPL*2Q8Z89PS3", "amount_cents": 4217},
                 {"date": f"{ym}-06", "description": "AMAZON MKTPL*OQ3AO71A3", "amount_cents": 6530},
                 {"date": f"{ym}-06", "description": "CIRCLEK #27", "amount_cents": 1111}])
    assert out[0]["duplicate_of"]["id"] == costco
    assert out[1]["duplicate_of"]["id"] == amazon == out[2]["duplicate_of"]["id"]
    assert out[1]["duplicate_of"]["split_total"] == 10747 and out[1]["duplicate_of"]["split_count"] == 2
    assert out[3]["duplicate_of"] is None
    # ...as people wouldn't expect: no match across different stores, more than a week apart,
    # or a sum that's a cent off; and two weeks before the month isn't "near the edge"
    far = (first - dt.timedelta(days=14)).isoformat()
    assert all(o["duplicate_of"] is None for o in check([
        {"date": f"{ym}-06", "description": "AMAZON MKTPL*1", "amount_cents": 4217},
        {"date": f"{ym}-06", "description": "TARGET 123", "amount_cents": 6530}]))
    assert all(o["duplicate_of"] is None for o in check([
        {"date": f"{ym}-01", "description": "AMZN Mktp US", "amount_cents": 4217},
        {"date": f"{ym}-12", "description": "Amazon.com", "amount_cents": 6530}]))
    assert all(o["duplicate_of"] is None for o in check([
        {"date": f"{ym}-06", "description": "AMAZON MKTPL*1", "amount_cents": 4217},
        {"date": f"{ym}-06", "description": "AMAZON MKTPL*2", "amount_cents": 6531}]))
    assert check([{"date": far, "description": "COSTCO", "amount_cents": 7567}])[0]["duplicate_of"] is None
    # AMZN and AMAZON are the same store; one entry is used up by one split
    out = check([{"date": f"{ym}-06", "description": "AMZN Mktp US*1", "amount_cents": 4217},
                 {"date": f"{ym}-07", "description": "AMAZON.COM*2", "amount_cents": 6530},
                 {"date": f"{ym}-07", "description": "AMAZON.COM*3", "amount_cents": 4217},
                 {"date": f"{ym}-07", "description": "AMAZON.COM*4", "amount_cents": 6530}])
    assert sum(1 for o in out if o["duplicate_of"]) == 2


def test_statement_check_points_out_amount_typos(client):
    """Logged $22.06 for a $22.60 charge: the row isn't 'already logged', but it points at the likely typo."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    mk = lambda cents, desc, day=10: client.post("/api/entries", headers=H, json={
        "ym": ym, "category_id": 1, "amount_cents": cents, "description": desc, "date": f"{ym}-{day:02d}"}).json()["id"]
    swapped = mk(2206, "groceries")          # digits swapped, any description
    costco = mk(4590, "costco run", 12)      # same store, 40 cents off
    mk(5000, "target", 12)                   # $0.90 off but a different store: not a typo hint
    exact = mk(1234, "cafe")
    out = client.post("/api/import/check", headers=H, json={"rows": [
        {"date": f"{ym}-10", "description": "COSTCO WHSE #1030", "amount_cents": 2260},
        {"date": f"{ym}-12", "description": "COSTCO WHSE #1030", "amount_cents": 4550},
        {"date": f"{ym}-12", "description": "WALMART", "amount_cents": 4910},
        {"date": f"{ym}-12", "description": "COSTCO WHSE", "amount_cents": 9999},
        {"date": f"{ym}-10", "description": "CAFE", "amount_cents": 1234}]}).json()
    assert out[0]["near"]["id"] == swapped and out[0]["duplicate_of"] is None
    assert out[1]["near"]["id"] == costco
    assert "near" not in out[2] and "near" not in out[3]
    assert out[4]["duplicate_of"]["id"] == exact and "near" not in out[4]


def test_statement_check_explains_a_second_identical_charge(client):
    """Two $22.60 Costco charges on the card, one line in the sheet (month only): the leftover row says
    the one entry is already linked to the other charge."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    one = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 2260, "description": "costco"}).json()["id"]
    out = client.post("/api/import/check", headers=H, json={"rows": [
        {"date": f"{ym}-28", "description": "COSTCO WHSE #1030", "amount_cents": 2260},
        {"date": f"{ym}-10", "description": "COSTCO WHSE #1030", "amount_cents": 2260},
        {"date": f"{ym}-10", "description": "CAFE", "amount_cents": 777}]}).json()
    assert out[0]["duplicate_of"]["id"] == one
    assert out[1]["duplicate_of"] is None and out[1]["twin"]["id"] == one
    assert out[1]["twin"]["linked_date"] == f"{ym}-28" and out[1]["twin"]["count"] == 1
    assert "twin" not in out[2]


def test_suggestions_give_latest_and_usual_category(client):
    """'amazon' mostly in Misc (2), once lately in Food (1): the Add form fills the latest, a statement the usual."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    for cat in (2, 2, 2, 1):
        client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cat, "amount_cents": 100, "description": "amazon"})
    s = next(x for x in client.get("/api/suggestions").json() if x["description"] == "amazon")
    assert s["category_id"] == 1 and s["usual_category_id"] == 2 and s["n"] == 4
    assert s["usual_category_n"] == 3          # "4 entries · 3 in Misc"


def test_suggestions_give_usual_and_fixed_amount(client):
    """The suggestion list shows what you usually spend (the middle amount) and, for a bill that's the same every
    time (3+ times, one amount), offers that amount. Money added counts by its size, not its sign."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    add = lambda d, c, kind="spend": client.post("/api/entries", headers=H, json={
        "kind": kind, "ym": ym, "category_id": 1, "amount_cents": c, "description": d})
    for c in (4000, 1000, 9000, 3000):           # median of 1000/3000/4000/9000 = 3500
        add("corner market", c)
    for _ in range(3):
        add("phone bill", 18970)
    add("pizza", 2500); add("pizza", 2500)       # same amount but only twice: not "fixed"
    add("refund", 1200, "add")
    sug = {x["description"]: x for x in client.get("/api/suggestions").json()}
    assert sug["corner market"]["usual_amount_cents"] == 3500 and sug["corner market"]["fixed_amount_cents"] is None
    assert sug["phone bill"]["usual_amount_cents"] == 18970 and sug["phone bill"]["fixed_amount_cents"] == 18970
    assert sug["pizza"]["fixed_amount_cents"] is None and sug["pizza"]["usual_amount_cents"] == 2500
    assert sug["refund"]["usual_amount_cents"] == 1200


def test_statement_check_many_split_orders(client):
    """A long statement (he reconciles about once a year): every split order links, not just the first few, quickly."""
    import random, time
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    rnd = random.Random(7)
    rows = []
    for k in range(20):
        a, b = rnd.randint(500, 9000), rnd.randint(500, 9000)
        day = 1 + k
        client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": a + b,
                                                      "description": f"amazon {k}", "date": f"{ym}-{day:02d}"})
        rows += [{"date": f"{ym}-{day:02d}", "description": f"AMAZON MKTPL*{k}A", "amount_cents": a},
                 {"date": f"{ym}-{min(day + 1, 28):02d}", "description": f"AMZN Mktp US*{k}B", "amount_cents": b}]
    rows += [{"date": f"{ym}-{d:02d}", "description": "AMAZON MKTPL*NEW", "amount_cents": 100 + d} for d in range(1, 28)]
    t = time.perf_counter()
    out = client.post("/api/import/check", headers=H, json={"rows": rows}).json()
    took = time.perf_counter() - t
    assert sum(1 for o in out[:40] if o["duplicate_of"]) == 40
    assert all(o["duplicate_of"] is None for o in out[40:])
    assert took < 3, took


def test_bills_and_income_misuse(client):
    login(client)
    bill = {"name": "Phone", "amount_cents": 4500, "frequency": "monthly", "category_id": 1}
    r = client.post("/api/bills", headers=H, json={**bill, "category_id": 99999})
    assert r.status_code == 400 and "category" in r.json()["detail"]
    for method, path, body in (("PUT", "/api/bills/99999", bill), ("DELETE", "/api/bills/99999", None),
                               ("PUT", "/api/income/99999", {"name": "x", "amount_cents": 100, "active": True}),
                               ("DELETE", "/api/income/99999", None)):
        assert client.request(method, path, headers=H, json=body).status_code == 404, path


def test_statement_check_lists_logged_entries_not_on_the_statement(client):
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    mk = lambda day, cents, desc: client.post("/api/entries", headers=H, json={
        "ym": ym, "category_id": 1, "amount_cents": cents, "description": desc, "date": f"{ym}-{day:02d}"}).json()["id"]
    on_card = mk(5, 4210, "costco")
    typo = mk(6, 1999, "typo: should be 19.90")
    outside = mk(25, 500, "after the statement")
    rows = [{"date": f"{ym}-05", "description": "COSTCO WHSE", "amount_cents": 4210},
            {"date": f"{ym}-06", "description": "CAFE", "amount_cents": 1990}]
    checks = client.post("/api/import/check", headers=H, json={"rows": rows}).json()
    matched = [c["duplicate_of"]["id"] for c in checks if c["duplicate_of"]]
    assert matched == [on_card]
    out = client.post("/api/import/unmatched", headers=H, json={"start": f"{ym}-01", "end": f"{ym}-20", "matched_ids": matched}).json()
    ids = [r["id"] for r in out]
    assert typo in ids and on_card not in ids and outside not in ids
    assert client.post("/api/import/unmatched", headers=H, json={"start": "2026-13-01", "end": f"{ym}-20"}).status_code == 400
    assert client.post("/api/import/unmatched", headers=H, json={"start": f"{ym}-20", "end": f"{ym}-01"}).status_code == 400


def test_import_adds_as_many_rows_as_it_checks(client):
    """A big statement that passed review can be added in one go (the check and the add share a limit)."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    rows = [{"date": f"{ym}-02", "description": f"item {i}", "amount_cents": 100 + i, "category_id": 1, "ym": ym} for i in range(2500)]
    r = client.post("/api/import/commit", headers=H, json={"rows": rows})
    assert r.status_code == 200 and r.json()["added"] == 2500
    assert client.post("/api/import/commit", headers=H, json={"rows": rows * 3}).status_code == 422


def test_tracking_record_needs_a_tracker(client):
    """A tracking-only record counts toward its trackers; with none it would count toward nothing."""
    login(client)
    assert client.post("/api/records", headers=H, json={"amount_cents": 500, "description": "orphan"}).status_code == 400
    tag = client.post("/api/tags", headers=H, json={"name": "Trip"}).json()["id"]
    rid = client.post("/api/records", headers=H, json={"amount_cents": 500, "tag_ids": [tag, tag]}).json()["id"]
    assert client.patch(f"/api/entries/{rid}", headers=H, json={"tag_ids": []}).status_code == 400
    assert client.patch(f"/api/entries/{rid}", headers=H, json={"amount_cents": 700}).status_code == 200
    r = client.post("/api/tags", headers=H, json={"name": "  trip "})
    assert r.status_code == 400 and "called Trip" in r.json()["detail"]


def test_search_totals_count_every_match_and_trackers_list_everything(client):
    """The list stops at 2,000 entries; the totals and a tracker's list don't."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    rows = [{"date": f"{ym}-03", "description": f"zzshop {i}", "amount_cents": 100 + i, "category_id": 1, "ym": ym} for i in range(2005)]
    assert client.post("/api/import/commit", headers=H, json={"rows": rows}).status_code == 200
    assert len(client.get("/api/transactions?q=zzshop").json()) == 2000
    tot = client.get("/api/transactions/totals?q=zzshop").json()
    assert tot == {"count": 2005, "spent_cents": sum(r["amount_cents"] for r in rows)}
    tag = client.post("/api/tags", headers=H, json={"name": "Big"}).json()["id"]
    first = client.get("/api/transactions?q=zzshop").json()
    oldest = min(t["id"] for t in first)
    # The list stops at the 2,000 newest, so the 5 oldest rows are only reachable by id.
    ids = [t["id"] for t in first] + [oldest - k for k in range(1, 6)]
    # One PATCH proves the tag API accepts this tracker; the remaining rows are tagged in one
    # transaction on the household connection, because 2,005 HTTP round trips took about 40 s.
    assert client.patch(f"/api/entries/{ids[0]}", headers=H, json={"tag_ids": [tag]}).status_code == 200
    conn = next(iter(main._households.values()))
    conn.executemany("INSERT OR IGNORE INTO transaction_tags(transaction_id, tag_id) VALUES (?,?)",
                     [(i, tag) for i in ids])
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM transaction_tags WHERE tag_id=?", (tag,)).fetchone()[0] == 2005
    listed = client.get(f"/api/transactions?tag_id={tag}").json()
    assert len(listed) == 2005 and sum(t["amount_cents"] for t in listed) == tot["spent_cents"]
    assert client.get("/api/transactions/totals").status_code == 400


def test_no_new_money_into_a_retired_category(client):
    """Retired categories are hidden, so money filed there would be counted but out of sight.
    Moving money out of one, and editing what's already in it, still work."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    cid = client.post("/api/categories", headers=H, json={"name": "Old hobby", "default_budget_cents": 5000}).json()["id"]
    kept = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cid, "amount_cents": 300}).json()["id"]
    other = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 400}).json()["id"]
    assert client.patch(f"/api/categories/{cid}", headers=H, json={"archived": True}).status_code == 200
    refused = [
        client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cid, "amount_cents": 500}),
        client.post("/api/moves", headers=H, json={"ym": ym, "from_id": 1, "to_id": cid, "amount_cents": 500}),
        client.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": cid, "sources": [{"from_id": 1, "amount_cents": 500}]}),
        client.patch(f"/api/entries/{other}", headers=H, json={"category_id": cid}),
        client.post("/api/entries/batch", headers=H, json={"rows": [{"ym": ym, "category_id": cid, "amount_cents": 500}]}),
        client.post("/api/import/commit", headers=H, json={"rows": [{"date": f"{ym}-02", "amount_cents": 500, "category_id": cid, "ym": ym}]}),
    ]
    for r in refused:
        assert r.status_code == 400 and "Old hobby is retired" in r.json()["detail"], r.text
    assert client.post("/api/moves", headers=H, json={"ym": ym, "from_id": cid, "to_id": 1, "amount_cents": 100}).status_code == 200
    assert client.patch(f"/api/entries/{kept}", headers=H, json={"amount_cents": 350}).status_code == 200


def test_a_retried_save_is_not_added_twice(client):
    """Save pressed again after a dropped connection: same Idempotency-Key -> the first result, no duplicate."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    count = lambda: len(client.get(f"/api/transactions?q=retry-me").json())
    body = {"ym": ym, "category_id": 1, "amount_cents": 815, "description": "retry-me"}
    k = {**H, "Idempotency-Key": "form-1:abc"}
    first = client.post("/api/entries", headers=k, json=body).json()
    again = client.post("/api/entries", headers=k, json=body).json()
    assert first == again and count() == 1
    assert client.post("/api/entries", headers={**H, "Idempotency-Key": "form-2:abc"}, json=body).status_code == 200
    assert count() == 2                                   # a new form is a new entry
    assert client.post("/api/entries", headers=H, json=body).status_code == 200 and count() == 3   # no key: as before
    # a refused save doesn't use up its key
    bad = {**body, "category_id": 99999}
    assert client.post("/api/entries", headers={**H, "Idempotency-Key": "form-3:x"}, json=bad).status_code in (400, 404)
    assert client.post("/api/entries", headers={**H, "Idempotency-Key": "form-3:x"}, json=body).status_code == 200 and count() == 4
    # the grid, the statement import and moves are covered too
    rows = {"rows": [{"ym": ym, "category_id": 1, "amount_cents": 100, "description": "retry-me"}]}
    kb = {**H, "Idempotency-Key": "grid-1:a"}
    assert client.post("/api/entries/batch", headers=kb, json=rows).json() == client.post("/api/entries/batch", headers=kb, json=rows).json()
    imp = {"rows": [{"date": f"{ym}-02", "description": "retry-me", "amount_cents": 100, "category_id": 1, "ym": ym}]}
    ki = {**H, "Idempotency-Key": "imp-1:a"}
    client.post("/api/import/commit", headers=ki, json=imp); client.post("/api/import/commit", headers=ki, json=imp)
    assert count() == 6
    mv = {"ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 100}
    km = {**H, "Idempotency-Key": "move-1:a"}
    assert client.post("/api/moves", headers=km, json=mv).json() == client.post("/api/moves", headers=km, json=mv).json()


def test_paid_back_track_owed_is_not_over(client):
    """Someone else's money passing through: below $0 means they owe you, not an overspend."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    cid = client.post("/api/categories", headers=H, json={"name": "Partner card", "default_budget_cents": 0}).json()["id"]
    assert client.patch(f"/api/categories/{cid}", headers=H, json={"track": "payback"}).status_code == 200
    status = lambda: next(c for c in client.get("/api/state").json()["summary"]["categories"] if c["id"] == cid)
    assert status()["status"] == "settled"
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cid, "amount_cents": 80279, "description": "printer"})
    c = status(); assert c["status"] == "owed" and c["balance"] == -80279     # numbers unchanged, just judged differently
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": cid, "amount_cents": 90000, "kind": "add", "description": "paid back"})
    c = status(); assert c["status"] == "holding" and c["balance"] == 9721
    assert client.patch(f"/api/categories/{cid}", headers=H, json={"track": "nope"}).status_code == 422


def test_reimbursed_on_a_closed_month(client):
    """Trackers: an HSA pays back after the month closed. Ticking reimbursed works there; nothing else does."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    tag = client.post("/api/tags", headers=H, json={"name": "HSA", "kind": "tax"}).json()["id"]
    tid = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 4200,
                                                       "description": "Pharmacy", "tag_ids": [tag]}).json()["id"]
    assert client.post(f"/api/months/{ym}/close", headers=H).status_code == 200
    before = client.get(f"/api/state?ym={ym}").json()["summary"]
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"reimbursed": True}).status_code == 200
    assert client.get(f"/api/entries/{tid}").json()["reimbursed"]
    t = next(x for x in client.get("/api/tags").json() if x["id"] == tag)
    assert t["years"][0]["reimbursed"] == 4200
    assert client.get(f"/api/state?ym={ym}").json()["summary"] == before          # the budget is untouched
    for change in ({"amount_cents": 1}, {"reimbursed": False, "amount_cents": 1}, {"reimbursed": False, "description": "x"},
                   {"tag_ids": [], "notes": "x"}, {"notes": "x"}, {"category_id": 2}, {"date": "2020-01-01"}):
        r = client.patch(f"/api/entries/{tid}", headers=H, json=change)
        assert r.status_code == 400 and "closed" in r.json()["detail"], change
    e = client.get(f"/api/entries/{tid}").json()
    assert (e["amount_cents"], e["reimbursed"], e["description"], e["tag_ids"]) == (4200, True, "Pharmacy", [tag])
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"reimbursed": False}).status_code == 200


def test_trackers_on_a_closed_month(client):
    """At tax time an old repair turns out to belong on a tracker: trackers can change on a closed month's
    entry (alone or with reimbursed), and the budget doesn't move."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    a = client.post("/api/tags", headers=H, json={"name": "House repairs", "kind": "tax"}).json()["id"]
    b = client.post("/api/tags", headers=H, json={"name": "Trip"}).json()["id"]
    tid = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 9900, "description": "Faucet"}).json()["id"]
    add = client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 500, "kind": "add", "description": "Rebate"}).json()["id"]
    mv = client.post("/api/moves", headers=H, json={"ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 100}).status_code
    assert mv == 200
    move = next(t for t in client.get(f"/api/transactions?ym={ym}").json() if t["kind"] == "move")
    assert client.post(f"/api/months/{ym}/close", headers=H).status_code == 200
    before = client.get(f"/api/state?ym={ym}").json()["summary"]
    tags = lambda i: client.get(f"/api/entries/{i}").json()["tag_ids"]
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": [a]}).status_code == 200 and tags(tid) == [a]
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": [a, b], "reimbursed": True}).status_code == 200
    assert sorted(tags(tid)) == sorted([a, b]) and client.get(f"/api/entries/{tid}").json()["reimbursed"]
    assert client.patch(f"/api/entries/{add}", headers=H, json={"tag_ids": [a]}).status_code == 200   # a refund nets out
    t = next(x for x in client.get("/api/tags").json() if x["id"] == a)
    assert (t["total"], t["n"]) == (9400, 2)
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": []}).status_code == 200 and tags(tid) == []
    r = client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": [999]})
    assert r.status_code == 400 and tags(tid) == []
    r = client.patch(f"/api/entries/{move['id']}", headers=H, json={"tag_ids": [a]})
    assert r.status_code == 400 and "Moves" in r.json()["detail"]
    assert client.patch(f"/api/entries/{tid}", headers=H, json={"tag_ids": [a], "amount_cents": 1}).status_code == 400
    assert tags(tid) == [] and client.get(f"/api/entries/{tid}").json()["amount_cents"] == 9900
    assert client.get(f"/api/state?ym={ym}").json()["summary"] == before          # the budget is untouched


def test_offline_copy_matches_the_page():
    """sw.js stores the same file versions index.html loads, so the offline copy is the current app."""
    import re
    from pathlib import Path
    static = Path(main.__file__).parent / "static"
    page = set(re.findall(r"/static/[\w.]+\?v=\d+", (static / "index.html").read_text(encoding="utf-8")))
    shell = set(re.findall(r"/static/[\w.]+\?v=\d+", (static / "sw.js").read_text(encoding="utf-8")))
    assert page and page == shell, (page ^ shell)


def test_batch_rows_keep_notes(client):
    """Add several: each row can carry notes; a row without them still works; too long is refused (all or nothing)."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    r = client.post("/api/entries/batch", headers=H, json={"rows": [
        {"ym": ym, "category_id": 1, "amount_cents": 1234, "description": "Costco", "notes": "split with Sam"},
        {"ym": ym, "category_id": 1, "amount_cents": -500, "description": "Refund"},
        {"ym": ym, "category_id": 2, "amount_cents": 250, "description": "Coffee", "notes": "  trailing spaces  "}]})
    assert r.status_code == 200
    got = {e["id"]: e for e in client.get(f"/api/transactions?ym={ym}").json()}
    a, b, c = (got[i] for i in r.json()["ids"])
    assert (a["notes"], a["kind"], b["notes"], b["kind"], c["notes"]) == ("split with Sam", "spend", "", "add", "trailing spaces")
    n = len(got)
    bad = client.post("/api/entries/batch", headers=H, json={"rows": [
        {"ym": ym, "category_id": 1, "amount_cents": 100, "notes": "ok"},
        {"ym": ym, "category_id": 1, "amount_cents": 100, "notes": "x" * 1001}]})
    assert bad.status_code == 422 and len(client.get(f"/api/transactions?ym={ym}").json()) == n
    assert client.post("/api/entries/batch", headers=H, json={"rows": [
        {"ym": ym, "category_id": 1, "amount_cents": 100, "notes": "x" * 1000}]}).status_code == 200


def test_search_finds_amounts(client):
    """A number in the search finds entries by amount; typed precision sets the range."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    for cents, desc in [(4500, "groceries"), (4599, "gas"), (4557, "pharmacy"), (14500, "rent-ish"), (1245, "coffee"),
                        (123456, "laptop"), (999, "Store 45 snack")]:
        assert client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": cents,
                                                            "description": desc}).status_code == 200
    # a refund of 45.00 (money back in) matches by size
    client.post("/api/entries", headers=H, json={"kind": "add", "ym": ym, "category_id": 2, "amount_cents": 4500, "description": "returned"})
    found = lambda q: sorted(t["description"] for t in client.get("/api/transactions", params={"q": q}).json())
    assert found("45") == sorted(["groceries", "gas", "pharmacy", "returned", "Store 45 snack"])   # not 145.00 / 12.45
    assert found("$45") == sorted(["groceries", "gas", "pharmacy", "returned"])          # "$45" is only an amount
    assert found("45.") == found("$45") and found(" 45 ") == found("45")
    assert found("45.5") == ["pharmacy"]
    assert found("45.57") == ["pharmacy"]
    assert found("45.00") == ["groceries", "returned"]
    assert found("-45.00") == ["groceries", "returned"]
    assert found("1,234.56") == ["laptop"] and found("1234.56") == ["laptop"] and found("$1,234") == ["laptop"]
    assert found("coffee") == ["coffee"]                       # words still work
    # totals agree with the list
    tot = client.get("/api/transactions/totals", params={"q": "45"}).json()
    assert tot["count"] == 5
    # junk that isn't an amount is just text: no crash, no amount matches
    for q in ["$", ",", ".", "4,5", "45.123", "1,23", "99999999999999", "45..", "$$45", "%", "_", "' OR 1=1 --"]:
        r = client.get("/api/transactions", params={"q": q})
        assert r.status_code == 200, q
    assert found("45.123") == [] and found("%") == [] and found("_") == [] and found("4,5") == []
    # % and _ are literal characters, not SQL wildcards
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 700, "description": "50% off_sale"})
    assert found("%") == ["50% off_sale"] and found("_") == ["50% off_sale"] and found("0% o") == ["50% off_sale"]
    assert main.amount_range("99999999999") is None            # 11-digit dollars: too big to be an amount
    assert main.amount_range("12") == (1200, 1299) and main.amount_range("0.5") == (50, 59)


def test_top_places_groups_counts_and_leaves_out_saving(client):
    """Reports → Top places: one row per place however it's typed, with the count, total, middle amount and the
    category used most. Investments, emergency fund transfers, other months and money added aren't shopping."""
    login(client)
    ym = client.get("/api/state").json()["summary"]["ym"]
    prev = client.get("/api/state").json()["months"][0]["ym"]
    post = lambda d, c, cat=1, **kw: client.post("/api/entries", headers=H, json={
        "ym": kw.pop("ym", ym), "category_id": cat, "amount_cents": c, "description": d, **kw}).json()
    for c in (1000, 2000, 3000):
        post("Kings", c, 1)
    post("  kings ", 500, 2)                                   # same place, other spelling, another category
    post("Costco", 9000, 1)
    post("", 777, 1)                                           # no description: totalled, not listed
    inv = client.post("/api/categories", headers=H, json={"name": "Brokerage"}).json()["id"]
    client.patch(f"/api/categories/{inv}", headers=H, json={"is_investment": True})
    post("Kings", 50000, inv)                                  # investing isn't shopping
    post("Kings", 40000, 1, fund=True)                         # nor is a transfer to the emergency fund
    post("Kings", 1200, 1, kind="add")                         # money added isn't a purchase
    if prev != ym:
        post("Kings", 99999, 1, ym=prev)                       # another month
    out = client.get(f"/api/reports/places?start={ym}&end={ym}").json()
    by = {p["description"].lower(): p for p in out["places"]}
    k = by["kings"]
    assert (k["n"], k["spent_cents"], k["usual_cents"]) == (4, 6500, 1500)   # middle of 5/10/20/30 dollars
    assert (k["category_id"], k["category_n"]) == (1, 3)
    assert [p["description"] for p in out["places"]][:2] == ["Costco", k["description"]]   # most spent first
    assert out["unnamed_cents"] == 777 and out["unnamed_n"] == 1
    assert "brokerage" not in by
    assert client.get("/api/reports/places?start=2026-13&end=2026-01").status_code == 400
    # A bill (the mortgage) would top every list; bills aren't shopping either.
    bill = client.post("/api/categories", headers=H, json={"name": "Mortgage"}).json()["id"]
    client.patch(f"/api/categories/{bill}", headers=H, json={"track": "bill"})
    post("Home loan", 180000, bill); post("Kings", 3333, bill)
    out = client.get(f"/api/reports/places?start={ym}&end={ym}").json()
    by = {p["description"].lower(): p for p in out["places"]}
    assert "home loan" not in by and by["kings"]["n"] == 4
    # Each place's own page lists exactly the entries its row counts, however the name was typed.
    for p in out["places"]:
        rows = client.get("/api/reports/place", params={"d": p["description"].upper() + "  ", "start": ym, "end": ym}).json()
        assert len(rows) == p["n"] and sum(r["amount_cents"] for r in rows) == p["spent_cents"], p["description"]
    assert client.get("/api/reports/place", params={"d": "  ", "start": ym, "end": ym}).status_code == 400


def test_category_group_has_a_length_limit(client):
    """A group name is capped at 40 characters (like first-run setup): a 5,000-character one widened every list page."""
    login(client)
    ok = client.post("/api/categories", headers=H, json={"name": "Long group", "grp": "G" * 40})
    assert ok.status_code == 200
    cid = ok.json()["id"]
    assert client.post("/api/categories", headers=H, json={"name": "Too long", "grp": "H" * 41}).status_code == 422
    assert client.post("/api/categories", headers=H, json={"name": "Way too long", "grp": "H" * 5000}).status_code == 422
    assert client.patch(f"/api/categories/{cid}", headers=H, json={"grp": "H" * 41}).status_code == 422
    assert client.patch(f"/api/categories/{cid}", headers=H, json={"grp": "Needs"}).status_code == 200
    names = {c["id"]: c["grp"] for c in client.get("/api/state").json()["categories"]}
    assert names[cid] == "Needs"
    # A 60-character name with no spaces is the most the API allows; 61 is refused.
    assert client.post("/api/categories", headers=H, json={"name": "C" * 60, "grp": "G" * 40}).status_code == 200
    assert client.post("/api/categories", headers=H, json={"name": "D" * 61}).status_code == 422
