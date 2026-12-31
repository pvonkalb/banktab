""""Download CSV" opens the "enter your password again" box (the same one as the backup). It is
labelled, keyboard-only works, a wrong password is announced, and the file never sits in a URL."""
import re
from pathlib import Path

from playwright.sync_api import expect

DIALOG = "[role=dialog]"
SHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"


def open_box(page):
    page.go("#/settings?tab=account")
    btn = page.p.get_by_role("button", name="Download all entries (CSV)")
    btn.click()
    box = page.p.get_by_role("dialog", name="Download CSV")
    expect(box).to_be_visible()
    return btn, box


def test_export_opens_the_password_box_keyboard_only(page):
    btn, box = open_box(page)
    expect(page.p.locator(DIALOG)).to_have_attribute("aria-modal", "true")
    pw = page.p.get_by_label("Your password")
    expect(pw).to_be_focused()
    expect(pw).to_have_attribute("aria-describedby", "su-why")   # the reason is read out with the field
    page.p.keyboard.press("Tab")                     # Cancel
    page.p.keyboard.press("Tab")                     # Download
    expect(page.p.get_by_role("button", name="Download", exact=True)).to_be_focused()
    page.p.keyboard.press("Tab")                     # wraps inside the box
    expect(pw).to_be_focused()
    page.p.keyboard.press("Escape")
    expect(box).to_have_count(0)
    expect(btn).to_be_focused()                      # focus goes back to the Export button


def test_wrong_password_is_announced_and_nothing_downloads(page):
    downloads = []
    page.p.on("download", lambda d: downloads.append(d))
    _, box = open_box(page)
    page.p.get_by_label("Your password").fill("not my password")
    page.p.keyboard.press("Enter")
    err = box.locator("[role=alert]")
    expect(err).to_contain_text("password")
    expect(page.p.get_by_label("Your password")).to_have_attribute("aria-invalid", "true")
    expect(page.p.get_by_label("Your password")).to_be_focused()
    assert page.api("GET", "/api/state")["user"]["username"]   # still logged in
    assert downloads == []
    page.errors[:] = [e for e in page.errors if "401" not in e]


def test_right_password_downloads_once_with_nothing_in_the_url(page, server):
    _, password = server
    sent = []
    page.p.on("request", lambda r: "export.csv" in r.url and sent.append(r))
    _, box = open_box(page)
    page.p.get_by_label("Your password").fill(password)
    with page.p.expect_download() as dl:
        page.p.get_by_role("button", name="Download", exact=True).dblclick()   # a double click sends once
    expect(box).to_have_count(0)
    assert dl.value.suggested_filename.endswith(".csv")
    assert dl.value.url.startswith("blob:") and password not in dl.value.url
    assert len(sent) == 1 and sent[0].method == "POST" and "?" not in sent[0].url
    assert password not in page.p.url
    # nothing from /api/ is kept by the service worker
    cached = page.p.evaluate("""async () => { const out = [];
        for (const k of await caches.keys()) for (const r of await (await caches.open(k)).keys()) out.push(r.url);
        return out; }""")
    assert not any("/api/" in u for u in cached)


def test_tracker_export_uses_the_same_box(page, server):
    _, password = server
    tags = page.api("GET", "/api/tags")
    tag = tags[0]["id"]
    page.go(f"#/tracker/{tag}")
    page.p.get_by_role("button", name="Download CSV").click()
    expect(page.p.get_by_role("dialog", name="Download CSV")).to_be_visible()
    page.p.get_by_label("Your password").fill(password)
    with page.p.expect_download() as dl:
        page.p.keyboard.press("Enter")
    assert dl.value.suggested_filename.endswith(".csv")


def test_expired_session_mid_dialog_goes_to_login(page, server):
    _, password = server
    open_box(page)
    page.p.get_by_label("Your password").fill(password)
    page.p.context.clear_cookies()
    page.p.keyboard.press("Enter")
    expect(page.p.locator(DIALOG)).to_have_count(0)
    expect(page.p.locator("input[autocomplete=username]")).to_be_visible()
    page.errors[:] = [e for e in page.errors if "401" not in e]


def test_screenshots_390_and_1280(page):
    SHOTS.mkdir(parents=True, exist_ok=True)
    for w, h in ((390, 844), (1280, 800)):
        page.p.set_viewport_size({"width": w, "height": h})
        _, box = open_box(page)
        page.p.get_by_label("Your password").fill("not my password")
        page.p.keyboard.press("Enter")
        expect(box.locator("[role=alert]")).to_contain_text("password")
        overflow = page.p.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert not overflow, f"sideways scroll at {w}px"
        page.p.screenshot(path=str(SHOTS / f"csv-stepup-{w}.png"))
        page.p.keyboard.press("Escape")
    page.errors[:] = [e for e in page.errors if "401" not in e]


def test_old_link_explains_itself(page):
    r = page.p.request.get(page.base + "api/export.csv")
    assert r.status == 405 and "password" in r.json()["detail"]
    assert not re.search(r"date,month", r.text())


def test_privacy_page_says_what_the_step_up_really_does(page):
    # The old line claimed "a stolen login can't take it", which isn't true (the screens can still be read).
    SHOTS.mkdir(parents=True, exist_ok=True)
    for w, h in ((390, 844), (1280, 800)):
        page.p.set_viewport_size({"width": w, "height": h})
        page.go("#/privacy")
        body = page.p.locator("#app")
        expect(body).to_contain_text("someone who only has your login can't download the whole file in one go")
        expect(body).not_to_contain_text("can't take it")
        assert not page.p.evaluate("document.documentElement.scrollWidth > innerWidth"), f"sideways scroll at {w}px"
        page.p.get_by_text("download the whole file in one go").scroll_into_view_if_needed()
        page.p.screenshot(path=str(SHOTS / f"privacy-{w}.png"))
