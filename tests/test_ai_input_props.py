"""AI connector argument parsing: property tests for the helpers, plus two defects found in review.

The MCP tools take JSON arguments typed by an AI, so every helper must either return a usable
value or raise ToolError with a message the AI can act on - never any other exception.
"""
import math
import re

import pytest
from hypothesis import assume, given, settings, strategies as st

from app import ai, main
from tests.test_accounts import env, PW  # noqa: F401  (env is a fixture)
from tests.test_api import H
from tests.test_timezone import _owner_and_member

JSON_SCALAR = st.one_of(
    st.none(), st.booleans(), st.integers(min_value=-10**9, max_value=10**9),
    st.floats(allow_nan=True, allow_infinity=True), st.text(max_size=30),
    st.lists(st.integers()), st.dictionaries(st.text(max_size=5), st.integers()),
)
# Amounts whose product with 100 still fits a float; the overflow past that is pinned below.
CENTS_SCALAR = st.one_of(
    st.none(), st.booleans(), st.integers(min_value=-10**12, max_value=10**12),
    st.floats(min_value=-1e12, max_value=1e12), st.sampled_from([math.nan, math.inf, -math.inf]),
    st.text(max_size=30), st.lists(st.integers()), st.dictionaries(st.text(max_size=5), st.integers()),
)


def _ctx():
    # These helpers never touch the database; a bare context is enough.
    return ai.Ctx(None, {})


# ---------------------------------------------------------------- _int

@given(value=JSON_SCALAR, lo=st.integers(1, 10), hi=st.integers(11, 200))
@settings(max_examples=200, deadline=None)
def test_int_returns_a_clamped_integer_or_a_tool_error(value, lo, hi):
    try:
        got = ai._int({"limit": value}, "limit", 50, lo, hi)
    except ai.ToolError:
        return
    assert isinstance(got, int) and not isinstance(got, bool)
    assert lo <= got <= hi


def test_int_rejects_bool_string_and_fractional_float():
    for bad in (True, False, "10", 2.5, [1], {"a": 1}):
        with pytest.raises(ai.ToolError):
            ai._int({"n": bad}, "n", 1, 1, 10)
    assert ai._int({"n": None}, "n", 3, 1, 10) == 3
    assert ai._int({}, "n", 3, 1, 10) == 3
    assert ai._int({"n": 2.0}, "n", 1, 1, 10) == 2
    assert ai._int({"n": 10**9}, "n", 1, 1, 10) == 10


# ---------------------------------------------------------------- _cents and money

@given(CENTS_SCALAR)
@settings(max_examples=200, deadline=None)
def test_cents_returns_non_negative_integer_cents_or_a_tool_error(value):
    try:
        got = ai._cents({"amount": value}, "amount")
    except ai.ToolError:
        return
    assert got is None or (isinstance(got, int) and not isinstance(got, bool) and got >= 0)


@given(st.integers(min_value=0, max_value=10**9))
@settings(max_examples=200, deadline=None)
def test_cents_round_trips_two_decimal_dollar_amounts(cents):
    assert ai._cents({"amount": cents / 100}, "amount") == cents


def test_cents_refuses_negative_and_non_finite_amounts():
    for bad in (-0.01, -5, math.nan, math.inf, -math.inf, True, "5", [5], {"a": 1}):
        with pytest.raises(ai.ToolError):
            ai._cents({"amount": bad}, "amount")
    assert ai._cents({}, "amount") is None
    assert ai._cents({"amount": None}, "amount") is None
    assert ai._cents({"amount": 0}, "amount") == 0


@given(cents=st.integers(min_value=-10**10, max_value=10**10),
       code=st.sampled_from(["USD", "EUR", "GBP", "JPY", "CHF", "ZZZ"]))
@settings(max_examples=200, deadline=None)
def test_money_formatting_round_trips_to_the_same_cents(cents, code):
    ctx = ai.Ctx(None, {"currency": code})
    out = ctx.money(cents)
    negative = out.startswith("-")
    digits = re.sub(r"[^0-9.]", "", out)
    whole, frac = digits.split(".")
    assert len(frac) == 2
    parsed = int(whole) * 100 + int(frac)
    assert (-parsed if negative else parsed) == cents


# ---------------------------------------------------------------- _month

VALID_YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@given(JSON_SCALAR)
@settings(max_examples=200, deadline=None)
def test_month_value_returns_a_valid_month_or_a_tool_error(value):
    assume(value not in (None, ""))
    try:
        got = ai._month(_ctx(), value, "month")
    except ai.ToolError:
        return
    assert isinstance(got, str) and VALID_YM.match(got)


def test_month_pads_and_strips_a_string_and_refuses_junk():
    ctx = _ctx()
    assert ai._month(ctx, " 2026-03 ") == "2026-03"
    for bad in ("2026-13", "2026-00", "March", "2026-3", "2026-03-01", 202603, True, [], {}):
        with pytest.raises(ai.ToolError):
            ai._month(ctx, bad)


# ---------------------------------------------------------------- _category

def _categories_conn():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT, grp TEXT, archived INTEGER, sort INTEGER DEFAULT 0)")
    conn.executemany("INSERT INTO categories(name, grp, archived) VALUES (?,?,0)",
                     [("Food/Drink", "Needs"), ("Misc", "Fun")])
    return conn


@given(JSON_SCALAR)
@settings(max_examples=100, deadline=None)
def test_category_lookup_returns_a_row_or_a_tool_error(value):
    try:
        got = ai._category(_categories_conn(), value)
    except ai.ToolError:
        return
    assert isinstance(got, dict) and {"id", "name"} <= set(got)


# ---------------------------------------------------------------- defects found in review

def test_search_amount_accepts_any_json_number(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    user = dict(main._acct.execute(main.USER_SQL + " WHERE u.role='owner'").fetchone())
    ctx = ai.Ctx(main.household_conn(user["household_id"]), user)
    for huge in (10**400, 1e308):
        result, err = ai.call(ctx, "search_entries", {"min_amount": huge})
        assert result is not None or isinstance(err, str), huge
        assert err is None or "min_amount" in err, huge
    # The largest accepted amount works; one above the cap is refused with a ToolError message.
    result, err = ai.call(ctx, "search_entries", {"min_amount": ai.MAX_AMOUNT_CENTS / 100})
    assert err is None and result["matches"] == 0
    result, err = ai.call(ctx, "search_entries", {"min_amount": ai.MAX_AMOUNT_CENTS / 100 + 1})
    assert result is None and "too large" in err


def test_mcp_search_treats_percent_and_underscore_as_text(env):
    data, _ = env
    owner, _ = _owner_and_member(data)
    ym = owner.get("/api/state").json()["months"][0]["ym"]
    for desc in ("apples", "axb", "a_b", "100% juice", r"back\slash"):
        r = owner.post("/api/entries", headers=H,
                       json={"ym": ym, "category_id": 1, "amount_cents": 100, "description": desc})
        assert r.status_code == 200, r.text
    user = dict(main._acct.execute(main.USER_SQL + " WHERE u.role='owner'").fetchone())
    ctx = ai.Ctx(main.household_conn(user["household_id"]), user)
    pct, _ = ai.call(ctx, "search_entries", {"text": "%"})
    assert [e["description"] for e in pct["entries"]] == ["100% juice"]
    under, _ = ai.call(ctx, "search_entries", {"text": "a_b"})
    assert [e["description"] for e in under["entries"]] == ["a_b"]
    slash, _ = ai.call(ctx, "search_entries", {"text": r"back\slash"})
    assert [e["description"] for e in slash["entries"]] == [r"back\slash"]
    # The app's own search already gets both right.
    assert [e["description"] for e in owner.get("/api/transactions", params={"q": "%", "ym": ym}).json()] == ["100% juice"]
    assert [e["description"] for e in owner.get("/api/transactions", params={"q": "a_b", "ym": ym}).json()] == ["a_b"]

