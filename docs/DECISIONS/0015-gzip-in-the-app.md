# 0015: Compress responses in the app (GZipMiddleware)

Date: 2026-12-26 · Status: accepted

## Context
Banktab is self-hosted. Some installs sit behind a reverse proxy that compresses, and many don't
(`docker compose up` on a home server). `/api/state` for a 10-year demo household is 12,322 bytes
of JSON, and every page view fetches it.

## Decision
Add Starlette's `GZipMiddleware(minimum_size=1000, compresslevel=6)` in `app/main.py`.

- It is registered **before** the `security_headers` middleware, so it sits *inside* it. Behind
  `security_headers` (a `BaseHTTPMiddleware`) every body arrives as a stream, and Starlette's gzip
  compresses streamed bodies whatever their size. That would make `minimum_size` useless: a
  342-byte `/api/me` reply was gzipped in testing. Inside, it sees the route's single body and
  the size limit works. `security_headers` still adds CSP, `Cache-Control: no-store` and the
  rest to the compressed reply (tested in `tests/test_perf_r15.py`, and checked with curl).
- Level 6 is zlib's default balance of speed and size. Starlette's default of 9 costs more CPU
  for a few extra bytes.
- Already-compressed types (images, fonts, zip, gzip) are skipped by Starlette's default
  `exclude_content_types`, so backups and images are left alone.

## Result
`/api/state` on the wire, 10-year demo: 12,322 → 1,824 bytes (−85%). Static JS and CSS are
compressed too.

## Security
BREACH needs a secret in the body sitting next to text an attacker can reflect. Banktab's CSRF
defence is a custom header (decision 0005), not a token in the page, and session tokens live
only in an HttpOnly cookie. So compressing JSON doesn't open that attack.

## Alternatives
- Leave compression to the proxy. Rejected: most installs have no proxy that compresses. A
  proxy that compresses as well is harmless, because it sees `Content-Encoding: gzip` and passes
  the reply through.

## How to reverse
Delete the `app.add_middleware(GZipMiddleware, ...)` line and its import. Nothing else depends
on it.

## Sources
- Starlette 1.10.0 source, `starlette/middleware/gzip.py`: arguments, defaults (`minimum_size=500`,
  `compresslevel=9`), excluded content types, and streamed bodies (read 2026-12-26). The docs
  site https://www.starlette.io/middleware/ could not be reached from the build sandbox (DNS
  blocked) on 2026-12-26, so the installed source was used instead.
- https://www.breachattack.com/ (read 2026-12-26): BREACH needs HTTP compression, reflected user input *and* a secret such as a CSRF token in the body.
