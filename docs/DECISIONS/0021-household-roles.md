# 0021: Household roles (Owner, Partner, Member, Viewer)

Date: 2026-12-29 · Status: accepted

## Context
Until now a household had two roles: Owner and Member. Owner-only covered a handful of destructive
actions, and every other member could do nearly everything, including creating AI keys that read the
whole budget. That is too much trust for someone who only wants to see the numbers or log their own
spending. The household decided on 2026-12-27 on four named roles with one exact permission table,
checked by the server on every route. Hiding a button is not a control.

| Action | Owner | Partner | Member | Viewer |
|---|---|---|---|---|
| See budget and balances | yes | yes | yes | yes |
| Add or edit spending | yes | yes | only entries they created | no |
| Move money between categories | yes | yes | no | no |
| Edit categories and bills, close a month | yes | yes | no | no |
| Delete vaults, categories or history | yes | yes, with password step-up | no | no |
| CSV export, creating AI keys | yes, with step-up | yes, with step-up | no | no |
| Invite people, change roles | yes | yes, only to Member or Viewer | no | no |
| Remove the Owner, delete the household, transfer ownership | yes | no | no | no |

## Decision
- **One map, every route.** `app/roles.py` holds the action → roles table, the plain-words role
  descriptions, who may grant what, where step-up applies, and the row rule. Every route in
  `app/main.py` declares one action with `Depends(allow("<action>"))`. An app-wide dependency
  (`_route_gate`) refuses any route that declares none, so a new route cannot quietly ship open.
  `tests/test_roles.py` enumerates the routes from the router and fails when one is missing from
  its hand-written copy of the table. No `if role ==` checks are scattered through the routes.
- **Refusals** are `403` with a plain message: "Your role (Viewer) can't move money between
  categories. Ask the household Owner." Never a 500 and never a silent no-op.
- **Roles:** `owner`, `partner`, `member`, `viewer`. Display keys (the kitchen screen) are not a
  role: they stay read-only and unchanged.
- **Migration (live data depends on it).** Opening `accounts.db` widens `users.role`'s CHECK
  constraint to the four roles, turns every existing `member` into `partner` (so nobody loses
  abilities they have today), and keeps exactly one Owner per household (the earliest owner if a
  file somehow had two). The one-Owner rule is backed by the partial unique index `ux_one_owner`.
  The work happens in one transaction, is marked done in `PRAGMA user_version = 1`, and is
  idempotent. It is tested on a copy of the demo database.
- **"Only entries they created".** Entries already recorded their author in `entered_by`, so no new
  column was needed. Old rows with no author are credited to the household Owner, once per
  household per process, and read-only for Members. Why the Owner: the Owner is the only person
  who certainly had those powers before the migration, and attributing them to anyone else would
  be a guess that gives a Member edit rights over work they may not have done. A Member can edit
  or delete only rows where `entered_by` is them, and never a move (moving money is Owner/Partner).
- **Invites and changes.** Invite tokens carry a role. A Partner can grant only Member or Viewer,
  can change only Members and Viewers, and cannot touch the Owner or another Partner. Granting
  Partner asks for the password again (step-up). Nobody changes their own role. An invite is a
  ceiling: when the person who made it can no longer grant the stored role (removed, or lowered),
  the invite narrows to the most they can still grant without going over it, or Viewer if they can
  grant nothing, so a Viewer invite never joins as more than Viewer. Invites from before roles
  existed have no stored role and still join as Member.
- **Ownership** moves only by `POST /api/household/transfer` (Owner's password again):
  the old Owner becomes a Partner and the chosen person becomes Owner in one transaction, so
  there is always exactly one Owner. Deleting the household stays Owner-only. If the role changes
  while the password is being checked (two tabs handing over ownership at once), the request that
  lost answers 409 "Your role changed just now. Refresh and try again." instead of blaming the
  password.
- **Step-up where the table asks for it.** A Partner's delete of a vault, card or tracker needs
  the password again; so does a Partner's household backup. CSV export needs the password for both
  Owner and Partner; creating an AI key needs it for both. Revoking an AI key (`DELETE
  /api/ai-keys/{id}`) only takes access away, like lowering a role, so it needs no password. The
  Owner deleting a vault, card or tracker needs no step-up. Step-up answers 403 when nothing was
  sent, 401 for a wrong password, and 409 when the role changed while the password was being
  checked, the same contract as every other prompt.
- **Demotion revokes AI keys.** Keys belong to a person and can read the whole budget. Changing
  someone to Member or Viewer deletes their AI keys in the same transaction; the connector refuses
  a key whose person can no longer hold one. Display keys are untouched.
- **Interpretations recorded here.** Household backup is in the same class as CSV export, so a
  Partner may now download it with their password (it used to be Owner-only). Deleting a single
  entry counts as editing spending, so it needs no password step and stays fast. Updating the
  emergency-fund balance, the staging bucket, vaults, cards, bills, income, setup and the household
  name/currency/buffer are "manage" (Owner/Partner). "Delete history" means deleting a tracker
  (drops tracking-only records), a card (drops imported purchases) or a vault; there is no category
  delete endpoint, categories are retired instead.
- **UI.** Settings → Household lists each person's role with the one-line description of each role
  and a role picker that offers only the roles the current user may grant. Elsewhere controls the
  role can't use are hidden or disabled with a plain reason; a Viewer (and a Member viewing someone
  else's entry) gets a read-only view that says why. The screen reads `S.me` from `/api/state`,
  built from the same map; the server checks every request again.

## Consequences
Existing houses keep working: every current Member becomes a Partner and keeps every ability. New
invites default to Member unless a role is chosen. A Partner now sees role pickers for Members and
Viewers, and a password prompt when deleting a vault, card or tracker. The permission table lives
in one file, so changing a rule is one edit plus the test's expected table.

## How to reverse
- **Code:** remove `Depends(allow(...))` from the routes, restore the old `owner()` checks and the
  two-role UI, then bump the cache versions. Delete `app/roles.py` and `tests/test_roles.py`.
- **Database:** restore the pre-migration `accounts.db` backup, or rebuild `users` with the old
  `CHECK (role IN ('owner','member'))` after mapping `partner` → `member` and `viewer` → `member`
  (the Owner stays Owner). This loses the Partner/Viewer distinction and the per-entry edit rule,
  but keeps every login and entry. `PRAGMA user_version` can be reset to 0 so the migration would
  run again if the new code returns.
