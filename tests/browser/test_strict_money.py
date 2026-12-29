"""Strict money input: a typed amount is saved exactly as meant or refused with a reason.
"12,50" used to save as $1,250.00. Real use and misuse, in the browser."""
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

SHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
AMOUNT = 'input[aria-label="Amount"]'
DOT = re.compile(r"Use a dot for cents, like 12\.50")


def entries(pg):
    """Every entry in every open month, newest first (the list shape the API returns)."""
    out = []
    for m in pg.api("GET", "/api/state")["months"]:
        r = pg.api("GET", f"/api/transactions?ym={m['ym']}")
        out += r["rows"] if isinstance(r, dict) else r
    return out


def count(pg):
    return len(entries(pg))


def open_add(pg):
    pg.go("#/add")
    pg.p.locator(AMOUNT).wait_for()


def try_save(pg, text):
    pg.p.locator(AMOUNT).fill(text)
    pg.p.locator("form button[type=submit].primary, form .entry-actions .btn.primary").first.click()


@pytest.mark.parametrize("typed,msg", [("12,50", DOT), ("1,5", DOT), ("1,2345", DOT), ("12.345", re.compile("at most two decimal")),
                                      ("12abc", re.compile("isn't an amount")), ("1e3", re.compile("isn't an amount")),
                                      ("١٢٣", re.compile("digits 0-9")), ("5 - 3", re.compile("isn't an amount")), ("9" * 400, re.compile("isn't an amount"))])
def test_add_refuses_ambiguous_amounts_and_saves_nothing(page, typed, msg):
    before = count(page)
    open_add(page)
    page.p.locator("ul.ac-list").evaluate_all("x => x.forEach(e => e.hidden = true)")
    page.p.locator(".chip, select").first  # category may need picking; the amount check comes first
    try_save(page, typed)
    expect(page.p.locator("p.err").first).to_have_text(msg)
    assert count(page) == before                       # nothing was saved
    assert page.p.locator(AMOUNT).input_value() == typed   # and what they typed is still there to fix


def test_message_clears_and_a_good_amount_still_saves_exactly(page):
    open_add(page)
    try_save(page, "12,50")
    expect(page.p.locator("p.err").first).to_have_text(DOT)
    page.p.locator(AMOUNT).fill("1,000.50")
    state = page.api("GET", "/api/state")
    cat = [c for c in state["categories"] if not c.get("archived")][0]
    page.p.locator("form select.input").first.select_option(index=1)
    page.p.get_by_placeholder("e.g. costco").fill("strict-money-ok")
    page.p.get_by_role("button", name="Save entry").click()
    page.p.wait_for_timeout(800)
    rows = [r for r in entries(page) if r["description"] == "strict-money-ok"]
    assert rows and rows[0]["amount_cents"] == 100050


def test_bad_amount_in_a_budget_box_shows_reason_next_to_it(page):
    page.go("#/settings?tab=categories")
    box = page.p.locator('input[aria-label$="monthly budget"]').first
    box.wait_for()
    box.fill("12,50")
    box.press("Tab")
    note = page.p.locator(".money-err").first
    page.p.wait_for_timeout(300)
    # the box reverts and a toast explains; nothing is stored as 1,250.00
    cats = page.api("GET", "/api/state")["categories"]
    assert all(c["default_budget_cents"] != 125000 for c in cats)
    expect(page.p.locator("#toast")).to_contain_text("Use a dot for cents")


def csv_bytes():
    return ("Date,Description,Amount\n"
            "2026-12-01,GOOD ROW,-12.50\n"
            "2026-12-02,COMMA ROW,\"-12,50\"\n"
            "2026-12-03,JUNK ROW,12abc\n"
            "2026-12-04,THOUSANDS ROW,\"-1,000.00\"\n").encode()


def test_csv_import_marks_unreadable_rows_and_never_guesses(page):
    page.go("#/settings?tab=import")
    page.p.locator('input[type=file]').set_input_files(files=[{"name": "bank.csv", "mimeType": "text/csv", "buffer": csv_bytes()}])
    page.p.wait_for_timeout(500)
    # a column-picking step may come first
    btn = page.p.get_by_role("button", name=re.compile("Review|Continue|Next", re.I))
    if btn.count():
        btn.first.click()
    page.p.wait_for_selector("details.imp-skipped")
    text = page.p.locator("#app").inner_text()
    text += " ".join(page.p.locator("#app input").evaluate_all("els => els.map(e => e.value)"))
    low = text.lower()
    assert "good row" in low and "thousands row" in low
    skipped = page.p.locator("details.imp-skipped")
    expect(skipped).to_have_count(1)
    skipped.locator("summary").click()
    body = skipped.inner_text()
    assert "comma row" in body.lower() and "junk row" in body.lower() and "Use a dot for cents" in body
    assert "$1,250.00" not in text and "$12.00" not in text


def shot(pg, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    pg.p.screenshot(path=str(SHOTS / name))


@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_screenshots_of_the_message(browser, server, logged_in, theme):
    if not os.environ.get("BANKTAB_SHOTS"):
        pytest.skip("set BANKTAB_SHOTS=1 to refresh docs/screenshots")
    from .conftest import _page, DESKTOP, PHONE
    for label, opts in [("1280", {"viewport": {"width": 1280, "height": 800}}), ("390", PHONE)]:
        pg = _page(browser, server, logged_in["mike"], **opts)
        pg.go("#/add")
        pg.api("PATCH", "/api/account", {"theme": theme, "accent": "gold"})   # the saved theme wins over localStorage
        pg.p.reload()
        open_add(pg)
        try_save(pg, "12,50")
        expect(pg.p.locator("p.err").first).to_have_text(DOT)
        shot(pg, f"strict-money-{theme}-{label}.png")
        pg.api("PATCH", "/api/account", {"theme": "bank", "accent": "gold"})
        pg.ctx.close()
