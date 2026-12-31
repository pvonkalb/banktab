"""Input hardening: no input gives a 500, and no one member can make a page unusable.

From a security review:
SEC-005 (export filename), SEC-007 (huge ids), SEC-008 (length limits), SEC-009 (debug event
kind), SEC-022 (month, date, email and positions checks), and valid_ym using assert.
"""
import asyncio
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app import accounts, core, main, vaults
from tests.test_api import H, client, login  # noqa: F401 (fixtures)

HUGE = 99999999999999999999          # > 2**64: SQLite can't hold it
JUST_OVER = 2**63                    # the first value past SQLite's signed 64-bit INTEGER
LONG = "x" * 10_000
WEIRD = ["家 tax", "ضريبة المنزل", "Налоги", "🏠👨‍👩‍👧 taxes", "Café Zürich", "a​b‍", "‮evil",
         "<img src=x onerror=alert(1)>", '"><script>', "' OR 1=1--", "../../etc/passwd"]


@pytest.fixture
def api(client):
    """Logged in; a server error comes back as a 500 response instead of raising in the test."""
    login(client)
    return TestClient(main.app, raise_server_exceptions=False, cookies=client.cookies)


def ym_now(api):
    return api.get("/api/state").json()["summary"]["ym"]


# ---------------------------------------------------------------- SEC-005 export filename

@pytest.mark.parametrize("name", WEIRD)
def test_tracker_export_downloads_for_any_name(api, name):
    tid = api.post("/api/tags", headers=H, json={"name": name, "kind": "tax"}).json()["id"]
    r = api.post(f"/api/tags/{tid}/export.csv", headers=H, json={"password": "correct horse battery"})
    assert r.status_code == 200 and r.text.startswith("date,month,category")
    cd = r.headers["content-disposition"]
    cd.encode("latin-1")                                       # what failed before (a 500)
    m = re.fullmatch(r'attachment; filename="([A-Za-z0-9_.-]+)"; filename\*=UTF-8\'\'([A-Za-z0-9%._~-]+)', cd)
    assert m, cd
    fallback, full = m.group(1), unquote(m.group(2))
    assert fallback.endswith(".csv") and full.endswith(".csv")
    for bad in ("/", "\\", "..", '"', "<", ">", "'", "​", "‮"):
        assert bad not in full and bad not in fallback.removesuffix(".csv")


def test_export_filename_keeps_the_script_and_folds_accents(api):
    tid = api.post("/api/tags", headers=H, json={"name": "家 tax", "kind": "tax"}).json()["id"]
    cd = api.post(f"/api/tags/{tid}/export.csv", headers=H, json={"password": "correct horse battery", "year": "2026"}).headers["content-disposition"]
    assert 'filename="tax-2026.csv"' in cd and unquote(cd.split("''")[1]) == "家-tax-2026.csv"
    assert main._attachment("Café Zürich.csv").startswith('attachment; filename="Cafe-Zurich.csv"')
    assert main._attachment("家.csv").startswith('attachment; filename="export.csv"')   # nothing ASCII left


@pytest.mark.parametrize("year", ["../../etc/passwd", "' OR 1=1--", "２０２６", "٢٠٢٦", "26", "20266"])
def test_export_year_must_be_four_ascii_digits(api, year):
    tid = api.post("/api/tags", headers=H, json={"name": "Tax", "kind": "tax"}).json()["id"]
    assert api.post(f"/api/tags/{tid}/export.csv", headers=H, json={"password": "correct horse battery", "year": year}).status_code in (400, 422)


# ---------------------------------------------------------------- SEC-007 huge ids

def _id_routes():
    out = []
    for r in main.app.routes:
        if isinstance(r, APIRoute) and re.search(r"\{(?!path\}|ym\})\w+\}", r.path):
            for method in sorted(r.methods - {"HEAD"}):
                out.append((method, r.path))
    return out


ID_ROUTES = _id_routes()


def test_every_id_route_is_covered():
    assert len(ID_ROUTES) >= 30   # if a route is added, it lands in the test below on its own


@pytest.mark.parametrize("big", [HUGE, JUST_OVER, 0, -1])
@pytest.mark.parametrize("method,path", ID_ROUTES)
def test_out_of_range_path_ids_are_a_clean_4xx(api, method, path, big):
    url = re.sub(r"\{ym\}", ym_now(api), path)
    url = re.sub(r"\{(sid)\}", "x" * 24, url)
    url = re.sub(r"\{\w+\}", str(big), url)
    main._hits.clear()   # many calls in a row; rate limits are tested elsewhere
    r = api.request(method, url, headers=H, json={})
    assert r.status_code in (404, 422) or (r.status_code == 400 and path.startswith("/api/debug")), (r.status_code, r.text)
    assert "Traceback" not in r.text


@pytest.mark.parametrize("query", ["category_id", "tag_id"])
@pytest.mark.parametrize("big", [HUGE, JUST_OVER])
def test_out_of_range_query_ids_are_422(api, query, big):
    for path in ("/api/transactions", "/api/transactions/totals"):
        assert api.get(path, params={query: big}).status_code == 422


@pytest.mark.parametrize("bad", [True, False, "1", 1.0, "1e0"])
def test_body_ids_must_be_real_integers(api, bad):
    """Lax mode read JSON true as id 1 and stored the entry in category 1 (found in review)."""
    body = {"ym": ym_now(api), "category_id": bad, "amount_cents": 100}
    assert api.post("/api/entries", headers=H, json=body).status_code == 422
    body["category_id"], body["tag_ids"] = 1, [bad]
    assert api.post("/api/entries", headers=H, json=body).status_code == 422
    body["tag_ids"] = []
    assert api.post("/api/entries", headers=H, json=body).status_code == 200


def test_largest_valid_id_is_a_plain_404(api):
    assert api.get(f"/api/entries/{2**63 - 1}").status_code == 404
    assert api.get(f"/api/vaults/{2**63 - 1}").status_code == 404


BODY_ID_CASES = [
    ("post", "/api/entries", lambda ym, big: {"ym": ym, "category_id": big, "amount_cents": 100}),
    ("post", "/api/entries", lambda ym, big: {"ym": ym, "category_id": 1, "amount_cents": 100, "tag_ids": [big]}),
    ("post", "/api/moves", lambda ym, big: {"ym": ym, "from_id": big, "to_id": 1, "amount_cents": 100}),
    ("post", "/api/moves/split", lambda ym, big: {"ym": ym, "to_id": 1, "sources": [{"from_id": big, "amount_cents": 1}]}),
    ("post", "/api/entries/batch", lambda ym, big: {"rows": [{"ym": ym, "category_id": big, "amount_cents": 1}]}),
    ("post", f"/api/months/{{ym}}/assign", lambda ym, big: {"category_id": big, "amount_cents": 1}),
    ("post", "/api/bills", lambda ym, big: {"name": "B", "amount_cents": 1, "frequency": "monthly", "category_id": big}),
    ("post", "/api/category-tags", lambda ym, big: {"name": "T", "category_ids": [big]}),
    ("post", "/api/import/unmatched", lambda ym, big: {"start": "2026-01-01", "end": "2026-01-31", "matched_ids": [big]}),
    ("post", "/api/import/commit", lambda ym, big: {"rows": [{"date": "2026-01-02", "amount_cents": 1, "category_id": big, "ym": ym}]}),
    ("post", "/api/cards/import", lambda ym, big: {"rows": [{"card_id": big, "date": "2026-01-02", "amount_cents": 1}]}),
    ("patch", "/api/categories/1", lambda ym, big: {"sort": big}),
]


@pytest.mark.parametrize("big", [HUGE, JUST_OVER, 0])
@pytest.mark.parametrize("method,path,body", BODY_ID_CASES)
def test_out_of_range_body_ids_are_422(api, method, path, body, big):
    if big == 0 and "sort" in body("", 0):
        pytest.skip("0 is a real sort position")
    ym = ym_now(api)
    main._hits.clear()
    r = api.request(method.upper(), path.replace("{ym}", ym), headers=H, json=body(ym, big))
    assert r.status_code == 422, (r.status_code, r.text)


def test_overflow_safety_net_is_a_422():
    """Anything that slips past the Id types still can't be a 500."""
    r = asyncio.run(main.overflow_error(None, OverflowError("Python int too large to convert to SQLite INTEGER")))
    assert r.status_code == 422 and b"Traceback" not in r.body and b"SQLite" not in r.body
    assert main.app.exception_handlers[OverflowError] is main.overflow_error


# ---------------------------------------------------------------- SEC-008 length limits

def _api_models():
    seen, todo = [], [BaseModel]
    while todo:
        for sub in todo.pop().__subclasses__():
            todo.append(sub)
            if sub.__module__ == "app.main":
                seen.append(sub)
    return sorted(set(seen), key=lambda m: m.__name__)


def _unbounded(schema, where, defs, out):
    if "$ref" in schema:
        return
    for alt in schema.get("anyOf", []):
        _unbounded(alt, where, defs, out)
    t = schema.get("type")
    if t == "string" and not ({"maxLength", "enum", "const"} & schema.keys()):
        out.append(f"{where}: string with no maxLength")
    if t == "array":
        if "maxItems" not in schema:
            out.append(f"{where}: list with no maxItems")
        _unbounded(schema.get("items", {}), where + "[]", defs, out)
    if t == "integer" and re.search(r"(^|_)ids?(\[\])?$", where.split(".")[-1]) and not (
            {"maximum", "exclusiveMaximum"} & schema.keys()):
        out.append(f"{where}: id with no upper bound")
    for name, prop in schema.get("properties", {}).items():
        _unbounded(prop, f"{where}.{name}", defs, out)


API_MODELS = _api_models()


def test_found_the_api_models():
    assert {"EntryIn", "CategoryIn", "CategoryPatch", "DebugEvents", "SignupIn"} <= {m.__name__ for m in API_MODELS}


@pytest.mark.parametrize("model", API_MODELS, ids=lambda m: m.__name__)
def test_every_string_list_and_id_in_the_api_models_is_bounded(model):
    schema = model.model_json_schema()
    out = []
    _unbounded(schema, model.__name__, schema.get("$defs", {}), out)
    for name, sub in schema.get("$defs", {}).items():
        _unbounded(sub, name, {}, out)
    assert not out, out


def test_category_group_has_a_length_limit(api):
    """3,000 characters used to make the Bank page 31,074 px wide for everyone in the household."""
    assert api.post("/api/categories", headers=H, json={"name": "Wide", "grp": "G" * 3000}).status_code == 422
    assert api.post("/api/categories", headers=H, json={"name": "Wide", "grp": "G" * 40}).status_code == 200
    assert api.patch("/api/categories/1", headers=H, json={"grp": "G" * 41}).status_code == 422


def test_huge_tag_id_list_is_rejected_cleanly(api):
    body = {"ym": ym_now(api), "category_id": 1, "amount_cents": 100, "tag_ids": list(range(1, 400_000))}
    assert api.post("/api/entries", headers=H, json=body).status_code == 422
    body["tag_ids"] = list(range(1, 52))
    assert api.post("/api/entries", headers=H, json=body).status_code == 422


@pytest.mark.parametrize("field,value", [("ym", "2026-12" + " " * 10_000), ("date", "2026-12-01" + "0" * 10_000),
                                         ("intent", "want" * 2_500)])
def test_entry_month_date_and_type_have_a_length_limit(api, field, value):
    body = {"ym": ym_now(api), "category_id": 1, "amount_cents": 100, field: value}
    assert api.post("/api/entries", headers=H, json=body).status_code == 422


STRING_FIELDS = [   # (method, path, body builder, field): one real write per text field people can type
    ("post", "/api/categories", lambda v: {"name": v}, "name"),
    ("post", "/api/categories", lambda v: {"name": "G", "grp": v}, "grp"),
    ("post", "/api/tags", lambda v: {"name": v}, "name"),
    ("post", "/api/category-tags", lambda v: {"name": v}, "name"),
    ("post", "/api/bills", lambda v: {"name": v, "amount_cents": 1, "frequency": "monthly"}, "name"),
    ("post", "/api/bills", lambda v: {"name": "B", "amount_cents": 1, "frequency": "monthly", "notes": v}, "notes"),
    ("post", "/api/income", lambda v: {"name": v, "amount_cents": 1}, "name"),
    ("post", "/api/vaults", lambda v: {"name": v, "kind": "cash"}, "name"),
    ("post", "/api/cards", lambda v: {"name": v}, "name"),
    ("post", "/api/entries", lambda v: {"ym": "{ym}", "category_id": 1, "amount_cents": 1, "description": v}, "description"),
    ("post", "/api/entries", lambda v: {"ym": "{ym}", "category_id": 1, "amount_cents": 1, "notes": v}, "notes"),
    ("patch", "/api/household", lambda v: {"name": v}, "name"),
    ("patch", "/api/account", lambda v: {"display_name": v}, "display_name"),
]


def _send(api, method, path, body):
    ym = ym_now(api)
    body = {k: (ym if v == "{ym}" else v) for k, v in body.items()}
    main._hits.clear()
    return api.request(method.upper(), path, headers=H, json=body)


@pytest.mark.parametrize("method,path,body,field", STRING_FIELDS, ids=lambda x: x if isinstance(x, str) else "")
def test_ten_thousand_characters_are_refused_in_every_text_field(api, method, path, body, field):
    assert _send(api, method, path, body(LONG)).status_code == 422


@pytest.mark.parametrize("value", WEIRD)
@pytest.mark.parametrize("method,path,body,field", STRING_FIELDS, ids=lambda x: x if isinstance(x, str) else "")
def test_hostile_and_international_text_is_stored_as_text(api, method, path, body, field, value):
    r = _send(api, method, path, body(value))
    # 400 is a plain-words refusal (a duplicate name, a vault kind rule): never a 500.
    assert r.status_code in (200, 400), (r.status_code, r.text)
    assert api.get("/api/state").status_code == 200


# ---------------------------------------------------------------- SEC-009 debug event kind

@pytest.mark.parametrize("kind", [[], {}, ["note"], 1, None, True, "x" * 10_000])
def test_debug_event_kind_must_be_a_string(api, kind):
    sid = api.post("/api/debug/start", headers=H, json={"device": "x"}).json()["id"]
    r = api.post(f"/api/debug/{sid}/events", headers=H, json={"events": [{"k": kind}, {"k": "note", "text": "hi"}]})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- SEC-022 months, dates, email, positions

@pytest.mark.parametrize("ym", ["٢٠٢٦-١٢", "２０２６-１２", " 2026-12", "2026-12 ", "2026-13", "2026-00", "2026-1",
                                "2026/12", "1969-12", "2100-01", "9999-12", "", "2026-12\n", "'OR1=1--"])
def test_valid_ym_refuses(ym):
    with pytest.raises(core.BudgetError):
        core.valid_ym(ym)


@pytest.mark.parametrize("ym", ["1970-01", "2026-12", "2027-01", "2028-02", "2099-12"])
def test_valid_ym_accepts(ym):
    assert core.valid_ym(ym) == ym


@pytest.mark.parametrize("d", ["2026-02-29", "2026-04-31", "20261225", "2026-W52-5", "٢٠٢٦-١٢-٠١", "1969-12-31",
                               "2100-01-01", "9999-12-31", "0001-01-01", "2026-12-01T00:00", "2026-1-1"])
def test_valid_date_refuses(d):
    with pytest.raises(core.BudgetError):
        core.valid_date(d)


@pytest.mark.parametrize("d", ["2028-02-29", "2026-01-31", "2026-12-31", "2027-01-01", "1970-01-01", "2099-12-31"])
def test_valid_date_accepts(d):
    assert core.valid_date(d) == d


def test_month_checks_survive_python_dash_O():
    """valid_ym used `assert`, which `python -O` removes. Run the check with -O on."""
    code = ("from app import core\nfor bad in ('2026-1x', '2026-12abc', '20261'):\n"
            "    try:\n        core.valid_ym(bad)\n    except core.BudgetError:\n        continue\n"
            "    raise SystemExit('accepted ' + bad)\n")
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-O", "-c", code], check=True, cwd=root)


def test_api_refuses_foreign_digit_months_and_far_dates(api):
    assert api.get("/api/transactions", params={"ym": "٢٠٢٦-١٢"}).status_code == 400
    body = {"ym": ym_now(api), "category_id": 1, "amount_cents": 100}
    assert api.post("/api/entries", headers=H, json={**body, "date": "9999-12-31"}).status_code == 400
    assert api.post("/api/entries", headers=H, json={**body, "date": "2028-02-29"}).status_code == 200
    r = api.post("/api/import/check", headers=H, json={"rows": [{"date": "0001-01-01", "amount_cents": 100}]})
    assert r.status_code == 200   # a bad date on a statement row is that row's problem, not a 500


@pytest.mark.parametrize("email", ["sam@example.com", "sam+bills@example.co.uk", "o'brien@example.ie", "j.doe@例え.jp",
                                   "me@bücher.de", "x@xn--bcher-kva.de", "用户@例子.中国", "a_b-c@sub.example.org"])
def test_email_accepts_real_addresses(email):
    assert accounts.clean_email(f"  {email} ") == email


@pytest.mark.parametrize("email", ['"><script>@example.com', "<img src=x onerror=alert(1)>@x.com", "' OR 1=1--@x.com",
                                   "../../etc/passwd@x.com", "a@b", "a@.b.c", "a..b@x.com", ".a@x.com", "a.@x.com",
                                   "a@x.1", "a b@x.com", "a@x_y.com", "a​@x.com", "a@-x.com", "a@x-.com", "@x.com",
                                   "a@@x.com", "a@x..com", "x" * 65 + "@x.com", "a@" + "b" * 64 + ".com", ""])
def test_email_refuses_garbage(email):
    with pytest.raises(accounts.AccountError):
        accounts.clean_email(email)


def test_negative_positions_are_refused():
    ok = "Symbol,Description,Quantity,Price,Value\nVTI,Total market,10,250,2500\n"
    assert vaults.parse_positions(ok)["accounts"][0]["total_cents"] == 250000
    for row in ("VTI,Total market,-10,250,-2500", "CASH,Cash,,,(100.00)", "VTI,Total market,-10,250,"):
        with pytest.raises(ValueError, match="negative"):
            vaults.parse_positions(ok + row + "\n")


# ---------------------------------------------------------------- existing data still loads

def test_demo_household_still_loads_under_the_new_rules(tmp_path, monkeypatch):
    """The new checks guard what comes in; data already saved must still load, and every value
    the demo writes must pass them (on a copy, as the live database would be)."""
    import shutil
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import demo
    from tests.test_api import reset_app
    src, data = tmp_path / "src", tmp_path / "copy"
    user, pw = demo.build(src, 26, 7)    # more than two years: two Dec 31 -> Jan 1 turns
    shutil.copytree(src, data)
    reset_app(monkeypatch, data)
    c = TestClient(main.app, raise_server_exceptions=False)
    assert c.post("/api/login", headers=H, json={"username": user, "password": pw}).status_code == 200
    hid = main._acct.execute("SELECT household_id FROM users WHERE username=?", (user,)).fetchone()[0]
    conn = main.household_conn(hid)
    months = [r[0] for r in conn.execute("SELECT DISTINCT ym FROM transactions ORDER BY 1")]
    assert len(months) >= 24
    for (ym,) in conn.execute("SELECT DISTINCT ym FROM transactions UNION SELECT ym FROM months"):
        core.valid_ym(ym)
    for (d,) in conn.execute("SELECT DISTINCT date FROM transactions WHERE date IS NOT NULL"):
        core.valid_date(d)
    assert conn.execute("SELECT max(length(grp)) FROM categories").fetchone()[0] <= 40
    assert (conn.execute("SELECT max(n) FROM (SELECT count(*) n FROM transaction_tags GROUP BY transaction_id)").fetchone()[0] or 0) <= main.TAGS_MAX
    for ym in months:
        assert c.get("/api/state", params={"ym": ym}).status_code == 200
        assert c.get("/api/transactions", params={"ym": ym}).status_code == 200
        assert c.get("/api/bills/due", params={"ym": ym}).status_code == 200
    for t in c.get("/api/tags").json():
        r = c.post(f"/api/tags/{t['id']}/export.csv", headers=H, json={"password": pw})
        assert r.status_code == 200 and r.text.count("\n") >= 1
    tx = conn.execute("SELECT id FROM transactions ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert c.get(f"/api/entries/{tx}").status_code == 200
    assert c.get("/api/reports", params={"start": months[0], "end": months[-1]}).status_code == 200
