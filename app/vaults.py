"""Vaults: what the household owns or owes outside the budget, and net worth.

A vault is valued one of two ways:
  * typed     - a balance someone enters (savings, a home estimate, what's left on a loan),
                kept as dated history in vault_balances;
  * holdings  - positions from a brokerage export (shares of each fund), re-priced from
                daily closing prices. Funds without a ticker keep the export's value.

The Bank (the budget) is never part of net worth: it's this month's zero-sum plan, money that
already has a job. A budget category can *feed* a vault: money spent from it after the vault's
last balance or import counts as a contribution until the next one.

Prices come from Yahoo Finance's public daily chart data. Only ticker symbols are sent; amounts,
share counts and account numbers never leave the server.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import threading
import time
import urllib.parse
import urllib.request

from . import clock
from concurrent.futures import ThreadPoolExecutor

KINDS = ("cash", "invest", "retire", "property", "debt", "other")
MAX_VAULTS = 60
MAX_HOLDINGS = 300
MAX_CSV_BYTES = 2_000_000
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
PRICE_TTL = 30 * 60             # refetch a symbol at most every 30 minutes
PRICE_TIMEOUT = 6               # seconds per request
_price_lock = threading.Lock()


# ---------------------------------------------------------------- positions CSV

# Column names used by Fidelity, Vanguard, Schwab, E*TRADE and most 401(k) sites, lowercased.
_COLS = {
    "symbol": ("symbol", "ticker", "symbol/cusip", "fund symbol"),
    "name": ("description", "investment name", "security description", "fund name", "name", "investment",
             "security name", "fund", "holding"),
    "qty": ("quantity", "shares", "qty (quantity)", "qty", "share balance", "shares held", "units", "total shares"),
    "price": ("last price", "price", "share price", "closing price", "price ($)", "nav", "current price"),
    "value": ("current value", "total value", "market value", "mkt val (market value)", "value", "balance",
              "ending balance", "current balance", "market value ($)", "value ($)", "total balance"),
    "account": ("account number", "account", "account name", "account name/number", "plan name"),
    "acct_name": ("account name", "account type", "account description", "plan name"),   # for the label only
}
_MONEY_MARKETS = {"SPAXX", "FDRXX", "FZFXX", "SPRXX", "FCASH", "VMFXX", "VMRXX", "SWVXX", "SNVXX", "SNOXX", "CORE"}


def _norm(h: str) -> str:
    return " ".join(h.replace("\ufeff", "").strip().strip('"').lower().split())


def _num(s: str) -> float | None:
    """'$1,234.56' / '(12.50)' / '1,402.300' / '--' -> number or None."""
    s = (s or "").strip().replace("$", "").replace(",", "").replace("\u2212", "-")
    if not s or s in ("--", "-", "n/a", "N/A"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").rstrip("%").strip()
    try:
        v = float(s)
    except ValueError:
        return None
    if v != v or abs(v) > 1e12:   # NaN / absurd
        return None
    return -v if neg else v


def _account_label(number: str, name: str) -> str:
    """'Individual (…5678)' when the file has both a name and a number; else whichever it has."""
    if name and number and name != number:
        tail = number[-4:] if len(number) > 4 else number
        return f"{name[:40]} (…{tail})"
    return (name or number)[:50] or "This file"


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:40]):
        cells = [_norm(c) for c in row]
        cols: dict[str, int] = {}
        for key, names in _COLS.items():
            for j, c in enumerate(cells):
                if c in names and key not in cols:
                    cols[key] = j
        if ("symbol" in cols or "name" in cols) and ("value" in cols or ("qty" in cols and "price" in cols)):
            return i, cols
    return None


def parse_positions(text: str) -> dict:
    """Read a brokerage positions export. Returns
    {accounts: [{key, label, total_cents, count}], rows: [...], skipped: n} where each row is
    {account, symbol|None, name, shares|None, value_cents, cash}. Raises ValueError with a
    message for people when the file can't be read as positions."""
    if len(text.encode("utf-8", "ignore")) > MAX_CSV_BYTES:
        raise ValueError("That file is too big for a positions export (over 2 MB).")
    try:
        rows = list(csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))))
    except csv.Error:
        # The csv module gives up on any single field over 128 KB. A pasted web page or JSON blob
        # hits that easily; say so in plain words rather than letting the parser error escape.
        raise ValueError("That file has too long a field to be a positions export.") from None
    found = _find_header(rows)
    if not found:
        raise ValueError("Couldn't find the positions in that file. Download the Positions (or Holdings) export as CSV "
                         "and try again; it needs a Symbol or Description column and a Value or Quantity column.")
    start, cols = found
    get = lambda r, k: r[cols[k]].strip() if k in cols and cols[k] < len(r) else ""   # noqa: E731
    out, skipped = [], 0
    for r in rows[start + 1:]:
        if not any(c.strip() for c in r):
            continue
        raw_sym, name = get(r, "symbol"), get(r, "name")
        first = (r[0] if r else "").strip().lower()
        if (raw_sym.lower().startswith("pending") or name.lower().startswith("pending") or first.startswith("total")
                or raw_sym.lower() in ("total", "account total", "totals") or len(r) < 2):
            skipped += 1
            continue
        qty, price, value = _num(get(r, "qty")), _num(get(r, "price")), _num(get(r, "value"))
        if value is None and qty is not None and price is not None:
            value = qty * price
        if value is None:
            skipped += 1   # footnotes, disclaimers, blank lines
            continue
        if value < 0 or (qty is not None and qty < 0):
            # A vault is what you own; a short sale or a margin loan would quietly shrink the total
            # (SEC-022). Saying so beats guessing what the row meant.
            raise ValueError(f"“{(name or raw_sym)[:40]}” has a negative amount. Banktab can't import short positions "
                             "or margin debt; remove that row, or type the account's balance instead.")
        sym = raw_sym.upper().replace("*", "").strip()
        cash = (sym in _MONEY_MARKETS or "**" in raw_sym or "money market" in name.lower()
                or name.lower() in ("cash", "cash & cash investments", "cash and money market", "core position"))
        if not SYMBOL_RE.match(sym) or sym.isdigit():   # CUSIPs, "--", blanks: keep the file's value
            sym = ""
        if not name:
            name = sym or "(no name)"
        priced = bool(sym) and not cash and qty is not None and qty > 0
        acct, acct_name = get(r, "account"), get(r, "acct_name")
        out.append({"account": acct, "account_label": _account_label(acct, acct_name), "symbol": sym if priced else None, "label": sym or name[:16],
                    "name": name[:80], "shares": qty if priced else None,
                    "value_cents": round(value * 100), "cash": cash})
        if len(out) > MAX_HOLDINGS:
            raise ValueError(f"That file has more than {MAX_HOLDINGS} positions; export one account at a time.")
    if not out:
        raise ValueError("That file has a header but no positions under it.")
    accounts: dict[str, dict] = {}
    for h in out:
        a = accounts.setdefault(h["account"], {"key": h["account"], "label": h.pop("account_label"), "total_cents": 0, "count": 0})
        h.pop("account_label", None)
        a["total_cents"] += h["value_cents"]
        a["count"] += 1
    return {"accounts": list(accounts.values()), "rows": out, "skipped": skipped}


# ---------------------------------------------------------------- prices

def _fetch_one(symbol: str) -> dict | None:
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol)
           + "?range=5d&interval=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Banktab price check)"})
    try:
        with urllib.request.urlopen(req, timeout=PRICE_TIMEOUT) as r:   # noqa: S310 (fixed https host)
            data = json.loads(r.read(200_000))
        res = data["chart"]["result"][0]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        stamps = [t for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]
        if not closes or res["meta"].get("currency", "USD") != "USD":
            return None
        price = float(res["meta"].get("regularMarketPrice") or closes[-1])
        prev = float(closes[-2]) if len(closes) >= 2 else price
        when = int(res["meta"].get("regularMarketTime") or stamps[-1])
        if price <= 0 or price > 1e7:
            return None
        return {"price": price, "prev": prev, "market_time": when}
    except Exception:   # network, rate limit, unknown symbol: keep the last price we had
        return None


def refresh_prices(conn, symbols: list[str], fetch=_fetch_one, now: float | None = None) -> int:
    """Fetch closing prices for symbols not checked in the last 30 minutes. Returns how many updated."""
    now = time.time() if now is None else now
    symbols = sorted({s for s in symbols if s and SYMBOL_RE.match(s)})
    if not symbols:
        return 0
    with _price_lock:
        fresh = {r["symbol"] for r in conn.execute(
            f"SELECT symbol FROM prices WHERE symbol IN ({','.join('?' * len(symbols))}) AND checked_at > ?",
            (*symbols, now - PRICE_TTL))}
        todo = [s for s in symbols if s not in fresh]
        if not todo:
            return 0
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            got = dict(zip(todo, pool.map(fetch, todo)))
        n = 0
        for s, p in got.items():
            if p:
                conn.execute("""INSERT INTO prices(symbol, price, prev_close, market_time, checked_at) VALUES (?,?,?,?,?)
                                ON CONFLICT(symbol) DO UPDATE SET price=excluded.price, prev_close=excluded.prev_close,
                                market_time=excluded.market_time, checked_at=excluded.checked_at""",
                             (s, p["price"], p["prev"], p["market_time"], now))
                n += 1
            else:   # failed: don't hammer the service, try again after the TTL
                conn.execute("""INSERT INTO prices(symbol, price, prev_close, market_time, checked_at) VALUES (?,NULL,NULL,NULL,?)
                                ON CONFLICT(symbol) DO UPDATE SET checked_at=excluded.checked_at""", (s, now))
        return n


# ---------------------------------------------------------------- valuation

def _contributions(conn, v: dict, since: str | None) -> int:
    """Money spent from the feeding category after the vault's last balance/import (UTC text)."""
    if not v["category_id"] or not since:
        return 0
    return conn.execute("""SELECT COALESCE(sum(amount_cents), 0) FROM transactions
                           WHERE category_id=? AND kind='spend' AND created_at > ?""", (v["category_id"], since)).fetchone()[0]


def value_vault(conn, v: dict, prices: dict) -> dict:
    """Current value, today's change and details for one vault row."""
    out = {"id": v["id"], "name": v["name"], "kind": v["kind"], "owner_id": v["owner_id"], "valued": v["valued"],
           "where_note": v["where_note"], "category_id": v["category_id"], "sort": v["sort"]}
    sign = -1 if v["kind"] == "debt" else 1
    if v["valued"] == "typed":
        b = conn.execute("SELECT day, cents, set_at FROM vault_balances WHERE vault_id=? AND typed=1 ORDER BY day DESC, set_at DESC LIMIT 1",
                         (v["id"],)).fetchone()
        base = b["cents"] if b else None
        contrib = _contributions(conn, v, b["set_at"] if b else None)
        out.update(value_cents=None if base is None else sign * (base + (-contrib if sign < 0 else contrib)),
                   day_cents=0, as_of=b["day"] if b else None, contrib_cents=contrib, holdings=None)
        return out
    hs = conn.execute("SELECT * FROM vault_holdings WHERE vault_id=? ORDER BY value_cents DESC, id", (v["id"],)).fetchall()
    total = day = 0
    rows, stale, times = [], False, []
    for h in hs:
        p = prices.get(h["symbol"]) if h["symbol"] else None
        if h["symbol"] and p and p["price"] is not None:
            shares = h["shares_micro"] / 1e6
            val = round(shares * p["price"] * 100)
            d = round(shares * (p["price"] - (p["prev_close"] or p["price"])) * 100)
            times.append(p["market_time"] or 0)
            rows.append({"symbol": h["symbol"], "name": h["name"], "shares": shares, "price": p["price"],
                         "prev_close": p["prev_close"], "value_cents": val, "day_cents": d, "priced": True, "cash": False})
        else:
            val, d = h["value_cents"], 0
            stale |= bool(h["symbol"])
            rows.append({"symbol": h["symbol"] or h["label"], "name": h["name"], "shares": h["shares_micro"] / 1e6 if h["shares_micro"] else None,
                         "price": None, "prev_close": None, "value_cents": val, "day_cents": 0, "priced": False, "cash": bool(h["cash"])})
        total += val
        day += d
    imported = conn.execute("SELECT max(imported_at) FROM vault_holdings WHERE vault_id=?", (v["id"],)).fetchone()[0]
    contrib = _contributions(conn, v, imported)
    out.update(value_cents=(total + contrib) if hs else None, day_cents=day, imported_at=imported, contrib_cents=contrib,
               holdings=rows, price_time=max(times) if times else None, price_missing=stale)
    return out


def snapshot(conn, vault_id: int, cents: int, day: str | None = None) -> None:
    """Remember a holdings vault's value for the day (for the history chart); never overrides a typed one."""
    day = day or clock.household_today(None).isoformat()
    conn.execute("""INSERT INTO vault_balances(vault_id, day, cents, typed) VALUES (?,?,?,0)
                    ON CONFLICT(vault_id, day) DO UPDATE SET cents=excluded.cents WHERE vault_balances.typed=0""",
                 (vault_id, day, cents))


def history(conn, vault_ids: list[int], signs: dict[int, int], extra_now: int = 0, days: int = 400,
            today: dt.date | None = None) -> list[dict]:
    """Net worth by day: each vault's last known value carried forward, from its first record."""
    if not vault_ids:
        return []
    since = ((today or clock.household_today(None)) - dt.timedelta(days=days)).isoformat()
    rows = conn.execute(f"""SELECT vault_id, day, cents FROM vault_balances WHERE vault_id IN ({','.join('?' * len(vault_ids))})
                            AND day >= ? ORDER BY day, typed DESC""", (*vault_ids, since)).fetchall()
    by_day: dict[str, list] = {}
    for r in rows:   # typed rows sort first within a day, so a typed value wins over a snapshot
        by_day.setdefault(r["day"], []).append(r)
    last: dict[int, int] = {}
    out: list[dict] = []
    for day in sorted(by_day):
        seen = set()
        for r in by_day[day]:
            if r["vault_id"] not in seen:
                last[r["vault_id"]] = signs.get(r["vault_id"], 1) * r["cents"]
                seen.add(r["vault_id"])
        out.append({"day": day, "cents": sum(last.values()) + extra_now})
    return out
