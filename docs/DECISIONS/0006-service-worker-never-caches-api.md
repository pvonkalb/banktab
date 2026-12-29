# 0006. The service worker never caches `/api/`

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Banktab is installable on a phone. Offline support helps the app open, but the data is a household's finances.

## Options
1. Cache API responses for offline reading.
2. Cache nothing; no service worker.
3. Cache only the app shell; never cache `/api/`.

## Decision
Option 3. The worker ignores non-GET, cross-origin and `/api/` requests (`app/static/sw.js:16`). Shell files use network-first with a cache fallback (`app/static/sw.js:17-24`). The server also sends `Cache-Control: no-store` on `/api/` and `/mcp` (`app/main.py:285-286`).

## Consequences
- Budget data is never stored by the worker, so a lost phone or shared browser profile leaks nothing from it. Signed-out state is respected.
- The installed app opens offline but shows no data until it is online.
- Network-first means updates appear at once, but a weak connection waits on the network before the cache is used (no timeout today).
- The worker calls `skipWaiting()` and `clients.claim()` (`app/static/sw.js:6,11`), so a new version takes over open tabs without a prompt. These follow-ups are planned.
