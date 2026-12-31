"""Banktab: HTTP API + static front end.

Run locally:  .venv/Scripts/python -m uvicorn app.main:app --reload

Settings (environment variables):
  BUDGET_DATA_DIR       folder for accounts.db + households/ (default ./data)
  BUDGET_SECURE_COOKIE  1 forces HTTPS-only cookies (automatic when the request is HTTPS, so rarely needed)
  BUDGET_SIGNUP         "open" lets anyone create a household; default "closed" (invites still work)
  BUDGET_BASE_URL       public address used in emailed links, e.g. https://budget.example.com
  BUDGET_MAX_HOUSEHOLDS cap on households created by sign-up (default 100)
  BUDGET_SMTP_HOST / _PORT / _USER / _PASSWORD / _FROM   outgoing email; without it links go to the log
  BUDGET_BACKUP_KEEP    daily automatic backups to keep in <data>/backups (default 14, 0 = off)
  BANKTAB_NO_PRICES     any value turns off the Yahoo Finance price lookups for vaults
  BUDGET_LEGACY_NAME    household name used by migrate-legacy (default "Our budget")
  BUDGET_SOURCE_URL     where this copy's source code lives (AGPL-3.0: set it if you changed the code)

Banktab is free software under the GNU Affero General Public License v3.0 (see LICENSE).
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import ipaddress
from itertools import combinations
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, BeforeValidator, Field, StrictBool, StrictInt

from . import accounts, activity, ai, cards, clock, core, roles, scope as scope_rules, totp
from . import vaults as V
from .accounts import check_password, hash_password, sha

# ---------------------------------------------------------------- shared input types
# docs/DECISIONS/0011-input-limits.md. SQLite keeps an INTEGER in a signed 64-bit value; a bigger
# Python int makes the driver raise OverflowError, which was a 500 with a traceback (SEC-007). So
# every id is bounded where it comes in, and anything out of range is a plain 422.
ID_MAX = 2**63
# Body ids are strict: lax mode would read JSON true as 1 and "3" as 3 (found in review). The app always
# sends numbers. Path and query ids arrive as text, so those stay lax.
StrictId = Annotated[StrictInt, Field(ge=1, lt=ID_MAX)]
PathId = Annotated[int, PathParam(ge=1, lt=ID_MAX)]
QueryId = Annotated[int | None, Query(ge=1, lt=ID_MAX)]
# Months and dates are checked for real by core.valid_ym / core.valid_date; these caps only stop
# a megabyte of text reaching them (SEC-008). The longest valid values are 7 and 10 characters.
Ym = Annotated[str, Field(max_length=7)]
DateStr = Annotated[str, Field(max_length=10)]
Intent = Annotated[str, Field(max_length=20)]
Group = Annotated[str, Field(max_length=40)]   # the setup form's limit; a long one widened the Bank page
YmPath = Annotated[str, PathParam(max_length=7)]
YmQuery = Annotated[str | None, Query(max_length=7)]
# A person's or household's name, cleaned before pydantic's own string check: an unpaired surrogate
# (\ud800) in a JSON string is valid JSON but pydantic would reject it and SQLite cannot store it.
CleanName = Annotated[str, BeforeValidator(lambda v: accounts.one_line(v) if isinstance(v, str) else v)]
MonthQuery = Annotated[str, Query(max_length=7)]
TAGS_MAX = 50   # trackers on one entry; also keeps the SQL well under SQLite's variable limit

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("BUDGET_DATA_DIR", ROOT / "data"))
SECURE_COOKIE = os.environ.get("BUDGET_SECURE_COOKIE", "0") == "1"
SIGNUP_OPEN = os.environ.get("BUDGET_SIGNUP", "closed").lower() == "open"
BASE_URL = os.environ.get("BUDGET_BASE_URL", "").rstrip("/")
MAX_HOUSEHOLDS = int(os.environ.get("BUDGET_MAX_HOUSEHOLDS", "100"))
BACKUP_KEEP = int(os.environ.get("BUDGET_BACKUP_KEEP", "14"))
VERSION = "1.0.0"
SOURCE_URL = os.environ.get("BUDGET_SOURCE_URL", "")
THEMES = ("bank", "paper", "system")
ACCENTS = ("teal", "blue", "violet", "rose", "amber", "green", "graphite", "gold")
MAX_BODY = 3 * 1024 * 1024  # bytes; CSV imports are the biggest requests
COOKIE = "budget_session"
SESSION_DAYS = 90
STATIC = Path(__file__).with_name("static")

@__import__("contextlib").asynccontextmanager
async def _lifespan(_app):
    # Open the accounts database at startup (not on the first visit), so a new install prints
    # its setup code right away and backups start on schedule.
    with _lock:
        acct()
    yield


def _route_gate(request: Request):
    """Default deny. Every route must declare its permission with Depends(allow(...)); one that
    doesn't (a new route someone forgot) is refused here before its code runs."""
    if _declared_action(request.scope.get("endpoint")) is None:
        raise HTTPException(403, "This action has no permission set, so it's turned off.")


_DECLARED: dict = {}


def _declared_action(endpoint):
    if not _DECLARED:
        from fastapi.routing import APIRoute
        for r in app.routes:
            if isinstance(r, APIRoute):
                _DECLARED[r.endpoint] = _find_action(r.dependant)
    return _DECLARED.get(endpoint)


def _find_action(dependant):
    for d in dependant.dependencies:
        action = getattr(d.call, "perm_action", None) or _find_action(d)
        if action:
            return action
    return None


# The reference file (docs/openapi.json) is built from app.openapi() by tools/openapi.py. The live
# server keeps the interactive docs off on purpose (docs_url, redoc_url, openapi_url are None).
OPENAPI_TAGS = [
    {"name": "Authentication", "description": "Sign in, sign-up, password reset, invitation links and first-run setup."},
    {"name": "Account", "description": "Your own profile, password and two-step login."},
    {"name": "Household", "description": "Household settings, members, invitations, backups and the emergency fund."},
    {"name": "Activity log", "description": "Who changed what in this household. Owner and Partner only."},
    {"name": "Budget", "description": "Months, entries, moves, budgets and reports."},
    {"name": "Categories", "description": "Budget categories and the order they appear in."},
    {"name": "Cards", "description": "Cards and the purchases imported from their statements."},
    {"name": "Bills", "description": "Recurring bills."},
    {"name": "Income", "description": "Planned monthly income."},
    {"name": "Trackers", "description": "Trackers and category tags."},
    {"name": "Vaults", "description": "Savings, investments and net worth outside the budget."},
    {"name": "Export and import", "description": "CSV downloads and statement import checks."},
    {"name": "AI access", "description": "AI connector keys and the MCP endpoint."},
    {"name": "Display", "description": "Read-only month summary for a wall display."},
    {"name": "Debug", "description": "Debug recordings."},
]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan,
              dependencies=[Depends(_route_gate)],
              title="Banktab API", version=VERSION,
              description=("Banktab is a self-hosted envelope-budgeting app. Each household's budget lives in its own "
                           "SQLite database. The app sends the session cookie and, on writes, an X-Budget: 1 header."),
              openapi_tags=OPENAPI_TAGS)
_acct = None
_households: dict[int, object] = {}
_synced: set[tuple[int, str]] = set()
_lock = threading.Lock()


def _locked():
    """One request at a time. Plenty for a handful of households on SQLite."""
    with _lock:
        yield


def acct(_=Depends(_locked)):
    return _open_acct()


def _open_acct():
    """The accounts database. The caller must hold _lock."""
    global _acct
    if _acct is None:
        core.private_files(DATA_DIR)          # before any file is created (decision 0032)
        first_run = not accounts.accounts_path(DATA_DIR).exists()
        legacy = DATA_DIR / "budget.db"
        if first_run and legacy.exists():
            # Upgrading from the single-household version: move it over automatically.
            accounts.migrate_legacy(legacy, DATA_DIR, os.environ.get("BUDGET_LEGACY_NAME", "Our budget"))
        _acct = accounts.open_accounts(DATA_DIR)
        _first_run_check(_acct)
        _start_backups()
    return _acct


_setup_code: str | None = None


def _first_run_check(conn) -> None:
    """No logins yet: print a one-time code to the server log. Whoever creates the first
    account must enter it, so a stranger who finds a fresh install first can't claim it."""
    global _setup_code
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        _setup_code = None
        return
    raw = secrets.token_hex(4).upper()
    _setup_code = f"{raw[:4]}-{raw[4:]}"
    msg = f"No accounts yet. Open the app and create the first one with this setup code: {_setup_code}"
    # print, not log: one clear banner even before logging is configured
    print(f"\n{'=' * 72}\n  {msg}\n{'=' * 72}\n", flush=True)


_backup_thread = None


def _start_backups() -> None:
    """Daily copies of every database into <data>/backups, kept for BACKUP_KEEP days."""
    global _backup_thread
    if BACKUP_KEEP <= 0 or _backup_thread is not None:
        return
    dest = DATA_DIR / "backups"

    def loop():
        time.sleep(60)  # let the app finish starting
        while True:
            try:
                runs = sorted(p for p in dest.glob("backup-*") if p.is_dir())
                if not runs or time.time() - runs[-1].stat().st_mtime > 20 * 3600:
                    with _lock:
                        accounts.backup_all(DATA_DIR, dest, BACKUP_KEEP)
                with _lock:
                    _debug_cleanup(_acct)
                    _ai_cleanup(_acct)
            except Exception:
                accounts.log.exception("Automatic backup failed")
            time.sleep(3600)

    _backup_thread = threading.Thread(target=loop, name="backups", daemon=True)
    _backup_thread.start()


# hid -> (connection, month) whose months are known to exist through that month.
_rolled: dict[int, tuple[object, str]] = {}


def household_conn(hid: int, today: dt.date | None = None):
    conn = _households.get(hid)
    if conn is None:
        conn = _households[hid] = accounts.open_household(DATA_DIR, hid)
    _roll_months(hid, conn, today or clock.household_today(None))
    return conn


def _roll_months(hid: int, conn, today: dt.date) -> None:
    """Create this calendar month (and any skipped ones) once per household per month.

    This used to run inside every GET /api/state, so each page view opened a write
    transaction. Now it runs when a household is first opened and on the first request after
    the month changes; every other read is read-only. Requests are serialised by _lock, so two
    tabs loading at midnight still create the month once (and INSERT OR IGNORE backs that up).
    The cache is keyed on the connection object too, so a reopened or replaced database is
    checked again."""
    ym = core.ym_of(today)
    seen = _rolled.get(hid)
    if seen is not None and seen[0] is conn and seen[1] == ym:
        return
    if conn.execute("SELECT 1 FROM months WHERE ym >= ?", (ym,)).fetchone() is None:
        with core.tx(conn):
            core.ensure_months(conn, ym)
    _rolled[hid] = (conn, ym)


def close_household(hid: int) -> None:
    _rolled.pop(hid, None)
    conn = _households.pop(hid, None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------- rate limits

_hits: dict[str, list[float]] = defaultdict(list)
_failures = _hits  # name kept for tests


def _limited(key: str, limit: int, window: float) -> bool:
    now = time.time()
    if len(_hits) > 20000:  # a flood of junk keys can't grow memory forever
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > 3600]:
            del _hits[k]
    _hits[key] = [t for t in _hits[key] if now - t < window]
    return len(_hits[key]) >= limit


def _hit(key: str) -> None:
    _hits[key].append(time.time())


def _unlocked_verify(password: str, stored: str) -> bool:
    """Check a password WITHOUT holding the global lock. scrypt takes ~190 ms; doing it under
    the lock let a stream of wrong logins stall every other request. The caller must hold
    _lock on entry (it is released for the hash, then taken again) and must re-read anything
    it cares about afterwards, because other requests may have run in between."""
    _lock.release()
    try:
        return check_password(password, stored)
    finally:
        _lock.acquire()


# Failed logins across ALL accounts and addresses per minute. Whoever rotates addresses can
# dodge the per-IP limits, but not this one. While a flood keeps it full, logins from new
# browsers wait until a minute passes with fewer than 30 failures. Known devices (below) and
# existing sessions are not affected. See docs/DECISIONS/0012-known-device-login-cookie.md.
GLOBAL_LOGIN_FAILS = 30
GLOBAL_LOGIN_WINDOW = 60

# Login attempts that share a key (IP + username, or one user's password confirms) run one at
# a time. Without this, the right password sent twice after four typos was refused: both
# copies counted an attempt before either hash finished. A fixed set of locks, so a flood of
# junk usernames can't grow memory. Two keys sharing a stripe only wait for each other.
_stripes = [threading.Lock() for _ in range(64)]


def _stripe(key: str) -> threading.Lock:
    return _stripes[int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") % len(_stripes)]


def _ip(request: Request) -> str:
    """The client address as a rate-limit bucket. One IPv6 customer usually gets a whole /64
    and can pick any address in it, so per-address limits would be free to dodge there."""
    host = request.client.host if request.client else "?"
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


# ---------------------------------------------------------------- known devices
# After a full login the browser gets a signed "known device" cookie. The OWASP device-cookie
# idea: a login from a browser that has logged in to this account before skips the global and
# per-account throttles, so a spray from other addresses can't lock the real owner out. It is
# not a session and grants nothing else. It is tied to the password hash, so changing the
# password forgets every device.
DEVICE_COOKIE = "budget_device"
DEVICE_DAYS = 180
_device_keys: dict[str, bytes] = {}


def _device_key() -> bytes:
    """32 random bytes kept in the data folder, made on first use. The caller holds _lock."""
    path = DATA_DIR / "device.key"
    cached = _device_keys.get(str(path))
    if cached:
        return cached
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        key = b""
    if len(key) != 32:
        key = secrets.token_bytes(32)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        os.replace(tmp, path)
    _device_keys[str(path)] = key
    return key


def _device_mac(user_id: int, issued: int, password_hash: str) -> str:
    msg = f"{user_id}.{issued}.{password_hash}".encode()
    return hmac.new(_device_key(), msg, hashlib.sha256).hexdigest()


def _known_device(request: Request, row) -> str | None:
    """The cookie's signature if this browser logged in to this exact account (same password)
    within DEVICE_DAYS, else None. The signature doubles as the per-device limit key."""
    raw = request.cookies.get(DEVICE_COOKIE, "")
    if row is None or len(raw) > 200:
        return None
    parts = raw.split(".")
    # ASCII digits only: str.isdigit() also accepts superscripts like '²' (latin-1 0xB2)
    # that int() then rejects, which turned a hostile cookie into a 500.
    if len(parts) != 3 or not (parts[0].isascii() and parts[0].isdigit()) \
            or not (parts[1].isascii() and parts[1].isdigit()):
        return None
    uid, issued, mac = int(parts[0]), int(parts[1]), parts[2]
    if uid != row["id"] or not 0 <= time.time() - issued <= DEVICE_DAYS * 86400:
        return None
    # Compare bytes: the cookie is text a client controls, and compare_digest refuses
    # non-ASCII str. A high byte in the signature is simply an unknown device.
    expected = _device_mac(uid, issued, row["password_hash"]).encode("ascii")
    if not hmac.compare_digest(mac.encode("ascii", "replace"), expected):
        return None
    return mac[:32]


def _remember_device(conn, user_id: int, response: Response, request: Request) -> None:
    row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
    if row is None:
        return
    issued = int(time.time())
    value = f"{user_id}.{issued}.{_device_mac(user_id, issued, row['password_hash'])}"
    response.set_cookie(DEVICE_COOKIE, value, max_age=DEVICE_DAYS * 86400, httponly=True,
                        secure=_https(request), samesite="strict", path="/api/login")


_DUMMY_HASH = hash_password(secrets.token_hex(8))


# ---------------------------------------------------------------- sessions

USER_SQL = """SELECT u.id, u.username, u.email, u.email_verified_at, u.display_name, u.household_id, u.role,
                     u.theme, u.accent, u.style, u.totp_on_at, h.name AS household_name, h.setup_done, h.currency,
                     h.buffer_cents, h.fund_cents, h.fund_as_of, h.fund_set_at, h.fund_category_id, h.timezone
              FROM users u JOIN households h ON h.id = u.household_id"""


def current_user(request: Request, conn=Depends(acct)):
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Please log in")
    row = conn.execute(USER_SQL + " JOIN sessions s ON s.user_id = u.id WHERE s.token_hash=? AND s.expires_at > datetime('now')",
                       (sha(token),)).fetchone()
    if row is None:
        raise HTTPException(401, "Please log in")
    # Cross-site requests can't set custom headers, so this blocks CSRF on writes.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-budget") != "1":
        raise HTTPException(403, "Missing request header")
    return dict(row)


class StepUp(BaseModel):
    password: str | None = Field(None, max_length=200)
    code: str | None = Field(None, max_length=40)


_ALLOW: dict = {}


def allow(action: str):
    """The one permission check. Returns a dependency (one per action, so FastAPI's per-request
    cache and the route gate both see the same object) that hands the route the logged-in user, or
    answers 403 with a plain message when their role (app/roles.py) doesn't allow the action."""
    if action not in roles.ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if action in _ALLOW:
        return _ALLOW[action]
    if action == "public":
        def check():
            return None
    else:
        def check(user=Depends(current_user)):
            if not roles.can(user["role"], action):
                raise HTTPException(403, roles.denied(user["role"], action))
            return user
    check.perm_action = action
    check.__name__ = f"allow_{action}"
    _ALLOW[action] = check
    return check


def _step_up_if_needed(conn, user, action: str, body) -> None:
    """Password step-up where roles.needs_step_up says so (e.g. a Partner deleting a vault)."""
    if roles.needs_step_up(user["role"], action):
        _step_up(conn, user, getattr(body, "password", None), getattr(body, "code", None))


def db(user=Depends(current_user)):
    """The logged-in user's household budget. Nothing else is reachable from here."""
    conn = household_conn(user["household_id"], clock.household_today(user))
    if user["household_id"] not in _creators_filled:
        _fill_creators(conn, user["household_id"])
        _creators_filled.add(user["household_id"])
    key = (user["id"], user["display_name"])
    if key not in _synced:
        accounts.sync_member(conn, user)
        _synced.add(key)
    return conn


def visible_scope(user=Depends(current_user), aconn=Depends(acct), conn=Depends(db)):
    """The category ids this person may see, or None for every category (decision 0031).

    Reads the stored scope afresh on every request, so a change made in another tab applies to
    the next request. Every category-bearing route declares this dependency; the route-walking
    test fails if one is added without it. roles.visible_categories() is the one answer to
    "which categories?"; archived and deleted categories drop out here."""
    return scope_rules.resolve(conn, aconn, user["household_id"], user)


visible_scope.uses_scope = True


def _scope_of(dep) -> set[int] | None:
    """The visible-category set injected by visible_scope. When a route function is called
    directly (the AI connector and some tests do), FastAPI is not there to inject it, so a
    Depends sentinel means every category."""
    return dep if isinstance(dep, set) else None


def _must_use(visible: set[int] | None, category_id: int | None) -> None:
    """A write outside the categories this person was given: 403 with the agreed message."""
    if visible is not None and (category_id is None or category_id not in visible):
        raise HTTPException(403, scope_rules.SCOPE_DENIED)


def _must_see(visible: set[int] | None, category_id: int | None, message: str = "No such category") -> None:
    """A read or change of a hidden category by id: 404, so it doesn't confirm it exists."""
    if visible is not None and (category_id is None or category_id not in visible):
        raise HTTPException(404, message)


def _tx_select(visible: set[int] | None) -> str:
    """TX_SELECT with the other half of a move hidden when its category is out of scope."""
    other = scope_rules.literal("o.category_id", visible)
    return TX_SELECT.replace("WHERE o.move_id = t.move_id AND o.id != t.id)",
                             f"WHERE o.move_id = t.move_id AND o.id != t.id AND {other})")


def _tx_desc(visible: set[int] | None) -> str:
    """The description a scoped person may search and read. A move's stored description names
    both categories, so when the other half is out of scope its name is replaced by "another
    category". Works on any query with `transactions t`; unchanged when visible is None."""
    if visible is None:
        return "t.description"
    other = scope_rules.literal("o.category_id", visible)
    other_name = ("(SELECT c2.name FROM transactions o JOIN categories c2 ON c2.id = o.category_id "
                  f"WHERE o.move_id = t.move_id AND o.id != t.id AND {other})")
    own = "(SELECT c3.name FROM categories c3 WHERE c3.id = t.category_id)"
    return ("CASE WHEN t.kind = 'move' THEN 'Move ' || CASE WHEN t.amount_cents > 0 THEN "
            f"COALESCE({own}, '') || ' → ' || COALESCE({other_name}, 'another category') "
            f"ELSE COALESCE({other_name}, 'another category') || ' → ' || COALESCE({own}, '') END "
            "ELSE t.description END")


def _visible_vault(v: dict, visible: set[int] | None) -> bool:
    """A vault whose feeding category is hidden is hidden too; a vault with no category is
    household-level and stays visible."""
    return scope_rules.sees(visible, v["category_id"], uncategorised_ok=True)


def _vault_row(conn, vid: int, visible: set[int] | None = None):
    v = conn.execute("SELECT * FROM vaults WHERE id=?", (vid,)).fetchone()
    if v is None or not _visible_vault(dict(v), visible):
        raise HTTPException(404, "That vault was deleted. Reload to see the current ones.")
    return dict(v)


_creators_filled: set[int] = set()


def _fill_creators(conn, household_id: int) -> None:
    """Entries from before roles (the old sheet, early imports) may have no entered_by. They are
    credited to the household Owner (decision 0021): a Member can then change only what they
    really added, and nothing old becomes editable by a Member by accident. The caller holds _lock."""
    aconn = _open_acct()
    o = aconn.execute(USER_SQL + " WHERE u.household_id=? AND u.role='owner'", (household_id,)).fetchone()
    if o is None or conn.execute("SELECT 1 FROM transactions WHERE entered_by IS NULL LIMIT 1").fetchone() is None:
        return
    with core.tx(conn):
        accounts.sync_member(conn, dict(o))
        conn.execute("UPDATE transactions SET entered_by=? WHERE entered_by IS NULL", (o["id"],))


def _https(request: Request) -> bool:
    return SECURE_COOKIE or request.url.scheme == "https"


def _start_session(conn, user_id: int, response: Response, request: Request) -> None:
    token = secrets.token_urlsafe(32)
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=SESSION_DAYS)
    conn.execute("DELETE FROM sessions WHERE expires_at <= datetime('now')")
    conn.execute("INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?,?,?)",
                 (sha(token), user_id, expires.strftime("%Y-%m-%d %H:%M:%S")))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=_https(request), samesite="strict", path="/")
    _remember_device(conn, user_id, response, request)


def _require_header(request: Request) -> None:
    if request.headers.get("x-budget") != "1":
        raise HTTPException(403, "Missing request header")


def _link(request: Request, route: str, token: str) -> str:
    if not BASE_URL and accounts.email_enabled():
        # The Host header is attacker-controlled; never put it in an emailed link.
        raise HTTPException(500, "The server needs BUDGET_BASE_URL set before it can send email links.")
    base = BASE_URL or str(request.base_url).rstrip("/")
    return f"{base}/#/{route}?token={token}"


def _purge_unconfirmed(conn) -> None:
    """Sign-ups that never confirmed their email within 7 days: remove the login, and the
    household too if nobody else is in it (keeps spam from filling the sign-up cap)."""
    stale = conn.execute(
        """SELECT u.id, u.household_id FROM users u
           WHERE u.verify_required=1 AND u.email_verified_at IS NULL AND u.created_at < datetime('now', '-7 days')""").fetchall()
    for u in stale:
        conn.execute("DELETE FROM users WHERE id=?", (u["id"],))
        if not conn.execute("SELECT 1 FROM users WHERE household_id=?", (u["household_id"],)).fetchone():
            conn.execute("DELETE FROM tokens WHERE household_id=?", (u["household_id"],))
            conn.execute("DELETE FROM households WHERE id=?", (u["household_id"],))
            close_household(u["household_id"])
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(accounts.household_path(DATA_DIR, u["household_id"])) + suffix)
                if p.exists():
                    p.unlink()


# Registered before security_headers, so it sits *inside* it: it sees the route's single-chunk
# body (so minimum_size works; behind security_headers every body arrives streamed and even
# tiny replies would be compressed), and security_headers then adds CSP and Cache-Control to
# the compressed reply. Level 6 is zlib's default speed/size balance. See docs/DECISIONS.
# BREACH needs a secret in the body next to reflected input; our CSRF defence is a header,
# and session tokens live only in cookies, so compressing JSON is safe here.
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=6)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        length = request.headers.get("content-length")
        if length is None and request.headers.get("transfer-encoding"):
            # Streamed bodies could skip the size check below.
            return JSONResponse({"detail": "Content-Length required"}, status_code=411)
        if int(length or 0) > MAX_BODY:
            return JSONResponse({"detail": "That's too big to upload."}, status_code=413)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if _https(request):
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith("/api/") or request.url.path == "/mcp":
        resp.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/"):
        # Always revalidate (cheap 304 via ETag) so a normal refresh picks up new versions of the app.
        resp.headers["Cache-Control"] = "no-cache"
    return resp



@app.exception_handler(core.BudgetError)
async def budget_error(_req, exc: core.BudgetError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_error(_req, exc: sqlite3.IntegrityError):
    # Safety net: the database refused a write (duplicate, missing link). The transaction was rolled
    # back; tell the person plainly instead of failing with a 500.
    return JSONResponse({"detail": "That conflicts with something already saved. Refresh and try again."}, status_code=409)


@app.exception_handler(accounts.AccountError)
async def account_error(_req, exc: accounts.AccountError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(OverflowError)
async def overflow_error(_req, _exc: OverflowError):
    # Every id is bounded by the Id types above; this only catches a number we missed, so the
    # person sees a plain message and no traceback reaches the log as a 500.
    return JSONResponse({"detail": "That number is too big."}, status_code=422)


def _no_surrogates(value):
    """Lone surrogates cannot be encoded as UTF-8 JSON, so a validation error about one used to
    crash while sending the 422 and return a 500 instead."""
    if isinstance(value, str):
        return "".join(ch for ch in value if not 0xD800 <= ord(ch) <= 0xDFFF)
    if isinstance(value, dict):
        return {_no_surrogates(k): _no_surrogates(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_no_surrogates(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_error(_req, exc: RequestValidationError):
    return JSONResponse({"detail": _no_surrogates(jsonable_encoder(exc.errors()))}, status_code=422)


# ---------------------------------------------------------------- log in / out

class Login(BaseModel):
    username: str = Field(max_length=254)   # username or email
    password: str = Field(max_length=200)


@app.post("/api/login", summary="Sign in with a username or email and a password", tags=["Authentication"])
def login(body: Login, request: Request, response: Response, _perm=Depends(allow("public"))):
    _require_header(request)  # stops other sites logging you into their account
    who = body.username.strip()
    ip = _ip(request)
    key = f"login|{ip}|{who.lower()}"
    ip_key = f"login-ip|{ip}"
    acct_key = f"login-acct|{who.lower()}"  # across all IPs, against spread-out guessing
    with _stripe(key), _lock:  # stripe first, then _lock (see _stripe)
        conn = _open_acct()
        row = conn.execute("SELECT id, password_hash, email, email_verified_at, verify_required FROM users "
                           "WHERE username=? OR email=?", (who, who)).fetchone()
        device = _known_device(request, row)
        if device:
            # A browser that has logged in to this account before: spraying from elsewhere
            # can't use up its attempts. It gets its own small budget instead.
            mine = (key, ip_key, f"login-dev|{device}")
            limited = (_limited(key, 5, 900) or _limited(ip_key, 30, 900)
                       or _limited(mine[2], 10, 900))
        else:
            mine = (key, ip_key, acct_key, "login-global")
            limited = (_limited(key, 5, 900) or _limited(ip_key, 30, 900) or _limited(acct_key, 20, 3600)
                       or _limited("login-global", GLOBAL_LOGIN_FAILS, GLOBAL_LOGIN_WINDOW))
        if limited:
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        stored = row["password_hash"] if row else _DUMMY_HASH
        # Count the attempt BEFORE the slow hash, so a burst of parallel guesses from other
        # keys can't all slip past the limit while the first is still being checked.
        # Refunded on success.
        for k in mine:
            _hit(k)
        ok = _unlocked_verify(body.password, stored) and row is not None
        if not ok:
            raise HTTPException(401, "Wrong username or password")
        # The account may have changed while we were hashing (deleted, password changed), so
        # decide on a fresh read, never on the row from before the hash.
        fresh = conn.execute("SELECT id, password_hash, email, email_verified_at, verify_required FROM users "
                             "WHERE id=?", (row["id"],)).fetchone()
        if fresh is None or fresh["password_hash"] != stored:
            raise HTTPException(401, "Wrong username or password")
        for k in mine[1:]:
            if _hits.get(k):
                _hits[k].pop()
        _hits.pop(key, None)  # as before: a good login clears this IP+user's strikes
        return _login_finish(conn, fresh, request, response)

def _login_finish(conn, row, request, response):
    if row["verify_required"] and not row["email_verified_at"]:
        if not _limited(f"resend|{row['id']}", 3, 3600):
            _hit(f"resend|{row['id']}")
            _send_verify(conn, request, row["id"], row["email"])
        raise HTTPException(403, "Please confirm your email first. We just sent you a new link.")
    if _twofa_on(conn, row["id"]):
        # Right password; the session only starts after the code (POST /api/login/2fa).
        return {"twofa": True, "ticket": _new_challenge(conn, row["id"])}
    _start_session(conn, row["id"], response, request)
    return {"ok": True}


# ---------------------------------------------------------------- two-step login

CHALLENGE_MINUTES = 5
CHALLENGE_TRIES = 5


def _twofa_on(conn, user_id: int) -> bool:
    row = conn.execute("SELECT totp_on_at FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(row and row["totp_on_at"])


def _new_challenge(conn, user_id: int) -> str:
    raw = secrets.token_urlsafe(32)
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=CHALLENGE_MINUTES)
    conn.execute("DELETE FROM login_challenges WHERE expires_at <= datetime('now') OR user_id=?", (user_id,))
    conn.execute("INSERT INTO login_challenges(token_hash, user_id, expires_at) VALUES (?,?,?)",
                 (sha(raw), user_id, expires.strftime("%Y-%m-%d %H:%M:%S")))
    return raw


def _check_second_factor(conn, user_id: int, code: str) -> str | None:
    """'totp' or 'recovery' if the code is good (and uses it up), else None."""
    row = conn.execute("SELECT totp_secret, totp_last_step FROM users WHERE id=? AND totp_on_at IS NOT NULL",
                       (user_id,)).fetchone()
    if row is None:
        return None
    step = totp.verify(row["totp_secret"], code, last_step=row["totp_last_step"])
    if step is not None:
        conn.execute("UPDATE users SET totp_last_step=? WHERE id=?", (step, user_id))
        return "totp"
    norm = totp.normalize_recovery(code)
    if len(norm) == 12:
        used = conn.execute("UPDATE recovery_codes SET used_at=datetime('now') WHERE user_id=? AND code_hash=? AND used_at IS NULL",
                            (user_id, sha(norm))).rowcount
        if used:
            return "recovery"
    return None


def _recovery_left(conn, user_id: int) -> int:
    return conn.execute("SELECT count(*) FROM recovery_codes WHERE user_id=? AND used_at IS NULL", (user_id,)).fetchone()[0]


def _new_recovery_codes(conn, user_id: int) -> list[str]:
    codes = totp.new_recovery_codes()
    conn.execute("DELETE FROM recovery_codes WHERE user_id=?", (user_id,))
    conn.executemany("INSERT INTO recovery_codes(code_hash, user_id) VALUES (?,?)",
                     [(sha(totp.normalize_recovery(c)), user_id) for c in codes])
    return codes


class SecondStep(BaseModel):
    ticket: str = Field(max_length=200)
    code: str = Field(max_length=40)


def _wrong_code_message(code: str) -> str:
    """A 6-digit app code and a recovery code fail for different reasons; say the right one."""
    if len("".join(ch for ch in code if ch.isdigit())) == 6 and len(code.strip()) <= 8:
        return "That code isn't right. Check the time on your phone and try the newest code."
    return "That recovery code isn't right or was already used. Each one works once; try another."


@app.post("/api/login/2fa", summary="Finish signing in with a two-step or recovery code", tags=["Authentication"])
def login_second_step(body: SecondStep, request: Request, response: Response, conn=Depends(acct), _perm=Depends(allow("public"))):
    _require_header(request)
    # Errors are raised after the transaction commits, so a wrong guess is always counted.
    error = None
    with core.tx(conn):
        ch = conn.execute("SELECT * FROM login_challenges WHERE token_hash=? AND expires_at > datetime('now')",
                          (sha(body.ticket),)).fetchone()
        if ch is None:
            error = (401, "That took too long. Log in again.")
        elif _limited(f"2fa|{ch['user_id']}", 10, 900):
            error = (429, "Too many attempts. Try again in 15 minutes.")
        else:
            uid = ch["user_id"]
            kind = _check_second_factor(conn, uid, body.code)
            if kind is None:
                _hit(f"2fa|{uid}")
                if ch["tries"] + 1 >= CHALLENGE_TRIES:
                    conn.execute("DELETE FROM login_challenges WHERE token_hash=?", (ch["token_hash"],))
                    error = (401, "Too many wrong codes. Log in again.")
                else:
                    conn.execute("UPDATE login_challenges SET tries=tries+1 WHERE token_hash=?", (ch["token_hash"],))
                    error = (401, _wrong_code_message(body.code))
            else:
                conn.execute("DELETE FROM login_challenges WHERE token_hash=?", (ch["token_hash"],))
                _start_session(conn, uid, response, request)
                out = {"ok": True}
                if kind == "recovery":
                    out["recovery_left"] = _recovery_left(conn, uid)
    if error:
        raise HTTPException(*error)
    return out


@app.post("/api/logout", summary="Sign out of this browser", tags=["Authentication"])
def logout(request: Request, response: Response, user=Depends(allow("self")), conn=Depends(acct)):
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/config", summary="Public settings for the sign-in screen", tags=["Authentication"])
def config(conn=Depends(acct), _perm=Depends(allow("public"))):
    """Public: what the login screen should offer."""
    return {"signup": SIGNUP_OPEN, "email": accounts.email_enabled(), "first_run": _setup_code is not None,
            "version": VERSION, "source": SOURCE_URL}


@app.get("/api/health", summary="Check that the server is up", tags=["Authentication"])
def health(conn=Depends(acct), _perm=Depends(allow("public"))):
    conn.execute("SELECT 1").fetchone()
    return {"ok": True, "version": VERSION}


@app.get("/api/display/summary", summary="Month totals and over-budget categories for a display key", tags=["Display"])
def display_summary(request: Request, conn=Depends(acct), _perm=Depends(allow("public"))):
    """Read-only month totals for a wall display, authorized by a display key (tools/manage.py).
    Returns totals and the names of over-budget categories only: no transactions, notes or people."""
    ip = _ip(request)
    if _limited(f"display:{ip}", 30, 300):
        raise HTTPException(429, "Too many requests")
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    row = conn.execute("""SELECT d.household_id, h.timezone FROM display_keys d JOIN households h ON h.id = d.household_id
                          WHERE d.token_hash=?""", (sha(key),)).fetchone() if key else None
    if row is None:
        _hit(f"display:{ip}")
        raise HTTPException(401, "Display key required")
    conn.execute("UPDATE display_keys SET last_used_at=datetime('now') WHERE token_hash=?", (sha(key),))
    today = clock.household_today(row)
    hconn = household_conn(row["household_id"], today)
    ym = core.ym_of(today)  # household_conn has already created this month
    s = core.month_summary(hconn, ym, today)
    next_first = dt.date.fromisoformat(core.next_ym(ym) + "-01")
    over = [c["name"] for c in s["categories"] if not c["archived"] and c["left"] < 0]
    return {
        "ym": ym,
        "month": today.strftime("%B"),
        "budgeted": round(s["budgeted"] / 100, 2),
        "spent": round(s["spent"] / 100, 2),
        "left": round(s["left"] / 100, 2),
        "percent_spent": round(100 * s["spent"] / s["budgeted"]) if s["budgeted"] else 0,
        "days_left": (next_first - today).days,
        "over_budget": over,
    }


class FirstRunIn(BaseModel):
    code: str = Field(max_length=20)
    name: CleanName = Field(max_length=60)
    login: str = Field(min_length=2, max_length=254)   # an email address or a plain username
    password: str = Field(max_length=200)
    household: CleanName = Field("", max_length=60)


@app.post("/api/first-run", summary="Create the first account on a new install with the setup code", tags=["Authentication"])
def first_run(body: FirstRunIn, request: Request, response: Response, conn=Depends(acct), _perm=Depends(allow("public"))):
    """Create the very first account on a new install (needs the code from the server log)."""
    global _setup_code
    _require_header(request)
    if _setup_code is None:
        raise HTTPException(403, "This server is already set up. Log in instead.")
    if _limited(f"first-run|{_ip(request)}", 10, 3600):
        raise HTTPException(429, "Too many tries. Try again later.")
    # compare_digest rejects a non-ASCII str with TypeError, so compare bytes: a code typed
    # with other scripts, emoji or a lone surrogate is then a plain wrong code, not a 500.
    typed = body.code.strip().upper().replace(" ", "").encode("ascii", "replace")
    if not secrets.compare_digest(typed, _setup_code.encode("ascii")):
        _hit(f"first-run|{_ip(request)}")
        raise accounts.AccountError("That setup code isn't right. It's printed in the server log.")
    name = accounts.one_line(body.name)
    if not name:
        raise accounts.AccountError("Enter your name.")
    login = body.login.strip()
    email = accounts.clean_email(login) if "@" in login else None
    if not email and not all(c.isalnum() or c in "._-" for c in login):
        raise accounts.AccountError("Usernames can use letters, numbers, dots, dashes and underscores.")
    accounts.check_new_password(body.password)
    with core.tx(conn):
        # An existing household nobody can log in to (e.g. moved over from the old version) gets this owner.
        orphan = conn.execute("""SELECT id FROM households h WHERE NOT EXISTS
                                 (SELECT 1 FROM users u WHERE u.household_id = h.id) ORDER BY id LIMIT 1""").fetchone()
        hid = orphan["id"] if orphan else accounts.create_household(
            conn, DATA_DIR, accounts.one_line(body.household) or "Our budget")
        uid = conn.execute(
            """INSERT INTO users(username, email, email_verified_at, display_name, password_hash, household_id, role, theme, accent)
               VALUES (?,?,?,?,?,?,'owner',?,?)""",
            (login, email, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if email else None,
             name, hash_password(body.password), hid, accounts.DEFAULT_THEME, accounts.DEFAULT_ACCENT)).lastrowid
        _start_session(conn, uid, response, request)
    _setup_code = None
    return {"ok": True}


# ---------------------------------------------------------------- sign up, verify, reset

def _send_verify(conn, request: Request, user_id: int, email: str) -> None:
    token = accounts.make_token(conn, "verify", user_id=user_id, email=email)
    accounts.send_email(email, "Confirm your email for Banktab",
                        f"Confirm your email address to finish setting up your budget:\n\n{_link(request, 'verify', token)}\n\n"
                        "The link works for 48 hours. If you didn't sign up, you can ignore this email.")


class SignupIn(BaseModel):
    name: CleanName = Field(max_length=60)
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    household: CleanName = Field("", max_length=60)
    website: str = Field("", max_length=200)  # honeypot: people leave it empty, form-filling bots don't
    timezone: str = Field("", max_length=200)  # browser's IANA zone; invalid values fall back to server time


def _new_user(conn, *, name, email, password, household_id, role, verified: bool, require_verify: bool | None = None) -> int:
    name = accounts.one_line(name)
    if not name:
        raise accounts.AccountError("Enter your name.")
    accounts.check_new_password(password)
    if conn.execute("SELECT 1 FROM users WHERE username=? OR email=?", (email, email)).fetchone():
        raise accounts.AccountError("There's already an account with that email. Try logging in or resetting your password.")
    return conn.execute(
        """INSERT INTO users(username, email, email_verified_at, verify_required, display_name, password_hash, household_id, role,
                            theme, accent)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (email, email, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if verified else None,
         int(not verified if require_verify is None else require_verify), name, hash_password(password), household_id, role,
         accounts.DEFAULT_THEME, accounts.DEFAULT_ACCENT)).lastrowid


@app.post("/api/signup", summary="Create a new household account when sign-up is open", tags=["Authentication"])
def signup(body: SignupIn, request: Request, conn=Depends(acct), _perm=Depends(allow("public"))):
    _require_header(request)
    if not SIGNUP_OPEN:
        raise HTTPException(403, "Sign-ups are closed. Ask someone for an invite.")
    if body.website:
        return {"ok": True}  # quietly ignore bots
    if _limited(f"signup|{_ip(request)}", 5, 3600):
        raise HTTPException(429, "Too many sign-ups from here. Try again later.")
    email = accounts.clean_email(body.email)
    name = accounts.one_line(body.name)
    if not name:
        raise accounts.AccountError("Enter your name.")
    with core.tx(conn):
        _purge_unconfirmed(conn)
    if conn.execute("SELECT count(*) FROM households").fetchone()[0] >= MAX_HOUSEHOLDS:
        raise HTTPException(403, "Sign-ups are full right now. Ask for an invite.")
    _hit(f"signup|{_ip(request)}")
    with core.tx(conn):
        accounts.check_new_password(body.password)
        if conn.execute("SELECT 1 FROM users WHERE username=? OR email=?", (email, email)).fetchone():
            raise accounts.AccountError("There's already an account with that email. Try logging in or resetting your password.")
        hid = accounts.create_household(conn, DATA_DIR, accounts.one_line(body.household) or f"{name}'s budget",
                                         timezone=body.timezone)
        uid = _new_user(conn, name=name, email=email, password=body.password, household_id=hid, role="owner", verified=False)
        _send_verify(conn, request, uid, email)
    return {"ok": True, "verify": True}


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


@app.post("/api/verify", summary="Verify an email address with the link's token", tags=["Authentication"])
def verify(body: TokenIn, request: Request, response: Response, conn=Depends(acct), _perm=Depends(allow("public"))):
    _require_header(request)
    with core.tx(conn):
        t = accounts.use_token(conn, body.token, "verify")
        if t["email"]:
            taken = conn.execute("SELECT 1 FROM users WHERE (email=? OR username=?) AND id != ?",
                                 (t["email"], t["email"], t["user_id"])).fetchone()
            if taken:
                raise accounts.AccountError("Another account already uses that email.")
            old = conn.execute("SELECT email FROM users WHERE id=?", (t["user_id"],)).fetchone()["email"]
            conn.execute("UPDATE users SET email=? WHERE id=?", (t["email"], t["user_id"]))
            if old and old.lower() != t["email"].lower():
                accounts.send_email(old, "Your Banktab email address was changed",
                                    f"The email on your Banktab account was changed to {t['email']}.\n\n"
                                    "If that wasn't you, reset your password right away and tell whoever runs your Banktab server.")
        conn.execute("UPDATE users SET email_verified_at=datetime('now') WHERE id=?", (t["user_id"],))
        if _twofa_on(conn, t["user_id"]):
            return {"ok": True, "login": True}  # an email link alone never skips the two-step code
        _start_session(conn, t["user_id"], response, request)
    return {"ok": True}


class EmailIn(BaseModel):
    email: str = Field(max_length=254)


@app.post("/api/forgot", summary="Ask for a password reset link by email", tags=["Authentication"])
def forgot(body: EmailIn, request: Request, conn=Depends(acct), _perm=Depends(allow("public"))):
    """Always says the same thing, so it can't be used to find out who has an account."""
    _require_header(request)
    if _limited(f"forgot|{_ip(request)}", 5, 3600):
        raise HTTPException(429, "Too many requests. Try again later.")
    _hit(f"forgot|{_ip(request)}")
    row = conn.execute("SELECT id, email FROM users WHERE email=? AND email_verified_at IS NOT NULL",
                       (body.email.strip(),)).fetchone()
    if row:
        token = accounts.make_token(conn, "reset", user_id=row["id"])
        accounts.send_email(row["email"], "Reset your Banktab password",
                            f"Someone asked to reset your password. To choose a new one, open:\n\n{_link(request, 'reset', token)}\n\n"
                            "The link works for 1 hour. If it wasn't you, ignore this email and nothing changes.")
    return {"ok": True}


class ResetIn(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=200)


class ResetCheckIn(BaseModel):
    token: str = Field(max_length=200)


@app.post("/api/reset/check", summary="Check whether a password reset link still works", tags=["Authentication"])
def reset_check(body: ResetCheckIn, request: Request, conn=Depends(acct), _perm=Depends(allow("public"))):
    """Says whether a reset link still works, without using it up, so the page can say
    "This link has expired" before anyone types a new password. It's a POST with the CSRF
    header (like the reset itself) so the token stays out of URLs and logs. It's rate limited
    per IP, although guessing a 256-bit token is hopeless anyway. The answer is only
    {"ok": true|false}, with no account details."""
    _require_header(request)
    key = f"reset-check|{_ip(request)}"
    if _limited(key, 30, 900):
        raise HTTPException(429, "Too many tries from here. Try again later.")
    _hit(key)
    # A dead link is an ordinary answer (200, ok: false), not an error: the page expects it, and the
    # browser would otherwise log a failed request on every old link someone opens.
    try:
        accounts.peek_token(conn, body.token, "reset")
    except accounts.AccountError:
        return {"ok": False}
    return {"ok": True}


@app.post("/api/reset", summary="Set a new password with a reset link token", tags=["Authentication"])
def reset(body: ResetIn, request: Request, response: Response, conn=Depends(acct), _perm=Depends(allow("public"))):
    _require_header(request)
    accounts.check_new_password(body.password)
    with core.tx(conn):
        t = accounts.use_token(conn, body.token, "reset")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.password), t["user_id"]))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (t["user_id"],))  # log out everywhere else
        if _twofa_on(conn, t["user_id"]):
            return {"ok": True, "login": True}  # a reset link proves the email, not the second step
        _start_session(conn, t["user_id"], response, request)
    return {"ok": True}


# ---------------------------------------------------------------- invites

@app.get("/api/invite", summary="Show who invited you and to which household", tags=["Authentication"])
def invite_info(token: Annotated[str, Query(max_length=200)], conn=Depends(acct), _perm=Depends(allow("public"))):
    t = accounts.peek_token(conn, token, "invite")
    h = conn.execute("SELECT name FROM households WHERE id=?", (t["household_id"],)).fetchone()
    by = conn.execute("SELECT display_name FROM users WHERE id=?", (t["created_by"],)).fetchone()
    return {"household": h["name"], "email": t["email"] or "", "invited_by": by["display_name"] if by else ""}


class JoinIn(BaseModel):
    token: str = Field(max_length=200)
    name: CleanName = Field(max_length=60)
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


@app.post("/api/join", summary="Accept an invitation and create your login", tags=["Authentication"])
def join(body: JoinIn, request: Request, response: Response, conn=Depends(acct), _perm=Depends(allow("public"))):
    _require_header(request)
    if _limited(f"signup|{_ip(request)}", 10, 3600):
        raise HTTPException(429, "Too many tries from here. Try again later.")
    _hit(f"signup|{_ip(request)}")
    email = accounts.clean_email(body.email)
    with core.tx(conn):
        t = accounts.use_token(conn, body.token, "invite")
        # An invite emailed to this exact address proves they own it.
        verified = bool(t["email"]) and t["email"].lower() == email.lower()
        # Without outgoing email there's no way to confirm an address, and the one-time invite link
        # (handed over by the owner) is proof enough: let them straight in. Their email stays
        # unconfirmed, so it can't be used for password resets until it is.
        trust_link = not verified and not accounts.email_enabled()
        uid = _new_user(conn, name=body.name, email=email, password=body.password,
                        household_id=t["household_id"], role=_invite_role(conn, t), verified=verified,
                        require_verify=False if trust_link else None)
        if verified or trust_link:
            _start_session(conn, uid, response, request)
        else:
            _send_verify(conn, request, uid, email)
    return {"ok": True, "verify": not (verified or trust_link)}


def _invite_role(conn, t) -> str:
    """The role the invite gives: what it was made for, narrowed to what whoever made it can
    still grant. Invites from before roles existed have no stored role and join as Member."""
    stored = t["role"]
    if stored not in roles.ROLES:
        return roles.MEMBER
    by = conn.execute("SELECT role FROM users WHERE id=? AND household_id=?", (t["created_by"], t["household_id"])).fetchone() \
        if t["created_by"] else None
    return roles.narrow_invite(stored, roles.grantable(by["role"]) if by is not None else ())


# ---------------------------------------------------------------- activity log (write path)
# Every mutating household route records one plain-words row through app/activity.py (decision 0028).
# Routes that write the household budget file do it in the same `with core.tx(conn)` as the change,
# so a refused or rolled-back change leaves no row. Routes that write the accounts file (household
# settings, roles, invites) record right after that change commits: the two SQLite files can't share
# one transaction, and the whole request holds the global lock. Read-only POSTs (statement check,
# positions preview, exports, backup), personal account routes and sign-in/sign-up are not
# household budget activity and record nothing.

_CURRENCY_SIGNS = {"USD": "$", "CAD": "$", "AUD": "$", "NZD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹"}


def _money(user, cents: int) -> str:
    """An amount as plain text in the household's currency (never HTML)."""
    code = (user.get("currency") or "USD").upper()
    sym = _CURRENCY_SIGNS.get(code)
    amount = f"{abs(cents) / 100:,.2f}"
    text = f"{sym}{amount}" if sym else f"{amount} {code}"
    return f"-{text}" if cents < 0 else text


def _cat_name(conn, category_id: int | None, fallback: str = "a category") -> str:
    if category_id is None:
        return fallback
    row = conn.execute("SELECT name FROM categories WHERE id=?", (category_id,)).fetchone()
    return row["name"] if row else fallback


def _person_name(row) -> str:
    return " ".join((row["display_name"] or "").split()) or "someone"


def _log(conn, user, action: str, summary: str, *, category_id: int | None = None) -> int:
    """Record one household change inside the caller's transaction."""
    return activity.record(conn, user, action, summary, category_id=category_id)


def _log_after_acct(user, action: str, summary: str) -> None:
    """Record a change already committed to the accounts database in the household's own log."""
    conn = household_conn(user["household_id"], clock.household_today(user))
    with core.tx(conn):
        activity.record(conn, user, action, summary)


def _changed(before, after, *, ignore: tuple[str, ...] = ()) -> bool:
    """True when two stored rows differ. Used to skip logging a request that changed nothing."""
    a = {k: v for k, v in dict(before).items() if k not in ignore}
    b = {k: v for k, v in dict(after).items() if k not in ignore}
    return a != b


def _tag_ids(conn, tx_id: int) -> tuple[int, ...]:
    return tuple(sorted(r[0] for r in conn.execute(
        "SELECT tag_id FROM transaction_tags WHERE transaction_id=?", (tx_id,))))


def _entry_summary(conn, row, verb: str) -> tuple[str, int | None]:
    """Plain words for a change to one entry row: (summary, category id to attach)."""
    kind = row["kind"] if row is not None else "spend"
    if kind == "move":
        return f"{verb} a move", None
    if kind == "record":
        return f"{verb} a tracking record", None
    cid = row["category_id"] if row is not None else None
    return f"{verb} an entry in {_cat_name(conn, cid)}", cid


# ---------------------------------------------------------------- household & account settings

@app.get("/api/household", summary="Show household members, invitations and your role", tags=["Household"])
def household(user=Depends(allow("view")), conn=Depends(acct)):
    members = [dict(r) for r in conn.execute(
        "SELECT id, display_name, email, role, created_at FROM users WHERE household_id=? ORDER BY id", (user["household_id"],))]
    invites = [dict(r) for r in conn.execute(
        """SELECT rowid AS id, email, role, created_by, household_id, created_at, expires_at FROM tokens
           WHERE kind='invite' AND household_id=? AND used_at IS NULL AND expires_at > datetime('now') ORDER BY created_at""",
        (user["household_id"],))] if roles.can(user["role"], "invite") else []
    for i in invites:
        # Show the role the link will actually give, the same rule the join uses.
        i["role"] = _invite_role(conn, i)
        i["role_label"] = roles.LABEL[i["role"]]
    for m in members:
        m["role_label"] = roles.LABEL.get(m["role"], m["role"])
        m["manageable"] = m["id"] != user["id"] and roles.may_manage(user["role"], m["role"])
    return {"id": user["household_id"], "name": user["household_name"], "role": user["role"],
            "members": members, "invites": invites, "me": roles.summary(user["role"]),
            "roles": [{"role": r, "label": roles.LABEL[r], "description": roles.DESCRIBE[r]} for r in roles.ROLES]}


# ISO 4217 currencies whose minor unit is not 2 (0, 3 or 4 decimals), plus the funds/metals codes that have
# none. Banktab stores whole cents, so these would show 100x too small or large. See docs/DECISIONS/0001.
# Source: SIX list-one.xml (ISO 4217 maintenance agency), published 2026-09-17.
NOT_TWO_DECIMALS = frozenset(
    "BHD BIF CLF CLP DJF GNF IQD ISK JOD JPY KMF KRW KWD LYD OMR PYG RWF TND UGX UYI UYW VND VUV XAF XOF XPF "
    "XAG XAU XBA XBB XBC XBD XDR XPD XPT XSU XTS XUA XXX".split())


class HouseholdPatch(BaseModel):
    name: CleanName | None = Field(None, max_length=60)
    currency: str | None = Field(None, max_length=3, pattern=r"^[A-Z]{3}$")
    buffer_cents: StrictInt | None = Field(None, ge=0, lt=10**10)   # 0 turns the buffer nudge off
    # IANA zone for "today" and "this month"; "" or null = server time. Checked against the zone list below.
    timezone: str | None = Field(None, max_length=clock.MAX_ZONE_LEN)


@app.patch("/api/household", summary="Update household settings: name, currency, buffer and time zone", tags=["Household"])
def rename_household(body: HouseholdPatch, user=Depends(allow("manage")), conn=Depends(acct)):
    # Validate every field before writing any, and save them in one transaction: a 422 must leave
    # the household exactly as it was.
    updates: dict[str, object] = {}
    if body.name is not None:
        name = accounts.one_line(body.name)
        if not name:
            raise accounts.AccountError("Enter a name for the household.")
        updates["name"] = name
    if body.currency:
        if body.currency in NOT_TWO_DECIMALS:
            raise HTTPException(422, f"{body.currency} isn't supported yet: Banktab stores money in hundredths, "
                                "and this currency doesn't use two decimal places.")
        updates["currency"] = body.currency
    if "buffer_cents" in body.model_fields_set:
        updates["buffer_cents"] = body.buffer_cents or None
    if "timezone" in body.model_fields_set:
        zone = None
        if body.timezone:
            zone = clock.valid_zone(body.timezone)
            if zone is None:
                raise HTTPException(422, "That isn't a time zone this server knows. Pick one from the list.")
        updates["timezone"] = zone
    if updates:
        stored = conn.execute("SELECT name, currency, buffer_cents, timezone FROM households WHERE id=?",
                              (user["household_id"],)).fetchone()
        updates = {k: v for k, v in updates.items() if stored[k] != v}
    if updates:
        with core.tx(conn):
            for col, val in updates.items():
                conn.execute(f"UPDATE households SET {col}=? WHERE id=?", (val, user["household_id"]))
        cur = {**user, "currency": updates.get("currency", user["currency"])}
        parts = []
        if "name" in updates:
            parts.append(f"renamed the household to {updates['name']}")
        if "currency" in updates:
            parts.append(f"changed the currency to {updates['currency']}")
        if "buffer_cents" in updates:
            parts.append(f"set the buffer to {_money(cur, updates['buffer_cents'])}" if updates["buffer_cents"]
                         else "turned the buffer off")
        if "timezone" in updates:
            parts.append(f"changed the time zone to {updates['timezone']}" if updates["timezone"]
                         else "set the time zone to the server's")
        _log_after_acct(user, "household.rename", "; ".join(parts))
    return {"ok": True}


@app.get("/api/activity", summary="List household changes newest first, one page at a time", tags=["Activity log"])
def activity_log(before: QueryId = None,
                 limit: Annotated[int, Query(ge=1, le=activity.MAX_LIMIT)] = activity.DEFAULT_LIMIT,
                 category_id: QueryId = None,
                 action: Annotated[str | None, Query(max_length=activity.MAX_ACTION)] = None,
                 user=Depends(allow("log")), conn=Depends(db)):
    """Who changed what in this household, newest first, one page at a time (Owners and Partners).

    `before` is the `next_before` cursor from the previous page; `limit` is 1 to 200; `category_id`
    and `action` narrow to one category or one kind of change. Out-of-range values are a plain 422.
    `total_kept` is the household's whole kept log, whatever the filters or cursor."""
    if action is not None and action not in activity.ACTIONS:
        raise HTTPException(422, "Unknown action. Pick one of the actions the activity log records.")
    return activity.page(conn, before=before, limit=limit, category_id=category_id, action=action)


@app.get("/api/timezones", summary="List the time zones Settings offers and the current one", tags=["Household"])
def timezones(user=Depends(allow("view"))):
    """The IANA zones Settings offers (from this server's zone database), plus the server's own."""
    return {"zones": clock.zone_list(), "server": clock.server_zone_label(), "current": user["timezone"]}


class FundPatch(BaseModel):
    fund_cents: StrictInt | None = Field(..., ge=0, lt=10**10)   # null clears it


@app.patch("/api/household/fund", summary="Set or clear the emergency fund balance kept outside the budget", tags=["Household"])
def set_fund(body: FundPatch, user=Depends(allow("manage")), conn=Depends(acct)):
    """The emergency fund balance kept outside the budget (e.g. a savings account). Any member
    can update it; it only feeds the Emergency fund page and never touches the budget.
    fund_set_at (UTC) is when it was typed in: transfers logged after it adjust the estimate."""
    stored = conn.execute("SELECT fund_cents, fund_as_of FROM households WHERE id=?",
                          (user["household_id"],)).fetchone()
    if stored["fund_cents"] == body.fund_cents:
        # Same number typed again: nothing changed, so the saved date and the log stay as they are.
        return {"fund_cents": body.fund_cents, "fund_as_of": stored["fund_as_of"]}
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    as_of, set_at = (None, None) if body.fund_cents is None else (clock.household_today(user).isoformat(), now)
    conn.execute("UPDATE households SET fund_cents=?, fund_as_of=?, fund_set_at=? WHERE id=?",
                 (body.fund_cents, as_of, set_at, user["household_id"]))
    summary = ("cleared the emergency fund balance" if body.fund_cents is None
               else f"set the emergency fund to {_money(user, body.fund_cents)}")
    _log_after_acct(user, "fund.set", summary)
    return {"fund_cents": body.fund_cents, "fund_as_of": as_of}


class FundCategory(BaseModel):
    category_id: StrictInt | None = Field(..., ge=0, lt=2**31)   # 0 = no staging bucket; null = the one named "Emergency fund"


@app.patch("/api/household/fund-category", summary="Choose the category that holds money for the emergency fund", tags=["Household"])
def set_fund_category(body: FundCategory, user=Depends(allow("manage")), conn=Depends(acct),
                      scope=Depends(visible_scope)):
    """Which budget category holds money waiting to go to the emergency fund (the "staging bucket").
    Only changes labels: the budget maths never depends on it. Any member can change it."""
    visible = _scope_of(scope)
    if body.category_id:
        c = household_conn(user["household_id"], clock.household_today(user)).execute(
            "SELECT archived FROM categories WHERE id=?", (body.category_id,)).fetchone()
        if c is None:
            raise HTTPException(404, "No such category")
        _must_use(visible, body.category_id)
        if c["archived"]:
            raise core.BudgetError("That category is retired. Pick one you still use.")
    stored = conn.execute("SELECT fund_category_id FROM households WHERE id=?", (user["household_id"],)).fetchone()
    if stored["fund_category_id"] == body.category_id:
        return {"ok": True}
    conn.execute("UPDATE households SET fund_category_id=? WHERE id=?", (body.category_id, user["household_id"]))
    if body.category_id:
        name = _cat_name(household_conn(user["household_id"], clock.household_today(user)), body.category_id)
        summary = f"chose {name} as the category that holds money for the emergency fund"
    else:
        summary = "stopped using a category for the emergency fund"
    _log_after_acct(user, "fund.set", summary)
    return {"ok": True}


def _fund_category(conn, stored, visible=None):
    """The staging bucket's category id, or None. Not set yet: a category called "Emergency fund".
    A scoped person gets None when the bucket is outside their categories."""
    if stored == 0:
        return None
    if stored is not None:
        row = conn.execute("SELECT id FROM categories WHERE id=? AND archived=0", (stored,)).fetchone()
    else:
        row = conn.execute("SELECT id FROM categories WHERE lower(name)='emergency fund' AND archived=0").fetchone()
    if row is None or (visible is not None and row["id"] not in visible):
        return None
    return row["id"]


@app.get("/api/fund", summary="Emergency fund estimate from the entered balance and later transfers", tags=["Household"])
def fund(user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """The emergency fund estimate: the balance last typed in, plus spends sent to the fund and
    minus adds that came from it, counting only entries logged after that balance was typed in
    (anything earlier is already in it). With no balance entered there's nothing to add to, so
    only the count of logged transfers comes back. Interest isn't known here.
    A scoped person sees only transfers in their categories; the estimate adds those only."""
    visible = _scope_of(scope)
    cond, cparams = scope_rules.condition("category_id", visible)
    entered, set_at = user["fund_cents"], user["fund_set_at"]
    n = conn.execute(f"SELECT count(*) FROM transactions WHERE fund=1 AND kind IN ('spend','add') AND {cond}",
                     cparams).fetchone()[0]
    if entered is None:
        return {"entered": None, "as_of": None, "estimate": None, "transfers": [], "logged": n}
    rows = conn.execute(
        f"""SELECT t.id, t.ym, t.date, t.description, t.kind, t.amount_cents, c.name AS category
           FROM transactions t JOIN categories c ON c.id = t.category_id
           WHERE t.fund=1 AND t.kind IN ('spend','add') AND t.created_at > ? AND {cond}
           ORDER BY COALESCE(t.date, t.ym || '-01'), t.id""", (set_at or "", *cparams)).fetchall()
    # spend amounts are positive (money went into the fund); add amounts are stored negative
    # (money came out of the fund into the budget), so the signed sum is the change in the fund.
    transfers = [{**dict(r), "change": r["amount_cents"]} for r in rows]
    return {"entered": entered, "as_of": user["fund_as_of"], "estimate": entered + sum(t["change"] for t in transfers),
            "transfers": transfers, "logged": n}


# ---------------------------------------------------------------- vaults + net worth

class VaultIn(BaseModel):
    name: str = Field(max_length=40)
    kind: Literal[V.KINDS]
    owner_id: StrictInt | None = Field(None, ge=1, lt=2**31)   # null = joint
    valued: Literal["typed", "holdings"] = "typed"
    where_note: str = Field("", max_length=60)
    category_id: StrictInt | None = Field(None, ge=1, lt=2**31)


def _vault_check(conn, aconn, user, body: VaultIn, vid: int | None = None, visible=None) -> str:
    name = " ".join(body.name.split())
    if not name:
        raise core.BudgetError("Give the vault a name")
    if body.valued == "holdings" and body.kind in ("debt", "property"):
        raise core.BudgetError("Debts and property are valued by a balance you type, not by holdings.")
    if body.owner_id is not None and not aconn.execute(
            "SELECT 1 FROM users WHERE id=? AND household_id=?", (body.owner_id, user["household_id"])).fetchone():
        raise core.BudgetError("That person isn't in this household.")
    if body.category_id is not None:
        c = conn.execute("SELECT archived FROM categories WHERE id=?", (body.category_id,)).fetchone()
        if c is None:
            raise core.BudgetError("That category doesn't exist any more. Reload and try again.")
        _must_use(visible, body.category_id)
    if vid is not None:
        _vault_row(conn, vid, visible)
    return name


@app.post("/api/vaults", summary="Add a vault", tags=["Vaults"])
def add_vault(body: VaultIn, user=Depends(allow("manage")), conn=Depends(db), aconn=Depends(acct),
              scope=Depends(visible_scope)):
    name = _vault_check(conn, aconn, user, body, visible=_scope_of(scope))
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM vaults").fetchone()[0] >= V.MAX_VAULTS:
            raise core.BudgetError(f"That's the most vaults there can be ({V.MAX_VAULTS}). Delete one first.")
        sort = conn.execute("SELECT COALESCE(max(sort), 0) + 1 FROM vaults").fetchone()[0]
        vid = conn.execute("""INSERT INTO vaults(name, kind, owner_id, valued, where_note, category_id, sort)
                              VALUES (?,?,?,?,?,?,?)""",
                           (name, body.kind, body.owner_id, body.valued, " ".join(body.where_note.split()), body.category_id, sort)).lastrowid
        _log(conn, user, "vault.add", f"added vault {name}", category_id=body.category_id)
    return {"id": vid}


@app.put("/api/vaults/{vid}", summary="Edit a vault", tags=["Vaults"])
def edit_vault(vid: PathId, body: VaultIn, user=Depends(allow("manage")), conn=Depends(db), aconn=Depends(acct),
               scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    name = _vault_check(conn, aconn, user, body, vid, visible)
    with core.tx(conn):
        old = _vault_row(conn, vid, visible)
        if old["valued"] != body.valued:   # switching how it's valued starts that side fresh
            if body.valued == "typed":
                conn.execute("DELETE FROM vault_holdings WHERE vault_id=?", (vid,))
                conn.execute("DELETE FROM vault_balances WHERE vault_id=? AND typed=0", (vid,))
            else:
                conn.execute("DELETE FROM vault_balances WHERE vault_id=? AND typed=1", (vid,))
        conn.execute("UPDATE vaults SET name=?, kind=?, owner_id=?, valued=?, where_note=?, category_id=? WHERE id=?",
                     (name, body.kind, body.owner_id, body.valued, " ".join(body.where_note.split()), body.category_id, vid))
        new = _vault_row(conn, vid)
        if _changed(old, new, ignore=("created_at",)):
            summary = f"renamed vault {old['name']} to {name}" if old["name"] != name else f"edited vault {name}"
            _log(conn, user, "vault.edit", summary, category_id=body.category_id)
    return {"ok": True}


@app.delete("/api/vaults/{vid}", summary="Delete a vault, its balance history and holdings", tags=["Vaults"])
def delete_vault(vid: PathId, user=Depends(allow("delete")), conn=Depends(db), aconn=Depends(acct),
        body: Annotated[StepUp | None, Body()] = None, scope=Depends(visible_scope)):
    """The vault, its balance history and holdings go. The budget is untouched."""
    visible = _scope_of(scope)
    _step_up_if_needed(aconn, user, "delete", body)
    with core.tx(conn):
        v = conn.execute("SELECT name, category_id FROM vaults WHERE id=?", (vid,)).fetchone()
        if v is None or not _visible_vault(dict(v), visible) or not conn.execute("DELETE FROM vaults WHERE id=?", (vid,)).rowcount:
            raise HTTPException(404, "That vault was already deleted.")
        _log(conn, user, "vault.delete", f"deleted vault {v['name']}")
    return {"ok": True}


class VaultBalanceIn(BaseModel):
    cents: StrictInt = Field(..., ge=0, lt=10**11)   # debts: the amount owed, as a positive number


@app.post("/api/vaults/{vid}/balance", summary="Set the balance of a vault valued by a typed balance", tags=["Vaults"])
def set_vault_balance(vid: PathId, body: VaultBalanceIn, user=Depends(allow("manage")), conn=Depends(db),
                      scope=Depends(visible_scope)):
    v = _vault_row(conn, vid, _scope_of(scope))
    if v["valued"] != "typed":
        raise core.BudgetError("This vault is valued by its holdings. Import a positions file to update it.")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with core.tx(conn):
        conn.execute("""INSERT INTO vault_balances(vault_id, day, cents, typed, set_at) VALUES (?,?,?,1,?)
                        ON CONFLICT(vault_id, day) DO UPDATE SET cents=excluded.cents, typed=1, set_at=excluded.set_at""",
                     (vid, clock.household_today(user).isoformat(), body.cents, now))
        _log(conn, user, "vault.balance", f"set the balance of {v['name']} to {_money(user, body.cents)}",
             category_id=v["category_id"])
    return {"ok": True}


class PositionsIn(BaseModel):
    csv: str = Field(..., max_length=V.MAX_CSV_BYTES)
    account: str | None = Field(None, max_length=80)   # which account, when the file holds several


def _positions(body: PositionsIn) -> dict:
    try:
        p = V.parse_positions(body.csv)
    except ValueError as e:
        raise core.BudgetError(str(e)) from None
    keys = [a["key"] for a in p["accounts"]]
    if len(keys) > 1 and body.account is None:
        p["needs_account"] = True
    elif body.account is not None:
        if body.account not in keys:
            raise core.BudgetError("That account isn't in this file.")
        p["rows"] = [r for r in p["rows"] if r["account"] == body.account]
    return p


@app.post("/api/vaults/{vid}/positions/preview", summary="Preview a positions export without saving it", tags=["Vaults"])
def preview_positions(vid: PathId, body: PositionsIn, user=Depends(allow("manage")), conn=Depends(db),
                      scope=Depends(visible_scope)):
    """Read a positions export without saving anything."""
    v = _vault_row(conn, vid, _scope_of(scope))
    if v["valued"] != "holdings":
        raise core.BudgetError("This vault is valued by a balance you type. Switch it to holdings in Edit first.")
    p = _positions(body)
    p["total_cents"] = sum(r["value_cents"] for r in p["rows"])
    return p


@app.post("/api/vaults/{vid}/positions", summary="Replace a vault's holdings with a positions export", tags=["Vaults"])
def import_positions(vid: PathId, body: PositionsIn, user=Depends(allow("manage")), conn=Depends(db),
                     scope=Depends(visible_scope)):
    """Replace the vault's holdings with the file's positions. Only symbols, names, share counts
    and values are kept; the file itself isn't stored."""
    v = _vault_row(conn, vid, _scope_of(scope))
    if v["valued"] != "holdings":
        raise core.BudgetError("This vault is valued by a balance you type. Switch it to holdings in Edit first.")
    p = _positions(body)
    if p.get("needs_account"):
        raise core.BudgetError("This file has more than one account. Pick the one that belongs in this vault.")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with core.tx(conn):
        conn.execute("DELETE FROM vault_holdings WHERE vault_id=?", (vid,))
        conn.executemany("""INSERT INTO vault_holdings(vault_id, symbol, label, name, shares_micro, value_cents, cash, imported_at)
                            VALUES (?,?,?,?,?,?,?,?)""",
                         [(vid, r["symbol"], r["label"], r["name"],
                           None if r["shares"] is None else round(r["shares"] * 1e6), r["value_cents"], int(r["cash"]), now)
                          for r in p["rows"]])
        V.snapshot(conn, vid, sum(r["value_cents"] for r in p["rows"]), clock.household_today(user).isoformat())
        n = len(p["rows"])
        _log(conn, user, "vault.positions", f"imported {n} holding{'' if n == 1 else 's'} into {v['name']}",
             category_id=v["category_id"])
    _refresh_prices_soon(user["household_id"], conn)
    return {"ok": True, "count": len(p["rows"]), "total_cents": sum(r["value_cents"] for r in p["rows"])}


_price_jobs: set[int] = set()


def _refresh_prices_soon(hid: int, conn) -> bool:
    """Fetch stale prices in the background (requests run one at a time; a slow price service must
    never hold the app up). Returns True when a refresh started. Uses its own connection."""
    symbols = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM vault_holdings WHERE symbol IS NOT NULL")]
    cutoff = time.time() - V.PRICE_TTL
    fresh = {r[0] for r in conn.execute("SELECT symbol FROM prices WHERE checked_at > ?", (cutoff,))}
    if not [s for s in symbols if s not in fresh] or hid in _price_jobs or os.environ.get("BANKTAB_NO_PRICES"):
        return False
    _price_jobs.add(hid)

    def job():
        try:
            c = core.connect(accounts.household_path(DATA_DIR, hid))
            try:
                V.refresh_prices(c, symbols)
            finally:
                c.close()
        finally:
            _price_jobs.discard(hid)
    threading.Thread(target=job, daemon=True, name=f"prices-{hid}").start()
    return True


def _members(aconn, hid: int) -> dict[int, str]:
    return {r["id"]: r["display_name"] or r["username"] for r in aconn.execute(
        "SELECT id, display_name, username FROM users WHERE household_id=? ORDER BY id", (hid,))}


def _all_vaults(conn, user, visible=None) -> tuple[list[dict], dict | None]:
    prices = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM prices")}
    vs = []
    for v in conn.execute("SELECT * FROM vaults ORDER BY sort, id"):
        d = dict(v)
        if not _visible_vault(d, visible):
            continue
        vs.append(V.value_vault(conn, d, prices))
    for v in vs:   # remember today's value of each holdings vault for the history chart
        if v["valued"] == "holdings" and v["value_cents"] is not None:
            V.snapshot(conn, v["id"], v["value_cents"] - v["contrib_cents"], clock.household_today(user).isoformat())
    f = fund(user, conn, scope=visible)
    ef = None if f["estimate"] is None else {
        "id": "fund", "name": "Emergency fund", "kind": "cash", "owner_id": None, "valued": "typed", "where_note": "",
        "category_id": None, "value_cents": f["estimate"], "day_cents": 0, "as_of": f["as_of"], "contrib_cents": 0, "builtin": True}
    return vs, ef


@app.get("/api/networth", summary="Show vault values, totals by kind and owner, and history", tags=["Vaults"])
def networth(owner: Annotated[str, Query(max_length=20)] = "all", user=Depends(allow("view")), conn=Depends(db), aconn=Depends(acct),
             scope=Depends(visible_scope)):
    """Every vault's value, totals by kind and by person, and history. The Bank isn't included:
    budget money already has a job; it counts here once it lands in a vault."""
    visible = _scope_of(scope)
    refreshing = _refresh_prices_soon(user["household_id"], conn)
    vs, ef = _all_vaults(conn, user, visible)
    rows = ([ef] if ef else []) + vs
    counted = [v for v in rows if v["value_cents"] is not None]
    by_kind: dict[str, int] = {}
    by_owner: dict[str, int] = {}
    for v in counted:
        by_kind[v["kind"]] = by_kind.get(v["kind"], 0) + v["value_cents"]
        k = str(v["owner_id"]) if v["owner_id"] else "joint"
        by_owner[k] = by_owner.get(k, 0) + v["value_cents"]
    signs = {v["id"]: (-1 if v["kind"] == "debt" else 1) for v in vs}
    # The chart follows the person picked: "all", "joint" or a member id.
    mine = lambda v: owner == "all" or (owner == "joint" and not v["owner_id"]) or str(v["owner_id"]) == owner   # noqa: E731
    hist = V.history(conn, [v["id"] for v in vs if v["value_cents"] is not None and mine(v)], signs,
                     extra_now=ef["value_cents"] if ef and mine(ef) else 0, today=clock.household_today(user))
    times = [v.get("price_time") for v in vs if v.get("price_time")]
    return {"vaults": rows, "total_cents": sum(v["value_cents"] for v in counted),
            "day_cents": sum(v["day_cents"] for v in counted), "by_kind": by_kind, "by_owner": by_owner,
            "members": [{"id": k, "name": n} for k, n in _members(aconn, user["household_id"]).items()],
            "history": hist, "price_time": max(times) if times else None, "refreshing": refreshing}


@app.get("/api/vaults/{vid}", summary="Show one vault with its value, history and holdings", tags=["Vaults"])
def vault_detail(vid: PathId, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    v = _vault_row(conn, vid, _scope_of(scope))
    refreshing = _refresh_prices_soon(user["household_id"], conn)
    prices = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM prices")}
    out = V.value_vault(conn, v, prices)
    sign = -1 if v["kind"] == "debt" else 1
    out["history"] = [{"day": r["day"], "cents": sign * r["cents"], "typed": bool(r["typed"])} for r in conn.execute(
        "SELECT day, cents, typed FROM vault_balances WHERE vault_id=? ORDER BY day", (vid,))]
    out["refreshing"] = refreshing
    if v["category_id"]:
        c = conn.execute("SELECT name FROM categories WHERE id=?", (v["category_id"],)).fetchone()
        out["category_name"] = c["name"] if c else None
    return out


@app.post("/api/household/backup", summary="Download a consistent copy of the household database", tags=["Household"])
def household_backup(body: StepUp, user=Depends(allow("export")), conn=Depends(acct)):
    """The whole budget as one SQLite file (a consistent copy, safe while in use).

    A POST, not a GET: the password goes in the body (never a URL or a log), and a link can't be
    planted in a page to trigger it."""
    _step_up(conn, user, body.password, body.code)
    import tempfile
    from starlette.background import BackgroundTask
    src = household_conn(user["household_id"], clock.household_today(user))
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    dst = __import__("sqlite3").connect(tmp)
    with dst:
        src.backup(dst)
    dst.close()
    safe = "-".join("".join(ch if ch.isalnum() else " " for ch in user["household_name"]).split()) or "budget"
    return FileResponse(tmp, media_type="application/vnd.sqlite3",
                        filename=f"{safe}-{clock.household_today(user).isoformat()}.db",
                        background=BackgroundTask(lambda: os.path.exists(tmp) and os.unlink(tmp)))


class InviteIn(StepUp):
    email: str = Field("", max_length=254)
    role: Literal["owner", "partner", "member", "viewer"] = "member"


def _check_grant(user: dict, role: str) -> None:
    if role == roles.OWNER:
        raise HTTPException(403, "Only the Owner can make someone the Owner, with Hand over ownership.")
    if role not in roles.grantable(user["role"]):
        can = " or ".join(roles.LABEL[r] for r in roles.grantable(user["role"])) or "no role"
        raise HTTPException(403, f"Your role ({roles.LABEL[user['role']]}) can give people only {can}.")


@app.post("/api/household/invites", summary="Invite someone to this household with a role", tags=["Household"])
def create_invite(body: InviteIn, request: Request, user=Depends(allow("invite")), conn=Depends(acct)):
    # An invite adds a new login to this budget. Without the password here, a stolen cookie could invite
    # itself, join with a password it chose, get made owner, and then pass every other step-up.
    _check_grant(user, body.role)
    _step_up(conn, user, body.password, body.code)
    if _limited(f"invite|{user['id']}", 20, 86400):
        raise HTTPException(429, "That's a lot of invites for one day. Try again tomorrow.")
    _hit(f"invite|{user['id']}")
    email = accounts.clean_email(body.email) if body.email.strip() else None
    token = accounts.make_token(conn, "invite", household_id=user["household_id"], email=email, created_by=user["id"])
    conn.execute("UPDATE tokens SET role=? WHERE token_hash=?", (body.role, sha(token)))
    link = _link(request, "join", token)
    if email and accounts.email_enabled():
        accounts.send_email(email, f"{user['display_name']} invited you to {user['household_name']}",
                            f"{user['display_name']} invited you to share their budget, \"{user['household_name']}\".\n\n"
                            f"Create your login here:\n\n{link}\n\nThe link works for 7 days.")
    _log_after_acct(user, "household.invite", f"created an invite for a {roles.LABEL[body.role]}")
    return {"link": link, "emailed": bool(email and accounts.email_enabled())}


@app.delete("/api/household/invites/{rowid}", summary="Cancel an unused invitation", tags=["Household"])
def cancel_invite(rowid: PathId, user=Depends(allow("invite")), conn=Depends(acct)):
    n = conn.execute("DELETE FROM tokens WHERE rowid=? AND kind='invite' AND household_id=?", (rowid, user["household_id"])).rowcount
    if n:
        _log_after_acct(user, "household.invite_cancel", "cancelled an invite")
    return {"ok": True}


class MemberPatch(StepUp):
    role: Literal["owner", "partner", "member", "viewer"]


def _target(conn, user: dict, uid: int):
    """Someone else in this household whom this person may manage, or a 403/404 saying why."""
    m = conn.execute("SELECT id, role, display_name FROM users WHERE id=? AND household_id=?", (uid, user["household_id"])).fetchone()
    if m is None:
        raise HTTPException(404, "That person isn't in this household.")
    if m["id"] == user["id"]:
        raise HTTPException(403, "You can't change your own role. Ask the household Owner.")
    if m["role"] == roles.OWNER:
        raise HTTPException(403, "Nobody can change or remove the Owner. The Owner can hand over ownership first.")
    if not roles.may_manage(user["role"], m["role"]):
        raise HTTPException(403, f"Your role ({roles.LABEL[user['role']]}) can't change a {roles.LABEL[m['role']]}. Ask the household Owner.")
    return m


@app.patch("/api/household/members/{uid}", summary="Change a member's role", tags=["Household"])
def set_role(uid: PathId, body: MemberPatch, user=Depends(allow("invite")), conn=Depends(acct)):
    _check_grant(user, body.role)
    _target(conn, user, uid)
    # Making someone a Partner hands them nearly everything, so it asks for the password.
    # Lowering a role only takes power away, so it doesn't.
    if body.role == roles.PARTNER:
        _step_up(conn, user, body.password, body.code)
    with core.tx(conn):
        m = _target(conn, user, uid)   # again: the step-up let other requests run while it hashed
        conn.execute("UPDATE users SET role=? WHERE id=?", (body.role, uid))
        if body.role in (roles.OWNER, roles.PARTNER):
            # Owners and Partners always see every category; a later demotion starts from "all".
            conn.execute("UPDATE users SET scoped=0 WHERE id=? AND household_id=?", (uid, user["household_id"]))
            conn.execute("DELETE FROM member_scope WHERE household_id=? AND user_id=?", (user["household_id"], uid))
        if not roles.can(body.role, "export"):
            # Members and Viewers can't hold AI keys; a demotion takes theirs away.
            conn.execute("DELETE FROM ai_keys WHERE user_id=?", (uid,))
    if m["role"] != body.role:
        _log_after_acct(user, "household.role",
                        f"changed {_person_name(m)} from {roles.LABEL[m['role']]} to {roles.LABEL[body.role]}")
    return {"ok": True, "role": body.role, "was": m["role"]}


@app.delete("/api/household/members/{uid}", summary="Remove a member's login; their past entries stay", tags=["Household"])
def remove_member(uid: PathId, user=Depends(allow("invite")), conn=Depends(acct)):
    """Removes the login. Their past entries stay, still labeled with their name."""
    with core.tx(conn):
        if uid == user["id"]:
            raise accounts.AccountError("You can't remove yourself. Hand over ownership first, or delete the household.")
        m = _target(conn, user, uid)
        conn.execute("DELETE FROM users WHERE id=? AND household_id=?", (uid, user["household_id"]))
    _log_after_acct(user, "household.remove", f"removed {_person_name(m)} from the household")
    return {"ok": True}


SCOPE_MAX = 500   # categories one person can be limited to; also keeps the insert well under SQLite's limits


class ScopeIn(BaseModel):
    all: StrictBool
    # A hard bound for the body (the input-hardening test requires one); the API allows 500
    # distinct categories and refuses more with a plain 400.
    category_ids: list[StrictId] = Field(default_factory=list, max_length=SCOPE_MAX * 20)


def _scope_member(conn, user: dict, uid: int, *, write: bool = False):
    m = conn.execute("SELECT id, role, display_name FROM users WHERE id=? AND household_id=?",
                     (uid, user["household_id"])).fetchone()
    if m is None:
        raise HTTPException(404, "That person isn't in this household.")
    if write:
        if m["role"] in (roles.OWNER, roles.PARTNER):
            raise HTTPException(400, "Owner and Partner always see every category.")
        if not roles.may_set_scope(user["role"], m["role"]):
            raise HTTPException(403, f"Your role ({roles.LABEL[user['role']]}) can't change a {roles.LABEL[m['role']]}. Ask the household Owner.")
    return m


@app.get("/api/household/members/{uid}/scope", summary="Show which categories a member can see", tags=["Household"])
def member_scope_get(uid: PathId, user=Depends(allow("view")), conn=Depends(acct), scope=Depends(visible_scope)):
    """The categories one member of this household can see. Everyone in the household may ask,
    but the answer only names categories the caller can see too: a limited caller never learns
    an id outside their own scope. Owner and Partner rows are always all."""
    _scope_member(conn, user, uid)
    all_cats, ids = roles.stored_scope(conn, user["household_id"], uid)
    if all_cats:
        return {"all": True, "category_ids": []}
    # A category deleted or archived drops out of the scope. The stored rows are cleaned up in
    # a later change; filtering here keeps an older row from surfacing it again.
    hconn = household_conn(user["household_id"], clock.household_today(user))
    live = {r["id"] for r in hconn.execute("SELECT id FROM categories WHERE archived=0")}
    shown = ids & live
    caller_ids = roles.visible_categories(conn, user["household_id"], user)
    if caller_ids is not None:
        shown &= caller_ids
    return {"all": False, "category_ids": sorted(shown)}


@app.put("/api/household/members/{uid}/scope", summary="Limit a member to chosen categories, or give them all", tags=["Household"])
def member_scope_set(uid: PathId, body: ScopeIn, user=Depends(allow("invite")), conn=Depends(acct),
                     scope=Depends(visible_scope)):
    """Limit a Member or Viewer to chosen categories, or give them all of them again."""
    visible = _scope_of(scope)
    m = _scope_member(conn, user, uid, write=True)
    if body.all and body.category_ids:
        raise HTTPException(400, "Choose all categories or a list, not both.")
    wanted = sorted(set(body.category_ids))
    if len(wanted) > SCOPE_MAX:
        raise HTTPException(400, f"Choose at most {SCOPE_MAX} categories.")
    hid = user["household_id"]
    hconn = household_conn(hid, clock.household_today(user))
    live = {r["id"] for r in hconn.execute("SELECT id FROM categories WHERE archived=0")}
    if not body.all and any(cid not in live for cid in wanted):
        raise HTTPException(400, "One of those categories isn't in this household.")
    for cid in wanted:
        _must_use(visible, cid)
    before_all, before_ids = roles.stored_scope(conn, hid, uid)
    with core.tx(conn):
        if body.all:
            conn.execute("UPDATE users SET scoped=0 WHERE id=? AND household_id=?", (uid, hid))
        else:
            conn.execute("UPDATE users SET scoped=1 WHERE id=? AND household_id=?", (uid, hid))
        conn.execute("DELETE FROM member_scope WHERE household_id=? AND user_id=?", (hid, uid))
        if not body.all and wanted:
            conn.executemany("INSERT INTO member_scope(household_id, user_id, category_id) VALUES (?,?,?)",
                             [(hid, uid, cid) for cid in wanted])
    after_all, after_ids = roles.stored_scope(conn, hid, uid)
    # Stored rows may still name a category archived or deleted since, so compare what the
    # person can actually see now: repeating the scope GET showed must log nothing.
    if (before_all, before_ids & live) != (after_all, after_ids):
        name = _person_name(m)
        if after_all:
            summary = f"gave {name} all categories"
        elif not after_ids:
            summary = f"limited {name} to no categories"
        else:
            n = len(after_ids)
            summary = f"limited {name} to {n} categor{'y' if n == 1 else 'ies'}"
        _log_after_acct(user, "household.scope", summary)
    return {"all": after_all, "category_ids": sorted(after_ids)}


class TransferIn(StepUp):
    user_id: StrictInt = Field(ge=1, lt=2**31)


@app.post("/api/household/transfer", summary="Make another member the Owner; the old Owner becomes a Partner", tags=["Household"])
def transfer_owner(body: TransferIn, user=Depends(allow("owner")), conn=Depends(acct)):
    """Hand the household to someone else in it. Both changes happen together or not at all, so
    there is always exactly one Owner (the unique index ux_one_owner backs this up). The old Owner
    becomes a Partner."""
    _step_up(conn, user, body.password, body.code)
    with core.tx(conn):
        m = conn.execute("SELECT id, display_name FROM users WHERE id=? AND household_id=?", (body.user_id, user["household_id"])).fetchone()
        if m is None:
            raise HTTPException(404, "That person isn't in this household.")
        if m["id"] == user["id"]:
            raise accounts.AccountError("You're already the Owner.")
        if conn.execute("UPDATE users SET role='partner' WHERE id=? AND role='owner'", (user["id"],)).rowcount != 1:
            raise HTTPException(409, "Ownership changed just now. Refresh and try again.")
        conn.execute("UPDATE users SET role='owner' WHERE id=?", (body.user_id,))
        # Owners and Partners always see every category; a later demotion starts from "all".
        for uid in (user["id"], body.user_id):
            conn.execute("UPDATE users SET scoped=0 WHERE id=? AND household_id=?", (uid, user["household_id"]))
            conn.execute("DELETE FROM member_scope WHERE household_id=? AND user_id=?", (user["household_id"], uid))
    _log_after_acct(user, "household.transfer", f"handed ownership of the household to {_person_name(m)}")
    return {"ok": True}


class PasswordConfirm(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/household/delete", summary="Permanently delete the household's budget and every login in it", tags=["Household"])
def delete_household(body: PasswordConfirm, request: Request, response: Response, user=Depends(allow("owner")), conn=Depends(acct)):
    """Permanently deletes the household's budget file and every login in it."""
    if not _pw_ok(user, body.password, conn):
        raise accounts.AccountError("That password isn't right.")
    hid = user["household_id"]
    with core.tx(conn):
        conn.execute("DELETE FROM tokens WHERE household_id=? OR user_id IN (SELECT id FROM users WHERE household_id=?)", (hid, hid))
        conn.execute("DELETE FROM users WHERE household_id=?", (hid,))
        conn.execute("DELETE FROM households WHERE id=?", (hid,))
    # The log lives in the household's own file, so this last row goes with the file. Recording it
    # first keeps the "every household change is recorded" rule true right up to the delete.
    hconn = household_conn(hid, clock.household_today(user))
    with core.tx(hconn):
        activity.record(hconn, user, "household.delete", "deleted the household")
    close_household(hid)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(accounts.household_path(DATA_DIR, hid)) + suffix)
        if p.exists():
            p.unlink()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


class AccountPatch(BaseModel):
    display_name: CleanName | None = Field(None, max_length=60)
    email: str | None = Field(None, max_length=254)
    theme: Literal["bank", "paper", "system"] | None = None
    accent: Literal["teal", "blue", "violet", "rose", "amber", "green", "graphite", "gold"] | None = None
    style: Literal["sleek", "stone"] | None = None
    # Only needed when the email changes (see _step_up).
    password: str | None = Field(None, max_length=200)
    code: str | None = Field(None, max_length=40)


@app.patch("/api/account", summary="Update your display name, email, theme, accent and text style", tags=["Account"])
def edit_account(body: AccountPatch, request: Request, user=Depends(allow("self")), conn=Depends(acct)):
    out = {"ok": True}
    email_changing = body.email is not None and body.email.strip() != (user["email"] or "")
    if email_changing:
        # Before anything is saved, so a refused change leaves the account untouched.
        _step_up(conn, user, body.password, body.code)
    # Check every field before writing any, and save them in one transaction: a 400 or 422 must
    # leave the account exactly as it was (the connection is otherwise autocommit).
    display_name = None
    if body.display_name is not None:
        display_name = accounts.one_line(body.display_name)
        if not display_name:
            raise accounts.AccountError("Enter your name.")
    email = None
    if email_changing:
        email = accounts.clean_email(body.email)
        if conn.execute("SELECT 1 FROM users WHERE (email=? OR username=?) AND id != ?", (email, email, user["id"])).fetchone():
            raise accounts.AccountError("Another account already uses that email.")
        if _limited(f"resend|{user['id']}", 3, 3600):
            raise HTTPException(429, "Too many emails sent. Try again in an hour.")
        _hit(f"resend|{user['id']}")
    with core.tx(conn):
        if body.theme:
            conn.execute("UPDATE users SET theme=? WHERE id=?", (body.theme, user["id"]))
        if body.accent:
            conn.execute("UPDATE users SET accent=? WHERE id=?", (body.accent, user["id"]))
        if body.style:
            conn.execute("UPDATE users SET style=? WHERE id=?", (body.style, user["id"]))
        if display_name:
            conn.execute("UPDATE users SET display_name=? WHERE id=?", (display_name, user["id"]))
        if email_changing:
            if user["email"]:
                # Tell the old address, so a real owner hears about a takeover attempt. No link or token inside.
                accounts.send_email(user["email"], "Banktab: a new email address was requested",
                                    f"Someone asked to change the email on your Banktab account to {email}.\n\n"
                                    "The address only changes if the link sent to the new one is clicked. If this wasn't you, "
                                    "change your password now and use 'Sign out other devices'.")
            _send_verify(conn, request, user["id"], email)  # the address changes once they click the link
    if display_name:
        hconn = household_conn(user["household_id"], clock.household_today(user))
        accounts.sync_member(hconn, {**user, "display_name": display_name})
    if email_changing:
        out["verify_sent"] = True
    return out


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


@app.post("/api/account/password", summary="Change your password", tags=["Account"])
def change_password(body: PasswordChange, request: Request, user=Depends(allow("self")), conn=Depends(acct)):
    if not _pw_ok(user, body.current, conn):
        raise accounts.AccountError("Your current password isn't right.")
    accounts.check_new_password(body.new)
    token = request.cookies.get(COOKIE, "")
    with core.tx(conn):
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new), user["id"]))
        # Sign out other devices, keep this one.
        conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash != ?", (user["id"], sha(token)))
    return {"ok": True}


@app.post("/api/account/logout-others", summary="Sign out your other sessions", tags=["Account"])
def logout_others(request: Request, user=Depends(allow("self")), conn=Depends(acct)):
    n = conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash != ?",
                     (user["id"], sha(request.cookies.get(COOKIE, "")))).rowcount
    return {"signed_out": n}


# ---------------------------------------------------------------- two-step login settings

class PasswordOnly(BaseModel):
    password: str = Field(max_length=200)


class CodeOnly(BaseModel):
    code: str = Field(max_length=40)


class PasswordAndCode(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=40)


_PW_OK, _PW_WRONG, _PW_STALE = "ok", "wrong", "stale"
_STALE_ROLE = "Your role changed just now. Refresh and try again."


def _pw_check(user: dict, password: str, conn) -> str:
    """Password confirm, hashing outside the global lock. The caller holds _lock on entry.

    Returns "ok", "wrong", or "stale" when the password was right but the person's role or
    household changed while we hashed, so a caller can say so instead of blaming the password.
    Attempts for one user run one at a time (the stripe lock), so a double-submit of the right
    password can't be refused because the first copy's attempt hadn't been refunded yet. The
    attempt is counted first and refunded when the password is right."""
    user_id = user["id"]
    k = f"pw|{user_id}"
    stripe = _stripe(k)
    # Lock order is always stripe, then _lock. Never wait for a stripe while holding _lock.
    _lock.release()
    stripe.acquire()
    try:
        _lock.acquire()
        if _limited(k, 5, 900):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            return _PW_WRONG
        stored = row["password_hash"]
        _hit(k)
        ok = _unlocked_verify(password, stored)
        if ok and _hits.get(k):
            _hits[k].pop()
        if not ok:
            return _PW_WRONG
        fresh = conn.execute("SELECT password_hash, household_id, role FROM users WHERE id=?",
                             (user_id,)).fetchone()
        if fresh is None or fresh["password_hash"] != stored:
            return _PW_WRONG
        if fresh["household_id"] != user["household_id"] or fresh["role"] != user["role"]:
            return _PW_STALE
        return _PW_OK
    finally:
        stripe.release()


def _pw_ok(user: dict, password: str, conn) -> bool:
    return _pw_check(user, password, conn) == _PW_OK


def _confirm_password(conn, user, password: str) -> None:
    status = _pw_check(user, password, conn)
    if status == _PW_STALE:
        raise HTTPException(409, _STALE_ROLE)
    if status != _PW_OK:
        raise accounts.AccountError("Your password isn't right.")


def _confirm_code(conn, user, code: str) -> None:
    if _limited(f"2fa|{user['id']}", 10, 900):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    with core.tx(conn):
        kind = _check_second_factor(conn, user["id"], code)
    if kind is None:
        _hit(f"2fa|{user['id']}")
        raise accounts.AccountError("That code isn't right. Use the newest code from your app, or a recovery code.")


def _step_up(conn, user, password: str | None, code: str | None) -> None:
    """Ask for the password (and a 2FA code when 2FA is on) before a risky action.

    A stolen session cookie alone must not be able to change the email, mint a permanent AI key or
    carry off the whole database. 403 = nothing was sent, 401 = it was wrong, 409 = your role
    changed while the password was being checked (try again after refreshing), 429 = too many tries.
    Uses the same rate-limit buckets as _confirm_password / _confirm_code, so guesses are shared."""
    if not password:
        raise HTTPException(403, "Enter your password to continue.")
    try:
        _confirm_password(conn, user, password)
    except accounts.AccountError as e:
        raise HTTPException(401, str(e)) from None
    if user["totp_on_at"]:
        if not (code or "").strip():
            raise HTTPException(403, "Enter the 6-digit code from your authenticator app (or a recovery code).")
        try:
            _confirm_code(conn, user, code)
        except accounts.AccountError as e:
            raise HTTPException(401, str(e)) from None


@app.get("/api/account/2fa", summary="Show whether two-step login is on and how many recovery codes are left", tags=["Account"])
def twofa_status(user=Depends(allow("self")), conn=Depends(acct)):
    return {"on": bool(user["totp_on_at"]), "since": user["totp_on_at"],
            "recovery_left": _recovery_left(conn, user["id"]) if user["totp_on_at"] else 0}


@app.post("/api/account/2fa/start", summary="Start turning on two-step login and get a new secret to scan", tags=["Account"])
def twofa_start(body: PasswordOnly, user=Depends(allow("self")), conn=Depends(acct)):
    """Step 1 of turning it on: a fresh secret to scan. Nothing changes until it's confirmed."""
    if user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is already on.")
    _confirm_password(conn, user, body.password)
    secret = totp.new_secret()
    conn.execute("UPDATE users SET totp_secret=?, totp_last_step=NULL WHERE id=?", (secret, user["id"]))
    link = totp.uri(secret, user["email"] or user["username"])
    return {"secret": secret, "uri": link, "qr": totp.qr_svg_data_uri(link)}


@app.post("/api/account/2fa/enable", summary="Turn on two-step login by confirming a code and get recovery codes", tags=["Account"])
def twofa_enable(body: CodeOnly, request: Request, user=Depends(allow("self")), conn=Depends(acct)):
    """Step 2: prove the app works by typing a code. Returns the recovery codes, shown once."""
    if user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is already on.")
    if _limited(f"2fa|{user['id']}", 10, 900):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    row = conn.execute("SELECT totp_secret FROM users WHERE id=?", (user["id"],)).fetchone()
    if not row["totp_secret"]:
        raise accounts.AccountError("Start again: scan the code first.")
    step = totp.verify(row["totp_secret"], body.code)
    if step is None:
        _hit(f"2fa|{user['id']}")
        raise accounts.AccountError("That code isn't right. Check the time on your phone and try the newest code.")
    with core.tx(conn):
        conn.execute("UPDATE users SET totp_on_at=datetime('now'), totp_last_step=? WHERE id=?", (step, user["id"]))
        codes = _new_recovery_codes(conn, user["id"])
        # Devices that logged in without a code are signed out; this one stays.
        conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash != ?", (user["id"], sha(request.cookies.get(COOKIE, ""))))
    return {"recovery_codes": codes}


@app.post("/api/account/2fa/recovery-codes", summary="Replace your recovery codes", tags=["Account"])
def twofa_new_codes(body: PasswordAndCode, user=Depends(allow("self")), conn=Depends(acct)):
    if not user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is off.")
    _confirm_password(conn, user, body.password)
    _confirm_code(conn, user, body.code)
    with core.tx(conn):
        codes = _new_recovery_codes(conn, user["id"])
    return {"recovery_codes": codes}


@app.post("/api/account/2fa/disable", summary="Turn off two-step login", tags=["Account"])
def twofa_disable(body: PasswordAndCode, user=Depends(allow("self")), conn=Depends(acct)):
    if not user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is already off.")
    _confirm_password(conn, user, body.password)
    _confirm_code(conn, user, body.code)
    with core.tx(conn):
        conn.execute("UPDATE users SET totp_secret=NULL, totp_on_at=NULL, totp_last_step=NULL WHERE id=?", (user["id"],))
        conn.execute("DELETE FROM recovery_codes WHERE user_id=?", (user["id"],))
    return {"ok": True}


# ---------------------------------------------------------------- first-run setup

class SetupCategory(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    grp: str | None = Field(None, max_length=40)
    budget_cents: StrictInt = Field(0, ge=0, lt=10**10)
    is_investment: bool = False


class SetupIn(BaseModel):
    categories: list[SetupCategory] = Field(default_factory=list, max_length=80)
    income_cents: StrictInt = Field(0, ge=0, lt=10**10)


@app.post("/api/setup", summary="Finish setting up the budget: categories, starting income and first budgets", tags=["Budget"])
def setup(body: SetupIn, user=Depends(allow("manage")), conn=Depends(db), aconn=Depends(acct)):
    if user["setup_done"]:
        raise accounts.AccountError("This budget is already set up.")
    added = 0
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM categories").fetchone()[0] == 0:
            for i, c in enumerate(body.categories, 1):
                if conn.execute("SELECT 1 FROM categories WHERE name=?", (c.name.strip(),)).fetchone():
                    continue
                conn.execute("INSERT INTO categories(name, grp, sort, default_budget_cents, is_investment) VALUES (?,?,?,?,?)",
                             (c.name.strip(), c.grp or None, i, c.budget_cents, int(c.is_investment)))
                added += 1
            if body.income_cents:
                conn.execute("INSERT INTO income(name, amount_cents) VALUES ('Take-home pay', ?)", (body.income_cents,))
        core.ensure_months(conn, core.ym_of(clock.household_today(user)))
        for c in conn.execute("SELECT id, default_budget_cents FROM categories").fetchall():
            for ym in core.open_months(conn):
                conn.execute("INSERT OR IGNORE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)",
                             (ym, c["id"], c["default_budget_cents"]))
        _log(conn, user, "setup.done",
             f"set up the budget with {added} categor{'y' if added == 1 else 'ies'}" if added
             else "finished setting up the budget")
    aconn.execute("UPDATE households SET setup_done=1 WHERE id=?", (user["household_id"],))
    return {"ok": True}


# ---------------------------------------------------------------- state

def _cats(conn, visible=None):
    cond, params = scope_rules.condition("id", visible)
    return [dict(r) for r in conn.execute(
        "SELECT id, name, grp, sort, default_budget_cents, budget_from_bills, archived, is_investment, goal_cents, goal_ym, track "
        f"FROM categories WHERE {cond} ORDER BY archived, sort, name", params)]


def _category_tags(conn, visible=None):
    tags = [dict(r) for r in conn.execute("SELECT id, name, icon, sort FROM category_tags ORDER BY sort, id")]
    cond, params = scope_rules.condition("c.id", visible)
    members = {}
    for r in conn.execute("SELECT m.tag_id, m.category_id FROM category_tag_members m JOIN categories c ON c.id = m.category_id"
                          f" WHERE {cond}", params):
        members.setdefault(r["tag_id"], []).append(r["category_id"])
    for t in tags:
        t["category_ids"] = members.get(t["id"], [])
    if visible is not None:
        # A tag whose categories are all hidden would only show a name tied to nothing they can see.
        tags = [t for t in tags if t["category_ids"]]
    return tags


def _tags(conn):
    return [dict(r) for r in conn.execute("SELECT id, name, kind, archived FROM tags ORDER BY archived, name")]


@app.get("/api/state", summary="Everything the app needs for one month: categories, budgets, summary and entries", tags=["Budget"])
def state(ym: YmQuery = None, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    # Read-only: household_conn (via db) has already created this month. See _roll_months.
    visible = _scope_of(scope)
    months = [dict(r) for r in conn.execute("SELECT ym, status FROM months ORDER BY ym")]
    if ym is None:
        opens = [m["ym"] for m in months if m["status"] == "open"]
        ym = opens[-1] if opens else months[-1]["ym"]
    core.valid_ym(ym)
    today = clock.household_today(user)
    return {
        "user": {**{k: user[k] for k in ("id", "username", "email", "display_name", "role", "theme", "accent", "style")},
                 "twofa": bool(user["totp_on_at"])},
        # What this person's role allows, from the one permission map (app/roles.py). The screen uses
        # it only to show or hide controls; every route checks the same map again.
        "me": roles.summary(user["role"]),
        "household": {"id": user["household_id"], "name": user["household_name"], "setup_done": bool(user["setup_done"]),
                      "currency": user["currency"], "buffer_cents": user["buffer_cents"],
                      "fund_cents": user["fund_cents"], "fund_as_of": user["fund_as_of"],
                      "fund_category_id": _fund_category(conn, user["fund_category_id"], visible),
                      "timezone": user["timezone"], "server_timezone": clock.server_zone_label()},
        "today": today.isoformat(),
        "months": months,
        "summary": core.month_summary(conn, ym, today, visible),
        "categories": _cats(conn, visible),
        "tags": _tags(conn),
        "category_tags": _category_tags(conn, visible),
        "users": [dict(r) for r in conn.execute("SELECT id, display_name FROM users")],
    }


# ---------------------------------------------------------------- transactions

TX_SELECT = """
SELECT t.*, c.name AS category, u.display_name AS entered_by_name,
       (SELECT group_concat(tag_id) FROM transaction_tags tt WHERE tt.transaction_id = t.id) AS tag_csv,
       (SELECT c2.name FROM transactions o JOIN categories c2 ON c2.id = o.category_id
         WHERE o.move_id = t.move_id AND o.id != t.id) AS move_other
FROM transactions t
LEFT JOIN categories c ON c.id = t.category_id
LEFT JOIN users u ON u.id = t.entered_by
"""


def _tx_out(rows, visible=None):
    out = []
    for r in rows:
        d = dict(r)
        d["tag_ids"] = [int(x) for x in (d.pop("tag_csv") or "").split(",") if x]
        if visible is not None and d.get("kind") == "move" and not d.get("move_other"):
            # The other half is hidden: the stored description names its category.
            d["description"] = (f"Move {d.get('category') or ''} → another category" if d["amount_cents"] > 0
                                else f"Move another category → {d.get('category') or ''}")
        out.append(d)
    return out


# Same rule as splitAmount in static/money.js (keep them in step): ASCII digits only (Python's \d also matches
# Arabic-Indic and full-width digits), a comma only before exactly 3 digits, at most 2 decimals, an optional
# currency sign first. Searches also take ".5" and "5.". The server accepts $ € £ whatever the household currency.
_AMOUNT_RE = re.compile(r"^([+-]?)\s*(?:[$€£]\s*)?([+-]?)\s*([0-9.,]+)$", re.ASCII)
_INT_PART_RE = re.compile(r"^(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]*)$")


def amount_range(q):
    """A search that looks like an amount -> the cents range it means, else None. Typed precision sets
    the range, so it narrows as you type: "45" = $45.00-45.99, "45.5" = $45.50-45.59, "45.57" exactly.
    A currency sign, commas (thousands only) and a sign are allowed (refunds and money in match by size).
    Ambiguous text like "12,50" is not an amount: it stays a text search."""
    m = _AMOUNT_RE.match((q or "").strip())
    if not m or (m.group(1) and m.group(2)):
        return None
    parts = m.group(3).split(".")
    if len(parts) > 2 or m.group(3) == ".":
        return None
    whole, frac = parts[0], (parts[1] if len(parts) == 2 else "")
    if not _INT_PART_RE.match(whole) or len(frac) > 2 or "," in frac:
        return None
    whole = whole.replace(",", "").lstrip("0") or "0"
    if len(whole) > 10:
        return None
    lo = int(whole) * 100 + (int(frac.ljust(2, "0")) if frac else 0)
    span = {0: 99, 1: 9, 2: 0}[len(frac)]
    return lo, lo + span


def _like(q):
    """q as a LIKE pattern that matches it literally: % and _ are wildcards in SQL, not in a search box."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _tx_where(ym, category_id, q, tag_id, visible=None):  # noqa: PLR0913
    where, args = [], []
    if category_id and visible is not None and category_id not in visible:
        # A hidden category id looks like one that doesn't exist (404, not an empty list).
        raise HTTPException(404, "No such category")
    if ym:
        where.append("t.ym = ?"); args.append(core.valid_ym(ym))
    if category_id:
        where.append("t.category_id = ?"); args.append(category_id)
    if tag_id:
        where.append("t.id IN (SELECT transaction_id FROM transaction_tags WHERE tag_id=?)"); args.append(tag_id)
    if q:
        desc = _tx_desc(visible)
        rng = amount_range(q)
        if rng:   # a number: its amount range, or that text in a description / note ("Store 45")
            where.append(f"(ABS(t.amount_cents) BETWEEN ? AND ? OR ({desc}) LIKE ? ESCAPE '\\' OR t.notes LIKE ? ESCAPE '\\')")
            args += [rng[0], rng[1], _like(q.strip()), _like(q.strip())]
        else:
            where.append(f"(({desc}) LIKE ? ESCAPE '\\' OR t.notes LIKE ? ESCAPE '\\')"); args += [_like(q), _like(q)]
    if not where:
        raise HTTPException(400, "Pick a month, category, tag or search")
    cond, extra = scope_rules.condition("t.category_id", visible)
    where.append(cond); args += extra
    return " AND ".join(where), args


@app.get("/api/transactions", summary="List entries with optional month, category, text and tracker filters", tags=["Budget"])
def transactions(ym: YmQuery = None, category_id: QueryId = None, q: Annotated[str | None, Query(max_length=200)] = None,
                 tag_id: QueryId = None, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """The newest 2,000 matching entries. A tracker's list is never cut short: its page totals
    every entry. For a search's true totals, see /api/transactions/totals."""
    visible = _scope_of(scope)
    where, args = _tx_where(ym, category_id, q, tag_id, visible)
    limit = "" if tag_id and not q else " LIMIT 2000"
    sql = _tx_select(visible) + " WHERE " + where + " ORDER BY t.ym DESC, t.sort DESC, t.id DESC" + limit
    return _tx_out(conn.execute(sql, args), visible)


@app.get("/api/transactions/totals", summary="Count and total spending over every matching entry", tags=["Budget"])
def transaction_totals(ym: YmQuery = None, category_id: QueryId = None, q: Annotated[str | None, Query(max_length=200)] = None,
                       tag_id: QueryId = None, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """Count and spending over every match, however many there are (the list stops at 2,000)."""
    where, args = _tx_where(ym, category_id, q, tag_id, _scope_of(scope))
    n, spent = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN t.kind='spend' THEN t.amount_cents END), 0) FROM transactions t WHERE " + where,
        args).fetchone()
    return {"count": n, "spent_cents": spent}


class EntryIn(BaseModel):
    kind: Literal["spend", "add"] = "spend"
    ym: Ym
    category_id: StrictId
    amount_cents: StrictInt = Field(gt=0, lt=10**10)
    description: str = Field("", max_length=200)
    notes: str = Field("", max_length=1000)
    date: DateStr | None = None
    intent: Intent | None = None
    tag_ids: list[StrictId] = Field(default_factory=list, max_length=TAGS_MAX)
    reimbursed: bool = False
    fund: StrictBool = False          # sent to / came from the emergency fund


class MoveIn(BaseModel):
    ym: Ym
    from_id: StrictId
    to_id: StrictId
    amount_cents: StrictInt = Field(gt=0, lt=10**10)
    notes: str = Field("", max_length=1000)
    date: DateStr | None = None


class MoveSource(BaseModel):
    from_id: StrictId
    amount_cents: StrictInt = Field(gt=0, lt=10**10)


class SplitMoveIn(BaseModel):
    ym: Ym
    to_id: StrictId
    sources: list[MoveSource] = Field(min_length=1, max_length=10)
    notes: str = Field("", max_length=1000)
    date: DateStr | None = None


class RecordIn(BaseModel):
    amount_cents: StrictInt = Field(gt=-10**10, lt=10**10)
    description: str = Field("", max_length=200)
    notes: str = Field("", max_length=1000)
    date: DateStr | None = None
    tag_ids: list[StrictId] = Field(default_factory=list, max_length=TAGS_MAX)
    reimbursed: bool = False


class EntryPatch(BaseModel):
    kind: Literal["spend", "add"] | None = None
    ym: Ym | None = None
    category_id: StrictId | None = None
    amount_cents: StrictInt | None = Field(None, gt=-10**10, lt=10**10)
    description: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=1000)
    date: DateStr | None = None
    intent: Intent | None = None
    tag_ids: list[StrictId] | None = Field(None, max_length=TAGS_MAX)
    reimbursed: bool | None = None
    fund: StrictBool | None = None


@app.get("/api/entries/{tx_id}", summary="Show one entry", tags=["Budget"])
def get_entry(tx_id: PathId, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    cond, extra = scope_rules.condition("t.category_id", visible)
    rows = _tx_out(conn.execute(_tx_select(visible) + f" WHERE t.id=? AND {cond}", (tx_id, *extra)), visible)
    if not rows:
        raise HTTPException(404, "That entry no longer exists")
    return rows[0]


@app.get("/api/entries/{tx_id}/other", summary="Show the other half of a move", tags=["Budget"])
def get_move_other(tx_id: PathId, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """The other half of a move."""
    visible = _scope_of(scope)
    cond, extra = scope_rules.condition("t.category_id", visible)
    sub, sub_extra = scope_rules.condition("category_id", visible)
    rows = _tx_out(conn.execute(
        _tx_select(visible) + f" WHERE {cond} AND t.move_id = (SELECT move_id FROM transactions WHERE id=? AND "
        + sub + ") AND t.id != ?", (*extra, tx_id, *sub_extra, tx_id)), visible)
    if not rows:
        raise HTTPException(404, "Not a move")
    return rows[0]


class _Once:
    """One write transaction that a retry can't repeat. The page sends an Idempotency-Key with each
    save (the same key if Save is pressed again after a dropped connection). If that key was already
    saved, the first reply is returned and nothing is added twice. The key is stored in the same
    transaction as the entries, so there's never one without the other.

        with _Once(request, conn) as once:
            if once.cached is not None: return once.cached
            ...
            return once.done({"id": tid})
    """

    def __init__(self, request: Request, conn: sqlite3.Connection):
        self.conn, self.key, self.cached = conn, (request.headers.get("idempotency-key") or "")[:80], None

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        if self.key:
            self.conn.execute("DELETE FROM request_log WHERE created_at < datetime('now', '-7 days')")
            row = self.conn.execute("SELECT response FROM request_log WHERE key=?", (self.key,)).fetchone()
            if row:
                self.cached = json.loads(row[0])
        return self

    def done(self, out: dict) -> dict:
        if self.key:
            self.conn.execute("INSERT INTO request_log(key, response) VALUES (?, ?)", (self.key, json.dumps(out)))
        return out

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


@app.post("/api/entries", summary="Add a spending, money-in or move entry", tags=["Budget"])
def create_entry(body: EntryIn, request: Request, user=Depends(allow("spend")), conn=Depends(db),
                 scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    _must_use(visible, body.category_id)
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        tid = core.add_entry(conn, **body.model_dump(), user_id=user["id"])
        cat = _cat_name(conn, body.category_id)
        amt = _money(user, body.amount_cents)
        summary = f"spent {amt} in {cat}" if body.kind == "spend" else f"added {amt} to {cat}"
        _log(conn, user, "entry.add", summary, category_id=body.category_id)
        return once.done({"id": tid})


@app.post("/api/moves", summary="Move money between two categories", tags=["Budget"])
def create_move(body: MoveIn, request: Request, user=Depends(allow("move")), conn=Depends(db),
                scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    _must_use(visible, body.from_id)
    _must_use(visible, body.to_id)
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        mid = core.add_move(conn, **body.model_dump(), user_id=user["id"])
        _log(conn, user, "entry.move",
             f"moved {_money(user, body.amount_cents)} from {_cat_name(conn, body.from_id)} to {_cat_name(conn, body.to_id)}")
        return once.done({"move_id": mid})


@app.post("/api/moves/split", summary="Move money from several categories into one", tags=["Budget"])
def create_split_move(body: SplitMoveIn, request: Request, user=Depends(allow("move")), conn=Depends(db),
                      scope=Depends(visible_scope)):
    """One move into to_id from one or more categories, saved all together or not at all."""
    visible = _scope_of(scope)
    _must_use(visible, body.to_id)
    for src in body.sources:
        _must_use(visible, src.from_id)
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        ids = core.add_split_move(conn, ym=body.ym, to_id=body.to_id, notes=body.notes, date=body.date, user_id=user["id"],
                                  sources=[(s.from_id, s.amount_cents) for s in body.sources])
        total = sum(s.amount_cents for s in body.sources)
        frm = ", ".join(_cat_name(conn, s.from_id) for s in body.sources)
        _log(conn, user, "entry.move", f"moved {_money(user, total)} to {_cat_name(conn, body.to_id)} from {frm}")
        return once.done({"move_ids": ids})


@app.post("/api/records", summary="Add a tracking record with no month", tags=["Budget"])
def create_record(body: RecordIn, request: Request, user=Depends(allow("spend")), conn=Depends(db),
                  scope=Depends(visible_scope)):
    # A tracking-only record has no category, so a limited person (who may use only their
    # categories) can't add one.
    _must_use(_scope_of(scope), None)
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        rid = core.add_record(conn, **body.model_dump(), user_id=user["id"], today=clock.household_today(user))
        _log(conn, user, "entry.add", f"added a tracking record of {_money(user, body.amount_cents)}")
        return once.done({"id": rid})


class BatchRow(BaseModel):
    ym: str = Field(max_length=7)
    category_id: StrictId
    amount_cents: StrictInt = Field(gt=-10**10, lt=10**10)   # + = spending, - = money added (like the sheet)
    description: str = Field("", max_length=200)
    date: str | None = Field(None, max_length=10)
    notes: str = Field("", max_length=1000)


class BatchIn(BaseModel):
    rows: list[BatchRow] = Field(min_length=1, max_length=500)


@app.post("/api/entries/batch", summary="Add several entries at once, all or nothing", tags=["Budget"])
def create_batch(body: BatchIn, request: Request, user=Depends(allow("spend")), conn=Depends(db),
                 scope=Depends(visible_scope)):
    """Several entries at once (the weekly catch-up grid). All or nothing: if any row is
    bad, nothing is saved and the error says which row."""
    visible = _scope_of(scope)
    for row in body.rows:
        _must_use(visible, row.category_id)
    ids = []
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        for i, r in enumerate(body.rows, 1):
            if r.amount_cents == 0:
                raise core.BudgetError(f"Row {i}: amount can't be zero")
            try:
                ids.append(core.add_entry(conn, ym=core.valid_ym(r.ym), category_id=r.category_id,
                                          amount_cents=abs(r.amount_cents), kind="spend" if r.amount_cents > 0 else "add",
                                          description=r.description, notes=r.notes, date=r.date, user_id=user["id"]))
            except core.BudgetError as e:
                raise core.BudgetError(f"Row {i}: {e}")
        n = len(ids)
        _log(conn, user, "entry.add", f"added {n} entr{'y' if n == 1 else 'ies'} in one batch")
        return once.done({"ids": ids})


def _own_entry(conn, user: dict, tx_id: int, visible=None) -> None:
    row = conn.execute("SELECT entered_by, kind, category_id FROM transactions WHERE id=?", (tx_id,)).fetchone()
    if row is None or not scope_rules.sees(visible, row["category_id"]):
        # Missing and hidden entries give the same 404, so a scoped person cannot tell them apart.
        # A record has no category, so a scoped person doesn't see records either.
        raise HTTPException(404, "That entry no longer exists")
    if not roles.may_edit_entry(user, row["entered_by"], row["kind"]):
        raise HTTPException(403, roles.entry_denied(user))


@app.patch("/api/entries/{tx_id}", summary="Edit an entry", tags=["Budget"])
def patch_entry(tx_id: PathId, body: EntryPatch, user=Depends(allow("spend")), conn=Depends(db),
                scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    fields = body.model_dump(exclude_unset=True)
    _own_entry(conn, user, tx_id, visible)
    if fields.get("category_id") is not None:
        _must_use(visible, fields["category_id"])
    with core.tx(conn):
        old = conn.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone()
        old_tags = _tag_ids(conn, tx_id)
        core.update_entry(conn, tx_id, **fields)
        # update_entry gets the row again and raises 404 if it is gone, so `old` had a row.
        new = conn.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone()
        if _changed(old, new, ignore=("updated_at",)) or _tag_ids(conn, tx_id) != old_tags:
            # Read the kind from the stored row: a tracking record stays a record even if the patch sent `kind`.
            summary, cid = _entry_summary(conn, new, "edited")
            _log(conn, user, "entry.edit", summary, category_id=cid)
    return {"ok": True}


@app.delete("/api/entries/{tx_id}", summary="Delete an entry", tags=["Budget"])
def remove_entry(tx_id: PathId, user=Depends(allow("spend")), conn=Depends(db), scope=Depends(visible_scope)):
    _own_entry(conn, user, tx_id, _scope_of(scope))
    with core.tx(conn):
        old = conn.execute("SELECT kind, category_id FROM transactions WHERE id=?", (tx_id,)).fetchone()
        core.delete_entry(conn, tx_id)
        summary, cid = _entry_summary(conn, old, "deleted")
        _log(conn, user, "entry.delete", summary, category_id=cid)
    return {"ok": True}


# ---------------------------------------------------------------- months & budgets

@app.post("/api/months/{ym}/close", summary="Close a month so its entries and budgets lock", tags=["Budget"])
def close(ym: YmPath, user=Depends(allow("manage")), conn=Depends(db)):
    m = core.valid_ym(ym)
    with core.tx(conn):
        core.close_month(conn, m, user["id"], clock.household_today(user))
        _log(conn, user, "month.close", f"closed {core.ym_name(m)}")
    return {"ok": True}


@app.post("/api/months/{ym}/reopen", summary="Reopen a closed month", tags=["Budget"])
def reopen(ym: YmPath, user=Depends(allow("manage")), conn=Depends(db)):
    m = core.valid_ym(ym)
    with core.tx(conn):
        core.reopen_month(conn, m)
        _log(conn, user, "month.reopen", f"reopened {core.ym_name(m)}")
    return {"ok": True}


class Amount(BaseModel):
    amount_cents: StrictInt = Field(ge=0, lt=10**10)


@app.put("/api/months/{ym}/budgets/{category_id}", summary="Set one category's budget for a month", tags=["Budget"])
def set_budget(ym: YmPath, category_id: PathId, body: Amount, user=Depends(allow("move")), conn=Depends(db),
               scope=Depends(visible_scope)):
    _must_use(_scope_of(scope), category_id)
    m = core.valid_ym(ym)
    with core.tx(conn):
        old = conn.execute("SELECT amount_cents FROM month_budgets WHERE ym=? AND category_id=?", (m, category_id)).fetchone()
        core.set_month_budget(conn, m, category_id, body.amount_cents)
        if old is None or old["amount_cents"] != body.amount_cents:
            _log(conn, user, "month.budget",
                 f"set the {core.ym_name(m)} budget for {_cat_name(conn, category_id)} to {_money(user, body.amount_cents)}",
                 category_id=category_id)
    return {"ok": True}


class AssignIn(BaseModel):
    category_id: StrictId
    amount_cents: StrictInt = Field(gt=0, lt=10**10)


@app.post("/api/months/{ym}/assign", summary="Give a category a budget out of Left to assign", tags=["Budget"])
def assign(ym: YmPath, body: AssignIn, user=Depends(allow("move")), conn=Depends(db), scope=Depends(visible_scope)):
    """'Give it a job': raise one category's budget for this month out of Left to assign."""
    _must_use(_scope_of(scope), body.category_id)
    m = core.valid_ym(ym)
    with core.tx(conn):
        core.assign_unassigned(conn, m, body.category_id, body.amount_cents)
        _log(conn, user, "month.assign",
             f"gave {_cat_name(conn, body.category_id)} {_money(user, body.amount_cents)} from Left to assign in {core.ym_name(m)}",
             category_id=body.category_id)
    return {"ok": True}


@app.get("/api/history/{category_id}", summary="Show budget, spending and balance for one category by month", tags=["Budget"])
def category_history(category_id: PathId, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """Budget / spent / running balance for one category, every month.
    spent = purchases only; moved and added (money in, positive) are separate, as in month_summary."""
    _must_see(_scope_of(scope), category_id)
    rows = conn.execute(
        """SELECT mb.ym, mb.amount_cents AS budget,
                  COALESCE(sum(CASE WHEN t.kind = 'spend' THEN t.amount_cents END), 0) AS spent,
                  -COALESCE(sum(CASE WHEN t.kind IN ('move', 'add') THEN t.amount_cents END), 0) AS money_in,
                  COALESCE(sum(t.amount_cents), 0) AS net
           FROM month_budgets mb
           LEFT JOIN transactions t ON t.ym = mb.ym AND t.category_id = mb.category_id
           WHERE mb.category_id=? GROUP BY mb.ym ORDER BY mb.ym""", (category_id,)).fetchall()
    out, bal = [], 0
    for r in rows:
        bal += r["budget"] - r["net"]
        out.append({"ym": r["ym"], "budget": r["budget"], "spent": r["spent"], "money_in": r["money_in"], "balance": bal})
    return out


@app.get("/api/reports", summary="Income, spending, budgets and bank totals by month and category", tags=["Budget"])
def reports(start: MonthQuery, end: MonthQuery, user=Depends(allow("view")), conn=Depends(db),
            scope=Depends(visible_scope)):
    """Per month and category: purchases ('spend' entries), money added ('add' entries), money moved
    in or out ('move', positive = in) and the month's budget, for months start..end inclusive.
    Moves aren't spending; they're returned so a category's money = budget + moved + added.
    to_fund is the part of spent that went to the emergency fund (still counted in spent).
    Also the total bank at the end of each month in the range."""
    visible = _scope_of(scope)
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    rows = core.report_rows(conn, start, end, visible)
    cond, extra = scope_rules.condition("category_id", visible)
    intents = conn.execute(
        f"""SELECT COALESCE(intent, '') AS intent, sum(amount_cents) AS spent, count(*) AS n FROM transactions
           WHERE ym BETWEEN ? AND ? AND kind='spend' AND {cond} GROUP BY 1""", (start, end, *extra)).fetchall()
    bank = [{"ym": ym, "bank": cents} for ym, cents in core.bank_history(conn, visible) if start <= ym <= end]
    return {"rows": rows, "intents": [dict(r) for r in intents], "bank": bank}


@app.get("/api/reports/places", summary="Show top places by spending for a range of months", tags=["Budget"])
def report_places(start: MonthQuery, end: MonthQuery, user=Depends(allow("view")), conn=Depends(db),
                  scope=Depends(visible_scope)):
    """Reports → Top places for months start..end (core.top_places)."""
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    return core.top_places(conn, start, end, visible=_scope_of(scope))


@app.get("/api/reports/place", summary="Show the entries behind one place in Top places", tags=["Budget"])
def report_place(d: Annotated[str, Query(max_length=200)], start: MonthQuery, end: MonthQuery, user=Depends(allow("view")),
                 conn=Depends(db), scope=Depends(visible_scope)):
    """One place's entries behind a Top places row: the same months and the same shopping-only rule
    (core.SHOP_WHERE), matched on the description with case and spaces ignored."""
    visible = _scope_of(scope)
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    k = d.strip().lower()
    if not k:
        raise HTTPException(400, "Which place?")
    cond, extra = scope_rules.condition("t.category_id", visible)
    sql = (_tx_select(visible) + " WHERE " + core.SHOP_WHERE + f" AND {cond} AND lower(trim(t.description)) = ?"
           + " ORDER BY t.ym DESC, t.sort DESC, t.id DESC")
    return _tx_out(conn.execute(sql, (start, end, *extra, k)), visible)


@app.get("/api/budget-check", summary="Compare average budgets with average spending and suggest changes", tags=["Budget"])
def budget_check(months: int = 12, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """Reports → Budget check: each category's average budget against its average spending over the
    last `months` finished months, with a suggested budget where it's clearly off (core.budget_vs_actual).
    Read-only; using a suggestion goes through PATCH /api/categories like Settings does."""
    months = max(1, min(120, months))
    rng = core.budget_check_range(conn, months, today=clock.household_today(user))
    if rng is None:
        return {"start": None, "end": None, "months": months, "counted": 0, "categories": []}
    start, end = rng
    return {"start": start, "end": end, "months": months, "counted": core.months_between(start, end) + 1,
            "categories": core.budget_vs_actual(conn, start, end, _scope_of(scope))}


# ---------------------------------------------------------------- cards: rewards analysis of card exports

class CardRate(BaseModel):   # ranges are checked in cards.save_card, which says so in plain words
    bank_category: str = Field(max_length=60)
    rate: float


class CardIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    last4: str = Field("", max_length=60)
    unit: Literal["cash", "points"] = "cash"
    base_rate: float = 1
    point_cents: float = 1
    rates: list[CardRate] = Field(default_factory=list, max_length=40)


def _card_args(body: CardIn) -> dict:
    return {**body.model_dump(exclude={"rates"}), "rates": [(r.bank_category, r.rate) for r in body.rates]}


@app.get("/api/cards", summary="List cards", tags=["Cards"])
def get_cards(user=Depends(allow("view")), conn=Depends(db)):
    return cards.list_cards(conn)


@app.post("/api/cards", summary="Add a card", tags=["Cards"])
def add_card(body: CardIn, user=Depends(allow("manage")), conn=Depends(db)):
    with core.tx(conn):
        cid = cards.save_card(conn, None, **_card_args(body))
        _log(conn, user, "card.add", f"added a card called {' '.join(body.name.split())}")
        return {"id": cid}


@app.put("/api/cards/{card_id}", summary="Edit a card and how its bank categories map to yours", tags=["Cards"])
def put_card(card_id: PathId, body: CardIn, user=Depends(allow("manage")), conn=Depends(db)):
    with core.tx(conn):
        old = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        old_rates = sorted((r["bank_category"], r["rate"]) for r in conn.execute(
            "SELECT bank_category, rate FROM card_rates WHERE card_id=?", (card_id,)))
        cards.save_card(conn, card_id, **_card_args(body))
        new = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        new_rates = sorted((r["bank_category"], r["rate"]) for r in conn.execute(
            "SELECT bank_category, rate FROM card_rates WHERE card_id=?", (card_id,)))
        if _changed(old, new) or old_rates != new_rates:
            name = " ".join(body.name.split())
            summary = f"renamed card {old['name']} to {name}" if old is not None and old["name"] != name else f"edited card {name}"
            _log(conn, user, "card.edit", summary)
    return {"ok": True}


@app.delete("/api/cards/{card_id}", summary="Delete a card and its purchases, or only its purchases", tags=["Cards"])
def delete_card(card_id: PathId, purchases_only: bool = False, user=Depends(allow("delete")), conn=Depends(db), aconn=Depends(acct),
        body: Annotated[StepUp | None, Body()] = None):
    """The card and its imported purchases, or with purchases_only just the purchases (to import again)."""
    _step_up_if_needed(aconn, user, "delete", body)
    with core.tx(conn):
        card = conn.execute("SELECT name FROM cards WHERE id=?", (card_id,)).fetchone()
        if card is None:
            raise HTTPException(404, "That card doesn't exist")
        n = conn.execute("DELETE FROM card_txns WHERE card_id=?", (card_id,)).rowcount
        if not purchases_only:
            conn.execute("DELETE FROM cards WHERE id=?", (card_id,))
        summary = (f"removed the imported purchases from card {card['name']}" if purchases_only
                   else f"deleted card {card['name']}")
        _log(conn, user, "card.delete", summary)
    return {"deleted_purchases": n}


class CardRow(BaseModel):
    card_id: StrictId
    date: str = Field(max_length=10)
    description: str = Field("", max_length=200)
    bank_category: str = Field("", max_length=60)
    amount_cents: StrictInt = Field(gt=-10**10, lt=10**10)
    src: int = Field(0, ge=0, le=1000)   # which file it came from (repeats are numbered within a file)


class CardImportIn(BaseModel):
    rows: list[CardRow] = Field(min_length=1, max_length=5000)


@app.post("/api/cards/import", summary="Import purchases from a card export; payments and duplicates are skipped", tags=["Cards"])
def import_card_rows(body: CardImportIn, request: Request, user=Depends(allow("manage")), conn=Depends(db)):
    """Purchases from card exports. All or nothing; payments, fees and rows already here are skipped."""
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        res = cards.import_rows(conn, [r.model_dump() for r in body.rows])
        n = res["added"]
        _log(conn, user, "card.import", f"imported {n} card purchase{'' if n == 1 else 's'}")
        return once.done(res)


@app.get("/api/cards/summary", summary="Spending summary for cards over a number of months", tags=["Cards"])
def cards_summary(months: int = 12, user=Depends(allow("view")), conn=Depends(db)):
    return cards.summary(conn, months if months in (0, 3, 6, 12, 24) else 12)


# ---------------------------------------------------------------- settings: categories, bills, income

class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    grp: Group | None = None
    default_budget_cents: StrictInt = Field(0, ge=0, lt=10**10)
    budget_from_bills: bool = False


class CategoryPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    grp: Group | None = None
    sort: int | None = Field(None, gt=-2**31, lt=2**31)
    default_budget_cents: StrictInt | None = Field(None, ge=0, lt=10**10)
    budget_from_bills: bool | None = None
    archived: bool | None = None
    is_investment: bool | None = None
    track: Literal["spending", "bill", "saving", "payback"] | None = None
    # Savings goal: send goal_cents null to remove the goal (its month goes with it).
    goal_cents: StrictInt | None = Field(None, gt=0, lt=10**10)
    goal_ym: str | None = Field(None, max_length=7)


def _category_name(conn, name: str, cid: int | None = None) -> str:
    """A trimmed, non-blank name that no other category (retired ones included) already uses."""
    name = name.strip()
    if not name:
        raise core.BudgetError("Give the category a name")
    hit = conn.execute("SELECT name, archived FROM categories WHERE lower(name)=lower(?) AND id IS NOT ?", (name, cid)).fetchone()
    if hit:
        raise core.BudgetError(f"There's already a category called {hit['name']}" + (" (it's retired; you can bring it back in Settings)" if hit["archived"] else ""))
    return name


@app.post("/api/categories", summary="Create a category", tags=["Categories"])
def add_category(body: CategoryIn, user=Depends(allow("manage")), conn=Depends(db), scope=Depends(visible_scope)):
    body.name = _category_name(conn, body.name)
    with core.tx(conn):
        sort = conn.execute("SELECT COALESCE(max(sort),0)+1 FROM categories WHERE archived=0").fetchone()[0]
        cid = conn.execute(
            "INSERT INTO categories(name, grp, sort, budget_from_bills) VALUES (?,?,?,?)",
            (body.name.strip(), body.grp or None, sort, int(body.budget_from_bills))).lastrowid
        core.set_default_budget(conn, cid, body.default_budget_cents)
        core.refresh_bill_budgets(conn)
        _log(conn, user, "category.add", f"added category {body.name.strip()}", category_id=cid)
    return {"id": cid}


@app.patch("/api/categories/{cid}", summary="Edit, archive or reorder a category", tags=["Categories"])
def edit_category(cid: PathId, body: CategoryPatch, user=Depends(allow("manage")), conn=Depends(db),
                  aconn=Depends(acct), scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    if not conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone() or (
            visible is not None and cid not in visible):
        raise HTTPException(404, "No such category")
    f = body.model_dump(exclude_unset=True)
    if f.get("name") is not None:
        f["name"] = _category_name(conn, f["name"], cid)
    elif "name" in f:
        del f["name"]
    with core.tx(conn):
        old = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
        for k in ("name", "grp", "sort"):
            if k in f:
                conn.execute(f"UPDATE categories SET {k}=? WHERE id=?", (f[k].strip() if k == "name" else f[k], cid))
        if "budget_from_bills" in f:
            conn.execute("UPDATE categories SET budget_from_bills=? WHERE id=?", (int(f["budget_from_bills"]), cid))
        if "is_investment" in f:
            conn.execute("UPDATE categories SET is_investment=? WHERE id=?", (int(f["is_investment"]), cid))
        if f.get("track"):
            conn.execute("UPDATE categories SET track=? WHERE id=?", (f["track"], cid))
        if "archived" in f:
            conn.execute("UPDATE categories SET archived=? WHERE id=?", (int(f["archived"]), cid))
            if f["archived"]:  # stop budgeting it in open months
                for ym in core.open_months(conn):
                    core.set_month_budget(conn, ym, cid, 0)
        if f.get("default_budget_cents") is not None:
            core.set_default_budget(conn, cid, f["default_budget_cents"])
        if "goal_cents" in f:
            conn.execute("UPDATE categories SET goal_cents=? WHERE id=?", (f["goal_cents"], cid))
            if f["goal_cents"] is None:
                conn.execute("UPDATE categories SET goal_ym=NULL WHERE id=?", (cid,))
        if "goal_ym" in f and f.get("goal_cents", 0) is not None:
            conn.execute("UPDATE categories SET goal_ym=? WHERE id=?",
                         (core.valid_ym(f["goal_ym"]) if f["goal_ym"] else None, cid))
        core.refresh_bill_budgets(conn)
        new = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
        if _changed(old, new):
            new_name = f["name"] if f.get("name") is not None else old["name"]
            parts = []
            if f.get("name") is not None and f["name"] != old["name"]:
                parts.append(f"renamed category {old['name']} to {f['name']}")
            if "archived" in f and bool(f["archived"]) != bool(old["archived"]):
                parts.append(("retired category " if f["archived"] else "brought back category ") + new_name)
            if len(f) > len([k for k in ("name", "archived") if k in f]) or not parts:
                parts.append(f"edited category {new_name}")
            _log(conn, user, "category.edit", "; ".join(parts), category_id=cid)
    if f.get("archived"):
        # An archived category drops out of everyone's scope. Filtering also ignores archived
        # ids, so this only keeps the stored rows tidy (an unarchived category stays out).
        with core.tx(aconn):
            aconn.execute("DELETE FROM member_scope WHERE household_id=? AND category_id=?",
                          (user["household_id"], cid))
    return {"ok": True}


class BillIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount_cents: StrictInt = Field(ge=0, lt=10**10)
    frequency: Literal["monthly", "quarterly", "yearly"]
    renews: str = Field("", max_length=40)
    category_id: StrictId | None = None
    notes: str = Field("", max_length=500)
    active: bool = True
    due_day: int | None = Field(None, ge=1, le=31)
    due_month: int | None = Field(None, ge=1, le=12)


@app.get("/api/bills", summary="List recurring bills", tags=["Bills"])
def bills(user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    cond, extra = scope_rules.condition("category_id", _scope_of(scope))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM bills WHERE {cond} ORDER BY category_id, CASE frequency WHEN 'monthly' THEN 0 WHEN 'quarterly' THEN 1 ELSE 2 END, name",
        extra)]


def _exists(conn, table: str, row_id: int, what: str) -> None:
    if not conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (row_id,)).fetchone():
        raise HTTPException(404, f"That {what} doesn't exist any more. Refresh the page.")


def _bill_category(conn, category_id: int | None, visible=None) -> None:
    if category_id is None:
        return
    c = conn.execute("SELECT archived FROM categories WHERE id=?", (category_id,)).fetchone()
    if not c:
        raise core.BudgetError("Pick a category for this bill")
    _must_use(visible, category_id)
    if c["archived"]:
        raise core.BudgetError("That category is retired; pick another one for this bill")


BILL_HIDDEN = "That bill doesn't exist any more. Refresh the page."


def _bill_visible(row, visible) -> bool:
    return row is not None and scope_rules.sees(visible, row["category_id"])


@app.post("/api/bills", summary="Add a recurring bill", tags=["Bills"])
def add_bill(body: BillIn, user=Depends(allow("manage")), conn=Depends(db), scope=Depends(visible_scope)):
    _bill_category(conn, body.category_id, _scope_of(scope))
    with core.tx(conn):
        bid = conn.execute(
            "INSERT INTO bills(name, amount_cents, frequency, renews, category_id, notes, active, due_day, due_month) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (body.name, body.amount_cents, body.frequency, body.renews, body.category_id, body.notes, int(body.active),
             body.due_day, body.due_month if body.frequency != "monthly" else None),
        ).lastrowid
        core.refresh_bill_budgets(conn, force=True)
        _log(conn, user, "bill.add", f"added bill {body.name} for {_money(user, body.amount_cents)}",
             category_id=body.category_id)
    return {"id": bid}


@app.put("/api/bills/{bid}", summary="Edit a recurring bill", tags=["Bills"])
def edit_bill(bid: PathId, body: BillIn, user=Depends(allow("manage")), conn=Depends(db), scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    _exists(conn, "bills", bid, "bill")
    old_row = conn.execute("SELECT category_id FROM bills WHERE id=?", (bid,)).fetchone()
    if not _bill_visible(old_row, visible):
        raise HTTPException(404, BILL_HIDDEN)
    _bill_category(conn, body.category_id, visible)
    with core.tx(conn):
        old = conn.execute("SELECT * FROM bills WHERE id=?", (bid,)).fetchone()
        conn.execute(
            "UPDATE bills SET name=?, amount_cents=?, frequency=?, renews=?, category_id=?, notes=?, active=?, due_day=?, due_month=? "
            "WHERE id=?",
            (body.name, body.amount_cents, body.frequency, body.renews, body.category_id, body.notes, int(body.active),
             body.due_day, body.due_month if body.frequency != "monthly" else None, bid))
        core.refresh_bill_budgets(conn, force=True)
        new = conn.execute("SELECT * FROM bills WHERE id=?", (bid,)).fetchone()
        if _changed(old, new):
            summary = f"renamed bill {old['name']} to {body.name}" if old is not None and old["name"] != body.name else f"edited bill {body.name}"
            _log(conn, user, "bill.edit", summary, category_id=body.category_id)
    return {"ok": True}


@app.delete("/api/bills/{bid}", summary="Delete a recurring bill", tags=["Bills"])
def delete_bill(bid: PathId, user=Depends(allow("manage")), conn=Depends(db), scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    _exists(conn, "bills", bid, "bill")
    with core.tx(conn):
        old = conn.execute("SELECT name, category_id FROM bills WHERE id=?", (bid,)).fetchone()
        if not _bill_visible(old, visible):
            raise HTTPException(404, BILL_HIDDEN)
        conn.execute("DELETE FROM bills WHERE id=?", (bid,))
        core.refresh_bill_budgets(conn, force=True)
        _log(conn, user, "bill.delete", f"deleted bill {old['name'] if old else 'a bill'}",
             category_id=old["category_id"] if old else None)
    return {"ok": True}


@app.get("/api/bills/due", summary="List bills due in a month", tags=["Bills"])
def bills_due(ym: MonthQuery, user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    return core.bills_due(conn, core.valid_ym(ym), _scope_of(scope))


class BillLog(BaseModel):
    ym: str = Field(max_length=7)
    amount_cents: StrictInt = Field(gt=0, lt=10**10)
    date: str | None = Field(None, max_length=10)
    category_id: StrictId | None = None


@app.post("/api/bills/{bid}/log", summary="Log a bill as paid in a month", tags=["Bills"])
def log_bill(bid: PathId, body: BillLog, request: Request, user=Depends(allow("spend")), conn=Depends(db),
             scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    _exists(conn, "bills", bid, "bill")
    bill = conn.execute("SELECT name, category_id FROM bills WHERE id=?", (bid,)).fetchone()
    if not _bill_visible(bill, visible):
        raise HTTPException(404, BILL_HIDDEN)
    if body.category_id is not None:
        _must_use(visible, body.category_id)
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        m = core.valid_ym(body.ym)
        tx_id = core.log_bill(conn, bid, ym=m, amount_cents=body.amount_cents,
                              date=body.date or None, category_id=body.category_id, user_id=user["id"],
                              visible=visible)
        bill = conn.execute("SELECT name, category_id FROM bills WHERE id=?", (bid,)).fetchone()
        _log(conn, user, "bill.log",
             f"logged bill {bill['name']} for {_money(user, body.amount_cents)} in {core.ym_name(m)}",
             category_id=body.category_id or bill["category_id"])
        return once.done({"id": tx_id})


class BillSkip(BaseModel):
    ym: str = Field(max_length=7)
    skip: bool = True


@app.post("/api/bills/{bid}/skip", summary="Skip a bill for a month", tags=["Bills"])
def skip_bill(bid: PathId, body: BillSkip, user=Depends(allow("manage")), conn=Depends(db),
              scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    ym = core.valid_ym(body.ym)
    _exists(conn, "bills", bid, "bill")
    with core.tx(conn):
        bill = conn.execute("SELECT name, category_id FROM bills WHERE id=?", (bid,)).fetchone()
        if not _bill_visible(bill, visible):
            raise HTTPException(404, BILL_HIDDEN)
        core.require_open(conn, ym)
        if body.skip:
            changed = conn.execute("INSERT OR IGNORE INTO bill_skips(bill_id, ym) VALUES (?,?)", (bid, ym)).rowcount
            summary = f"skipped bill {bill['name']} for {core.ym_name(ym)}"
        else:
            changed = conn.execute("DELETE FROM bill_skips WHERE bill_id=? AND ym=?", (bid, ym)).rowcount
            summary = f"put bill {bill['name']} back on the list for {core.ym_name(ym)}"
        if changed:
            _log(conn, user, "bill.skip", summary)
    return {"ok": True}


class IncomeIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount_cents: StrictInt = Field(ge=0, lt=10**10)
    active: bool = True


@app.get("/api/income", summary="List planned income sources", tags=["Income"])
def income(user=Depends(allow("view")), conn=Depends(db)):
    return [dict(r) for r in conn.execute("SELECT * FROM income ORDER BY id")]


@app.post("/api/income", summary="Add an income source", tags=["Income"])
def add_income(body: IncomeIn, user=Depends(allow("manage")), conn=Depends(db)):
    with core.tx(conn):
        iid = conn.execute("INSERT INTO income(name, amount_cents, active) VALUES (?,?,?)",
                           (body.name, body.amount_cents, int(body.active))).lastrowid
        _log(conn, user, "income.add", f"added income {body.name} of {_money(user, body.amount_cents)}")
    return {"id": iid}


@app.put("/api/income/{iid}", summary="Edit an income source", tags=["Income"])
def edit_income(iid: PathId, body: IncomeIn, user=Depends(allow("manage")), conn=Depends(db)):
    _exists(conn, "income", iid, "income")
    with core.tx(conn):
        old = conn.execute("SELECT * FROM income WHERE id=?", (iid,)).fetchone()
        conn.execute("UPDATE income SET name=?, amount_cents=?, active=? WHERE id=?",
                     (body.name, body.amount_cents, int(body.active), iid))
        new = conn.execute("SELECT * FROM income WHERE id=?", (iid,)).fetchone()
        if _changed(old, new):
            summary = f"renamed income {old['name']} to {body.name}" if old is not None and old["name"] != body.name else f"edited income {body.name}"
            _log(conn, user, "income.edit", summary)
    return {"ok": True}


@app.delete("/api/income/{iid}", summary="Delete an income source", tags=["Income"])
def delete_income(iid: PathId, user=Depends(allow("manage")), conn=Depends(db)):
    _exists(conn, "income", iid, "income")
    with core.tx(conn):
        old = conn.execute("SELECT name FROM income WHERE id=?", (iid,)).fetchone()
        conn.execute("DELETE FROM income WHERE id=?", (iid,))
        _log(conn, user, "income.delete", f"deleted income {old['name'] if old else 'an income source'}")
    return {"ok": True}


# ---------------------------------------------------------------- trackers (tags)

class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["tax", "project"] = "project"
    archived: bool = False


@app.get("/api/tags", summary="List trackers with totals per year", tags=["Trackers"])
def tags_with_totals(user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """Each tag with totals per year. Year = purchase date, else the entry's month.
    A scoped person's totals count only entries in their categories."""
    cond, extra = scope_rules.condition("t.category_id", _scope_of(scope))
    rows = conn.execute(
        f"""SELECT tg.id, tg.name, tg.kind, tg.archived,
                  COALESCE(substr(t.date,1,4), substr(t.ym,1,4), CAST(t.year AS TEXT)) AS yr,
                  sum(t.amount_cents) AS total, count(t.id) AS n,
                  sum(CASE WHEN t.reimbursed THEN t.amount_cents ELSE 0 END) AS reimbursed
           FROM tags tg LEFT JOIN transaction_tags tt ON tt.tag_id = tg.id
           LEFT JOIN transactions t ON t.id = tt.transaction_id AND {cond}
           -- alias must not be "year": SQLite would group by the transactions.year column instead
           GROUP BY tg.id, yr ORDER BY tg.archived, tg.name, yr""", extra).fetchall()
    out = {}
    for r in rows:
        t = out.setdefault(r["id"], {"id": r["id"], "name": r["name"], "kind": r["kind"],
                                     "archived": r["archived"], "years": [], "total": 0, "n": 0})
        if r["n"]:
            t["years"].append({"year": r["yr"] or "No date", "total": r["total"], "n": r["n"],
                               "reimbursed": r["reimbursed"]})
            t["total"] += r["total"]
            t["n"] += r["n"]
    return list(out.values())


def _tag_name(conn, name: str, tid: int | None = None) -> str:
    name = name.strip()
    if not name:
        raise core.BudgetError("Give the tracker a name")
    same = conn.execute("SELECT name FROM tags WHERE lower(name)=lower(?) AND id IS NOT ?", (name, tid)).fetchone()
    if same:
        raise core.BudgetError(f"There's already a tracker called {same[0]}")
    return name


@app.post("/api/tags", summary="Add a tracker", tags=["Trackers"])
def add_tag(body: TagIn, user=Depends(allow("manage")), conn=Depends(db)):
    body.name = _tag_name(conn, body.name)
    with core.tx(conn):
        tid = conn.execute("INSERT INTO tags(name, kind, archived) VALUES (?,?,?)",
                           (body.name.strip(), body.kind, int(body.archived))).lastrowid
        _log(conn, user, "tag.add", f"added tracker {body.name.strip()}")
    return {"id": tid}


@app.put("/api/tags/{tid}", summary="Edit a tracker", tags=["Trackers"])
def edit_tag(tid: PathId, body: TagIn, user=Depends(allow("manage")), conn=Depends(db)):
    if not conn.execute("SELECT 1 FROM tags WHERE id=?", (tid,)).fetchone():
        raise HTTPException(404, "No such tracker")
    body.name = _tag_name(conn, body.name, tid)
    with core.tx(conn):
        old = conn.execute("SELECT * FROM tags WHERE id=?", (tid,)).fetchone()
        conn.execute("UPDATE tags SET name=?, kind=?, archived=? WHERE id=?",
                     (body.name.strip(), body.kind, int(body.archived), tid))
        new = conn.execute("SELECT * FROM tags WHERE id=?", (tid,)).fetchone()
        if _changed(old, new):
            parts = []
            if old is not None and old["name"] != body.name:
                parts.append(f"renamed tracker {old['name']} to {body.name}")
            if old is not None and bool(old["archived"]) != bool(body.archived):
                parts.append(("retired tracker " if body.archived else "brought back tracker ") + body.name)
            if not parts:
                parts.append(f"edited tracker {body.name}")
            _log(conn, user, "tag.edit", "; ".join(parts))
    return {"ok": True}


@app.delete("/api/tags/{tid}", summary="Delete a tracker and its unshared tracking records", tags=["Trackers"])
def delete_tag(tid: PathId, user=Depends(allow("delete")), conn=Depends(db), aconn=Depends(acct),
        body: Annotated[StepUp | None, Body()] = None):
    """Delete a tracker. Envelope entries just lose the tag; tracking-only records that
    belong to no other tracker are deleted too (they'd count toward nothing otherwise).
    Records have no month, so closed months never block this."""
    _step_up_if_needed(aconn, user, "delete", body)
    with core.tx(conn):
        tag = conn.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
        if tag is None:
            raise HTTPException(404)
        orphan = """SELECT t.id FROM transactions t JOIN transaction_tags tt ON tt.transaction_id = t.id
                    WHERE tt.tag_id = ? AND t.kind = 'record'
                      AND NOT EXISTS (SELECT 1 FROM transaction_tags o WHERE o.transaction_id = t.id AND o.tag_id != ?)"""
        ids = [r[0] for r in conn.execute(orphan, (tid, tid))]
        conn.execute("DELETE FROM transaction_tags WHERE tag_id=?", (tid,))
        conn.executemany("DELETE FROM transactions WHERE id=? AND kind='record'", [(i,) for i in ids])
        conn.execute("DELETE FROM tags WHERE id=?", (tid,))
        _log(conn, user, "tag.delete", f"deleted tracker {tag['name']}")
    return {"ok": True, "records_deleted": len(ids)}


# ---------------------------------------------------------------- side-rail tags (sets of categories)

CATEGORY_TAG_ICONS = ("letter", "coins", "house", "pouch", "scroll", "shield", "chest")
MAX_CATEGORY_TAGS = 40


class CategoryTagIn(BaseModel):
    name: str = Field(max_length=40)
    icon: Literal[CATEGORY_TAG_ICONS] = "letter"
    category_ids: list[StrictId] = Field(default_factory=list, max_length=500)


def _category_tag_check(conn, body: CategoryTagIn, tid: int | None = None, visible=None) -> tuple[str, list[int]]:
    name = " ".join(body.name.split())
    if not name:
        raise core.BudgetError("Give the tag a name")
    same = conn.execute("SELECT name FROM category_tags WHERE lower(name)=lower(?) AND id IS NOT ?", (name, tid)).fetchone()
    if same:
        raise core.BudgetError(f"There's already a tag called {same[0]}")
    ids = sorted(set(body.category_ids))
    if ids:
        found = {r[0] for r in conn.execute(f"SELECT id FROM categories WHERE id IN ({','.join('?' * len(ids))})", ids)}
        if len(found) != len(ids):
            raise core.BudgetError("One of those categories doesn't exist any more. Reload and try again.")
        for cid in ids:
            _must_use(visible, cid)
    return name, ids


def _category_tag_visible(conn, tid: int, visible) -> bool:
    """A scoped person may only touch a side-rail tag whose categories are all theirs."""
    if visible is None:
        return True
    ids = [r[0] for r in conn.execute("SELECT category_id FROM category_tag_members WHERE tag_id=?", (tid,))]
    return bool(ids) and all(cid in visible for cid in ids)


@app.post("/api/category-tags", summary="Create a category tag from chosen categories", tags=["Trackers"])
def add_category_tag(body: CategoryTagIn, user=Depends(allow("manage")), conn=Depends(db),
                     scope=Depends(visible_scope)):
    name, ids = _category_tag_check(conn, body, visible=_scope_of(scope))
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM category_tags").fetchone()[0] >= MAX_CATEGORY_TAGS:
            raise core.BudgetError(f"That's the most tags there can be ({MAX_CATEGORY_TAGS}). Delete one first.")
        sort = conn.execute("SELECT COALESCE(max(sort), 0) + 1 FROM category_tags").fetchone()[0]
        tid = conn.execute("INSERT INTO category_tags(name, icon, sort) VALUES (?,?,?)", (name, body.icon, sort)).lastrowid
        conn.executemany("INSERT INTO category_tag_members(tag_id, category_id) VALUES (?,?)", [(tid, c) for c in ids])
        _log(conn, user, "category_tag.add", f"added category tag {name}")
    return {"id": tid}


@app.put("/api/category-tags/{tid}", summary="Edit a category tag", tags=["Trackers"])
def edit_category_tag(tid: PathId, body: CategoryTagIn, user=Depends(allow("manage")), conn=Depends(db),
                      scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    if not conn.execute("SELECT 1 FROM category_tags WHERE id=?", (tid,)).fetchone() or not _category_tag_visible(conn, tid, visible):
        raise HTTPException(404, "That tag was deleted. Reload to see the current ones.")
    name, ids = _category_tag_check(conn, body, tid, visible)
    with core.tx(conn):
        old = conn.execute("SELECT * FROM category_tags WHERE id=?", (tid,)).fetchone()
        old_members = sorted(r[0] for r in conn.execute(
            "SELECT category_id FROM category_tag_members WHERE tag_id=?", (tid,)))
        conn.execute("UPDATE category_tags SET name=?, icon=? WHERE id=?", (name, body.icon, tid))
        conn.execute("DELETE FROM category_tag_members WHERE tag_id=?", (tid,))
        conn.executemany("INSERT INTO category_tag_members(tag_id, category_id) VALUES (?,?)", [(tid, c) for c in ids])
        new = conn.execute("SELECT * FROM category_tags WHERE id=?", (tid,)).fetchone()
        if _changed(old, new) or old_members != ids:
            summary = f"renamed category tag {old['name']} to {name}" if old is not None and old["name"] != name else f"edited category tag {name}"
            _log(conn, user, "category_tag.edit", summary)
    return {"ok": True}


@app.delete("/api/category-tags/{tid}", summary="Delete a category tag; its categories are untouched", tags=["Trackers"])
def delete_category_tag(tid: PathId, user=Depends(allow("manage")), conn=Depends(db), scope=Depends(visible_scope)):
    """Only the tag goes; its categories and their money are untouched."""
    visible = _scope_of(scope)
    with core.tx(conn):
        old = conn.execute("SELECT name FROM category_tags WHERE id=?", (tid,)).fetchone()
        if old is None or not _category_tag_visible(conn, tid, visible) or not conn.execute("DELETE FROM category_tags WHERE id=?", (tid,)).rowcount:
            raise HTTPException(404, "That tag was already deleted.")
        _log(conn, user, "category_tag.delete", f"deleted category tag {old['name']}")
    return {"ok": True}


def _cell(v):
    """Spreadsheet apps run cells starting with = + - @ as formulas; a description like
    '=HYPERLINK(...)' must stay text when someone opens the export."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def _csv_response(rows, name):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "month", "category", "description", "amount", "kind", "notes", "type", "reimbursed", "entered_by", "emergency_fund"])
    for r in rows:
        w.writerow([r["date"] or "", r["ym"] or "", _cell(r["category"]), _cell(r["description"]), f"{r['amount_cents'] / 100:.2f}",
                    r["kind"], _cell(r["notes"]), r["intent"] or "", "yes" if r["reimbursed"] else "", _cell(r["entered_by_name"]),
                    ("to" if r["kind"] == "spend" else "from" if r["kind"] == "add" else "") if r["fund"] else ""])
    # no-store: the file is a household's spending history, so no browser or proxy cache keeps a copy.
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": _attachment(name), "Cache-Control": "no-store"})


def _attachment(name: str) -> str:
    """A Content-Disposition value for any file name (SEC-005). HTTP headers are latin-1, so a
    name like "家 tax.csv" used to raise UnicodeEncodeError (a 500). RFC 6266 section 4.3 says to
    send both: `filename=` with a plain ASCII stand-in for old clients, then `filename*=` in the
    RFC 8187 form (UTF-8, percent-encoded; RFC 8187 replaced RFC 5987), which every current
    browser prefers. Starlette's FileResponse does the same."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    # NFKD splits "é" into "e" + an accent, so French and German names keep their letters.
    folded = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    folded = re.sub(r"[^A-Za-z0-9_-]+", "-", folded).strip("-") or "export"
    fallback = f"{folded}.{ext}" if ext else folded
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


_YEAR_RE = re.compile(r"\d{4}", re.ASCII)


def _file_stem(name: str) -> str:
    """A tracker name as a file name: letters, digits and emoji in any script; no dots, slashes,
    quotes, control or zero-width characters, so "../../etc/passwd" is just "etcpasswd"."""
    def kept(ch: str) -> bool:
        # Mn/Mc/Me are the vowel signs and accents of Devanagari, Thai, Arabic and decomposed Latin;
        # dropping them changes the word. U+FE0F picks the colour form of an emoji.
        return (ch.isalnum() or ch in " -_\ufe0f"
                or unicodedata.category(ch) in ("So", "Mn", "Mc", "Me"))

    out = []
    for i, ch in enumerate(name):
        if kept(ch):
            out.append(ch)
        elif ch == "\u200d" and 0 < i < len(name) - 1 and all(kept(c) and not c.isspace() for c in (name[i - 1], name[i + 1])):
            # Zero-width joiner holds a family or profession emoji together. It stays only between
            # two kept characters; anywhere else it is invisible noise. Other Cf (U+202E, U+200B) go.
            out.append(ch)
    stem = "-".join("".join(out).split())
    # A name made only of marks (a lone U+0301) has nothing to sit them on, so it is no name at all.
    if not any(c.isalnum() or unicodedata.category(c) == "So" for c in stem):
        return "tracker"
    return stem


# CSV exports ask for the password again (and a 2FA code), like the backup. A stolen session
# cookie could otherwise carry off a household's whole spending history in one request. They are POSTs so
# the password stays in the body (never a URL or a log) and a planted link can't start a download.
class TagExportIn(StepUp):
    # [0-9], not \d: \d also matches Arabic-Indic, Persian and full-width digits, which then
    # break the Latin-1 Content-Disposition header (a 500).
    year: str | None = Field(None, max_length=4, pattern=r"^[0-9]{4}$")


OLD_EXPORT_GET = ("Downloads now ask for your password first. Open Banktab and use the "
                  "Download button on that screen.")


@app.api_route("/api/export.csv", methods=["GET", "HEAD"], include_in_schema=False)
def old_export_link(_perm=Depends(allow("public"))):
    # An old bookmark or a saved link: say what changed instead of a bare "Method Not Allowed". Never the file.
    raise HTTPException(405, OLD_EXPORT_GET, headers={"Allow": "POST"})


@app.api_route("/api/tags/{tid}/export.csv", methods=["GET", "HEAD"], include_in_schema=False)
def old_tag_export_link(tid: PathId, _perm=Depends(allow("public"))):
    raise HTTPException(405, OLD_EXPORT_GET, headers={"Allow": "POST"})


@app.post("/api/tags/{tid}/export.csv", summary="Download the entries with one tracker as CSV", tags=["Export and import"])
def tag_csv(tid: PathId, body: TagExportIn, user=Depends(allow("export")), conn=Depends(acct),
            scope=Depends(visible_scope)):
    _step_up(conn, user, body.password, body.code)
    return _tag_csv(tid, body.year, db(user), _scope_of(scope))


def _tag_csv(tid: int, year: str | None, conn, visible=None):
    """One tracker's entries as CSV, limited to the categories a scoped person may see (export
    is an Owner/Partner action today, so this guards the day that changes)."""
    tag = conn.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
    if tag is None:
        raise HTTPException(404)
    if year and not _YEAR_RE.fullmatch(year):
        raise HTTPException(400, "Pick a year like 2026")
    cond, extra = scope_rules.condition("t.category_id", visible)
    sql = _tx_select(visible) + f" WHERE t.id IN (SELECT transaction_id FROM transaction_tags WHERE tag_id=?) AND {cond}"
    args: list = [tid, *extra]
    if year:
        sql += " AND COALESCE(substr(t.date,1,4), substr(t.ym,1,4), CAST(t.year AS TEXT)) = ?"
        args.append(year)
    rows = _tx_out(conn.execute(sql + " ORDER BY COALESCE(t.date, t.ym)", args).fetchall(), visible)
    return _csv_response(rows, f"{_file_stem(tag['name'])}{'-' + year if year else ''}.csv")


def _export_rows(conn, visible=None):
    """Every entry in scope for the CSV export."""
    cond, extra = scope_rules.condition("t.category_id", visible)
    return _tx_out(conn.execute(_tx_select(visible) + f" WHERE {cond} ORDER BY t.ym, t.sort, t.id", extra).fetchall(), visible)


@app.post("/api/export.csv", summary="Download every entry as CSV", tags=["Export and import"])
def export_all(body: StepUp, user=Depends(allow("export")), conn=Depends(acct), scope=Depends(visible_scope)):
    _step_up(conn, user, body.password, body.code)
    conn = db(user)
    rows = _export_rows(conn, _scope_of(scope))
    return _csv_response(rows, f"budget-export-{clock.household_today(user).isoformat()}.csv")


@app.get("/api/suggestions", summary="Recent descriptions and their usual category for autocomplete", tags=["Budget"])
def suggestions(user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """Recent descriptions with the category they were last used with (for autocomplete)."""
    cond, extra = scope_rules.condition("category_id", _scope_of(scope))
    rows = conn.execute(
        f"""WITH base AS (
               SELECT lower(trim(description)) AS k, trim(description) AS description, category_id, ym, sort, id,
                      abs(amount_cents) AS amt
               FROM transactions WHERE kind IN ('spend','add') AND description != '' AND ym >= ? AND {cond}),
           recent AS (
               SELECT k, description, category_id, count(*) OVER (PARTITION BY k) AS n,
                      row_number() OVER (PARTITION BY k ORDER BY ym DESC, sort DESC, id DESC) AS rn FROM base),
           usual AS (   -- the category used most often with it (the Add form uses the latest; a statement uses this)
               SELECT k, category_id, count(*) AS cn,
                      row_number() OVER (PARTITION BY k ORDER BY count(*) DESC, max(ym) DESC) AS urn
               FROM base GROUP BY k, category_id),
           ord AS (     -- amounts in order, to take the middle one (median spend for this description)
               SELECT k, amt, row_number() OVER (PARTITION BY k ORDER BY amt) AS ar,
                      count(*) OVER (PARTITION BY k) AS ac FROM base),
           amt AS (
               SELECT k,
                      CAST(round(avg(CASE WHEN ar IN ((ac + 1) / 2, (ac + 2) / 2) THEN amt END)) AS INTEGER) AS usual_amount_cents
               FROM ord GROUP BY k),
           fix AS (     -- a bill that's the same every time (>= 3 times, one amount) offers that amount
               SELECT k, CASE WHEN count(DISTINCT amt) = 1 AND count(*) >= 3 THEN max(amt) END AS fixed_amount_cents
               FROM base GROUP BY k)
           SELECT r.description, r.category_id, r.n, u.category_id AS usual_category_id, u.cn AS usual_category_n,
                  a.usual_amount_cents, f.fixed_amount_cents
           FROM recent r JOIN usual u ON u.k = r.k AND u.urn = 1
           JOIN amt a ON a.k = r.k JOIN fix f ON f.k = r.k
           WHERE r.rn = 1 ORDER BY r.n DESC LIMIT 1500""",
        (f"{clock.household_today(user).year - 2}-01", *extra)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/categories/frequent", summary="Categories used most in the last 90 days", tags=["Categories"])
def frequent_categories(user=Depends(allow("view")), conn=Depends(db), scope=Depends(visible_scope)):
    """The categories used most in the last 90 days, per entry kind, for the Add form to show first."""
    since = (clock.household_today(user) - dt.timedelta(days=90)).isoformat()
    cond, extra = scope_rules.condition("t.category_id", _scope_of(scope))
    out = {"spend": [], "add": []}
    for kind in out:
        rows = conn.execute(
            f"""SELECT t.category_id FROM transactions t JOIN categories c ON c.id = t.category_id
               WHERE t.kind = ? AND NOT c.archived AND COALESCE(t.date, t.ym || '-15') >= ? AND {cond}
               GROUP BY t.category_id HAVING count(*) >= 2 ORDER BY count(*) DESC, max(t.id) DESC LIMIT 6""",
            (kind, since, *extra)).fetchall()
        out[kind] = [r[0] for r in rows]
    return out


# ---------------------------------------------------------------- bank CSV import
# The browser reads the CSV and maps its columns; the server checks for entries that are
# already logged and then adds the chosen rows like normal entries (source = 'csv').

class ImportRow(BaseModel):
    date: str = Field(max_length=10)
    description: str = Field("", max_length=200)
    amount_cents: StrictInt = Field(gt=-10**10, lt=10**10)   # + = spending, - = money in


class ImportCheck(BaseModel):
    rows: list[ImportRow] = Field(max_length=5000)


_SPLIT_WINDOW = 11      # later rows looked at per charge: C(11, 1..3) = 231 sums at most


def _merchant(desc: str) -> str:
    """The store, roughly: the first word of the bank's text ("AMAZON MKTPL*2Q8Z" -> "amazon")."""
    w = re.findall(r"[a-z]+", desc.lower())
    w = [x for x in w if x not in ("sq", "tst", "pos", "the", "www", "paypal", "pp")] or w
    key = w[0] if w else ""
    return "amazon" if key in ("amzn", "amazon") else key


@app.post("/api/import/check", summary="Match statement rows against existing entries before importing", tags=["Export and import"])
def import_check(body: ImportCheck, user=Depends(allow("spend")), conn=Depends(db), scope=Depends(visible_scope)):
    """For each row: is something with the same amount, going the same way (spent vs. money in),
    already logged within 4 days of it? (Card purchases often post a day or two after you log them.)
    Entries with no date (from the old sheet) count by month: the row's month, or the next or previous
    month when the row is within 4 days of it (bought on the 31st, logged with the next month).
    Then split charges: two to four rows from the same store, within a week of each other, that add up
    exactly to one entry (an Amazon order charged as $42.17 + $65.30, logged once as $107.47)."""
    # Each logged entry can only account for one row: two $5.00 coffees on the same day in the file,
    # with one already logged, give one "already logged" and one new row, not two duplicates.
    # A scoped person only matches against entries in their categories (never a hidden one).
    scond, sextra = scope_rules.condition("t.category_id", _scope_of(scope))
    out, used = [], []

    def find(cents, lo, hi, near):
        months = sorted({lo.isoformat()[:7], hi.isoformat()[:7]})
        return conn.execute(
            f"""SELECT t.id, t.description, t.date, t.ym, c.name AS category FROM transactions t
               LEFT JOIN categories c ON c.id = t.category_id
               WHERE t.kind IN ('spend','add') AND t.amount_cents = ?
                 AND (COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
                      OR (t.date IS NULL AND t.ym IN ({','.join('?' * len(months))})))
                 AND {scond}
                 {f"AND t.id NOT IN ({','.join('?' * len(used))})" if used else ""}
               ORDER BY (t.date IS NULL AND t.ym != ?),
                        abs(julianday(COALESCE(t.posted_date, t.date, t.ym || '-15')) - julianday(?)), t.id DESC LIMIT 1""",
            (cents, lo.isoformat(), hi.isoformat(), *months, *sextra, *used, near.isoformat()[:7], near.isoformat())).fetchone()

    days, linked_to = [], {}     # entry id -> the row it accounts for
    for i, r in enumerate(body.rows):
        try:
            d = dt.date.fromisoformat(core.valid_date(r.date))   # 0001-01-01 minus 4 days would overflow
        except core.BudgetError:
            days.append(None); out.append({"duplicate_of": None}); continue
        days.append(d)
        m = find(r.amount_cents, d - dt.timedelta(days=4), d + dt.timedelta(days=4), d)
        if m:
            used.append(m["id"]); linked_to[m["id"]] = i
        out.append({"duplicate_of": dict(m) if m else None})

    # Split charges, among the spending rows nothing matched yet. Each row starts a one-week window of
    # later rows from the same store; sums of 2-4 rows in it are looked up among the entries still free.
    free = [i for i, r in enumerate(body.rows)
            if out[i]["duplicate_of"] is None and days[i] and r.amount_cents > 0 and _merchant(r.description)]
    if len(free) >= 2:
        lo = min(days[i] for i in free) - dt.timedelta(days=4)
        hi = max(days[i] for i in free) + dt.timedelta(days=4)
        by_amount = {}
        for e in conn.execute(
                f"""SELECT t.id, t.description, t.date, t.ym, c.name AS category, t.amount_cents,
                           COALESCE(t.posted_date, t.date) AS d FROM transactions t
                    LEFT JOIN categories c ON c.id = t.category_id
                    WHERE t.kind = 'spend' AND (COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
                          OR (t.date IS NULL AND t.ym BETWEEN ? AND ?))
                    AND {scond}
                    {f"AND t.id NOT IN ({','.join('?' * len(used))})" if used else ""}""",
                (lo.isoformat(), hi.isoformat(), lo.isoformat()[:7], hi.isoformat()[:7], *sextra, *used)):
            by_amount.setdefault(e["amount_cents"], []).append(dict(e))

        def pick(total, first, last):
            a, b = first - dt.timedelta(days=4), last + dt.timedelta(days=4)
            months = {a.isoformat()[:7], b.isoformat()[:7]}
            fits = [e for e in by_amount.get(total, ()) if (e["d"] and a.isoformat() <= e["d"] <= b.isoformat())
                    or (e["date"] is None and e["ym"] in months)]
            if not fits:
                return None
            gap = lambda e: (e["date"] is None and e["ym"] != first.isoformat()[:7],
                             abs((dt.date.fromisoformat(e["d"] or e["ym"] + "-15") - first).days), -e["id"])
            best = min(fits, key=gap)
            by_amount[total].remove(best)
            return best

        cents = {i: body.rows[i].amount_cents for i in free}
        stores = {} if by_amount else {None: []}       # nothing logged in range: nothing to split against
        for i in free if by_amount else ():
            stores.setdefault(_merchant(body.rows[i].description), []).append(i)
        for idx in stores.values():
            idx.sort(key=lambda i: days[i])
            taken = set()
            for n in (2, 3, 4):
                for k, anchor in enumerate(idx):
                    if anchor in taken:
                        continue
                    window = []
                    for i in idx[k + 1:]:
                        if (days[i] - days[anchor]).days > 7 or len(window) == _SPLIT_WINDOW:
                            break
                        if i not in taken:
                            window.append(i)
                    for rest in combinations(window, n - 1):
                        group = (anchor, *rest)
                        if taken & set(group):
                            continue
                        total = sum(cents[i] for i in group)
                        if not by_amount.get(total):      # most sums match nothing: skip the date checks
                            continue
                        m = pick(total, days[anchor], max(days[i] for i in group))
                        if m:
                            used.append(m["id"]); taken |= set(group)
                            info = {key: m[key] for key in ("id", "description", "date", "ym", "category")}
                            for i in group:
                                out[i] = {"duplicate_of": {**info, "split_total": total, "split_count": n}}
                            break
    # Near misses: a row nothing matched, and a free entry that's probably the same purchase with an amount
    # typo: the same digits swapped ($22.06 for $22.60), or the same store's name within $1.00. Shown as a
    # hint, so a typo gets fixed rather than the purchase added a second time.
    near_used = set()
    for i, r in enumerate(body.rows):
        if out[i]["duplicate_of"] is not None or not days[i]:
            continue
        d, store = days[i], _merchant(r.description)
        lo, hi = d - dt.timedelta(days=4), d + dt.timedelta(days=4)
        months = sorted({lo.isoformat()[:7], hi.isoformat()[:7]})
        skip = list(set(used) | near_used)
        sign = "> 0" if r.amount_cents > 0 else "< 0"
        cands = conn.execute(
            f"""SELECT t.id, t.description, t.date, t.ym, c.name AS category, t.amount_cents FROM transactions t
               LEFT JOIN categories c ON c.id = t.category_id
               WHERE t.kind IN ('spend','add') AND t.amount_cents {sign} AND t.amount_cents != ?
                 AND abs(t.amount_cents) BETWEEN ? AND ?
                 AND (COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
                      OR (t.date IS NULL AND t.ym IN ({','.join('?' * len(months))})))
                 AND {scond}
                 {f"AND t.id NOT IN ({','.join('?' * len(skip))})" if skip else ""}
               ORDER BY abs(t.amount_cents - ?)""",
            (r.amount_cents, abs(r.amount_cents) // 10, abs(r.amount_cents) * 10, lo.isoformat(), hi.isoformat(),
             *months, *sextra, *skip, r.amount_cents)).fetchall()
        digits = sorted(str(abs(r.amount_cents)))
        for e in cands:
            swapped = sorted(str(abs(e["amount_cents"]))) == digits
            same_store = bool(store) and len(store) >= 3 and store in (e["description"] or "").lower()                 and abs(e["amount_cents"] - r.amount_cents) <= 100
            if swapped or same_store:
                near_used.add(e["id"])
                out[i]["near"] = dict(e)
                break
    # Twins: a row nothing matched, but an entry with that exact amount nearby already accounts for another
    # row (the card has two $22.60 Costco trips, the sheet one line). Say so, so it doesn't look like a miss.
    for i, r in enumerate(body.rows):
        if out[i]["duplicate_of"] is not None or "near" in out[i] or not days[i] or not linked_to:
            continue
        d = days[i]
        lo, hi = d - dt.timedelta(days=4), d + dt.timedelta(days=4)
        months = sorted({lo.isoformat()[:7], hi.isoformat()[:7]})
        ids = list(linked_to)
        twins = conn.execute(
            f"""SELECT t.id, t.description, t.date, t.ym, c.name AS category, t.amount_cents FROM transactions t
               LEFT JOIN categories c ON c.id = t.category_id
               WHERE t.amount_cents = ? AND t.id IN ({','.join('?' * len(ids))})
                 AND (COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
                      OR (t.date IS NULL AND t.ym IN ({','.join('?' * len(months))})))
                 AND {scond}""",
            (r.amount_cents, *ids, lo.isoformat(), hi.isoformat(), *months, *sextra)).fetchall()
        if twins:
            out[i]["twin"] = {**dict(twins[0]), "count": len(twins), "linked_date": body.rows[linked_to[twins[0]["id"]]].date}
    return out


class StatementGap(BaseModel):
    start: str = Field(max_length=10)
    end: str = Field(max_length=10)
    matched_ids: list[StrictId] = Field(default=[], max_length=5000)


@app.post("/api/import/unmatched", summary="List entries in a date range that no statement row matched", tags=["Export and import"])
def import_unmatched(body: StatementGap, user=Depends(allow("spend")), conn=Depends(db),
                     scope=Depends(visible_scope)):
    """The other direction of a statement check: entries logged in Banktab, dated inside the
    statement's range, that no row of the statement matched. Typos and double entries show up
    here (so do cash and other cards, which the page says)."""
    try:
        start, end = dt.date.fromisoformat(core.valid_date(body.start)), dt.date.fromisoformat(core.valid_date(body.end))
    except core.BudgetError:
        raise core.BudgetError("Those statement dates aren't real dates")
    if end < start or (end - start).days > 400:
        raise core.BudgetError("A statement should cover a year or less")
    skip = set(body.matched_ids)
    cond, extra = scope_rules.condition("t.category_id", _scope_of(scope))
    rows = conn.execute(
        f"""SELECT t.id, COALESCE(t.posted_date, t.date) AS date, t.description, t.amount_cents, t.kind, t.ym,
                  c.name AS category, t.source
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.kind IN ('spend', 'add') AND COALESCE(t.posted_date, t.date) BETWEEN ? AND ? AND {cond}
           ORDER BY COALESCE(t.posted_date, t.date) DESC, t.id DESC""",
        (start.isoformat(), end.isoformat(), *extra)).fetchall()
    return [dict(r) for r in rows if r["id"] not in skip]


class ImportCommitRow(ImportRow):
    category_id: StrictId
    ym: str = Field(max_length=7)


class ImportCommit(BaseModel):
    rows: list[ImportCommitRow] = Field(max_length=5000)   # same as a check, so anything reviewed can be added


@app.post("/api/import/commit", summary="Add the checked statement rows as entries, all or nothing", tags=["Export and import"])
def import_commit(body: ImportCommit, request: Request, user=Depends(allow("spend")), conn=Depends(db),
                  scope=Depends(visible_scope)):
    visible = _scope_of(scope)
    for r in body.rows:
        if r.amount_cents != 0:
            _must_use(visible, r.category_id)
    with _Once(request, conn) as once:  # all or nothing, and never twice
        if once.cached is not None:
            return once.cached
        added = 0
        for r in body.rows:
            if r.amount_cents == 0:
                continue
            tid = core.add_entry(conn, ym=core.valid_ym(r.ym), category_id=r.category_id,
                                 amount_cents=abs(r.amount_cents), kind="spend" if r.amount_cents > 0 else "add",
                                 description=r.description, date=r.date, user_id=user["id"], source="csv")
            conn.execute("UPDATE transactions SET posted_date=date WHERE id=?", (tid,))
            added += 1
        _log(conn, user, "entry.import", f"imported {added} entr{'y' if added == 1 else 'ies'} from a statement")
        return once.done({"added": added})


# ---------------------------------------------------------------- AI connector (MCP)

# Read-only access for AI apps to one household's budget: see app/ai.py for the tools. A key is
# made by a person in Settings → Account and only ever reads their own household.
AI_MAX_KEYS = 5
AI_CALLS_PER_MIN = 60
AI_LOG_DAYS = 30
AI_MAX_REQUEST = 64 * 1024


def _ai_cleanup(conn) -> None:
    conn.execute("DELETE FROM ai_log WHERE at < datetime('now', ?)", (f"-{AI_LOG_DAYS} days",))


def _mcp_url(request: Request) -> str:
    return (BASE_URL or str(request.base_url).rstrip("/")) + "/mcp"


def _rpc(id_, result=None, error=None, status=200):
    body = {"jsonrpc": "2.0", "id": id_}
    body.update({"error": error} if error else {"result": result})
    return JSONResponse(body, status_code=status)


@app.api_route("/mcp", methods=["GET", "DELETE", "PUT", "PATCH"], include_in_schema=False)
def mcp_other(_perm=Depends(allow("public"))):
    """Only POST: this server is stateless and never streams, so there's no session to open or close."""
    return JSONResponse({"detail": "Use POST"}, status_code=405, headers={"Allow": "POST"})


@app.post("/mcp", summary="MCP endpoint for AI apps (JSON-RPC over POST with a Bearer key)", tags=["AI access"])
async def mcp(request: Request, _perm=Depends(allow("public"))):
    ip = _ip(request)
    # A web page can't use this: browsers send Origin, and only Banktab's own is accepted (no DNS rebinding).
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in {str(request.base_url).rstrip("/"), BASE_URL}:
        return JSONResponse({"detail": "Not allowed from a web page"}, status_code=403)
    if int(request.headers.get("content-length") or 0) > AI_MAX_REQUEST:
        return JSONResponse({"detail": "Too big"}, status_code=413)
    raw = await request.body()
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_mcp_locked, request, ip, raw)


def _mcp_locked(request: Request, ip: str, raw: bytes):
    with _lock:   # one request at a time, like every other endpoint (see _locked)
        return _mcp_handle(request, ip, raw)


def _mcp_handle(request: Request, ip: str, raw: bytes):
    if _limited(f"ai:{ip}", 20, 300):
        return JSONResponse({"detail": "Too many tries with a wrong key. Wait a few minutes."}, status_code=429)
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    conn = acct(None)
    row = conn.execute("""SELECT k.id, k.user_id, k.household_id, k.name FROM ai_keys k
                          JOIN users u ON u.id = k.user_id AND u.household_id = k.household_id
                          WHERE k.token_hash=? AND u.role IN (%s)""" % ",".join("?" * len(roles.ACTIONS["export"])),
                       (sha(key), *sorted(roles.ACTIONS["export"]))).fetchone() if key else None
    if row is None:
        _hit(f"ai:{ip}")
        return JSONResponse({"detail": "An AI connector key is needed (Settings → Account → AI connector)."},
                            status_code=401, headers={"WWW-Authenticate": 'Bearer realm="Banktab"'})
    if _limited(f"aikey:{row['id']}", AI_CALLS_PER_MIN, 60):
        return JSONResponse({"detail": "Too many lookups this minute. Try again shortly."}, status_code=429)
    try:
        msg = json.loads(raw or b"null")
    except ValueError:
        return _rpc(None, error={"code": -32700, "message": "Parse error"}, status=400)
    if isinstance(msg, list):
        return _rpc(None, error={"code": -32600, "message": "Batches aren't supported; send one message at a time."}, status=400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc(None, error={"code": -32600, "message": "Invalid request"}, status=400)
    if "id" not in msg or "method" not in msg:          # a notification or a response: nothing to answer
        return Response(status_code=202)
    id_, method, params = msg["id"], msg["method"], msg.get("params") or {}
    if not isinstance(params, dict):
        return _rpc(id_, error={"code": -32602, "message": "params must be an object"})
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _rpc(id_, {"protocolVersion": asked if asked in ai.PROTOCOL_VERSIONS else ai.PROTOCOL_VERSIONS[0],
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": ai.SERVER_INFO, "instructions": ai.INSTRUCTIONS})
    if method == "ping":
        return _rpc(id_, {})
    if method == "tools/list":
        return _rpc(id_, {"tools": ai.tool_list()})
    if method != "tools/call":
        return _rpc(id_, error={"code": -32601, "message": f"Method not found: {method}"})
    name, args = params.get("name"), params.get("arguments") or {}
    _hit(f"aikey:{row['id']}")
    user = conn.execute(USER_SQL + " WHERE u.id=?", (row["user_id"],)).fetchone()
    if user is None or user["household_id"] != row["household_id"]:   # moved household: the key no longer applies
        return JSONResponse({"detail": "This key is no longer valid."}, status_code=401)
    user_dict = dict(user)
    hconn = household_conn(row["household_id"], clock.household_today(user_dict))
    visible = scope_rules.resolve(hconn, conn, row["household_id"], user_dict)
    ctx = ai.Ctx(hconn, user_dict, visible)
    try:
        result, err = ai.call(ctx, str(name), args)
    except Exception:
        accounts.log.exception("AI tool %s failed", name)
        result, err = None, "Banktab hit an error looking that up."
    conn.execute("UPDATE ai_keys SET last_used_at=datetime('now') WHERE id=?", (row["id"],))
    conn.execute("INSERT INTO ai_log(key_id, tool, summary, ok) VALUES (?,?,?,?)",
                 (row["id"], str(name)[:60], ai.summarize(str(name), args if isinstance(args, dict) else {}), int(err is None)))
    if err is not None:
        return _rpc(id_, ai.error_content(err))
    return _rpc(id_, ai.result_content(result))


class AIKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    password: str | None = Field(None, max_length=200)
    code: str | None = Field(None, max_length=40)


def _ai_keys_out(conn, user) -> list[dict]:
    rows = conn.execute(
        """SELECT k.id, k.name, k.created_at, k.last_used_at,
                  (SELECT count(*) FROM ai_log l WHERE l.key_id = k.id AND l.at >= datetime('now', '-7 days')) AS week
           FROM ai_keys k WHERE k.user_id=? ORDER BY k.id""", (user["id"],)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/ai-keys", summary="List your AI access keys and recent activity", tags=["AI access"])
def ai_keys(request: Request, user=Depends(allow("export")), conn=Depends(acct)):
    _ai_cleanup(conn)
    activity = conn.execute(
        """SELECT l.at, l.tool, l.summary, l.ok, k.name AS key_name FROM ai_log l JOIN ai_keys k ON k.id = l.key_id
           WHERE k.user_id=? ORDER BY l.id DESC LIMIT 100""", (user["id"],)).fetchall()
    return {"keys": _ai_keys_out(conn, user), "activity": [dict(r) for r in activity], "url": _mcp_url(request),
            "max_keys": AI_MAX_KEYS, "log_days": AI_LOG_DAYS}


@app.post("/api/ai-keys", summary="Create an AI access key; the key is shown only once", tags=["AI access"])
def ai_key_create(body: AIKeyIn, request: Request, user=Depends(allow("export")), conn=Depends(acct)):
    _step_up(conn, user, body.password, body.code)
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Give the key a name, like the app you'll use it in")
    if conn.execute("SELECT count(*) FROM ai_keys WHERE user_id=?", (user["id"],)).fetchone()[0] >= AI_MAX_KEYS:
        raise HTTPException(400, f"You can have up to {AI_MAX_KEYS} keys. Revoke one you no longer use first.")
    key = "btai_" + secrets.token_urlsafe(24)
    kid = conn.execute("INSERT INTO ai_keys(token_hash, user_id, household_id, name) VALUES (?,?,?,?)",
                       (sha(key), user["id"], user["household_id"], name)).lastrowid
    return {"id": kid, "name": name, "key": key, "url": _mcp_url(request)}


@app.delete("/api/ai-keys/{kid}", summary="Revoke one of your AI access keys", tags=["AI access"])
def ai_key_revoke(kid: PathId, user=Depends(allow("export")), conn=Depends(acct)):
    if not conn.execute("DELETE FROM ai_keys WHERE id=? AND user_id=?", (kid, user["id"])).rowcount:
        raise HTTPException(404, "That key isn't there any more.")
    return {"ok": True}


# ---------------------------------------------------------------- debug mode

# One person records one flow to help track down a problem: the screens they open, what they tap,
# what each save sent and got back, and any errors, plus notes where something looked wrong. Only
# their own sessions are visible to them; the steps live in <data>/debug/<id>.jsonl on this server,
# are never in backups, and are deleted 7 days after the session starts. Secrets are scrubbed here
# as well as in the browser, so a client that forgets can't store a password.
DEBUG_HOURS, DEBUG_MAX_HOURS, DEBUG_KEEP_DAYS = 1, 4, 7
# Recordings take disk and memory, so a hostile or buggy client can't start them without end.
DEBUG_ACTIVE_USER, DEBUG_ACTIVE_HOUSEHOLD, DEBUG_STARTS_PER_HOUR = 1, 3, 10
DEBUG_MAX_FILE = 5 * 1024 * 1024
DEBUG_MAX_BATCH = 256 * 1024
DEBUG_KINDS = {"start", "screen", "tap", "change", "api", "toast", "error", "note", "stop", "info"}
_SECRET_KEY = re.compile(r"pass|totp|recovery|token|secret|cookie|authori|^(code|key|otp|current|new)$", re.I)
_PRIVATE_PATHS = ("/api/login", "/api/signup", "/api/forgot", "/api/reset", "/api/join",
                  "/api/account/password", "/api/account/2fa")
_DEBUG_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _debug_dir() -> Path:
    return DATA_DIR / "debug"


def _utc(delta_s: float = 0) -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=delta_s)).strftime("%Y-%m-%d %H:%M:%S")


def _scrub(v, depth=0):
    """Copy of an event with secret-looking fields blanked and long text cut."""
    if depth > 6:
        return "…"
    if isinstance(v, dict):
        return {str(k)[:60]: ("•••" if _SECRET_KEY.search(str(k)) else _scrub(x, depth + 1)) for k, x in list(v.items())[:60]}
    if isinstance(v, list):
        return [_scrub(x, depth + 1) for x in v[:200]]
    if isinstance(v, str):
        return v[:20000]
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return str(v)[:200]


def _debug_cleanup(conn) -> None:
    """Delete sessions older than DEBUG_KEEP_DAYS, and step files with no session (a deleted login)."""
    old = [r[0] for r in conn.execute("SELECT id FROM debug_sessions WHERE started_at < datetime('now', ?)",
                                      (f"-{DEBUG_KEEP_DAYS} days",))]
    conn.execute("DELETE FROM debug_sessions WHERE started_at < datetime('now', ?)", (f"-{DEBUG_KEEP_DAYS} days",))
    d = _debug_dir()
    if d.is_dir():
        keep = {r[0] for r in conn.execute("SELECT id FROM debug_sessions")}
        for f in d.glob("*.jsonl"):
            if f.stem not in keep or f.stem in old:
                f.unlink(missing_ok=True)


def _debug_row(r) -> dict:
    out = {k: r[k] for k in ("id", "device", "started_at", "ends_at", "ended_at", "steps", "notes")}
    out["active"] = r["ended_at"] is None and r["ends_at"] > _utc()
    out["left_s"] = max(0, int((dt.datetime.fromisoformat(r["ends_at"]) - dt.datetime.fromisoformat(_utc())).total_seconds())) if out["active"] else 0
    return out


def _own_session(conn, user, sid: str):
    r = conn.execute("SELECT * FROM debug_sessions WHERE id=? AND user_id=?", (sid, user["id"])).fetchone() if _DEBUG_ID.match(sid) else None
    if r is None:
        raise HTTPException(404, "That debug session isn't there any more.")
    return r


def _debug_append(sid: str, events: list[dict]) -> int:
    d = _debug_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events).encode("utf-8")
    with open(d / f"{sid}.jsonl", "ab") as f:
        f.write(data)
    return len(data)


class DebugStart(BaseModel):
    device: str = Field("", max_length=200)


class DebugEvents(BaseModel):
    events: list[dict] = Field(..., max_length=200)


@app.get("/api/debug", summary="List your debug recordings", tags=["Debug"])
def debug_list(user=Depends(allow("self")), conn=Depends(acct)):
    _debug_cleanup(conn)
    rows = conn.execute("SELECT * FROM debug_sessions WHERE user_id=? ORDER BY started_at DESC, rowid DESC", (user["id"],)).fetchall()
    return {"sessions": [_debug_row(r) for r in rows], "keep_days": DEBUG_KEEP_DAYS}


@app.post("/api/debug/start", summary="Start a debug recording", tags=["Debug"])
def debug_start(body: DebugStart, user=Depends(allow("self")), conn=Depends(acct)):
    """One active recording per person and three per household, and at most ten starts an hour
    per person. A stopped, deleted, full or expired recording frees its place; an orphaned row
    expires at ends_at (no later than four hours after it started) and is deleted after seven days."""
    _debug_cleanup(conn)
    now = _utc()
    key = f"debug-start|{user['id']}"
    if _limited(key, DEBUG_STARTS_PER_HOUR, 3600):
        raise HTTPException(429, f"You've started {DEBUG_STARTS_PER_HOUR} debug recordings in the last hour. Try again later.")
    active = "ended_at IS NULL AND ends_at > ?"
    if conn.execute(f"SELECT 1 FROM debug_sessions WHERE user_id=? AND {active} LIMIT 1",
                    (user["id"], now)).fetchone():
        raise HTTPException(429, "You already have a debug recording running. Turn it off before starting another.")
    running = conn.execute(f"SELECT COUNT(*) FROM debug_sessions WHERE household_id=? AND {active}",
                           (user["household_id"], now)).fetchone()[0]
    if running >= DEBUG_ACTIVE_HOUSEHOLD:
        raise HTTPException(429, f"Your household already has {DEBUG_ACTIVE_HOUSEHOLD} debug recordings running. Turn one off before starting another.")
    _hit(key)
    sid = secrets.token_urlsafe(18)
    device = body.device.strip()
    conn.execute("INSERT INTO debug_sessions(id, user_id, household_id, device, started_at, ends_at) VALUES (?,?,?,?,?,?)",
                 (sid, user["id"], user["household_id"], device, now, _utc(DEBUG_HOURS * 3600)))
    n = _debug_append(sid, [{"k": "start", "at": now, "user": user["username"], "device": device}])
    conn.execute("UPDATE debug_sessions SET bytes=? WHERE id=?", (n, sid))
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.post("/api/debug/{sid}/events", summary="Add events to an active debug recording", tags=["Debug"])
def debug_events(sid: Annotated[str, PathParam(max_length=64)], body: DebugEvents, request: Request, user=Depends(allow("self")), conn=Depends(acct)):
    r = _own_session(conn, user, sid)
    if not _debug_row(r)["active"]:
        raise HTTPException(409, "Debug mode has ended.")
    if int(request.headers.get("content-length") or 0) > DEBUG_MAX_BATCH:
        raise HTTPException(413, "Too much at once.")
    now, out, notes = _utc(), [], 0
    for e in body.events:
        e = _scrub(e)
        k = e.get("k")
        if not isinstance(k, str) or k not in DEBUG_KINDS or k in ("start", "stop"):   # a list can't be hashed
            continue
        if e["k"] == "api" and str(e.get("p", "")).startswith(_PRIVATE_PATHS):
            e.pop("body", None)
        e["at"] = now
        notes += e["k"] == "note"
        out.append(e)
    size = len("".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in out).encode("utf-8"))
    if r["bytes"] + size > DEBUG_MAX_FILE:
        conn.execute("UPDATE debug_sessions SET ended_at=? WHERE id=?", (now, sid))
        _debug_append(sid, [{"k": "stop", "at": now, "why": "full"}])
        raise HTTPException(409, "This debug session is full, so it was turned off. Start a new one if you need to keep going.")
    if out:
        _debug_append(sid, out)
        conn.execute("UPDATE debug_sessions SET steps=steps+?, notes=notes+?, bytes=bytes+? WHERE id=?",
                     (len(out) - notes, notes, size, sid))
    return {"ok": True, "saved": len(out)}


@app.post("/api/debug/{sid}/stop", summary="Stop a debug recording", tags=["Debug"])
def debug_stop(sid: Annotated[str, PathParam(max_length=64)], user=Depends(allow("self")), conn=Depends(acct)):
    r = _own_session(conn, user, sid)
    if _debug_row(r)["active"]:
        now = _utc()
        conn.execute("UPDATE debug_sessions SET ended_at=? WHERE id=?", (now, sid))
        _debug_append(sid, [{"k": "stop", "at": now, "why": "turned off"}])
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.post("/api/debug/{sid}/extend", summary="Extend an active debug recording by an hour", tags=["Debug"])
def debug_extend(sid: Annotated[str, PathParam(max_length=64)], user=Depends(allow("self")), conn=Depends(acct)):
    r = _own_session(conn, user, sid)
    if not _debug_row(r)["active"]:
        raise HTTPException(409, "Debug mode has ended. Turn it on again to start a new session.")
    cap = (dt.datetime.fromisoformat(r["started_at"]) + dt.timedelta(hours=DEBUG_MAX_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    new = min((dt.datetime.fromisoformat(r["ends_at"]) + dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"), cap)
    if new <= r["ends_at"]:
        raise HTTPException(400, f"Debug mode can run for at most {DEBUG_MAX_HOURS} hours at a time. Turn it off and on again for a new session.")
    conn.execute("UPDATE debug_sessions SET ends_at=? WHERE id=?", (new, sid))
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.delete("/api/debug/{sid}", summary="Delete a debug recording", tags=["Debug"])
def debug_delete(sid: Annotated[str, PathParam(max_length=64)], user=Depends(allow("self")), conn=Depends(acct)):
    _own_session(conn, user, sid)
    conn.execute("DELETE FROM debug_sessions WHERE id=?", (sid,))
    (_debug_dir() / f"{sid}.jsonl").unlink(missing_ok=True)
    return {"ok": True}


# ---------------------------------------------------------------- front end

@app.get("/api/me", summary="The signed-in user's own details", tags=["Account"])
def me(user=Depends(allow("self"))):
    return user


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/sw.js", include_in_schema=False)
def service_worker(_perm=Depends(allow("public"))):
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest(_perm=Depends(allow("public"))):
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


# Paths FastAPI's built-in documentation would live at. They stay off in the live app: the SPA
# fallback serves the app shell for unknown paths, so without this they would answer 200.
DOCS_OFF = frozenset({"docs", "redoc", "openapi.json", "docs/oauth2-redirect"})


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str, _perm=Depends(allow("public"))):
    if path.startswith("api/") or path.rstrip("/") in DOCS_OFF:
        raise HTTPException(404)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
