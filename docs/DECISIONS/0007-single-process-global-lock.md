# 0007. One process, one global lock

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Each household has one shared SQLite connection (`check_same_thread=False`, `app/core.py:27`). FastAPI runs sync routes on a thread pool, so two threads could use a connection at once.

## Options
1. A lock per connection.
2. A connection per request.
3. One process-wide lock around every request.

## Decision
Option 3. `_locked` holds a `threading.Lock` for the whole request (`app/main.py:72-78`). `acct()` depends on it, so every authenticated route is serialized. The MCP route takes the same lock (`app/main.py:2572-2573`).

## Consequences
- No race between requests, and no partial reads during a write. Simple to reason about.
- Throughput is one request at a time. In a code-health review, a 3 MB CSV export took about 667 ms and blocked everyone else for that time.
- Fine for a handful of households. A larger deployment would need read connections outside the lock (WAL is already on).
- Anything slow (password hashing, imports) should stay out of the locked section.
