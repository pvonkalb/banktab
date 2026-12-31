import datetime as dt

import pytest

from app import core


@pytest.fixture
def conn(tmp_path):
    c = core.connect(tmp_path / "t.db")
    core.init_db(c)
    c.execute("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (1,'Food','Needs',1,100000)")
    c.execute("INSERT INTO categories(id, name, grp, sort, default_budget_cents) VALUES (2,'Misc','Fun',2,20000)")
    c.execute("INSERT INTO categories(id, name, sort, budget_from_bills) VALUES (3,'Subs',3,1)")
    return c


def bal(conn, ym, name):
    return next(c for c in core.month_summary(conn, ym)["categories"] if c["name"] == name)


def test_rollover_and_spending(conn):
    core.ensure_months(conn, "2026-01")
    core.ensure_months(conn, "2026-02")
    core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=30000, description="costco")
    core.add_entry(conn, ym="2026-02", category_id=1, amount_cents=150000, description="big shop")
    jan, feb = bal(conn, "2026-01", "Food"), bal(conn, "2026-02", "Food")
    assert (jan["left"], jan["balance"]) == (70000, 70000)
    assert (feb["left"], feb["balance"]) == (-50000, 20000)


def test_add_money_and_move(conn):
    core.ensure_months(conn, "2026-01")
    core.add_entry(conn, ym="2026-01", category_id=2, amount_cents=40000, kind="add", description="gift")
    assert bal(conn, "2026-01", "Misc")["balance"] == 60000
    mid = core.add_move(conn, ym="2026-01", from_id=2, to_id=1, amount_cents=10000)
    assert bal(conn, "2026-01", "Misc")["balance"] == 50000
    assert bal(conn, "2026-01", "Food")["balance"] == 110000
    # editing one half edits both
    half = conn.execute("SELECT id FROM transactions WHERE move_id=? AND amount_cents<0", (mid,)).fetchone()[0]
    core.update_entry(conn, half, amount_cents=5000)
    assert bal(conn, "2026-01", "Misc")["balance"] == 55000
    assert bal(conn, "2026-01", "Food")["balance"] == 105000
    core.delete_entry(conn, half)
    assert conn.execute("SELECT count(*) FROM transactions WHERE move_id=?", (mid,)).fetchone()[0] == 0


def test_spent_is_purchases_only(conn):
    """A move into a bucket or money added must not lower what it shows as spent."""
    core.ensure_months(conn, "2026-01")
    core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=120000, description="groceries")  # Food over by 200
    core.add_move(conn, ym="2026-01", from_id=2, to_id=1, amount_cents=5000)
    core.add_entry(conn, ym="2026-01", category_id=2, amount_cents=3000, kind="add", description="refund")
    s = core.month_summary(conn, "2026-01", today=dt.date(2026, 1, 15))
    food, misc = bal(conn, "2026-01", "Food"), bal(conn, "2026-01", "Misc")
    assert (food["spent"], food["moved"], food["added"]) == (120000, 5000, 0)
    assert (misc["spent"], misc["moved"], misc["added"]) == (0, -5000, 3000)
    # left and the bank are unchanged by the split: budget + moved + added - spent
    assert food["left"] == 100000 + 5000 - 120000 == food["balance"]
    assert misc["left"] == 20000 - 5000 + 3000 == misc["balance"]
    # month totals: purchases only; moves cancel out; added is separate
    assert (s["spent"], s["moved"], s["added"]) == (120000, 0, 3000)
    assert s["left"] == s["budgeted"] - s["spent"] + s["added"]


def test_bank_history_matches_month_summary(conn):
    for ym in ("2026-01", "2026-02", "2026-03"):
        core.ensure_months(conn, ym)
    core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=130000, description="big shop")
    core.add_entry(conn, ym="2026-02", category_id=2, amount_cents=4000, kind="add", description="gift")
    core.add_move(conn, ym="2026-02", from_id=2, to_id=1, amount_cents=2500)
    tag = conn.execute("INSERT INTO tags(name) VALUES ('Trip')").lastrowid
    core.add_record(conn, amount_cents=9900, description="points", tag_ids=[tag])   # not in any envelope
    core.close_month(conn, "2026-01", None)
    hist = dict(core.bank_history(conn))
    assert set(hist) == {"2026-01", "2026-02", "2026-03"}
    for ym, bank in hist.items():
        assert bank == core.month_summary(conn, ym)["bank_total"], ym


def test_month_pace():
    assert core.month_pace("2026-01", dt.date(2026, 2, 3)) == 1.0     # finished month
    assert core.month_pace("2026-03", dt.date(2026, 2, 3)) == 0.0     # not started (closed Feb early)
    assert core.month_pace("2026-02", dt.date(2026, 2, 14)) == 0.5   # 14 of 28 days
    assert core.month_pace("2024-02", dt.date(2024, 2, 29)) == 1.0   # leap year


@pytest.mark.parametrize("track,available,spent,balance,pace,want", [
    ("spending", 10000, 5000, 9000, 0.5, "on"),
    ("spending", 10000, 6000, 9000, 0.5, "on"),         # within 10 points of pace
    ("spending", 10000, 6100, 9000, 0.5, "fast"),
    ("spending", 10000, 3900, 9000, 0.5, "slow"),
    ("spending", 10000, 11000, 500, 0.5, "over"),       # over, but its bank still covers it
    ("spending", 10000, 11000, -500, 0.5, "over_bank"),
    ("spending", 0, 0, 0, 0.5, "none"),
    ("bill", 26500, 26200, 100, 0.7, "paid"),           # bills vary: 90% or more counts as paid
    ("bill", 24000, 21252, 100, 0.7, "part"),
    ("bill", 24000, 21252, 100, 1.0, "slow"),           # month over: under budget, not "partly paid"
    ("bill", 24000, 0, 100, 0.7, "due"),
    ("bill", 24000, 25000, -1000, 0.7, "over_bank"),
    ("saving", 30000, 0, 150000, 0.7, "saving"),
    ("saving", 30000, 40000, 150000, 0.7, "over"),
])
def test_category_status(track, available, spent, balance, pace, want):
    assert core.category_status(track=track, available=available, spent=spent, left=available - spent,
                                balance=balance, pace=pace) == want


def test_bill_bucket_paid_when_its_bills_are_logged(conn):
    """A bill that came in under budget still counts as paid once every bill due is logged."""
    conn.execute("UPDATE categories SET track='bill' WHERE id=3")
    b1 = conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('Electric', 10000, 'monthly', 3)").lastrowid
    b2 = conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('Water', 5000, 'monthly', 3)").lastrowid
    core.refresh_bill_budgets(conn)
    core.ensure_months(conn, "2026-01")
    status = lambda: next(c for c in core.month_summary(conn, "2026-01", today=dt.date(2026, 1, 20))["categories"]
                          if c["id"] == 3)["status"]
    assert status() == "due"
    core.log_bill(conn, b1, ym="2026-01", amount_cents=7000)   # came in low: 7,000 of 15,000
    assert status() == "part"
    core.log_bill(conn, b2, ym="2026-01", amount_cents=4000)   # 11,000 of 15,000, under 90%, but all logged
    assert status() == "paid"


def test_closed_month_is_locked_and_defaults_dont_rewrite_it(conn):
    core.ensure_months(conn, "2026-01")
    core.ensure_months(conn, "2026-02")
    tid = core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=100)
    core.close_month(conn, "2026-01", None)
    with pytest.raises(core.BudgetError):
        core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=100)
    with pytest.raises(core.BudgetError):
        core.update_entry(conn, tid, amount_cents=999)
    with pytest.raises(core.BudgetError):
        core.delete_entry(conn, tid)
    with pytest.raises(core.BudgetError):  # can't move an entry into a closed month
        t2 = core.add_entry(conn, ym="2026-02", category_id=1, amount_cents=100)
        core.update_entry(conn, t2, ym="2026-01")
    core.set_default_budget(conn, 1, 50000)
    assert bal(conn, "2026-01", "Food")["budget"] == 100000
    assert bal(conn, "2026-02", "Food")["budget"] == 50000


def test_close_order_and_reopen(conn):
    for ym in ("2026-01", "2026-02", "2026-03"):
        core.ensure_months(conn, ym)
    with pytest.raises(core.BudgetError, match="first"):
        core.close_month(conn, "2026-02", None)
    core.close_month(conn, "2026-01", None)
    core.close_month(conn, "2026-02", None)
    with pytest.raises(core.BudgetError, match="first"):
        core.reopen_month(conn, "2026-01")
    core.reopen_month(conn, "2026-02")
    assert core.month_status(conn, "2026-02") == "open"


def test_close_current_month_early_opens_next(conn):
    this = core.ym_of(dt.date.today())
    nxt = core.next_ym(this)
    core.ensure_months(conn, this)
    for ym in core.open_months(conn)[:-1]:
        core.close_month(conn, ym, None)
    core.close_month(conn, this, None)  # e.g. on the 29th
    assert core.month_status(conn, this) == "closed"
    assert core.open_months(conn) == [nxt]
    # next month got its budgets, and can't itself be closed before it starts
    assert conn.execute("SELECT count(*) FROM month_budgets WHERE ym=?", (nxt,)).fetchone()[0] > 0
    with pytest.raises(core.BudgetError, match="hasn't started"):
        core.close_month(conn, nxt, None)
    # reopening works and leaves next month open too
    core.reopen_month(conn, this)
    assert core.open_months(conn) == [this, nxt]


def test_bill_driven_budget(conn):
    core.ensure_months(conn, "2026-01")
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('Hulu', 1000, 'monthly', 3)")
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('Prime', 15000, 'yearly', 3)")
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id) VALUES ('Brush', 900, 'quarterly', 3)")
    core.refresh_bill_budgets(conn)
    assert bal(conn, "2026-01", "Subs")["budget"] == 1000 + 1250 + 300


def test_records_stay_out_of_envelopes(conn):
    core.ensure_months(conn, "2026-01")
    conn.execute("INSERT INTO tags(id, name, kind) VALUES (1, 'Trip', 'project')")
    core.add_record(conn, amount_cents=50000, description="flights on points", tag_ids=[1])
    assert core.month_summary(conn, "2026-01")["spent"] == 0


def test_validation(conn):
    core.ensure_months(conn, "2026-01")
    with pytest.raises(core.BudgetError):
        core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=0)
    with pytest.raises(core.BudgetError):
        core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=5, date="13/45/2026")
    with pytest.raises(core.BudgetError):
        core.add_move(conn, ym="2026-01", from_id=1, to_id=1, amount_cents=5)
    with pytest.raises(core.BudgetError):
        core.add_entry(conn, ym="2026-01", category_id=99, amount_cents=5)


def test_prev_spent_is_last_months_purchases_only(conn):
    core.ensure_months(conn, "2026-01")
    core.ensure_months(conn, "2026-02")
    core.add_entry(conn, ym="2026-01", category_id=2, amount_cents=4200)
    core.add_entry(conn, ym="2026-01", category_id=2, amount_cents=1000, kind="add")   # not spending
    core.add_move(conn, ym="2026-01", from_id=2, to_id=1, amount_cents=500)            # not spending
    assert bal(conn, "2026-02", "Misc")["prev_spent"] == 4200
    assert bal(conn, "2026-02", "Food")["prev_spent"] == 0
    assert bal(conn, "2026-01", "Misc")["prev_spent"] is None   # December wasn't set up


def test_assign_unassigned_raises_one_months_budget_only(conn):
    conn.execute("INSERT INTO income(name, amount_cents) VALUES ('Pay', 150000)")
    core.ensure_months(conn, "2026-01")
    core.ensure_months(conn, "2026-02")
    s = core.month_summary(conn, "2026-02")
    left_to_assign = s["unassigned"]
    assert left_to_assign > 0
    core.assign_unassigned(conn, "2026-02", 2, 2500)
    after = core.month_summary(conn, "2026-02")
    assert after["unassigned"] == left_to_assign - 2500
    assert bal(conn, "2026-02", "Misc")["budget"] == 20000 + 2500
    assert bal(conn, "2026-01", "Misc")["budget"] == 20000          # other months untouched
    with pytest.raises(core.BudgetError):                             # can't push Left to assign below zero
        core.assign_unassigned(conn, "2026-02", 2, after["unassigned"] + 1)
    with pytest.raises(core.BudgetError):                             # budget comes from bills
        core.assign_unassigned(conn, "2026-02", 3, 100)
    with pytest.raises(core.BudgetError):
        core.assign_unassigned(conn, "2026-02", 2, 0)


def test_bill_shares_add_up_to_the_year_exactly(conn):
    # $100.00 a year and $50.00 a quarter don't divide into whole cents per month
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id, active) VALUES ('Domain', 10000, 'yearly', 3, 1)")
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id, active) VALUES ('Cloud', 4999, 'quarterly', 3, 1)")
    conn.execute("INSERT INTO bills(name, amount_cents, frequency, category_id, active) VALUES ('Old', 999, 'monthly', 3, 0)")  # inactive
    year = 10000 + 4999 * 4                       # $299.96 a year: $24.9966.../month
    assert year % 12
    shares = [core.bill_month_cents(conn, 3, f"2027-{m:02d}") for m in range(1, 13)]
    assert sum(shares) == year and max(shares) - min(shares) <= 1
    assert core.bill_monthly_cents(conn, 3) == round(year / 12)
    # months created later get their exact share, and the bank over a year covers the bills to the cent
    core.refresh_bill_budgets(conn, force=True)
    core.ensure_months(conn, "2027-01")
    core.ensure_months(conn, "2027-12")
    got = [r[0] for r in conn.execute("SELECT amount_cents FROM month_budgets WHERE category_id=3 AND ym LIKE '2027-%' ORDER BY ym")]
    assert got == shares


def test_money_into_a_reopened_month_for_a_newer_category_counts(conn):
    """A category made after a month began, then that month reopened: entries, moves and edits there
    must count (the category joins the month with a $0 budget), not be saved but counted nowhere."""
    core.ensure_months(conn, "2026-01")
    core.close_month(conn, "2026-01", None)
    core.ensure_months(conn, "2026-02")
    conn.execute("INSERT INTO categories(id, name, sort, track) VALUES (9,'Mom fund',9,'payback')")
    conn.execute("INSERT INTO month_budgets(ym, category_id, amount_cents) VALUES ('2026-02', 9, 0)")
    core.reopen_month(conn, "2026-01")
    core.add_entry(conn, ym="2026-01", category_id=9, amount_cents=30000, kind="add", description="mom sent")
    core.add_entry(conn, ym="2026-01", category_id=9, amount_cents=5000, description="phone bill")
    mom = bal(conn, "2026-01", "Mom fund")
    assert (mom["budget"], mom["left"], mom["balance"]) == (0, 25000, 25000)
    core.add_move(conn, ym="2026-01", from_id=1, to_id=9, amount_cents=1000)
    assert bal(conn, "2026-01", "Mom fund")["balance"] == 26000
    # moving an entry of a newer category back into the reopened month
    tid = core.add_entry(conn, ym="2026-02", category_id=9, amount_cents=700, description="late")
    core.update_entry(conn, tid, ym="2026-01")
    assert bal(conn, "2026-01", "Mom fund")["balance"] == 25300
    # nothing saved anywhere it isn't counted
    assert conn.execute("""SELECT count(*) FROM transactions t WHERE t.ym IS NOT NULL AND NOT EXISTS
        (SELECT 1 FROM month_budgets b WHERE b.ym = t.ym AND b.category_id = t.category_id)""").fetchone()[0] == 0



def test_month_summary_says_whether_the_household_has_any_entries(conn):
    """The Bank opens its help card only while this is False. It counts entries in any month."""
    core.ensure_months(conn, "2026-01")
    core.ensure_months(conn, "2026-02")
    assert core.month_summary(conn, "2026-02")["has_entries"] is False
    core.add_entry(conn, ym="2026-01", category_id=1, amount_cents=500, description="tea")
    assert core.month_summary(conn, "2026-02")["has_entries"] is True
