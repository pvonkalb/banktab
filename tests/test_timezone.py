"""Tests: "today" and "this month" follow the household's IANA zone, not the server's.

The clock is frozen by replacing clock.utc_now with a fixed instant, so every zone is checked against
the same moment. Zone rules come from the system zone database via zoneinfo
(https://docs.python.org/3/library/zoneinfo.html).
"""
import datetime as dt
import shutil
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import accounts, ai, clock, core, main
from tests.test_accounts import client_for, env, link_token  # noqa: F401  (env is a fixture)
from tests.test_api import H, PW, make_household

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools import demo  # noqa: E402

UTC = dt.timezone.utc


def freeze(monkeypatch, when: dt.datetime) -> None:
    """Pretend the current instant is `when` (an aware datetime) everywhere clock is used."""
    instant = when.astimezone(UTC)
    monkeypatch.setattr(clock, "utc_now", lambda: instant)


def local(zone: str, *args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=ZoneInfo(zone))


# ---------------------------------------------------------------- the helper

@pytest.mark.parametrize("zone", ["America/New_York", "Pacific/Auckland", "UTC"])
def test_new_year_flips_at_local_midnight(monkeypatch, zone):
    freeze(monkeypatch, local(zone, 2026, 12, 31, 23, 30))
    assert clock.household_today(zone) == dt.date(2026, 12, 31)
    assert clock.household_ym({"timezone": zone}) == "2026-12"
    freeze(monkeypatch, local(zone, 2026, 12, 31, 23, 30) + dt.timedelta(minutes=45))
    assert clock.household_today(zone) == dt.date(2027, 1, 1)
    assert clock.household_ym({"timezone": zone}) == "2027-01"


def test_same_instant_three_households(monkeypatch):
    # 23:30 on Dec 31 in New York is 04:30 Jan 1 UTC and 17:30 Jan 1 in Auckland.
    freeze(monkeypatch, local("America/New_York", 2026, 12, 31, 23, 30))
    assert clock.household_today("America/New_York") == dt.date(2026, 12, 31)
    assert clock.household_today("UTC") == dt.date(2027, 1, 1)
    assert clock.household_today("Pacific/Auckland") == dt.date(2027, 1, 1)


def test_auckland_morning_is_not_yesterday(monkeypatch):
    # The bug in the brief: at 9 am in Auckland a UTC server still says yesterday.
    freeze(monkeypatch, local("Pacific/Auckland", 2026, 6, 15, 9, 0))
    assert clock.household_today("Pacific/Auckland") == dt.date(2026, 6, 15)
    assert clock.household_today("UTC") == dt.date(2026, 6, 14)


def test_leap_day_2028(monkeypatch):
    freeze(monkeypatch, local("Pacific/Auckland", 2028, 2, 29, 0, 5))
    assert clock.household_today("Pacific/Auckland") == dt.date(2028, 2, 29)
    assert clock.household_today("America/New_York") == dt.date(2028, 2, 28)
    freeze(monkeypatch, local("America/New_York", 2028, 2, 29, 23, 59))
    assert clock.household_today("America/New_York") == dt.date(2028, 2, 29)
    assert clock.household_ym("America/New_York") == "2028-02"
    assert clock.household_today("Pacific/Auckland") == dt.date(2028, 3, 1)


@pytest.mark.parametrize("zone, day", [
    ("America/New_York", dt.date(2026, 3, 8)),    # US clocks go forward 02:00 -> 03:00
    ("America/New_York", dt.date(2026, 11, 1)),   # US clocks go back 02:00 -> 01:00
    ("Pacific/Auckland", dt.date(2026, 4, 5)),    # NZ daylight time ends 03:00 -> 02:00
    ("Pacific/Auckland", dt.date(2026, 9, 27)),   # NZ daylight time starts 02:00 -> 03:00
])
def test_daylight_saving_days_have_one_date(monkeypatch, zone, day):
    """Every instant from local 00:00 to 23:59 on a 23- or 25-hour day is that day, never its neighbours."""
    tz = ZoneInfo(zone)
    start = dt.datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(UTC)
    end = (dt.datetime(day.year, day.month, day.day, tzinfo=tz) + dt.timedelta(days=1)).astimezone(UTC)
    hours = (end - start) / dt.timedelta(hours=1)
    assert hours in (23, 25)   # it really is a changeover day
    t = start
    while t < end:
        freeze(monkeypatch, t)
        assert clock.household_today(zone) == day, t
        t += dt.timedelta(minutes=30)
    freeze(monkeypatch, end)
    assert clock.household_today(zone) == day + dt.timedelta(days=1)


def test_no_zone_means_server_time(monkeypatch):
    freeze(monkeypatch, dt.datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    server = dt.date.today()
    assert clock.household_today(None) == server
    assert clock.household_today({"timezone": None}) == server
    assert clock.household_today({}) == server


@pytest.mark.parametrize("bad", ["../../etc/passwd", "Mars/Base", "x" * 10_000, "", " ", "UTC\x00",
                                 "america/new_york", "<img src=x onerror=alert(1)>", "' OR 1=1--",
                                 "Europe/../../etc/passwd", "/etc/localtime", "Pacific/Auckland ", 42, None,
                                 "localtime", "Factory", "posixrules", "posix/Europe/Paris", "right/UTC"])
def test_valid_zone_rejects_everything_else(bad):
    assert clock.valid_zone(bad) is None
    assert clock.zone_of({"timezone": bad}) is None   # a bad stored value falls back to server time


def test_zone_list_is_real_places():
    zones = clock.zone_list()
    assert "Pacific/Auckland" in zones and "America/New_York" in zones
    assert all(clock.valid_zone(z) for z in zones)
    assert not any(z.startswith(("Etc/", "US/")) for z in zones)


def test_backup_folder_stamp_is_utc(tmp_path):
    folder, _, _ = accounts.backup_all(tmp_path / "data", tmp_path / "backups", keep=3)
    assert folder.name.endswith("Z")


# ---------------------------------------------------------------- the API

def _owner_and_member(data):
    make_household(data, "Sam & Alex", "sam")
    owner = client_for("sam")
    inv = owner.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW}).json()
    member = TestClient(main.app)
    assert member.post("/api/join", headers=H, json={"token": link_token(inv["link"]), "name": "Alex",
                       "email": "alex@example.com", "password": "alexs passphrase"}).status_code == 200
    return owner, member


def test_only_owner_sets_zone_and_bad_names_are_refused(env):
    data, _ = env
    owner, member = _owner_and_member(data)
    assert owner.get("/api/state").json()["household"]["timezone"] is None   # existing default: server time
    assert member.patch("/api/household", headers=H, json={"timezone": "Pacific/Auckland"}).status_code == 403
    for bad in ["../../etc/passwd", "Mars/Base", "x" * 10_000, "<script>", "' OR 1=1--"]:
        assert owner.patch("/api/household", headers=H, json={"timezone": bad}).status_code == 422, bad[:20]
    assert owner.patch("/api/household", json={"timezone": "Pacific/Auckland"}).status_code == 403   # CSRF header
    assert owner.patch("/api/household", headers=H, json={"timezone": "Pacific/Auckland"}).status_code == 200
    assert member.get("/api/state").json()["household"]["timezone"] == "Pacific/Auckland"
    assert owner.patch("/api/household", headers=H, json={"timezone": ""}).status_code == 200   # back to server time
    assert owner.get("/api/state").json()["household"]["timezone"] is None
    z = member.get("/api/timezones").json()
    assert "Pacific/Auckland" in z["zones"] and z["server"]
    assert TestClient(main.app).get("/api/timezones").status_code == 401


def test_state_today_follows_household(env, monkeypatch):
    data, _ = env
    owner, _ = _owner_and_member(data)
    owner.patch("/api/household", headers=H, json={"timezone": "America/New_York"})
    freeze(monkeypatch, local("America/New_York", 2026, 12, 31, 23, 30))
    st = owner.get("/api/state").json()
    assert st["today"] == "2026-12-31"
    owner.patch("/api/household", headers=H, json={"timezone": "Pacific/Auckland"})
    st = owner.get("/api/state").json()
    assert st["today"] == "2027-01-01"
    assert "2027-01" in [m["ym"] for m in st["months"]]   # Auckland's January exists already


def test_two_tabs_same_household_agree(env, monkeypatch):
    """Two tabs (even from browsers in different zones) get the household's date, not their own."""
    data, _ = env
    owner, _ = _owner_and_member(data)
    owner.patch("/api/household", headers=H, json={"timezone": "America/New_York"})
    tab2 = client_for("sam")
    freeze(monkeypatch, local("America/New_York", 2026, 12, 31, 23, 30))
    assert owner.get("/api/state").json()["today"] == tab2.get("/api/state").json()["today"] == "2026-12-31"


def test_close_month_at_month_end_uses_household_date(env, monkeypatch):
    data, _ = env
    owner, _ = _owner_and_member(data)
    owner.patch("/api/household", headers=H, json={"timezone": "America/New_York"})
    # Jan 31, 23:30 in New York: still January there although the UTC server is in February.
    freeze(monkeypatch, local("America/New_York", 2027, 1, 31, 23, 30))
    months = [m["ym"] for m in owner.get("/api/state").json()["months"]]
    assert "2027-02" not in months
    conn = main._households[next(iter(main._households))]
    with pytest.raises(core.BudgetError, match="isn't set up|hasn't started"):
        core.close_month(conn, "2027-02", None, clock.household_today("America/New_York"))
    # Closing January on its last evening is "closing the current month early": February opens now.
    open_before = [m["ym"] for m in owner.get("/api/state").json()["months"] if m["status"] == "open"]
    for ym in open_before[:-1]:
        assert owner.post(f"/api/months/{ym}/close", headers=H).status_code == 200
    assert owner.post("/api/months/2027-01/close", headers=H).status_code == 200
    months = {m["ym"]: m["status"] for m in owner.get("/api/state").json()["months"]}
    assert months["2027-01"] == "closed" and months["2027-02"] == "open"


def test_signup_takes_browser_zone_and_ignores_garbage(env, monkeypatch):
    data, sent = env
    monkeypatch.setattr(main, "SIGNUPS", "open", raising=False)
    hid_good = accounts.create_household(main._acct or accounts.open_accounts(data), data, "A", timezone="Asia/Tokyo")
    hid_bad = accounts.create_household(main._acct or accounts.open_accounts(data), data, "B", timezone="../../etc/passwd")
    acct = main._acct or accounts.open_accounts(data)
    zones = dict(acct.execute("SELECT id, timezone FROM households WHERE id IN (?,?)", (hid_good, hid_bad)).fetchall())
    assert zones == {hid_good: "Asia/Tokyo", hid_bad: None}


# ---------------------------------------------------------------- migration on a demo copy

def test_migration_adds_null_zone_on_demo_copy(tmp_path):
    demo.build(tmp_path / "demo", months=3, seed=7)
    copy = tmp_path / "copy"
    shutil.copytree(tmp_path / "demo", copy)
    path = accounts.accounts_path(copy)
    raw = sqlite3.connect(path)
    # Downgrade to the older households table: drop the column as an old install would lack it.
    raw.execute("ALTER TABLE households DROP COLUMN timezone")
    before = raw.execute("SELECT id, name, currency, fund_cents FROM households ORDER BY id").fetchall()
    raw.commit(); raw.close()
    conn = accounts.open_accounts(copy)           # runs _ensure_columns
    conn.close()
    conn = accounts.open_accounts(copy)           # twice: idempotent
    rows = conn.execute("SELECT id, name, currency, fund_cents, timezone FROM households ORDER BY id").fetchall()
    conn.close()
    assert [tuple(r)[:4] for r in rows] == [tuple(r) for r in before]
    assert all(r["timezone"] is None for r in rows)   # nothing moves on upgrade: server time


# ---------------------------------------------------------------- QA round 1 fixes

def test_offsite_prunes_new_utc_names():
    from tools.offsite_backup import keep_set
    names = [f"banktab-202612{d:02d}-030000Z.tar.gz.age" for d in range(1, 29)]
    assert len(keep_set(names, daily=7, monthly=12)) == 7


def test_offsite_prunes_mixed_old_and_new_names():
    """Backups named before (no Z) and after (Z) are one series: newest 7 kept, plus one per month."""
    from tools.offsite_backup import keep_set
    old = [f"banktab-202611{d:02d}-030000.tar.gz.age" for d in range(1, 31)]
    new = [f"banktab-202612{d:02d}-030000Z.tar.gz.age" for d in range(1, 11)]
    stranger = ["notes.txt", "banktab-20261205-030000X.tar.gz.age"]
    keep = keep_set(old + new + stranger, daily=7, monthly=12)
    assert set(new[-7:]) <= keep
    assert set(stranger) <= keep                       # never ours to delete
    assert old[-1] in keep                             # newest of November stays as its month's copy
    assert len(keep & set(old + new)) == 8


def test_patch_refuses_non_place_zones(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    for bad in ("localtime", "Factory", "posixrules"):
        assert owner.patch("/api/household", headers=H, json={"timezone": bad}).status_code == 422, bad
    assert not {"localtime", "Factory", "posixrules"} & set(owner.get("/api/timezones").json()["zones"])


def test_mcp_default_month_is_household_month(env, monkeypatch):
    """MCP tools called without a month must use the household's month, like /api/state does."""
    data, _ = env
    owner, _ = _owner_and_member(data)
    # 12:00 UTC on Dec 31 is 02:00 Jan 1 in Kiritimati (UTC+14); pin the server's own date to Dec 31.
    freeze(monkeypatch, dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.timezone.utc))
    monkeypatch.setattr(clock.dt, "date", type("D", (dt.date,), {"today": classmethod(lambda c: dt.date(2026, 12, 31))}))
    assert owner.get("/api/state").json()["today"] == "2026-12-31"       # server time: December exists
    assert owner.patch("/api/household", headers=H, json={"timezone": "Pacific/Kiritimati"}).status_code == 200
    st = owner.get("/api/state").json()
    assert st["today"] == "2027-01-01" and "2027-01" in [m["ym"] for m in st["months"]]
    user = dict(accounts.open_accounts(data).execute(main.USER_SQL + " WHERE u.role='owner'").fetchone())
    ctx = ai.Ctx(main.household_conn(user["household_id"], clock.household_today(user)), user)
    assert ctx.today == dt.date(2027, 1, 1)
    assert ai.t_month_overview(ctx, {})["month"] == "2027-01"
