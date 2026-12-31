"""The CSV exports ask for the password again (and a 2FA code when 2FA is on), the same way the other step-up prompts
does for the backup. A stolen session cookie alone must not be able to download a household's history."""
import pytest
from fastapi.testclient import TestClient

from app import main, totp
from app.main import sha
from tests.test_accounts import PW, client_for, env  # noqa: F401  (env is a fixture)
from tests.test_api import H, make_household
from tests.test_step_up import ACTIONS, ALEX_PW, join_as_member, turn_on_2fa


def _setup(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = client_for("sam")
    tag = c.post("/api/tags", headers=H, json={"name": "Medical", "kind": "tax"}).json()["id"]
    c.post("/api/records", headers=H, json={"amount_cents": 12500, "description": "clinic visit", "tag_ids": [tag],
                                            "date": "2026-03-02"})
    return c, tag


@pytest.fixture
def sam(env):
    return _setup(env)


def exports(tag):
    # (name, call(client, extra) -> response)
    return {
        "all": lambda c, x, h=H: c.post("/api/export.csv", headers=h, json=x),
        "tag": lambda c, x, h=H: c.post(f"/api/tags/{tag}/export.csv", headers=h, json=x),
        "tag_year": lambda c, x, h=H: c.post(f"/api/tags/{tag}/export.csv", headers=h, json={"year": "2026", **x}),
    }


NAMES = ["all", "tag", "tag_year"]


def is_file(r):
    return r.headers.get("content-type", "").startswith("text/csv") or "clinic visit" in r.text


@pytest.mark.parametrize("name", NAMES)
def test_no_password_is_403(sam, name):
    c, tag = sam
    for blank in ({}, {"password": ""}, {"password": None}):
        r = exports(tag)[name](c, blank)
        assert r.status_code == 403 and not is_file(r)
        assert "password" in r.json()["detail"].lower()


@pytest.mark.parametrize("name", NAMES)
def test_wrong_password_is_refused_and_counts_toward_the_limit(sam, name):
    # The step-up answer for a wrong password is 401 (403 means nothing was sent): kept the same here.
    c, tag = sam
    r = exports(tag)[name](c, {"password": "nope nope nope"})
    assert r.status_code == 401 and not is_file(r) and "password" in r.json()["detail"].lower()
    for _ in range(4):
        exports(tag)[name](c, {"password": "nope nope nope"})
    r = exports(tag)[name](c, {"password": PW})
    assert r.status_code == 429 and not is_file(r)


def test_export_guesses_share_the_bucket_with_other_password_prompts(sam):
    c, tag = sam
    for _ in range(3):
        exports(tag)["all"](c, {"password": "wrong"})
    for _ in range(2):
        ACTIONS["backup"](c, {"password": "wrong"})
    # five wrong tries spread over two screens still use the one budget of 5
    assert ACTIONS["ai_key"](c, {"password": PW}).status_code == 429
    assert exports(tag)["tag"](c, {"password": PW}).status_code == 429


@pytest.mark.parametrize("name", NAMES)
def test_right_password_gives_the_csv(sam, name):
    c, tag = sam
    r = exports(tag)[name](c, {"password": PW})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.text.splitlines()[0].startswith("date,month,category") and "clinic visit" in r.text


def test_tag_year_filter_still_works(sam):
    c, tag = sam
    assert "clinic visit" not in exports(tag)["tag"](c, {"password": PW, "year": "2019"}).text
    assert exports(tag)["tag"](c, {"password": PW, "year": "2026"}).headers["content-disposition"]\
        .split(";")[1].strip().endswith('-2026.csv"')
    for bad in ("26", "20266", "", " ", "2026-01", "' OR 1=1--", "../../etc/passwd", "<img src=x onerror=alert(1)>"):
        assert exports(tag)["tag"](c, {"password": PW, "year": bad}).status_code == 422


def test_unknown_tag_is_404_only_after_the_password(sam):
    c, _ = sam
    # no password: the same 403 as a real tag, so ids can't be probed without it
    assert c.post("/api/tags/9999/export.csv", headers=H, json={}).status_code == 403
    assert c.post("/api/tags/9999/export.csv", headers=H, json={"password": PW}).status_code == 404


@pytest.mark.parametrize("name", NAMES)
def test_2fa_on_needs_a_code_and_a_code_is_single_use(sam, name):
    c, tag = sam
    secret, step = turn_on_2fa(c)
    call = exports(tag)[name]
    r = call(c, {"password": PW})
    assert r.status_code == 403 and "code" in r.json()["detail"].lower() and not is_file(r)
    assert call(c, {"password": PW, "code": "   "}).status_code == 403
    assert call(c, {"password": PW, "code": "000000"}).status_code == 401
    good = totp.code_at(secret, step + 1)
    assert call(c, {"password": PW, "code": good}).status_code == 200
    r = call(c, {"password": PW, "code": good})           # replayed: the same code a second time
    assert r.status_code == 401 and not is_file(r)


@pytest.mark.parametrize("name", NAMES)
def test_missing_csrf_header_is_403(sam, name):
    c, tag = sam
    for h in ({}, {"X-Budget": "0"}):
        r = exports(tag)[name](c, {"password": PW}, h)
        assert r.status_code == 403 and not is_file(r)


def test_old_get_links_never_give_the_file(sam):
    c, tag = sam
    anon = TestClient(main.app)
    for client in (c, anon):
        for url in ("/api/export.csv", f"/api/tags/{tag}/export.csv", f"/api/tags/{tag}/export.csv?year=2026",
                    f"/api/export.csv?password={PW}"):
            r = client.get(url)
            assert r.status_code == 405 and not is_file(r)
            assert "password" in r.json()["detail"] and r.headers["allow"] == "POST"


def test_no_session_is_401(sam):
    _, tag = sam
    anon = TestClient(main.app)
    for name in NAMES:
        r = exports(tag)[name](anon, {"password": PW})
        assert r.status_code == 401 and not is_file(r)


def test_session_that_expired_mid_dialog(sam):
    c, tag = sam
    # the box is open, then the session runs out (or is signed out from another device)
    main._acct.execute("UPDATE sessions SET expires_at = datetime('now', '-1 minute')")
    r = exports(tag)["all"](c, {"password": PW})
    assert r.status_code == 401 and r.json()["detail"] == "Please log in" and not is_file(r)


def test_a_display_key_cannot_export(sam):
    c, tag = sam
    key = "btdisp_test_only_key"
    acct = main._acct
    hid = acct.execute("SELECT household_id FROM users WHERE username='sam'").fetchone()[0]
    acct.execute("INSERT INTO display_keys(token_hash, household_id, name) VALUES (?,?,?)", (sha(key), hid, "Hall"))
    anon = TestClient(main.app)
    auth = {**H, "Authorization": f"Bearer {key}"}
    for name in NAMES:
        r = exports(tag)[name](anon, {"password": PW}, auth)
        assert r.status_code == 401 and not is_file(r)
    assert anon.get("/api/display/summary", headers={"Authorization": f"Bearer {key}"}).status_code == 200


def test_a_partner_exports_with_their_own_password(sam):
    c, tag = sam
    m, uid = join_as_member(c)
    r = exports(tag)["all"](m, {"password": ALEX_PW})
    assert r.status_code == 403 and "(Member)" in r.json()["detail"]      # Members can't export
    assert c.patch(f"/api/household/members/{uid}", headers=H, json={"role": "partner", "password": PW}).status_code == 200
    assert exports(tag)["all"](m, {"password": PW}).status_code == 401     # not the owner's password
    assert exports(tag)["all"](m, {"password": ALEX_PW}).status_code == 200


def test_double_submit_is_harmless(sam):
    c, tag = sam
    a = exports(tag)["all"](c, {"password": PW})
    b = exports(tag)["all"](c, {"password": PW})
    assert a.status_code == b.status_code == 200 and a.text == b.text


@pytest.mark.parametrize("pw", ["🔐🏦 my budget 💸", "كلمة السر", "‮drowssap", "pass​word", "密码",
                                "' OR 1=1--", "<img src=x onerror=alert(1)>", "../../etc/passwd", "x" * 200])
def test_hostile_wrong_passwords_never_give_the_file(sam, pw):
    c, tag = sam
    r = exports(tag)["all"](c, {"password": pw})
    assert r.status_code in (401, 429) and not is_file(r)


def test_a_1000_character_password_is_rejected_cleanly(sam):
    c, tag = sam
    r = exports(tag)["all"](c, {"password": "p" * 1000})
    assert r.status_code == 422 and not is_file(r)


def test_unusual_passwords_work_when_they_are_right(env):
    data, _ = env
    for i, pw in enumerate(["🔐🏦 my budget 💸", "كلمة السر الطويلة", "x" * 200]):
        make_household(data, f"H{i}", f"user{i}", password=pw)
        c = client_for(f"user{i}", password=pw)
        assert c.post("/api/export.csv", headers=H, json={"password": pw}).status_code == 200


@pytest.mark.parametrize("year", ["\u0662\u0660\u0662\u0666", "\uff12\uff10\uff12\uff16", "\u06f2\u06f0\u06f2\u06f6",
                                  "\u0968\u0966\u0968\u096c"])
def test_year_in_non_ascii_digits_is_422_not_500(sam, year):
    # Arabic-Indic, full-width, Persian and Devanagari 2026. \\d would accept them and crash the header.
    c, tag = sam
    r = exports(tag)["tag"](c, {"password": PW, "year": year})
    assert r.status_code == 422 and not is_file(r)


def test_tracker_rows_without_step_up(sam):
    """Pins a KNOWN, documented gap (SECURITY.md CSV paragraph, decision 0018): the step-up stops the
    one-request *file*, not reading. The tracker screen lists every row of a tracker with the session alone, and
    searches return up to 2,000 rows each. Gating these screen APIs would break the app; an idle timeout and a device
    list) is the real fix. If this test starts failing because the gap was closed, update those docs too."""
    c, tag = sam
    c.post("/api/records", headers=H, json={"amount_cents": 990, "description": "pharmacy", "tag_ids": [tag],
                                            "date": "2026-04-09", "notes": "private note"})
    assert exports(tag)["tag"](c, {}).status_code == 403
    csv_lines = [x for x in exports(tag)["tag"](c, {"password": PW}).text.splitlines()[1:] if x.strip()]
    rows = c.get(f"/api/transactions?tag_id={tag}").json()
    assert len(rows) == len(csv_lines) == 2
    assert {"notes", "entered_by_name"} <= set(rows[0])
    assert "private note" in {x["notes"] for x in rows}


def test_head_on_old_links_is_405_with_allow_post(sam):
    # HEAD used to fall through to the router's 405 with "Allow: GET", which points link checkers the wrong way.
    c, tag = sam
    for url in ("/api/export.csv", f"/api/tags/{tag}/export.csv", f"/api/tags/{tag}/export.csv?year=2026"):
        r = c.head(url)
        assert r.status_code == 405 and r.headers["allow"] == "POST" and not r.content
