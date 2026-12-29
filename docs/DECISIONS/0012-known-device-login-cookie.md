# 0012. Known-device cookie and IPv6 /64 buckets for login limits

- Status: Accepted
- Date: 2026-12-26

## Context
The login hardening added a global throttle: after 30 failed logins in a minute, across every account and
address, login returns 429. It stops password spraying from rotating addresses, which the
per-IP limits can't. Review showed the cost: a stranger sending 30 junk logins a minute
keeps the real owner out, even with the right password from an address that never failed.

A second gap: the per-IP limits keyed on the full address. Home IPv6 customers are normally
given a whole /64 or more, so one person can pick a new address for every guess.

## Options
1. **Keep the global throttle as it is** and document the lockout. Simple, but anyone can
   keep the household out of the app for as long as they like.
2. **Drop the global throttle.** No lockout, but spraying from many addresses is unlimited
   except per account (20 an hour).
3. **Exempt known devices** (OWASP's "device cookie" idea). After a full login the browser gets
   a signed cookie. A login that brings a valid cookie for that same account skips the global
   and per-account limits, and gets its own limit instead (10 per 15 minutes per device).
   The per-IP+user and per-IP limits still apply.

## Decision
Option 3, plus IPv6 /64 buckets in every rate-limit key (`_ip` in `app/main.py`).

- The cookie is `budget_device` = `user id . issued time . HMAC-SHA256`. The HMAC key is 32
  random bytes in `<data>/device.key` (mode 0600, made on first use). The signed message
  includes the user's password hash, so changing the password forgets every device. It expires
  after 180 days.
- It is `HttpOnly`, `SameSite=Strict`, `Secure` on HTTPS, and only sent to `/api/login` (and
  `/api/login/2fa`). It is not a session: it grants nothing but a login attempt that isn't
  counted against the global and per-account limits. The password (and 2FA, if on) are still needed.
- No database change: nothing is stored per device.
- IPv4-mapped IPv6 addresses (`::ffff:a.b.c.d`) count as the IPv4 address.

## Consequences
- A spray from elsewhere can't stop anyone who has logged in from their browser before.
- A browser that never logged in (a new phone, cleared cookies, private window) still waits
  while a flood keeps the global limit full. That is the remaining trade-off; it ends within
  a minute of the flood stopping.
- Logging out keeps the device cookie, on purpose. Clearing site data removes it.
- A stolen device cookie only buys an attacker 10 guesses per 15 minutes on that one account,
  and only until the password changes.
- Deleting `<data>/device.key` forgets all devices at once (a new key is made).
- Everyone in one IPv6 /64 shares a per-IP budget, the same as everyone behind one IPv4 NAT.

## How to reverse
Remove `_known_device` from `login()` so every login takes the global and per-account limits
again (the cookie is then ignored), and change `_ip` back to `request.client.host`. Old cookies
expire on their own.
