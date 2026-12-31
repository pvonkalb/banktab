"""Member category scope, piece b: every read and write path filters by roles.visible_categories.

A limited Member sees and touches nothing outside the categories they were given:
- every GET route is walked as a scoped Member (table-driven) and must not leak a hidden category
  name, entry, bill, vault, amount or description;
- a hidden category id returns 404 on every route that takes one;
- writes outside the scope are 403 with "You can only use the categories you were given.";
- totals are the sum of the visible categories only (Hypothesis property);
- the AI connector and search cannot leak a hidden category name or amount;
- archiving a category removes it from every scope;
- two tabs: narrowing the scope applies to the next request, with no 500.
"""
import json
import threading

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings, strategies as st

from app import accounts, ai, clock, core, main, roles
from tests.test_api import H, make_household, reset_app

PW = "correct horse battery"
HIDDEN_NAME = "Groceries"
HIDDEN_MARKERS = ("Groceries", "Hidden Fun", "Old Stuff", "HIDMART", "HIDADD", "HIDREC",
                  "777.77", "77777", "HiddenVault", "No cat bill", "Rent", "Hidden only")


@pytest.fixture
def env(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    monkeypatch.setattr(accounts, "send_email", lambda *a: None)
    monkeypatch.setattr(main, "_limited", lambda *a, **k: False)
    yield tmp_path
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def add_person(data, hid, username, role):
    acct = accounts.open_accounts(data)
    uid = acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,?)",
                       (username, username.title(), accounts.hash_password(PW), hid, role)).lastrowid
    acct.close()
    return uid


def login(username):
    c = TestClient(main.app)
    r = c.post("/api/login", headers=H, json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def house(env):
    """Owner olive, partner pat, member max, viewer vic, member mia. Categories 1 and 2 are
    visible to max; 3 and 4 are hidden; 5 is archived. Every kind of data has a hidden row too."""
    hid, owner_id = make_household(env, "Home", "olive")
    ids = {"owner": owner_id}
    for role, name in (("partner", "pat"), ("member", "max"), ("viewer", "vic")):
        ids[role] = add_person(env, hid, name, role)
    ids["mia"] = add_person(env, hid, "mia", "member")
    names = {"owner": "olive", "partner": "pat", "member": "max", "viewer": "vic", "mia": "mia"}
    conn = main.household_conn(hid)
    acct0 = accounts.open_accounts(env)
    for row in acct0.execute("SELECT id, username, display_name FROM users WHERE household_id=?", (hid,)):
        accounts.sync_member(conn, dict(row))
    acct0.close()
    today = clock.household_today(None)
    ym = core.ym_of(today)
    prev = core.add_months(ym, -1)
    conn.executemany("INSERT INTO categories(id, name, grp, sort, default_budget_cents, archived) VALUES (?,?,?,?,?,?)",
                     [(3, "Groceries", "Needs", 3, 0, 0), (4, "Hidden Fun", "Fun", 4, 0, 0),
                      (5, "Old Stuff", "Fun", 5, 0, 1)])
    core.ensure_months(conn, ym)
    conn.execute("INSERT OR IGNORE INTO months(ym) VALUES (?)", (prev,))
    for m in (prev, ym):
        for cid, amount in ((1, 100000), (2, 50000), (3, 300000), (4, 200000), (5, 0)):
            conn.execute("INSERT OR REPLACE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)",
                         (m, cid, amount))
    date = today.isoformat()
    conn.executemany("INSERT INTO tags(id, name, kind) VALUES (?,?,?)", [(1, "Tax", "tax"), (2, "Trip", "project")])
    tx = {}
    tx["vis1"] = core.add_entry(conn, ym=ym, category_id=1, amount_cents=12345, description="VISIBLE_LUNCH",
                                date=date, user_id=ids["member"])
    tx["vis2"] = core.add_entry(conn, ym=ym, category_id=2, amount_cents=2222, description="OTHER_SHOP",
                                date=date, user_id=ids["partner"])
    tx["fund"] = core.add_entry(conn, ym=ym, category_id=1, amount_cents=2500, description="VISFUND",
                                date=date, user_id=ids["member"], fund=True)
    tx["add"] = core.add_entry(conn, ym=ym, category_id=2, amount_cents=500, kind="add", description="VISADD",
                               date=date, user_id=ids["member"])
    tx["hid"] = core.add_entry(conn, ym=ym, category_id=3, amount_cents=77777, description="HIDMART",
                               date=date, user_id=ids["member"], fund=True)
    tx["hidadd"] = core.add_entry(conn, ym=ym, category_id=4, amount_cents=1111, kind="add", description="HIDADD",
                                  date=date, user_id=ids["owner"])
    tx["hidmove"] = core.add_move(conn, ym=ym, from_id=1, to_id=3, amount_cents=5000, notes="HIDMOVE",
                                  date=date, user_id=ids["owner"])
    tx["hidmove_vis"] = conn.execute("SELECT id FROM transactions WHERE move_id=? AND category_id=1",
                                     (tx["hidmove"],)).fetchone()[0]
    tx["vismove"] = core.add_move(conn, ym=ym, from_id=1, to_id=2, amount_cents=3000, notes="VISMOVE",
                                  date=date, user_id=ids["owner"])
    tx["vismove_a"] = conn.execute("SELECT id FROM transactions WHERE move_id=? AND category_id=2",
                                   (tx["vismove"],)).fetchone()[0]
    tx["record"] = core.add_record(conn, amount_cents=900, description="HIDREC", date=date,
                                   tag_ids=[1], user_id=ids["member"])
    # Bills: hidden category, no category, and two visible ones.
    conn.executemany("INSERT INTO bills(id, name, amount_cents, frequency, category_id) VALUES (?,?,?,?,?)",
                     [(10, "Rent", 100000, "monthly", 3), (11, "Fun bill", 5000, "monthly", 2),
                      (12, "No cat bill", 1000, "monthly", None), (13, "Food bill", 3000, "monthly", 1)])
    conn.executemany("INSERT INTO transaction_tags(transaction_id, tag_id) VALUES (?,?)",
                     [(tx["vis1"], 1), (tx["hid"], 1), (tx["hid"], 2)])
    conn.executemany("INSERT INTO category_tags(id, name, icon, sort) VALUES (?,?,?,?)",
                     [(1, "Everything", "letter", 1), (2, "Hidden only", "letter", 2), (3, "Empty", "letter", 3)])
    conn.executemany("INSERT INTO category_tag_members(tag_id, category_id) VALUES (?,?)",
                     [(1, 1), (1, 2), (1, 3), (2, 3), (2, 4)])
    conn.executemany("INSERT INTO vaults(id, name, kind, category_id) VALUES (?,?,?,?)",
                     [(1, "HiddenVault", "cash", 3), (2, "Savings", "cash", None), (3, "Fun vault", "cash", 2)])
    conn.commit()
    acct = accounts.open_accounts(env)
    acct.execute("UPDATE households SET fund_cents=50000, fund_as_of=?, fund_set_at=? WHERE id=?",
                 (date, "2000-01-01 00:00:00", hid))
    acct.commit()
    acct.close()
    c = {r: login(n) for r, n in names.items()}
    return {"data": env, "hid": hid, "ids": ids, "c": c, "conn": conn, "ym": ym, "prev": prev,
            "tx": tx, "today": date}


def set_scope(house, uid, ids, *, all_=False):
    r = house["c"]["owner"].put(f"/api/household/members/{uid}/scope", headers=H,
                                json={"all": all_, "category_ids": [] if all_ else ids})
    assert r.status_code == 200, r.text


def limit_max(house, ids=(1, 2)):
    set_scope(house, house["ids"]["member"], list(ids))


def limit_vic(house, ids=(1, 2)):
    set_scope(house, house["ids"]["viewer"], list(ids))


def api_routes():
    out = []
    for r in main.app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods):
                out.append((m, r.path, r.endpoint.__name__))
    return out


# ------------------------------------------------------------------ the route-walking gate

# Every route that carries household category data and so must declare Depends(visible_scope),
# written by hand from the agreed design, separate from app/main.py (like the roles gate table).
SCOPED = set("""
fund networth vault_detail state transactions transaction_totals get_entry get_move_other
category_history reports report_places report_place budget_check bills bills_due tags_with_totals
suggestions frequent_categories member_scope_get
create_entry create_record create_batch patch_entry remove_entry import_check import_unmatched
import_commit log_bill
create_move create_split_move set_budget assign
set_fund_category add_vault edit_vault set_vault_balance preview_positions import_positions
add_category edit_category add_bill edit_bill delete_bill skip_bill add_category_tag
edit_category_tag delete_category_tag delete_vault export_all tag_csv member_scope_set
""".split())

# Routes with no household category data in their answer, and why.
EXEMPT = {
    "login": "login", "login_second_step": "login", "config": "public config", "health": "public health",
    "display_summary": "display key is a household key, not a person (decision 0031)",
    "mcp": "key-authenticated: scope applied in _mcp_handle through roles.visible_categories",
    "mcp_other": "key-authenticated: 405 only",
    "first_run": "sets up a new household", "signup": "public signup", "verify": "email token",
    "forgot": "email token", "reset": "email token", "reset_check": "email token",
    "invite_info": "invite token", "join": "invite token",
    "old_export_link": "405 stub", "old_tag_export_link": "405 stub",
    "service_worker": "static", "manifest": "static", "spa": "static",
    "logout": "own account", "edit_account": "own account", "change_password": "own account",
    "logout_others": "own account", "twofa_status": "own account", "twofa_start": "own account",
    "twofa_enable": "own account", "twofa_new_codes": "own account", "twofa_disable": "own account",
    "me": "own account", "debug_list": "own account", "debug_start": "own account",
    "debug_events": "own account", "debug_stop": "own account", "debug_extend": "own account",
    "debug_delete": "own account",
    "household": "members and invites, no categories",
    "timezones": "time zone list", "get_cards": "card rewards analysis uses bank labels, not budget categories",
    "cards_summary": "card rewards analysis uses bank labels, not budget categories",
    "income": "income lines have no category", "add_income": "income has no category",
    "edit_income": "income has no category", "delete_income": "income has no category",
    "add_tag": "tracker names have no category", "edit_tag": "tracker names have no category",
    "delete_tag": "tracker names have no category",
    "rename_household": "household settings", "set_fund": "fund balance has no category",
    "setup": "initial setup, Owner/Partner only (always all)",
    "close": "months have no category", "reopen": "months have no category",
    "add_card": "cards", "put_card": "cards", "delete_card": "cards", "import_card_rows": "cards",
    "household_backup": "full SQLite file; export is Owner/Partner only (always all categories)",
    "ai_keys": "key list, export is Owner/Partner only", "ai_key_create": "key list",
    "ai_key_revoke": "key list",
    "create_invite": "membership", "cancel_invite": "membership", "set_role": "membership",
    "remove_member": "membership", "delete_household": "household", "transfer_owner": "household",
    "activity_log": "Owner/Partner only (log action), always all categories",
}


def test_every_route_is_classified():
    names = {n for _, _, n in api_routes()}
    assert SCOPED & set(EXEMPT) == set()
    assert names == SCOPED | set(EXEMPT), (names - SCOPED - set(EXEMPT), (SCOPED | set(EXEMPT)) - names)
    assert not (SCOPED - names)


def _uses_scope(dependant):
    for d in dependant.dependencies:
        if getattr(d.call, "uses_scope", False) or _uses_scope(d):
            return True
    return False


@pytest.mark.parametrize("method,path,name", [(m, p, n) for m, p, n in api_routes() if n in SCOPED])
def test_category_bearing_routes_declare_the_scope_dependency(method, path, name):
    route = next(r for r in main.app.routes if isinstance(r, APIRoute) and r.endpoint.__name__ == name)
    assert _uses_scope(route.dependant), f"{method} {path} ({name}) does not depend on visible_scope"


def test_the_scope_dependency_uses_the_one_helper(house, monkeypatch):
    calls = []
    real = roles.visible_categories

    def spy(conn, household, user):
        calls.append(user["id"] if isinstance(user, dict) else user)
        return real(conn, household, user)

    monkeypatch.setattr(roles, "visible_categories", spy)
    limit_max(house)
    house["c"]["member"].get("/api/state")
    assert house["ids"]["member"] in calls


# ------------------------------------------------------------------ every GET route, scoped Member

def get_urls(house):
    """Every GET route in the app, with a concrete URL, as a scoped Member sees it."""
    uid = house["ids"]["member"]
    ym = house["ym"]
    return {
        "config": "/api/config", "health": "/api/health", "verify": None, "forgot": None,
        "logout": None, "state": f"/api/state?ym={ym}", "fund": "/api/fund", "networth": "/api/networth",
        "vault_detail": "/api/vaults/2", "transactions": f"/api/transactions?ym={ym}",
        "transaction_totals": f"/api/transactions/totals?ym={ym}",
        "get_entry": f"/api/entries/{house['tx']['vis1']}",
        "get_move_other": f"/api/entries/{house['tx']['vismove_a']}/other",
        "category_history": "/api/history/1",
        "reports": f"/api/reports?start={house['prev']}&end={ym}",
        "report_places": f"/api/reports/places?start={house['prev']}&end={ym}",
        "report_place": f"/api/reports/place?d=VISIBLE_LUNCH&start={house['prev']}&end={ym}",
        "budget_check": "/api/budget-check?months=12", "get_cards": "/api/cards",
        "cards_summary": "/api/cards/summary", "bills": "/api/bills", "bills_due": f"/api/bills/due?ym={ym}",
        "income": "/api/income", "tags_with_totals": "/api/tags", "suggestions": "/api/suggestions",
        "frequent_categories": "/api/categories/frequent", "timezones": "/api/timezones",
        "member_scope_get": f"/api/household/members/{uid}/scope",
        "household": "/api/household", "me": "/api/me", "twofa_status": "/api/account/2fa",
        "debug_list": "/api/debug", "activity_log": "/api/activity", "ai_keys": "/api/ai-keys",
        "old_export_link": "/api/export.csv", "old_tag_export_link": "/api/tags/1/export.csv",
        "service_worker": "/sw.js", "manifest": "/manifest.webmanifest", "spa": "/",
        "invite_info": "/api/invite?token=nope", "display_summary": "/api/display/summary",
        "mcp_other": "/mcp",
    }


def test_every_get_route_is_covered_by_the_table(house):
    gets = {n for m, _, n in api_routes() if m == "GET"}
    assert set(get_urls(house)) >= gets


def test_every_get_route_as_a_scoped_member_shows_nothing_hidden(house):
    limit_max(house)
    urls = get_urls(house)
    gets = {n for m, _, n in api_routes() if m == "GET"}
    tested = 0
    for name in sorted(gets):
        assert name in urls and urls[name] is not None, f"GET route {name} has no URL in the table"
        r = house["c"]["member"].get(urls[name])
        assert r.status_code < 500, (name, r.status_code, r.text[:300])
        if name in ("config", "health", "spa", "service_worker", "manifest", "old_export_link",
                    "old_tag_export_link", "display_summary", "invite_info", "mcp_other", "activity_log", "ai_keys"):
            continue
        assert r.status_code == 200, (name, r.status_code, r.text[:300])
        body = r.text
        for marker in HIDDEN_MARKERS:
            assert marker not in body, f"{name} leaked {marker!r}"
        tested += 1
    assert tested >= 27


def test_state_as_scoped_member_lists_only_visible_categories(house):
    limit_max(house)
    st = house["c"]["member"].get(f"/api/state?ym={house['ym']}").json()
    assert [c["id"] for c in st["categories"]] == [1, 2]
    assert {c["name"] for c in st["summary"]["categories"]} == {"Food/Drink", "Misc"}
    assert st["household"]["fund_category_id"] is None       # the bucket is a hidden category
    assert st["category_tags"] == [{"id": 1, "name": "Everything", "icon": "letter", "sort": 1,
                                    "category_ids": [1, 2]}]
    assert all(not set(t["category_ids"]) - {1, 2} for t in st["category_tags"])
    # The emergency fund keeps only the visible transfers and adds only those to the estimate.
    f = house["c"]["member"].get("/api/fund").json()
    assert [t["description"] for t in f["transfers"]] == ["VISFUND"]
    assert f["logged"] == 1 and f["estimate"] == 50000 + 2500
    # A move half whose other half is hidden shows a description that names no hidden category.
    half = house["c"]["member"].get(f"/api/entries/{house['tx']['hidmove_vis']}").json()
    assert half["move_other"] is None and half["description"] == "Move Food/Drink → another category"
    assert "Groceries" not in json.dumps(half)


def test_state_as_scoped_viewer_is_filtered_too(house):
    limit_vic(house)
    st = house["c"]["viewer"].get(f"/api/state?ym={house['ym']}").json()
    assert [c["id"] for c in st["categories"]] == [1, 2]
    assert "HIDMART" not in json.dumps(st)


def test_empty_scope_sees_nothing_not_everything(house):
    set_scope(house, house["ids"]["member"], [])
    c = house["c"]["member"]
    ym = house["ym"]
    st = c.get(f"/api/state?ym={ym}").json()
    assert st["categories"] == [] and st["summary"]["categories"] == []
    s = st["summary"]
    assert (s["budgeted"], s["spent"], s["moved"], s["added"], s["left"], s["bank_total"]) == (0, 0, 0, 0, 0, 0)
    assert s["has_entries"] is False
    assert st["category_tags"] == []
    assert c.get(f"/api/transactions?ym={ym}").json() == []
    assert c.get(f"/api/transactions/totals?ym={ym}").json() == {"count": 0, "spent_cents": 0}
    assert c.get("/api/bills").json() == []
    assert c.get(f"/api/bills/due?ym={ym}").json()["due"] == []
    assert c.get("/api/suggestions").json() == []
    assert c.get("/api/categories/frequent").json() == {"spend": [], "add": []}
    assert c.get(f"/api/reports?start={house['prev']}&end={ym}").json()["rows"] == []
    assert c.get("/api/tags").json()[0]["total"] == 0
    f = c.get("/api/fund").json()
    assert f["transfers"] == [] and f["logged"] == 0 and f["estimate"] == 50000
    nw = c.get("/api/networth").json()
    assert {v["name"] for v in nw["vaults"] if not v.get("builtin")} == {"Savings"}


# ------------------------------------------------------------------ hidden ids are 404, never 403

def test_hidden_category_ids_return_404_on_every_route_that_takes_one(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    assert c.get("/api/history/3").status_code == 404
    assert c.get("/api/history/5").status_code == 404          # archived drops out of scope too
    assert c.get("/api/transactions?category_id=3&ym=" + ym).status_code == 404
    assert c.get("/api/transactions/totals?category_id=3&ym=" + ym).status_code == 404
    assert c.get(f"/api/entries/{house['tx']['hid']}").status_code == 404
    assert c.get(f"/api/entries/{house['tx']['record']}").status_code == 404
    # A move from a visible category into a hidden one hides its other half too.
    assert c.get(f"/api/entries/{house['tx']['hidmove_vis']}/other").status_code == 404
    assert c.get("/api/vaults/1").status_code == 404            # vault linked to a hidden category
    assert c.get("/api/vaults/2").status_code == 200
    assert c.get("/api/vaults/3").status_code == 200
    # Visible ids keep working.
    assert c.get("/api/history/1").status_code == 200
    assert c.get(f"/api/transactions?category_id=1&ym={ym}").status_code == 200
    assert c.get(f"/api/entries/{house['tx']['vis1']}").status_code == 200
    assert c.get(f"/api/entries/{house['tx']['vismove_a']}/other").status_code == 200


def test_hidden_and_missing_entries_look_identical_on_edit_and_delete(house):
    """A hidden entry and a missing one give the same 404, so a scoped Member can't count hidden ids."""
    limit_max(house)
    c = house["c"]["member"]
    hidden, missing = house["tx"]["hid"], 999999
    for method, body in (("PATCH", {"description": "x"}), ("DELETE", None)):
        kw = {"headers": H}
        if body is not None:
            kw["json"] = body
        a, b = c.request(method, f"/api/entries/{hidden}", **kw), c.request(method, f"/api/entries/{missing}", **kw)
        assert a.status_code == b.status_code == 404, (method, a.text, b.text)
        assert a.json() == b.json() == {"detail": "That entry no longer exists"}
    # A tracking record has no category, so it looks missing too.
    a = c.patch(f"/api/entries/{house['tx']['record']}", headers=H, json={"notes": "x"})
    b = c.patch(f"/api/entries/{missing}", headers=H, json={"notes": "x"})
    assert a.status_code == b.status_code == 404 and a.json() == b.json()


def test_hidden_and_missing_bills_look_identical_on_log_and_skip(house, monkeypatch):
    """Hidden and missing bills answer the same 404 on log and skip (no existence oracle)."""
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    body = {"ym": ym, "amount_cents": 1000}
    a, b = c.post("/api/bills/10/log", headers=H, json=body), c.post("/api/bills/999999/log", headers=H, json=body)
    assert a.status_code == b.status_code == 404 and a.json() == b.json()
    # Skip needs a managing role, so give the Owner a scope too.
    monkeypatch.setattr(roles, "visible_categories", lambda conn, hid, user: {1, 2})
    owner = house["c"]["owner"]
    for action, extra in (("skip", {"skip": True}), ("log", {})):
        a = owner.post(f"/api/bills/10/{action}", headers=H, json={**body, **extra})
        b = owner.post(f"/api/bills/999999/{action}", headers=H, json={**body, **extra})
        assert a.status_code == b.status_code == 404 and a.json() == b.json(), (action, a.text, b.text)


def test_move_other_never_names_a_hidden_category(house):
    limit_max(house)
    ym = house["ym"]
    rows = house["c"]["member"].get(f"/api/transactions?ym={ym}").json()
    visible_half = next(r for r in rows if r["move_id"] == house["tx"]["hidmove"] and r["category_id"] == 1)
    assert visible_half["move_other"] != "Groceries"
    both = [r for r in rows if r["move_id"] == house["tx"]["vismove"]]
    assert len(both) == 2 and {r["move_other"] for r in both} == {"Food/Drink", "Misc"}


# ------------------------------------------------------------------ writes respect the scope

DENIED = "You can only use the categories you were given."


def test_scoped_member_adds_spending_only_in_their_categories(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    base = {"ym": ym, "amount_cents": 500, "description": "snack"}
    r = c.post("/api/entries", headers=H, json={**base, "category_id": 3})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = c.post("/api/entries", headers=H, json={**base, "category_id": 999})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.post("/api/entries", headers=H, json={**base, "category_id": 1}).status_code == 200
    # A tracking-only record has no category, so it is outside the scope.
    r = c.post("/api/records", headers=H, json={"amount_cents": 100, "description": "points"})
    assert r.status_code == 403 and r.json()["detail"] == DENIED


def test_scoped_member_batch_is_all_or_nothing(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    before = c.get(f"/api/transactions/totals?ym={ym}").json()["count"]
    body = {"rows": [{"ym": ym, "category_id": 1, "amount_cents": 100, "description": "ok"},
                     {"ym": ym, "category_id": 4, "amount_cents": 200, "description": "hidden"}]}
    r = c.post("/api/entries/batch", headers=H, json=body)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.get(f"/api/transactions/totals?ym={ym}").json()["count"] == before
    body["rows"][1]["category_id"] = 2
    assert c.post("/api/entries/batch", headers=H, json=body).status_code == 200


def test_scoped_member_patch_and_delete_respect_scope(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    hid, vis = house["tx"]["hid"], house["tx"]["vis1"]
    # Hidden entries look missing, whether owned or not.
    r = c.patch(f"/api/entries/{hid}", headers=H, json={"description": "changed"})
    assert r.status_code == 404
    r = c.delete(f"/api/entries/{hid}", headers=H)
    assert r.status_code == 404
    # A record has no category and is hidden too.
    assert c.patch(f"/api/entries/{house['tx']['record']}", headers=H, json={"notes": "x"}).status_code == 404
    # Moving an owned visible entry into a hidden category is a denied write.
    r = c.patch(f"/api/entries/{vis}", headers=H, json={"category_id": 3})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.patch(f"/api/entries/{vis}", headers=H, json={"description": "lunch"}).status_code == 200
    assert c.patch(f"/api/entries/{vis}", headers=H, json={"category_id": 2}).status_code == 200
    # Still a Member: someone else's entry in a visible category is a role 403, not a scope error.
    r = c.patch(f"/api/entries/{house['tx']['vis2']}", headers=H, json={"description": "mine now"})
    assert r.status_code == 403 and r.json()["detail"] != DENIED
    assert c.delete(f"/api/entries/{vis}", headers=H).status_code == 200


def test_scoped_bill_logging_respects_scope(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    body = {"ym": ym, "amount_cents": 1000}
    assert c.post("/api/bills/10/log", headers=H, json=body).status_code == 404     # hidden bill
    assert c.post("/api/bills/12/log", headers=H, json=body).status_code == 404     # no category
    r = c.post("/api/bills/13/log", headers=H, json={**body, "category_id": 3})     # hidden override
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = c.post("/api/bills/11/log", headers=H, json={**body, "category_id": 3})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.post("/api/bills/13/log", headers=H, json=body).status_code == 200
    assert c.post("/api/bills/11/log", headers=H, json=body).status_code == 200   # visible bill and category
    assert {b["id"] for b in c.get("/api/bills").json()} == {11, 13}


def test_bill_paid_from_hidden_category_is_loggable_by_scoped_member(house):
    """A visible bill paid from a hidden category looks not logged to a scoped Member, so the log
    endpoint must let them log it instead of refusing with 'already logged'."""
    limit_max(house)
    owner, member = house["c"]["owner"], house["c"]["member"]
    ym = house["ym"]
    house["conn"].execute("UPDATE categories SET track='bill' WHERE id=2")
    # Owner logs visible bill 11 from hidden category 3, as the Log dialog's picker allows.
    r = owner.post("/api/bills/11/log", headers=H, json={"ym": ym, "amount_cents": 1000, "category_id": 3})
    assert r.status_code == 200, r.text
    hidden_tx = r.json()["id"]
    due = member.get(f"/api/bills/due?ym={ym}")
    bill = next(b for b in due.json()["due"] if b["id"] == 11)
    assert bill["logged"] is None and bill["skipped"] is False
    assert f'"tx_id":{hidden_tx}' not in due.text and f'"tx_id": {hidden_tx}' not in due.text
    cats = {c["id"]: c for c in member.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    assert cats[2]["status"] != "paid"       # the bill is not done until the member logs it
    # Max logs it into a visible category: the endpoint agrees with the due list.
    r = member.post("/api/bills/11/log", headers=H, json={"ym": ym, "amount_cents": 1000, "category_id": 2})
    assert r.status_code == 200, r.text
    visible_tx = r.json()["id"]
    assert visible_tx != hidden_tx
    bill = next(b for b in member.get(f"/api/bills/due?ym={ym}").json()["due"] if b["id"] == 11)
    assert bill["logged"]["tx_id"] == visible_tx and bill["logged"]["logged_cents"] == 1000
    # Now that the due list shows it logged, a second log is refused.
    r = member.post("/api/bills/11/log", headers=H, json={"ym": ym, "amount_cents": 1000, "category_id": 2})
    assert r.status_code == 400 and "already logged" in r.json()["detail"]
    cats = {c["id"]: c for c in member.get(f"/api/state?ym={ym}").json()["summary"]["categories"]}
    assert cats[2]["status"] == "paid"


def test_bill_logged_while_hidden_then_made_visible_is_loggable(house):
    """Logging a bill under a hidden category, then moving the bill to a visible category, must
    leave the due list and the log endpoint agreeing for a scoped Member."""
    limit_max(house)
    owner, member = house["c"]["owner"], house["c"]["member"]
    ym = house["ym"]
    r = owner.post("/api/bills/10/log", headers=H, json={"ym": ym, "amount_cents": 1000})
    assert r.status_code == 200, r.text
    r = owner.put("/api/bills/10", headers=H, json={"name": "Rent", "amount_cents": 100000,
                                                    "frequency": "monthly", "category_id": 2})
    assert r.status_code == 200, r.text
    bill = next(b for b in member.get(f"/api/bills/due?ym={ym}").json()["due"] if b["id"] == 10)
    assert bill["logged"] is None
    r = member.post("/api/bills/10/log", headers=H, json={"ym": ym, "amount_cents": 1000})
    assert r.status_code == 200, r.text
    bill = next(b for b in member.get(f"/api/bills/due?ym={ym}").json()["due"] if b["id"] == 10)
    assert bill["logged"] and bill["logged"]["logged_cents"] == 1000


def test_scoped_import_respects_scope(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    today = house["today"]
    row = {"date": today, "description": "coffee", "amount_cents": 450}
    # Matches only visible entries.
    checked = c.post("/api/import/check", headers=H, json={"rows": [{**row, "amount_cents": 12345}]}).json()
    assert checked[0]["duplicate_of"]["category"] == "Food/Drink"
    checked = c.post("/api/import/check", headers=H, json={"rows": [{**row, "amount_cents": 77777}]}).json()
    assert checked[0]["duplicate_of"] is None
    unmatched = c.post("/api/import/unmatched", headers=H,
                       json={"start": today, "end": today, "matched_ids": []}).json()
    assert all(r["description"] not in ("HIDMART", "HIDADD") for r in unmatched)
    before = c.get(f"/api/transactions/totals?ym={ym}").json()["count"]
    commit = {"rows": [{**row, "category_id": 1, "ym": ym, "amount_cents": 100},
                       {**row, "category_id": 3, "ym": ym, "amount_cents": 200}]}
    r = c.post("/api/import/commit", headers=H, json=commit)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.get(f"/api/transactions/totals?ym={ym}").json()["count"] == before
    commit["rows"][1]["category_id"] = 2
    assert c.post("/api/import/commit", headers=H, json=commit).status_code == 200
    assert c.get(f"/api/transactions/totals?ym={ym}").json()["count"] == before + 2


def test_scoped_member_moves_and_management_respect_scope(house, monkeypatch):
    """Moves, budgets, bills, vaults and category tags check the scope when a scoped person
    reaches them (only Owner/Partner hold those roles today, so give the Owner a scope)."""
    monkeypatch.setattr(roles, "visible_categories", lambda conn, hid, user: {1, 2})
    c = house["c"]["owner"]
    ym = house["ym"]
    r = c.post("/api/moves", headers=H, json={"ym": ym, "from_id": 1, "to_id": 3, "amount_cents": 100})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = c.post("/api/moves/split", headers=H, json={"ym": ym, "to_id": 1, "sources": [{"from_id": 3, "amount_cents": 100}]})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert c.post("/api/moves", headers=H, json={"ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 100}).status_code == 200
    assert c.put(f"/api/months/{ym}/budgets/3", headers=H, json={"amount_cents": 100}).status_code == 403
    assert c.post(f"/api/months/{ym}/assign", headers=H, json={"category_id": 3, "amount_cents": 100}).status_code == 403
    assert c.put(f"/api/months/{ym}/budgets/1", headers=H, json={"amount_cents": 100000}).status_code == 200
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 3}).status_code == 403
    assert c.post("/api/bills", headers=H, json={"name": "x", "amount_cents": 1, "frequency": "monthly",
                                                 "category_id": 3}).status_code == 403
    assert c.put("/api/bills/10", headers=H, json={"name": "Rent", "amount_cents": 100000, "frequency": "monthly",
                                                   "category_id": 3}).status_code == 404
    assert c.put("/api/bills/13", headers=H, json={"name": "x", "amount_cents": 1, "frequency": "monthly",
                                                   "category_id": 3}).status_code == 403
    assert c.delete("/api/bills/10", headers=H).status_code == 404
    assert c.post("/api/bills/10/skip", headers=H, json={"ym": ym}).status_code == 404
    assert c.post("/api/vaults", headers=H, json={"name": "v", "kind": "cash", "category_id": 3}).status_code == 403
    assert c.put("/api/vaults/1", headers=H, json={"name": "v", "kind": "cash"}).status_code == 404
    assert c.post("/api/vaults/1/balance", headers=H, json={"cents": 100}).status_code == 404
    assert c.delete("/api/vaults/1", headers=H).status_code == 404
    assert c.post("/api/category-tags", headers=H, json={"name": "t", "category_ids": [3]}).status_code == 403
    assert c.patch("/api/categories/3", headers=H, json={"name": "x"}).status_code == 404
    assert c.get("/api/state").status_code == 200
    assert [cat["id"] for cat in c.get("/api/state").json()["categories"]] == [1, 2]


def test_scoped_export_csv_is_filtered(house, monkeypatch):
    """Export is Owner/Partner only today, so widen the action to prove the CSV filter itself."""
    limit_max(house)
    monkeypatch.setitem(roles.ACTIONS, "export", frozenset({roles.OWNER, roles.PARTNER, roles.MEMBER}))
    c = house["c"]["member"]
    r = c.post("/api/export.csv", headers=H, json={"password": PW})
    assert r.status_code == 200, r.text
    body = r.text
    assert "VISIBLE_LUNCH" in body
    for marker in ("HIDMART", "HIDADD", "HIDREC", "Groceries", "Hidden Fun", "777.77"):
        assert marker not in body
    r = c.post("/api/tags/1/export.csv", headers=H, json={"password": PW})
    assert r.status_code == 200 and "VISIBLE_LUNCH" in r.text and "HIDMART" not in r.text
    # Owner (no scope) still gets everything.
    r = house["c"]["owner"].post("/api/export.csv", headers=H, json={"password": PW})
    assert r.status_code == 200 and "HIDMART" in r.text


# ------------------------------------------------------------------ totals are the visible sum

def _expected_totals(conn, ym, visible):
    tot = {"budgeted": 0, "spent": 0, "moved": 0, "added": 0, "left": 0, "bank_total": 0}
    for cid in visible:
        b = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM month_budgets WHERE ym=? AND category_id=?",
                         (ym, cid)).fetchone()[0]
        cur = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM transactions WHERE ym=? AND category_id=?",
                           (ym, cid)).fetchone()[0]
        spent = conn.execute("SELECT COALESCE(SUM(CASE WHEN kind='spend' THEN amount_cents END),0) FROM transactions "
                             "WHERE ym=? AND category_id=?", (ym, cid)).fetchone()[0]
        moved = -conn.execute("SELECT COALESCE(SUM(CASE WHEN kind='move' THEN amount_cents END),0) FROM transactions "
                              "WHERE ym=? AND category_id=?", (ym, cid)).fetchone()[0]
        added = -conn.execute("SELECT COALESCE(SUM(CASE WHEN kind='add' THEN amount_cents END),0) FROM transactions "
                              "WHERE ym=? AND category_id=?", (ym, cid)).fetchone()[0]
        all_b = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM month_budgets WHERE category_id=? AND ym<=?",
                             (cid, ym)).fetchone()[0]
        all_net = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM transactions WHERE category_id=? AND ym<=?",
                               (cid, ym)).fetchone()[0]
        tot["budgeted"] += b
        tot["spent"] += spent
        tot["moved"] += moved
        tot["added"] += added
        tot["left"] += b - cur
        tot["bank_total"] += all_b - all_net
    return tot


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(picked=st.frozensets(st.sampled_from([1, 2, 3, 4]), max_size=4))
def test_totals_match_the_sum_of_visible_categories(house, picked):
    visible = set(picked)
    set_scope(house, house["ids"]["member"], sorted(visible))
    ym = house["ym"]
    st = house["c"]["member"].get(f"/api/state?ym={ym}").json()
    s = st["summary"]
    assert {c["id"] for c in st["categories"]} == visible
    expected = _expected_totals(house["conn"], ym, visible)
    for k, v in expected.items():
        assert s[k] == v, k
    # The same sums as the visible category rows, never the household total.
    assert s["budgeted"] == sum(c["budget"] for c in s["categories"])
    assert s["spent"] == sum(c["spent"] for c in s["categories"])
    assert s["left"] == sum(c["left"] for c in s["categories"])
    assert s["bank_total"] == sum(c["balance"] for c in s["categories"])
    rep = house["c"]["member"].get(f"/api/reports?start={house['prev']}&end={ym}").json()
    assert {r["category_id"] for r in rep["rows"]} <= visible
    assert sum(r["spent"] for r in rep["rows"]) == sum(
        house["conn"].execute("SELECT COALESCE(SUM(amount_cents),0) FROM transactions WHERE kind='spend' "
                              "AND ym BETWEEN ? AND ? AND category_id=?",
                              (house["prev"], ym, cid)).fetchone()[0] for cid in visible)


# ------------------------------------------------------------------ AI connector and search

class MCP:
    def __init__(self, key):
        self.c, self.key, self.n = TestClient(main.app), key, 0

    def rpc(self, method, params=None):
        self.n += 1
        h = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {self.key}"}
        r = self.c.post("/mcp", json={"jsonrpc": "2.0", "id": self.n, "method": method,
                                      **({"params": params} if params is not None else {})}, headers=h)
        assert r.status_code == 200, r.text
        return r.json()

    def tool(self, name, **args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})["result"]
        if res["isError"]:
            return res["content"][0]["text"]
        return res["structuredContent"]


def test_ai_connector_cannot_leak_hidden_categories(house, monkeypatch):
    limit_max(house)
    monkeypatch.setitem(roles.ACTIONS, "export", frozenset({roles.OWNER, roles.PARTNER, roles.MEMBER}))
    r = house["c"]["member"].post("/api/ai-keys", headers=H, json={"name": "scoped key", "password": PW})
    assert r.status_code == 200, r.text
    m = MCP(r.json()["key"])
    ym = house["ym"]
    cats = m.tool("list_categories")
    assert [c["name"] for c in cats["categories"]] == ["Food/Drink", "Misc"]
    mo = m.tool("month_overview", month=ym)
    assert {c["name"] for c in mo["categories"]} == {"Food/Drink", "Misc"}
    text = json.dumps(mo)
    for marker in HIDDEN_MARKERS:
        assert marker not in text
    st = house["c"]["member"].get(f"/api/state?ym={ym}").json()["summary"]
    assert mo["budgeted"] == f"${st['budgeted'] / 100:,.2f}"
    assert mo["spent"] == f"${st['spent'] / 100:,.2f}"
    assert mo["bank_total"] == f"${st['bank_total'] / 100:,.2f}"
    # Search: hidden category name, description and amount return nothing.
    assert m.tool("search_entries", text="HIDMART")["matches"] == 0
    assert m.tool("search_entries", text="Groceries")["matches"] == 0
    assert m.tool("search_entries", text="Hidden Fun")["matches"] == 0
    err = m.tool("search_entries", category="Groceries")
    assert isinstance(err, str) and "No category called" in err
    res = m.tool("search_entries", category="Food/Drink")
    assert res["matches"] >= 1 and all(e["category"] == "Food/Drink" for e in res["entries"])
    assert "Groceries" not in json.dumps(res)
    # Moves never name the hidden other half.
    for e in m.tool("search_entries", kind="move")["entries"]:
        assert "Groceries" not in e["what"]
    assert "No category called" in m.tool("category_history", category="Groceries")
    assert m.tool("category_history", category="Food/Drink")["category"] == "Food/Drink"
    rep = m.tool("report", start_month=house["prev"], end_month=ym)
    assert {c["name"] for c in rep["categories"]} <= {"Food/Drink", "Misc"}
    for marker in HIDDEN_MARKERS:
        assert marker not in json.dumps(rep)
    bva = m.tool("budget_vs_actual", months=6, include_current_month=True)
    assert {c["name"] for c in bva["categories"]} <= {"Food/Drink", "Misc"}
    ef = m.tool("emergency_fund")
    assert {t["category"] for t in ef["transfers_since_entered"]} <= {"Food/Drink", "Misc"}
    assert "777.77" not in json.dumps(ef)
    bills_due = m.tool("bills_due", month=ym)
    assert {b["name"] for b in bills_due["bills"]} <= {"Food bill", "Fun bill"}
    trackers = m.tool("trackers")
    assert "777.77" not in json.dumps(trackers) and "HIDREC" not in json.dumps(trackers)


def test_http_search_and_suggestions_cannot_leak_hidden_categories(house):
    limit_max(house)
    c = house["c"]["member"]
    ym = house["ym"]
    assert c.get(f"/api/transactions?q=HIDMART&ym={ym}").json() == []
    assert c.get(f"/api/transactions?q=Groceries&ym={ym}").json() == []
    assert c.get(f"/api/transactions/totals?q=HIDMART&ym={ym}").json() == {"count": 0, "spent_cents": 0}
    assert c.get(f"/api/transactions/totals?q=Groceries&ym={ym}").json() == {"count": 0, "spent_cents": 0}
    assert c.get(f"/api/reports/place?d=HIDMART&start={house['prev']}&end={ym}").json() == []
    sugs = c.get("/api/suggestions").json()
    assert {s["description"] for s in sugs} <= {"VISIBLE_LUNCH", "OTHER_SHOP", "VISFUND", "VISADD"}
    assert {s["category_id"] for s in sugs} <= {1, 2}
    freq = c.get("/api/categories/frequent").json()
    assert set(freq["spend"] + freq["add"]) <= {1, 2} and 1 in freq["spend"]


def test_tags_totals_count_only_visible_entries(house):
    limit_max(house)
    tags = {t["name"]: t for t in house["c"]["member"].get("/api/tags").json()}
    assert tags["Tax"]["total"] == 12345          # only VISIBLE_LUNCH; HIDMART and the record are out
    assert tags["Trip"]["years"] == [] and tags["Trip"]["total"] == 0


# ------------------------------------------------------------------ scope changes and archiving

def test_archiving_a_category_removes_it_from_every_scope(house):
    limit_max(house)
    acct = accounts.open_accounts(house["data"])
    try:
        assert sorted(r[0] for r in acct.execute("SELECT category_id FROM member_scope WHERE user_id=?",
                                                 (house["ids"]["member"],))) == [1, 2]
    finally:
        acct.close()
    r = house["c"]["owner"].patch("/api/categories/2", headers=H, json={"archived": True})
    assert r.status_code == 200, r.text
    acct = accounts.open_accounts(house["data"])
    try:
        assert [r[0] for r in acct.execute("SELECT category_id FROM member_scope WHERE user_id=?",
                                           (house["ids"]["member"],))] == [1]
    finally:
        acct.close()
    st = house["c"]["member"].get("/api/state").json()
    assert [c["id"] for c in st["categories"]] == [1]
    # Bringing it back does not add it to the scope again.
    assert house["c"]["owner"].patch("/api/categories/2", headers=H, json={"archived": False}).status_code == 200
    st = house["c"]["member"].get("/api/state").json()
    assert [c["id"] for c in st["categories"]] == [1]
    # A new category is not added to anyone's scope either.
    r = house["c"]["owner"].post("/api/categories", headers=H, json={"name": "Pets"})
    new_id = r.json()["id"]
    assert new_id not in [c["id"] for c in house["c"]["member"].get("/api/state").json()["categories"]]


def test_deleting_a_category_drops_it_out_of_the_scope(house):
    limit_max(house)
    house["conn"].execute("DELETE FROM month_budgets WHERE category_id=2")
    house["conn"].execute("DELETE FROM transaction_tags WHERE transaction_id IN "
                          "(SELECT id FROM transactions WHERE category_id=2)")
    house["conn"].execute("DELETE FROM transactions WHERE category_id=2")
    house["conn"].execute("DELETE FROM bills WHERE category_id=2")
    house["conn"].execute("DELETE FROM category_tag_members WHERE category_id=2")
    house["conn"].execute("DELETE FROM vaults WHERE category_id=2")
    house["conn"].execute("DELETE FROM categories WHERE id=2")
    house["conn"].commit()
    st = house["c"]["member"].get("/api/state").json()
    assert [c["id"] for c in st["categories"]] == [1]


def test_owner_and_partner_always_see_everything(house):
    # Stale scope rows on an Owner/Partner never hide anything (the helper ignores them).
    acct = accounts.open_accounts(house["data"])
    acct.execute("UPDATE users SET scoped=1 WHERE id=?", (house["ids"]["owner"],))
    acct.execute("INSERT INTO member_scope(household_id, user_id, category_id) VALUES (?,?,?)",
                 (house["hid"], house["ids"]["owner"], 1))
    acct.close()
    st = house["c"]["owner"].get("/api/state").json()
    assert {c["id"] for c in st["categories"]} >= {1, 2, 3, 4}
    assert "Groceries" in {c["name"] for c in st["categories"]}
    # An unscoped Member sees every category.
    assert {c["id"] for c in house["c"]["member"].get("/api/state").json()["categories"]} >= {1, 2, 3, 4}


def test_fund_category_hidden_from_scope(house):
    limit_max(house)
    acct = accounts.open_accounts(house["data"])
    acct.execute("UPDATE households SET fund_category_id=3 WHERE id=?", (house["hid"],))
    acct.commit()
    assert house["c"]["member"].get("/api/state").json()["household"]["fund_category_id"] is None
    acct.execute("UPDATE households SET fund_category_id=1 WHERE id=?", (house["hid"],))
    acct.commit()
    assert house["c"]["member"].get("/api/state").json()["household"]["fund_category_id"] == 1
    acct.close()


def test_scoped_member_reading_another_scope_sees_only_their_own_ids(house):
    limit_max(house)
    set_scope(house, house["ids"]["mia"], [1, 3, 4])
    r = house["c"]["member"].get(f"/api/household/members/{house['ids']['mia']}/scope")
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": [1]}
    r = house["c"]["owner"].get(f"/api/household/members/{house['ids']['mia']}/scope")
    assert r.json() == {"all": False, "category_ids": [1, 3, 4]}


def test_two_tabs_narrowing_the_scope_filters_the_next_request(house):
    limit_max(house)
    member, owner = house["c"]["member"], house["c"]["owner"]
    assert len(member.get("/api/state").json()["categories"]) == 2
    assert owner.put(f"/api/household/members/{house['ids']['member']}/scope", headers=H,
                     json={"all": False, "category_ids": [1]}).status_code == 200
    st = member.get("/api/state").json()
    assert [c["id"] for c in st["categories"]] == [1]
    assert "HIDMART" not in json.dumps(st)
    # Narrow to nothing while the member keeps asking for the month view: never a 500, never all.
    results, errors = [], []

    def narrow():
        try:
            results.append(owner.put(f"/api/household/members/{house['ids']['member']}/scope", headers=H,
                                     json={"all": False, "category_ids": []}).status_code)
        except Exception as e:      # pragma: no cover
            errors.append(e)

    stop = threading.Event()

    def reader():
        try:
            while not stop.is_set():
                r = member.get("/api/state")
                if r.status_code != 200:
                    errors.append(r.status_code)
                elif "Groceries" in r.text:
                    errors.append("leak")
                results.append(r.json()["summary"]["budgeted"])
        except Exception as e:      # pragma: no cover
            errors.append(e)

    t = threading.Thread(target=reader)
    t.start()
    narrow()
    stop.set()
    t.join(10)
    assert not errors
    # Now that the scope is empty, the very next request sees nothing.
    st = member.get("/api/state").json()
    assert st["categories"] == [] and st["summary"]["budgeted"] == 0
    # Widening back applies at once too.
    assert owner.put(f"/api/household/members/{house['ids']['member']}/scope", headers=H,
                     json={"all": True}).status_code == 200
    assert {c["id"] for c in member.get("/api/state").json()["categories"]} >= {1, 2, 3, 4}


def test_display_key_summary_is_the_household_total(house):
    """A display key is a household key, not a person: it has no category scope."""
    from app.accounts import sha
    token = "bt_display_test_token"
    acct = accounts.open_accounts(house["data"])
    acct.execute("INSERT INTO display_keys(token_hash, household_id, name) VALUES (?,?,?)",
                 (sha(token), house["hid"], "hallway"))
    acct.commit()
    acct.close()
    limit_max(house)
    r = TestClient(main.app).get("/api/display/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    body = r.json()
    # The household total includes the hidden category's budget.
    assert body["budgeted"] == 6500.0
    assert "Groceries" not in json.dumps(body)


# ------------------------------------------------------------------ direct helpers

def test_scope_application_helpers():
    assert main._scope_of(None) is None
    assert main._scope_of({1}) == {1}
    assert main._scope_of(object()) is None        # a Depends sentinel from a direct call
    with pytest.raises(Exception):
        main._must_use({1}, 3)
    main._must_use(None, 3)
    main._must_use({1}, 1)
    with pytest.raises(Exception):
        main._must_see({1}, 3)
    main._must_see(None, 3)
    from app import scope as scope_rules
    assert scope_rules.condition("c.id", None) == ("1", [])
    assert scope_rules.condition("c.id", set()) == ("0", [])
    assert scope_rules.condition("c.id", {3, 1}) == ("c.id IN (?,?)", [1, 3])
    assert scope_rules.literal("c.id", {3, 1}) == "c.id IN (1,3)"
    assert scope_rules.literal("c.id", set()) == "0"
    assert scope_rules.sees(None, None)
    assert not scope_rules.sees({1}, None)
    assert scope_rules.sees({1}, None, uncategorised_ok=True)
    assert scope_rules.sees({1}, 1)
    assert not scope_rules.sees({1}, 2)


def test_category_tag_visible_checks_every_category(house):
    """A side-rail tag is usable by a scoped person only when all its categories are in scope."""
    conn = house["conn"]
    assert main._category_tag_visible(conn, 1, None) is True
    assert main._category_tag_visible(conn, 1, {1, 2, 3}) is True
    assert main._category_tag_visible(conn, 1, {1, 2}) is False       # one member hidden
    assert main._category_tag_visible(conn, 2, {3, 4}) is True
    assert main._category_tag_visible(conn, 999, {1, 2, 3}) is False  # unknown tag has no members
