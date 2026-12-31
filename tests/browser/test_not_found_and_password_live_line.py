"""Regressions found in review: broken %-encoding in the address, and the show-password live line after submit.
These reuse the `own` demo-server fixture from test_ui_edges.py."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import login
from tests.browser.test_ui_edges import fresh, own  # noqa: F401  (fixtures)


@pytest.mark.parametrize("bad", ["#/%FF", "#/x%E0%A4%A", "#/a%C3"])
def test_malformed_percent_address_shows_not_found_note(fresh, own, bad):  # noqa: F811
    """A hash with broken %-encoding must show the "Page not found" note with the raw address as text,
    not a raw "URI malformed" toast over the previous screen."""
    page = fresh
    base, password, _ = own
    login(page, base, "mike", password)
    page.goto(base + "#/bank")
    page.wait_for_selector(".slots")
    page.goto(base + bad)
    expect(page.locator("header.top h1")).to_have_text("Page not found")
    expect(page.locator(".nf-addr")).to_contain_text(bad.split("/", 1)[1][:2])
    expect(page.locator(".slots")).to_have_count(0)
    assert "URI malformed" not in page.locator("body").inner_text()


def test_live_line_does_not_say_visible_after_submit_hides_password(fresh, own):  # noqa: F811
    """Submitting hides the password again; the polite live line must not still read
    "Your password is visible"."""
    page = fresh
    base, _, _ = own
    page.goto(base + "#/login")
    page.fill("input[autocomplete=username]", "mike")
    page.fill("input[autocomplete=current-password]", "wrong-password-1")
    page.locator(".pw-toggle").click()
    page.locator("input[autocomplete=current-password]").press("Enter")
    expect(page.locator("input[autocomplete=current-password]")).to_have_attribute("type", "password")
    assert "visible" not in page.locator(".pw-wrap .vh").inner_text()
