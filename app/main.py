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

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field, StrictBool, StrictInt

from . import accounts, ai, cards, core, totp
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


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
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


def household_conn(hid: int):
    conn = _households.get(hid)
    if conn is None:
        conn = _households[hid] = accounts.open_household(DATA_DIR, hid)
    _roll_months(hid, conn)
    return conn


def _roll_months(hid: int, conn) -> None:
    """Create this calendar month (and any skipped ones) once per household per month.

    This used to run inside every GET /api/state, so each page view opened a write
    transaction. Now it runs when a household is first opened and on the first request after
    the month changes; every other read is read-only. Requests are serialised by _lock, so two
    tabs loading at midnight still create the month once (and INSERT OR IGNORE backs that up).
    The cache is keyed on the connection object too, so a reopened or replaced database is
    checked again."""
    ym = core.ym_of(dt.date.today())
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
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    uid, issued, mac = int(parts[0]), int(parts[1]), parts[2]
    if uid != row["id"] or not 0 <= time.time() - issued <= DEVICE_DAYS * 86400:
        return None
    if not hmac.compare_digest(mac, _device_mac(uid, issued, row["password_hash"])):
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
                     h.buffer_cents, h.fund_cents, h.fund_as_of, h.fund_set_at, h.fund_category_id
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


def owner(user=Depends(current_user)):
    if user["role"] != "owner":
        raise HTTPException(403, "Only the household owner can do that.")
    return user


def db(user=Depends(current_user)):
    """The logged-in user's household budget. Nothing else is reachable from here."""
    conn = household_conn(user["household_id"])
    key = (user["id"], user["display_name"])
    if key not in _synced:
        accounts.sync_member(conn, user)
        _synced.add(key)
    return conn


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


# ---------------------------------------------------------------- log in / out

class Login(BaseModel):
    username: str = Field(max_length=254)   # username or email
    password: str = Field(max_length=200)


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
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


@app.post("/api/login/2fa")
def login_second_step(body: SecondStep, request: Request, response: Response, conn=Depends(acct)):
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


@app.post("/api/logout")
def logout(request: Request, response: Response, user=Depends(current_user), conn=Depends(acct)):
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/config")
def config(conn=Depends(acct)):
    """Public: what the login screen should offer."""
    return {"signup": SIGNUP_OPEN, "email": accounts.email_enabled(), "first_run": _setup_code is not None,
            "version": VERSION, "source": SOURCE_URL}


@app.get("/api/health")
def health(conn=Depends(acct)):
    conn.execute("SELECT 1").fetchone()
    return {"ok": True, "version": VERSION}


@app.get("/api/display/summary")
def display_summary(request: Request, conn=Depends(acct)):
    """Read-only month totals for a wall display, authorized by a display key (tools/manage.py).
    Returns totals and the names of over-budget categories only: no transactions, notes or people."""
    ip = _ip(request)
    if _limited(f"display:{ip}", 30, 300):
        raise HTTPException(429, "Too many requests")
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    row = conn.execute("SELECT household_id FROM display_keys WHERE token_hash=?", (sha(key),)).fetchone() if key else None
    if row is None:
        _hit(f"display:{ip}")
        raise HTTPException(401, "Display key required")
    conn.execute("UPDATE display_keys SET last_used_at=datetime('now') WHERE token_hash=?", (sha(key),))
    hconn = household_conn(row["household_id"])
    today = dt.date.today()
    ym = core.ym_of(today)  # household_conn has already created this month
    s = core.month_summary(hconn, ym)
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
    name: str = Field(min_length=1, max_length=60)
    login: str = Field(min_length=2, max_length=254)   # an email address or a plain username
    password: str = Field(max_length=200)
    household: str = Field("", max_length=60)


@app.post("/api/first-run")
def first_run(body: FirstRunIn, request: Request, response: Response, conn=Depends(acct)):
    """Create the very first account on a new install (needs the code from the server log)."""
    global _setup_code
    _require_header(request)
    if _setup_code is None:
        raise HTTPException(403, "This server is already set up. Log in instead.")
    if _limited(f"first-run|{_ip(request)}", 10, 3600):
        raise HTTPException(429, "Too many tries. Try again later.")
    if not secrets.compare_digest(body.code.strip().upper().replace(" ", ""), _setup_code):
        _hit(f"first-run|{_ip(request)}")
        raise accounts.AccountError("That setup code isn't right. It's printed in the server log.")
    login = body.login.strip()
    email = accounts.clean_email(login) if "@" in login else None
    if not email and not all(c.isalnum() or c in "._-" for c in login):
        raise accounts.AccountError("Usernames can use letters, numbers, dots, dashes and underscores.")
    accounts.check_new_password(body.password)
    with core.tx(conn):
        # An existing household nobody can log in to (e.g. moved over from the old version) gets this owner.
        orphan = conn.execute("""SELECT id FROM households h WHERE NOT EXISTS
                                 (SELECT 1 FROM users u WHERE u.household_id = h.id) ORDER BY id LIMIT 1""").fetchone()
        hid = orphan["id"] if orphan else accounts.create_household(conn, DATA_DIR, body.household.strip() or "Our budget")
        uid = conn.execute(
            """INSERT INTO users(username, email, email_verified_at, display_name, password_hash, household_id, role, theme, accent)
               VALUES (?,?,?,?,?,?,'owner',?,?)""",
            (login, email, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if email else None,
             body.name.strip(), hash_password(body.password), hid, accounts.DEFAULT_THEME, accounts.DEFAULT_ACCENT)).lastrowid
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
    name: str = Field(min_length=1, max_length=60)
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    household: str = Field("", max_length=60)
    website: str = Field("", max_length=200)  # honeypot: people leave it empty, form-filling bots don't


def _new_user(conn, *, name, email, password, household_id, role, verified: bool, require_verify: bool | None = None) -> int:
    accounts.check_new_password(password)
    if conn.execute("SELECT 1 FROM users WHERE username=? OR email=?", (email, email)).fetchone():
        raise accounts.AccountError("There's already an account with that email. Try logging in or resetting your password.")
    return conn.execute(
        """INSERT INTO users(username, email, email_verified_at, verify_required, display_name, password_hash, household_id, role,
                            theme, accent)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (email, email, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if verified else None,
         int(not verified if require_verify is None else require_verify), name.strip(), hash_password(password), household_id, role,
         accounts.DEFAULT_THEME, accounts.DEFAULT_ACCENT)).lastrowid


@app.post("/api/signup")
def signup(body: SignupIn, request: Request, conn=Depends(acct)):
    _require_header(request)
    if not SIGNUP_OPEN:
        raise HTTPException(403, "Sign-ups are closed. Ask someone for an invite.")
    if body.website:
        return {"ok": True}  # quietly ignore bots
    if _limited(f"signup|{_ip(request)}", 5, 3600):
        raise HTTPException(429, "Too many sign-ups from here. Try again later.")
    email = accounts.clean_email(body.email)
    with core.tx(conn):
        _purge_unconfirmed(conn)
    if conn.execute("SELECT count(*) FROM households").fetchone()[0] >= MAX_HOUSEHOLDS:
        raise HTTPException(403, "Sign-ups are full right now. Ask for an invite.")
    _hit(f"signup|{_ip(request)}")
    with core.tx(conn):
        accounts.check_new_password(body.password)
        if conn.execute("SELECT 1 FROM users WHERE username=? OR email=?", (email, email)).fetchone():
            raise accounts.AccountError("There's already an account with that email. Try logging in or resetting your password.")
        hid = accounts.create_household(conn, DATA_DIR, body.household.strip() or f"{body.name.strip()}'s budget")
        uid = _new_user(conn, name=body.name, email=email, password=body.password, household_id=hid, role="owner", verified=False)
        _send_verify(conn, request, uid, email)
    return {"ok": True, "verify": True}


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


@app.post("/api/verify")
def verify(body: TokenIn, request: Request, response: Response, conn=Depends(acct)):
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


@app.post("/api/forgot")
def forgot(body: EmailIn, request: Request, conn=Depends(acct)):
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


@app.post("/api/reset")
def reset(body: ResetIn, request: Request, response: Response, conn=Depends(acct)):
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

@app.get("/api/invite")
def invite_info(token: Annotated[str, Query(max_length=200)], conn=Depends(acct)):
    t = accounts.peek_token(conn, token, "invite")
    h = conn.execute("SELECT name FROM households WHERE id=?", (t["household_id"],)).fetchone()
    by = conn.execute("SELECT display_name FROM users WHERE id=?", (t["created_by"],)).fetchone()
    return {"household": h["name"], "email": t["email"] or "", "invited_by": by["display_name"] if by else ""}


class JoinIn(BaseModel):
    token: str = Field(max_length=200)
    name: str = Field(min_length=1, max_length=60)
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


@app.post("/api/join")
def join(body: JoinIn, request: Request, response: Response, conn=Depends(acct)):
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
                        household_id=t["household_id"], role="member", verified=verified,
                        require_verify=False if trust_link else None)
        if verified or trust_link:
            _start_session(conn, uid, response, request)
        else:
            _send_verify(conn, request, uid, email)
    return {"ok": True, "verify": not (verified or trust_link)}


# ---------------------------------------------------------------- household & account settings

@app.get("/api/household")
def household(user=Depends(current_user), conn=Depends(acct)):
    members = [dict(r) for r in conn.execute(
        "SELECT id, display_name, email, role, created_at FROM users WHERE household_id=? ORDER BY id", (user["household_id"],))]
    invites = [dict(r) for r in conn.execute(
        """SELECT rowid AS id, email, created_at, expires_at FROM tokens
           WHERE kind='invite' AND household_id=? AND used_at IS NULL AND expires_at > datetime('now') ORDER BY created_at""",
        (user["household_id"],))] if user["role"] == "owner" else []
    return {"id": user["household_id"], "name": user["household_name"], "role": user["role"],
            "members": members, "invites": invites}


# ISO 4217 currencies whose minor unit is not 2 (0, 3 or 4 decimals), plus the funds/metals codes that have
# none. Banktab stores whole cents, so these would show 100x too small or large. See docs/DECISIONS/0001.
# Source: SIX list-one.xml (ISO 4217 maintenance agency), published 2026-09-17.
NOT_TWO_DECIMALS = frozenset(
    "BHD BIF CLF CLP DJF GNF IQD ISK JOD JPY KMF KRW KWD LYD OMR PYG RWF TND UGX UYI UYW VND VUV XAF XOF XPF "
    "XAG XAU XBA XBB XBC XBD XDR XPD XPT XSU XTS XUA XXX".split())


class HouseholdPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    currency: str | None = Field(None, max_length=3, pattern=r"^[A-Z]{3}$")
    buffer_cents: StrictInt | None = Field(None, ge=0, lt=10**10)   # 0 turns the buffer nudge off


@app.patch("/api/household")
def rename_household(body: HouseholdPatch, user=Depends(owner), conn=Depends(acct)):
    if body.name:
        conn.execute("UPDATE households SET name=? WHERE id=?", (body.name.strip(), user["household_id"]))
    if body.currency:
        if body.currency in NOT_TWO_DECIMALS:
            raise HTTPException(422, f"{body.currency} isn't supported yet: Banktab stores money in hundredths, "
                                "and this currency doesn't use two decimal places.")
        conn.execute("UPDATE households SET currency=? WHERE id=?", (body.currency, user["household_id"]))
    if "buffer_cents" in body.model_fields_set:
        conn.execute("UPDATE households SET buffer_cents=? WHERE id=?", (body.buffer_cents or None, user["household_id"]))
    return {"ok": True}


class FundPatch(BaseModel):
    fund_cents: StrictInt | None = Field(..., ge=0, lt=10**10)   # null clears it


@app.patch("/api/household/fund")
def set_fund(body: FundPatch, user=Depends(current_user), conn=Depends(acct)):
    """The emergency fund balance kept outside the budget (e.g. a savings account). Any member
    can update it; it only feeds the Emergency fund page and never touches the budget.
    fund_set_at (UTC) is when it was typed in: transfers logged after it adjust the estimate."""
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    as_of, set_at = (None, None) if body.fund_cents is None else (dt.date.today().isoformat(), now)
    conn.execute("UPDATE households SET fund_cents=?, fund_as_of=?, fund_set_at=? WHERE id=?",
                 (body.fund_cents, as_of, set_at, user["household_id"]))
    return {"fund_cents": body.fund_cents, "fund_as_of": as_of}


class FundCategory(BaseModel):
    category_id: StrictInt | None = Field(..., ge=0, lt=2**31)   # 0 = no staging bucket; null = the one named "Emergency fund"


@app.patch("/api/household/fund-category")
def set_fund_category(body: FundCategory, user=Depends(current_user), conn=Depends(acct)):
    """Which budget category holds money waiting to go to the emergency fund (the "staging bucket").
    Only changes labels: the budget maths never depends on it. Any member can change it."""
    if body.category_id:
        c = household_conn(user["household_id"]).execute(
            "SELECT archived FROM categories WHERE id=?", (body.category_id,)).fetchone()
        if c is None:
            raise HTTPException(404, "No such category")
        if c["archived"]:
            raise core.BudgetError("That category is retired. Pick one you still use.")
    conn.execute("UPDATE households SET fund_category_id=? WHERE id=?", (body.category_id, user["household_id"]))
    return {"ok": True}


def _fund_category(conn, stored):
    """The staging bucket's category id, or None. Not set yet: a category called "Emergency fund"."""
    if stored == 0:
        return None
    if stored is not None:
        row = conn.execute("SELECT id FROM categories WHERE id=? AND archived=0", (stored,)).fetchone()
        return row["id"] if row else None
    row = conn.execute("SELECT id FROM categories WHERE lower(name)='emergency fund' AND archived=0").fetchone()
    return row["id"] if row else None


@app.get("/api/fund")
def fund(user=Depends(current_user), conn=Depends(db)):
    """The emergency fund estimate: the balance last typed in, plus spends sent to the fund and
    minus adds that came from it, counting only entries logged after that balance was typed in
    (anything earlier is already in it). With no balance entered there's nothing to add to, so
    only the count of logged transfers comes back. Interest isn't known here."""
    entered, set_at = user["fund_cents"], user["fund_set_at"]
    n = conn.execute("SELECT count(*) FROM transactions WHERE fund=1 AND kind IN ('spend','add')").fetchone()[0]
    if entered is None:
        return {"entered": None, "as_of": None, "estimate": None, "transfers": [], "logged": n}
    rows = conn.execute(
        """SELECT t.id, t.ym, t.date, t.description, t.kind, t.amount_cents, c.name AS category
           FROM transactions t JOIN categories c ON c.id = t.category_id
           WHERE t.fund=1 AND t.kind IN ('spend','add') AND t.created_at > ?
           ORDER BY COALESCE(t.date, t.ym || '-01'), t.id""", (set_at or "",)).fetchall()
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


def _vault_check(conn, aconn, user, body: VaultIn, vid: int | None = None) -> str:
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
    if vid is not None:
        old = conn.execute("SELECT valued FROM vaults WHERE id=?", (vid,)).fetchone()
        if old is None:
            raise HTTPException(404, "That vault was deleted. Reload to see the current ones.")
    return name


def _vault_row(conn, vid: int):
    v = conn.execute("SELECT * FROM vaults WHERE id=?", (vid,)).fetchone()
    if v is None:
        raise HTTPException(404, "That vault was deleted. Reload to see the current ones.")
    return dict(v)


@app.post("/api/vaults")
def add_vault(body: VaultIn, user=Depends(current_user), conn=Depends(db), aconn=Depends(acct)):
    name = _vault_check(conn, aconn, user, body)
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM vaults").fetchone()[0] >= V.MAX_VAULTS:
            raise core.BudgetError(f"That's the most vaults there can be ({V.MAX_VAULTS}). Delete one first.")
        sort = conn.execute("SELECT COALESCE(max(sort), 0) + 1 FROM vaults").fetchone()[0]
        vid = conn.execute("""INSERT INTO vaults(name, kind, owner_id, valued, where_note, category_id, sort)
                              VALUES (?,?,?,?,?,?,?)""",
                           (name, body.kind, body.owner_id, body.valued, " ".join(body.where_note.split()), body.category_id, sort)).lastrowid
    return {"id": vid}


@app.put("/api/vaults/{vid}")
def edit_vault(vid: PathId, body: VaultIn, user=Depends(current_user), conn=Depends(db), aconn=Depends(acct)):
    name = _vault_check(conn, aconn, user, body, vid)
    with core.tx(conn):
        old = _vault_row(conn, vid)
        if old["valued"] != body.valued:   # switching how it's valued starts that side fresh
            if body.valued == "typed":
                conn.execute("DELETE FROM vault_holdings WHERE vault_id=?", (vid,))
                conn.execute("DELETE FROM vault_balances WHERE vault_id=? AND typed=0", (vid,))
            else:
                conn.execute("DELETE FROM vault_balances WHERE vault_id=? AND typed=1", (vid,))
        conn.execute("UPDATE vaults SET name=?, kind=?, owner_id=?, valued=?, where_note=?, category_id=? WHERE id=?",
                     (name, body.kind, body.owner_id, body.valued, " ".join(body.where_note.split()), body.category_id, vid))
    return {"ok": True}


@app.delete("/api/vaults/{vid}")
def delete_vault(vid: PathId, user=Depends(current_user), conn=Depends(db)):
    """The vault, its balance history and holdings go. The budget is untouched."""
    with core.tx(conn):
        if not conn.execute("DELETE FROM vaults WHERE id=?", (vid,)).rowcount:
            raise HTTPException(404, "That vault was already deleted.")
    return {"ok": True}


class VaultBalanceIn(BaseModel):
    cents: StrictInt = Field(..., ge=0, lt=10**11)   # debts: the amount owed, as a positive number


@app.post("/api/vaults/{vid}/balance")
def set_vault_balance(vid: PathId, body: VaultBalanceIn, user=Depends(current_user), conn=Depends(db)):
    v = _vault_row(conn, vid)
    if v["valued"] != "typed":
        raise core.BudgetError("This vault is valued by its holdings. Import a positions file to update it.")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("""INSERT INTO vault_balances(vault_id, day, cents, typed, set_at) VALUES (?,?,?,1,?)
                    ON CONFLICT(vault_id, day) DO UPDATE SET cents=excluded.cents, typed=1, set_at=excluded.set_at""",
                 (vid, dt.date.today().isoformat(), body.cents, now))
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


@app.post("/api/vaults/{vid}/positions/preview")
def preview_positions(vid: PathId, body: PositionsIn, user=Depends(current_user), conn=Depends(db)):
    """Read a positions export without saving anything."""
    v = _vault_row(conn, vid)
    if v["valued"] != "holdings":
        raise core.BudgetError("This vault is valued by a balance you type. Switch it to holdings in Edit first.")
    p = _positions(body)
    p["total_cents"] = sum(r["value_cents"] for r in p["rows"])
    return p


@app.post("/api/vaults/{vid}/positions")
def import_positions(vid: PathId, body: PositionsIn, user=Depends(current_user), conn=Depends(db)):
    """Replace the vault's holdings with the file's positions. Only symbols, names, share counts
    and values are kept; the file itself isn't stored."""
    v = _vault_row(conn, vid)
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
        V.snapshot(conn, vid, sum(r["value_cents"] for r in p["rows"]))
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


def _all_vaults(conn, user) -> tuple[list[dict], dict | None]:
    prices = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM prices")}
    vs = [V.value_vault(conn, dict(v), prices) for v in conn.execute("SELECT * FROM vaults ORDER BY sort, id")]
    for v in vs:   # remember today's value of each holdings vault for the history chart
        if v["valued"] == "holdings" and v["value_cents"] is not None:
            V.snapshot(conn, v["id"], v["value_cents"] - v["contrib_cents"])
    f = fund(user, conn)
    ef = None if f["estimate"] is None else {
        "id": "fund", "name": "Emergency fund", "kind": "cash", "owner_id": None, "valued": "typed", "where_note": "",
        "category_id": None, "value_cents": f["estimate"], "day_cents": 0, "as_of": f["as_of"], "contrib_cents": 0, "builtin": True}
    return vs, ef


@app.get("/api/networth")
def networth(owner: Annotated[str, Query(max_length=20)] = "all", user=Depends(current_user), conn=Depends(db), aconn=Depends(acct)):
    """Every vault's value, totals by kind and by person, and history. The Bank isn't included:
    budget money already has a job; it counts here once it lands in a vault."""
    refreshing = _refresh_prices_soon(user["household_id"], conn)
    vs, ef = _all_vaults(conn, user)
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
                     extra_now=ef["value_cents"] if ef and mine(ef) else 0)
    times = [v.get("price_time") for v in vs if v.get("price_time")]
    return {"vaults": rows, "total_cents": sum(v["value_cents"] for v in counted),
            "day_cents": sum(v["day_cents"] for v in counted), "by_kind": by_kind, "by_owner": by_owner,
            "members": [{"id": k, "name": n} for k, n in _members(aconn, user["household_id"]).items()],
            "history": hist, "price_time": max(times) if times else None, "refreshing": refreshing}


@app.get("/api/vaults/{vid}")
def vault_detail(vid: PathId, user=Depends(current_user), conn=Depends(db)):
    v = _vault_row(conn, vid)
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


@app.get("/api/household/backup")
def household_backup(user=Depends(owner)):
    """The whole budget as one SQLite file (a consistent copy, safe while in use)."""
    import tempfile
    from starlette.background import BackgroundTask
    src = household_conn(user["household_id"])
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    dst = __import__("sqlite3").connect(tmp)
    with dst:
        src.backup(dst)
    dst.close()
    safe = "-".join("".join(ch if ch.isalnum() else " " for ch in user["household_name"]).split()) or "budget"
    return FileResponse(tmp, media_type="application/vnd.sqlite3",
                        filename=f"{safe}-{dt.date.today().isoformat()}.db",
                        background=BackgroundTask(lambda: os.path.exists(tmp) and os.unlink(tmp)))


class InviteIn(BaseModel):
    email: str = Field("", max_length=254)


@app.post("/api/household/invites")
def create_invite(body: InviteIn, request: Request, user=Depends(owner), conn=Depends(acct)):
    if _limited(f"invite|{user['id']}", 20, 86400):
        raise HTTPException(429, "That's a lot of invites for one day. Try again tomorrow.")
    _hit(f"invite|{user['id']}")
    email = accounts.clean_email(body.email) if body.email.strip() else None
    token = accounts.make_token(conn, "invite", household_id=user["household_id"], email=email, created_by=user["id"])
    link = _link(request, "join", token)
    if email and accounts.email_enabled():
        accounts.send_email(email, f"{user['display_name']} invited you to {user['household_name']}",
                            f"{user['display_name']} invited you to share their budget, \"{user['household_name']}\".\n\n"
                            f"Create your login here:\n\n{link}\n\nThe link works for 7 days.")
    return {"link": link, "emailed": bool(email and accounts.email_enabled())}


@app.delete("/api/household/invites/{rowid}")
def cancel_invite(rowid: PathId, user=Depends(owner), conn=Depends(acct)):
    conn.execute("DELETE FROM tokens WHERE rowid=? AND kind='invite' AND household_id=?", (rowid, user["household_id"]))
    return {"ok": True}


class MemberPatch(BaseModel):
    role: Literal["owner", "member"]


@app.patch("/api/household/members/{uid}")
def set_role(uid: PathId, body: MemberPatch, user=Depends(owner), conn=Depends(acct)):
    with core.tx(conn):
        m = conn.execute("SELECT id FROM users WHERE id=? AND household_id=?", (uid, user["household_id"])).fetchone()
        if m is None:
            raise HTTPException(404)
        conn.execute("UPDATE users SET role=? WHERE id=?", (body.role, uid))
        if not conn.execute("SELECT 1 FROM users WHERE household_id=? AND role='owner'", (user["household_id"],)).fetchone():
            raise accounts.AccountError("A household needs at least one owner.")
    return {"ok": True}


@app.delete("/api/household/members/{uid}")
def remove_member(uid: PathId, user=Depends(owner), conn=Depends(acct)):
    """Removes the login. Their past entries stay, still labeled with their name."""
    with core.tx(conn):
        if uid == user["id"]:
            raise accounts.AccountError("You can't remove yourself. Make someone else owner first, or delete the household.")
        if conn.execute("DELETE FROM users WHERE id=? AND household_id=?", (uid, user["household_id"])).rowcount == 0:
            raise HTTPException(404)
    return {"ok": True}


class PasswordConfirm(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/household/delete")
def delete_household(body: PasswordConfirm, request: Request, response: Response, user=Depends(owner), conn=Depends(acct)):
    """Permanently deletes the household's budget file and every login in it."""
    if not _pw_ok(user, body.password, conn):
        raise accounts.AccountError("That password isn't right.")
    hid = user["household_id"]
    with core.tx(conn):
        conn.execute("DELETE FROM tokens WHERE household_id=? OR user_id IN (SELECT id FROM users WHERE household_id=?)", (hid, hid))
        conn.execute("DELETE FROM users WHERE household_id=?", (hid,))
        conn.execute("DELETE FROM households WHERE id=?", (hid,))
    close_household(hid)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(accounts.household_path(DATA_DIR, hid)) + suffix)
        if p.exists():
            p.unlink()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


class AccountPatch(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=60)
    email: str | None = Field(None, max_length=254)
    theme: Literal["bank", "paper", "system"] | None = None
    accent: Literal["teal", "blue", "violet", "rose", "amber", "green", "graphite", "gold"] | None = None
    style: Literal["sleek", "stone"] | None = None


@app.patch("/api/account")
def edit_account(body: AccountPatch, request: Request, user=Depends(current_user), conn=Depends(acct)):
    out = {"ok": True}
    if body.theme:
        conn.execute("UPDATE users SET theme=? WHERE id=?", (body.theme, user["id"]))
    if body.accent:
        conn.execute("UPDATE users SET accent=? WHERE id=?", (body.accent, user["id"]))
    if body.style:
        conn.execute("UPDATE users SET style=? WHERE id=?", (body.style, user["id"]))
    if body.display_name:
        conn.execute("UPDATE users SET display_name=? WHERE id=?", (body.display_name.strip(), user["id"]))
        hconn = household_conn(user["household_id"])
        accounts.sync_member(hconn, {**user, "display_name": body.display_name.strip()})
    if body.email is not None and body.email.strip() != (user["email"] or ""):
        email = accounts.clean_email(body.email)
        if conn.execute("SELECT 1 FROM users WHERE (email=? OR username=?) AND id != ?", (email, email, user["id"])).fetchone():
            raise accounts.AccountError("Another account already uses that email.")
        if _limited(f"resend|{user['id']}", 3, 3600):
            raise HTTPException(429, "Too many emails sent. Try again in an hour.")
        _hit(f"resend|{user['id']}")
        _send_verify(conn, request, user["id"], email)  # the address changes once they click the link
        out["verify_sent"] = True
    return out


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


@app.post("/api/account/password")
def change_password(body: PasswordChange, request: Request, user=Depends(current_user), conn=Depends(acct)):
    if not _pw_ok(user, body.current, conn):
        raise accounts.AccountError("Your current password isn't right.")
    accounts.check_new_password(body.new)
    token = request.cookies.get(COOKIE, "")
    with core.tx(conn):
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new), user["id"]))
        # Sign out other devices, keep this one.
        conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash != ?", (user["id"], sha(token)))
    return {"ok": True}


@app.post("/api/account/logout-others")
def logout_others(request: Request, user=Depends(current_user), conn=Depends(acct)):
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


def _pw_ok(user: dict, password: str, conn) -> bool:
    """Password confirm, hashing outside the global lock. The caller holds _lock on entry.

    Attempts for one user run one at a time (the stripe lock), so a double-submit of the right
    password can't be refused because the first copy's attempt hadn't been refunded yet. The
    attempt is counted first and refunded on success. If the password, household or role
    changed while we hashed, the answer is no, so the caller never acts on a stale view."""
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
            return False
        stored = row["password_hash"]
        _hit(k)
        ok = _unlocked_verify(password, stored)
        if ok:
            fresh = conn.execute("SELECT password_hash, household_id, role FROM users WHERE id=?",
                                 (user_id,)).fetchone()
            ok = (fresh is not None and fresh["password_hash"] == stored
                  and fresh["household_id"] == user["household_id"] and fresh["role"] == user["role"])
        if ok and _hits.get(k):
            _hits[k].pop()
        return ok
    finally:
        stripe.release()


def _confirm_password(conn, user, password: str) -> None:
    if not _pw_ok(user, password, conn):
        raise accounts.AccountError("Your password isn't right.")


def _confirm_code(conn, user, code: str) -> None:
    if _limited(f"2fa|{user['id']}", 10, 900):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    with core.tx(conn):
        kind = _check_second_factor(conn, user["id"], code)
    if kind is None:
        _hit(f"2fa|{user['id']}")
        raise accounts.AccountError("That code isn't right. Use the newest code from your app, or a recovery code.")


@app.get("/api/account/2fa")
def twofa_status(user=Depends(current_user), conn=Depends(acct)):
    return {"on": bool(user["totp_on_at"]), "since": user["totp_on_at"],
            "recovery_left": _recovery_left(conn, user["id"]) if user["totp_on_at"] else 0}


@app.post("/api/account/2fa/start")
def twofa_start(body: PasswordOnly, user=Depends(current_user), conn=Depends(acct)):
    """Step 1 of turning it on: a fresh secret to scan. Nothing changes until it's confirmed."""
    if user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is already on.")
    _confirm_password(conn, user, body.password)
    secret = totp.new_secret()
    conn.execute("UPDATE users SET totp_secret=?, totp_last_step=NULL WHERE id=?", (secret, user["id"]))
    link = totp.uri(secret, user["email"] or user["username"])
    return {"secret": secret, "uri": link, "qr": totp.qr_svg_data_uri(link)}


@app.post("/api/account/2fa/enable")
def twofa_enable(body: CodeOnly, request: Request, user=Depends(current_user), conn=Depends(acct)):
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


@app.post("/api/account/2fa/recovery-codes")
def twofa_new_codes(body: PasswordAndCode, user=Depends(current_user), conn=Depends(acct)):
    if not user["totp_on_at"]:
        raise accounts.AccountError("Two-step login is off.")
    _confirm_password(conn, user, body.password)
    _confirm_code(conn, user, body.code)
    with core.tx(conn):
        codes = _new_recovery_codes(conn, user["id"])
    return {"recovery_codes": codes}


@app.post("/api/account/2fa/disable")
def twofa_disable(body: PasswordAndCode, user=Depends(current_user), conn=Depends(acct)):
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


@app.post("/api/setup")
def setup(body: SetupIn, user=Depends(current_user), conn=Depends(db), aconn=Depends(acct)):
    if user["setup_done"]:
        raise accounts.AccountError("This budget is already set up.")
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM categories").fetchone()[0] == 0:
            for i, c in enumerate(body.categories, 1):
                if conn.execute("SELECT 1 FROM categories WHERE name=?", (c.name.strip(),)).fetchone():
                    continue
                conn.execute("INSERT INTO categories(name, grp, sort, default_budget_cents, is_investment) VALUES (?,?,?,?,?)",
                             (c.name.strip(), c.grp or None, i, c.budget_cents, int(c.is_investment)))
            if body.income_cents:
                conn.execute("INSERT INTO income(name, amount_cents) VALUES ('Take-home pay', ?)", (body.income_cents,))
        core.ensure_months(conn)
        for c in conn.execute("SELECT id, default_budget_cents FROM categories").fetchall():
            for ym in core.open_months(conn):
                conn.execute("INSERT OR IGNORE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)",
                             (ym, c["id"], c["default_budget_cents"]))
    aconn.execute("UPDATE households SET setup_done=1 WHERE id=?", (user["household_id"],))
    return {"ok": True}


# ---------------------------------------------------------------- state

def _cats(conn):
    return [dict(r) for r in conn.execute(
        "SELECT id, name, grp, sort, default_budget_cents, budget_from_bills, archived, is_investment, goal_cents, goal_ym, track "
        "FROM categories ORDER BY archived, sort, name")]


def _category_tags(conn):
    tags = [dict(r) for r in conn.execute("SELECT id, name, icon, sort FROM category_tags ORDER BY sort, id")]
    members = {}
    for r in conn.execute("SELECT m.tag_id, m.category_id FROM category_tag_members m JOIN categories c ON c.id = m.category_id"):
        members.setdefault(r["tag_id"], []).append(r["category_id"])
    for t in tags:
        t["category_ids"] = members.get(t["id"], [])
    return tags


def _tags(conn):
    return [dict(r) for r in conn.execute("SELECT id, name, kind, archived FROM tags ORDER BY archived, name")]


@app.get("/api/state")
def state(ym: YmQuery = None, user=Depends(current_user), conn=Depends(db)):
    # Read-only: household_conn (via db) has already created this month. See _roll_months.
    months = [dict(r) for r in conn.execute("SELECT ym, status FROM months ORDER BY ym")]
    if ym is None:
        opens = [m["ym"] for m in months if m["status"] == "open"]
        ym = opens[-1] if opens else months[-1]["ym"]
    core.valid_ym(ym)
    return {
        "user": {**{k: user[k] for k in ("id", "username", "email", "display_name", "role", "theme", "accent", "style")},
                 "twofa": bool(user["totp_on_at"])},
        "household": {"id": user["household_id"], "name": user["household_name"], "setup_done": bool(user["setup_done"]),
                      "currency": user["currency"], "buffer_cents": user["buffer_cents"],
                      "fund_cents": user["fund_cents"], "fund_as_of": user["fund_as_of"],
                      "fund_category_id": _fund_category(conn, user["fund_category_id"])},
        "today": dt.date.today().isoformat(),
        "months": months,
        "summary": core.month_summary(conn, ym),
        "categories": _cats(conn),
        "tags": _tags(conn),
        "category_tags": _category_tags(conn),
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


def _tx_out(rows):
    out = []
    for r in rows:
        d = dict(r)
        d["tag_ids"] = [int(x) for x in (d.pop("tag_csv") or "").split(",") if x]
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


def _tx_where(ym, category_id, q, tag_id):
    where, args = [], []
    if ym:
        where.append("t.ym = ?"); args.append(core.valid_ym(ym))
    if category_id:
        where.append("t.category_id = ?"); args.append(category_id)
    if tag_id:
        where.append("t.id IN (SELECT transaction_id FROM transaction_tags WHERE tag_id=?)"); args.append(tag_id)
    if q:
        rng = amount_range(q)
        if rng:   # a number: its amount range, or that text in a description / note ("Store 45")
            where.append("(ABS(t.amount_cents) BETWEEN ? AND ? OR t.description LIKE ? ESCAPE '\\' OR t.notes LIKE ? ESCAPE '\\')")
            args += [rng[0], rng[1], _like(q.strip()), _like(q.strip())]
        else:
            where.append("(t.description LIKE ? ESCAPE '\\' OR t.notes LIKE ? ESCAPE '\\')"); args += [_like(q), _like(q)]
    if not where:
        raise HTTPException(400, "Pick a month, category, tag or search")
    return " AND ".join(where), args


@app.get("/api/transactions")
def transactions(ym: YmQuery = None, category_id: QueryId = None, q: Annotated[str | None, Query(max_length=200)] = None,
                 tag_id: QueryId = None, user=Depends(current_user), conn=Depends(db)):
    """The newest 2,000 matching entries. A tracker's list is never cut short: its page totals
    every entry. For a search's true totals, see /api/transactions/totals."""
    where, args = _tx_where(ym, category_id, q, tag_id)
    limit = "" if tag_id and not q else " LIMIT 2000"
    sql = TX_SELECT + " WHERE " + where + " ORDER BY t.ym DESC, t.sort DESC, t.id DESC" + limit
    return _tx_out(conn.execute(sql, args))


@app.get("/api/transactions/totals")
def transaction_totals(ym: YmQuery = None, category_id: QueryId = None, q: Annotated[str | None, Query(max_length=200)] = None,
                       tag_id: QueryId = None, user=Depends(current_user), conn=Depends(db)):
    """Count and spending over every match, however many there are (the list stops at 2,000)."""
    where, args = _tx_where(ym, category_id, q, tag_id)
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


@app.get("/api/entries/{tx_id}")
def get_entry(tx_id: PathId, user=Depends(current_user), conn=Depends(db)):
    rows = _tx_out(conn.execute(TX_SELECT + " WHERE t.id=?", (tx_id,)))
    if not rows:
        raise HTTPException(404, "That entry no longer exists")
    return rows[0]


@app.get("/api/entries/{tx_id}/other")
def get_move_other(tx_id: PathId, user=Depends(current_user), conn=Depends(db)):
    """The other half of a move."""
    rows = _tx_out(conn.execute(
        TX_SELECT + " WHERE t.move_id = (SELECT move_id FROM transactions WHERE id=?) AND t.id != ?", (tx_id, tx_id)))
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


@app.post("/api/entries")
def create_entry(body: EntryIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        return once.done({"id": core.add_entry(conn, **body.model_dump(), user_id=user["id"])})


@app.post("/api/moves")
def create_move(body: MoveIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        return once.done({"move_id": core.add_move(conn, **body.model_dump(), user_id=user["id"])})


@app.post("/api/moves/split")
def create_split_move(body: SplitMoveIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    """One move into to_id from one or more categories, saved all together or not at all."""
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        ids = core.add_split_move(conn, ym=body.ym, to_id=body.to_id, notes=body.notes, date=body.date, user_id=user["id"],
                                  sources=[(s.from_id, s.amount_cents) for s in body.sources])
        return once.done({"move_ids": ids})


@app.post("/api/records")
def create_record(body: RecordIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        return once.done({"id": core.add_record(conn, **body.model_dump(), user_id=user["id"])})


class BatchRow(BaseModel):
    ym: str = Field(max_length=7)
    category_id: StrictId
    amount_cents: StrictInt = Field(gt=-10**10, lt=10**10)   # + = spending, - = money added (like the sheet)
    description: str = Field("", max_length=200)
    date: str | None = Field(None, max_length=10)
    notes: str = Field("", max_length=1000)


class BatchIn(BaseModel):
    rows: list[BatchRow] = Field(min_length=1, max_length=500)


@app.post("/api/entries/batch")
def create_batch(body: BatchIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    """Several entries at once (the weekly catch-up grid). All or nothing: if any row is
    bad, nothing is saved and the error says which row."""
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
        return once.done({"ids": ids})


@app.patch("/api/entries/{tx_id}")
def patch_entry(tx_id: PathId, body: EntryPatch, user=Depends(current_user), conn=Depends(db)):
    fields = body.model_dump(exclude_unset=True)
    with core.tx(conn):
        core.update_entry(conn, tx_id, **fields)
    return {"ok": True}


@app.delete("/api/entries/{tx_id}")
def remove_entry(tx_id: PathId, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        core.delete_entry(conn, tx_id)
    return {"ok": True}


# ---------------------------------------------------------------- months & budgets

@app.post("/api/months/{ym}/close")
def close(ym: YmPath, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        core.close_month(conn, core.valid_ym(ym), user["id"])
    return {"ok": True}


@app.post("/api/months/{ym}/reopen")
def reopen(ym: YmPath, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        core.reopen_month(conn, core.valid_ym(ym))
    return {"ok": True}


class Amount(BaseModel):
    amount_cents: StrictInt = Field(ge=0, lt=10**10)


@app.put("/api/months/{ym}/budgets/{category_id}")
def set_budget(ym: YmPath, category_id: PathId, body: Amount, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        core.set_month_budget(conn, core.valid_ym(ym), category_id, body.amount_cents)
    return {"ok": True}


class AssignIn(BaseModel):
    category_id: StrictId
    amount_cents: StrictInt = Field(gt=0, lt=10**10)


@app.post("/api/months/{ym}/assign")
def assign(ym: YmPath, body: AssignIn, user=Depends(current_user), conn=Depends(db)):
    """'Give it a job': raise one category's budget for this month out of Left to assign."""
    with core.tx(conn):
        core.assign_unassigned(conn, core.valid_ym(ym), body.category_id, body.amount_cents)
    return {"ok": True}


@app.get("/api/history/{category_id}")
def category_history(category_id: PathId, user=Depends(current_user), conn=Depends(db)):
    """Budget / spent / running balance for one category, every month.
    spent = purchases only; moved and added (money in, positive) are separate, as in month_summary."""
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


@app.get("/api/reports")
def reports(start: MonthQuery, end: MonthQuery, user=Depends(current_user), conn=Depends(db)):
    """Per month and category: purchases ('spend' entries), money added ('add' entries), money moved
    in or out ('move', positive = in) and the month's budget, for months start..end inclusive.
    Moves aren't spending; they're returned so a category's money = budget + moved + added.
    to_fund is the part of spent that went to the emergency fund (still counted in spent).
    Also the total bank at the end of each month in the range."""
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    rows = core.report_rows(conn, start, end)
    intents = conn.execute(
        """SELECT COALESCE(intent, '') AS intent, sum(amount_cents) AS spent, count(*) AS n FROM transactions
           WHERE ym BETWEEN ? AND ? AND kind='spend' GROUP BY 1""", (start, end)).fetchall()
    bank = [{"ym": ym, "bank": cents} for ym, cents in core.bank_history(conn) if start <= ym <= end]
    return {"rows": rows, "intents": [dict(r) for r in intents], "bank": bank}


@app.get("/api/reports/places")
def report_places(start: MonthQuery, end: MonthQuery, user=Depends(current_user), conn=Depends(db)):
    """Reports → Top places for months start..end (core.top_places)."""
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    return core.top_places(conn, start, end)


@app.get("/api/reports/place")
def report_place(d: Annotated[str, Query(max_length=200)], start: MonthQuery, end: MonthQuery, user=Depends(current_user), conn=Depends(db)):
    """One place's entries behind a Top places row: the same months and the same shopping-only rule
    (core.SHOP_WHERE), matched on the description with case and spaces ignored."""
    if not (core.valid_ym(start) and core.valid_ym(end)) or start > end:
        raise HTTPException(400, "Bad month range")
    k = d.strip().lower()
    if not k:
        raise HTTPException(400, "Which place?")
    sql = (TX_SELECT + " WHERE " + core.SHOP_WHERE + " AND lower(trim(t.description)) = ?"
           + " ORDER BY t.ym DESC, t.sort DESC, t.id DESC")
    return _tx_out(conn.execute(sql, (start, end, k)))


@app.get("/api/budget-check")
def budget_check(months: int = 12, user=Depends(current_user), conn=Depends(db)):
    """Reports → Budget check: each category's average budget against its average spending over the
    last `months` finished months, with a suggested budget where it's clearly off (core.budget_vs_actual).
    Read-only; using a suggestion goes through PATCH /api/categories like Settings does."""
    months = max(1, min(120, months))
    rng = core.budget_check_range(conn, months)
    if rng is None:
        return {"start": None, "end": None, "months": months, "counted": 0, "categories": []}
    start, end = rng
    return {"start": start, "end": end, "months": months, "counted": core.months_between(start, end) + 1,
            "categories": core.budget_vs_actual(conn, start, end)}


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


@app.get("/api/cards")
def get_cards(user=Depends(current_user), conn=Depends(db)):
    return cards.list_cards(conn)


@app.post("/api/cards")
def add_card(body: CardIn, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        return {"id": cards.save_card(conn, None, **_card_args(body))}


@app.put("/api/cards/{card_id}")
def put_card(card_id: PathId, body: CardIn, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        cards.save_card(conn, card_id, **_card_args(body))
    return {"ok": True}


@app.delete("/api/cards/{card_id}")
def delete_card(card_id: PathId, purchases_only: bool = False, user=Depends(current_user), conn=Depends(db)):
    """The card and its imported purchases, or with purchases_only just the purchases (to import again)."""
    with core.tx(conn):
        if not conn.execute("SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
            raise HTTPException(404, "That card doesn't exist")
        n = conn.execute("DELETE FROM card_txns WHERE card_id=?", (card_id,)).rowcount
        if not purchases_only:
            conn.execute("DELETE FROM cards WHERE id=?", (card_id,))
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


@app.post("/api/cards/import")
def import_card_rows(body: CardImportIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    """Purchases from card exports. All or nothing; payments, fees and rows already here are skipped."""
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        return once.done(cards.import_rows(conn, [r.model_dump() for r in body.rows]))


@app.get("/api/cards/summary")
def cards_summary(months: int = 12, user=Depends(current_user), conn=Depends(db)):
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


@app.post("/api/categories")
def add_category(body: CategoryIn, user=Depends(current_user), conn=Depends(db)):
    body.name = _category_name(conn, body.name)
    with core.tx(conn):
        sort = conn.execute("SELECT COALESCE(max(sort),0)+1 FROM categories WHERE archived=0").fetchone()[0]
        cid = conn.execute(
            "INSERT INTO categories(name, grp, sort, budget_from_bills) VALUES (?,?,?,?)",
            (body.name.strip(), body.grp or None, sort, int(body.budget_from_bills))).lastrowid
        core.set_default_budget(conn, cid, body.default_budget_cents)
        core.refresh_bill_budgets(conn)
    return {"id": cid}


@app.patch("/api/categories/{cid}")
def edit_category(cid: PathId, body: CategoryPatch, user=Depends(current_user), conn=Depends(db)):
    if not conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone():
        raise HTTPException(404, "No such category")
    f = body.model_dump(exclude_unset=True)
    if f.get("name") is not None:
        f["name"] = _category_name(conn, f["name"], cid)
    elif "name" in f:
        del f["name"]
    with core.tx(conn):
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


@app.get("/api/bills")
def bills(user=Depends(current_user), conn=Depends(db)):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM bills ORDER BY category_id, CASE frequency WHEN 'monthly' THEN 0 WHEN 'quarterly' THEN 1 ELSE 2 END, name")]


def _exists(conn, table: str, row_id: int, what: str) -> None:
    if not conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (row_id,)).fetchone():
        raise HTTPException(404, f"That {what} doesn't exist any more. Refresh the page.")


def _bill_category(conn, category_id: int | None) -> None:
    if category_id is None:
        return
    c = conn.execute("SELECT archived FROM categories WHERE id=?", (category_id,)).fetchone()
    if not c:
        raise core.BudgetError("Pick a category for this bill")
    if c["archived"]:
        raise core.BudgetError("That category is retired; pick another one for this bill")


@app.post("/api/bills")
def add_bill(body: BillIn, user=Depends(current_user), conn=Depends(db)):
    _bill_category(conn, body.category_id)
    with core.tx(conn):
        bid = conn.execute(
            "INSERT INTO bills(name, amount_cents, frequency, renews, category_id, notes, active, due_day, due_month) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (body.name, body.amount_cents, body.frequency, body.renews, body.category_id, body.notes, int(body.active),
             body.due_day, body.due_month if body.frequency != "monthly" else None),
        ).lastrowid
        core.refresh_bill_budgets(conn, force=True)
    return {"id": bid}


@app.put("/api/bills/{bid}")
def edit_bill(bid: PathId, body: BillIn, user=Depends(current_user), conn=Depends(db)):
    _exists(conn, "bills", bid, "bill")
    _bill_category(conn, body.category_id)
    with core.tx(conn):
        conn.execute(
            "UPDATE bills SET name=?, amount_cents=?, frequency=?, renews=?, category_id=?, notes=?, active=?, due_day=?, due_month=? "
            "WHERE id=?",
            (body.name, body.amount_cents, body.frequency, body.renews, body.category_id, body.notes, int(body.active),
             body.due_day, body.due_month if body.frequency != "monthly" else None, bid))
        core.refresh_bill_budgets(conn, force=True)
    return {"ok": True}


@app.delete("/api/bills/{bid}")
def delete_bill(bid: PathId, user=Depends(current_user), conn=Depends(db)):
    _exists(conn, "bills", bid, "bill")
    with core.tx(conn):
        conn.execute("DELETE FROM bills WHERE id=?", (bid,))
        core.refresh_bill_budgets(conn, force=True)
    return {"ok": True}


@app.get("/api/bills/due")
def bills_due(ym: MonthQuery, user=Depends(current_user), conn=Depends(db)):
    return core.bills_due(conn, core.valid_ym(ym))


class BillLog(BaseModel):
    ym: str = Field(max_length=7)
    amount_cents: StrictInt = Field(gt=0, lt=10**10)
    date: str | None = Field(None, max_length=10)
    category_id: StrictId | None = None


@app.post("/api/bills/{bid}/log")
def log_bill(bid: PathId, body: BillLog, request: Request, user=Depends(current_user), conn=Depends(db)):
    with _Once(request, conn) as once:
        if once.cached is not None:
            return once.cached
        tx_id = core.log_bill(conn, bid, ym=core.valid_ym(body.ym), amount_cents=body.amount_cents,
                              date=body.date or None, category_id=body.category_id, user_id=user["id"])
        return once.done({"id": tx_id})


class BillSkip(BaseModel):
    ym: str = Field(max_length=7)
    skip: bool = True


@app.post("/api/bills/{bid}/skip")
def skip_bill(bid: PathId, body: BillSkip, user=Depends(current_user), conn=Depends(db)):
    ym = core.valid_ym(body.ym)
    with core.tx(conn):
        core.require_open(conn, ym)
        if not conn.execute("SELECT 1 FROM bills WHERE id=?", (bid,)).fetchone():
            raise core.BudgetError("That bill no longer exists")
        if body.skip:
            conn.execute("INSERT OR IGNORE INTO bill_skips(bill_id, ym) VALUES (?,?)", (bid, ym))
        else:
            conn.execute("DELETE FROM bill_skips WHERE bill_id=? AND ym=?", (bid, ym))
    return {"ok": True}


class IncomeIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount_cents: StrictInt = Field(ge=0, lt=10**10)
    active: bool = True


@app.get("/api/income")
def income(user=Depends(current_user), conn=Depends(db)):
    return [dict(r) for r in conn.execute("SELECT * FROM income ORDER BY id")]


@app.post("/api/income")
def add_income(body: IncomeIn, user=Depends(current_user), conn=Depends(db)):
    with core.tx(conn):
        iid = conn.execute("INSERT INTO income(name, amount_cents, active) VALUES (?,?,?)",
                           (body.name, body.amount_cents, int(body.active))).lastrowid
    return {"id": iid}


@app.put("/api/income/{iid}")
def edit_income(iid: PathId, body: IncomeIn, user=Depends(current_user), conn=Depends(db)):
    _exists(conn, "income", iid, "income")
    with core.tx(conn):
        conn.execute("UPDATE income SET name=?, amount_cents=?, active=? WHERE id=?",
                     (body.name, body.amount_cents, int(body.active), iid))
    return {"ok": True}


@app.delete("/api/income/{iid}")
def delete_income(iid: PathId, user=Depends(current_user), conn=Depends(db)):
    _exists(conn, "income", iid, "income")
    with core.tx(conn):
        conn.execute("DELETE FROM income WHERE id=?", (iid,))
    return {"ok": True}


# ---------------------------------------------------------------- trackers (tags)

class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["tax", "project"] = "project"
    archived: bool = False


@app.get("/api/tags")
def tags_with_totals(user=Depends(current_user), conn=Depends(db)):
    """Each tag with totals per year. Year = purchase date, else the entry's month."""
    rows = conn.execute(
        """SELECT tg.id, tg.name, tg.kind, tg.archived,
                  COALESCE(substr(t.date,1,4), substr(t.ym,1,4), CAST(t.year AS TEXT)) AS yr,
                  sum(t.amount_cents) AS total, count(t.id) AS n,
                  sum(CASE WHEN t.reimbursed THEN t.amount_cents ELSE 0 END) AS reimbursed
           FROM tags tg LEFT JOIN transaction_tags tt ON tt.tag_id = tg.id
           LEFT JOIN transactions t ON t.id = tt.transaction_id
           -- alias must not be "year": SQLite would group by the transactions.year column instead
           GROUP BY tg.id, yr ORDER BY tg.archived, tg.name, yr""").fetchall()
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


@app.post("/api/tags")
def add_tag(body: TagIn, user=Depends(current_user), conn=Depends(db)):
    body.name = _tag_name(conn, body.name)
    with core.tx(conn):
        tid = conn.execute("INSERT INTO tags(name, kind, archived) VALUES (?,?,?)",
                           (body.name.strip(), body.kind, int(body.archived))).lastrowid
    return {"id": tid}


@app.put("/api/tags/{tid}")
def edit_tag(tid: PathId, body: TagIn, user=Depends(current_user), conn=Depends(db)):
    if not conn.execute("SELECT 1 FROM tags WHERE id=?", (tid,)).fetchone():
        raise HTTPException(404, "No such tracker")
    body.name = _tag_name(conn, body.name, tid)
    with core.tx(conn):
        conn.execute("UPDATE tags SET name=?, kind=?, archived=? WHERE id=?",
                     (body.name.strip(), body.kind, int(body.archived), tid))
    return {"ok": True}


@app.delete("/api/tags/{tid}")
def delete_tag(tid: PathId, user=Depends(current_user), conn=Depends(db)):
    """Delete a tracker. Envelope entries just lose the tag; tracking-only records that
    belong to no other tracker are deleted too (they'd count toward nothing otherwise).
    Records have no month, so closed months never block this."""
    with core.tx(conn):
        if conn.execute("SELECT 1 FROM tags WHERE id=?", (tid,)).fetchone() is None:
            raise HTTPException(404)
        orphan = """SELECT t.id FROM transactions t JOIN transaction_tags tt ON tt.transaction_id = t.id
                    WHERE tt.tag_id = ? AND t.kind = 'record'
                      AND NOT EXISTS (SELECT 1 FROM transaction_tags o WHERE o.transaction_id = t.id AND o.tag_id != ?)"""
        ids = [r[0] for r in conn.execute(orphan, (tid, tid))]
        conn.execute("DELETE FROM transaction_tags WHERE tag_id=?", (tid,))
        conn.executemany("DELETE FROM transactions WHERE id=? AND kind='record'", [(i,) for i in ids])
        conn.execute("DELETE FROM tags WHERE id=?", (tid,))
    return {"ok": True, "records_deleted": len(ids)}


# ---------------------------------------------------------------- side-rail tags (sets of categories)

CATEGORY_TAG_ICONS = ("letter", "coins", "house", "pouch", "scroll", "shield", "chest")
MAX_CATEGORY_TAGS = 40


class CategoryTagIn(BaseModel):
    name: str = Field(max_length=40)
    icon: Literal[CATEGORY_TAG_ICONS] = "letter"
    category_ids: list[StrictId] = Field(default_factory=list, max_length=500)


def _category_tag_check(conn, body: CategoryTagIn, tid: int | None = None) -> tuple[str, list[int]]:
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
    return name, ids


@app.post("/api/category-tags")
def add_category_tag(body: CategoryTagIn, user=Depends(current_user), conn=Depends(db)):
    name, ids = _category_tag_check(conn, body)
    with core.tx(conn):
        if conn.execute("SELECT count(*) FROM category_tags").fetchone()[0] >= MAX_CATEGORY_TAGS:
            raise core.BudgetError(f"That's the most tags there can be ({MAX_CATEGORY_TAGS}). Delete one first.")
        sort = conn.execute("SELECT COALESCE(max(sort), 0) + 1 FROM category_tags").fetchone()[0]
        tid = conn.execute("INSERT INTO category_tags(name, icon, sort) VALUES (?,?,?)", (name, body.icon, sort)).lastrowid
        conn.executemany("INSERT INTO category_tag_members(tag_id, category_id) VALUES (?,?)", [(tid, c) for c in ids])
    return {"id": tid}


@app.put("/api/category-tags/{tid}")
def edit_category_tag(tid: PathId, body: CategoryTagIn, user=Depends(current_user), conn=Depends(db)):
    if not conn.execute("SELECT 1 FROM category_tags WHERE id=?", (tid,)).fetchone():
        raise HTTPException(404, "That tag was deleted. Reload to see the current ones.")
    name, ids = _category_tag_check(conn, body, tid)
    with core.tx(conn):
        conn.execute("UPDATE category_tags SET name=?, icon=? WHERE id=?", (name, body.icon, tid))
        conn.execute("DELETE FROM category_tag_members WHERE tag_id=?", (tid,))
        conn.executemany("INSERT INTO category_tag_members(tag_id, category_id) VALUES (?,?)", [(tid, c) for c in ids])
    return {"ok": True}


@app.delete("/api/category-tags/{tid}")
def delete_category_tag(tid: PathId, user=Depends(current_user), conn=Depends(db)):
    """Only the tag goes; its categories and their money are untouched."""
    with core.tx(conn):
        if not conn.execute("DELETE FROM category_tags WHERE id=?", (tid,)).rowcount:
            raise HTTPException(404, "That tag was already deleted.")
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
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": _attachment(name)})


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


@app.get("/api/tags/{tid}/export.csv")
def tag_csv(tid: PathId, year: Annotated[str | None, Query(max_length=4)] = None, user=Depends(current_user), conn=Depends(db)):
    tag = conn.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
    if tag is None:
        raise HTTPException(404)
    if year and not _YEAR_RE.fullmatch(year):
        raise HTTPException(400, "Pick a year like 2026")
    sql = TX_SELECT + " WHERE t.id IN (SELECT transaction_id FROM transaction_tags WHERE tag_id=?)"
    args: list = [tid]
    if year:
        sql += " AND COALESCE(substr(t.date,1,4), substr(t.ym,1,4), CAST(t.year AS TEXT)) = ?"
        args.append(year)
    rows = conn.execute(sql + " ORDER BY COALESCE(t.date, t.ym)", args).fetchall()
    return _csv_response(rows, f"{_file_stem(tag['name'])}{'-' + year if year else ''}.csv")


@app.get("/api/export.csv")
def export_all(user=Depends(current_user), conn=Depends(db)):
    rows = conn.execute(TX_SELECT + " ORDER BY t.ym, t.sort, t.id").fetchall()
    return _csv_response(rows, f"budget-export-{dt.date.today().isoformat()}.csv")


@app.get("/api/suggestions")
def suggestions(user=Depends(current_user), conn=Depends(db)):
    """Recent descriptions with the category they were last used with (for autocomplete)."""
    rows = conn.execute(
        """WITH base AS (
               SELECT lower(trim(description)) AS k, trim(description) AS description, category_id, ym, sort, id,
                      abs(amount_cents) AS amt
               FROM transactions WHERE kind IN ('spend','add') AND description != '' AND ym >= ?),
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
        (f"{dt.date.today().year - 2}-01",)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/categories/frequent")
def frequent_categories(user=Depends(current_user), conn=Depends(db)):
    """The categories used most in the last 90 days, per entry kind, for the Add form to show first."""
    since = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    out = {"spend": [], "add": []}
    for kind in out:
        rows = conn.execute(
            """SELECT t.category_id FROM transactions t JOIN categories c ON c.id = t.category_id
               WHERE t.kind = ? AND NOT c.archived AND COALESCE(t.date, t.ym || '-15') >= ?
               GROUP BY t.category_id HAVING count(*) >= 2 ORDER BY count(*) DESC, max(t.id) DESC LIMIT 6""",
            (kind, since)).fetchall()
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


@app.post("/api/import/check")
def import_check(body: ImportCheck, user=Depends(current_user), conn=Depends(db)):
    """For each row: is something with the same amount, going the same way (spent vs. money in),
    already logged within 4 days of it? (Card purchases often post a day or two after you log them.)
    Entries with no date (from the old sheet) count by month: the row's month, or the next or previous
    month when the row is within 4 days of it (bought on the 31st, logged with the next month).
    Then split charges: two to four rows from the same store, within a week of each other, that add up
    exactly to one entry (an Amazon order charged as $42.17 + $65.30, logged once as $107.47)."""
    # Each logged entry can only account for one row: two $5.00 coffees on the same day in the file,
    # with one already logged, give one "already logged" and one new row, not two duplicates.
    out, used = [], []

    def find(cents, lo, hi, near):
        months = sorted({lo.isoformat()[:7], hi.isoformat()[:7]})
        return conn.execute(
            f"""SELECT t.id, t.description, t.date, t.ym, c.name AS category FROM transactions t
               LEFT JOIN categories c ON c.id = t.category_id
               WHERE t.kind IN ('spend','add') AND t.amount_cents = ?
                 AND (COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
                      OR (t.date IS NULL AND t.ym IN ({','.join('?' * len(months))})))
                 {f"AND t.id NOT IN ({','.join('?' * len(used))})" if used else ""}
               ORDER BY (t.date IS NULL AND t.ym != ?),
                        abs(julianday(COALESCE(t.posted_date, t.date, t.ym || '-15')) - julianday(?)), t.id DESC LIMIT 1""",
            (cents, lo.isoformat(), hi.isoformat(), *months, *used, near.isoformat()[:7], near.isoformat())).fetchone()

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
                    {f"AND t.id NOT IN ({','.join('?' * len(used))})" if used else ""}""",
                (lo.isoformat(), hi.isoformat(), lo.isoformat()[:7], hi.isoformat()[:7], *used)):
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
                 {f"AND t.id NOT IN ({','.join('?' * len(skip))})" if skip else ""}
               ORDER BY abs(t.amount_cents - ?)""",
            (r.amount_cents, abs(r.amount_cents) // 10, abs(r.amount_cents) * 10, lo.isoformat(), hi.isoformat(),
             *months, *skip, r.amount_cents)).fetchall()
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
                      OR (t.date IS NULL AND t.ym IN ({','.join('?' * len(months))})))""",
            (r.amount_cents, *ids, lo.isoformat(), hi.isoformat(), *months)).fetchall()
        if twins:
            out[i]["twin"] = {**dict(twins[0]), "count": len(twins), "linked_date": body.rows[linked_to[twins[0]["id"]]].date}
    return out


class StatementGap(BaseModel):
    start: str = Field(max_length=10)
    end: str = Field(max_length=10)
    matched_ids: list[StrictId] = Field(default=[], max_length=5000)


@app.post("/api/import/unmatched")
def import_unmatched(body: StatementGap, user=Depends(current_user), conn=Depends(db)):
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
    rows = conn.execute(
        """SELECT t.id, COALESCE(t.posted_date, t.date) AS date, t.description, t.amount_cents, t.kind, t.ym,
                  c.name AS category, t.source
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.kind IN ('spend', 'add') AND COALESCE(t.posted_date, t.date) BETWEEN ? AND ?
           ORDER BY COALESCE(t.posted_date, t.date) DESC, t.id DESC""",
        (start.isoformat(), end.isoformat())).fetchall()
    return [dict(r) for r in rows if r["id"] not in skip]


class ImportCommitRow(ImportRow):
    category_id: StrictId
    ym: str = Field(max_length=7)


class ImportCommit(BaseModel):
    rows: list[ImportCommitRow] = Field(max_length=5000)   # same as a check, so anything reviewed can be added


@app.post("/api/import/commit")
def import_commit(body: ImportCommit, request: Request, user=Depends(current_user), conn=Depends(db)):
    with _Once(request, conn) as once:  # all or nothing, and never twice
        if once.cached is not None:
            return once.cached
        for r in body.rows:
            if r.amount_cents == 0:
                continue
            tid = core.add_entry(conn, ym=core.valid_ym(r.ym), category_id=r.category_id,
                                 amount_cents=abs(r.amount_cents), kind="spend" if r.amount_cents > 0 else "add",
                                 description=r.description, date=r.date, user_id=user["id"], source="csv")
            conn.execute("UPDATE transactions SET posted_date=date WHERE id=?", (tid,))
        return once.done({"added": len([r for r in body.rows if r.amount_cents])})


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


@app.api_route("/mcp", methods=["GET", "DELETE", "PUT", "PATCH"])
def mcp_other():
    """Only POST: this server is stateless and never streams, so there's no session to open or close."""
    return JSONResponse({"detail": "Use POST"}, status_code=405, headers={"Allow": "POST"})


@app.post("/mcp")
async def mcp(request: Request):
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
    row = conn.execute("SELECT id, user_id, household_id, name FROM ai_keys WHERE token_hash=?", (sha(key),)).fetchone() if key else None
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
    ctx = ai.Ctx(household_conn(row["household_id"]), dict(user))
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


def _ai_keys_out(conn, user) -> list[dict]:
    rows = conn.execute(
        """SELECT k.id, k.name, k.created_at, k.last_used_at,
                  (SELECT count(*) FROM ai_log l WHERE l.key_id = k.id AND l.at >= datetime('now', '-7 days')) AS week
           FROM ai_keys k WHERE k.user_id=? ORDER BY k.id""", (user["id"],)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/ai-keys")
def ai_keys(request: Request, user=Depends(current_user), conn=Depends(acct)):
    _ai_cleanup(conn)
    activity = conn.execute(
        """SELECT l.at, l.tool, l.summary, l.ok, k.name AS key_name FROM ai_log l JOIN ai_keys k ON k.id = l.key_id
           WHERE k.user_id=? ORDER BY l.id DESC LIMIT 100""", (user["id"],)).fetchall()
    return {"keys": _ai_keys_out(conn, user), "activity": [dict(r) for r in activity], "url": _mcp_url(request),
            "max_keys": AI_MAX_KEYS, "log_days": AI_LOG_DAYS}


@app.post("/api/ai-keys")
def ai_key_create(body: AIKeyIn, request: Request, user=Depends(current_user), conn=Depends(acct)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Give the key a name, like the app you'll use it in")
    if conn.execute("SELECT count(*) FROM ai_keys WHERE user_id=?", (user["id"],)).fetchone()[0] >= AI_MAX_KEYS:
        raise HTTPException(400, f"You can have up to {AI_MAX_KEYS} keys. Revoke one you no longer use first.")
    key = "btai_" + secrets.token_urlsafe(24)
    kid = conn.execute("INSERT INTO ai_keys(token_hash, user_id, household_id, name) VALUES (?,?,?,?)",
                       (sha(key), user["id"], user["household_id"], name)).lastrowid
    return {"id": kid, "name": name, "key": key, "url": _mcp_url(request)}


@app.delete("/api/ai-keys/{kid}")
def ai_key_revoke(kid: PathId, user=Depends(current_user), conn=Depends(acct)):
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
    d.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events).encode("utf-8")
    with open(d / f"{sid}.jsonl", "ab") as f:
        f.write(data)
    return len(data)


class DebugStart(BaseModel):
    device: str = Field("", max_length=200)


class DebugEvents(BaseModel):
    events: list[dict] = Field(..., max_length=200)


@app.get("/api/debug")
def debug_list(user=Depends(current_user), conn=Depends(acct)):
    _debug_cleanup(conn)
    rows = conn.execute("SELECT * FROM debug_sessions WHERE user_id=? ORDER BY started_at DESC, rowid DESC", (user["id"],)).fetchall()
    return {"sessions": [_debug_row(r) for r in rows], "keep_days": DEBUG_KEEP_DAYS}


@app.post("/api/debug/start")
def debug_start(body: DebugStart, user=Depends(current_user), conn=Depends(acct)):
    """One session at a time per person: starting here ends one left on somewhere else."""
    _debug_cleanup(conn)
    now = _utc()
    conn.execute("UPDATE debug_sessions SET ended_at=? WHERE user_id=? AND ended_at IS NULL AND ends_at > ?", (now, user["id"], now))
    sid = secrets.token_urlsafe(18)
    device = body.device.strip()
    conn.execute("INSERT INTO debug_sessions(id, user_id, household_id, device, started_at, ends_at) VALUES (?,?,?,?,?,?)",
                 (sid, user["id"], user["household_id"], device, now, _utc(DEBUG_HOURS * 3600)))
    n = _debug_append(sid, [{"k": "start", "at": now, "user": user["username"], "device": device}])
    conn.execute("UPDATE debug_sessions SET bytes=? WHERE id=?", (n, sid))
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.post("/api/debug/{sid}/events")
def debug_events(sid: Annotated[str, PathParam(max_length=64)], body: DebugEvents, request: Request, user=Depends(current_user), conn=Depends(acct)):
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


@app.post("/api/debug/{sid}/stop")
def debug_stop(sid: Annotated[str, PathParam(max_length=64)], user=Depends(current_user), conn=Depends(acct)):
    r = _own_session(conn, user, sid)
    if _debug_row(r)["active"]:
        now = _utc()
        conn.execute("UPDATE debug_sessions SET ended_at=? WHERE id=?", (now, sid))
        _debug_append(sid, [{"k": "stop", "at": now, "why": "turned off"}])
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.post("/api/debug/{sid}/extend")
def debug_extend(sid: Annotated[str, PathParam(max_length=64)], user=Depends(current_user), conn=Depends(acct)):
    r = _own_session(conn, user, sid)
    if not _debug_row(r)["active"]:
        raise HTTPException(409, "Debug mode has ended. Turn it on again to start a new session.")
    cap = (dt.datetime.fromisoformat(r["started_at"]) + dt.timedelta(hours=DEBUG_MAX_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    new = min((dt.datetime.fromisoformat(r["ends_at"]) + dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"), cap)
    if new <= r["ends_at"]:
        raise HTTPException(400, f"Debug mode can run for at most {DEBUG_MAX_HOURS} hours at a time. Turn it off and on again for a new session.")
    conn.execute("UPDATE debug_sessions SET ends_at=? WHERE id=?", (new, sid))
    return _debug_row(conn.execute("SELECT * FROM debug_sessions WHERE id=?", (sid,)).fetchone())


@app.delete("/api/debug/{sid}")
def debug_delete(sid: Annotated[str, PathParam(max_length=64)], user=Depends(current_user), conn=Depends(acct)):
    _own_session(conn, user, sid)
    conn.execute("DELETE FROM debug_sessions WHERE id=?", (sid,))
    (_debug_dir() / f"{sid}.jsonl").unlink(missing_ok=True)
    return {"ok": True}


# ---------------------------------------------------------------- front end

@app.get("/api/me")
def me(user=Depends(current_user)):
    return user


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/{path:path}")
def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
