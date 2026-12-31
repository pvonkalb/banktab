# 0030: The API reference is a generated file; the live docs URLs stay off

Date: 2026-12-31 · Status: accepted

## Context
FastAPI can serve `/docs`, `/redoc` and `/openapi.json` itself, but Banktab turns all three off
(`docs_url=None, redoc_url=None, openapi_url=None`): the schema is not something the running
server needs to expose, and the app-shell fallback would otherwise answer those paths with
`index.html`. Reading the API still matters for anyone extending or integrating with it.

## Decision
- **One generated file, `docs/openapi.json`.** `tools/openapi.py` imports the app and writes
  `app.openapi()` to `docs/openapi.json`: sorted keys at every level, two-space indent, LF line
  endings, one trailing newline, written as UTF-8. Running the tool twice, from any folder and
  with any environment, gives the same bytes.
- **The file carries no deployment details.** No `servers` entry, no data folder, no mail or
  base-URL settings; the schema comes from the route declarations and Pydantic models only.
- **Every operation has a `summary` and a tag.** Tags and their descriptions live in
  `OPENAPI_TAGS` in `app/main.py`; each route declares its summary and tag on the decorator.
  This is metadata only: routes, responses and checks are unchanged.
- **Non-API routes stay out of the reference.** Static files, `/sw.js`, `/manifest.webmanifest`,
  the `/{path:path}` app-shell fallback, the retired GET export links (which answer 405) and
  the `/mcp` method hint use `include_in_schema=False`. An allowlist in the test names them, so
  a new API route cannot silently fall out of the reference.
- **The live URLs answer 404.** The app-shell fallback (`spa`) refuses `docs`, `redoc`,
  `openapi.json` and the OAuth redirect path under `/docs` (with or without a trailing slash)
  instead of serving the app, matching the intent of turning the built-in docs off.
- **A test keeps the file truthful.** `tests/test_openapi_reference.py` compares the committed
  file with a fresh render (the failure names `python tools/openapi.py`), walks `app.routes` to
  prove every route is present, checks every operation's summary and tag, and checks the live
  404s and the stability of the output.

## Consequences
- A route change without regenerating the file fails the unit suite until
  `python tools/openapi.py` is run. A reviewer can read the diff of the generated file to see
  what changed in the API.
- The file is large (several thousand lines) because it includes every request and response
  model. It is documentation, not served at runtime, and no run-time code reads it.
- Adding a route means choosing a summary and an existing tag (or a new one in `OPENAPI_TAGS`).
- To reverse: delete `docs/openapi.json` and `tools/openapi.py`, drop the metadata from the
  route decorators, and pass `openapi_url="/openapi.json"` to `FastAPI(...)` if serving the
  built-in docs is wanted again.
