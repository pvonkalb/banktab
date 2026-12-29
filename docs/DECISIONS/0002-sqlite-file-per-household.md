# 0002. One SQLite file per household

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Banktab is self-hosted, for a few households on one machine. Each household's budget is private to its members. Logins, sessions and keys have to live somewhere that spans households.

## Options
1. One shared database with a `household_id` column on every table.
2. A server database such as PostgreSQL.
3. One SQLite file per household, plus one small `accounts.db` for logins.

## Decision
Option 3. `accounts.db` holds households, users, sessions and keys (`app/accounts_schema.sql`). Each household gets `households/<id>.db` with the budget schema (`app/accounts.py:47`, `app/schema.sql`).

## Consequences
- A route that uses `db()` gets the connection for the session's own household, so it cannot read another household's rows by forgetting a `WHERE` clause (`app/main.py:208-216`).
- Backup, export and delete are file operations. `accounts.backup_all` copies each file consistently (`app/accounts.py:77`).
- There is no external service to run.
- There are no cross-household queries, and a schema change has to be applied to every file when it opens (`core.init_db`, `app/core.py:63`).
- Many open connections, one per household (`app/main.py:141`).
