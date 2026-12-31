"""Key flows, end to end in a real browser, including the misuse a real person adds by accident.

- first run: the setup code from the server log, the first account, the setup wizard
- signup -> verify -> forgot -> reset, following the links from the emails the server prints (no SMTP set)
- login with the two-step code
- close and reopen a month, double-clicking Close (one effect only)
- double-click "Save entry" on Add (one entry only)
- CSV import: upload -> map columns -> review -> commit, and a refresh before committing (nothing added)
- join a household from a valid invite link, and the link works only once
- log out: the cookie is gone, the next API call is 401, and Back shows no figures

Each server here is its own process on its own data, frozen to TODAY (tests/browser/frozen_server.py), with the
browser clock frozen to match. They never touch the shared `server` the other browser tests use.
"""
import re
import time

import pytest
from playwright.sync_api import expect

from .conftest import ROOT, Page, build_demo, launch

TODAY = "2026-12-15"
CLOCK = "2026-12-15T12:00:00Z"
PASSWORD = "correct horse battery 7"


def new_page(browser, base, **opts) -> Page:
    pg = Page(browser.new_context(timezone_id="UTC", viewport={"width": 1280, "height": 900}, **opts), base)
    pg.p.clock.set_fixed_time(CLOCK)
    return pg


EXPECTED_401 = re.compile(r"^Failed to load resource: the server responded with a status of 401 ")


def drop_expected_401(pg: Page):
    """Logged-out screens ask the server who you are and get a 401 on purpose; any other console error still fails."""
    pg.errors[:] = [e for e in pg.errors if not EXPECTED_401.match(e)]


def finish(pg: Page):
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def emailed_link(srv, to: str, route: str, timeout=10.0) -> str:
    """The newest `#/<route>?token=` link in an email to `to`, from the server's printed log."""
    pat = re.compile(r"--- email to " + re.escape(to) + r":[^\n]*\n(.*?)\n---", re.S)
    end = time.time() + timeout
    while time.time() < end:
        links = [m for body in pat.findall(srv.output()) for m in re.findall(r"#/" + route + r"\?token=[^\s]+", body)]
        if links:
            return links[-1]
        time.sleep(0.1)
    raise AssertionError(f"no {route} email to {to} in the server log")


def api_login(pg: Page, user: str, password: str):
    r = pg.p.request.post(pg.base + "api/login", data={"username": user, "password": password}, headers={"X-Budget": "1"})
    assert r.ok, r.text()
    return r.json()


def ui_login(pg: Page, user: str, password: str):
    pg.go("#/login")
    pg.p.get_by_label("Email or username").fill(user)
    pg.p.get_by_label("Password", exact=True).fill(password)
    pg.p.get_by_role("button", name="Log in").click()


def get(pg: Page, path: str):
    return pg.p.request.get(pg.base + path.lstrip("/"))


# ------------------------------------------------------------------ servers

@pytest.fixture(scope="module")
def fresh_srv(tmp_path_factory):
    """A brand-new install: no accounts yet."""
    data = tmp_path_factory.mktemp("flows-fresh")
    with launch(data, TODAY) as srv:
        yield srv


@pytest.fixture(scope="module")
def demo_srv(tmp_path_factory):
    """The made-up demo household, with sign-ups open. Yields (server, demo password)."""
    data = tmp_path_factory.mktemp("flows-demo")
    password = build_demo(data, TODAY)
    with launch(data, TODAY, BUDGET_SIGNUP="open") as srv:
        yield srv, password


@pytest.fixture
def demo_page(browser, demo_srv):
    srv, password = demo_srv
    pg = new_page(browser, srv.base)
    api_login(pg, "mike", password)
    yield pg
    finish(pg)


# ------------------------------------------------------------------ first run + setup wizard

def test_first_run_then_setup_wizard(browser, fresh_srv):
    pg = new_page(browser, fresh_srv.base)
    pg.go("#/login")
    expect(pg.p.get_by_role("heading", name="Welcome! Create the first account")).to_be_visible()
    code = re.search(r"setup code: ([0-9A-F]{4}-[0-9A-F]{4})", fresh_srv.output()).group(1)
    pg.p.get_by_label("Setup code").fill(code)
    pg.p.get_by_label("Your name").fill("Ada")
    pg.p.get_by_label("Email or username").fill("ada@example.test")
    pg.p.get_by_label("Password", exact=True).fill(PASSWORD)
    pg.p.get_by_role("button", name="Create account").click()
    expect(pg.p.get_by_role("heading", name="Set up your budget")).to_be_visible()
    pg.p.get_by_role("button", name="Start budgeting").click()
    expect(pg.p).to_have_url(re.compile(r"#/bank"))
    state = pg.api("GET", "/api/state")
    assert state["household"]["setup_done"] and state["categories"], "the wizard's starter categories were saved"
    assert state["today"] == TODAY
    finish(pg)


def test_setup_code_is_single_use(browser, fresh_srv):
    """After the first account exists, the welcome form is gone: the login form is back."""
    pg = new_page(browser, fresh_srv.base)
    pg.go("#/login")
    expect(pg.p.get_by_role("heading", name="Log in")).to_be_visible()
    finish(pg)


# ------------------------------------------------------------------ join from an invite

def test_join_from_a_valid_invite(browser, demo_page, demo_srv):
    """Mike makes an invite link, a new person opens it, makes a login and lands in Mike's household.
    No SMTP here, so the one-time link itself is the proof and they go straight in."""
    owner = demo_page
    password = demo_srv[1]
    household = owner.api("GET", "/api/household")
    link = owner.api("POST", "/api/household/invites", {"email": "", "password": password})["link"]
    path = link[link.index("#/join?token="):]
    pg = new_page(browser, owner.base)
    pg.go(path)
    expect(pg.p.get_by_role("heading", name=re.compile(r"^Join "))).to_be_visible()
    pg.p.get_by_label("Your name").fill("Lí Wèi")
    pg.p.get_by_label("Email").fill("flow.join@example.test")
    pg.p.get_by_label("Password", exact=True).fill(PASSWORD)
    pg.p.get_by_role("button", name="Join").click()
    expect(pg.p).to_have_url(re.compile(r"#/bank"))
    me = pg.api("GET", "/api/state")
    assert me["user"]["display_name"] == "Lí Wèi"
    members = owner.api("GET", "/api/household")["members"]
    assert "Lí Wèi" in [m["display_name"] for m in members], "the new person is in Mike's household"
    assert len(members) == len(household["members"]) + 1
    drop_expected_401(pg)
    finish(pg)
    # The link is single use: opening it again is refused.
    again = new_page(browser, owner.base)
    again.go(path)
    expect(again.p.get_by_role("heading", name="That invite didn't work")).to_be_visible()
    again.errors[:] = [e for e in again.errors if not re.match(r"^Failed to load resource: the server responded with a status of (400|401|404) ", e)]
    finish(again)


# ------------------------------------------------------------------ signup -> verify -> forgot -> reset

def test_signup_verify_forgot_reset(browser, demo_srv):
    srv, _ = demo_srv
    email = "flow.signup@example.test"
    pg = new_page(browser, srv.base)
    pg.go("#/signup")
    pg.p.get_by_label("Your name").fill("Zoë Ñúñez")
    pg.p.get_by_label("Email").fill(email)
    pg.p.get_by_label("Password", exact=True).fill(PASSWORD)
    pg.p.get_by_role("button", name="Create account").click()
    expect(pg.p.get_by_role("heading", name="Check your email")).to_be_visible()

    pg.go(emailed_link(srv, email, "verify"))
    expect(pg.p.get_by_role("heading", name="Set up your budget")).to_be_visible()
    assert pg.api("GET", "/api/me")["email"] == email

    pg.api("POST", "/api/logout")
    pg.go("#/forgot")
    pg.p.get_by_label("Email").fill(email)
    pg.p.get_by_role("button", name="Send link").click()
    expect(pg.p.get_by_role("heading", name="Check your email")).to_be_visible()

    pg.go(emailed_link(srv, email, "reset"))
    expect(pg.p.get_by_role("heading", name="Choose a new password")).to_be_visible()
    new_password = PASSWORD + " new"
    pg.p.get_by_label("New password").fill(new_password)
    pg.p.get_by_role("button", name="Save password").click()
    expect(pg.p.get_by_role("heading", name="Set up your budget")).to_be_visible()

    # The old password no longer works; the new one does, through the real login form.
    pg.api("POST", "/api/logout")
    r = pg.p.request.post(srv.base + "api/login", data={"username": email, "password": PASSWORD}, headers={"X-Budget": "1"})
    assert r.status == 401
    ui_login(pg, email, new_password)
    expect(pg.p.get_by_role("heading", name="Set up your budget")).to_be_visible()

    # A reset link works once.
    link = emailed_link(srv, email, "reset")
    r = pg.p.request.post(srv.base + "api/reset", data={"token": link.split("token=")[1], "password": PASSWORD + " again"},
                          headers={"X-Budget": "1"})
    assert r.status == 400
    drop_expected_401(pg)
    finish(pg)


# ------------------------------------------------------------------ two-step login

def test_login_with_two_step_code(browser, demo_srv):
    import sys
    sys.path.insert(0, str(ROOT))
    from app import totp

    srv, password = demo_srv
    setup = new_page(browser, srv.base)
    api_login(setup, "sarah", password)
    secret = setup.api("POST", "/api/account/2fa/start", {"password": password})["secret"]
    step = totp.current_step()
    setup.api("POST", "/api/account/2fa/enable", {"code": totp.code_at(secret, step)})
    finish(setup)

    pg = new_page(browser, srv.base)
    ui_login(pg, "sarah", password)
    expect(pg.p.get_by_role("heading", name="Enter your code")).to_be_visible()
    assert get(pg, "/api/state").status == 401, "the password alone must not log you in"
    # The code used to switch it on can't be replayed; the next one (still inside the window) works.
    pg.p.get_by_label("Code").fill(totp.code_at(secret, step + 1))
    pg.p.get_by_role("button", name="Continue").click()
    expect(pg.p).not_to_have_url(re.compile(r"#/login"))
    expect(pg.p.locator("header.top, nav").first).to_be_visible()
    assert get(pg, "/api/state").ok
    finish(pg)


# ------------------------------------------------------------------ close and reopen a month

def test_close_then_reopen_month_double_click_closes_once(demo_page):
    state = demo_page.api("GET", "/api/state")
    opens = [m["ym"] for m in state["months"] if m["status"] == "open"]
    ym = opens[0]
    closed_before = sum(m["status"] == "closed" for m in state["months"])
    demo_page.go(f"#/month/{ym}")
    demo_page.p.get_by_role("button", name=re.compile(r"^Close (month|early)$")).click()
    dialog = demo_page.p.locator(".modal-bg")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name=re.compile(r"^Close ")).last.dblclick()
    expect(demo_page.p.get_by_text(re.compile(r" closed$")).first).to_be_visible()
    after = demo_page.api("GET", "/api/state")["months"]
    assert next(m["status"] for m in after if m["ym"] == ym) == "closed"
    assert sum(m["status"] == "closed" for m in after) == closed_before + 1, "a double-click closed one month only"

    demo_page.go(f"#/month/{ym}")
    demo_page.p.get_by_role("button", name="Reopen").first.click()
    demo_page.p.locator(".modal-bg").get_by_role("button", name="Reopen").click()
    expect(demo_page.p.get_by_text("Reopened")).to_be_visible()
    after = demo_page.api("GET", "/api/state")["months"]
    assert next(m["status"] for m in after if m["ym"] == ym) == "open"


# ------------------------------------------------------------------ double-click Save entry

def test_double_click_save_entry_adds_one(demo_page):
    desc = "flow doubleclick tea"
    demo_page.go("#/add")
    demo_page.p.get_by_label("Amount").fill("3.10")
    demo_page.p.locator(".field .ac-wrap input").fill(desc)
    demo_page.p.keyboard.press("Escape")
    demo_page.p.locator("#add-cat").select_option(index=1)
    demo_page.p.get_by_role("button", name="Save entry").dblclick()
    expect(demo_page.p.get_by_text("Added $3.10").first).to_be_visible()
    assert len(demo_page.api("GET", "/api/transactions?q=flow%20doubleclick%20tea")) == 1


# ------------------------------------------------------------------ CSV import

def _upload(pg: Page, tmp_path, tag: str, n=2):
    csv = tmp_path / f"{tag}.csv"
    lines = ["Date,Description,Amount"] + [f"12/{10 + i}/2026,{tag} STORE {i},-{11 + i}.{37 + i}" for i in range(n)]
    csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    pg.go("#/settings?tab=import")
    pg.p.locator('input[aria-label="Bank CSV file"]').set_input_files(str(csv))
    pg.p.get_by_role("button", name="Next: review rows").click()
    rows = pg.p.locator('select[aria-label="Category"]')
    expect(rows).to_have_count(n)
    # A row that looks like a demo entry goes in the folded "Already logged" list, unticked: leave it there.
    for i in range(n):
        if rows.nth(i).is_visible():
            rows.nth(i).select_option(index=1)


def test_csv_import_upload_preview_commit(demo_page, tmp_path):
    _upload(demo_page, tmp_path, "FLOWIMP")
    expect(demo_page.p.get_by_text("Not logged yet (2)")).to_be_visible()
    demo_page.p.get_by_role("button", name="Add ticked rows").dblclick()
    expect(demo_page.p.get_by_text("Added 2 entries")).to_be_visible()
    assert len(demo_page.api("GET", "/api/transactions?q=FLOWIMP")) == 2, "a double-click committed once"


def test_csv_import_refresh_before_commit_adds_nothing(demo_page, tmp_path):
    _upload(demo_page, tmp_path, "FLOWREFRESH", n=3)
    demo_page.p.reload()
    expect(demo_page.p.locator('input[aria-label="Bank CSV file"]')).to_be_visible()
    assert demo_page.api("GET", "/api/transactions?q=FLOWREFRESH") == [], "no half commit"


# ------------------------------------------------------------------ log out

def test_logout_clears_cookie_and_back_shows_nothing(demo_page):
    demo_page.go("#/bank")
    expect(demo_page.p.get_by_role("button", name=re.compile(r"^Month: "))).to_be_visible()
    assert any(c["name"] == "budget_session" for c in demo_page.ctx.cookies())
    r = demo_page.p.request.post(demo_page.base + "api/logout", headers={"X-Budget": "1"})
    assert r.ok
    assert not any(c["name"] == "budget_session" for c in demo_page.ctx.cookies()), "cookie gone"
    assert get(demo_page, "/api/state").status == 401
    demo_page.go("#/settings")
    demo_page.go("#/bank")
    demo_page.p.go_back()
    expect(demo_page.p.get_by_role("heading", name="Log in")).to_be_visible()
    expect(demo_page.p.get_by_role("button", name=re.compile(r"^Month: "))).to_have_count(0)
    expect(demo_page.p.locator(".money, td.r")).to_have_count(0)
    drop_expected_401(demo_page)


def test_logout_button_in_the_menu(browser, demo_srv):
    srv, password = demo_srv
    pg = new_page(browser, srv.base)
    api_login(pg, "mike", password)
    pg.go("#/settings?tab=account")
    pg.p.get_by_role("button", name="Log out").last.click()
    expect(pg.p).to_have_url(re.compile(r"#/login"))
    assert get(pg, "/api/state").status == 401
    finish(pg)
