"""Cards page: credit card exports and a rewards analysis.

Read-only as far as the budget goes: card purchases live in their own tables (card_txns) and
never touch categories, months or entries. The page answers "what do I spend in each of the
bank's categories, which card pays most for it, and where did the other card get used?".

Rates are what the person types in: % back for cash cards, points per dollar for points cards,
with a value per point in cents so the two compare. Rewards are estimates: the bank decides the
real rate from the store's merchant code, which its category label usually (not always) follows.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
from collections import defaultdict

from .core import BudgetError

MAX_RATE = 100.0          # 100% back or 100 points a dollar: anything above is a typo
MAX_POINT_CENTS = 10.0
UNCATEGORIZED = "Uncategorized"

# Card payments and the bank's own charges aren't purchases: left out at import.
PAYMENT_DESC = re.compile(r"\b(autopay|payment|pymt|thank you|online pmt|epay)\b", re.I)
PAYMENT_CAT = re.compile(r"payment", re.I)
FEE_CAT = re.compile(r"\b(fee|interest)\b", re.I)
FEE_DESC = re.compile(r"\b(interest charge|late fee|annual fee|membership fee|finance charge)\b", re.I)
# Stores people think of as grocery shopping. When a card pays a grocery bonus and the bank labels one
# of these something else (superstores and warehouse clubs usually are), the miss gets a note.
GROCER = re.compile(r"\b(walmart|wal-mart|wm supercenter|target|costco|sam'?s club|bj'?s whole|king soopers|kroger|safeway|"
                    r"albertsons|sprouts|whole foods|trader joe|aldi|natural grocers|smith'?s food|fred meyer|ralphs|"
                    r"publix|h-e-b|heb|winco|meijer|wegmans|food lion|giant eagle|hy-vee|stop & shop|harris teeter)\b", re.I)
GROCERY_CAT = re.compile(r"grocer", re.I)


# Store names: one name per store however the bank prints it ("COSTCO WHSE #0675" and "COSTCO WHSE #1030"
# are both Costco). Payment-processor prefixes, store numbers and a few filler words come off.
_PROCESSOR = re.compile(r"^(sq|tst|sp|py|dd|pp|paypal|square|toast|clover)\s*\*\s*", re.I)
_FILLER = re.compile(r"\b(whse|wholesale|supercenter|superctr|super center|store|stores|inc|llc|corp|mktpl|mktp|marketplace|us|usa)\b", re.I)
_ALIASES = [(re.compile(r"^(amzn|amazon)\b", re.I), "Amazon"), (re.compile(r"^(wm|wal-?mart)\b", re.I), "Walmart")]
_SMALL = {"of", "and", "the", "at", "on", "for", "to", "in"}


def store_name(description: str) -> str:
    s = " ".join((description or "").split())
    s = _PROCESSOR.sub("", s)
    for pat, name in _ALIASES:
        if pat.search(s):
            return name
    s = s.split("*")[0]
    s = re.sub(r"#\s*\S*", " ", s)                       # "#0675", "# 12"
    s = re.sub(r"(?<![\w&-])[a-z]{1,2}-\d{2,}(?![\w&-])", " ", s, flags=re.I)   # "T-1918"
    s = re.sub(r"(?<![\w&-])\d[\d-]{2,}(?![\w&-])", " ", s)   # store and phone numbers (not the 7 in 7-Eleven)
    s = re.sub(r"\s\d+\s*$", " ", s)                      # a short store number at the end
    s = _FILLER.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -.,'&/")
    if not s:
        return (description or "").strip()[:60] or "(no description)"
    words = s.lower().split(" ")
    cap = lambda w: re.sub(r"(^|[&/-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), w)
    return " ".join(w if i and w in _SMALL else cap(w) for i, w in enumerate(words))[:60]


def clean_last4(text: str) -> str:
    """'4821, 9912' -> '4821,9912'. Each must be 4 digits."""
    parts = [p.strip() for p in re.split(r"[,\s]+", text or "") if p.strip()]
    for p in parts:
        if not re.fullmatch(r"\d{4}", p):
            raise BudgetError(f"“{p[:12]}” isn't the last 4 digits of a card")
    return ",".join(dict.fromkeys(parts))


def _check_rate(rate: float, what: str) -> float:
    if not (0 <= rate <= MAX_RATE):   # also refuses NaN and infinity
        raise BudgetError(f"{what}: enter a rate from 0 to {MAX_RATE:g}")
    return round(float(rate), 4)


def save_card(conn: sqlite3.Connection, card_id: int | None, *, name: str, last4: str = "", unit: str = "cash",
              base_rate: float = 1, point_cents: float = 1, rates: list[tuple[str, float]] = ()) -> int:
    name = " ".join((name or "").split())
    if not name:
        raise BudgetError("Give the card a name")
    if unit not in ("cash", "points"):
        raise BudgetError("A card earns cash back or points")
    if not (0 < point_cents <= MAX_POINT_CENTS):
        raise BudgetError(f"A point is worth between 0 and {MAX_POINT_CENTS:g} cents")
    base_rate = _check_rate(base_rate, "Everything else")
    last4 = clean_last4(last4)
    others = conn.execute("SELECT name, last4 FROM cards WHERE id IS NOT ?", (card_id,)).fetchall()
    for o in others:
        clash = set(filter(None, o["last4"].split(","))) & set(filter(None, last4.split(",")))
        if clash:
            raise BudgetError(f"···{min(clash)} is already on {o['name']}")
    seen, clean = set(), []
    for cat, rate in rates:
        cat = " ".join((cat or "").split())[:60]
        if not cat:
            continue
        if cat.lower() in seen:
            raise BudgetError(f"{cat} is listed twice")
        seen.add(cat.lower())
        clean.append((cat, _check_rate(rate, cat)))
    if card_id is None:
        sort = conn.execute("SELECT COALESCE(max(sort), 0) + 1 FROM cards").fetchone()[0]
        card_id = conn.execute("INSERT INTO cards(name, last4, unit, base_rate, point_cents, sort) VALUES (?,?,?,?,?,?)",
                               (name, last4, unit, base_rate, point_cents, sort)).lastrowid
    else:
        if not conn.execute("SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
            raise BudgetError("That card doesn't exist")
        conn.execute("UPDATE cards SET name=?, last4=?, unit=?, base_rate=?, point_cents=? WHERE id=?",
                     (name, last4, unit, base_rate, point_cents, card_id))
        conn.execute("DELETE FROM card_rates WHERE card_id=?", (card_id,))
    conn.executemany("INSERT INTO card_rates(card_id, bank_category, rate) VALUES (?,?,?)", [(card_id, c, r) for c, r in clean])
    return card_id


def list_cards(conn: sqlite3.Connection) -> dict:
    cards = []
    for c in conn.execute("SELECT * FROM cards ORDER BY sort, id"):
        st = conn.execute("SELECT count(*) AS n, min(date) AS first, max(date) AS last FROM card_txns WHERE card_id=?", (c["id"],)).fetchone()
        cards.append({**dict(c), "last4": [x for x in c["last4"].split(",") if x],
                      "rates": [{"bank_category": r["bank_category"], "rate": r["rate"]} for r in
                                conn.execute("SELECT bank_category, rate FROM card_rates WHERE card_id=? ORDER BY rate DESC, bank_category", (c["id"],))],
                      "purchases": st["n"], "first": st["first"], "last": st["last"]})
    cats = [r[0] for r in conn.execute("SELECT DISTINCT bank_category FROM card_txns WHERE bank_category != '' ORDER BY 1")]
    return {"cards": cards, "bank_categories": cats}


def _valid_date(s: str) -> str:
    try:
        return dt.date.fromisoformat(s).isoformat()
    except (TypeError, ValueError):
        raise BudgetError(f"“{str(s)[:20]}” isn't a date")


def import_rows(conn: sqlite3.Connection, rows: list[dict]) -> dict:
    """rows: {card_id, date, description, bank_category, amount_cents (+ purchase, - refund/payment), src}.
    Payments, interest and fees are left out; rows already imported are skipped. `src` says which export
    file a row came from: identical rows are numbered within their own file, so two overlapping exports
    imported together still count the overlap once."""
    cards = {r[0] for r in conn.execute("SELECT id FROM cards")}
    out = {"added": 0, "already": 0, "payments": 0, "fees": 0}
    counts: dict[tuple, int] = defaultdict(int)
    for i, r in enumerate(rows, 1):
        if r["card_id"] not in cards:
            raise BudgetError(f"Row {i}: pick which card it's from")
        desc = " ".join((r.get("description") or "").split())[:200]
        cat = " ".join((r.get("bank_category") or "").split())[:60]
        cents = int(r["amount_cents"])
        if not cents:
            continue
        date = _valid_date(r["date"])
        if cents < 0 and (PAYMENT_CAT.search(cat) or PAYMENT_DESC.search(desc)):
            out["payments"] += 1
            continue
        if FEE_CAT.search(cat) or FEE_DESC.search(desc):
            out["fees"] += 1
            continue
        key = (r["card_id"], date, desc, cents)
        counts[key + (r.get("src", 0),)] += 1
        cur = conn.execute("INSERT OR IGNORE INTO card_txns(card_id, date, description, bank_category, amount_cents, dup_n) "
                           "VALUES (?,?,?,?,?,?)", (*key[:3], cat, cents, counts[key + (r.get("src", 0),)]))
        out["added" if cur.rowcount else "already"] += 1
    return out


def _rate_in_units(card: dict, cat: str) -> float:
    return card["rates"].get(cat.lower(), card["base_rate"])


def _value(card: dict, cat: str) -> float:
    """Cents earned per dollar spent in this category."""
    r = _rate_in_units(card, cat)
    return r if card["unit"] == "cash" else r * card["point_cents"]


def summary(conn: sqlite3.Connection, months: int = 12) -> dict:
    """Spending by the bank's category over the last `months` months of imported purchases (0 = all),
    which card is best for each, and what using the other card cost."""
    cards = {}
    for c in conn.execute("SELECT * FROM cards ORDER BY sort, id"):
        cards[c["id"]] = {"id": c["id"], "name": c["name"], "unit": c["unit"], "base_rate": c["base_rate"],
                          "point_cents": c["point_cents"], "sort": c["sort"],
                          "rates": {r["bank_category"].lower(): r["rate"] for r in conn.execute(
                              "SELECT bank_category, rate FROM card_rates WHERE card_id=?", (c["id"],))}}
    last = conn.execute("SELECT max(date) FROM card_txns").fetchone()[0]
    empty = {"start": None, "end": None, "months": months, "cards": list(cards.values()), "purchases": 0,
             "spent": 0, "earned": 0, "best": 0, "missed": 0, "categories": [], "cheat": [],
             "misses": {"count": 0, "total": 0, "list": []}, "stores": [], "monthly": [],
             "right": {"purchases": 0, "of_purchases": 0, "cents": 0, "of_cents": 0}}
    if not cards or not last:
        return empty
    end = dt.date.fromisoformat(last)
    if months > 0:
        y, m = end.year, end.month - months + 1
        while m < 1:
            y, m = y - 1, m + 12
        start = dt.date(y, m, 1).isoformat()
    else:
        start = conn.execute("SELECT min(date) FROM card_txns").fetchone()[0]
    txns = conn.execute("SELECT * FROM card_txns WHERE date BETWEEN ? AND ? ORDER BY date DESC, id DESC", (start, last)).fetchall()
    order = sorted(cards.values(), key=lambda c: (c["sort"], c["id"]))

    def best_for(cat):  # highest value; a tie goes to the card listed first
        return max(order, key=lambda c: (_value(c, cat), -order.index(c)))

    cats: dict[str, dict] = {}
    spent_card = defaultdict(int)
    earned_card = defaultdict(float)
    # "Right card": purchases (not refunds) on a card that pays at least as much as the best one there.
    right = {"purchases": 0, "of_purchases": 0, "cents": 0, "of_cents": 0}
    right_card = defaultdict(lambda: [0, 0])     # card id -> [right purchases, purchases]
    monthly = defaultdict(lambda: [0, 0])        # 'YYYY-MM' -> [right purchases, purchases]
    stores: dict[str, dict] = {}
    earned = 0.0
    misses = []
    for t in txns:
        cat = t["bank_category"] or UNCATEGORIZED
        card = cards[t["card_id"]]
        best = best_for(cat)
        c = cats.setdefault(cat.lower(), {"name": cat, "spent": 0, "by_card": defaultdict(int), "missed": 0.0, "purchases": 0,
                                          "bought": 0, "right_cents": 0, "wrong": 0})
        c["spent"] += t["amount_cents"]
        c["by_card"][card["id"]] += t["amount_cents"]
        c["purchases"] += t["amount_cents"] > 0
        spent_card[card["id"]] += t["amount_cents"]
        e = t["amount_cents"] * _value(card, cat) / 100
        b = t["amount_cents"] * _value(best, cat) / 100
        earned += e
        earned_card[card["id"]] += e
        if t["amount_cents"] > 0:
            ok = b - e <= 1e-9
            c["bought"] += t["amount_cents"]
            c["right_cents"] += t["amount_cents"] if ok else 0
            right["of_purchases"] += 1
            right["of_cents"] += t["amount_cents"]
            right["purchases"] += ok
            right["cents"] += t["amount_cents"] if ok else 0
            right_card[card["id"]][0] += ok
            right_card[card["id"]][1] += 1
            c["wrong"] += not ok
            monthly[t["date"][:7]][0] += ok
            monthly[t["date"][:7]][1] += 1
            name = store_name(t["description"])
            st = stores.setdefault(name.lower(), {"store": name, "spent": 0, "purchases": 0, "right": 0, "by_cat": defaultdict(int)})
            st["spent"] += t["amount_cents"]
            st["purchases"] += 1
            st["right"] += ok
            st["by_cat"][cat] += t["amount_cents"]
        if t["amount_cents"] > 0 and b - e > 1e-9:
            c["missed"] += b - e
            grocer = (not GROCERY_CAT.search(cat) and GROCER.search(t["description"] or "")
                      and any(GROCERY_CAT.search(k) for x in cards.values() for k in x["rates"]))
            misses.append({"date": t["date"], "description": t["description"], "store": store_name(t["description"]), "bank_category": cat,
                           "amount_cents": t["amount_cents"], "card_id": card["id"], "best_card_id": best["id"],
                           "used_rate": _rate_in_units(card, cat), "best_rate": _rate_in_units(best, cat),
                           "lost_cents": round(b - e, 2), "grocer_label": bool(grocer)})
    misses.sort(key=lambda x: (-x["lost_cents"], x["date"]))
    missed = sum(m["lost_cents"] for m in misses)

    out_cats = []
    for c in sorted(cats.values(), key=lambda c: -c["spent"]):
        best = best_for(c["name"])
        out_cats.append({"name": c["name"], "spent": c["spent"], "purchases": c["purchases"],
                         "by_card": {str(k): v for k, v in c["by_card"].items()},
                         "best_card_id": best["id"], "best_rate": _rate_in_units(best, c["name"]),
                         "missed": round(c["missed"]), "bought": c["bought"], "right_cents": c["right_cents"], "wrong": c["wrong"]})

    # Where you shop: your biggest stores, the card for each (by the category most of its spending is in).
    out_stores = []
    for st in sorted(stores.values(), key=lambda x: -x["spent"])[:12]:
        cat = max(st["by_cat"].items(), key=lambda kv: kv[1])[0]
        best = best_for(cat)
        out_stores.append({"store": st["store"], "spent": st["spent"], "purchases": st["purchases"], "right": st["right"],
                           "bank_category": cat, "best_card_id": best["id"], "best_rate": _rate_in_units(best, cat)})

    # "Use this card for": bonus lines first, then the card with the best everyday rate for the rest.
    everyday = max(order, key=lambda c: (c["base_rate"] if c["unit"] == "cash" else c["base_rate"] * c["point_cents"], -order.index(c)))
    lines: dict[tuple, list] = {}
    for c in out_cats:
        if c["spent"] <= 0:
            continue
        if c["best_card_id"] == everyday["id"] and c["best_rate"] == everyday["base_rate"]:
            continue
        lines.setdefault((c["best_card_id"], c["best_rate"]), []).append(c["name"])
    cheat = [{"card_id": k[0], "rate": k[1], "categories": v} for k, v in lines.items()]
    cheat.append({"card_id": everyday["id"], "rate": everyday["base_rate"], "categories": [], "everything_else": True})

    return {"start": start, "end": last, "months": months, "purchases": sum(1 for t in txns if t["amount_cents"] > 0),
            "cards": [{**{k: v for k, v in c.items() if k != "rates"}, "spent": spent_card[c["id"]],
                       "earned": round(earned_card[c["id"]]), "right_purchases": right_card[c["id"]][0],
                       "purchases": right_card[c["id"]][1]} for c in order],
            "right": right,
            # Missed counts purchases only (a refund on the "wrong" card isn't a loss), so best = earned + missed.
            "spent": sum(t["amount_cents"] for t in txns), "earned": round(earned), "best": round(earned + missed),
            "missed": round(missed), "categories": out_cats, "cheat": cheat,
            "misses": {"count": len(misses), "total": round(missed), "list": misses[:5000]},
            "stores": out_stores,
            "monthly": [{"ym": k, "right": v[0], "purchases": v[1]} for k, v in sorted(monthly.items())]}
