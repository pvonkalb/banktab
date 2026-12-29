# 0004. Plain JavaScript, no build step

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
The front end is one person's project with a self-hosted audience. A bundler adds a toolchain, a lockfile of hundreds of packages, and supply-chain surface.

## Options
1. A framework (React, Vue, Svelte) with a bundler.
2. A small library without a build.
3. Plain ES modules, served as written.

## Decision
Option 3. `app/static/index.html` loads `app.js` as `type="module"` (`app/static/index.html:21`). The page is built with DOM calls and `textContent`, never `innerHTML` (`app/static/app.js:2`). There are no front-end dependencies.

## Consequences
- Nothing to install to work on the UI, and nothing to audit on the client side.
- A strict CSP is possible: scripts and styles from `'self'` only (`app/main.py:272-275`).
- `app.js` is one 5,855-line file (about 400 KB), served uncompressed and unminified. Compression and splitting are on the roadmap.
- No JavaScript unit tests; browser tests (Playwright) are the safety net. See `TESTING.md`.
- The service worker's shell list has to be edited by hand when file versions change (`app/static/sw.js:3`).
