"""Cards page (app/cards.py): importing card exports and the rewards analysis, worked by hand."""
from fastapi.testclient import TestClient

from app import accounts, cards, main
from app.core import BudgetError
from tests.test_api import H, client, login, make_household  # noqa: F401 (fixture)

import pytest

SAVOR = {"name": "Savor", "last4": "4821", "unit": "cash", "base_rate": 1,
         "rates": [{"bank_category": "Dining", "rate": 3}, {"bank_category": "Grocery", "rate": 3}]}
VX = {"name": "Venture X", "last4": "7710, 7711", "unit": "points", "base_rate": 2, "point_cents": 1}


def rows(s, v):
    return [
        {"card_id": s, "date": "2026-01-03", "description": "KING SOOPERS #0012", "bank_category": "Grocery", "amount_cents": 10000},
        {"card_id": s, "date": "2026-01-04", "description": "WALMART SUPERCENTER #1847", "bank_category": "Merchandise", "amount_cents": 5000},
        {"card_id": v, "date": "2026-01-05", "description": "CHIPOTLE 2291", "bank_category": "Dining", "amount_cents": 2000},
        {"card_id": v, "date": "2026-01-06", "description": "AMAZON MKTPL", "bank_category": "Merchandise", "amount_cents": 3000},
        {"card_id": v, "date": "2026-01-09", "description": "AMAZON MKTPL", "bank_category": "Merchandise", "amount_cents": -1000},  # refund
        {"card_id": v, "date": "2026-01-10", "description": "CAPITAL ONE AUTOPAY PYMT", "bank_category": "Payment/Credit", "amount_cents": -50000},
        {"card_id": s, "date": "2026-01-11", "description": "INTEREST CHARGE:PURCHASES", "bank_category": "Fee/Interest Charge", "amount_cents": 500},
        {"card_id": s, "date": "2026-01-12", "description": "COFFEE SHOP", "bank_category": "Dining", "amount_cents": 500},
        {"card_id": s, "date": "2026-01-12", "description": "COFFEE SHOP", "bank_category": "Dining", "amount_cents": 500},  # a second, real one
        {"card_id": s, "date": "2025-01-15", "description": "KING SOOPERS #0012", "bank_category": "Grocery", "amount_cents": 100000},  # > 12 months back
    ]


def test_import_and_summary_by_hand(client):
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    v = client.post("/api/cards", headers=H, json=VX).json()["id"]
    r = client.post("/api/cards/import", headers=H, json={"rows": rows(s, v)}).json()
    assert r == {"added": 8, "already": 0, "payments": 1, "fees": 1}
    # The same export again, plus a newer one that overlaps: only the third coffee is new.
    again = rows(s, v) + [{"card_id": s, "date": "2026-01-12", "description": "COFFEE SHOP", "bank_category": "Dining", "amount_cents": 500}]
    assert client.post("/api/cards/import", headers=H, json={"rows": again}).json() == {"added": 1, "already": 8, "payments": 1, "fees": 1}

    d = client.get("/api/cards/summary?months=12").json()
    assert (d["start"], d["end"]) == ("2025-02-01", "2026-01-12")     # last 12 months of what's imported
    # spent 100 + 50 + 20 + 30 - 10 + 3 coffees 15 = 205.00
    assert d["spent"] == 20500 and d["purchases"] == 7
    # earned: 3.00 + 0.50 + 0.40 + 0.60 - 0.20 + 3 x 0.15 = 4.75; missed: Walmart 0.50 + Chipotle 0.20
    assert (d["earned"], d["missed"], d["best"]) == (475, 70, 545)
    by = {c["name"]: c for c in d["categories"]}
    assert [c["name"] for c in d["categories"]] == ["Grocery", "Merchandise", "Dining"]
    assert by["Merchandise"]["spent"] == 7000 and by["Merchandise"]["by_card"] == {str(s): 5000, str(v): 2000}
    assert (by["Merchandise"]["best_card_id"], by["Merchandise"]["best_rate"], by["Merchandise"]["missed"]) == (v, 2, 50)
    assert (by["Dining"]["best_card_id"], by["Dining"]["best_rate"], by["Dining"]["missed"]) == (s, 3, 20)
    assert d["cheat"] == [{"card_id": s, "rate": 3, "categories": ["Grocery", "Dining"]},
                          {"card_id": v, "rate": 2, "categories": [], "everything_else": True}]
    top = d["misses"]["list"]
    assert d["misses"]["count"] == 2 and [m["description"] for m in top] == ["WALMART SUPERCENTER #1847", "CHIPOTLE 2291"]
    assert top[0]["grocer_label"] is True and top[1]["grocer_label"] is False
    assert [m["store"] for m in top] == ["Walmart", "Chipotle"]
    assert {c["name"]: c["wrong"] for c in d["categories"]} == {"Grocery": 0, "Merchandise": 1, "Dining": 1}
    # Where you shop: purchases only (Amazon's refund isn't spending at a store), biggest first.
    assert [(x["store"], x["spent"], x["purchases"], x["right"], x["best_card_id"]) for x in d["stores"]] == [
        ("King Soopers", 10000, 1, 1, s), ("Walmart", 5000, 1, 0, v), ("Amazon", 3000, 1, 1, v),
        ("Chipotle", 2000, 1, 0, s), ("Coffee Shop", 1500, 3, 3, s)]
    assert d["monthly"] == [{"ym": "2026-01", "right": 5, "purchases": 7}]
    assert (top[0]["lost_cents"], top[0]["used_rate"], top[0]["best_rate"], top[0]["best_card_id"]) == (50, 1, 2, v)
    assert {c["name"]: (c["spent"], c["earned"]) for c in d["cards"]} == {"Savor": (16500, 395), "Venture X": (4000, 80)}
    # Right card: Walmart (Savor) and Chipotle (Venture X) weren't; King Soopers, Amazon and 3 coffees were.
    # Dollars are purchases only (the refund isn't counted): 100 + 30 + 15 right of 215.
    assert d["right"] == {"purchases": 5, "of_purchases": 7, "cents": 14500, "of_cents": 21500}
    assert {c["name"]: (c["right_purchases"], c["purchases"]) for c in d["cards"]} == {"Savor": (4, 5), "Venture X": (1, 2)}
    assert {c["name"]: (c["right_cents"], c["bought"]) for c in d["categories"]} == {
        "Grocery": (10000, 10000), "Merchandise": (3000, 8000), "Dining": (1500, 3500)}

    every = client.get("/api/cards/summary?months=0").json()
    assert every["start"] == "2025-01-15" and every["spent"] == 120500
    assert client.get("/api/cards/summary?months=999").json()["months"] == 12   # anything odd falls back to 12

    lst = client.get("/api/cards").json()
    assert lst["bank_categories"] == ["Dining", "Grocery", "Merchandise"]
    assert [(c["name"], c["last4"], c["purchases"]) for c in lst["cards"]] == [("Savor", ["4821"], 6), ("Venture X", ["7710", "7711"], 3)]


def test_points_value_and_rate_changes(client):
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    v = client.post("/api/cards", headers=H, json={**VX, "point_cents": 1.6}).json()["id"]
    client.post("/api/cards/import", headers=H, json={"rows": rows(s, v)[:3]})
    d = client.get("/api/cards/summary").json()
    # At 1.6 cents a mile Venture X is worth 3.2% everywhere: it beats Savor even at the grocery store.
    by = {c["name"]: c for c in d["categories"]}
    assert by["Grocery"]["best_card_id"] == v and by["Grocery"]["missed"] == 20
    assert d["cheat"] == [{"card_id": v, "rate": 2, "categories": [], "everything_else": True}]
    # At 1.5 cents both pay 3% at the grocery store: a tie goes to the card listed first, and isn't a miss.
    # Walmart on Savor (1%) against Venture X's 3% is the only miss: 50.00 x 2% = 1.00.
    client.put(f"/api/cards/{v}", headers=H, json={**VX, "point_cents": 1.5})
    d = client.get("/api/cards/summary").json()
    assert {c["name"]: c["best_card_id"] for c in d["categories"]}["Grocery"] == s and d["missed"] == 100


def test_card_rules(client, tmp_path):
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    bad = lambda **kw: client.post("/api/cards", headers=H, json={**VX, **kw})
    assert "already on Savor" in bad(last4="4821").json()["detail"]
    assert "last 4" in bad(last4="12345").json()["detail"]
    assert "0 to 100" in bad(base_rate=150).json()["detail"] and "0 to 100" in bad(rates=[{"bank_category": "Dining", "rate": -1}]).json()["detail"]
    assert "cents" in bad(unit="points", point_cents=0).json()["detail"] and bad(unit="gold").status_code == 422
    assert "twice" in bad(rates=[{"bank_category": "Dining", "rate": 3}, {"bank_category": "dining", "rate": 2}]).json()["detail"]
    assert bad(name="savor").status_code in (400, 409)          # names are unique, case aside
    # Rows for a card that isn't there: nothing is saved.
    r = client.post("/api/cards/import", headers=H, json={"rows": rows(s, 999)})
    assert r.status_code == 400 and client.get("/api/cards").json()["cards"][0]["purchases"] == 0
    r = client.post("/api/cards/import", headers=H, json={"rows": [{**rows(s, s)[0], "date": "2026-02-30"}]})
    assert r.status_code == 400 and "date" in r.json()["detail"]
    # Delete just the purchases, then the card.
    client.post("/api/cards/import", headers=H, json={"rows": rows(s, s)})
    assert client.delete(f"/api/cards/{s}?purchases_only=true", headers=H).json()["deleted_purchases"] == 8
    assert client.get("/api/cards").json()["cards"][0]["purchases"] == 0
    client.post("/api/cards/import", headers=H, json={"rows": rows(s, s)})
    assert client.delete(f"/api/cards/{s}", headers=H).json()["deleted_purchases"] == 8
    assert client.get("/api/cards").json()["cards"] == [] and client.delete(f"/api/cards/{s}", headers=H).status_code == 404
    assert client.get("/api/cards/summary").json()["categories"] == []


def test_overlapping_files_in_one_import(client):
    """Two exports that share a week, imported together: the shared rows count once, but two real
    identical purchases inside one file stay two."""
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    coffee = {"card_id": s, "date": "2026-01-12", "description": "COFFEE SHOP", "bank_category": "Dining", "amount_cents": 500}
    shop = {"card_id": s, "date": "2026-01-13", "description": "SPROUTS", "bank_category": "Grocery", "amount_cents": 4000}
    first = [{**coffee, "src": 0}, {**coffee, "src": 0}, {**shop, "src": 0}]
    second = [{**coffee, "src": 1}, {**coffee, "src": 1}, {**shop, "src": 1}, {**shop, "date": "2026-01-20", "src": 1}]
    assert client.post("/api/cards/import", headers=H, json={"rows": first + second}).json()["added"] == 4
    assert client.get("/api/cards").json()["cards"][0]["purchases"] == 4


def test_import_retry_saves_once(client):
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    hk = {**H, "Idempotency-Key": "card-import-1"}
    one = client.post("/api/cards/import", headers=hk, json={"rows": rows(s, s)[:2]}).json()
    two = client.post("/api/cards/import", headers=hk, json={"rows": rows(s, s)[:2]}).json()
    assert one == two == {"added": 2, "already": 0, "payments": 0, "fees": 0}


def test_households_dont_see_each_others_cards(client, tmp_path):
    login(client)
    s = client.post("/api/cards", headers=H, json=SAVOR).json()["id"]
    client.post("/api/cards/import", headers=H, json={"rows": rows(s, s)})
    make_household(tmp_path, "Other", "kim")
    other = TestClient(main.app)
    assert other.post("/api/login", headers=H, json={"username": "kim", "password": "correct horse battery"}).status_code == 200
    assert other.get("/api/cards").json() == {"cards": [], "bank_categories": []}
    assert other.get("/api/cards/summary").json()["spent"] == 0
    assert other.delete(f"/api/cards/{s}", headers=H).status_code == 404
    assert other.put(f"/api/cards/{s}", headers=H, json=VX).status_code == 400
    assert client.get("/api/cards").json()["cards"][0]["purchases"] == 8


def test_cards_never_touch_the_budget(tmp_path):
    make_household(tmp_path, "Hand", "sam")
    conn = accounts.open_household(tmp_path, 1)
    before = [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("transactions", "month_budgets", "categories")]
    cid = cards.save_card(conn, None, name="Savor", last4="4821", rates=[("Dining", 3)])
    cards.import_rows(conn, rows(cid, cid))
    assert [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("transactions", "month_budgets", "categories")] == before
    with pytest.raises(BudgetError):
        cards.clean_last4("48a1")
    assert cards.clean_last4(" 4821, 4821 9912 ") == "4821,9912"


def test_store_names():
    n = cards.store_name
    assert n("COSTCO WHSE #0675") == n("COSTCO WHSE #1030") == "Costco"
    assert n("WALMART SUPERCENTER #1847") == n("WM SUPERCENTER #12") == "Walmart"
    assert n("AMAZON MKTPL*2K4T") == n("AMZN Mktp US*1A2B3") == "Amazon"
    assert n("SQ *BLUE BOTTLE COFFEE") == "Blue Bottle Coffee" and n("TST* LOCAL TAQUERIA") == "Local Taqueria"
    assert n("7-ELEVEN 3321") == "7-Eleven" and n("KUM&GO #0451") == "Kum&Go" and n("IN-N-OUT BURGER 123") == "In-N-Out Burger"
    assert n("KING OF THE HILL 55") == "King of the Hill" and n("") == "(no description)"
    assert n("TARGET T-1918") == "Target" and n("TARGET 00012") == "Target"
