"""The activity log write path: every mutating household route records one plain-words row.

Two layers are checked here. First, a hand-written table classifies every non-GET route of the API
as either a logged household change (with its action key) or deliberately not logged; a new route
that is missing from the table fails the test. Second, each logged route is exercised through the
HTTP API and must add exactly one row with the right action, actor, summary and category — and
nothing on a refusal, rollback or replayed Idempotency-Key. Hostile names, amounts and RTL text
must be stored verbatim as text.
"""
import datetime as dt
import re
import threading

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st

from app import accounts, activity, core, main
from tests.test_api import H, make_household, reset_app

PW = "correct horse battery"
POSITIONS = """Account Number,Investment Name,Symbol,Shares,Share Price,Total Value,
11223344,Vanguard Target Retirement 2055 Fund,VFFVX,1402.3,58.91,82609.49,
11223344,Vanguard Federal Money Market Fund,VMFXX,120.5,1.00,120.50,
"""

# Non-GET routes that record one activity row, by endpoint name -> action key.
LOGGED = {
    "rename_household": "household.rename",
    "set_fund": "fund.set",
    "set_fund_category": "fund.set",
    "create_invite": "household.invite",
    "cancel_invite": "household.invite_cancel",
    "set_role": "household.role",
    "member_scope_set": "household.scope",
    "remove_member": "household.remove",
    "transfer_owner": "household.transfer",
    "delete_household": "household.delete",
    "setup": "setup.done",
    "create_entry": "entry.add",
    "create_record": "entry.add",
    "create_batch": "entry.add",
    "patch_entry": "entry.edit",
    "remove_entry": "entry.delete",
    "create_move": "entry.move",
    "create_split_move": "entry.move",
    "import_commit": "entry.import",
    "close": "month.close",
    "reopen": "month.reopen",
    "set_budget": "month.budget",
    "assign": "month.assign",
    "add_card": "card.add",
    "put_card": "card.edit",
    "delete_card": "card.delete",
    "import_card_rows": "card.import",
    "add_category": "category.add",
    "edit_category": "category.edit",
    "add_bill": "bill.add",
    "edit_bill": "bill.edit",
    "delete_bill": "bill.delete",
    "log_bill": "bill.log",
    "skip_bill": "bill.skip",
    "add_income": "income.add",
    "edit_income": "income.edit",
    "delete_income": "income.delete",
    "add_tag": "tag.add",
    "edit_tag": "tag.edit",
    "delete_tag": "tag.delete",
    "add_category_tag": "category_tag.add",
    "edit_category_tag": "category_tag.edit",
    "delete_category_tag": "category_tag.delete",
    "add_vault": "vault.add",
    "edit_vault": "vault.edit",
    "delete_vault": "vault.delete",
    "set_vault_balance": "vault.balance",
    "import_positions": "vault.positions",
}

# Non-GET routes that deliberately record nothing, grouped by why (decision 0028).
NOT_LOGGED = {
    "import_check": "read-only statement check",
    "import_unmatched": "read-only statement check",
    "preview_positions": "read-only positions preview",
    "household_backup": "read-only download",
    "export_all": "read-only download",
    "tag_csv": "read-only download",
    "mcp": "read-only AI connector tools",
    "mcp_other": "405 for non-POST methods on /mcp",
    "ai_key_create": "personal account setting (AI connector key)",
    "ai_key_revoke": "personal account setting (AI connector key)",
    "edit_account": "personal account setting",
    "change_password": "personal account setting",
    "logout_others": "personal account setting",
    "logout": "sign-in / sign-out",
    "twofa_start": "personal account setting",
    "twofa_enable": "personal account setting",
    "twofa_new_codes": "personal account setting",
    "twofa_disable": "personal account setting",
    "debug_start": "personal debug recording",
    "debug_events": "personal debug recording",
    "debug_stop": "personal debug recording",
    "debug_extend": "personal debug recording",
    "debug_delete": "personal debug recording",
    "login": "sign-in / sign-out",
    "login_second_step": "sign-in / sign-out",
    "first_run": "sign-up before any household exists",
    "signup": "sign-up before any household exists",
    "verify": "sign-up / email confirmation",
    "forgot": "password reset",
    "reset": "password reset",
    "reset_check": "password reset check (read-only POST)",
    "join": "accepting an invite has no signed-in session",
}


# ------------------------------------------------------------------ shared helpers

def _api_routes():
    out = []
    for r in main.app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods):
                if m not in ("GET", "HEAD"):
                    out.append((m, r.path, r.endpoint.__name__))
    return out


def _rows(house):
    conn = main._households[house["hid"]]
    return [dict(r) for r in conn.execute("SELECT * FROM activity_log ORDER BY id")]


def _count(house):
    return len(_rows(house))


def _last(house):
    rows = _rows(house)
    return rows[-1] if rows else None


def _login(username, password=PW):
    c = TestClient(main.app)
    r = c.post("/api/login", headers=H, json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c


def _add(house, username, role, display_name=None):
    acct = accounts.open_accounts(house["data"])
    try:
        uid = acct.execute(
            "INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,?)",
            (username, display_name or username.title(), accounts.hash_password(PW), house["hid"], role)).lastrowid
    finally:
        acct.close()
    house["ids"][username] = uid
    return uid


@pytest.fixture
def house(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    monkeypatch.setattr(accounts, "send_email", lambda *a: None)
    monkeypatch.setattr(main, "_limited", lambda *a, **k: False)
    monkeypatch.setenv("BANKTAB_NO_PRICES", "1")
    hid, owner_id = make_household(tmp_path, "Home", "olive")
    c = _login("olive")
    st = c.get("/api/state")
    assert st.status_code == 200, st.text
    h = {"data": tmp_path, "hid": hid, "ids": {"olive": owner_id}, "c": {"olive": c},
         "ym": st.json()["summary"]["ym"]}
    yield h
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def _one(house, before, action, who="Olive"):
    rows = _rows(house)
    assert len(rows) == before + 1, rows[before:]
    row = rows[-1]
    assert row["action"] == action
    assert row["user_name"] == who
    return row


def _post_entry(house, client=None, **over):
    body = {"kind": "spend", "ym": house["ym"], "category_id": 1, "amount_cents": 1250, "description": "Coffee"}
    body.update(over)
    return (client or house["c"]["olive"]).post("/api/entries", headers=H, json=body)


def _add_entry(house, client=None, **over):
    r = _post_entry(house, client, **over)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _add_card(house):
    r = house["c"]["olive"].post("/api/cards", headers=H,
                                 json={"name": "Sapphire", "last4": "4821", "unit": "cash", "base_rate": 2,
                                       "point_cents": 1, "rates": []})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _add_bill(house, **over):
    body = {"name": "Rent", "amount_cents": 120000, "frequency": "monthly", "category_id": 1}
    body.update(over)
    r = house["c"]["olive"].post("/api/bills", headers=H, json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _add_tag(house, name="Trip"):
    r = house["c"]["olive"].post("/api/tags", headers=H, json={"name": name, "kind": "project"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _add_vault(house, **over):
    body = {"name": "Savings", "kind": "cash", "owner_id": None, "valued": "typed", "where_note": "", "category_id": None}
    body.update(over)
    r = house["c"]["olive"].post("/api/vaults", headers=H, json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ------------------------------------------------------------------ the money formatter

def test_money_formats_every_supported_currency_as_plain_text():
    assert main._money({"currency": "USD"}, 1250) == "$12.50"
    assert main._money({"currency": "EUR"}, 1250) == "€12.50"
    assert main._money({"currency": "GBP"}, 0) == "£0.00"
    assert main._money({"currency": "CHF"}, 1250) == "12.50 CHF"
    assert main._money({"currency": None}, 1250) == "$12.50"          # old rows with no currency
    assert main._money({"currency": "usd"}, 1250) == "$12.50"         # case-insensitive
    assert main._money({"currency": "USD"}, -1500) == "-$15.00"
    assert main._money({"currency": "CHF"}, -1500) == "-15.00 CHF"


@given(cents=st.integers(min_value=-10**10, max_value=10**10),
       code=st.sampled_from(["USD", "EUR", "GBP", "CHF", "SEK", "XYZ"]))
@settings(max_examples=60, deadline=None)
def test_money_never_contains_markup_and_keeps_the_value(cents, code):
    text = main._money({"currency": code}, cents)
    assert not any(ch in text for ch in "<>&\"'")
    amount = float(re.sub(r"[^0-9.]", "", text))
    assert abs(amount * 100 - abs(cents)) < 0.5
    assert (text.startswith("-") == (cents < 0 and cents != 0)) or abs(cents) < 0.5


def test_category_name_helper_falls_back_when_there_is_no_category():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE categories(id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO categories(id, name) VALUES (1, 'Bills')")
    assert main._cat_name(conn, None) == "a category"
    assert main._cat_name(conn, None, "a move") == "a move"
    assert main._cat_name(conn, 999) == "a category"
    assert main._cat_name(conn, 1) == "Bills"


# ------------------------------------------------------------------ the route table

def test_every_non_get_route_is_classified():
    names = {n for _, _, n in _api_routes()}
    assert names == set(LOGGED) | set(NOT_LOGGED), (
        sorted(names - set(LOGGED) - set(NOT_LOGGED)), sorted((set(LOGGED) | set(NOT_LOGGED)) - names))
    assert not (set(LOGGED) & set(NOT_LOGGED))


def test_action_keys_are_the_shared_list_and_all_are_used():
    assert set(LOGGED.values()) <= set(activity.ACTIONS)
    # Every key in the shared list has a route that writes it, except rollover: the app's automatic
    # month opening is not a route and is not logged as a person's change (decision 0028).
    assert set(LOGGED.values()) == set(activity.ACTIONS) - {"household.rollover"}


def test_automatic_month_opening_is_not_logged_as_a_persons_change(house):
    # The fixture opened the current month on its first request; that is the app's doing, not a change.
    assert _rows(house) == []


# ------------------------------------------------------------------ entries

def test_an_entry_logs_who_spent_what_where(house):
    n = _count(house)
    _add_entry(house)
    row = _one(house, n, "entry.add")
    assert row["summary"] == "spent $12.50 in Food/Drink"
    assert row["category_id"] == 1
    assert row["user_id"] == house["ids"]["olive"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row["at"])


def test_add_money_entry_says_added(house):
    n = _count(house)
    _add_entry(house, kind="add", amount_cents=5000)
    row = _one(house, n, "entry.add")
    assert row["summary"] == "added $50.00 to Food/Drink"
    assert row["category_id"] == 1


def test_amounts_use_the_household_currency(house):
    c = house["c"]["olive"]
    assert c.patch("/api/household", headers=H, json={"currency": "EUR"}).status_code == 200
    _add_entry(house, amount_cents=1250)
    assert _last(house)["summary"] == "spent €12.50 in Food/Drink"
    assert c.patch("/api/household", headers=H, json={"currency": "CHF"}).status_code == 200
    _add_entry(house, amount_cents=1250)
    assert _last(house)["summary"] == "spent 12.50 CHF in Food/Drink"


def test_a_huge_amount_is_plain_text_with_separators(house):
    _add_entry(house, amount_cents=10**10 - 1)
    assert _last(house)["summary"] == "spent $99,999,999.99 in Food/Drink"


def test_a_move_logs_both_categories(house):
    n = _count(house)
    r = house["c"]["olive"].post("/api/moves", headers=H,
                                 json={"ym": house["ym"], "from_id": 1, "to_id": 2, "amount_cents": 500})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.move")
    assert row["summary"] == "moved $5.00 from Food/Drink to Misc"
    assert row["category_id"] is None


def test_a_split_move_logs_one_row_with_every_source(house):
    house["c"]["olive"].post("/api/categories", headers=H, json={"name": "Gas"})
    conn = main._households[house["hid"]]
    gas = conn.execute("SELECT id FROM categories WHERE name='Gas'").fetchone()[0]
    n = _count(house)
    r = house["c"]["olive"].post("/api/moves/split", headers=H, json={
        "ym": house["ym"], "to_id": 2, "sources": [{"from_id": 1, "amount_cents": 300}, {"from_id": gas, "amount_cents": 200}]})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.move")
    assert row["summary"] == "moved $5.00 to Misc from Food/Drink, Gas"


def test_a_tracking_record_logs_its_signed_amount(house):
    _add_tag(house)
    n = _count(house)
    r = house["c"]["olive"].post("/api/records", headers=H,
                                 json={"amount_cents": -1500, "description": "paid back", "tag_ids": [1]})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.add")
    assert row["summary"] == "added a tracking record of -$15.00"
    assert row["category_id"] is None


def test_a_batch_logs_one_row_for_the_whole_save(house):
    n = _count(house)
    r = house["c"]["olive"].post("/api/entries/batch", headers=H, json={"rows": [
        {"ym": house["ym"], "category_id": 1, "amount_cents": 100},
        {"ym": house["ym"], "category_id": 2, "amount_cents": -250},
    ]})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.add")
    assert row["summary"] == "added 2 entries in one batch"


def test_a_batch_of_one_says_entry(house):
    r = house["c"]["olive"].post("/api/entries/batch", headers=H,
                                 json={"rows": [{"ym": house["ym"], "category_id": 1, "amount_cents": 100}]})
    assert r.status_code == 200
    assert _last(house)["summary"] == "added 1 entry in one batch"


def test_statement_import_logs_the_count_once(house):
    n = _count(house)
    r = house["c"]["olive"].post("/api/import/commit", headers=H, json={"rows": [
        {"date": f"{house['ym']}-02", "description": "Coffee", "amount_cents": 450, "category_id": 1, "ym": house["ym"]},
        {"date": f"{house['ym']}-03", "description": "Pay", "amount_cents": -5000, "category_id": 2, "ym": house["ym"]},
    ]})
    assert r.status_code == 200 and r.json() == {"added": 2}
    row = _one(house, n, "entry.import")
    assert row["summary"] == "imported 2 entries from a statement"
    assert row["category_id"] is None


def test_patch_entry_logs_edited_with_the_category(house):
    tid = _add_entry(house)
    n = _count(house)
    r = house["c"]["olive"].patch(f"/api/entries/{tid}", headers=H, json={"amount_cents": 2000})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.edit")
    assert row["summary"] == "edited an entry in Food/Drink"
    assert row["category_id"] == 1
    # Moving it to another category logs that category.
    r = house["c"]["olive"].patch(f"/api/entries/{tid}", headers=H, json={"category_id": 2})
    assert r.status_code == 200, r.text
    assert _last(house)["summary"] == "edited an entry in Misc"
    assert _last(house)["category_id"] == 2


def test_patch_a_move_and_a_record_use_their_own_words(house):
    mid = house["c"]["olive"].post("/api/moves", headers=H,
                                   json={"ym": house["ym"], "from_id": 1, "to_id": 2, "amount_cents": 500}).json()["move_id"]
    conn = main._households[house["hid"]]
    move_tx = conn.execute("SELECT id FROM transactions WHERE move_id=?", (mid,)).fetchone()[0]
    n = _count(house)
    assert house["c"]["olive"].patch(f"/api/entries/{move_tx}", headers=H, json={"amount_cents": 600}).status_code == 200
    assert _one(house, n, "entry.edit")["summary"] == "edited a move"
    tag = _add_tag(house)
    rec = house["c"]["olive"].post("/api/records", headers=H,
                                   json={"amount_cents": 500, "description": "x", "tag_ids": [tag]}).json()["id"]
    n = _count(house)
    assert house["c"]["olive"].patch(f"/api/entries/{rec}", headers=H, json={"description": "y"}).status_code == 200
    assert _one(house, n, "entry.edit")["summary"] == "edited a tracking record"


def test_delete_entry_logs_deleted(house):
    tid = _add_entry(house)
    n = _count(house)
    assert house["c"]["olive"].delete(f"/api/entries/{tid}", headers=H).status_code == 200
    row = _one(house, n, "entry.delete")
    assert row["summary"] == "deleted an entry in Food/Drink"
    assert row["category_id"] == 1


def test_delete_a_move_logs_deleted_a_move(house):
    mid = house["c"]["olive"].post("/api/moves", headers=H,
                                   json={"ym": house["ym"], "from_id": 1, "to_id": 2, "amount_cents": 500}).json()["move_id"]
    conn = main._households[house["hid"]]
    move_tx = conn.execute("SELECT id FROM transactions WHERE move_id=?", (mid,)).fetchone()[0]
    n = _count(house)
    assert house["c"]["olive"].delete(f"/api/entries/{move_tx}", headers=H).status_code == 200
    assert _one(house, n, "entry.delete")["summary"] == "deleted a move"
    # Both halves of the move went; nothing else was logged.
    assert conn.execute("SELECT count(*) FROM transactions WHERE move_id=?", (mid,)).fetchone()[0] == 0


# ------------------------------------------------------------------ months and budgets

def test_close_and_reopen_log_the_month_name(house):
    ym = house["ym"]
    month_name = dt.date(int(ym[:4]), int(ym[5:7]), 1).strftime("%B %Y")
    n = _count(house)
    assert house["c"]["olive"].post(f"/api/months/{ym}/close", headers=H).status_code == 200
    row = _one(house, n, "month.close")
    assert row["summary"] == f"closed {month_name}"
    n = _count(house)
    assert house["c"]["olive"].post(f"/api/months/{ym}/reopen", headers=H).status_code == 200
    row = _one(house, n, "month.reopen")
    assert row["summary"] == f"reopened {month_name}"


def test_budget_and_assign_log_the_amount_and_category(house):
    ym = house["ym"]
    month_name = dt.date(int(ym[:4]), int(ym[5:7]), 1).strftime("%B %Y")
    n = _count(house)
    r = house["c"]["olive"].put(f"/api/months/{ym}/budgets/1", headers=H, json={"amount_cents": 125000})
    assert r.status_code == 200, r.text
    row = _one(house, n, "month.budget")
    assert row["summary"] == f"set the {month_name} budget for Food/Drink to $1,250.00"
    assert row["category_id"] == 1
    n = _count(house)
    r = house["c"]["olive"].post(f"/api/months/{ym}/assign", headers=H, json={"category_id": 1, "amount_cents": 10000})
    assert r.status_code == 200, r.text
    row = _one(house, n, "month.assign")
    assert row["summary"] == f"gave Food/Drink $100.00 from Left to assign in {month_name}"
    assert row["category_id"] == 1


def test_closed_month_and_assign_over_income_leave_no_row(house):
    ym = house["ym"]
    assert house["c"]["olive"].post(f"/api/months/{ym}/close", headers=H).status_code == 200
    n = _count(house)
    assert _post_entry(house).status_code == 400
    assert _count(house) == n
    assert house["c"]["olive"].post(f"/api/months/{ym}/close", headers=H).status_code == 400
    assert _count(house) == n
    assert house["c"]["olive"].post(f"/api/months/{ym}/reopen", headers=H).status_code == 200
    n = _count(house)
    r = house["c"]["olive"].post(f"/api/months/{ym}/assign", headers=H, json={"category_id": 1, "amount_cents": 99_000_000})
    assert r.status_code == 400
    assert _count(house) == n


# ------------------------------------------------------------------ cards

def test_card_add_edit_and_delete_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    cid = _add_card(house)
    assert _one(house, n, "card.add")["summary"] == "added a card called Sapphire"
    n = _count(house)
    r = c.put(f"/api/cards/{cid}", headers=H, json={"name": "Chase Sapphire", "last4": "4821", "unit": "cash",
                                                      "base_rate": 3, "point_cents": 1, "rates": []})
    assert r.status_code == 200, r.text
    assert _one(house, n, "card.edit")["summary"] == "renamed card Sapphire to Chase Sapphire"
    n = _count(house)
    r = c.put(f"/api/cards/{cid}", headers=H, json={"name": "Chase Sapphire", "last4": "4821", "unit": "cash",
                                                     "base_rate": 4, "point_cents": 1, "rates": []})
    assert r.status_code == 200
    assert _one(house, n, "card.edit")["summary"] == "edited card Chase Sapphire"
    n = _count(house)
    assert c.delete(f"/api/cards/{cid}", headers=H).status_code == 200
    assert _one(house, n, "card.delete")["summary"] == "deleted card Chase Sapphire"


def test_removing_only_card_purchases_says_so(house):
    cid = _add_card(house)
    r = house["c"]["olive"].post("/api/cards/import", headers=H, json={"rows": [
        {"card_id": cid, "date": "2026-12-01", "description": "Coffee", "bank_category": "Dining", "amount_cents": 500}]})
    assert r.status_code == 200
    n = _count(house)
    assert house["c"]["olive"].delete(f"/api/cards/{cid}?purchases_only=true", headers=H).status_code == 200
    assert _one(house, n, "card.delete")["summary"] == "removed the imported purchases from card Sapphire"


def test_card_import_logs_the_added_count(house):
    cid = _add_card(house)
    n = _count(house)
    r = house["c"]["olive"].post("/api/cards/import", headers=H, json={"rows": [
        {"card_id": cid, "date": "2026-12-01", "description": "Coffee", "bank_category": "Dining", "amount_cents": 500},
        {"card_id": cid, "date": "2026-12-02", "description": "Lunch", "bank_category": "Dining", "amount_cents": 900},
    ]})
    assert r.status_code == 200 and r.json()["added"] == 2
    row = _one(house, n, "card.import")
    assert row["summary"] == "imported 2 card purchases"


def test_unknown_card_errors_leave_no_row(house):
    n = _count(house)
    c = house["c"]["olive"]
    assert c.put("/api/cards/999999", headers=H, json={"name": "X", "unit": "cash", "base_rate": 1,
                                                       "point_cents": 1, "rates": []}).status_code == 400
    assert c.delete("/api/cards/999999", headers=H).status_code == 404
    assert _count(house) == n


def test_a_card_import_of_nothing_new_says_zero(house):
    cid = _add_card(house)
    body = {"rows": [{"card_id": cid, "date": "2026-12-01", "description": "Coffee",
                      "bank_category": "Dining", "amount_cents": 500}]}
    assert house["c"]["olive"].post("/api/cards/import", headers=H, json=body).status_code == 200
    assert house["c"]["olive"].post("/api/cards/import", headers=H, json=body).status_code == 200
    assert _last(house)["summary"] == "imported 0 card purchases"


# ------------------------------------------------------------------ categories

def test_category_add_rename_retire_and_edit_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    cid = c.post("/api/categories", headers=H, json={"name": "Groceries"}).json()["id"]
    row = _one(house, n, "category.add")
    assert row["summary"] == "added category Groceries" and row["category_id"] == cid
    n = _count(house)
    assert c.patch(f"/api/categories/{cid}", headers=H, json={"name": "Food"}).status_code == 200
    row = _one(house, n, "category.edit")
    assert row["summary"] == "renamed category Groceries to Food" and row["category_id"] == cid
    n = _count(house)
    assert c.patch(f"/api/categories/{cid}", headers=H, json={"archived": True}).status_code == 200
    assert _one(house, n, "category.edit")["summary"] == "retired category Food"
    n = _count(house)
    assert c.patch(f"/api/categories/{cid}", headers=H, json={"archived": False}).status_code == 200
    assert _one(house, n, "category.edit")["summary"] == "brought back category Food"
    n = _count(house)
    assert c.patch(f"/api/categories/{cid}", headers=H, json={"default_budget_cents": 5000}).status_code == 200
    assert _one(house, n, "category.edit")["summary"] == "edited category Food"
    n = _count(house)
    assert c.patch(f"/api/categories/{cid}", headers=H, json={"name": "Food & Drink", "archived": True}).status_code == 200
    assert _one(house, n, "category.edit")["summary"] == "renamed category Food to Food & Drink; retired category Food & Drink"


def test_category_errors_leave_no_row(house):
    c = house["c"]["olive"]
    n = _count(house)
    assert c.post("/api/categories", headers=H, json={"name": "Misc"}).status_code == 400
    assert c.post("/api/categories", headers=H, json={"name": "   "}).status_code == 400
    assert c.patch("/api/categories/999999", headers=H, json={"name": "X"}).status_code == 404
    assert c.patch("/api/categories/1", headers=H, json={"name": "Misc"}).status_code == 400
    assert _count(house) == n


# ------------------------------------------------------------------ bills, income, trackers

def test_bill_routes_log_with_amount_and_name(house):
    c = house["c"]["olive"]
    n = _count(house)
    bid = _add_bill(house)
    row = _one(house, n, "bill.add")
    assert row["summary"] == "added bill Rent for $1,200.00" and row["category_id"] == 1
    n = _count(house)
    r = c.put(f"/api/bills/{bid}", headers=H, json={"name": "Rent", "amount_cents": 130000, "frequency": "monthly",
                                                    "category_id": 1})
    assert r.status_code == 200
    assert _one(house, n, "bill.edit")["summary"] == "edited bill Rent"
    n = _count(house)
    r = c.put(f"/api/bills/{bid}", headers=H, json={"name": "Housing", "amount_cents": 130000, "frequency": "monthly",
                                                    "category_id": 1})
    assert r.status_code == 200
    assert _one(house, n, "bill.edit")["summary"] == "renamed bill Rent to Housing"
    n = _count(house)
    r = c.post(f"/api/bills/{bid}/skip", headers=H, json={"ym": house["ym"], "skip": True})
    assert r.status_code == 200
    assert _one(house, n, "bill.skip")["summary"].startswith("skipped bill Housing for ")
    n = _count(house)
    r = c.post(f"/api/bills/{bid}/skip", headers=H, json={"ym": house["ym"], "skip": False})
    assert r.status_code == 200
    assert _one(house, n, "bill.skip")["summary"].startswith("put bill Housing back on the list for ")
    n = _count(house)
    r = c.post(f"/api/bills/{bid}/log", headers=H, json={"ym": house["ym"], "amount_cents": 130000})
    assert r.status_code == 200, r.text
    row = _one(house, n, "bill.log")
    assert row["summary"].startswith("logged bill Housing for $1,300.00 in ") and row["category_id"] == 1
    n = _count(house)
    assert c.delete(f"/api/bills/{bid}", headers=H).status_code == 200
    row = _one(house, n, "bill.delete")
    assert row["summary"] == "deleted bill Housing" and row["category_id"] == 1


def test_bill_errors_leave_no_row(house):
    c = house["c"]["olive"]
    bid = _add_bill(house)
    n = _count(house)
    # logged twice in one month
    assert c.post(f"/api/bills/{bid}/log", headers=H, json={"ym": house["ym"], "amount_cents": 100}).status_code == 200
    n = _count(house)
    assert c.post(f"/api/bills/{bid}/log", headers=H, json={"ym": house["ym"], "amount_cents": 100}).status_code == 400
    assert c.post(f"/api/bills/{bid}/skip", headers=H, json={"ym": "2026-1"}).status_code == 400
    assert c.put("/api/bills/999999", headers=H, json={"name": "X", "amount_cents": 1, "frequency": "monthly"}).status_code == 404
    assert c.delete("/api/bills/999999", headers=H).status_code == 404
    assert c.post("/api/bills/999999/skip", headers=H, json={"ym": house["ym"]}).status_code == 404
    assert _count(house) == n


def test_income_routes_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    iid = c.post("/api/income", headers=H, json={"name": "Bonus", "amount_cents": 50000}).json()["id"]
    assert _one(house, n, "income.add")["summary"] == "added income Bonus of $500.00"
    n = _count(house)
    assert c.put(f"/api/income/{iid}", headers=H, json={"name": "Bonus pay", "amount_cents": 50000}).status_code == 200
    assert _one(house, n, "income.edit")["summary"] == "renamed income Bonus to Bonus pay"
    n = _count(house)
    assert c.put(f"/api/income/{iid}", headers=H, json={"name": "Bonus pay", "amount_cents": 60000}).status_code == 200
    assert _one(house, n, "income.edit")["summary"] == "edited income Bonus pay"
    n = _count(house)
    assert c.delete(f"/api/income/{iid}", headers=H).status_code == 200
    assert _one(house, n, "income.delete")["summary"] == "deleted income Bonus pay"
    n = _count(house)
    assert c.put("/api/income/999999", headers=H, json={"name": "X", "amount_cents": 1}).status_code == 404
    assert c.delete("/api/income/999999", headers=H).status_code == 404
    assert _count(house) == n


def test_tracker_routes_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    tid = _add_tag(house)
    assert _one(house, n, "tag.add")["summary"] == "added tracker Trip"
    n = _count(house)
    assert c.put(f"/api/tags/{tid}", headers=H, json={"name": "Trips", "kind": "project"}).status_code == 200
    assert _one(house, n, "tag.edit")["summary"] == "renamed tracker Trip to Trips"
    n = _count(house)
    assert c.put(f"/api/tags/{tid}", headers=H, json={"name": "Trips", "kind": "project", "archived": True}).status_code == 200
    assert _one(house, n, "tag.edit")["summary"] == "retired tracker Trips"
    n = _count(house)
    assert c.put(f"/api/tags/{tid}", headers=H, json={"name": "Trips", "kind": "project", "archived": False}).status_code == 200
    assert _one(house, n, "tag.edit")["summary"] == "brought back tracker Trips"
    n = _count(house)
    assert c.put(f"/api/tags/{tid}", headers=H, json={"name": "Trips", "kind": "tax"}).status_code == 200
    assert _one(house, n, "tag.edit")["summary"] == "edited tracker Trips"
    n = _count(house)
    assert c.delete(f"/api/tags/{tid}", headers=H).status_code == 200
    assert _one(house, n, "tag.delete")["summary"] == "deleted tracker Trips"
    n = _count(house)
    assert c.put("/api/tags/999999", headers=H, json={"name": "X"}).status_code == 404
    assert c.delete("/api/tags/999999", headers=H).status_code == 404
    assert _count(house) == n


def test_category_tag_routes_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    tid = c.post("/api/category-tags", headers=H, json={"name": "Fixed", "icon": "letter", "category_ids": [1]}).json()["id"]
    assert _one(house, n, "category_tag.add")["summary"] == "added category tag Fixed"
    n = _count(house)
    assert c.put(f"/api/category-tags/{tid}", headers=H,
                 json={"name": "Monthly bills", "icon": "coins", "category_ids": [1, 2]}).status_code == 200
    assert _one(house, n, "category_tag.edit")["summary"] == "renamed category tag Fixed to Monthly bills"
    n = _count(house)
    assert c.put(f"/api/category-tags/{tid}", headers=H,
                 json={"name": "Monthly bills", "icon": "house", "category_ids": [1]}).status_code == 200
    assert _one(house, n, "category_tag.edit")["summary"] == "edited category tag Monthly bills"
    n = _count(house)
    assert c.delete(f"/api/category-tags/{tid}", headers=H).status_code == 200
    assert _one(house, n, "category_tag.delete")["summary"] == "deleted category tag Monthly bills"
    n = _count(house)
    assert c.put("/api/category-tags/999999", headers=H, json={"name": "X"}).status_code == 404
    assert c.delete("/api/category-tags/999999", headers=H).status_code == 404
    assert _count(house) == n


# ------------------------------------------------------------------ vaults

def test_vault_routes_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    vid = _add_vault(house)
    assert _one(house, n, "vault.add")["summary"] == "added vault Savings"
    n = _count(house)
    r = c.put(f"/api/vaults/{vid}", headers=H, json={"name": "Rainy day", "kind": "cash", "owner_id": None,
                                                      "valued": "typed", "where_note": "", "category_id": None})
    assert r.status_code == 200
    assert _one(house, n, "vault.edit")["summary"] == "renamed vault Savings to Rainy day"
    n = _count(house)
    r = c.put(f"/api/vaults/{vid}", headers=H, json={"name": "Rainy day", "kind": "cash", "owner_id": None,
                                                      "valued": "typed", "where_note": "bank", "category_id": None})
    assert r.status_code == 200
    assert _one(house, n, "vault.edit")["summary"] == "edited vault Rainy day"
    n = _count(house)
    assert c.post(f"/api/vaults/{vid}/balance", headers=H, json={"cents": 50000}).status_code == 200
    assert _one(house, n, "vault.balance")["summary"] == "set the balance of Rainy day to $500.00"
    n = _count(house)
    assert c.delete(f"/api/vaults/{vid}", headers=H).status_code == 200
    assert _one(house, n, "vault.delete")["summary"] == "deleted vault Rainy day"


def test_vault_positions_import_logs_count_and_preview_logs_nothing(house):
    c = house["c"]["olive"]
    hid = _add_vault(house, name="Brokerage", kind="invest", valued="holdings")
    n = _count(house)
    assert c.post(f"/api/vaults/{hid}/positions/preview", headers=H, json={"csv": POSITIONS}).status_code == 200
    assert _count(house) == n
    r = c.post(f"/api/vaults/{hid}/positions", headers=H, json={"csv": POSITIONS})
    assert r.status_code == 200, r.text
    row = _one(house, n, "vault.positions")
    assert row["summary"] == "imported 2 holdings into Brokerage"
    n = _count(house)
    assert c.post(f"/api/vaults/{hid}/positions", headers=H, json={"csv": "garbage"}).status_code == 400
    assert c.post("/api/vaults/999999/balance", headers=H, json={"cents": 1}).status_code == 404
    assert c.delete("/api/vaults/999999", headers=H).status_code == 404
    assert _count(house) == n


# ------------------------------------------------------------------ household settings, invites, members

def test_household_settings_log_every_field_in_one_row(house):
    c = house["c"]["olive"]
    n = _count(house)
    r = c.patch("/api/household", headers=H, json={"name": "Our place", "buffer_cents": 25000, "timezone": "UTC"})
    assert r.status_code == 200, r.text
    row = _one(house, n, "household.rename")
    assert row["summary"] == "renamed the household to Our place; set the buffer to $250.00; changed the time zone to UTC"
    n = _count(house)
    r = c.patch("/api/household", headers=H, json={"buffer_cents": 0, "timezone": ""})
    assert r.status_code == 200, r.text
    assert _one(house, n, "household.rename")["summary"] == "turned the buffer off; set the time zone to the server's"
    # A refused value changes nothing and logs nothing.
    n = _count(house)
    assert c.patch("/api/household", headers=H, json={"currency": "JPY"}).status_code == 422
    assert c.patch("/api/household", headers=H, json={"timezone": "Mars/Olympus"}).status_code == 422
    assert _count(house) == n
    # An empty patch changes nothing.
    assert c.patch("/api/household", headers=H, json={}).status_code == 200
    assert _count(house) == n


def test_emergency_fund_settings_log(house):
    c = house["c"]["olive"]
    n = _count(house)
    assert c.patch("/api/household/fund", headers=H, json={"fund_cents": 123456}).status_code == 200
    assert _one(house, n, "fund.set")["summary"] == "set the emergency fund to $1,234.56"
    n = _count(house)
    assert c.patch("/api/household/fund", headers=H, json={"fund_cents": None}).status_code == 200
    assert _one(house, n, "fund.set")["summary"] == "cleared the emergency fund balance"
    n = _count(house)
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 2}).status_code == 200
    row = _one(house, n, "fund.set")
    assert row["summary"] == "chose Misc as the category that holds money for the emergency fund"
    assert row["category_id"] is None
    n = _count(house)
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 0}).status_code == 200
    assert _one(house, n, "fund.set")["summary"] == "stopped using a category for the emergency fund"
    n = _count(house)
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 999999}).status_code == 404
    assert _count(house) == n


def test_invites_are_logged_without_emails_or_tokens(house):
    c = house["c"]["olive"]
    n = _count(house)
    r = c.post("/api/household/invites", headers=H, json={"email": "friend@example.com", "role": "member", "password": PW})
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    row = _one(house, n, "household.invite")
    assert row["summary"] == "created an invite for a Member"
    assert "friend@example.com" not in row["summary"]
    assert link not in row["summary"] and link.rsplit("token=", 1)[-1] not in row["summary"]
    invites = c.get("/api/household").json()["invites"]
    assert len(invites) == 1
    n = _count(house)
    assert c.delete(f"/api/household/invites/{invites[0]['id']}", headers=H).status_code == 200
    assert _one(house, n, "household.invite_cancel")["summary"] == "cancelled an invite"
    # Cancelling one that's already gone is a no-op: no row.
    n = _count(house)
    assert c.delete(f"/api/household/invites/{invites[0]['id']}", headers=H).status_code == 200
    assert _count(house) == n
    # A Partner may not hand out the Owner role, so nothing is logged.
    n = _count(house)
    assert c.post("/api/household/invites", headers=H, json={"role": "owner", "password": PW}).status_code == 403
    assert _count(house) == n


def test_role_change_logs_old_and_new_role(house):
    c = house["c"]["olive"]
    max_id = _add(house, "max", "member")
    n = _count(house)
    r = c.patch(f"/api/household/members/{max_id}", headers=H, json={"role": "partner", "password": PW})
    assert r.status_code == 200, r.text
    row = _one(house, n, "household.role")
    assert row["summary"] == "changed Max from Member to Partner"
    n = _count(house)
    r = c.patch(f"/api/household/members/{max_id}", headers=H, json={"role": "viewer"})
    assert r.status_code == 200, r.text
    assert _one(house, n, "household.role")["summary"] == "changed Max from Partner to Viewer"
    # Can't change your own role; a refusal logs nothing.
    n = _count(house)
    assert c.patch(f"/api/household/members/{house['ids']['olive']}", headers=H, json={"role": "viewer"}).status_code == 403
    assert c.patch("/api/household/members/999999", headers=H, json={"role": "viewer"}).status_code == 404
    assert _count(house) == n


def test_removing_a_member_logs_their_name(house):
    c = house["c"]["olive"]
    max_id = _add(house, "max", "member")
    n = _count(house)
    assert c.delete(f"/api/household/members/{max_id}", headers=H).status_code == 200
    assert _one(house, n, "household.remove")["summary"] == "removed Max from the household"
    n = _count(house)
    assert c.delete(f"/api/household/members/{max_id}", headers=H).status_code == 404
    assert c.delete(f"/api/household/members/{house['ids']['olive']}", headers=H).status_code == 400
    assert _count(house) == n


def test_ownership_transfer_logs_the_new_owner(house):
    c = house["c"]["olive"]
    pat_id = _add(house, "pat", "partner")
    n = _count(house)
    r = c.post("/api/household/transfer", headers=H, json={"user_id": pat_id, "password": PW})
    assert r.status_code == 200, r.text
    assert _one(house, n, "household.transfer")["summary"] == "handed ownership of the household to Pat"
    # A failed transfer (wrong password, or a stranger) logs nothing.
    n = _count(house)
    assert c.post("/api/household/transfer", headers=H, json={"user_id": 999999, "password": PW}).status_code == 403
    assert _count(house) == n


def test_deleting_the_household_records_the_last_row_before_the_file_goes(house, monkeypatch):
    calls = []
    real = activity.record

    def spy(conn, user, action, summary, **kw):
        calls.append((action, summary))
        return real(conn, user, action, summary, **kw)

    monkeypatch.setattr(activity, "record", spy)
    r = house["c"]["olive"].post("/api/household/delete", headers=H, json={"password": PW})
    assert r.status_code == 200, r.text
    assert ("household.delete", "deleted the household") in calls
    assert not accounts.household_path(house["data"], house["hid"]).exists()
    assert house["c"]["olive"].get("/api/state").status_code == 401


# ------------------------------------------------------------------ setup

def test_setup_logs_once_with_the_category_count(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    monkeypatch.setattr(accounts, "send_email", lambda *a: None)
    acct = accounts.open_accounts(tmp_path)
    hid = accounts.create_household(acct, tmp_path, "New place", setup_done=False)
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,'owner')",
                 ("nora", "Nora", accounts.hash_password(PW), hid))
    acct.close()
    c = _login("nora")
    h = {"data": tmp_path, "hid": hid, "ids": {}, "c": {"nora": c}}
    try:
        r = c.post("/api/setup", headers=H, json={"categories": [
            {"name": "Food", "budget_cents": 40000}, {"name": "Rent", "budget_cents": 120000}], "income_cents": 500000})
        assert r.status_code == 200, r.text
        rows = _rows(h)
        assert [(x["action"], x["summary"], x["user_name"]) for x in rows] == [
            ("setup.done", "set up the budget with 2 categories", "Nora")]
        n = len(rows)
        assert c.post("/api/setup", headers=H, json={"categories": []}).status_code == 400
        assert len(_rows(h)) == n
    finally:
        for conn in list(main._households.values()) + [main._acct]:
            if conn:
                conn.close()


# ------------------------------------------------------------------ actors, roles and isolation

def test_the_actor_is_whoever_was_signed_in(house):
    pat_id = _add(house, "pat", "partner")
    pat = _login("pat")
    n = _count(house)
    _add_entry(house, client=pat, description="from pat")
    row = _one(house, n, "entry.add", who="Pat")
    assert row["user_id"] == pat_id
    # A Partner's household setting change is credited to them too.
    n = _count(house)
    assert pat.patch("/api/household", headers=H, json={"name": "Pat's home"}).status_code == 200
    row = _one(house, n, "household.rename", who="Pat")
    assert row["user_id"] == pat_id


def test_a_member_logs_their_own_entry_but_not_someone_elses(house):
    _add(house, "max", "member")
    max_id = house["ids"]["max"]
    maxc = _login("max")
    n = _count(house)
    tid = _add_entry(house, client=maxc, description="max's coffee")
    row = _one(house, n, "entry.add", who="Max")
    assert row["user_id"] == max_id
    n = _count(house)
    assert maxc.patch(f"/api/entries/{tid}", headers=H, json={"amount_cents": 900}).status_code == 200
    assert _one(house, n, "entry.edit", who="Max")["summary"] == "edited an entry in Food/Drink"
    # Someone else's entry: refused, nothing logged.
    olive_tid = _add_entry(house, description="olive's coffee")
    n = _count(house)
    assert maxc.patch(f"/api/entries/{olive_tid}", headers=H, json={"amount_cents": 900}).status_code == 403
    assert maxc.delete(f"/api/entries/{olive_tid}", headers=H).status_code == 403
    assert _count(house) == n


def test_viewers_and_signed_out_requests_write_nothing(house):
    _add(house, "vic", "viewer")
    vic = _login("vic")
    n = _count(house)
    assert _post_entry(house, client=vic).status_code == 403
    assert vic.patch("/api/household", headers=H, json={"name": "Nope"}).status_code == 403
    assert vic.post("/api/categories", headers=H, json={"name": "Nope"}).status_code == 403
    assert _count(house) == n
    anon = TestClient(main.app)
    assert anon.post("/api/entries", headers=H, json={"ym": house["ym"], "category_id": 1, "amount_cents": 100}).status_code == 401
    assert _count(house) == n


def test_rows_go_only_to_the_households_own_log(house):
    _add_entry(house, description="home coffee")
    hid2, owner2 = make_household(house["data"], "Other", "otto")
    other = _login("otto")
    assert other.get("/api/activity").json()["items"] == []
    assert other.post("/api/entries", headers=H,
                      json={"ym": house["ym"], "category_id": 1, "amount_cents": 999}).status_code == 200
    conn = accounts.open_household(house["data"], hid2)
    try:
        other_rows = [dict(r) for r in conn.execute("SELECT * FROM activity_log ORDER BY id")]
    finally:
        conn.close()
    assert [r["summary"] for r in other_rows] == ["spent $9.99 in Food/Drink"]
    assert [r["summary"] for r in other.get("/api/activity").json()["items"]] == ["spent $9.99 in Food/Drink"]
    assert [r["summary"] for r in _rows(house)] == ["spent $12.50 in Food/Drink"]


# ------------------------------------------------------------------ idempotency, retries and concurrency

def test_replaying_an_idempotency_key_logs_only_once(house):
    c = house["c"]["olive"]
    ym = house["ym"]
    cases = [
        ("/api/entries", {"ym": ym, "category_id": 1, "amount_cents": 100}),
        ("/api/moves", {"ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 100}),
        ("/api/moves/split", {"ym": ym, "to_id": 2, "sources": [{"from_id": 1, "amount_cents": 100}]}),
        ("/api/entries/batch", {"rows": [{"ym": ym, "category_id": 1, "amount_cents": 100}]}),
        ("/api/import/commit", {"rows": [{"date": f"{ym}-02", "description": "x", "amount_cents": 100,
                                          "category_id": 1, "ym": ym}]}),
    ]
    for i, (path, body) in enumerate(cases):
        n = _count(house)
        key = {**H, "Idempotency-Key": f"replay-{i}"}
        first = c.post(path, headers=key, json=body)
        again = c.post(path, headers=key, json=body)
        assert first.status_code == 200 and again.status_code == 200, (path, first.text, again.text)
        assert first.json() == again.json(), path
        assert _count(house) == n + 1, path


def test_replayed_idempotency_for_records_bill_and_cards_logs_once(house):
    c = house["c"]["olive"]
    tag = _add_tag(house)
    n = _count(house)
    key = {**H, "Idempotency-Key": "rec-1"}
    body = {"amount_cents": 500, "description": "x", "tag_ids": [tag]}
    c.post("/api/records", headers=key, json=body)
    c.post("/api/records", headers=key, json=body)
    assert _count(house) == n + 1
    bid = _add_bill(house)
    n = _count(house)
    key = {**H, "Idempotency-Key": "bill-1"}
    body = {"ym": house["ym"], "amount_cents": 120000}
    assert c.post(f"/api/bills/{bid}/log", headers=key, json=body).status_code == 200
    assert c.post(f"/api/bills/{bid}/log", headers=key, json=body).status_code == 200
    assert _count(house) == n + 1
    cid = _add_card(house)
    n = _count(house)
    key = {**H, "Idempotency-Key": "card-1"}
    body = {"rows": [{"card_id": cid, "date": "2026-12-01", "description": "Coffee",
                      "bank_category": "Dining", "amount_cents": 500}]}
    assert c.post("/api/cards/import", headers=key, json=body).status_code == 200
    assert c.post("/api/cards/import", headers=key, json=body).status_code == 200
    assert _count(house) == n + 1


def test_a_refused_request_does_not_log_and_does_not_use_up_its_key(house):
    c = house["c"]["olive"]
    n = _count(house)
    key = {**H, "Idempotency-Key": "bad-then-good"}
    bad = {"ym": house["ym"], "category_id": 999999, "amount_cents": 100}
    assert c.post("/api/entries", headers=key, json=bad).status_code in (400, 404)
    assert _count(house) == n
    good = {"ym": house["ym"], "category_id": 1, "amount_cents": 100}
    assert c.post("/api/entries", headers=key, json=good).status_code == 200
    assert _count(house) == n + 1


def test_double_submit_from_two_tabs_logs_once(house):
    c1 = _login("olive")
    c2 = _login("olive")
    n = _count(house)
    barrier = threading.Barrier(2)
    out = {}

    def send(name, client):
        barrier.wait()
        out[name] = client.post("/api/entries", headers={**H, "Idempotency-Key": "shared-tab-key"},
                                json={"ym": house["ym"], "category_id": 1, "amount_cents": 777})

    threads = [threading.Thread(target=send, args=(f"t{i}", cl)) for i, cl in enumerate((c1, c2))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert out["t0"].status_code == 200 and out["t1"].status_code == 200
    assert out["t0"].json() == out["t1"].json()
    assert _count(house) == n + 1


def test_two_tabs_editing_different_things_log_both(house):
    c1 = _login("olive")
    c2 = _login("olive")
    n = _count(house)
    barrier = threading.Barrier(2)

    def send(client, amount):
        barrier.wait()
        client.post("/api/entries", headers=H, json={"ym": house["ym"], "category_id": 1, "amount_cents": amount})

    threads = [threading.Thread(target=send, args=(cl, a)) for cl, a in ((c1, 111), (c2, 222))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert _count(house) == n + 2
    assert {r["summary"] for r in _rows(house)[-2:]} == {"spent $1.11 in Food/Drink", "spent $2.22 in Food/Drink"}


def test_two_household_members_writing_at_once_each_get_their_own_row(house):
    pat_id = _add(house, "pat", "partner")
    pat = _login("pat")
    n = _count(house)
    barrier = threading.Barrier(2)

    def send(client, amount, label):
        barrier.wait()
        assert client.post("/api/entries", headers=H,
                           json={"ym": house["ym"], "category_id": 1, "amount_cents": amount,
                                 "description": label}).status_code == 200

    threads = [threading.Thread(target=send, args=(house["c"]["olive"], 100, "olive")),
               threading.Thread(target=send, args=(pat, 200, "pat"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = _rows(house)[-2:]
    assert len(_rows(house)) == n + 2
    by_summary = {r["summary"]: r for r in rows}
    assert by_summary["spent $1.00 in Food/Drink"]["user_id"] == house["ids"]["olive"]
    assert by_summary["spent $2.00 in Food/Drink"]["user_id"] == pat_id
    assert by_summary["spent $2.00 in Food/Drink"]["user_name"] == "Pat"


# ------------------------------------------------------------------ hostile text, long summaries, secrets

def test_hostile_names_are_stored_and_returned_as_plain_text(house):
    c = house["c"]["olive"]
    names = [
        "<img src=x onerror=alert(1)>",
        '"><script>alert(2)</script>',
        "' OR 1=1--",
        "بالعربية والذكية",
        "杂货与日常​用品",
        "Café 🚀 ünïcode",
    ]
    for name in names:
        r = c.post("/api/categories", headers=H, json={"name": name})
        assert r.status_code == 200, (name, r.text)
        row = _last(house)
        assert row["action"] == "category.add"
        assert row["summary"] == f"added category {name}"
        assert row["category_id"] == r.json()["id"]
    items = c.get("/api/activity?action=category.add&limit=200").json()["items"]
    assert {i["summary"] for i in items} == {f"added category {n}" for n in names}
    # Nothing was executed or mangled: the text is exactly what was typed (minus the zero-width
    # character, which is kept as typed inside the name itself).
    assert main._households[house["hid"]].execute("SELECT count(*) FROM categories").fetchone()[0] == 6 + 2


def test_hostile_bill_name_and_category_flow_into_entry_summary(house):
    c = house["c"]["olive"]
    xss = '<img src=x onerror=alert(1)>'
    r = c.post("/api/categories", headers=H, json={"name": xss})
    cid = r.json()["id"]
    n = _count(house)
    assert _post_entry(house, category_id=cid, amount_cents=250).status_code == 200
    row = _one(house, n, "entry.add")
    assert row["summary"] == f"spent $2.50 in {xss}"
    assert row["category_id"] == cid
    items = c.get("/api/activity", params={"category_id": cid}).json()["items"]
    assert items[0]["summary"] == f"spent $2.50 in {xss}"


def test_a_very_long_summary_is_capped_with_an_ellipsis(house):
    c = house["c"]["olive"]
    ids = []
    for i in range(6):
        ids.append(c.post("/api/categories", headers=H, json={"name": f"Category {i} " + "x" * 48}).json()["id"])
    n = _count(house)
    r = c.post("/api/moves/split", headers=H, json={
        "ym": house["ym"], "to_id": 2,
        "sources": [{"from_id": cid, "amount_cents": 100} for cid in ids]})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.move")
    assert len(row["summary"]) == activity.MAX_SUMMARY
    assert row["summary"].endswith("…")


def test_personal_account_and_auth_changes_are_not_household_activity(house, tmp_path):
    c = house["c"]["olive"]
    n = _count(house)
    assert c.patch("/api/account", headers=H, json={"theme": "paper", "accent": "rose"}).status_code == 200
    assert c.post("/api/account/password", headers=H, json={"current": PW, "new": "a much longer new password"}).status_code == 200
    assert c.post("/api/account/logout-others", headers=H).status_code == 200
    assert c.post("/api/ai-keys", headers=H, json={"name": "Laptop", "password": "a much longer new password"}).status_code == 200
    assert _count(house) == n
    # And no password ever lands in a row.
    assert all("password" not in r["summary"].lower() for r in _rows(house))


def test_no_password_or_token_is_ever_written_to_the_log(house):
    c = house["c"]["olive"]
    secret = "an unguessable password 12345"
    assert c.post("/api/household/invites", headers=H, json={"email": "a@b.example", "role": "viewer", "password": PW}).status_code == 200
    link = c.post("/api/household/invites", headers=H, json={"role": "member", "password": PW}).json()["link"]
    assert c.post("/api/account/password", headers=H, json={"current": PW, "new": secret}).status_code == 200
    _add_entry(house)
    blob = " | ".join(r["summary"] for r in _rows(house))
    assert PW not in blob and secret not in blob
    assert link.rsplit("token=", 1)[-1] not in blob
    assert "a@b.example" not in blob


# ------------------------------------------------------------------ client errors are not logged

def test_bad_bodies_and_unknown_ids_leave_no_row(house):
    c = house["c"]["olive"]
    n = _count(house)
    assert c.post("/api/entries", headers=H, json={}).status_code == 422
    assert c.post("/api/entries", headers=H, json={"ym": house["ym"], "category_id": 1, "amount_cents": 0}).status_code == 422
    assert c.post("/api/entries", headers=H, json={"ym": "2026-13", "category_id": 1, "amount_cents": 100}).status_code in (400, 422)
    assert c.post("/api/entries", headers=H, json={"ym": house["ym"], "category_id": 999999, "amount_cents": 100}).status_code in (400, 404)
    assert c.patch("/api/entries/999999", headers=H, json={"amount_cents": 100}).status_code == 404
    assert c.delete("/api/entries/999999", headers=H).status_code == 404
    assert c.post("/api/moves", headers=H, json={"ym": house["ym"], "from_id": 1, "to_id": 1, "amount_cents": 100}).status_code == 400
    assert c.post("/api/categories", headers=H, json={"name": ""}).status_code == 422
    assert c.post("/api/vaults", headers=H, json={"name": " ", "kind": "cash"}).status_code == 400
    assert c.post("/api/months/2026-13/close", headers=H).status_code in (400, 422)
    assert _count(house) == n


def test_read_only_posts_record_nothing(house):
    c = house["c"]["olive"]
    cid = _add_card(house)
    vid = _add_vault(house, name="Brokerage", kind="invest", valued="holdings")
    n = _count(house)
    assert c.post("/api/import/check", headers=H, json={"rows": [
        {"date": f"{house['ym']}-02", "description": "x", "amount_cents": 100}]}).status_code == 200
    assert c.post("/api/import/unmatched", headers=H, json={
        "start": f"{house['ym']}-01", "end": f"{house['ym']}-28", "matched_ids": []}).status_code == 200
    assert c.post(f"/api/vaults/{vid}/positions/preview", headers=H, json={"csv": POSITIONS}).status_code == 200
    assert _count(house) == n
    assert cid  # the card is still there


# ------------------------------------------------------------------ requests that change nothing

def test_requests_that_change_nothing_record_nothing(house):
    """Decision 0028: a successful request that changes no stored data records nothing.

    The edit dialogs send the whole record back on Save, so a save with no edits must not fill the
    log with phantom rows.
    """
    c = house["c"]["olive"]
    eid = _add_entry(house)
    tag_id = _add_tag(house)
    bill_id = _add_bill(house)
    card_id = _add_card(house)
    vault_id = _add_vault(house)
    rec = c.post("/api/records", headers=H, json={"amount_cents": -500, "description": "paid back", "tag_ids": [tag_id]})
    assert rec.status_code == 200, rec.text
    rec_id = rec.json()["id"]
    member_id = _add(house, "member1", "member", "Mia")
    assert c.patch("/api/household/fund", headers=H, json={"fund_cents": 100000}).status_code == 200

    noops = [
        ("PATCH", f"/api/entries/{eid}", {}),
        ("PATCH", f"/api/entries/{rec_id}", {"kind": "spend", "description": "paid back"}),
        ("PATCH", "/api/categories/1", {}),
        ("PATCH", "/api/categories/1", {"name": "Food/Drink"}),
        ("PUT", f"/api/bills/{bill_id}", {"name": "Rent", "amount_cents": 120000, "frequency": "monthly",
                                          "category_id": 1}),
        ("PUT", "/api/income/1", {"name": "work", "amount_cents": 500000, "active": True}),
        ("PUT", f"/api/tags/{tag_id}", {"name": "Trip", "kind": "project"}),
        ("PUT", f"/api/cards/{card_id}", {"name": "Sapphire", "last4": "4821", "unit": "cash", "base_rate": 2,
                                          "point_cents": 1, "rates": []}),
        ("PUT", f"/api/vaults/{vault_id}", {"name": "Savings", "kind": "cash", "owner_id": None, "valued": "typed",
                                            "where_note": "", "category_id": None}),
        ("PATCH", "/api/household", {"name": "Home"}),
        ("PATCH", "/api/household", {}),
        ("PATCH", "/api/household/fund", {"fund_cents": 100000}),
        ("PATCH", f"/api/household/members/{member_id}", {"role": "member"}),
    ]
    for method, url, body in noops:
        n = _count(house)
        r = c.request(method, url, headers=H, json=body)
        assert r.status_code == 200, (method, url, r.text)
        assert _count(house) == n, (method, url, _rows(house)[n:])

    # The emergency fund category setting only logs a real change.
    n = _count(house)
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 0}).status_code == 200
    assert _count(house) == n + 1
    assert c.patch("/api/household/fund-category", headers=H, json={"category_id": 0}).status_code == 200
    assert _count(house) == n + 1

    # A month budget set to the value it already has.
    n = _count(house)
    assert c.put(f"/api/months/{house['ym']}/budgets/1", headers=H, json={"amount_cents": 5000}).status_code == 200
    assert _count(house) == n + 1
    assert c.put(f"/api/months/{house['ym']}/budgets/1", headers=H, json={"amount_cents": 5000}).status_code == 200
    assert _count(house) == n + 1

    # A category tag saved back unchanged.
    ct = c.post("/api/category-tags", headers=H,
                json={"name": "Fixed", "icon": "letter", "category_ids": [1]}).json()["id"]
    n = _count(house)
    body = {"name": "Fixed", "icon": "letter", "category_ids": [1]}
    assert c.put(f"/api/category-tags/{ct}", headers=H, json=body).status_code == 200
    assert _count(house) == n
    body["icon"] = "coins"
    assert c.put(f"/api/category-tags/{ct}", headers=H, json=body).status_code == 200
    assert _count(house) == n + 1

    # Skipping an already-skipped bill, or putting back one that is not skipped, changes nothing.
    n = _count(house)
    skip = lambda flag: c.post(f"/api/bills/{bill_id}/skip", headers=H, json={"ym": house["ym"], "skip": flag})
    assert skip(False).status_code == 200
    assert _count(house) == n
    assert skip(True).status_code == 200
    assert _count(house) == n + 1
    assert skip(True).status_code == 200
    assert _count(house) == n + 1
    assert skip(False).status_code == 200
    assert _count(house) == n + 2
    assert skip(False).status_code == 200
    assert _count(house) == n + 2


def test_a_real_change_after_a_noop_still_logs(house):
    """The no-op guard must not swallow the next real edit."""
    c = house["c"]["olive"]
    n = _count(house)
    assert c.patch("/api/household", headers=H, json={"name": "Home"}).status_code == 200
    assert _count(house) == n
    assert c.patch("/api/household", headers=H, json={"name": "Our place"}).status_code == 200
    assert _one(house, n, "household.rename")["summary"] == "renamed the household to Our place"


def test_patching_a_record_with_kind_still_calls_it_a_tracking_record(house):
    """The stored row decides the kind: a record stays a record even when a patch sends `kind`."""
    c = house["c"]["olive"]
    tag_id = _add_tag(house)
    rec = c.post("/api/records", headers=H, json={"amount_cents": -500, "description": "paid back",
                                                   "tag_ids": [tag_id]}).json()["id"]
    n = _count(house)
    r = c.patch(f"/api/entries/{rec}", headers=H, json={"kind": "spend", "description": "paid back in full"})
    assert r.status_code == 200, r.text
    row = _one(house, n, "entry.edit")
    assert row["summary"] == "edited a tracking record"
    assert row["category_id"] is None
    stored = main._households[house["hid"]].execute("SELECT kind FROM transactions WHERE id=?", (rec,)).fetchone()
    assert stored["kind"] == "record"
    # Same patch again: no data changes, so no row.
    n = _count(house)
    r = c.patch(f"/api/entries/{rec}", headers=H, json={"kind": "spend", "description": "paid back in full"})
    assert r.status_code == 200, r.text
    assert _count(house) == n


def test_changing_only_a_tag_on_an_entry_still_logs(house):
    """Tags are data too: adding or removing a tracker is a change even when no column moves."""
    c = house["c"]["olive"]
    eid = _add_entry(house)
    tag_id = _add_tag(house)
    n = _count(house)
    assert c.patch(f"/api/entries/{eid}", headers=H, json={"tag_ids": [tag_id]}).status_code == 200
    assert _one(house, n, "entry.edit")["summary"] == "edited an entry in Food/Drink"
    n = _count(house)
    assert c.patch(f"/api/entries/{eid}", headers=H, json={"tag_ids": [tag_id]}).status_code == 200
    assert _count(house) == n
    assert c.patch(f"/api/entries/{eid}", headers=H, json={"tag_ids": []}).status_code == 200
    assert _count(house) == n + 1
