"""AI connector (/mcp): keys, read-only tools, and numbers that match the app's own pages."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import accounts, main
from tests.test_api import H, make_household, reset_app

_spec = importlib.util.spec_from_file_location("demo", Path(__file__).resolve().parents[1] / "tools" / "demo.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


@pytest.fixture
def app_(tmp_path, monkeypatch):
    """The demo household (Mike & Sarah, 14 months) plus a second household, Pat's."""
    reset_app(monkeypatch, tmp_path)
    user, pw = demo.build(tmp_path, 14, 7)
    make_household(tmp_path, "Other", "pat")
    c = TestClient(main.app)
    assert c.post("/api/login", headers=H, json={"username": user, "password": pw}).status_code == 200
    c.pw = pw
    yield c
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def new_key(c, name="Claude Code"):
    r = c.post("/api/ai-keys", headers=H, json={"name": name, "password": getattr(c, "pw", "correct horse battery")})
    assert r.status_code == 200, r.text
    return r.json()["key"]


class MCP:
    def __init__(self, key):
        self.c, self.key, self.n = TestClient(main.app), key, 0

    def raw(self, msg, **headers):
        h = {"Accept": "application/json, text/event-stream", **headers}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return self.c.post("/mcp", json=msg, headers=h)

    def rpc(self, method, params=None):
        self.n += 1
        r = self.raw({"jsonrpc": "2.0", "id": self.n, "method": method, **({"params": params} if params is not None else {})})
        assert r.status_code == 200, r.text
        return r.json()

    def tool(self, name, **args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})["result"]
        if res["isError"]:
            return res["content"][0]["text"]
        assert json.loads(res["content"][0]["text"]) == res["structuredContent"]
        return res["structuredContent"]


def cents(s):
    neg = s.startswith("-")
    v = round(float(s.lstrip("-").replace("$", "").replace(",", "")) * 100)
    return -v if neg else v


def test_protocol_and_auth(app_):
    m = MCP(None)
    r = m.raw({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    m.key = "btai_wrong"
    assert m.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    key = new_key(app_)
    m.key = key
    init = m.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"]["tools"] == {"listChanged": False}
    assert "read-only" in init["instructions"]
    assert m.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"
    assert m.raw({"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert m.rpc("ping")["result"] == {}
    tools = m.rpc("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == {"list_categories", "month_overview", "search_entries", "category_history", "report",
                                          "budget_vs_actual", "emergency_fund", "bills_due", "trackers"}
    assert all(t["annotations"]["readOnlyHint"] and t["inputSchema"]["type"] == "object" for t in tools)
    assert m.rpc("nope/method")["error"]["code"] == -32601
    assert m.raw([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).status_code == 400          # batches
    assert m.c.post("/mcp", content=b"{not json", headers={"Authorization": f"Bearer {key}"}).status_code == 400
    assert m.c.get("/mcp", headers={"Authorization": f"Bearer {key}"}).status_code == 405
    # a web page (another Origin) is refused even with a key; a key in the URL is never read
    assert m.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, Origin="https://evil.example").status_code == 403
    assert TestClient(main.app).post(f"/mcp?key={key}", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    # revoked: stops on the next call
    kid = app_.get("/api/ai-keys").json()["keys"][0]["id"]
    assert app_.delete(f"/api/ai-keys/{kid}", headers=H).json() == {"ok": True}
    assert m.raw({"jsonrpc": "2.0", "id": 9, "method": "ping"}).status_code == 401


def test_keys_api(app_):
    assert app_.post("/api/ai-keys", json={"name": "x"}).status_code == 403            # needs the header
    keys = [new_key(app_, f"k{i}") for i in range(5)]
    assert all(k.startswith("btai_") and len(k) == 37 for k in keys) and len(set(keys)) == 5
    r = app_.post("/api/ai-keys", headers=H, json={"name": "sixth", "password": app_.pw})
    assert r.status_code == 400 and "up to 5" in r.json()["detail"]
    assert app_.post("/api/ai-keys", headers=H, json={"name": "  ", "password": app_.pw}).status_code == 400
    assert app_.post("/api/ai-keys", headers=H, json={"name": "x" * 61, "password": app_.pw}).status_code == 422
    got = app_.get("/api/ai-keys").json()
    assert [k["name"] for k in got["keys"]] == ["k0", "k1", "k2", "k3", "k4"] and got["url"].endswith("/mcp")
    assert all("key" not in k and "token_hash" not in k for k in got["keys"])
    # stored hashed
    acct = main._acct
    assert acct.execute("SELECT count(*) FROM ai_keys WHERE token_hash=?", (accounts.sha(keys[0]),)).fetchone()[0] == 1
    assert acct.execute("SELECT count(*) FROM ai_keys WHERE token_hash=?", (keys[0],)).fetchone()[0] == 0


def test_households_and_people_are_separate(app_, tmp_path):
    key = new_key(app_)
    # Pat (another household) can't see or revoke Mike's keys, and Pat's key sees only Pat's budget
    pat = TestClient(main.app)
    assert pat.post("/api/login", headers=H, json={"username": "pat", "password": "correct horse battery"}).status_code == 200
    assert pat.get("/api/ai-keys").json()["keys"] == []
    kid = app_.get("/api/ai-keys").json()["keys"][0]["id"]
    assert pat.delete(f"/api/ai-keys/{kid}", headers=H).status_code == 404
    pkey = new_key(pat, "Pat's")
    names = {c["name"] for c in MCP(pkey).tool("list_categories")["categories"]}
    assert names == {"Food/Drink", "Misc"}
    assert "Groceries" in {c["name"] for c in MCP(key).tool("list_categories")["categories"]}
    assert "No category" in MCP(pkey).tool("category_history", category="Groceries")
    # Sarah (same household, a Member) can't hold AI keys at all, let alone see or revoke others'
    sarah = TestClient(main.app)
    assert sarah.post("/api/login", headers=H, json={"username": "sarah", "password": app_.pw}).status_code == 200
    assert sarah.get("/api/ai-keys").status_code == 403
    assert sarah.delete(f"/api/ai-keys/{kid}", headers=H).status_code == 403


def _db_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_every_tool_is_read_only(app_, tmp_path):
    key = new_key(app_)
    m = MCP(key)
    main.household_conn(1).execute("PRAGMA wal_checkpoint(TRUNCATE)")
    hpath = accounts.household_path(tmp_path, 1)
    before = _db_hash(hpath)
    ym = app_.get("/api/state").json()["summary"]["ym"]
    calls = [("list_categories", {}), ("month_overview", {}), ("month_overview", {"month": ym}),
             ("search_entries", {"text": "a", "limit": 200}), ("search_entries", {"category": "Groceries", "sort": "largest"}),
             ("category_history", {"category": "groceries", "months": 60}), ("report", {"start_month": "2000-01", "end_month": ym}),
             ("budget_vs_actual", {"months": 120}), ("budget_vs_actual", {"include_current_month": True}),
             ("emergency_fund", {}), ("bills_due", {}), ("trackers", {}), ("trackers", {"year": 2026})]
    for name, args in calls:
        out = m.tool(name, **args)
        assert isinstance(out, dict), (name, out)
    main._households[1].execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert _db_hash(hpath) == before
    # and the log has every call, in Settings
    act = app_.get("/api/ai-keys").json()["activity"]
    assert len(act) == len(calls) and act[0]["tool"] == "trackers" and act[0]["key_name"] == "Claude Code"


def test_numbers_match_the_app(app_):
    m = MCP(new_key(app_))
    st = app_.get("/api/state").json()
    ym = st["summary"]["ym"]
    # month overview == /api/state
    for month in (ym, st["months"][0]["ym"], st["months"][-3]["ym"]):
        s = app_.get(f"/api/state?ym={month}").json()["summary"]
        o = m.tool("month_overview", month=month)
        assert cents(o["bank_total"]) == s["bank_total"] and cents(o["spent"]) == s["spent"]
        assert cents(o["left_to_assign"]) == s["unassigned"] and cents(o["budgeted"]) == s["budgeted"]
        by = {c["name"]: c for c in o["categories"]}
        for c in s["categories"]:
            assert cents(by[c["name"]]["bank"]) == c["balance"] and cents(by[c["name"]]["left_this_month"]) == c["left"]
            assert cents(by[c["name"]]["spent"]) == c["spent"]
    # category history == /api/history
    cats = {c["name"]: c["id"] for c in st["categories"]}
    for name in ("Groceries", "Dining out", "Fun money"):
        h = app_.get(f"/api/history/{cats[name]}").json()
        t = m.tool("category_history", category=name, months=120)
        assert [(x["month"], cents(x["bank_after"]), cents(x["spent"])) for x in t["history"]] == [(x["ym"], x["balance"], x["spent"]) for x in h]
        assert cents(t["total_spent"]) == sum(x["spent"] for x in h)
    # report == /api/reports totals (the Reports page's sums)
    first = st["months"][0]["ym"]
    rows = app_.get(f"/api/reports?start={first}&end={ym}").json()["rows"]
    rep = m.tool("report", start_month=first, end_month=ym)
    assert cents(rep["spent"]) == sum(r["spent"] for r in rows)
    assert cents(rep["budgeted"]) == sum(r["budget"] for r in rows)
    inv = {c["id"] for c in st["categories"] if c.get("is_investment")}
    assert cents(rep["invested"]) == sum(r["spent"] for r in rows if r["category_id"] in inv)
    assert cents(rep["saved_and_invested"]) == cents(rep["invested"]) + cents(rep["sent_to_emergency_fund"])
    # search totals == /api/transactions/totals
    tot = app_.get(f"/api/transactions/totals?category_id={cats['Groceries']}").json()
    s = m.tool("search_entries", category="Groceries", limit=5)
    assert s["matches"] == tot["count"] and cents(s["total_spent"]) == tot["spent_cents"] and s["shown"] == 5 and "more" in s
    # emergency fund == /api/fund
    app_.patch("/api/household/fund", headers=H, json={"fund_cents": 1234567})
    f = m.tool("emergency_fund")
    assert cents(f["estimated_balance"]) == app_.get("/api/fund").json()["estimate"] == 1234567


def test_budget_vs_actual_by_hand(tmp_path, monkeypatch):
    """Three finished months worked out by hand."""
    reset_app(monkeypatch, tmp_path)
    import datetime as dt
    from app import core
    make_household(tmp_path, "Hand", "sam")
    conn = accounts.open_household(tmp_path, 1)
    this = core.ym_of(dt.date.today())
    months = [core.add_months(this, -i) for i in (3, 2, 1)]
    core.ensure_months(conn, this)
    for ym in months:
        if not conn.execute("SELECT 1 FROM months WHERE ym=?", (ym,)).fetchone():
            conn.execute("INSERT INTO months(ym, status) VALUES (?, 'open')", (ym,))
        for cid in (1, 2):
            conn.execute("INSERT OR REPLACE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)", (ym, cid, 10000))
    # Food/Drink spends 120, 80, 130; a $50 move in during the third month
    for ym, amt in zip(months, (12000, 8000, 13000)):
        core.add_entry(conn, ym=ym, category_id=1, amount_cents=amt)
    core.add_move(conn, ym=months[2], from_id=2, to_id=1, amount_cents=5000)
    conn.close()
    c = TestClient(main.app)
    assert c.post("/api/login", headers=H, json={"username": "sam", "password": "correct horse battery"}).status_code == 200
    out = MCP(new_key(c)).tool("budget_vs_actual", months=3)
    assert (out["from"], out["to"]) == (months[0], months[2])
    food = next(x for x in out["categories"] if x["name"] == "Food/Drink")
    assert food["months_counted"] == 3 and food["average_budget"] == "$100.00" and food["average_spent"] == "$110.00"
    assert food["average_over_or_under"] == "$10.00" and food["months_spent_more_than_budget"] == 2
    assert food["months_spent_less_than_budget"] == 1 and food["months_short_after_moves_and_adds"] == 1   # the move covered month 3
    assert food["biggest_month"] == {"month": months[2], "spent": "$130.00"} and food["total_spent"] == "$330.00"
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def test_bad_arguments_get_clear_errors(app_):
    m = MCP(new_key(app_))
    assert "Did you mean" in m.tool("category_history", category="Grocery stuff")
    assert "month like" in m.tool("month_overview", month="March")
    assert "has no 1999-01" in m.tool("month_overview", month="1999-01")
    assert "Unknown argument" in m.tool("list_categories", sql="DROP TABLE")
    assert "whole number" in m.tool("search_entries", limit="lots")
    assert m.tool("search_entries", limit=10**9)["shown"] <= 200                  # capped
    assert "positive amount" in m.tool("search_entries", min_amount=-5)
    assert "sort must" in m.tool("search_entries", sort="random")
    assert "Unknown tool" in m.tool("add_entry", amount=5)
    assert "start_month must be on or before" in m.tool("report", start_month="2026-05", end_month="2026-01")
    # nothing personal: no emails, usernames or password bits in any output
    text = json.dumps([m.tool(n) for n in ("list_categories", "month_overview", "emergency_fund", "trackers")]
                      + [m.tool("search_entries", limit=200)])
    for bad in ('"password', '"email', '"username', "token_hash", "totp", "@", app_.pw):
        assert bad not in text, bad
    assert '"entered_by": "Mike"' in text.replace('":"', '": "')     # people by display name only


def test_rate_limits(app_, monkeypatch):
    monkeypatch.setattr(main, "AI_CALLS_PER_MIN", 3)
    m = MCP(new_key(app_))
    for _ in range(3):
        m.tool("list_categories")
    r = m.raw({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "list_categories", "arguments": {}}})
    assert r.status_code == 429
    bad = MCP("btai_nope")
    codes = [bad.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code for _ in range(22)]
    assert codes[0] == 401 and codes[-1] == 429


def test_log_is_trimmed(app_):
    m = MCP(new_key(app_))
    m.tool("list_categories")
    main._acct.execute("UPDATE ai_log SET at=datetime('now', '-31 days')")
    assert app_.get("/api/ai-keys").json()["activity"] == []
