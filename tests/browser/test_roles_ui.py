"""Household roles in the UI (docs/DECISIONS/0021-household-roles.md).

Settings -> Household shows each person's role with a one-line description and a picker that offers
only what the current user may grant; controls a role can't use are hidden or disabled on every
screen. Each test gets its own demo household with an Owner, a Partner, two Members and a Viewer,
created through the real invite link flow.
"""
from __future__ import annotations

import importlib.util
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = {"width": 1280, "height": 900}
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
PW = "a long enough passphrase"
DESCRIBE = {
    "owner": "Can do everything, including handing over the household or deleting it.",
    "partner": "Runs the budget with the Owner. Can invite people as Member or Viewer.",
    "member": "Can see the budget and add spending. Can change only what they added.",
    "viewer": "Can see the budget and balances. Can't change anything.",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(data):
    port = _free_port()
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1", "BANKTAB_NO_PRICES": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}/"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "api/health", timeout=1)
            return proc, base
        except OSError:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("Banktab didn't start")


@pytest.fixture(scope="module")
def roles_env(browser, tmp_path_factory):
    """A demo household plus Pat (Partner), Max and Mia (Members) and Viv (Viewer), invited through the API."""
    data = tmp_path_factory.mktemp("roles-data")
    spec = importlib.util.spec_from_file_location("banktab_demo_roles", ROOT / "tools" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    _, password = demo.build(data, months=3, seed=11)
    proc, base = _start(data)
    try:
        owner = browser.new_context()
        r = owner.request.post(base + "api/login", data={"username": "mike", "password": password}, headers={"X-Budget": "1"})
        assert r.ok, r.text()
        states = {"owner": owner.storage_state()}
        for key, role, name in (("partner", "partner", "Pat"), ("member", "member", "Max"),
                                ("member2", "member", "Mia"), ("viewer", "viewer", "Viv")):
            r = owner.request.post(base + "api/household/invites", headers={"X-Budget": "1"},
                                   data={"role": role, "email": "", "password": password})
            assert r.ok, r.text()
            token = re.search(r"token=([\w-]+)", r.json()["link"]).group(1)
            ctx = browser.new_context()
            r = ctx.request.post(base + "api/join", headers={"X-Budget": "1"},
                                 data={"token": token, "name": name, "email": f"{key}@example.com", "password": PW})
            assert r.ok, r.text()
            states[key] = ctx.storage_state()
            ctx.close()
        owner.close()
        yield {"base": base, "password": password, "states": states, "data": data}
    finally:
        proc.terminate()
        proc.wait(10)


class Tab:
    """One logged-in browser tab; fails the test on any JavaScript error it raises."""

    def __init__(self, browser, env, who, **opts):
        self.base = env["base"]
        self.ctx = browser.new_context(storage_state=env["states"][who], **opts)
        self.p = self.ctx.new_page()
        self.errors: list[str] = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.on("console", lambda m: m.type == "error" and self.errors.append(m.text))

    def go(self, hash_: str):
        self.p.goto(self.base + hash_)
        self.p.wait_for_selector("nav, header.top, main")

    def api(self, method: str, path: str, body=None):
        r = self.p.request.fetch(self.base + path.lstrip("/"), method=method, data=body,
                                 headers={"X-Budget": "1", "Content-Type": "application/json"})
        assert r.ok, f"{method} {path}: {r.status} {r.text()}"
        return r.json()

    def close(self):
        errors = list(self.errors)
        self.ctx.close()
        assert errors == [], f"JavaScript errors: {errors}"


@pytest.fixture
def tab(browser, roles_env):
    opened = []

    def make(who, **opts):
        t = Tab(browser, roles_env, who, **opts)
        opened.append(t)
        return t
    yield make
    for t in opened:
        t.close()


# ------------------------------------------------------------------ Settings -> Household

@pytest.mark.parametrize("device", [{"viewport": DESKTOP}, PHONE])
def test_household_tab_as_every_role_shows_roles_and_descriptions(tab, device):
    for who, label in (("owner", "Owner"), ("partner", "Partner"), ("member", "Member"), ("viewer", "Viewer")):
        t = tab(who, **device)
        t.go("#/settings?tab=household")
        p = t.p
        expect(p.get_by_text(f"You are the {label}.")).to_be_visible()
        expect(p.get_by_text(DESCRIBE[who]).first).to_be_visible()
        # Every role and what it allows is listed, so people can choose who to ask.
        for role, text in DESCRIBE.items():
            expect(p.locator("dl.role-list")).to_contain_text(text)
        # Everyone's role is shown by name.
        for name, role in (("Mike", "Owner"), ("Pat", "Partner"), ("Max", "Member"), ("Mia", "Member"), ("Viv", "Viewer")):
            row = p.locator("table.roles-table tr", has_text=name)
            expect(row).to_contain_text(role)
        # No sideways overflow on a phone.
        assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        t.close()


def test_role_picker_offers_only_what_the_person_may_grant(tab):
    # Owner: can grant Partner, Member, Viewer; can hand over ownership, invite and delete.
    owner = tab("owner", viewport=DESKTOP)
    owner.go("#/settings?tab=household")
    p = owner.p
    opts = p.get_by_label("Role for Max").locator("option")
    expect(opts).to_have_text(["Partner", "Member", "Viewer"])
    expect(p.get_by_label("Role for Mike")).to_have_count(0)          # can't change their own role
    expect(p.get_by_role("button", name="Hand over ownership…")).to_be_visible()
    expect(p.get_by_role("button", name="Create invite link")).to_be_visible()
    expect(p.get_by_label("Their role").locator("option")).to_have_text(["Partner", "Member", "Viewer"])
    expect(p.get_by_role("button", name="Delete household…")).to_be_visible()
    expect(p.get_by_role("button", name="Download full backup (.db)")).to_be_visible()
    owner.close()

    # Partner: only Member or Viewer, and only for Members and Viewers (never the Owner or another Partner).
    partner = tab("partner", viewport=DESKTOP)
    partner.go("#/settings?tab=household")
    p = partner.p
    expect(p.get_by_label("Role for Max").locator("option")).to_have_text(["Member", "Viewer"])
    expect(p.get_by_label("Role for Mike")).to_have_count(0)
    expect(p.locator("table.roles-table tr", has_text="Pat").locator("select")).to_have_count(0)
    expect(p.get_by_label("Their role").locator("option")).to_have_text(["Member", "Viewer"])
    expect(p.get_by_role("button", name="Hand over ownership…")).to_have_count(0)
    expect(p.get_by_role("button", name="Delete household…")).to_have_count(0)
    expect(p.get_by_role("button", name="Download full backup (.db)")).to_be_visible()
    partner.close()

    # Member and Viewer: look only. No pickers, no invite form, no backup, no danger zone.
    for who in ("member", "viewer"):
        t = tab(who, viewport=DESKTOP)
        t.go("#/settings?tab=household")
        p = t.p
        expect(p.locator("table.roles-table select")).to_have_count(0)
        expect(p.get_by_role("button", name="Create invite link")).to_have_count(0)
        expect(p.get_by_role("button", name="Download full backup (.db)")).to_have_count(0)
        expect(p.get_by_role("button", name="Delete household…")).to_have_count(0)
        expect(p.get_by_label("Household name")).to_be_disabled()
        t.close()


# ------------------------------------------------------------------ Viewer: nothing to edit anywhere

def test_viewer_sees_no_edit_controls_on_bank_month_add_and_settings(tab):
    t = tab("viewer", viewport=DESKTOP)
    p = t.p

    t.go("#/bank")
    expect(p.locator("nav a[href='#/add'], .quickbar a[href='#/add']")).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("Close (month|early)"))).to_have_count(0)
    expect(p.locator(".bank-total")).to_be_visible()

    t.go("#/month")
    expect(p.locator("tr.add-row, form.add-form")).to_have_count(0)
    expect(p.get_by_role("link", name=re.compile("Add several"))).to_have_count(0)
    expect(p.get_by_role("link", name="Check a statement")).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("Close (month|early)"))).to_have_count(0)
    expect(p.locator(".due").get_by_role("button", name=re.compile("^(Log|Skip|Undo skip)$"))).to_have_count(0)
    expect(p.get_by_text("Your role (Viewer) can see the budget and balances but can't change anything.").first).to_be_visible()

    t.go("#/add")
    expect(p.locator("form")).to_have_count(0)
    expect(p.get_by_text("can't change anything")).to_be_visible()

    # The category screen: budget shown, no add/move/goal controls; tapping an entry is read-only.
    ym = t.api("GET", "/api/state")["summary"]["ym"]
    cats = [c for c in t.api("GET", f"/api/state?ym={ym}")["categories"] if not c["archived"]]
    cat = next(c for c in cats if c["name"] == "Grocery") if any(c["name"] == "Grocery" for c in cats) else cats[0]
    t.go(f"#/cat/{cat['id']}/{ym}")
    expect(p.get_by_role("link", name="Add entry")).to_have_count(0)
    expect(p.get_by_role("link", name=re.compile("Move money|Cover it"))).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("goal"))).to_have_count(0)
    expect(p.get_by_label("Budget this month")).to_have_count(0)
    txs = t.api("GET", f"/api/transactions?ym={ym}&category_id={cat['id']}")
    if txs:
        t.go(f"#/edit/{txs[0]['id']}")
        expect(p.get_by_text("Read-only.")).to_be_visible()
        expect(p.get_by_role("button", name="Save", exact=True)).to_have_count(0)
        expect(p.get_by_role("button", name="Delete")).to_have_count(0)
        expect(p.locator("form input").first).to_be_disabled()

    t.go("#/settings?tab=categories")
    expect(p.get_by_role("button", name="Add category")).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("Retire|Restore"))).to_have_count(0)
    expect(p.locator("table.cat-settings input").first).to_be_disabled()
    expect(p.get_by_role("button", name=re.compile("Give it a job"))).to_have_count(0)

    t.go("#/settings?tab=bills")
    expect(p.get_by_role("button", name="Add bill")).to_have_count(0)
    expect(p.get_by_role("button", name="Add bill", exact=True)).to_have_count(0)
    t.go("#/settings?tab=income")
    expect(p.get_by_role("button", name="Remove").first).to_have_count(0)
    expect(p.locator("table.inc-settings input").first).to_be_disabled()

    t.go("#/settings?tab=account")
    expect(p.get_by_role("button", name="Download all entries (CSV)")).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("Create a key|Create another key"))).to_have_count(0)

    t.go("#/fund")
    expect(p.get_by_role("button", name=re.compile("balance$"))).to_have_count(0)
    expect(p.get_by_label("Staging bucket")).to_be_disabled()

    t.go("#/trackers")
    expect(p.get_by_role("button", name="New tracker")).to_have_count(0)
    t.go("#/networth")
    expect(p.get_by_role("button", name="+ Vault")).to_have_count(0)
    expect(p.get_by_role("button", name="Update balances")).to_have_count(0)
    t.go("#/cards?tab=cards")
    expect(p.get_by_role("button", name="+ Add a card")).to_have_count(0)
    if p.locator(".cd-form input").count():
        expect(p.locator(".cd-form input").first).to_be_disabled()
    t.close()


# ------------------------------------------------------------------ Member: own entries only

def test_member_adds_spending_and_changes_only_their_own_entries(tab):
    t = tab("member", viewport=DESKTOP)
    p = t.p
    ym = t.api("GET", "/api/state")["summary"]["ym"]
    cat = next(c for c in t.api("GET", f"/api/state?ym={ym}")["categories"] if not c["archived"] and not c["budget_from_bills"])
    mine = t.api("POST", "/api/entries", {"kind": "spend", "ym": ym, "category_id": cat["id"], "amount_cents": 321,
                                          "description": "Max's own coffee", "date": f"{ym}-05"})["id"]
    owner_tx = tab("owner", viewport=DESKTOP).api("POST", "/api/entries", {
        "kind": "spend", "ym": ym, "category_id": cat["id"], "amount_cents": 432,
        "description": "Someone else's shop", "date": f"{ym}-06"})["id"]

    t.go("#/month")
    expect(p.locator("tr.add-row")).to_have_count(1)          # Members can still add spending
    expect(p.get_by_text("As a Member you can add spending here and change only the entries you added.")).to_be_visible()

    t.go(f"#/edit/{mine}")
    expect(p.get_by_role("button", name="Save", exact=True)).to_be_visible()
    expect(p.get_by_role("button", name="Delete")).to_be_visible()

    t.go(f"#/edit/{owner_tx}")
    expect(p.get_by_text("can change only entries you added")).to_be_visible()
    expect(p.get_by_role("button", name="Save", exact=True)).to_have_count(0)
    expect(p.get_by_role("button", name="Delete")).to_have_count(0)

    t.go("#/add")
    expect(p.get_by_role("tab", name="Spend")).to_be_visible()
    expect(p.get_by_role("tab", name="Add money")).to_be_visible()
    expect(p.get_by_role("tab", name="Move money")).to_have_count(0)   # moving money is for Owner and Partner

    t.go(f"#/cat/{cat['id']}/{ym}")
    expect(p.get_by_role("link", name="Add entry")).to_be_visible()
    expect(p.get_by_role("link", name=re.compile("Move money|Cover it"))).to_have_count(0)
    expect(p.get_by_role("button", name=re.compile("goal"))).to_have_count(0)
    expect(p.get_by_label("Budget this month")).to_have_count(0)

    t.go("#/settings?tab=categories")
    expect(p.locator("table.cat-settings input").first).to_be_disabled()
    expect(p.get_by_role("button", name="Add category")).to_have_count(0)
    t.close()


# ------------------------------------------------------------------ Partner: step-up on deletes

def test_partner_deleting_a_tracker_asks_for_the_password(tab):
    t = tab("partner", viewport=DESKTOP)
    p = t.p
    # A throwaway tracker made through the API so the demo's own trackers stay put.
    tag = t.api("POST", "/api/tags", {"name": "Throwaway", "kind": "project", "archived": False})
    t.go(f"#/tracker/{tag['id']}")
    p.get_by_role("button", name="Edit").click()
    box = p.get_by_role("dialog", name="Edit tracker")
    box.get_by_role("button", name="Delete…").click()
    # A Partner gets the password box instead of a plain confirm.
    su = p.get_by_role("dialog", name=re.compile("Delete “Throwaway”"))
    expect(su).to_be_visible()
    pw = su.get_by_label("Your password")
    expect(pw).to_be_focused()
    pw.fill("not my password")
    p.keyboard.press("Enter")
    expect(su.locator("[role=alert]")).to_contain_text("password")
    su.get_by_label("Your password").fill(PW)
    p.keyboard.press("Enter")
    expect(p).to_have_url(re.compile(r"#/trackers"))
    expect(p.get_by_text("Throwaway")).to_have_count(0)
    t.errors[:] = [e for e in t.errors if "401" not in e]
    t.close()


def test_owner_deleting_a_tracker_needs_no_password(tab):
    t = tab("owner", viewport=DESKTOP)
    p = t.p
    tag = t.api("POST", "/api/tags", {"name": "Throwaway two", "kind": "project", "archived": False})
    t.go(f"#/tracker/{tag['id']}")
    p.get_by_role("button", name="Edit").click()
    p.get_by_role("dialog", name="Edit tracker").get_by_role("button", name="Delete…").click()
    confirm = p.get_by_role("dialog", name=re.compile("Delete “Throwaway two”"))
    expect(confirm.get_by_label("Your password")).to_have_count(0)
    confirm.get_by_role("button", name="Delete tracker").click()
    expect(p).to_have_url(re.compile(r"#/trackers"))
    expect(p.get_by_text("Throwaway two")).to_have_count(0)
    t.close()


# ------------------------------------------------------------------ keyboard-only role change

def test_keyboard_only_role_change_and_restore(browser, roles_env):
    t = Tab(browser, roles_env, "owner", viewport=DESKTOP)
    p = t.p
    t.go("#/settings?tab=household")
    # Mia is a Member. With only the keyboard, the owner moves her to Viewer and back.
    # Mark the row so we can wait for the re-render that follows the server's answer: the select
    # changes its own value before the request is sent, so waiting on the value alone can race.
    def mark_mia_row():
        p.evaluate("""() => {
            for (const tr of document.querySelectorAll('table.roles-table tr'))
                if ([...tr.childNodes].some(n => n.textContent.includes('Mia'))) tr.dataset.old = '1';
        }""")
    mark_mia_row()
    sel = p.get_by_label("Role for Mia")
    sel.focus()
    p.keyboard.press("ArrowDown")               # Member -> Viewer (options are Partner, Member, Viewer)
    expect(p.locator("table.roles-table tr[data-old]")).to_have_count(0)
    expect(p.get_by_label("Role for Mia")).to_have_value("viewer")
    mark_mia_row()
    sel = p.get_by_label("Role for Mia")
    sel.focus()
    p.keyboard.press("ArrowUp")                 # Viewer -> Member
    expect(p.locator("table.roles-table tr[data-old]")).to_have_count(0)
    expect(p.get_by_label("Role for Mia")).to_have_value("member")

    # Choosing Partner opens the password box (keyboard-only); Escape cancels and nothing changes.
    sel = p.get_by_label("Role for Mia")
    sel.focus()
    p.keyboard.press("Home")                    # Partner
    su = p.get_by_role("dialog", name=re.compile("Make Mia a Partner"))
    expect(su).to_be_visible()
    expect(su.get_by_label("Your password")).to_be_focused()
    p.keyboard.press("Escape")
    expect(su).to_have_count(0)
    expect(p.get_by_label("Role for Mia")).to_have_value("member")
    t.close()


# ------------------------------------------------------------------ 195px: role notes stay inside the screen

def test_role_banners_do_not_scroll_sideways_at_195(tab):
    """A 195px viewport is a phone at 300% zoom. Role note banners wrap inside it instead of
    pushing the page sideways: Settings -> Household for all four roles, and every screen that
    shows a note to a Member or Viewer."""
    narrow = {"viewport": {"width": 195, "height": 700}}
    cases = {
        "owner": ["#/settings?tab=household"],
        "partner": ["#/settings?tab=household"],
        "member": ["#/settings?tab=household", "#/month"],
        "viewer": ["#/settings?tab=household", "#/month", "#/fund", "#/cards?tab=cards",
                   "#/batch", "#/statement",
                   "#/settings?tab=categories", "#/settings?tab=bills", "#/settings?tab=income"],
    }
    for who, screens in cases.items():
        t = tab(who, **narrow)
        p = t.p
        for hash_ in screens:
            t.go(hash_)
            try:
                expect(p.locator("main .banner.info .grow").first).to_be_visible(timeout=6000)
            except AssertionError:
                raise AssertionError(f"{who} {hash_}: no visible role banner") from None
            over = p.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert over <= 0, f"{who} {hash_} scrolls sideways at 195px: {over}px"
        # The Import tab shows a role note once the household has cards; a household with none gets
        # the "No cards yet" empty state instead, so here check only that it does not scroll.
        t.go("#/cards?tab=import")
        expect(p.locator("main h1, main .empty-state").first).to_be_visible()
        over = p.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert over <= 0, f"{who} #/cards?tab=import scrolls sideways at 195px: {over}px"
        t.close()
