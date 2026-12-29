# 0005. Custom-header CSRF guard

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Sessions use a cookie, so a hostile page could make the browser send a logged-in write request. We want protection without per-form tokens.

## Options
1. A synchronizer token in every form and request.
2. Double-submit cookie.
3. Require a custom header on every non-GET request, and set the cookie `SameSite=Strict`.

## Decision
Option 3. `current_user` rejects any method other than GET or HEAD that lacks `X-Budget: 1` with 403 (`app/main.py:196-198`). Login-style routes use `_require_header` (`app/main.py:232`). `app.js` sends the header on every call (`app/static/app.js:242`). The session cookie is `HttpOnly` and `SameSite=Strict` (`app/main.py:228-229`).

## Consequences
- A cross-site page cannot add a custom header without a CORS preflight, and the server sends no CORS headers, so the request fails.
- No token to store, rotate or leak. Simple to test.
- The guard relies on browsers enforcing preflight. It is defence in depth together with `SameSite=Strict`, not a replacement for it.
- Any new non-browser client (the MCP route has its own Bearer key) must send the header or use a different route.
