"""The activity log storage: append-only rows, paging, filters and retention.

Every change a person makes to the household budget will go through app/activity.py, so the
storage has to be safe against whatever names and amounts people type: markup, quotes, right-to-
left text, emoji, control characters and very long strings.
"""
import datetime as dt
import re
import sqlite3
import unicodedata

import pytest
from hypothesis import given, settings, strategies as st

from app import activity, core


def _conn(tmp_path):
    c = core.connect(tmp_path / "t.db")
    core.init_db(c)
    return c


@pytest.fixture
def conn(tmp_path):
    c = _conn(tmp_path)
    yield c
    c.close()


MIKE = {"id": 1, "display_name": "Mike"}
SARAH = {"id": 2, "display_name": "Sarah"}


def _mem():
    c = core.connect(":memory:")
    core.init_db(c)
    return c


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM activity_log ORDER BY id")]


# ---------------------------------------------------------------- record and read back

def test_a_recorded_change_reads_back(conn):
    rid = activity.record(conn, MIKE, "entry.add", "added $12.50 to Groceries", category_id=7)
    assert isinstance(rid, int) and rid >= 1
    rows = activity.recent(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == rid
    assert row["user_id"] == 1
    assert row["user_name"] == "Mike"
    assert row["action"] == "entry.add"
    assert row["summary"] == "added $12.50 to Groceries"
    assert row["category_id"] == 7
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row["at"])


def test_the_stored_time_is_utc_and_close_to_now(conn):
    before = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
    activity.record(conn, MIKE, "entry.add", "added $1.00 to Food")
    after = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(seconds=1)
    at = dt.datetime.strptime(activity.recent(conn)[0]["at"], "%Y-%m-%d %H:%M:%S")
    assert before <= at <= after


def test_an_explicit_time_is_kept(conn):
    activity.record(conn, MIKE, "entry.add", "added $1.00 to Food", at="2024-02-29 23:59:59")
    assert activity.recent(conn)[0]["at"] == "2024-02-29 23:59:59"


@pytest.mark.parametrize("bad", ["2024-02-30 10:00:00", "2024-1-5 10:00:00", "yesterday",
                                 "2024-01-01T10:00:00", "", "2024-01-01 25:00:00", 1700000000,
                                 "2024-01-01 10:00:00\n", "2024-01-01 10:00:00 ",
                                 "٢٠٢٤-٠١-٠١ ١٠:٠٠:٠٠"])
def test_bad_explicit_times_are_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, "entry.add", "x", at=bad)


def test_time_none_means_now(conn):
    activity.record(conn, MIKE, "entry.add", "x", at=None)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", activity.recent(conn)[0]["at"])


def test_newest_first(conn):
    a = activity.record(conn, MIKE, "entry.add", "first")
    b = activity.record(conn, SARAH, "entry.add", "second")
    c = activity.record(conn, MIKE, "entry.add", "third")
    assert [r["id"] for r in activity.recent(conn)] == [c, b, a]


def test_no_person_means_system(conn):
    activity.record(conn, None, "household.rollover", "rolled the month forward")
    row = activity.recent(conn)[0]
    assert row["user_id"] is None
    assert row["user_name"] == "System"


def test_a_person_without_a_name_is_someone(conn):
    activity.record(conn, {"id": 4}, "entry.add", "added $1.00 to Food")
    activity.record(conn, {"id": 4, "display_name": "   "}, "entry.add", "added $1.00 to Food")
    assert [r["user_name"] for r in activity.recent(conn)] == ["Someone", "Someone"]


@pytest.mark.parametrize("user", ["Mike", 3, {"display_name": "Mike"}, {"id": 0, "display_name": "M"},
                                  {"id": -1, "display_name": "M"}, {"id": True, "display_name": "M"},
                                  {"id": "1", "display_name": "M"},
                                  {"id": activity.ID_MAX, "display_name": "M"}])
def test_bad_people_are_refused(conn, user):
    with pytest.raises(ValueError):
        activity.record(conn, user, "entry.add", "x")


# ---------------------------------------------------------------- input safety

def test_xss_payloads_are_stored_verbatim(conn):
    payloads = ["<img src=x onerror=alert(1)>", '"><script>alert(1)</script>', "'+alert(1)+'",
                "<svg/onload=alert(1)>"]
    for p in payloads:
        activity.record(conn, {"id": 5, "display_name": p}, "entry.add", p)
    got = activity.recent(conn, limit=10)
    assert sorted(r["summary"] for r in got) == sorted(payloads)
    assert sorted(r["user_name"] for r in got) == sorted(payloads)


def test_sql_injection_text_is_stored_as_text(conn):
    payload = "' OR 1=1--"
    activity.record(conn, {"id": 6, "display_name": "Robert'); DROP TABLE activity_log;--"},
                    "category.edit", f"renamed {payload} to x")
    assert activity.count(conn) == 1
    row = activity.recent(conn)[0]
    assert row["summary"] == f"renamed {payload} to x"
    assert row["user_name"] == "Robert'); DROP TABLE activity_log;--"


def test_path_traversal_and_unicode_are_kept(conn):
    texts = ["../../etc/passwd", "café crème 😀", "杂货店", "بقالة", "a​b‍c", "é"]
    for t in texts:
        activity.record(conn, {"id": 7, "display_name": t}, "entry.add", t)
    got = {r["summary"] for r in activity.recent(conn, limit=20)}
    assert got == set(texts)


def test_control_characters_become_spaces(conn):
    activity.record(conn, {"id": 8, "display_name": "Sam\nBcc: evil@example.com"},
                    "entry.add", "added\r\n$5.00\tto\x00Food")
    row = activity.recent(conn)[0]
    assert row["summary"] == "added $5.00 to Food"
    assert row["user_name"] == "Sam Bcc: evil@example.com"


def test_runs_of_whitespace_collapse_and_edges_are_trimmed(conn):
    activity.record(conn, MIKE, "entry.add", "  added    $5.00   to\n\nFood  ")
    assert activity.recent(conn)[0]["summary"] == "added $5.00 to Food"


@pytest.mark.parametrize("bad", ["", "   ", "\n\t\r ", "\x00\x01"])
def test_empty_or_whitespace_only_summary_is_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, "entry.add", bad)
    assert activity.count(conn) == 0


def test_a_very_long_summary_is_capped(conn):
    activity.record(conn, MIKE, "entry.add", "x" * 10000)
    stored = activity.recent(conn)[0]["summary"]
    assert len(stored) == activity.MAX_SUMMARY
    assert stored.endswith("…")


def test_a_very_long_name_is_capped(conn):
    activity.record(conn, {"id": 9, "display_name": "n" * 5000}, "entry.add", "x")
    stored = activity.recent(conn)[0]["user_name"]
    assert len(stored) == activity.MAX_NAME
    assert stored.endswith("…")


@pytest.mark.parametrize("bad", ["", "entry", "entry.", ".add", "entry..add", "Entry.add", "entry.add.x",
                                 "entry add", "entry.ADD", "entry.add!", "entry-added", "entry/add",
                                 "entry.add\n", "entry.add\r", "entry.add\nx", "entry.add ",
                                 "a" * (activity.MAX_ACTION + 1) + ".b", None, 3])
def test_bad_actions_are_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, bad, "x")


def test_every_known_action_key_is_accepted_and_nothing_else_is(conn):
    for key in activity.ACTIONS:
        activity.record(conn, MIKE, key, "x")
    assert activity.count(conn) == len(activity.ACTIONS)
    for key in ("i_key.revoke", "entry.add ", "Entry.add", "entry.addd"):
        with pytest.raises(ValueError):
            activity.record(conn, MIKE, key, "x")


def test_action_keys_are_well_formed_and_bounded():
    pattern = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
    assert all(pattern.fullmatch(k) and len(k) <= activity.MAX_ACTION for k in activity.ACTIONS)


@pytest.mark.parametrize("bad", [None, 3, 1.5, b"x", ["x"], {"x": 1}])
def test_bad_summary_types_are_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, "entry.add", bad)


def test_lone_surrogates_in_summary_and_name_are_stored_as_replacement_characters(conn):
    """JSON bodies can carry an unpaired \\ud800; SQLite refuses text that is not valid UTF-8."""
    activity.record(conn, {"id": 1, "display_name": "M\ud800"},
                    "entry.add", "added $1\ud800 to Food")
    row = activity.recent(conn)[0]
    assert row["user_name"] == "M�"
    assert row["summary"] == "added $1� to Food"
    # A lone surrogate on its own is still text, not an empty summary.
    activity.record(conn, {"id": 1, "display_name": "\udfff"}, "entry.add", "\ud800")
    row = activity.recent(conn)[0]
    assert row["user_name"] == "�"
    assert row["summary"] == "�"
    # A surrogate pair from a JSON body arrives joined as one character and is kept intact.
    activity.record(conn, MIKE, "entry.add", "added \U0001f600 to Food")
    assert activity.recent(conn)[0]["summary"] == "added \U0001f600 to Food"


@pytest.mark.parametrize("bad", [0, -1, True, False, "3", 1.5])
def test_bad_category_ids_are_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, "entry.add", "x", category_id=bad)


def test_large_category_id_is_stored(conn):
    activity.record(conn, MIKE, "entry.add", "x", category_id=activity.ID_MAX - 1)
    assert activity.recent(conn)[0]["category_id"] == activity.ID_MAX - 1
    with pytest.raises(ValueError):
        activity.record(conn, MIKE, "entry.add", "x", category_id=activity.ID_MAX)


def test_record_takes_no_extra_fields_that_could_carry_secrets(conn):
    """The helper copies only the id and display name from the person and takes plain strings;
    a caller can't pass a password or token dict by accident."""
    with pytest.raises(TypeError):
        activity.record(conn, MIKE, "entry.add", "x", password="hunter2")
    with pytest.raises(TypeError):
        activity.record(conn, MIKE, "entry.add", "x", extra={"password": "hunter2"})


def test_only_the_persons_id_and_name_are_stored(conn):
    full_user = {"id": 11, "display_name": "Han", "email": "han@example.com",
                 "password_hash": "scrypt$secret", "totp_secret": "BASE32SECRET", "role": "owner"}
    activity.record(conn, full_user, "entry.add", "added $5.00 to Gas")
    row = _rows(conn)[0]
    dumped = repr(row)
    for secret in ("han@example.com", "scrypt$secret", "BASE32SECRET"):
        assert secret not in dumped
    assert set(row) == {"id", "at", "user_id", "user_name", "action", "summary", "category_id"}


def test_the_table_has_no_secret_columns(conn):
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(activity_log)")]
    assert cols == ["id", "at", "user_id", "user_name", "action", "summary", "category_id"]


# ---------------------------------------------------------------- append-only and transactions

def test_rows_cannot_be_edited(conn):
    rid = activity.record(conn, MIKE, "entry.add", "added $5.00 to Food")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE activity_log SET summary='something else' WHERE id=?", (rid,))
    assert activity.recent(conn)[0]["summary"] == "added $5.00 to Food"


def test_a_rolled_back_change_leaves_no_row(conn):
    with pytest.raises(RuntimeError):
        with core.tx(conn):
            activity.record(conn, MIKE, "entry.add", "added $5.00 to Food")
            raise RuntimeError("the change failed")
    assert activity.count(conn) == 0


def test_a_committed_change_keeps_its_row(conn):
    with core.tx(conn):
        activity.record(conn, MIKE, "entry.add", "added $5.00 to Food")
    assert activity.count(conn) == 1


def test_record_needs_the_schema(tmp_path):
    bare = core.connect(tmp_path / "bare.db")
    try:
        with pytest.raises(sqlite3.OperationalError):
            activity.record(bare, MIKE, "entry.add", "x")
    finally:
        bare.close()


def test_a_deleted_person_keeps_the_row(conn):
    activity.record(conn, MIKE, "entry.add", "added $5.00 to Food")
    conn.execute("DELETE FROM users WHERE id=1")
    row = activity.recent(conn)[0]
    assert (row["user_id"], row["user_name"]) == (1, "Mike")


# ---------------------------------------------------------------- paging and filters

def _seed(conn, n, category=None):
    return [activity.record(conn, MIKE, "entry.add", f"change {i}", category_id=category)
            for i in range(1, n + 1)]


def test_recent_limit(conn):
    _seed(conn, 5)
    assert len(activity.recent(conn, limit=0)) == 0
    assert len(activity.recent(conn, limit=1)) == 1
    assert len(activity.recent(conn, limit=5)) == 5
    assert len(activity.recent(conn, limit=activity.MAX_LIMIT)) == 5
    assert len(activity.recent(conn, limit=activity.MAX_LIMIT + 1)) == 5


def test_recent_clamps_huge_limits(conn):
    _seed(conn, 3)
    assert len(activity.recent(conn, limit=10**9)) == 3


def test_recent_default_limit(conn):
    _seed(conn, activity.DEFAULT_LIMIT + 5)
    assert len(activity.recent(conn)) == activity.DEFAULT_LIMIT


@pytest.mark.parametrize("bad", [-1, -100, True, False, "5", 2.5, None])
def test_recent_bad_limits(conn, bad):
    with pytest.raises(ValueError):
        activity.recent(conn, limit=bad)


def test_before_is_exclusive(conn):
    ids = _seed(conn, 5)
    got = activity.recent(conn, before=ids[2])
    assert [r["id"] for r in got] == [ids[1], ids[0]]
    assert activity.recent(conn, before=ids[0]) == []
    assert activity.recent(conn, before=ids[0] + 100) == activity.recent(conn, limit=10)


@pytest.mark.parametrize("bad", [0, -1, -2**63, True, "5", 2.5])
def test_bad_before_is_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.recent(conn, before=bad)


def test_before_beyond_the_max_id_is_fine(conn):
    _seed(conn, 2)
    assert len(activity.recent(conn, before=activity.ID_MAX - 1)) == 2


@pytest.mark.parametrize("bad", [activity.ID_MAX, activity.ID_MAX + 7, 2**100])
def test_before_past_sqlite_range_is_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.recent(conn, before=bad)


def test_category_filter(conn):
    _seed(conn, 2, category=3)
    activity.record(conn, MIKE, "entry.add", "other")
    _seed(conn, 2, category=4)
    got = activity.recent(conn, category_id=3)
    assert len(got) == 2 and all(r["category_id"] == 3 for r in got)
    assert activity.recent(conn, category_id=999) == []
    assert len(activity.recent(conn, category_id=3, limit=1)) == 1


@pytest.mark.parametrize("bad", [0, -1, True, "3", 1.5])
def test_bad_category_filter_is_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.recent(conn, category_id=bad)


def test_a_huge_category_filter_is_fine(conn):
    _seed(conn, 2, category=3)
    assert activity.recent(conn, category_id=activity.ID_MAX - 1) == []
    with pytest.raises(ValueError):
        activity.recent(conn, category_id=activity.ID_MAX)


def test_page_walks_everything_once(conn):
    ids = _seed(conn, 7)
    page = activity.page(conn, limit=3)
    assert [r["id"] for r in page["items"]] == [ids[6], ids[5], ids[4]]
    assert page["next_before"] == ids[4]
    assert page["total_kept"] == 7
    page2 = activity.page(conn, before=page["next_before"], limit=3)
    assert [r["id"] for r in page2["items"]] == [ids[3], ids[2], ids[1]]
    page3 = activity.page(conn, before=page2["next_before"], limit=3)
    assert [r["id"] for r in page3["items"]] == [ids[0]]
    assert page3["next_before"] is None


def test_page_exact_multiple_has_no_extra_page(conn):
    ids = _seed(conn, 6)
    p1 = activity.page(conn, limit=3)
    assert p1["next_before"] == ids[3]
    p2 = activity.page(conn, before=p1["next_before"], limit=3)
    assert [r["id"] for r in p2["items"]] == [ids[2], ids[1], ids[0]]
    assert p2["next_before"] is None


def test_page_empty(conn):
    assert activity.page(conn) == {"items": [], "next_before": None, "total_kept": 0}


def test_page_limit_boundaries(conn):
    _seed(conn, activity.MAX_LIMIT + 10)
    assert len(activity.page(conn, limit=1)["items"]) == 1
    assert len(activity.page(conn, limit=activity.MAX_LIMIT)["items"]) == activity.MAX_LIMIT
    assert activity.page(conn, limit=0) == {"items": [], "next_before": None,
                                            "total_kept": activity.MAX_LIMIT + 10}
    assert activity.page(conn, limit=activity.MAX_LIMIT + 100)["next_before"] is not None


def test_page_total_kept_is_the_whole_household_log_under_filters_and_cursors(conn):
    """`total_kept` counts every kept row in the household, whatever the filter or cursor."""
    _seed(conn, 2, category=3)
    _seed(conn, 2, category=4)
    filtered = activity.page(conn, category_id=3, limit=1)
    assert len(filtered["items"]) == 1
    assert filtered["next_before"] == filtered["items"][0]["id"]
    assert filtered["total_kept"] == 4
    later = activity.page(conn, before=filtered["next_before"], category_id=3, limit=1)
    assert later["items"] and later["total_kept"] == 4
    empty_filter = activity.page(conn, category_id=99)
    assert empty_filter == {"items": [], "next_before": None, "total_kept": 4}
    assert activity.page(conn, limit=0, category_id=3)["total_kept"] == 4


def test_action_filter(conn):
    _seed(conn, 2, category=3)
    rename = activity.record(conn, MIKE, "category.edit", "renamed Food", category_id=3)
    added = activity.record(conn, MIKE, "entry.add", "added $1.00 to Food", category_id=4)
    got = activity.recent(conn, action="entry.add")
    assert [r["id"] for r in got] == [added, 2, 1]
    assert activity.recent(conn, action="household.delete") == []
    assert [r["id"] for r in activity.recent(conn, action="category.edit")] == [rename]
    assert [r["id"] for r in activity.recent(conn, action="entry.add", category_id=4)] == [added]
    page = activity.page(conn, action="entry.add", limit=1)
    assert [r["id"] for r in page["items"]] == [added]
    assert page["next_before"] == added and page["total_kept"] == 4
    assert activity.page(conn, action="household.delete") == {"items": [], "next_before": None, "total_kept": 4}
    for bad in (0, -1, "entry.add\n", "bogus", "", True, "ENTRY.ADD"):
        with pytest.raises(ValueError):
            activity.recent(conn, action=bad)
        with pytest.raises(ValueError):
            activity.page(conn, action=bad)


# ---------------------------------------------------------------- retention

def test_trim_keeps_the_newest(conn):
    ids = _seed(conn, 10)
    removed = activity.trim(conn, keep=4)
    assert removed == 6
    assert [r["id"] for r in activity.recent(conn, limit=20)] == ids[::-1][:4]


@pytest.mark.parametrize("keep", [10, 11, 100])
def test_trim_under_the_cap_deletes_nothing(conn, keep):
    _seed(conn, 10)
    assert activity.trim(conn, keep=keep) == 0
    assert activity.count(conn) == 10


@pytest.mark.parametrize("keep", [activity.ID_MAX, activity.ID_MAX + 1, 10**30, 2**200])
def test_trim_keeps_everything_for_a_keep_past_the_sqlite_integer_range(conn, keep):
    """A keep larger than SQLite's 64-bit OFFSET must mean 'keep everything', not OverflowError."""
    ids = _seed(conn, 4)
    assert activity.trim(conn, keep=keep) == 0
    assert [r["id"] for r in activity.recent(conn, limit=10)] == ids[::-1]
    # Still works after rows exist and with a small keep afterwards.
    assert activity.trim(conn, keep=2) == 2


def test_trim_to_zero_deletes_everything(conn):
    _seed(conn, 3)
    assert activity.trim(conn, keep=0) == 3
    assert activity.count(conn) == 0


def test_trim_on_empty_table_is_fine(conn):
    assert activity.trim(conn, keep=5) == 0


def test_trim_without_a_keep_uses_the_module_cap(conn, monkeypatch):
    _seed(conn, 5)
    monkeypatch.setattr(activity, "ACTIVITY_KEEP", 3)
    assert activity.trim(conn) == 2
    assert activity.count(conn) == 3


@pytest.mark.parametrize("bad", [-1, True, False, "5", 2.5])
def test_bad_keep_is_refused(conn, bad):
    with pytest.raises(ValueError):
        activity.trim(conn, keep=bad)


def test_record_prunes_past_the_cap(conn, monkeypatch):
    monkeypatch.setattr(activity, "ACTIVITY_KEEP", 5)
    ids = _seed(conn, 5)
    assert activity.count(conn) == 5
    new_id = activity.record(conn, MIKE, "entry.add", "one more")
    assert activity.count(conn) == 5
    got = [r["id"] for r in activity.recent(conn, limit=10)]
    assert got == [new_id, *ids[4:0:-1]]
    assert ids[0] not in got


def test_a_zero_cap_still_keeps_the_new_row(conn, monkeypatch):
    """A cap of 0 should not make the log always empty right after a change."""
    monkeypatch.setattr(activity, "ACTIVITY_KEEP", 0)
    activity.record(conn, MIKE, "entry.add", "x")
    assert activity.count(conn) == 1


# ---------------------------------------------------------------- properties

@settings(max_examples=120, deadline=None)
@given(n=st.integers(min_value=0, max_value=25), step=st.integers(min_value=1, max_value=8),
       category=st.integers(min_value=1, max_value=4))
def test_property_paging_never_skips_or_repeats(n, step, category):
    conn = _mem()
    try:
        for i in range(n):
            activity.record(conn, MIKE, "entry.add", f"change {i}", category_id=category)
        expected = [r["id"] for r in activity.recent(conn, limit=activity.MAX_LIMIT)]
        seen, before, guard = [], None, 0
        while True:
            page = activity.page(conn, before=before, limit=step, category_id=category)
            seen.extend(r["id"] for r in page["items"])
            before = page["next_before"]
            guard += 1
            if before is None or guard > 50:
                break
        assert before is None
        assert seen == expected
        assert len(seen) == len(set(seen))
    finally:
        conn.close()


@settings(max_examples=120, deadline=None)
@given(n=st.integers(min_value=0, max_value=15), keep=st.integers(min_value=1, max_value=12))
def test_property_trim_keeps_the_newest_and_never_grows(n, keep):
    conn = _mem()
    try:
        ids = [activity.record(conn, MIKE, "entry.add", f"change {i}") for i in range(n)]
        removed = activity.trim(conn, keep=keep)
        assert removed == max(0, n - keep)
        left = [r["id"] for r in activity.recent(conn, limit=activity.MAX_LIMIT)]
        assert left == ids[::-1][:keep]
        # Trimming again changes nothing.
        assert activity.trim(conn, keep=keep) == 0
    finally:
        conn.close()


def _cleaned_for_storage(text):
    """What the helper should store after its one-line cleaning."""
    text = "".join(" " if unicodedata.category(ch) == "Cc"
                   else "�" if unicodedata.category(ch) == "Cs" else ch for ch in text)
    return " ".join(text.split())


@settings(max_examples=150, deadline=None)
@given(text=st.text(alphabet=st.characters(blacklist_categories=("Cc",)), max_size=400))
def test_property_summary_round_trip_and_cap(text):
    conn = _mem()
    try:
        cleaned = _cleaned_for_storage(text)
        if not cleaned:
            with pytest.raises(ValueError):
                activity.record(conn, MIKE, "entry.add", text)
            assert activity.count(conn) == 0
            return
        activity.record(conn, MIKE, "entry.add", text)
        stored = activity.recent(conn)[0]["summary"]
        assert stored == (cleaned if len(cleaned) <= activity.MAX_SUMMARY
                          else cleaned[:activity.MAX_SUMMARY - 1] + "…")
        assert len(stored) <= activity.MAX_SUMMARY
        assert all(not ch.isspace() or ch == " " for ch in stored)
        assert stored == stored.strip()
        assert stored.encode("utf-8")  # always valid UTF-8 for SQLite
    finally:
        conn.close()
