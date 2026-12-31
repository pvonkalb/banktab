"""Household roles (decision 0021): every route x every role, the migration, and misuse.

The expected table below is written out by hand from the agreed decision, on purpose separate from
app/roles.py, so a change to the app's map has to be matched here. Routes are read from the router:
a new route with no row here fails test_every_route_is_in_the_table.
"""
import re
import sqlite3

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import accounts, main, roles
from tests.test_api import H, make_household, reset_app

PW = "correct horse battery"
ROLES = ("owner", "partner", "member", "viewer")

# The agreed table: action -> roles that may do it.
EXPECTED_ROLES = {
    "public": set(ROLES), "self": set(ROLES), "view": set(ROLES),
    "spend": {"owner", "partner", "member"},
    "move": {"owner", "partner"}, "manage": {"owner", "partner"}, "delete": {"owner", "partner"},
    "export": {"owner", "partner"}, "invite": {"owner", "partner"}, "owner": {"owner"},
    "log": {"owner", "partner"},
}

# Every route's action, by endpoint name.
EXPECTED_ACTION = {}
for action, names in {
    "public": "login login_second_step config health display_summary first_run signup verify forgot reset reset_check "
              "invite_info join old_export_link old_tag_export_link mcp mcp_other service_worker manifest spa",
    "self": "logout edit_account change_password logout_others twofa_status twofa_start twofa_enable twofa_new_codes "
            "twofa_disable me debug_list debug_start debug_events debug_stop debug_extend debug_delete",
    "view": "household fund networth vault_detail state transactions transaction_totals get_entry get_move_other "
            "category_history reports report_places report_place budget_check get_cards cards_summary bills bills_due "
            "income tags_with_totals suggestions frequent_categories timezones member_scope_get",
    "spend": "create_entry create_record create_batch patch_entry remove_entry import_check import_unmatched import_commit log_bill",
    "move": "create_move create_split_move set_budget assign",
    "manage": "rename_household set_fund set_fund_category add_vault edit_vault set_vault_balance preview_positions "
              "import_positions setup close reopen add_card put_card import_card_rows add_category edit_category add_bill "
              "edit_bill delete_bill skip_bill add_income edit_income delete_income add_tag edit_tag add_category_tag "
              "edit_category_tag delete_category_tag",
    "delete": "delete_vault delete_card delete_tag",
    "export": "export_all tag_csv household_backup ai_keys ai_key_create ai_key_revoke",
    "invite": "create_invite cancel_invite set_role remove_member member_scope_set",
    "owner": "delete_household transfer_owner",
    "log": "activity_log",
}.items():
    for n in names.split():
        EXPECTED_ACTION[n] = action


def api_routes():
    out = []
    for r in main.app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods):
                out.append((m, r.path, r.endpoint.__name__))
    return out


def fill(path):
    path = path.replace("{ym}", "2026-12").replace("{path:path}", "nowhere")
    return re.sub(r"\{\w+\}", "999999", path)


# ------------------------------------------------------------------ the map itself

def test_every_route_is_in_the_table():
    names = {n for _, _, n in api_routes()}
    assert names == set(EXPECTED_ACTION), (names - set(EXPECTED_ACTION), set(EXPECTED_ACTION) - names)
    assert len(api_routes()) >= 109


@pytest.mark.parametrize("method,path,name", api_routes())
def test_route_declares_the_expected_action(method, path, name):
    route = next(r for r in main.app.routes if isinstance(r, APIRoute) and r.endpoint.__name__ == name)
    assert main._find_action(route.dependant) == EXPECTED_ACTION[name]


def test_app_map_matches_the_agreed_table():
    for action, allowed in EXPECTED_ROLES.items():
        assert {r for r in ROLES if roles.can(r, action)} == allowed, action
    assert not roles.can("admin", "view") and not roles.can("owner", "no-such-action")
    assert roles.needs_step_up("partner", "delete") and not roles.needs_step_up("owner", "delete")
    assert roles.needs_step_up("owner", "export") and roles.needs_step_up("partner", "export")
    assert roles.grantable("owner") == ("partner", "member", "viewer")
    assert roles.grantable("partner") == ("member", "viewer")
    assert roles.grantable("member") == () == roles.grantable("viewer")


def test_a_route_with_no_permission_is_refused(env):
    """Default deny: a route added without Depends(allow(...)) never runs."""
    ran = []

    @main.app.get("/api/zz-undeclared")
    def undeclared():
        ran.append(1)
        return {"ok": True}
    main.app.router.routes.insert(0, main.app.router.routes.pop())   # ahead of the SPA catch-all
    try:
        main._DECLARED.clear()
        r = TestClient(main.app).get("/api/zz-undeclared")
        assert r.status_code == 403 and ran == []
    finally:
        main.app.router.routes[:] = [r for r in main.app.router.routes if getattr(r, "path", "") != "/api/zz-undeclared"]
        main._DECLARED.clear()


def test_allow_refuses_unknown_actions():
    with pytest.raises(ValueError):
        main.allow("admin")


# ------------------------------------------------------------------ one household, four people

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
    assert c.post("/api/login", headers=H, json={"username": username, "password": PW}).status_code == 200
    return c


@pytest.fixture
def house(env):
    hid, owner_id = make_household(env, "Home", "olive")
    ids = {"owner": owner_id}
    for role, name in (("partner", "pat"), ("member", "max"), ("viewer", "vic")):
        ids[role] = add_person(env, hid, name, role)
    names = {"owner": "olive", "partner": "pat", "member": "max", "viewer": "vic"}
    clients = {r: login(n) for r, n in names.items()}
    acct = accounts.open_accounts(env)
    display = "display-key-for-tests"
    acct.execute("INSERT INTO display_keys(token_hash, household_id, name) VALUES (?,?,'kitchen')", (accounts.sha(display), hid))
    acct.close()
    return {"data": env, "hid": hid, "ids": ids, "names": names, "c": clients, "display": display}


def _live(house, role):
    """The test client for a role, logged in again if a route (logout) ended its session."""
    c = house["c"][role]
    if c.get("/api/me").status_code == 401:
        house["c"][role] = c = login(house["names"][role])
    return c


SKIP_AS_SELF = {"delete_household"}   # would end the household mid-matrix; covered by its own tests


def test_entry_edit_rule_for_a_viewer_and_a_member():
    viewer = {"role": "viewer", "id": 7}
    assert roles.may_edit_entry(viewer, 7, "spend") is False
    assert roles.may_edit_entry(viewer, 7, "move") is False
    assert roles.entry_denied(viewer) == roles.denied("viewer", "spend")
    member = {"role": "member", "id": 7}
    assert roles.may_edit_entry(member, None, "spend") is False     # old row with no author
    assert roles.may_edit_entry(member, 8, "spend") is False        # someone else's row
    assert roles.may_edit_entry(member, 7, "spend") is True
    assert roles.may_edit_entry(member, 7, "move") is False
    assert "Member" in roles.entry_denied(member)


def test_role_route_matrix(house):
    """Every route x 4 roles + display key + logged out. A refusal is 403 'Your role (...)'; an
    allowed role may still get 400/404/422 for the dummy body and ids, never the role refusal."""
    problems = []
    for method, path, name in api_routes():
        action = EXPECTED_ACTION[name]
        url = fill(path)
        kw = {"headers": H} if method in ("GET", "HEAD") else {"headers": H, "json": {}}
        for role in ROLES:
            if name in SKIP_AS_SELF and role == "owner":
                continue
            r = _live(house, role).request(method, url, **kw)
            body = r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else {}
            detail = body.get("detail", "") if isinstance(body, dict) else ""
            refused = r.status_code == 403 and isinstance(detail, str) and detail.startswith("Your role (")
            if r.status_code >= 500:
                problems.append((name, role, r.status_code))
            elif role in EXPECTED_ROLES[action]:
                if refused:
                    problems.append((name, role, "refused but allowed"))
            elif not (refused and f"({roles.LABEL[role]})" in detail):
                problems.append((name, role, r.status_code, detail))
        # Logged out, and a display key (not a role, not a session): only public routes answer.
        anon = TestClient(main.app)
        for who, extra in (("anon", {}), ("display", {"Authorization": f"Bearer {house['display']}"})):
            r = anon.request(method, url, **{**kw, "headers": {**kw["headers"], **extra}})
            if action != "public" and r.status_code != 401:
                problems.append((name, who, r.status_code))
            if r.status_code >= 500:
                problems.append((name, who, r.status_code))
    assert problems == []


def test_display_key_still_reads_the_summary_only(house):
    c = TestClient(main.app)
    assert c.get("/api/display/summary", headers={"Authorization": f"Bearer {house['display']}"}).status_code == 200
    assert c.post("/api/entries", headers={**H, "Authorization": f"Bearer {house['display']}"}, json={}).status_code == 401


def test_refusal_is_friendly_json(house):
    r = house["c"]["viewer"].post("/api/moves", headers=H, json={})
    assert r.status_code == 403
    assert r.json()["detail"] == "Your role (Viewer) can't move money between categories. Ask the household Owner."
    r = house["c"]["member"].get("/api/activity")
    assert r.status_code == 403
    assert r.json()["detail"] == "Your role (Member) can't see the activity log. Ask the household Owner."


# ------------------------------------------------------------------ "only entries they created"

def _ym(c):
    return c.get("/api/state").json()["summary"]["ym"]


def _entry(c, amount=500):
    r = c.post("/api/entries", headers=H, json={"ym": _ym(c), "category_id": 1, "amount_cents": amount, "description": "x"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_member_changes_only_their_own_entries(house):
    c = house["c"]
    mine = _entry(c["member"])
    theirs = _entry(c["partner"])
    assert c["member"].patch(f"/api/entries/{mine}", headers=H, json={"amount_cents": 650}).status_code == 200
    r = c["member"].patch(f"/api/entries/{theirs}", headers=H, json={"amount_cents": 1})
    assert r.status_code == 403 and "only entries you added" in r.json()["detail"]
    assert c["member"].delete(f"/api/entries/{theirs}", headers=H).status_code == 403
    assert c["member"].get(f"/api/entries/{theirs}").json()["amount_cents"] == 500   # untouched
    # guessing ids: every other row is refused, a missing one is a plain not-found
    for guess in range(1, theirs + 5):
        if guess == mine:
            continue
        r = c["member"].delete(f"/api/entries/{guess}", headers=H)
        assert r.status_code in (403, 400, 404), (guess, r.status_code)
    assert c["member"].delete(f"/api/entries/{mine}", headers=H).status_code == 200
    # Owner and Partner can change anyone's
    assert c["owner"].patch(f"/api/entries/{theirs}", headers=H, json={"amount_cents": 700}).status_code == 200


def test_member_cannot_touch_a_move(house):
    c = house["c"]
    ym = _ym(c["owner"])
    c["owner"].post(f"/api/months/{ym}/budgets/1", headers=H, json={"budget_cents": 50000})
    r = c["owner"].post("/api/moves", headers=H, json={"ym": ym, "from_id": 1, "to_id": 2, "amount_cents": 100})
    assert r.status_code == 200, r.text
    tx = [t for t in c["owner"].get(f"/api/transactions?ym={ym}").json() if t["kind"] == "move"][0]
    assert c["member"].delete(f"/api/entries/{tx['id']}", headers=H).status_code == 403


def test_old_entries_are_credited_to_the_owner(env):
    hid, owner_id = make_household(env, "Old", "olive")
    h = accounts.open_household(env, hid)
    ym = "2026-11"
    h.execute("INSERT OR IGNORE INTO months(ym) VALUES (?)", (ym,))
    h.execute("INSERT INTO transactions(ym, category_id, amount_cents, description) VALUES (?,1,100,'from the sheet')", (ym,))
    h.close()
    add_person(env, hid, "max", "member")
    m = login("max")
    tid = m.get(f"/api/transactions?ym={ym}").json()[0]["id"]
    assert m.delete(f"/api/entries/{tid}", headers=H).status_code == 403
    h = accounts.open_household(env, hid)
    assert h.execute("SELECT entered_by FROM transactions WHERE id=?", (tid,)).fetchone()[0] == owner_id
    h.close()


# ------------------------------------------------------------------ who may grant what

@pytest.mark.parametrize("bad", ["' OR 1=1--", "OWNER", "admin", "<img src=x onerror=alert(1)>", "", " member", None, 3])
def test_role_value_must_be_one_of_four(house, bad):
    r = house["c"]["owner"].patch(f"/api/household/members/{house['ids']['member']}", headers=H,
                                  json={"role": bad, "password": PW})
    assert r.status_code == 422
    assert _role_of(house, "member") == "member"


def _role_of(house, role):
    acct = accounts.open_accounts(house["data"])
    try:
        return acct.execute("SELECT role FROM users WHERE id=?", (house["ids"][role],)).fetchone()[0]
    finally:
        acct.close()


def test_partner_grants_only_member_or_viewer(house):
    p, ids = house["c"]["partner"], house["ids"]
    assert p.patch(f"/api/household/members/{ids['viewer']}", headers=H, json={"role": "member"}).status_code == 200
    assert _role_of(house, "viewer") == "member"
    for to in ("partner", "owner"):
        r = p.patch(f"/api/household/members/{ids['viewer']}", headers=H, json={"role": to, "password": PW})
        assert r.status_code == 403, to
    assert p.post("/api/household/invites", headers=H, json={"role": "partner", "password": PW}).status_code == 403
    assert p.post("/api/household/invites", headers=H, json={"role": "viewer", "password": PW}).status_code == 200


def test_partner_cannot_demote_or_remove_the_owner_or_a_partner(house, env):
    p, ids = house["c"]["partner"], house["ids"]
    other = add_person(env, house["hid"], "pia", "partner")
    for uid in (ids["owner"], other):
        assert p.patch(f"/api/household/members/{uid}", headers=H, json={"role": "viewer"}).status_code == 403
        assert p.delete(f"/api/household/members/{uid}", headers=H).status_code == 403
    assert _role_of(house, "owner") == "owner"
    assert p.patch(f"/api/household/members/{ids['partner']}", headers=H, json={"role": "viewer"}).status_code == 403  # self


def test_nobody_removes_the_owner_and_owner_needs_transfer(house):
    o, ids = house["c"]["owner"], house["ids"]
    assert o.delete(f"/api/household/members/{ids['owner']}", headers=H).status_code == 400   # yourself
    assert o.patch(f"/api/household/members/{ids['partner']}", headers=H, json={"role": "owner", "password": PW}).status_code == 403
    acct = accounts.open_accounts(house["data"])
    with pytest.raises(sqlite3.IntegrityError):
        acct.execute("UPDATE users SET role='owner' WHERE id=?", (ids["partner"],))   # the index keeps it at one
    acct.close()


def test_partner_grant_needs_the_password(house):
    o, ids = house["c"]["owner"], house["ids"]
    assert o.patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "partner"}).status_code == 403
    assert o.patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "partner", "password": PW}).status_code == 200


def test_transfer_is_atomic_and_owner_only(house):
    c, ids = house["c"], house["ids"]
    assert c["partner"].post("/api/household/transfer", headers=H, json={"user_id": ids["partner"], "password": PW}).status_code == 403
    assert c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["partner"]}).status_code == 403
    assert c["owner"].post("/api/household/transfer", headers=H, json={"user_id": 999999, "password": PW}).status_code == 404
    r = c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["owner"], "password": PW})
    assert r.status_code == 400 and "already the Owner" in r.json()["detail"]
    assert c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["partner"], "password": PW}).status_code == 200
    assert _role_of(house, "partner") == "owner" and _role_of(house, "owner") == "partner"
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT count(*) FROM users WHERE household_id=? AND role='owner'", (house["hid"],)).fetchone()[0] == 1
    acct.close()
    # the old owner's very next request uses the new role
    assert c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["owner"], "password": PW}).status_code == 403


def test_transfer_returns_409_if_ownership_moved_under_it(house, monkeypatch):
    c, ids = house["c"], house["ids"]
    # Simulate a concurrent transfer that demoted the caller after the role check but before the
    # update: the conditional UPDATE finds no owner row left and answers 409 instead of two Owners.
    monkeypatch.setattr(main, "_step_up",
                        lambda conn, user, pw, code: conn.execute("UPDATE users SET role='partner' WHERE id=?", (user["id"],)))
    r = c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["partner"], "password": PW})
    assert r.status_code == 409
    assert "Refresh" in r.json()["detail"]


def test_role_change_applies_to_the_next_request(house):
    c, ids = house["c"], house["ids"]
    assert _entry(c["member"])
    assert c["owner"].patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "viewer"}).status_code == 200
    r = c["member"].post("/api/entries", headers=H, json={"ym": _ym(c["member"]), "category_id": 1, "amount_cents": 5})
    assert r.status_code == 403 and "(Viewer)" in r.json()["detail"]


def test_two_tabs_changing_one_role(house):
    """Requests run one at a time, so the second sees the first's result and is checked again."""
    c, ids = house["c"], house["ids"]
    second_tab = login("pat")
    assert c["partner"].patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "viewer"}).status_code == 200
    assert second_tab.patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "member"}).status_code == 200
    assert _role_of(house, "member") == "member"
    # owner demotes the partner; the partner's other tab can no longer manage anyone
    assert c["owner"].patch(f"/api/household/members/{ids['partner']}", headers=H, json={"role": "viewer"}).status_code == 200
    assert second_tab.patch(f"/api/household/members/{ids['member']}", headers=H, json={"role": "viewer"}).status_code == 403


def test_viewer_direct_calls_with_csrf_header_are_refused(house):
    v = house["c"]["viewer"]
    ym = _ym(v)
    for method, url, body in (("POST", "/api/entries", {"ym": ym, "category_id": 1, "amount_cents": 5}),
                              ("PUT", f"/api/months/{ym}/budgets/1", {"budget_cents": 1}),
                              ("PATCH", "/api/categories/1", {"name": "pwned"}),
                              ("DELETE", "/api/vaults/1", None),
                              ("POST", "/api/export.csv", {"password": PW}),
                              ("POST", "/api/household/invites", {"password": PW})):
        r = v.request(method, url, headers=H, json=body)
        assert r.status_code == 403 and "(Viewer)" in r.json()["detail"], (method, url, r.status_code)


def test_partner_delete_needs_step_up_owner_does_not(house):
    c = house["c"]
    vid = c["owner"].post("/api/vaults", headers=H, json={"name": "Cash jar", "kind": "cash"}).json()["id"]
    assert c["partner"].delete(f"/api/vaults/{vid}", headers=H).status_code == 403
    assert c["partner"].request("DELETE", f"/api/vaults/{vid}", headers=H, json={"password": "wrong one"}).status_code == 401
    assert c["partner"].request("DELETE", f"/api/vaults/{vid}", headers=H, json={"password": PW}).status_code == 200
    vid = c["owner"].post("/api/vaults", headers=H, json={"name": "Cash jar 2", "kind": "cash"}).json()["id"]
    assert c["owner"].delete(f"/api/vaults/{vid}", headers=H).status_code == 200


def test_demotion_revokes_ai_keys(house):
    c, ids = house["c"], house["ids"]
    key = c["partner"].post("/api/ai-keys", headers=H, json={"name": "Claude", "password": PW}).json()
    raw = key.get("key") or key.get("token")
    assert raw
    assert c["owner"].patch(f"/api/household/members/{ids['partner']}", headers=H, json={"role": "member"}).status_code == 200
    r = TestClient(main.app).post("/mcp", headers={"Authorization": f"Bearer {raw}"},
                                  json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


def test_household_lists_roles_and_what_i_may_grant(house):
    h = house["c"]["partner"].get("/api/household").json()
    assert h["me"]["grants"] == ["member", "viewer"]
    assert [r["role"] for r in h["roles"]] == list(ROLES)
    by = {m["role"]: m for m in h["members"]}
    assert by["owner"]["manageable"] is False and by["viewer"]["manageable"] is True and by["partner"]["manageable"] is False
    assert house["c"]["viewer"].get("/api/household").json()["me"]["grants"] == []


def test_state_tells_the_screen_what_the_role_allows(house):
    """The UI hides controls from S.me; it must match the server map for every role."""
    for role in ROLES:
        me = house["c"][role].get("/api/state").json()["me"]
        assert me["role"] == role
        assert me["can"] == sorted(a for a in roles.ACTIONS if roles.can(role, a))
        assert me["grants"] == list(roles.grantable(role))
        assert me["step_up"] == sorted(a for a in ("delete", "export") if roles.needs_step_up(role, a))


def test_household_lists_pending_invites_with_their_role(house):
    c = house["c"]["owner"]
    c.post("/api/household/invites", headers=H, json={"role": "viewer", "email": "vic2@example.com", "password": PW})
    inv = c.get("/api/household").json()["invites"]
    assert [(i["role"], i["role_label"]) for i in inv] == [("viewer", "Viewer")]


def test_invite_carries_its_role(house):
    import re as _re
    link = house["c"]["owner"].post("/api/household/invites", headers=H, json={"role": "viewer", "password": PW}).json()["link"]
    token = _re.search(r"token=([\w-]+)", link).group(1)
    anon = TestClient(main.app)
    r = anon.post("/api/join", headers=H, json={"token": token, "name": "Vera", "email": "vera@example.com",
                                                "password": "veras passphrase"})
    assert r.status_code == 200
    assert anon.get("/api/me").json()["role"] == "viewer"


# ------------------------------------------------------------------ invites after the inviter changes

def _new_invite(house, who, role):
    r = house["c"][who].post("/api/household/invites", headers=H, json={"role": role, "email": "", "password": PW})
    assert r.status_code == 200, (who, role, r.status_code, r.text)
    return re.search(r"token=([\w-]+)", r.json()["link"]).group(1)


def _join(token, name, email):
    anon = TestClient(main.app)
    r = anon.post("/api/join", headers=H, json={"token": token, "name": name, "email": email,
                                                "password": "another long passphrase"})
    assert r.status_code == 200, r.text
    return anon


def _role_of_email(house, email):
    acct = accounts.open_accounts(house["data"])
    try:
        return acct.execute("SELECT role FROM users WHERE email=?", (email,)).fetchone()["role"]
    finally:
        acct.close()


def test_narrow_invite_never_exceeds_the_invite_or_the_inviter():
    for inviter in ROLES:
        granted = roles.grantable(inviter)
        assert roles.narrow_invite("viewer", granted) == "viewer"
        assert roles.narrow_invite("member", granted) in ("member", "viewer")
        assert roles.narrow_invite("partner", granted) in ("partner", "member", "viewer")
    # Someone who can grant nothing (removed, or lowered to Member/Viewer) leaves least privilege.
    assert [roles.narrow_invite(r, ()) for r in ROLES] == ["viewer", "viewer", "viewer", "viewer"]
    # A Partner can no longer make a Partner; an Owner can still make a Partner.
    assert roles.narrow_invite("partner", roles.grantable("partner")) == "member"
    assert roles.narrow_invite("partner", roles.grantable("owner")) == "partner"
    # Owner is never invited (it only moves by transfer), so even that falls to Partner.
    assert roles.narrow_invite("owner", roles.grantable("owner")) == "partner"


def test_viewer_invite_from_a_removed_partner_joins_as_viewer(house):
    """The viewer invite must not turn into spending rights because its inviter left."""
    ids = house["ids"]
    token = _new_invite(house, "partner", "viewer")
    assert house["c"]["owner"].delete(f"/api/household/members/{ids['partner']}", headers=H).status_code == 200
    anon = _join(token, "Later Viewer", "later-removed@example.com")
    assert _role_of_email(house, "later-removed@example.com") == "viewer"
    assert anon.get("/api/me").json()["role"] == "viewer"
    # The viewer cannot add spending (the whole point of the role).
    ym = anon.get("/api/state").json()["summary"]["ym"]
    r = anon.post("/api/entries", headers=H, json={"ym": ym, "category_id": 1, "amount_cents": 5})
    assert r.status_code == 403 and "(Viewer)" in r.json()["detail"]


def test_viewer_invite_from_a_demoted_inviter_joins_as_viewer(house):
    ids = house["ids"]
    token = _new_invite(house, "partner", "viewer")
    assert house["c"]["owner"].patch(f"/api/household/members/{ids['partner']}", headers=H,
                                     json={"role": "member"}).status_code == 200
    _join(token, "Still Viewer", "later-demoted@example.com")
    assert _role_of_email(house, "later-demoted@example.com") == "viewer"
    # An Owner who invited a Viewer and then became a Partner can still grant Viewer.
    token2 = _new_invite(house, "owner", "viewer")
    assert house["c"]["owner"].post("/api/household/transfer", headers=H,
                                    json={"user_id": ids["partner"], "password": PW}).status_code == 200
    _join(token2, "Also Viewer", "later-transfer@example.com")
    assert _role_of_email(house, "later-transfer@example.com") == "viewer"


def test_partner_invite_from_an_inviter_now_a_partner_joins_as_at_most_member(house):
    ids = house["ids"]
    token = _new_invite(house, "owner", "partner")
    # Handing over ownership lowers the inviter to Partner, who may no longer grant Partner.
    r = house["c"]["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["partner"], "password": PW})
    assert r.status_code == 200, r.text
    # The pending list already tells the truth about what the link will give.
    inv = house["c"]["partner"].get("/api/household").json()["invites"]   # pat is the new Owner
    assert [(i["role"], i["role_label"]) for i in inv] == [("member", "Member")]
    _join(token, "Would Be Partner", "would-be-partner@example.com")
    role = _role_of_email(house, "would-be-partner@example.com")
    assert role in ("member", "viewer"), role
    assert role == "member"


def test_legacy_invite_with_no_stored_role_still_joins_as_member(house):
    raw = "legacy-invite-token"
    acct = accounts.open_accounts(house["data"])
    acct.execute("INSERT INTO tokens(token_hash, kind, household_id, created_by, expires_at) "
                 "VALUES (?,?,?,?,datetime('now','+1 day'))",
                 (accounts.sha(raw), "invite", house["hid"], house["ids"]["owner"]))
    acct.close()
    _join(raw, "Legacy Person", "legacy@example.com")
    assert _role_of_email(house, "legacy@example.com") == "member"


# ------------------------------------------------------------------ revoking AI keys, step-up race

def test_revoking_an_ai_key_needs_no_password(house):
    """Creating a key asks for the password; revoking only takes access away, so it does not."""
    c = house["c"]
    for who in ("owner", "partner"):
        made = c[who].post("/api/ai-keys", headers=H, json={"name": f"{who} key", "password": PW})
        assert made.status_code == 200, made.text
        kid = made.json()["id"]
        r = c[who].request("DELETE", f"/api/ai-keys/{kid}", headers=H)
        assert r.status_code == 200, r.text
        assert c[who].get("/api/ai-keys").json()["keys"] == []
    for who in ("member", "viewer"):
        r = c[who].request("DELETE", "/api/ai-keys/999999", headers=H)
        assert r.status_code == 403 and f"({roles.LABEL[who]})" in r.json()["detail"]


def test_transfer_whose_password_is_checked_while_ownership_moves_says_role_changed(house, monkeypatch):
    """Two tabs hand over ownership at once: the loser hears that the role changed, not that the
    password is wrong."""
    c, ids = house["c"], house["ids"]
    r = c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["member"], "password": "wrong one"})
    assert r.status_code == 401 and "password" in r.json()["detail"]
    real = main.check_password
    fired = []

    def racing_check(password, stored):
        if not fired:
            fired.append(1)
            # The other tab finishes its transfer while this password is being hashed.
            main._acct.execute("UPDATE users SET role='partner' WHERE id=?", (ids["owner"],))
            main._acct.execute("UPDATE users SET role='owner' WHERE id=?", (ids["partner"],))
        return real(password, stored)

    monkeypatch.setattr(main, "check_password", racing_check)
    r = c["owner"].post("/api/household/transfer", headers=H, json={"user_id": ids["member"], "password": PW})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Your role changed just now. Refresh and try again."
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT count(*) FROM users WHERE household_id=? AND role='owner'", (house["hid"],)).fetchone()[0] == 1
    assert acct.execute("SELECT role FROM users WHERE id=?", (ids["member"],)).fetchone()[0] == "member"
    acct.close()


# ------------------------------------------------------------------ migration

OLD_USERS = """CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE, email TEXT UNIQUE COLLATE NOCASE,
    email_verified_at TEXT, verify_required INTEGER NOT NULL DEFAULT 0, display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL, household_id INTEGER NOT NULL REFERENCES households(id),
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'member')),
    theme TEXT NOT NULL DEFAULT 'bank', accent TEXT NOT NULL DEFAULT 'gold', style TEXT NOT NULL DEFAULT 'sleek',
    totp_secret TEXT, totp_on_at TEXT, totp_last_step INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')))"""


def _make_old(data):
    """An accounts.db as it was before household roles: two-role CHECK, no user_version."""
    acct = accounts.open_accounts(data)
    acct.execute("PRAGMA foreign_keys=OFF")
    acct.execute("DROP INDEX IF EXISTS ux_one_owner")
    acct.execute("ALTER TABLE users RENAME TO users_v")
    acct.execute(OLD_USERS)
    cols = ", ".join(r[1] for r in acct.execute("PRAGMA table_info(users)"))
    acct.execute(f"INSERT INTO users({cols}) SELECT {cols} FROM users_v")
    acct.execute("DROP TABLE users_v")
    acct.execute("PRAGMA user_version=0")
    acct.close()


def test_migration_on_demo_data(tmp_path, monkeypatch):
    import subprocess
    import sys
    data = tmp_path / "demo"
    env = {"BUDGET_DATA_DIR": str(data), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "tools/demo.py", "--data", str(data), "--months", "2"], env=env, check=True, capture_output=True, timeout=300)
    _make_old(data)
    acct = sqlite3.connect(accounts.accounts_path(data))
    hid = acct.execute("SELECT household_id FROM users WHERE role='owner'").fetchone()[0]
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES ('second','Second','x',?,'member')", (hid,))
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES ('third','Third','x',?,'owner')", (hid,))
    acct.commit()
    before = {r[0]: r[1:] for r in acct.execute("SELECT id, username, display_name, password_hash, household_id, theme, totp_on_at FROM users")}
    roles_before = dict(acct.execute("SELECT id, role FROM users"))
    sessions_before = acct.execute("SELECT count(*) FROM sessions").fetchone()[0]
    acct.close()

    for _ in range(2):   # idempotent: a second start changes nothing
        a = accounts.open_accounts(data)
        a.close()
    acct = sqlite3.connect(accounts.accounts_path(data))
    after = {r[0]: r[1:] for r in acct.execute("SELECT id, username, display_name, password_hash, household_id, theme, totp_on_at FROM users")}
    roles_after = dict(acct.execute("SELECT id, role FROM users"))
    assert after == before   # nothing else changed
    assert acct.execute("SELECT count(*) FROM sessions").fetchone()[0] == sessions_before
    first_owner = min(i for i, r in roles_before.items() if r == "owner")
    for i, r in roles_before.items():
        want = "owner" if i == first_owner else "partner"   # members -> partners; a second owner -> partner
        assert roles_after[i] == want, (i, r, roles_after[i])
    assert acct.execute("PRAGMA user_version").fetchone()[0] == accounts.ROLES_VERSION
    assert acct.execute("PRAGMA foreign_key_check").fetchall() == []
    # the CHECK takes the four roles and nothing else
    for ok in ROLES:
        acct.execute("UPDATE users SET role=? WHERE username='second'", (ok if ok != "owner" else "viewer",))
    for bad in ("admin", "OWNER", "' OR 1=1--", ""):
        with pytest.raises(sqlite3.IntegrityError):
            acct.execute("UPDATE users SET role=? WHERE username='second'", (bad,))
    acct.close()
    # people made Members after the migration stay Members on the next start
    acct = sqlite3.connect(accounts.accounts_path(data))
    acct.execute("UPDATE users SET role='member' WHERE username='second'")
    acct.commit()
    acct.close()
    accounts.open_accounts(data).close()
    acct = sqlite3.connect(accounts.accounts_path(data))
    assert acct.execute("SELECT role FROM users WHERE username='second'").fetchone()[0] == "member"
    acct.close()


def test_fresh_database_has_the_new_rules(tmp_path):
    a = accounts.open_accounts(tmp_path)
    sql = a.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0]
    assert "'viewer'" in sql and "'partner'" in sql
    assert a.execute("SELECT 1 FROM sqlite_master WHERE name='ux_one_owner'").fetchone()
    a.close()
