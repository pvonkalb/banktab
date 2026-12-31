"""The "enter your password again" box for changing the email, creating an AI key and downloading a
backup. It is labelled, keeps Tab inside, puts focus back, closes on Esc, shows a plain error for a wrong
password (without logging out) and sends only once on a double submit."""
import re

from playwright.sync_api import expect

DIALOG = "[role=dialog]"


def change_email_box(page):
    page.go("#/settings?tab=account")
    field = page.p.get_by_label("Email", exact=True)
    field.wait_for()
    field.fill("mike.new@example.com")
    save = page.p.get_by_role("button", name="Save email")
    save.click()
    box = page.p.locator(DIALOG)
    box.wait_for()
    return save, box


def test_keyboard_only_and_screen_reader_name(page):
    save, box = change_email_box(page)
    expect(box).to_have_attribute("aria-modal", "true")
    expect(page.p.get_by_role("dialog", name="Change email")).to_be_visible()
    pw = page.p.get_by_label("Your password")
    expect(pw).to_be_focused()                       # focus lands in the box
    page.p.keyboard.press("Tab")                     # Cancel
    page.p.keyboard.press("Tab")                     # Change email
    page.p.keyboard.press("Tab")                     # wraps back inside, never to the page behind
    expect(pw).to_be_focused()
    page.p.keyboard.press("Shift+Tab")
    expect(page.p.get_by_role("button", name="Change email")).to_be_focused()
    page.p.keyboard.press("Escape")
    expect(box).to_have_count(0)
    expect(save).to_be_focused()                     # focus goes back to what opened it


def test_wrong_password_shows_an_error_and_keeps_you_logged_in(page):
    _, box = change_email_box(page)
    page.p.get_by_label("Your password").fill("not my password")
    page.p.keyboard.press("Enter")
    err = box.locator("[role=alert]")
    expect(err).to_contain_text("password")
    expect(box).to_be_visible()
    expect(page.p.get_by_label("Your password")).to_be_focused()
    expect(page.p.get_by_label("Your password")).to_have_attribute("aria-invalid", "true")
    assert page.api("GET", "/api/state")["user"]["username"]   # still logged in
    expect(page.p).not_to_have_url(re.compile("login"))
    page.errors[:] = [e for e in page.errors if "401" not in e]   # the browser logs the expected 401 itself


def test_double_submit_sends_once_and_right_password_works(page, server):
    _, password = server
    sent = []
    page.p.on("request", lambda r: r.method == "PATCH" and r.url.endswith("/api/account") and sent.append(r))
    _, box = change_email_box(page)
    page.p.get_by_label("Your password").fill(password)
    ok = page.p.get_by_role("button", name="Change email")
    ok.dblclick()
    expect(box).to_have_count(0)
    assert len(sent) == 1


def test_ai_key_and_backup_boxes(page, server):
    _, password = server
    page.go("#/settings?tab=account")
    page.p.get_by_role("button", name=re.compile("Create (a|another) key")).click()
    expect(page.p.get_by_role("dialog", name="New AI key")).to_be_visible()
    page.p.get_by_label("Your password").fill(password)
    page.p.keyboard.press("Enter")
    expect(page.p.locator("code.ai-key")).to_contain_text("btai_")
    page.p.get_by_role("button", name="Done").click()

    page.go("#/settings?tab=household")
    page.p.get_by_role("button", name="Download full backup (.db)").click()
    page.p.get_by_label("Your password").fill(password)
    with page.p.expect_download() as dl:
        page.p.keyboard.press("Enter")
    assert dl.value.suggested_filename.endswith(".db")
    assert "password" not in dl.value.url   # nothing secret in the URL (it's a blob)


def test_invite_link_asks_for_the_password(page, server):
    _, password = server
    page.go("#/settings?tab=household")
    page.p.get_by_role("button", name="Create invite link").click()
    box = page.p.get_by_role("dialog", name="Create invite link")
    expect(box).to_be_visible()
    expect(page.p.get_by_label("Your password")).to_be_focused()
    page.p.get_by_label("Your password").fill(password)
    page.p.keyboard.press("Enter")
    expect(box).to_have_count(0)
    expect(page.p.get_by_label("Invite link")).to_have_value(re.compile("#/join\\?token="))


def test_turning_on_2fa_then_the_box_asks_for_a_code_without_a_reload(page, server):
    """Right after 2FA is turned on, the next "password again" box must ask for a code too."""
    from app import totp
    _, password = server
    page.go("#/settings?tab=account")
    page.p.get_by_role("button", name="Turn on", exact=True).click()
    setup = page.p.get_by_role("dialog", name="Turn on two-step login")
    setup.locator("input[type=password]").fill(password)
    setup.get_by_role("button", name="Next").click()
    secret = setup.locator("code.key").inner_text().replace(" ", "")
    setup.locator("input[autocomplete=one-time-code]").fill(totp.code_at(secret, totp.current_step()))
    setup.get_by_role("button", name="Turn on").click()
    codes = page.p.locator("ol.codes code")
    codes.first.wait_for()
    codes = codes.all_inner_texts()
    page.p.get_by_role("button", name="I saved them").click()
    try:
        page.p.get_by_role("button", name=re.compile("Create (a|another) key")).click()
        expect(page.p.get_by_role("dialog", name="New AI key")).to_be_visible()
        page.p.get_by_label("Your password").fill(password)
        code = page.p.get_by_label("Code from your authenticator app")
        expect(code).to_be_visible()
        code.fill(codes[0])   # a recovery code: works once, no waiting for the next 30-second code
        page.p.keyboard.press("Enter")
        expect(page.p.locator("code.ai-key")).to_contain_text("btai_")
        page.p.get_by_role("button", name="Done").click()
    finally:   # the browser login is shared by every test: put 2FA back off
        page.api("POST", "/api/account/2fa/disable", {"password": password, "code": codes[1]})


def test_expired_session_closes_the_box_and_shows_the_login_page(page, server):
    """With the login gone, submitting the box must not leave it on top of the login form (still
    holding the typed password). Every step-up box goes through the same path; the invite one is checked here."""
    _, password = server
    page.go("#/settings?tab=household")
    page.p.get_by_role("button", name="Create invite link").click()
    box = page.p.get_by_role("dialog", name="Create invite link")
    expect(box).to_be_visible()
    page.p.get_by_label("Your password").fill(password)
    page.p.context.clear_cookies()                   # the session expired, or was ended on another device
    page.p.keyboard.press("Enter")
    expect(page.p.locator(DIALOG)).to_have_count(0)
    expect(page.p.locator("input[autocomplete=username]")).to_be_visible()
    assert page.p.locator("input[type=password]").input_value() == ""   # the typed password went with the box
    page.p.keyboard.press("Escape")                  # no stray Esc handler left behind
    page.errors[:] = [e for e in page.errors if "401" not in e]
