"""Applying a member's category scope to queries (decision 0031).

roles.visible_categories() decides which categories a person may see. This module turns that
answer into SQL conditions and checks, so every read and write path filters the same way: None
means every category, an empty set means none, and a category that was archived or deleted is
never visible even if an old scope row still names it.
"""
from __future__ import annotations

from . import roles

# What a limited Member is told when they try to write outside their categories.
SCOPE_DENIED = "You can only use the categories you were given."


def resolve(conn, aconn, household: int, user) -> set[int] | None:
    """The effective category scope for a person: None for every category, else the stored ids
    that exist and are not archived. `conn` is the household database, `aconn` accounts."""
    ids = roles.visible_categories(aconn, household, user)
    if ids is None:
        return None
    live = {r[0] for r in conn.execute("SELECT id FROM categories WHERE archived=0")}
    return ids & live


def condition(column: str, visible: set[int] | None) -> tuple[str, list[int]]:
    """A SQL condition for `column` and its parameters. None adds none; an empty scope matches
    nothing (never everything)."""
    if visible is None:
        return "1", []
    if not visible:
        return "0", []
    ids = sorted(visible)
    return f"{column} IN ({','.join('?' * len(ids))})", ids


def sees(visible: set[int] | None, category_id: int | None, *, uncategorised_ok: bool = False) -> bool:
    """May this person see a row filed under `category_id`? A row with no category is visible
    only when the caller says household-level rows stay visible (a vault) and is hidden when the
    row is budget data (a tracking record or a bill with no category)."""
    if visible is None:
        return True
    if category_id is None:
        return uncategorised_ok
    return category_id in visible


def literal(column: str, visible: set[int] | None) -> str:
    """Like condition(), with the ids written into the SQL. Only for a SELECT list, where a
    placeholder would come before the WHERE placeholders and shift their order. Ids are ints."""
    if visible is None:
        return "1"
    if not visible:
        return "0"
    return f"{column} IN ({','.join(str(int(i)) for i in sorted(visible))})"
