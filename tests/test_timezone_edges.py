"""Time zone edges: arbitrary zone names and instants, the signup and settings routes, and
rejected PATCH /api/household requests leaving the household unchanged."""
import datetime as dt
from contextlib import contextmanager
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st

from app import accounts, clock, main
from tests.test_accounts import env, link_token, PW  # noqa: F401  (env is a fixture)
from tests.test_api import H, make_household
from tests.test_timezone import _owner_and_member, freeze, UTC


@contextmanager
def _frozen(when):
    """Freeze clock.utc_now at `when` without a pytest fixture (Hypothesis runs many examples)."""
    old = clock.utc_now
    instant = when.astimezone(UTC)
    clock.utc_now = lambda: instant
    try:
        yield
    finally:
        clock.utc_now = old

# Zones with a spread of offsets, half-hour / quarter-hour offsets and daylight saving:
# Kiritimati is UTC+14 (a day ahead of UTC), Pago Pago UTC-11, Lord Howe shifts by 30 minutes.
ZONES = ["America/New_York", "Europe/London", "Asia/Kolkata", "Pacific/Auckland",
         "Pacific/Kiritimati", "Pacific/Pago_Pago", "Australia/Lord_Howe", "UTC"]


# ---------------------------------------------------------------- properties

@given(st.text(max_size=80))
@settings(max_examples=150, deadline=None)
def test_valid_zone_is_an_idempotent_allow_list_member(text):
    got = clock.valid_zone(text)
    assert got is None or (got == text and got in clock.known_zones() and len(got) <= clock.MAX_ZONE_LEN)
    assert clock.valid_zone(got) == got


@given(st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True),
                 st.lists(st.text()), st.dictionaries(st.text(), st.text()), st.binary()))
@settings(max_examples=100, deadline=None)
def test_non_string_zone_values_fall_back_to_server_time_without_raising(value):
    assert clock.valid_zone(value) is None
    assert clock.zone_of({"timezone": value}) is None
    assert isinstance(clock.household_today({"timezone": value}), dt.date)


@given(zone=st.sampled_from(ZONES),
       hours=st.integers(min_value=-24 * 365 * 100, max_value=24 * 365 * 100))
@settings(max_examples=150, deadline=None)
def test_household_today_matches_the_zone_at_any_instant(zone, hours):
    when = dt.datetime(2000, 1, 1, tzinfo=UTC) + dt.timedelta(hours=hours)
    with _frozen(when):
        expected = when.astimezone(ZoneInfo(zone)).date()
        assert clock.household_today(zone) == expected
        assert clock.household_today({"timezone": zone}) == expected
        assert clock.household_ym({"timezone": zone}) == expected.strftime("%Y-%m")


@given(zone=st.sampled_from(ZONES), hours=st.integers(min_value=-24 * 365 * 5, max_value=24 * 365 * 5),
       step=st.integers(min_value=0, max_value=24 * 7))
@settings(max_examples=100, deadline=None)
def test_household_today_never_goes_backwards(zone, hours, step):
    first = dt.datetime(2024, 1, 1, tzinfo=UTC) + dt.timedelta(hours=hours)
    with _frozen(first):
        d1 = clock.household_today(zone)
    with _frozen(first + dt.timedelta(hours=step)):
        assert clock.household_today(zone) >= d1


# ---------------------------------------------------------------- signup route

def test_signup_route_stores_the_browser_zone_and_drops_garbage(env, monkeypatch):
    data, sent = env
    monkeypatch.setattr(main, "SIGNUP_OPEN", True)
    c = TestClient(main.app)
    base = {"name": "Sam", "email": "sam@example.com", "password": "a long passphrase", "household": "H"}
    assert c.post("/api/signup", headers=H, json={**base, "timezone": "Asia/Tokyo"}).status_code == 200
    assert c.post("/api/signup", headers=H, json={**base, "email": "a@example.com", "timezone": "Mars/Base"}).status_code == 200
    assert c.post("/api/signup", headers=H, json={**base, "email": "b@example.com", "timezone": "x" * 150}).status_code == 200
    assert c.post("/api/signup", headers=H, json={**base, "email": "c@example.com", "timezone": "../../etc/passwd"}).status_code == 200
    # Over the field cap: a clean validation error, not a 500.
    assert c.post("/api/signup", headers=H, json={**base, "email": "d@example.com", "timezone": "x" * 201}).status_code == 422
    acct = accounts.open_accounts(data)
    got = [r[0] for r in acct.execute("SELECT timezone FROM households ORDER BY id")]
    acct.close()
    assert got == ["Asia/Tokyo", None, None, None]


# ---------------------------------------------------------------- settings API edges

def test_patch_accepts_aliases_and_null_clears_to_server_time(env):
    data, _ = env
    owner, member = _owner_and_member(data)
    for zone in ("UTC", "Etc/UTC", "Pacific/Auckland"):
        assert owner.patch("/api/household", headers=H, json={"timezone": zone}).status_code == 200, zone
        assert owner.get("/api/state").json()["household"]["timezone"] == zone
    assert owner.patch("/api/household", headers=H, json={"timezone": None}).status_code == 200
    assert owner.get("/api/state").json()["household"]["timezone"] is None
    for bad in ("x" * 65, " Pacific/Auckland", "Pacific/Auckland ", "Pacific/Auckland\n", "Mars/Base"):
        assert owner.patch("/api/household", headers=H, json={"timezone": bad}).status_code == 422, repr(bad)
    # Any signed-in member can read the list and the server's label; only an Owner or a Partner can change it.
    assert member.get("/api/timezones").status_code == 200
    assert member.patch("/api/household", headers=H, json={"timezone": None}).status_code == 403


def test_timezones_endpoint_is_sorted_real_places(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    z = owner.get("/api/timezones").json()
    assert z["zones"] == sorted(set(z["zones"]))
    assert z["zones"] and all(clock.valid_zone(x) == x for x in z["zones"])
    assert not any(x.startswith(("Etc/", "SystemV/", "US/", "posix/", "right/")) for x in z["zones"])
    assert {"America/New_York", "Europe/London", "Pacific/Auckland"} <= set(z["zones"])
    assert z["server"] and z["current"] is None


def test_zone_ahead_rolls_the_month_and_entries_keep_their_zone(env, monkeypatch):
    """A household in Kiritimati is already in January while the UTC server is on Dec 31."""
    data, _ = env
    owner, _ = _owner_and_member(data)
    assert owner.patch("/api/household", headers=H, json={"timezone": "Pacific/Kiritimati"}).status_code == 200
    freeze(monkeypatch, dt.datetime(2026, 12, 31, 12, 0, tzinfo=UTC))     # 02:00 Jan 1 in Kiritimati
    st = owner.get("/api/state").json()
    assert st["today"] == "2027-01-01"
    assert "2027-01" in [m["ym"] for m in st["months"]]
    # Going back to server time does not remove the month that was already created.
    assert owner.patch("/api/household", headers=H, json={"timezone": ""}).status_code == 200
    assert "2027-01" in [m["ym"] for m in owner.get("/api/state").json()["months"]]


# ---------------------------------------------------------------- rejected PATCH leaves the household unchanged

def test_a_rejected_timezone_patch_leaves_the_household_unchanged(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    before = owner.get("/api/household").json()["name"]
    r = owner.patch("/api/household", headers=H,
                    json={"name": "Renamed", "buffer_cents": 5000, "timezone": "Mars/Base"})
    assert r.status_code == 422
    assert owner.get("/api/household").json()["name"] == before
    assert owner.get("/api/state").json()["household"]["buffer_cents"] is None


def test_a_rejected_currency_patch_leaves_the_household_unchanged(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    before = owner.get("/api/household").json()["name"]
    r = owner.patch("/api/household", headers=H, json={"name": "Renamed", "currency": "JPY"})
    assert r.status_code == 422
    assert owner.get("/api/household").json()["name"] == before

def test_a_valid_patch_saves_every_field_together(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    r = owner.patch("/api/household", headers=H, json={
        "name": "Our place", "currency": "EUR", "buffer_cents": 7500, "timezone": "Europe/Paris"})
    assert r.status_code == 200
    hh = owner.get("/api/state").json()["household"]
    assert hh["name"] == "Our place" and hh["currency"] == "EUR"
    assert hh["buffer_cents"] == 7500 and hh["timezone"] == "Europe/Paris"


def test_a_rejected_patch_with_every_field_set_changes_nothing(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    assert owner.patch("/api/household", headers=H, json={
        "name": "Original", "currency": "EUR", "buffer_cents": 1000, "timezone": "UTC"}).status_code == 200
    r = owner.patch("/api/household", headers=H, json={
        "name": "Changed", "currency": "USD", "buffer_cents": 9000, "timezone": "Mars/Base"})
    assert r.status_code == 422
    hh = owner.get("/api/state").json()["household"]
    assert hh == {**hh, "name": "Original", "currency": "EUR", "buffer_cents": 1000, "timezone": "UTC"}


def test_a_forbidden_patch_changes_nothing(env):
    data, _ = env
    _, member = _owner_and_member(data)
    before = member.get("/api/state").json()["household"]
    r = member.patch("/api/household", headers=H, json={"name": "Member edit", "buffer_cents": 4200})
    assert r.status_code == 403
    after = member.get("/api/state").json()["household"]
    assert (after["name"], after["buffer_cents"]) == (before["name"], before["buffer_cents"])
