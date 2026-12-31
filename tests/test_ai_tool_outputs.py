"""AI connector tool outputs: entry wording, filters, totals and empty-budget errors.

Every amount goes through Ctx.money, so each entry kind (spend, add, move, record) and marker
(emergency fund, reimbursed, year-only) must read plainly and match the app's own search.
"""
import pytest
from fastapi.testclient import TestClient

from app import ai, accounts, core, main
from tests.test_accounts import env, client_for, PW  # noqa: F401  (env is a fixture)
from tests.test_api import H, make_household


def _ctx(data, username="sam"):
    c = client_for(username)
    acct = main._acct or accounts.open_accounts(data)
    row = acct.execute(main.USER_SQL + " WHERE u.username=?", (username,)).fetchone()
    user = dict(row)
    return c, ai.Ctx(main.household_conn(user["household_id"]), user)


def test_search_entries_wording_and_markers_for_every_kind(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c, ctx = _ctx(data)
    ym = c.get("/api/state").json()["months"][0]["ym"]
    tag = c.post("/api/tags", headers=H, json={"name": "Trip", "kind": "tax"}).json()["id"]
    assert c.post("/api/entries", headers=H, json={
        "ym": ym, "category_id": 1, "amount_cents": 1234, "description": "coffee",
        "fund": True, "reimbursed": True}).status_code == 200
    assert c.post("/api/entries", headers=H, json={
        "ym": ym, "category_id": 1, "kind": "add", "amount_cents": 500, "description": "refund"}).status_code == 200
    assert c.post("/api/moves", headers=H, json={
        "ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 250, "notes": "move"}).status_code == 200
    rec = c.post("/api/records", headers=H, json={
        "amount_cents": 999, "description": "taxi", "tag_ids": [tag], "reimbursed": True})
    assert rec.status_code == 200, rec.text

    out, err = ai.call(ctx, "search_entries", {"sort": "oldest", "limit": 50})
    assert err is None
    what = {e["description"]: e["what"] for e in out["entries"] if e["description"]}
    assert what["coffee"] == "spent $12.34"
    assert what["refund"] == "added $5.00"
    assert what["taxi"].startswith("record of $9.99")
    moves = sorted(e["what"] for e in out["entries"] if e["what"].startswith("moved $2.50"))
    assert moves == ["moved $2.50 in from Food/Drink", "moved $2.50 out to Misc"]
    coffee = next(e for e in out["entries"] if e["description"] == "coffee")
    assert coffee["emergency_fund"] == "sent to the fund" and coffee["reimbursed"] is True
    taxi = next(e for e in out["entries"] if e["description"] == "taxi")
    assert taxi["reimbursed"] is True and taxi["tags"] == "Trip"

    # Amount and fund filters; totals cover every match, not only the shown rows.
    one = ai.call(ctx, "search_entries", {"min_amount": 12.34, "max_amount": 12.34})[0]
    assert one["matches"] == 1 and one["total_spent"] == "$12.34"
    assert ai.call(ctx, "search_entries", {"emergency_fund": True})[0]["matches"] == 1
    capped = ai.call(ctx, "search_entries", {"limit": 1})[0]
    assert capped["shown"] == 1 and "more match" in capped["more"]

    # Group, month range and kind filters.
    assert ai.call(ctx, "search_entries", {"group": "Fun"})[0]["matches"] >= 1
    assert ai.call(ctx, "search_entries", {"kind": "record"})[0]["matches"] == 1
    assert ai.call(ctx, "search_entries", {"from_month": ym, "to_month": ym})[0]["matches"] >= 4
    assert ai.call(ctx, "search_entries", {"category": "Food/Drink"})[0]["matches"] >= 2
    assert ai.call(ctx, "search_entries", {"category": 2})[0]["matches"] == 1


def test_category_lookup_by_id_part_and_ambiguity(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    _, ctx = _ctx(data)
    assert ai._category(ctx.conn, 1)["name"] == "Food/Drink"
    assert ai._category(ctx.conn, "foo")["name"] == "Food/Drink"       # one partial match
    with pytest.raises(ai.ToolError, match="category is required"):
        ai._category(ctx.conn, "")
    for bad in ("", "   ", "Groceries", "i"):   # "i" matches both Food/Drink and Misc
        with pytest.raises(ai.ToolError):
            ai._category(ctx.conn, bad)
    err = ai.call(ctx, "category_history", {"category": "Miscc"})[1]
    assert "Did you mean: Misc" in err
    assert "has no 1999-01" in ai.call(ctx, "month_overview", {"month": "1999-01"})[1]
    assert "month must be" in ai.call(ctx, "month_overview", {"month": 202601})[1]
    assert "month must be" in ai.call(ctx, "month_overview", {"month": "2026-13"})[1]


def test_empty_budget_gives_plain_errors_not_crashes():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE months (ym TEXT, status TEXT)")
    conn.execute("""CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT, grp TEXT, sort INTEGER,
                    default_budget_cents INTEGER, track TEXT, is_investment INTEGER, archived INTEGER,
                    goal_cents INTEGER, goal_ym TEXT)""")
    ctx = ai.Ctx(conn, {})
    cats = ai.t_list_categories(ctx, {})
    assert cats["months"] is None and cats["categories"] == []
    assert ctx.money(None) is None
    assert "no months yet" in ai.call(ctx, "month_overview", {})[1]
    assert "no months yet" in ai.call(ctx, "report", {"start_month": "2026-01"})[1]
    assert ai.call(ctx, "budget_vs_actual", {})[1].startswith("There are no finished months")


def test_trackers_year_filter_and_bad_year(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c, ctx = _ctx(data)
    ym = c.get("/api/state").json()["months"][0]["ym"]
    tag = c.post("/api/tags", headers=H, json={"name": "Car", "kind": "tax"}).json()["id"]
    assert c.post("/api/records", headers=H, json={
        "amount_cents": 4500, "date": f"{ym}-15", "description": "tyres", "tag_ids": [tag]}).status_code == 200
    all_t = ai.t_trackers(ctx, {})
    assert any(t["name"] == "Car" and t["total_all_years"] == "$45.00" for t in all_t["trackers"])
    this_year = ai.t_trackers(ctx, {"year": int(ym[:4])})["trackers"]
    assert [t["name"] for t in this_year] == ["Car"]
    assert ai.t_trackers(ctx, {"year": 1999})["trackers"] == []
    assert "year must be" in ai.call(ctx, "trackers", {"year": "2026"})[1]
    assert "year must be" in ai.call(ctx, "trackers", {"year": True})[1]
