"""Member category scope (decision 0031): the data model, the API, the migration and misuse.

A limited Member or Viewer is stored as `users.scoped = 1` plus rows in `member_scope` in
accounts.db. `roles.visible_categories()` is the only place that answers which categories they
may see. This file covers piece (a): storing and reading that scope. Filtering every route by the
scope is tested with the route-walking test in the follow-up change.
"""
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings, strategies as st

from app import accounts, activity, main, roles
from tests.test_api import H, make_household, reset_app

PW = "correct horse battery"
ROLES = ("owner", "partner", "member", "viewer")


@pytest.fixture
def env(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    monkeypatch.setattr(accounts, "send_email", lambda *a: None)
    monkeypatch.setattr(main, "_limited", lambda *a, **k: False)
    yield tmp_path
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def add_person(data, hid, username, role, name=None):
    acct = accounts.open_accounts(data)
    uid = acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,?)",
                       (username, name or username.title(), accounts.hash_password(PW), hid, role)).lastrowid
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
    conn = main.household_conn(hid)
    conn.executemany("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (?,?,?,?,?)",
                     [(3, "Fun", "Fun", 3, 0), (4, "School", "Fun", 4, 0),
                      (5, "Old", "Fun", 5, 0)])
    conn.execute("UPDATE categories SET archived=1 WHERE id=5")
    # A second household, with its own category id that does not exist in the first one.
    hid2, owner2 = make_household(env, "Other", "zoe")
    conn2 = main.household_conn(hid2)
    conn2.execute("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (9,'Elsewhere','Fun',9,0)")
    names = {"owner": "olive", "partner": "pat", "member": "max", "viewer": "vic"}
    return {"data": env, "hid": hid, "hid2": hid2, "ids": ids, "ids2": {"owner": owner2},
            "names": names, "c": {r: login(n) for r, n in names.items()}, "zoe": login("zoe")}


def scope_url(uid):
    return f"/api/household/members/{uid}/scope"


def rows(house):
    return [dict(r) for r in main.household_conn(house["hid"]).execute("SELECT * FROM activity_log ORDER BY id")]


def acct_rows(house):
    a = accounts.open_accounts(house["data"])
    try:
        return [tuple(r) for r in a.execute("SELECT household_id, user_id, category_id FROM member_scope ORDER BY 1,2,3")]
    finally:
        a.close()


# ------------------------------------------------------------------ the helpers themselves

def test_visible_categories_is_none_for_owner_partner_and_unscoped(house):
    acct = accounts.open_accounts(house["data"])
    try:
        for role in ROLES:
            u = {"id": house["ids"][role], "role": role}
            assert roles.visible_categories(acct, house["hid"], u) is None, role
        # A stale dict claiming a role cannot widen a limited person: the database row decides.
        acct.execute("UPDATE users SET scoped=1 WHERE id=?", (house["ids"]["member"],))
        acct.execute("INSERT INTO member_scope VALUES (?,?,?)", (house["hid"], house["ids"]["member"], 3))
        stale = {"id": house["ids"]["member"], "role": "owner"}
        assert roles.visible_categories(acct, house["hid"], stale) == {3}
        assert roles.visible_categories(acct, house["hid"], house["ids"]["member"]) == {3}
    finally:
        acct.close()


def test_an_empty_scope_means_nothing_not_everything(house):
    acct = accounts.open_accounts(house["data"])
    try:
        acct.execute("UPDATE users SET scoped=1 WHERE id=?", (house["ids"]["viewer"],))
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["viewer"]}) == set()
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["viewer"], "role": "viewer"}) == set()
    finally:
        acct.close()


def test_unknown_user_and_other_household_fail_closed(house):
    acct = accounts.open_accounts(house["data"])
    try:
        assert roles.visible_categories(acct, house["hid"], {"id": 999999}) == set()
        # The member of another household asked about this one: no row here -> nothing.
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids2"]["owner"]}) == set()
        with pytest.raises(LookupError):
            roles.stored_scope(acct, house["hid"], 999999)
    finally:
        acct.close()


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_stored_scope_for_a_limited_person_ignores_role_columns(house, role):
    acct = accounts.open_accounts(house["data"])
    uid = house["ids"][role]
    try:
        acct.execute("UPDATE users SET scoped=1 WHERE id=?", (uid,))
        acct.executemany("INSERT INTO member_scope VALUES (?,?,?)",
                         [(house["hid"], uid, 3), (house["hid"], uid, 4)])
        assert roles.visible_categories(acct, house["hid"], {"id": uid}) == {3, 4}
        all_, ids = roles.stored_scope(acct, house["hid"], uid)
        assert all_ is False and ids == {3, 4}
    finally:
        acct.close()


# ------------------------------------------------------------------ GET: reading a scope

@pytest.mark.parametrize("role", ROLES)
def test_any_role_can_read_a_scope_and_defaults_to_all(house, role):
    r = house["c"][role].get(scope_url(house["ids"]["member"]))
    assert r.status_code == 200, r.text
    assert r.json() == {"all": True, "category_ids": []}


@pytest.mark.parametrize("target", ["owner", "partner"])
def test_owner_and_partner_rows_are_always_all(house, target):
    acct = accounts.open_accounts(house["data"])
    acct.execute("UPDATE users SET scoped=1 WHERE id=?", (house["ids"][target],))
    acct.execute("INSERT INTO member_scope VALUES (?,?,?)", (house["hid"], house["ids"][target], 3))
    acct.close()
    assert house["c"]["owner"].get(scope_url(house["ids"][target])).json() == {"all": True, "category_ids": []}


def test_get_shows_a_limited_scope_sorted_and_hides_archived(house):
    r = house["c"]["owner"].put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": [4, 3]})
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": [3, 4]}
    # The member can read their own scope too.
    assert house["c"]["member"].get(scope_url(house["ids"]["member"])).json() == {"all": False, "category_ids": [3, 4]}
    # A category archived after the scope was saved drops out of the answer.
    main.household_conn(house["hid"]).execute("UPDATE categories SET archived=1 WHERE id=4")
    assert house["c"]["owner"].get(scope_url(house["ids"]["member"])).json() == {"all": False, "category_ids": [3]}


def test_get_unknown_or_other_household_member_is_404(house):
    assert house["c"]["owner"].get(scope_url(999999)).status_code == 404
    assert house["c"]["owner"].get(scope_url(house["ids2"]["owner"])).status_code == 404
    assert house["c"]["member"].get(scope_url(999999)).status_code == 404


def test_get_needs_a_session(house):
    assert TestClient(main.app).get(scope_url(house["ids"]["member"])).status_code == 401


def test_scoped_caller_only_learns_category_ids_they_can_see(house):
    """A limited caller reading another member's scope never sees an id outside their own scope."""
    owner = house["c"]["owner"]
    assert owner.put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert owner.put(scope_url(house["ids"]["viewer"]), headers=H, json={"all": False, "category_ids": [3, 4]}).status_code == 200
    # The scoped Member learns only 3 of the Viewer's [3, 4]; the Viewer sees all of the Member's [3].
    assert house["c"]["member"].get(scope_url(house["ids"]["viewer"])).json() == {"all": False, "category_ids": [3]}
    assert house["c"]["viewer"].get(scope_url(house["ids"]["member"])).json() == {"all": False, "category_ids": [3]}
    # Reading their own scope is unchanged.
    assert house["c"]["member"].get(scope_url(house["ids"]["member"])).json() == {"all": False, "category_ids": [3]}
    assert house["c"]["viewer"].get(scope_url(house["ids"]["viewer"])).json() == {"all": False, "category_ids": [3, 4]}
    # Unscoped callers (Owner, Partner) still see the whole scope.
    assert house["c"]["owner"].get(scope_url(house["ids"]["viewer"])).json() == {"all": False, "category_ids": [3, 4]}
    assert house["c"]["partner"].get(scope_url(house["ids"]["viewer"])).json() == {"all": False, "category_ids": [3, 4]}
    # An "all" answer names no ids, so a scoped caller may still see it.
    assert house["c"]["member"].get(scope_url(house["ids"]["owner"])).json() == {"all": True, "category_ids": []}
    # An archived id drops out even for a caller who once had it in their own scope.
    assert owner.put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": [4]}).status_code == 200
    main.household_conn(house["hid"]).execute("UPDATE categories SET archived=1 WHERE id=4")
    assert house["c"]["member"].get(scope_url(house["ids"]["viewer"])).json() == {"all": False, "category_ids": []}


# ------------------------------------------------------------------ PUT: setting a scope

def test_put_needs_a_session(house):
    r = TestClient(main.app).put(scope_url(house["ids"]["member"]), headers=H,
                                 json={"all": False, "category_ids": [3]})
    assert r.status_code == 401
    assert r.json() == {"detail": "Please log in"}
    assert acct_rows(house) == [] and rows(house) == []

@pytest.mark.parametrize("role", ["owner", "partner"])
@pytest.mark.parametrize("target", ["member", "viewer"])
def test_owner_and_partner_can_limit_a_member_or_viewer(house, role, target):
    c = house["c"][role]
    r = c.put(scope_url(house["ids"][target]), headers=H, json={"all": False, "category_ids": [3, 4, 3]})
    assert r.status_code == 200, r.text
    assert r.json() == {"all": False, "category_ids": [3, 4]}
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT scoped FROM users WHERE id=?", (house["ids"][target],)).fetchone()[0] == 1
    acct.close()
    assert acct_rows(house) == [(house["hid"], house["ids"][target], 3), (house["hid"], house["ids"][target], 4)]
    # Giving all categories again clears both the flag and the rows.
    r = c.put(scope_url(house["ids"][target]), headers=H, json={"all": True})
    assert r.status_code == 200 and r.json() == {"all": True, "category_ids": []}
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT scoped FROM users WHERE id=?", (house["ids"][target],)).fetchone()[0] == 0
    acct.close()
    assert acct_rows(house) == []


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_member_and_viewer_cannot_set_a_scope(house, role):
    r = house["c"][role].put(scope_url(house["ids"]["member"]), headers=H, json={"all": True})
    assert r.status_code == 403 and r.json()["detail"].startswith("Your role (")


def test_setting_a_scope_needs_the_custom_header(house):
    r = house["c"]["owner"].put(scope_url(house["ids"]["member"]), json={"all": False, "category_ids": [3]})
    assert r.status_code == 403 and r.json()["detail"] == "Missing request header"
    assert acct_rows(house) == []


@pytest.mark.parametrize("role,target,code", [
    ("owner", "partner", 400),    # Partner rows have no scope control: always all
    ("owner", "owner", 400),
    ("partner", "owner", 400),
    ("partner", "partner", 400),
])
def test_owner_and_partner_targets_have_no_scope(house, role, target, code):
    r = house["c"][role].put(scope_url(house["ids"][target]), headers=H, json={"all": False, "category_ids": [3]})
    assert r.status_code == code
    assert "always see every category" in r.json()["detail"]


def test_put_unknown_or_other_household_member_is_404(house):
    assert house["c"]["owner"].put(scope_url(999999), headers=H, json={"all": True}).status_code == 404
    assert house["c"]["owner"].put(scope_url(house["ids2"]["owner"]), headers=H, json={"all": True}).status_code == 404
    assert acct_rows(house) == []


def test_empty_list_is_a_real_scope_that_sees_nothing(house):
    r = house["c"]["owner"].put(scope_url(house["ids"]["viewer"]), headers=H, json={"all": False, "category_ids": []})
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": []}
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT scoped FROM users WHERE id=?", (house["ids"]["viewer"],)).fetchone()[0] == 1
    assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["viewer"]}) == set()
    acct.close()


def test_unknown_archived_and_other_household_categories_are_refused(house):
    c = house["c"]["owner"]
    for bad in ([999], [5], [9], [3, 999], [9, 3]):
        r = c.put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": bad})
        assert r.status_code == 400, (bad, r.text)
        assert r.json()["detail"] == "One of those categories isn't in this household."
    assert acct_rows(house) == []
    assert rows(house) == []


def test_all_with_a_list_is_refused(house):
    r = house["c"]["owner"].put(scope_url(house["ids"]["member"]), headers=H, json={"all": True, "category_ids": [3]})
    assert r.status_code == 400 and "not both" in r.json()["detail"]
    assert rows(house) == []


@pytest.mark.parametrize("body", [
    {}, {"all": True, "category_ids": None}, {"all": "true", "category_ids": []},
    {"all": 1, "category_ids": []}, {"all": 0, "category_ids": []}, {"all": None, "category_ids": []},
    {"all": False, "category_ids": "3"}, {"all": False, "category_ids": {"3": 1}},
    {"all": False, "category_ids": ["3"]}, {"all": False, "category_ids": [True]},
    {"all": False, "category_ids": [3.0]}, {"all": False, "category_ids": [0]},
    {"all": False, "category_ids": [-1]}, {"all": False, "category_ids": [None]},
    {"all": False, "category_ids": [10**30]},
])
def test_wrong_types_are_refused_without_changing_anything(house, body):
    r = house["c"]["owner"].put(scope_url(house["ids"]["member"]), headers=H, json=body)
    assert r.status_code == 422, (body, r.text)
    assert acct_rows(house) == [] and rows(house) == []


def test_hostile_or_bad_json_and_huge_bodies(house):
    c = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    r = c.put(url, headers={**H, "Content-Type": "application/json"}, content=b"{not json")
    assert r.status_code == 422
    r = c.put(url, headers=H, json={"all": False, "category_ids": [3], "extra": "ignored", "name": "' OR 1=1--"})
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": [3]}


def test_scope_maximum_boundary(house):
    c = house["c"]["owner"]
    conn = main.household_conn(house["hid"])
    conn.executemany("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (?,?,?,?,?)",
                     [(100 + i, f"Cat {i}", "Fun", i, 0) for i in range(501)])
    url = scope_url(house["ids"]["member"])
    many = [100 + i for i in range(500)]
    r = c.put(url, headers=H, json={"all": False, "category_ids": many})
    assert r.status_code == 200 and len(r.json()["category_ids"]) == 500
    # 501 unique ids is one too many; the response does not echo the ids.
    r = c.put(url, headers=H, json={"all": False, "category_ids": many + [600]})
    assert r.status_code == 400 and r.json()["detail"] == "Choose at most 500 categories."
    # 600 entries that dedupe to 500 are fine.
    r = c.put(url, headers=H, json={"all": False, "category_ids": many + many[:100]})
    assert r.status_code == 200 and len(r.json()["category_ids"]) == 500
    # The model itself is bounded: a huge list is refused before any work.
    r = c.put(url, headers=H, json={"all": False, "category_ids": [3] * 20000})
    assert r.status_code == 422


def test_may_set_scope_matrix():
    """Only the invite action may set a scope, and only on a Member or Viewer it manages."""
    for actor in ROLES:
        for target in ROLES:
            expected = actor in ("owner", "partner") and target in ("member", "viewer")
            assert roles.may_set_scope(actor, target) is expected, (actor, target)
    # Unknown roles, and an actor whose role has no invite action, are refused.
    assert roles.may_set_scope("guest", "member") is False
    assert roles.may_set_scope("owner", "guest") is False
    assert roles.may_set_scope("member", "member") is False


def test_scope_write_guard_refuses_a_caller_who_cannot_manage_the_target(house):
    """The route already needs the invite action; the helper checks who may manage whom too."""
    acct = accounts.open_accounts(house["data"])
    try:
        actor = {"id": house["ids"]["member"], "role": "member", "household_id": house["hid"]}
        with pytest.raises(main.HTTPException) as e:
            main._scope_member(acct, actor, house["ids"]["viewer"], write=True)
        assert e.value.status_code == 403 and e.value.detail.startswith("Your role (Member)")
    finally:
        acct.close()


def test_scope_route_matrix(house):
    """Every role, every target: only Owner and Partner may write, and only for Member/Viewer."""
    problems = []
    for actor in ROLES:
        for target in ROLES:
            r = house["c"][actor].put(scope_url(house["ids"][target]), headers=H,
                                      json={"all": False, "category_ids": [3] if target in ("member", "viewer") else []})
            allowed = actor in ("owner", "partner") and target in ("member", "viewer")
            if allowed and r.status_code != 200:
                problems.append((actor, target, r.status_code, r.text))
            if not allowed and r.status_code not in (400, 403):
                problems.append((actor, target, r.status_code, r.text))
    assert problems == []


# ------------------------------------------------------------------ activity log

def test_scope_changes_are_logged_in_plain_words_once(house):
    c = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    assert c.put(url, headers=H, json={"all": False, "category_ids": [3, 4]}).status_code == 200
    assert [r["summary"] for r in rows(house)] == ["limited Max to 2 categories"]
    assert rows(house)[0]["action"] == "household.scope"
    assert rows(house)[0]["user_id"] == house["ids"]["owner"]
    # The same request again changes nothing and adds no row.
    assert c.put(url, headers=H, json={"all": False, "category_ids": [4, 3]}).status_code == 200
    assert len(rows(house)) == 1
    assert c.put(url, headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert rows(house)[-1]["summary"] == "limited Max to 1 category"
    assert c.put(url, headers=H, json={"all": False, "category_ids": []}).status_code == 200
    assert rows(house)[-1]["summary"] == "limited Max to no categories"
    assert c.put(url, headers=H, json={"all": True}).status_code == 200
    assert rows(house)[-1]["summary"] == "gave Max all categories"
    # Giving all again is a no-op.
    n = len(rows(house))
    assert c.put(url, headers=H, json={"all": True}).status_code == 200
    assert len(rows(house)) == n
    assert len(rows(house)) == 4


@pytest.mark.parametrize("how", ["archive", "delete"])
def test_archived_or_deleted_category_is_dropped_by_get_and_a_repeat_put_logs_nothing(house, how):
    owner = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    assert owner.put(url, headers=H, json={"all": False, "category_ids": [3, 4]}).status_code == 200
    assert [r["summary"] for r in rows(house)] == ["limited Max to 2 categories"]
    if how == "archive":
        main.household_conn(house["hid"]).execute("UPDATE categories SET archived=1 WHERE id=4")
    else:
        main.household_conn(house["hid"]).execute("DELETE FROM categories WHERE id=4")
    acct = accounts.open_accounts(house["data"])
    try:
        # The helper reports the stored rows as stored until the later change cleans them.
        assert roles.stored_scope(acct, house["hid"], house["ids"]["member"]) == (False, {3, 4})
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["member"]}) == {3, 4}
    finally:
        acct.close()
    assert acct_rows(house) == [(house["hid"], house["ids"]["member"], 3), (house["hid"], house["ids"]["member"], 4)]
    assert owner.get(url).json() == {"all": False, "category_ids": [3]}
    # Saving exactly what GET showed is not a change: no new log row, and the stale row is replaced.
    r = owner.put(url, headers=H, json={"all": False, "category_ids": [3]})
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": [3]}
    assert len(rows(house)) == 1
    assert acct_rows(house) == [(house["hid"], house["ids"]["member"], 3)]
    # Repeating again still logs nothing, while a real change logs once.
    assert owner.put(url, headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert len(rows(house)) == 1
    assert owner.put(url, headers=H, json={"all": False, "category_ids": []}).status_code == 200
    assert rows(house)[-1]["summary"] == "limited Max to no categories"
    assert len(rows(house)) == 2


def test_refused_scope_changes_log_nothing(house):
    c = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    assert c.put(url, headers=H, json={"all": False, "category_ids": [999]}).status_code == 400
    assert c.put(url, headers=H, json={}).status_code == 422
    assert c.put(url, json={"all": False, "category_ids": [3]}).status_code == 403  # no custom header
    assert house["c"]["member"].put(url, headers=H, json={"all": True}).status_code == 403
    assert rows(house) == []


def test_hostile_display_name_is_stored_verbatim_in_the_summary(house):
    name = "<img src=x onerror=alert(1)> مايك 🙂"
    acct = accounts.open_accounts(house["data"])
    acct.execute("UPDATE users SET display_name=? WHERE id=?", (name, house["ids"]["viewer"]))
    acct.close()
    c = house["c"]["owner"]
    assert c.put(scope_url(house["ids"]["viewer"]), headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert rows(house)[-1]["summary"] == f"limited {name} to 1 category"


def test_activity_action_key_is_known(house):
    assert "household.scope" in activity.ACTIONS


# ------------------------------------------------------------------ membership changes

def test_promoting_to_partner_clears_an_old_scope(house):
    owner = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    assert owner.put(url, headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert owner.patch(f"/api/household/members/{house['ids']['member']}", headers=H,
                       json={"role": "partner", "password": PW}).status_code == 200
    assert acct_rows(house) == []
    acct = accounts.open_accounts(house["data"])
    assert acct.execute("SELECT scoped FROM users WHERE id=?", (house["ids"]["member"],)).fetchone()[0] == 0
    assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["member"]}) is None
    acct.close()


def test_ownership_transfer_clears_the_scope_on_both_people(house):
    owner = house["c"]["owner"]
    assert owner.put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    # A stale stored scope on the old Owner must be cleared too.
    acct = accounts.open_accounts(house["data"])
    acct.execute("UPDATE users SET scoped=1 WHERE id=?", (house["ids"]["owner"],))
    acct.execute("INSERT INTO member_scope VALUES (?,?,?)", (house["hid"], house["ids"]["owner"], 4))
    acct.close()
    r = owner.post("/api/household/transfer", headers=H, json={"user_id": house["ids"]["member"], "password": PW})
    assert r.status_code == 200, r.text
    assert acct_rows(house) == []
    acct = accounts.open_accounts(house["data"])
    try:
        for uid in (house["ids"]["member"], house["ids"]["owner"]):
            assert acct.execute("SELECT scoped FROM users WHERE id=?", (uid,)).fetchone()[0] == 0
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["member"]}) is None
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["owner"]}) is None
    finally:
        acct.close()


def test_transfer_then_demotion_starts_from_all_categories(house):
    owner = house["c"]["owner"]
    member = house["c"]["member"]
    assert owner.put(scope_url(house["ids"]["member"]), headers=H, json={"all": False, "category_ids": [3]}).status_code == 200
    assert owner.post("/api/household/transfer", headers=H,
                      json={"user_id": house["ids"]["member"], "password": PW}).status_code == 200
    # The new Owner hands it back, becoming a Partner, and is later demoted to Member.
    assert member.post("/api/household/transfer", headers=H,
                       json={"user_id": house["ids"]["owner"], "password": PW}).status_code == 200
    r = owner.patch(f"/api/household/members/{house['ids']['member']}", headers=H, json={"role": "member"})
    assert r.status_code == 200, r.text
    acct = accounts.open_accounts(house["data"])
    try:
        row = acct.execute("SELECT role, scoped FROM users WHERE id=?", (house["ids"]["member"],)).fetchone()
        assert (row["role"], row["scoped"]) == ("member", 0)
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["member"]}) is None
    finally:
        acct.close()
    assert acct_rows(house) == []
    assert owner.get(scope_url(house["ids"]["member"])).json() == {"all": True, "category_ids": []}


def test_removing_a_member_deletes_their_scope_rows(house):
    owner = house["c"]["owner"]
    assert owner.put(scope_url(house["ids"]["viewer"]), headers=H, json={"all": False, "category_ids": [3, 4]}).status_code == 200
    assert len(acct_rows(house)) == 2
    assert owner.delete(f"/api/household/members/{house['ids']['viewer']}", headers=H).status_code == 200
    assert acct_rows(house) == []
    assert owner.get(scope_url(house["ids"]["viewer"])).status_code == 404


def test_double_submit_and_two_tabs_leave_one_consistent_scope(house):
    url = scope_url(house["ids"]["member"])
    body = {"all": False, "category_ids": [3, 4]}
    errors = []

    def send(c):
        try:
            r = c.put(url, headers=H, json=body)
            if r.status_code != 200:
                errors.append((r.status_code, r.text))
        except Exception as e:  # pragma: no cover - only on a real bug
            errors.append(repr(e))

    threads = [threading.Thread(target=send, args=(house["c"]["owner"],)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert acct_rows(house) == [(house["hid"], house["ids"]["member"], 3), (house["hid"], house["ids"]["member"], 4)]
    assert [r["summary"] for r in rows(house)] == ["limited Max to 2 categories"]


# ------------------------------------------------------------------ properties

EXTRA_CATEGORIES = tuple(range(20, 28))


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ids=st.lists(st.sampled_from(sorted(EXTRA_CATEGORIES + (3, 4))), max_size=15))
def test_property_any_scope_round_trips_sorted_unique(house, ids):
    conn = main.household_conn(house["hid"])
    conn.executemany("INSERT OR IGNORE INTO categories(id, name, grp, sort, default_budget_cents) VALUES (?,?,?,?,?)",
                     [(cid, f"Cat {cid}", "Fun", cid, 0) for cid in EXTRA_CATEGORIES])
    expected = sorted(set(ids))
    c = house["c"]["owner"]
    url = scope_url(house["ids"]["member"])
    r = c.put(url, headers=H, json={"all": False, "category_ids": ids})
    assert r.status_code == 200, r.text
    assert r.json() == {"all": False, "category_ids": expected}
    assert c.get(url).json() == {"all": False, "category_ids": expected}
    acct = accounts.open_accounts(house["data"])
    try:
        assert roles.stored_scope(acct, house["hid"], house["ids"]["member"]) == (False, set(expected))
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids"]["member"]}) == set(expected)
    finally:
        acct.close()
    assert acct_rows(house) == [(house["hid"], house["ids"]["member"], cid) for cid in expected]
    # The same set in another order with duplicates is a no-op and logs nothing.
    n = len(rows(house))
    again = list(reversed(expected)) + expected[:1]
    r = c.put(url, headers=H, json={"all": False, "category_ids": again})
    assert r.status_code == 200 and r.json() == {"all": False, "category_ids": expected}
    assert len(rows(house)) == n


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(role=st.sampled_from(ROLES), scoped=st.booleans(),
       ids=st.sets(st.integers(min_value=1, max_value=2**31 - 1), max_size=8))
def test_property_visible_categories_invariants(house, role, scoped, ids):
    uid = house["ids"][role]
    acct = accounts.open_accounts(house["data"])
    try:
        acct.execute("UPDATE users SET scoped=0 WHERE household_id=?", (house["hid"],))
        acct.execute("DELETE FROM member_scope WHERE household_id=?", (house["hid"],))
        acct.execute("UPDATE users SET scoped=? WHERE id=?", (int(scoped), uid))
        acct.executemany("INSERT INTO member_scope(household_id, user_id, category_id) VALUES (?,?,?)",
                         [(house["hid"], uid, cid) for cid in ids])
        got = roles.visible_categories(acct, house["hid"], {"id": uid})
        if role in ("owner", "partner") or not scoped:
            assert got is None
        else:
            # A scoped person never gets None; an empty stored scope stays the empty set, never all.
            assert got is not None
            assert got == ids
            if not ids:
                assert got == set()
            # A stale dict claiming Owner cannot widen the scope: the database row decides.
            assert roles.visible_categories(acct, house["hid"], {"id": uid, "role": "owner"}) == ids
        # Unknown users and members of another household always fail closed.
        assert roles.visible_categories(acct, house["hid"], {"id": 10**9}) == set()
        assert roles.visible_categories(acct, house["hid"], {"id": house["ids2"]["owner"]}) == set()
        assert roles.visible_categories(acct, house["hid2"], {"id": uid}) == set()
    finally:
        acct.close()


# ------------------------------------------------------------------ migration

def _strip_scope(path):
    """Make an accounts.db look like one from before this change: no scoped column, no table."""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("DROP TABLE member_scope")
    cols = [r[1] for r in c.execute("PRAGMA table_info(users)")]
    assert "scoped" in cols
    if sqlite3.sqlite_version_info >= (3, 35, 0):
        c.execute("ALTER TABLE users DROP COLUMN scoped")
    else:  # pragma: no cover - older SQLite
        pass
    c.commit()
    c.close()


def test_migration_on_a_copy_of_the_demo_database(tmp_path):
    import subprocess
    import sys
    data = tmp_path / "demo"
    env = {"BUDGET_DATA_DIR": str(data), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "tools/demo.py", "--data", str(data), "--months", "2"], env=env,
                   check=True, capture_output=True, timeout=300)
    _strip_scope(accounts.accounts_path(data))
    check = sqlite3.connect(accounts.accounts_path(data))
    assert not check.execute("SELECT 1 FROM sqlite_master WHERE name='member_scope'").fetchone()
    assert "scoped" not in [r[1] for r in check.execute("PRAGMA table_info(users)")]
    before = {r[0]: r[1:] for r in check.execute(
        "SELECT id, username, display_name, password_hash, household_id, role, theme FROM users")}
    sessions_before = check.execute("SELECT count(*) FROM sessions").fetchone()[0]
    check.close()

    for _ in range(2):   # idempotent: a second start changes nothing
        a = accounts.open_accounts(data)
        assert a.execute("SELECT count(*) FROM member_scope").fetchone()[0] == 0
        a.close()

    check = sqlite3.connect(accounts.accounts_path(data))
    after = {r[0]: r[1:] for r in check.execute(
        "SELECT id, username, display_name, password_hash, household_id, role, theme FROM users")}
    assert after == before
    assert check.execute("SELECT count(*) FROM sessions").fetchone()[0] == sessions_before
    assert check.execute("SELECT count(*) FROM users WHERE scoped != 0").fetchone()[0] == 0
    assert check.execute("PRAGMA foreign_key_check").fetchall() == []
    row = check.execute("SELECT id, household_id, role FROM users WHERE role='member' LIMIT 1").fetchone()
    check.close()
    a = accounts.open_accounts(data)
    if row is not None:
        assert roles.visible_categories(a, row[1], {"id": row[0]}) is None   # nobody is scoped after the upgrade
    # Saving a scope on the migrated file survives the next start.
    a.close()
    a = sqlite3.connect(accounts.accounts_path(data))
    a.execute("PRAGMA foreign_keys=ON")
    row = a.execute("SELECT id, household_id FROM users WHERE role IN ('member','viewer') LIMIT 1").fetchone()
    assert row is not None   # the demo household has a Member
    a.execute("UPDATE users SET scoped=1 WHERE id=?", (row[0],))
    a.execute("INSERT INTO member_scope(household_id, user_id, category_id) VALUES (?,?,1)", (row[1], row[0]))
    a.commit()
    a.close()
    a = accounts.open_accounts(data)
    assert roles.stored_scope(a, row[1], row[0]) == (False, {1})
    assert a.execute("PRAGMA foreign_key_check").fetchall() == []
    a.close()


def test_fresh_database_has_scope_schema(tmp_path):
    a = accounts.open_accounts(tmp_path)
    cols = {r[1] for r in a.execute("PRAGMA table_info(users)")}
    assert "scoped" in cols
    sql = a.execute("SELECT sql FROM sqlite_master WHERE name='member_scope'").fetchone()[0]
    assert "PRIMARY KEY (household_id, user_id, category_id)" in sql
    assert a.execute("PRAGMA foreign_key_check").fetchall() == []
    a.close()
