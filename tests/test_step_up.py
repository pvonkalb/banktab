"""Changing the email, creating an AI key and downloading a backup need the password again
(and a 2FA code when 2FA is on). A stolen session cookie alone must not be enough."""
import pytest
from fastapi.testclient import TestClient

from app import accounts, main, totp
from tests.test_accounts import PW, client_for, env, link_token  # noqa: F401  (env is a fixture)
from tests.test_api import H, make_household

# Each action: (name, call(client, extra_json) -> response). `extra` carries password / code.
ACTIONS = {
    "email": lambda c, x: c.patch("/api/account", headers=H, json={"email": "new@example.com", **x}),
    "ai_key": lambda c, x: c.post("/api/ai-keys", headers=H, json={"name": "t", **x}),
    "backup": lambda c, x: c.post("/api/household/backup", headers=H, json=x),
    # an invite adds a login, so it is gated too (invite -> join -> promote got around the rest)
    "invite": lambda c, x: c.post("/api/household/invites", headers=H, json={"email": "", **x}),
}
ALL = list(ACTIONS)


@pytest.fixture
def owner(env):
    data, sent = env
    make_household(data, "Sam & Alex", "sam")
    return client_for("sam"), sent


def turn_on_2fa(c):
    secret = c.post("/api/account/2fa/start", headers=H, json={"password": PW}).json()["secret"]
    step = totp.current_step()
    c.post("/api/account/2fa/enable", headers=H, json={"code": totp.code_at(secret, step)})
    return secret, step


def test_SEC_changing_email_needs_the_password(owner):
    c, sent = owner
    assert ACTIONS["email"](c, {}).status_code == 403
    assert c.get("/api/state").json()["user"]["email"] in (None, "")
    assert sent == []   # nothing was emailed on a refused change


@pytest.mark.parametrize("name", ALL)
def test_no_password_is_403(owner, name):
    c, _ = owner
    for blank in ({}, {"password": ""}, {"password": None}):
        assert ACTIONS[name](c, blank).status_code == 403
    assert c.get("/api/ai-keys").json()["keys"] == []


@pytest.mark.parametrize("name", ALL)
def test_wrong_password_is_401_then_rate_limited(owner, name):
    c, _ = owner
    r = ACTIONS[name](c, {"password": "nope nope nope"})
    assert r.status_code == 401 and "password" in r.json()["detail"].lower()
    for _ in range(4):
        ACTIONS[name](c, {"password": "nope nope nope"})
    # five wrong tries used the budget: even the right password is refused for now
    assert ACTIONS[name](c, {"password": PW}).status_code == 429


@pytest.mark.parametrize("name", ALL)
def test_right_password_works(owner, name):
    c, sent = owner
    r = ACTIONS[name](c, {"password": PW})
    assert r.status_code == 200, r.text
    if name == "backup":
        assert r.content[:16] == b"SQLite format 3\x00"
    if name == "ai_key":
        assert r.json()["key"].startswith("btai_")
    if name == "email":
        assert r.json()["verify_sent"] and sent[-1][0] == "new@example.com"


@pytest.mark.parametrize("name", ALL)
def test_2fa_on_needs_a_code_and_a_code_is_single_use(owner, name):
    c, _ = owner
    secret, step = turn_on_2fa(c)
    assert ACTIONS[name](c, {"password": PW}).status_code == 403            # no code
    assert ACTIONS[name](c, {"password": PW, "code": "000000"}).status_code == 401
    good = totp.code_at(secret, step + 1)
    assert ACTIONS[name](c, {"password": PW, "code": good}).status_code == 200
    assert ACTIONS[name](c, {"password": PW, "code": good}).status_code == 401   # same code again


def test_no_session_is_401_and_get_backup_is_gone(owner):
    c, _ = owner
    assert c.get("/api/household/backup").status_code in (404, 405)   # no password-free path, no token in a URL
    anon = TestClient(main.app)
    assert anon.post("/api/household/backup", headers=H, json={"password": PW}).status_code == 401


ALEX_PW = "alexs passphrase"


def join_as_member(c):
    """Alex joins with an invite (made properly, with the owner's password). Returns (client, user id)."""
    link = c.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW}).json()["link"]
    m = TestClient(main.app)
    m.post("/api/join", headers=H, json={"token": link_token(link), "name": "Alex", "email": "alex@example.com",
                                          "password": ALEX_PW})
    return m, m.get("/api/state").json()["user"]["id"]


def test_member_still_cannot_download_a_backup(owner):
    c, _ = owner
    m, _ = join_as_member(c)
    assert m.post("/api/household/backup", headers=H, json={"password": "alexs passphrase"}).status_code == 403


def test_email_change_notifies_the_old_address_without_a_link(owner):
    c, sent = owner
    c.patch("/api/account", headers=H, json={"email": "sam@example.com", "password": PW})
    p = c  # confirm the first address
    p.post("/api/verify", headers=H, json={"token": link_token(sent[-1][2])})
    sent.clear()
    r = c.patch("/api/account", headers=H, json={"email": "sam2@example.com", "password": PW})
    assert r.status_code == 200
    (old_to, _, old_body), (new_to, _, new_body) = sent
    assert old_to == "sam@example.com" and new_to == "sam2@example.com"
    assert "token=" not in old_body and "http" not in old_body and "sam2@example.com" in old_body
    assert "token=" in new_body


def test_other_account_edits_need_no_password(owner):
    c, _ = owner
    assert c.patch("/api/account", headers=H, json={"theme": "paper", "display_name": "Sam B"}).status_code == 200
    # re-saving the same email is not a change
    assert c.patch("/api/account", headers=H, json={"email": ""}).status_code == 200


def test_hostile_password_values(owner):
    c, _ = owner
    for pw in ("' OR 1=1--", "<img src=x onerror=alert(1)>", "../../etc/passwd", "​", "x" * 5000, "密码"):
        assert ACTIONS["ai_key"](c, {"password": pw}).status_code in (401, 422, 429)
    assert c.get("/api/ai-keys").json()["keys"] == []


def test_making_someone_partner_needs_the_password(owner):
    c, _ = owner
    m, uid = join_as_member(c)
    promote = lambda x: c.patch(f"/api/household/members/{uid}", headers=H, json={"role": "partner", **x})
    assert promote({}).status_code == 403
    r = promote({"password": "nope nope nope"})
    assert r.status_code == 401 and "password" in r.json()["detail"].lower()
    assert m.get("/api/state").json()["user"]["role"] == "member"   # nothing changed on a refusal
    assert promote({"password": PW}).status_code == 200
    assert m.get("/api/state").json()["user"]["role"] == "partner"
    # taking power away needs no password (it can't help an attacker)
    assert c.patch(f"/api/household/members/{uid}", headers=H, json={"role": "member"}).status_code == 200
    # a member can't promote anyone, even with their own password
    me = c.get("/api/state").json()["user"]["id"]
    assert m.patch(f"/api/household/members/{me}", headers=H, json={"role": "owner", "password": ALEX_PW}).status_code == 403


def test_making_someone_partner_with_2fa_needs_a_fresh_code(owner):
    c, _ = owner
    _, uid = join_as_member(c)
    secret, step = turn_on_2fa(c)
    promote = lambda x: c.patch(f"/api/household/members/{uid}", headers=H, json={"role": "partner", **x})
    assert promote({"password": PW}).status_code == 403
    good = totp.code_at(secret, step + 1)
    assert promote({"password": PW, "code": good}).status_code == 200
    assert promote({"password": PW, "code": good}).status_code == 401   # same code again


def test_SEC_cookie_alone_cannot_invite_join_and_promote(owner):
    """The invite-join-promote bypass: with only the owner's cookie, invite yourself, join with your own password,
    make that login an owner, then use your own password for the backup. Each step is now refused."""
    c, _ = owner
    assert c.post("/api/household/invites", headers=H, json={}).status_code == 403
    assert c.post("/api/household/invites", headers=H, json={"email": "evil@example.com"}).status_code == 403
    assert c.get("/api/household").json()["invites"] == []
    # even if a member already exists (joined honestly), the cookie can't make them owner
    _, uid = join_as_member(c)
    assert c.patch(f"/api/household/members/{uid}", headers=H, json={"role": "owner"}).status_code == 403
