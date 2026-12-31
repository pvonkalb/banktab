"""Household roles: who may do what. The one place that answers "is this allowed?".

Every route in app/main.py declares one action with `Depends(allow("<action>"))`. A route that
declares nothing is refused by the gate (see main._route_gate), and tests/test_roles.py fails, so a
new route can't quietly ship open. Row-level rules (a Member may only change entries they added)
and who-may-grant-what also live here, so main.py never compares role names itself.

The table is the agreed decision (2026-12-27); docs/DECISIONS/0021-household-roles.md has
the reasoning.
"""

from __future__ import annotations

from collections.abc import Mapping

OWNER, PARTNER, MEMBER, VIEWER = "owner", "partner", "member", "viewer"
ROLES = (OWNER, PARTNER, MEMBER, VIEWER)

LABEL = {OWNER: "Owner", PARTNER: "Partner", MEMBER: "Member", VIEWER: "Viewer"}

# Plain words for Settings → Household. Kept here so the server and the screen never disagree.
DESCRIBE = {
    OWNER: "Can do everything, including handing over the household or deleting it.",
    PARTNER: "Runs the budget with the Owner. Can invite people as Member or Viewer.",
    MEMBER: "Can see the budget and add spending. Can change only what they added.",
    VIEWER: "Can see the budget and balances. Can't change anything.",
}

# Action -> roles allowed. "public" needs no login (login, sign-up, the display key, the AI
# connector and static files check their own credentials). "self" is your own account: password,
# two-step login, theme, debug mode. Any role may manage their own account.
_ALL = frozenset(ROLES)
ACTIONS: dict[str, frozenset[str]] = {
    "public": _ALL,
    "self": _ALL,
    "view": _ALL,
    "spend": frozenset({OWNER, PARTNER, MEMBER}),       # Member: only rows they added (may_edit_entry)
    "move": frozenset({OWNER, PARTNER}),
    "manage": frozenset({OWNER, PARTNER}),
    "delete": frozenset({OWNER, PARTNER}),              # Partner: with a password step-up
    "export": frozenset({OWNER, PARTNER}),              # both: with a password step-up
    "invite": frozenset({OWNER, PARTNER}),              # Partner: only to Member or Viewer
    "owner": frozenset({OWNER}),
    "log": frozenset({OWNER, PARTNER}),                 # see the household activity log
}

# Finishes "Your role (Viewer) can't ..." in a 403.
_VERB = {
    "spend": "add or change spending",
    "move": "move money between categories",
    "manage": "change categories, bills or months",
    "delete": "delete vaults, cards or trackers",
    "export": "export data or manage AI keys",
    "invite": "invite people or change roles",
    "owner": "hand over or delete the household",
    "log": "see the activity log",
}

# Actions where a Partner (or everyone) must type their password again first (step-up).
_STEP_UP = {"delete": frozenset({PARTNER}), "export": frozenset({OWNER, PARTNER})}

# Roles each role may give to someone else. Owner is never granted here: it only moves by a
# transfer, so a household always has exactly one Owner.
_GRANTS = {OWNER: (PARTNER, MEMBER, VIEWER), PARTNER: (MEMBER, VIEWER)}


def can(role: str, action: str) -> bool:
    """Unknown roles and unknown actions are both a no."""
    return role in ROLES and role in ACTIONS.get(action, frozenset())


def denied(role: str, action: str) -> str:
    who = LABEL.get(role, "unknown")
    return f"Your role ({who}) can't {_VERB.get(action, 'do that')}. Ask the household Owner."


def needs_step_up(role: str, action: str) -> bool:
    return role in _STEP_UP.get(action, frozenset())


def grantable(role: str) -> tuple[str, ...]:
    """Roles this person may hand out. The UI shows only these; the server checks the same list."""
    return _GRANTS.get(role, ())


# Most access first, used only to narrow an invite whose inviter can no longer grant its role.
_PRIVILEGE = {OWNER: 3, PARTNER: 2, MEMBER: 1, VIEWER: 0}


def narrow_invite(role: str, grantable_roles: tuple[str, ...]) -> str:
    """The role an invite for `role` gives when its inviter can now grant only `grantable_roles`.

    The stored role is a ceiling. If the inviter can still grant it, the invite keeps it.
    Otherwise the new person gets the most the inviter may still give without going over that
    ceiling, or Viewer when the inviter can grant nothing (removed, or lowered to Member or
    Viewer). A Viewer invite therefore never joins as more than Viewer."""
    if role in grantable_roles:
        return role
    fits = [r for r in grantable_roles if r in _PRIVILEGE and _PRIVILEGE[r] <= _PRIVILEGE.get(role, 0)]
    return max(fits, key=_PRIVILEGE.__getitem__) if fits else VIEWER


def may_manage(actor_role: str, target_role: str) -> bool:
    """May the actor change this person's role or remove them? Nobody manages the Owner
    (transfer first), and a Partner manages only Members and Viewers."""
    if target_role == OWNER or not can(actor_role, "invite"):
        return False
    return target_role in grantable(actor_role)


def may_edit_entry(user: dict, entered_by: int | None, kind: str) -> bool:
    """Owner and Partner change any entry. A Member changes only spending they added: never a
    move half (that's moving money) and never a row with no recorded author."""
    role = user["role"]
    if not can(role, "spend"):
        return False
    if role == MEMBER:
        return kind != "move" and entered_by is not None and entered_by == user["id"]
    return True


def entry_denied(user: dict) -> str:
    if user["role"] == MEMBER:
        return "Your role (Member) can change only entries you added. Ask the household Owner."
    return denied(user["role"], "spend")


def summary(role: str) -> dict:
    """What the screen needs to show or hide controls for this person."""
    return {"role": role, "label": LABEL.get(role, role), "can": sorted(a for a in ACTIONS if can(role, a)),
            "grants": list(grantable(role)), "step_up": sorted(a for a in _STEP_UP if needs_step_up(role, a))}


# ---------------------------------------------------------------- category scope (decision 0031)

def stored_scope(conn, household: int, user_id: int) -> tuple[bool, set[int]]:
    """The stored scope of one member of this household: (all, category ids).

    `conn` is the accounts database, where membership and scopes live. Owners and Partners
    always see every category, whatever an old row says. The ids are the rows as stored: a
    category deleted or archived after the scope was saved stays here until a later change
    cleans the rows, so callers working with live categories intersect with them. Raises
    LookupError for someone who isn't in this household."""
    row = conn.execute("SELECT role, scoped FROM users WHERE id=? AND household_id=?",
                       (user_id, household)).fetchone()
    if row is None:
        raise LookupError(user_id)
    if row["role"] in (OWNER, PARTNER) or not row["scoped"]:
        return True, set()
    ids = {r["category_id"] for r in conn.execute(
        "SELECT category_id FROM member_scope WHERE household_id=? AND user_id=?", (household, user_id))}
    return False, ids


def may_set_scope(actor_role: str, target_role: str) -> bool:
    """May the actor limit this person's categories? Needs the invite action, and the target
    must be a Member or Viewer the actor manages. Owner and Partner rows have no scope."""
    return target_role in (MEMBER, VIEWER) and may_manage(actor_role, target_role)


def visible_categories(conn, household: int, user) -> set[int] | None:
    """The category ids this person may see, or None when they may see every category.

    The one place that answers "which categories?", so no route filters by itself (decision
    0031). `conn` is the accounts database. Owner, Partner and any Member or Viewer without a
    stored scope get None (all). A limited Member or Viewer gets their id set — possibly empty,
    which means they see nothing, never "everything". The set is the stored rows: a category
    deleted or archived after the scope was saved stays in it until a later change cleans the
    rows, so read paths intersect with the household's live categories. Someone with no
    membership row gets the empty set too, so a stale dict can never open the whole budget."""
    uid = user["id"] if isinstance(user, Mapping) else int(user)
    try:
        all_categories, ids = stored_scope(conn, household, uid)
    except LookupError:
        return set()
    return None if all_categories else ids
