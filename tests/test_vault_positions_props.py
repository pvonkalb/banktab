"""Property and boundary tests for reading a brokerage positions export and price response.

Broker CSVs vary by provider, and people paste all sorts of things into the import box. Every
input must either import with totals that add up or fail with a message a person can act on; it
must never take the server down.
"""
import json

import pytest
from hypothesis import given, settings, strategies as st

from app import vaults as V
from tests.test_api import H, client, login  # noqa: F401  (client is a fixture)


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    dollars, rest = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{rest:02d}"


@settings(max_examples=200, deadline=None)
@given(cents=st.integers(min_value=-10**10, max_value=10**10))
def test_num_reads_formatted_money_exactly(cents):
    # Brokerage exports write negatives in parentheses or with a minus sign, sometimes a real minus.
    if cents < 0:
        text = f"({money(-cents)})"
    else:
        text = money(cents)
    got = V._num(text)
    assert got is not None
    assert round(got * 100) == cents
    # The same amount with a Unicode minus and without dollar signs.
    plain = money(cents).replace("$", "").replace("-", "−")
    got2 = V._num(plain)
    assert got2 is not None and round(got2 * 100) == cents


@settings(max_examples=300, deadline=None)
@given(st.text(max_size=60))
def test_num_never_raises_and_stays_a_real_number(text):
    v = V._num(text)
    assert v is None or (isinstance(v, float) and v == v and abs(v) <= 1e12)


@pytest.mark.parametrize("text,want", [
    ("", None), ("   ", None), ("--", None), ("-", None), ("n/a", None), ("N/A", None),
    ("$1,234.56", 1234.56), ("(12.50)", -12.5), ("($1,234.56)", -1234.56), ("12.5%", 12.5),
    ("nan", None), ("NaN", None), ("inf", None), ("-inf", None), ("1e13", None), ("1e12", 1e12),
    ("abc", None), ("$", None), ("12.34.56", None),
])
def test_num_edge_values(text, want):
    assert V._num(text) == want


# Pasting arbitrary text (a web page, an email, a photo's bytes decoded as text) must end in a
# clear message or a usable import, never an unhandled error.
_CSV_CHARS = st.sampled_from("SymbolDescription,QuantityPriceValueCurrent0123456789.$-() \n\t\"'%*abcXYZ")
@settings(max_examples=250, deadline=None)
@given(st.text(alphabet=_CSV_CHARS, max_size=200))
def test_any_pasted_text_is_read_or_refused_with_a_message(text):
    try:
        p = V.parse_positions(text)
    except ValueError as e:
        assert str(e)
        return
    assert sum(a["total_cents"] for a in p["accounts"]) == sum(r["value_cents"] for r in p["rows"])
    assert all(r["value_cents"] >= 0 for r in p["rows"])
    assert sum(a["count"] for a in p["accounts"]) == len(p["rows"])


@settings(max_examples=120, deadline=None)
@given(rows=st.lists(st.tuples(st.sampled_from(["VTI", "BND", "FXAIX", "aapl", "BRK.B", "SPAXX"]),
                               st.integers(min_value=0, max_value=10**9)), min_size=1, max_size=8))
def test_imported_totals_are_exactly_the_sum_of_their_rows(rows):
    lines = ["Symbol,Description,Current Value"]
    for i, (sym, cents) in enumerate(rows):
        lines.append(f'"{sym}","Fund {i}","{money(cents)}"')
    p = V.parse_positions("\n".join(lines))
    assert [r["value_cents"] for r in p["rows"]] == [c for _, c in rows]
    assert sum(a["total_cents"] for a in p["accounts"]) == sum(c for _, c in rows)
    assert p["skipped"] == 0


def test_rows_without_a_value_are_skipped_but_a_file_of_only_them_is_refused():
    p = V.parse_positions("Symbol,Description,Current Value\nVTI,Total market,$100.00\nNOTE,See disclosure,n/a\n")
    assert [r["label"] for r in p["rows"]] == ["VTI"] and p["skipped"] == 1
    with pytest.raises(ValueError, match="no positions"):
        V.parse_positions("Symbol,Description,Current Value\nNOTE,See disclosure,n/a\n")


def test_header_can_sit_below_a_few_lines_of_preamble_and_blank_cells():
    text = ("Positions as of today\n\n\n"
            "Symbol,Description,Quantity,Last Price,Current Value\n"
            "VTI,Total Stock Market,10,$10.00,\n"
            "BND,Total Bond Market,10,$73.20,\n")
    p = V.parse_positions(text)
    # A row with a quantity and a price but no value gets quantity x price.
    assert [(r["label"], r["value_cents"]) for r in p["rows"]] == [("VTI", 10000), ("BND", 73200)]


def test_a_negative_row_is_refused_with_the_row_named():
    with pytest.raises(ValueError, match="Short Sale") as e:
        V.parse_positions("Symbol,Description,Quantity,Last Price,Current Value\nTSLA,Short Sale,5,$200.00,-$1,000.00\n")
    assert "negative" in str(e.value)


class _Reply:
    def __init__(self, data: bytes):
        self.data = data

    def read(self, n: int) -> bytes:
        return self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _price_reply(monkeypatch, chart: dict):
    body = json.dumps({"chart": {"result": [chart]}}).encode()
    monkeypatch.setattr(V.urllib.request, "urlopen", lambda req, timeout=0: _Reply(body))


def test_price_uses_last_close_and_previous_close(monkeypatch):
    _price_reply(monkeypatch, {"meta": {}, "timestamp": [100, 200],
                               "indicators": {"quote": [{"close": [None, 10.0, 11.5]}]}})
    assert V._fetch_one("VTI") == {"price": 11.5, "prev": 10.0, "market_time": 200}


def test_price_prefers_market_price_and_time_when_present(monkeypatch):
    _price_reply(monkeypatch, {"meta": {"regularMarketPrice": 12.0, "regularMarketTime": 300},
                               "timestamp": [100, 200], "indicators": {"quote": [{"close": [10.0, 11.5]}]}})
    assert V._fetch_one("VTI") == {"price": 12.0, "prev": 10.0, "market_time": 300}


@pytest.mark.parametrize("chart", [
    {"meta": {"currency": "EUR"}, "timestamp": [1], "indicators": {"quote": [{"close": [10.0]}]}},
    {"meta": {}, "timestamp": [1], "indicators": {"quote": [{"close": [None]}]}},
    {"meta": {"regularMarketPrice": 2e7}, "timestamp": [1], "indicators": {"quote": [{"close": [10.0]}]}},
    {"meta": {}},
])
def test_price_is_none_when_the_service_answer_is_unusable(monkeypatch, chart):
    _price_reply(monkeypatch, chart)
    assert V._fetch_one("VTI") is None


def test_price_is_none_when_the_service_is_down(monkeypatch):
    def boom(req, timeout=0):
        raise OSError("offline")
    monkeypatch.setattr(V.urllib.request, "urlopen", boom)
    assert V._fetch_one("VTI") is None


def test_a_long_quoted_field_is_refused_with_a_message_not_a_500(client):
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "401k", "kind": "retire", "valued": "holdings"}).json()["id"]
    # A person pastes a 200 KB page into the positions box. The field limit is 2 MB, so this is allowed in.
    text = 'Symbol,Description,Quantity,Last Price,Current Value\nAAPL,"' + "A" * 200_000 + '",1,$10,$20\n'
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": text})
    assert r.status_code == 400
    assert r.json().get("detail")


def test_the_128kb_csv_field_limit_boundary():
    header = "Symbol,Description,Quantity,Last Price,Current Value\nAAPL,"
    # A field of exactly the csv module's limit still imports.
    parsed = V.parse_positions(header + '"' + "A" * 131_072 + '",1,$10,$20\n')
    assert len(parsed["rows"][0]["name"]) == 80 and parsed["accounts"][0]["count"] == 1
    # One character more is refused with a message, not a raw csv.Error.
    with pytest.raises(ValueError, match="too long a field"):
        V.parse_positions(header + '"' + "A" * 131_073 + '",1,$10,$20\n')


def test_a_2mb_quoted_field_within_the_input_limit_never_500s(client):
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "401k", "kind": "retire", "valued": "holdings"}).json()["id"]
    header = 'Symbol,Description,Quantity,Last Price,Current Value\nAAPL,"'
    field = "A" * (V.MAX_CSV_BYTES - len(header) - 15)
    text = header + field + '",1,$10,$20\n'
    assert len(text.encode("utf-8")) <= V.MAX_CSV_BYTES
    # Unit level: a ValueError with a readable message, never the raw csv error.
    with pytest.raises(ValueError, match="too long a field"):
        V.parse_positions(text)
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": text})
    assert r.status_code == 400
    assert r.json().get("detail")


@pytest.mark.parametrize("text", [
    "<!DOCTYPE html><html><head><title>Statement</title></head><body><p>Your positions</p>" + "<div>quarterly summary</div>" * 7_500 + "</body></html>",
    json.dumps({"accounts": [{"id": i, "name": f"acct {i}", "positions": [{"symbol": "AAPL", "qty": 1}]} for i in range(2_600)]}),
], ids=["html", "json"])
def test_a_pasted_page_or_json_blob_gives_400_with_a_message(client, text):
    assert 190_000 < len(text) < 260_000
    login(client)
    vid = client.post("/api/vaults", headers=H, json={"name": "401k", "kind": "retire", "valued": "holdings"}).json()["id"]
    r = client.post(f"/api/vaults/{vid}/positions", headers=H, json={"csv": text})
    assert r.status_code == 400
    assert r.json().get("detail")
