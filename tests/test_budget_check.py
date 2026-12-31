"""Reports → Budget check (core.budget_vs_actual), worked by hand, and its endpoint."""
import datetime as dt

from fastapi.testclient import TestClient

from app import accounts, core, main
from tests.test_api import H, client, login, make_household  # noqa: F401 (fixture)


def test_average_rounding():
    assert core._avg(300, 3) == 100 and core._avg(301, 3) == 100 and core._avg(302, 3) == 101
    assert core._avg(3, 2) == 2 and core._avg(-3, 2) == -2 and core._avg(0, 5) == 0 and core._avg(5, 2) == 3


def setup(conn, months, plan):
    """plan: {category id: [(budget, spent), ...] one per month}."""
    for ym in months:
        if not conn.execute("SELECT 1 FROM months WHERE ym=?", (ym,)).fetchone():
            conn.execute("INSERT INTO months(ym, status) VALUES (?, 'open')", (ym,))
    conn.execute("DELETE FROM month_budgets WHERE ym IN (%s)" % ",".join("?" * len(months)), months)
    conn.execute("DELETE FROM transactions WHERE ym IN (%s)" % ",".join("?" * len(months)), months)
    for cid, per in plan.items():
        for ym, (b, s) in zip(months, per):
            if b is not None:
                conn.execute("INSERT INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)", (ym, cid, b))
            if s:
                core.add_entry(conn, ym=ym, category_id=cid, amount_cents=s)


def test_budget_vs_actual_by_hand(tmp_path):
    make_household(tmp_path, "Hand", "sam")
    conn = accounts.open_household(tmp_path, 1)
    add = lambda name, grp, **kw: conn.execute(
        "INSERT INTO categories(name, grp, sort, default_budget_cents, track, budget_from_bills, archived) VALUES (?,?,?,?,?,?,?)",
        (name, grp, 10 + conn.execute("SELECT count(*) FROM categories").fetchone()[0], kw.get("default", 10000),
         kw.get("track", "spending"), kw.get("bills", 0), kw.get("archived", 0))).lastrowid
    conn.execute("UPDATE categories SET default_budget_cents=10000 WHERE id IN (1, 2)")
    saving, bill, few, uncat, retired, under = (add("Travel", "Fun", track="saving"), add("House", "Needs", track="bill", bills=1),
                                               add("New one", "Fun"), add("Uncategorized", None), add("Old", "Fun", archived=1),
                                               add("Gas", "Needs", default=18000))
    months = ["2026-01", "2026-02", "2026-03", "2026-04"]
    setup(conn, months, {
        1: [(10000, 12000), (10000, 11500), (10000, 13000), (10000, 11000)],     # always over: avg 118.75
        2: [(10000, 9500), (10000, 10500), (10000, 9800), (10000, 10200)],       # fits: avg 100.00
        saving: [(10000, 0), (10000, 0), (10000, 0), (10000, 40000)],            # saving up: not judged
        bill: [(150000, 170000), (150000, 170000), (150000, 170000), (150000, 170000)],   # over by 200 (13%)
        few: [(None, 0), (None, 0), (10000, 20000), (10000, 20000)],             # only 2 months
        uncat: [(0, 5000)] * 4,                                                   # left out, as on Reports
        retired: [(0, 0), (0, 0), (0, 0), (0, 0)],                                # nothing: not listed
        under: [(18000, 14000), (18000, 15000), (18000, 19000), (18000, 14250)], # mostly under: avg 155.63
    })
    by = {c["name"]: c for c in core.budget_vs_actual(conn, "2026-01", "2026-04")}
    assert set(by) == {"Food/Drink", "Misc", "Travel", "House", "New one", "Gas"}
    f = by["Food/Drink"]
    assert (f["months"], f["avg_budget"], f["avg_spent"], f["avg_diff"]) == (4, 10000, 11875, 1875)
    assert (f["over"], f["under"], f["exact"], f["status"], f["suggested"]) == (4, 0, 0, "suggest", 12000)
    assert f["biggest"] == {"ym": "2026-03", "spent": 13000} and [s["spent"] for s in f["series"]] == [12000, 11500, 13000, 11000]
    assert (by["Misc"]["avg_spent"], by["Misc"]["status"], by["Misc"]["suggested"]) == (10000, "fits", None)
    assert by["Travel"]["status"] == "saving" and by["Travel"]["suggested"] is None
    assert (by["House"]["status"], by["House"]["suggested"]) == ("bills", 170000)
    assert (by["New one"]["months"], by["New one"]["status"]) == (2, "few")
    g = by["Gas"]   # 155.625 -> 155.63; under by 24.37 (>= $10 and >= 10% of 180), under in 3 of 4
    assert (g["avg_spent"], g["avg_diff"], g["under"], g["status"], g["suggested"]) == (15563, -2437, 3, "suggest", 16000)
    # off by less than 10%: fits; off by under $10 on a small budget: fits
    setup(conn, months, {1: [(10000, 10900)] * 4})
    assert {c["name"]: c for c in core.budget_vs_actual(conn, "2026-01", "2026-04")}["Food/Drink"]["status"] == "fits"
    # over on average but not in most months: fits (one huge month)
    setup(conn, months, {1: [(10000, 9000), (10000, 9000), (10000, 9000), (10000, 30000)]})
    assert {c["name"]: c for c in core.budget_vs_actual(conn, "2026-01", "2026-04")}["Food/Drink"]["status"] == "fits"
    # suggestion equal to today's budget: nothing to change
    setup(conn, months, {1: [(9000, 10000)] * 4})
    d = {c["name"]: c for c in core.budget_vs_actual(conn, "2026-01", "2026-04")}["Food/Drink"]
    assert d["avg_diff"] == 1000 and d["status"] == "fits"   # suggested 100 == current default 100
    conn.close()


def test_range_clipping(tmp_path):
    make_household(tmp_path, "Hand", "sam")
    conn = accounts.open_household(tmp_path, 1)
    today = dt.date(2026, 12, 4)
    conn.execute("DELETE FROM months")
    assert core.budget_check_range(conn, 12, today) is None
    for ym in ("2026-09", "2026-10", "2026-11", "2026-12"):
        conn.execute("INSERT INTO months(ym, status) VALUES (?, 'open')", (ym,))
    assert core.budget_check_range(conn, 12, today) == ("2026-09", "2026-11")              # this month isn't over
    assert core.budget_check_range(conn, 2, today) == ("2026-10", "2026-11")
    assert core.budget_check_range(conn, 12, today, include_current=True) == ("2026-09", "2026-12")
    conn.execute("DELETE FROM months WHERE ym < '2026-12'")
    assert core.budget_check_range(conn, 12, today) is None                                # nothing finished yet
    conn.close()


def test_endpoint_matches_reports(client):
    login(client)
    st = client.get("/api/state").json()
    ym = st["summary"]["ym"]
    conn = main.household_conn(1)
    prev = [core.add_months(ym, -i) for i in (3, 2, 1)]
    setup(conn, prev, {1: [(120000, 135000), (120000, 130000), (120000, 140000)], 2: [(44000, 40000)] * 3})
    client.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 99999})   # this month: not counted
    d = client.get("/api/budget-check?months=12").json()
    assert d["end"] == prev[-1] and d["months"] == 12
    rows = client.get(f"/api/reports?start={d['start']}&end={d['end']}").json()["rows"]
    for c in d["categories"]:
        mine = [r for r in rows if r["category_id"] == c["id"] and (r["budget"] or r["spent"])]
        assert c["total_spent"] == sum(r["spent"] for r in mine) and c["total_budget"] == sum(r["budget"] for r in mine)
    food = next(c for c in d["categories"] if c["id"] == 1)
    assert food["months"] == 3 and food["avg_spent"] == 135000 and food["status"] == "suggest" and food["suggested"] == 135000
    assert client.get("/api/budget-check?months=999").json()["months"] == 120
    assert client.get("/api/budget-check?months=abc").status_code == 422
    assert TestClient(main.app).get("/api/budget-check").status_code == 401
    # the AI tool says the same
    key = client.post("/api/ai-keys", headers=H, json={"name": "t", "password": "correct horse battery"}).json()["key"]
    r = TestClient(main.app).post("/mcp", headers={"Authorization": f"Bearer {key}"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "budget_vs_actual", "arguments": {"months": 12}}}).json()
    t = next(c for c in r["result"]["structuredContent"]["categories"] if c["name"] == "Food/Drink")
    assert t["average_spent"] == "$1,350.00" and t["suggested_budget"] == "$1,350.00" and t["months_counted"] == 3


def test_other_household_sees_only_its_own(client, tmp_path):
    login(client)
    make_household(tmp_path, "Other", "pat")
    conn = accounts.open_household(tmp_path, 2)
    conn.execute("INSERT INTO categories(name, grp, sort, default_budget_cents) VALUES ('Pat only', 'Fun', 9, 100)")
    conn.close()
    ym = client.get("/api/state").json()["summary"]["ym"]
    setup(main.household_conn(1), [core.add_months(ym, -1)], {1: [(1000, 2000)]})
    pat = TestClient(main.app)
    assert pat.post("/api/login", headers=H, json={"username": "pat", "password": "correct horse battery"}).status_code == 200
    names = {c["name"] for c in pat.get("/api/budget-check").json()["categories"]}
    assert "Food/Drink" not in names or all(c["total_spent"] == 0 for c in pat.get("/api/budget-check").json()["categories"])
    assert "Pat only" not in {c["name"] for c in client.get("/api/budget-check").json()["categories"]}


def test_small_but_steady(tmp_path):
    """Off by under 10% but the same way in 3 of every 4 months (a mortgage's extra payment): suggested."""
    make_household(tmp_path, "Hand", "sam")
    conn = accounts.open_household(tmp_path, 1)
    conn.execute("UPDATE categories SET default_budget_cents=172163 WHERE id=1")
    six = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    four = six[:4]
    food = lambda: {c["name"]: c for c in core.budget_vs_actual(conn, six[0], six[-1])}["Food/Drink"]
    # House-like: $1,721.63 budget, $1,865.11 spent every month (8.3% over)
    setup(conn, six, {1: [(172163, 186511)] * 6})
    f = food()
    assert (f["over"], f["avg_diff"], f["status"], f["suggested"]) == (6, 14348, "suggest", 187000)
    # 3 of 4 over, small: suggested; but only within the 4 months that count
    setup(conn, six, {1: [(172163, 186511)] * 3 + [(172163, 172163)] + [(None, 0)] * 2})
    f = food()
    assert (f["months"], f["over"], f["exact"], f["status"], f["suggested"]) == (4, 3, 1, "suggest", 183000)   # (3 x 1,865.11 + 1,721.63) / 4 = 1,829.24 -> 1,830
    # 4 of 6 over (under 3 in 4), small: still fits
    setup(conn, six, {1: [(172163, 186511)] * 4 + [(172163, 172163)] * 2})
    assert food()["status"] == "fits"
    # steady but under $10 a month: fits
    setup(conn, six, {1: [(172163, 172963)] * 6})
    assert food()["status"] == "fits"
    # steady and under budget works the same way: 5% under every month
    setup(conn, six, {1: [(172163, 163555)] * 6})
    f = food()
    assert (f["under"], f["status"], f["suggested"]) == (6, "suggest", 164000)
    # 10% or more still needs only "most months": over in 4 of 6 by a lot
    setup(conn, six, {1: [(100000, 150000)] * 4 + [(100000, 90000)] * 2})
    assert food()["status"] == "suggest"
    conn.close()
