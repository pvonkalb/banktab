# Third-party software

Banktab itself is AGPL-3.0 (see `LICENSE`). Everything it depends on must be permissive
(MIT, BSD, Apache-2.0, ISC, PSF) or a weak copyleft that we don't modify. This file records each
dependency, its licence, and how that was checked. Last checked: **2026-12-25**.

**Result: no GPL or AGPL dependency, runtime or dev. One weak-copyleft item (certifi, MPL-2.0),
dev-only, not shipped, not modified.**

## How each licence was checked

Two independent sources per package:

1. **Package metadata**, the `License-Expression`, `License` and `Classifier` fields of the
   installed wheel's `METADATA`. This is the same metadata PyPI shows on the project page.
2. **The licence file shipped inside the package** (`LICENSE*`/`COPYING*`), read to confirm it
   matches the claimed licence (MIT: "Permission is hereby granted"; BSD: "Redistribution and
   use… Neither the name"; Apache: "Apache License"; and so on).

Both were read from the pinned versions in a clean virtualenv built from `requirements.txt` and
`requirements-dev.txt`, with a small script that walks the dependency tree
(`importlib.metadata`). We did not browse each PyPI page or repository on the web, so the URL
column is where to re-check, not a record of a page we read. Re-run the check at every version
bump. `tests/test_third_party.py` fails if a pinned requirement is missing here or listed with
a different version.

## Runtime (shipped in the Docker image)

Direct dependencies are pinned in `requirements.txt`. The rest are installed by pip because
they depend on them (not pinned by us).

| Package | Version | Licence (package metadata) | Licence file says | Pulled in by | URL |
|---|---|---|---|---|---|
| fastapi | 0.165.0 | MIT | MIT | direct | [PyPI](https://pypi.org/project/fastapi/0.165.0/) |
| starlette | 1.10.0 | BSD-3-Clause | BSD-3-Clause | direct | [PyPI](https://pypi.org/project/starlette/1.10.0/) |
| uvicorn | 0.54.0 | BSD-3-Clause | BSD-3-Clause | direct (`[standard]` extra) | [PyPI](https://pypi.org/project/uvicorn/0.54.0/) |
| segno | 1.6.6 | BSD (classifier "BSD License"; no SPDX field) | BSD-3-Clause text ("Redistribution and use… Neither the name") | direct | [PyPI](https://pypi.org/project/segno/1.6.6/) |
| pydantic | 2.14.4 | MIT | MIT | fastapi | [PyPI](https://pypi.org/project/pydantic/2.14.4/) |
| pydantic_core | 2.50.5 | MIT | MIT | pydantic | [PyPI](https://pypi.org/project/pydantic-core/2.50.5/) |
| annotated-types | 0.8.0 | MIT | MIT | pydantic | [PyPI](https://pypi.org/project/annotated-types/0.8.0/) |
| annotated-doc | 0.0.7 | MIT | MIT | fastapi | [PyPI](https://pypi.org/project/annotated-doc/0.0.7/) |
| typing-inspection | 0.4.5 | MIT | MIT | pydantic | [PyPI](https://pypi.org/project/typing-inspection/0.4.5/) |
| typing_extensions | 4.16.0 | PSF-2.0 | PSF-2.0 | fastapi, pydantic | [PyPI](https://pypi.org/project/typing-extensions/4.16.0/) |
| anyio | 4.16.0 | MIT | MIT | starlette | [PyPI](https://pypi.org/project/anyio/4.16.0/) |
| idna | 3.22 | BSD-3-Clause | BSD-3-Clause | anyio | [PyPI](https://pypi.org/project/idna/3.22/) |
| opentelemetry-api | 1.46.2 | Apache-2.0 | Apache-2.0 | fastapi | [PyPI](https://pypi.org/project/opentelemetry-api/1.46.2/) |
| click | 8.5.1 | BSD-3-Clause | BSD-3-Clause | uvicorn | [PyPI](https://pypi.org/project/click/8.5.1/) |
| h11 | 0.16.0 | MIT | MIT | uvicorn | [PyPI](https://pypi.org/project/h11/0.16.0/) |
| httptools | 0.9.0 | MIT | MIT | uvicorn[standard] | [PyPI](https://pypi.org/project/httptools/0.9.0/) |
| python-dotenv | 1.2.4 | BSD-3-Clause | BSD-3-Clause | uvicorn[standard] | [PyPI](https://pypi.org/project/python-dotenv/1.2.4/) |
| PyYAML | 6.0.5 | MIT | MIT | uvicorn[standard] | [PyPI](https://pypi.org/project/pyyaml/6.0.5/) |
| uvloop | 0.24.0 | MIT OR Apache-2.0 (metadata says "MIT License"; classifiers list both) | MIT and Apache-2.0 files both shipped | uvicorn[standard] | [PyPI](https://pypi.org/project/uvloop/0.24.0/) |
| watchfiles | 1.3.0 | MIT | MIT | uvicorn[standard] | [PyPI](https://pypi.org/project/watchfiles/1.3.0/) |
| websockets | 17.4 | BSD-3-Clause | BSD-3-Clause | uvicorn[standard] | [PyPI](https://pypi.org/project/websockets/17.4/) |

## Development and test only (not shipped)

From `requirements-dev.txt` (it includes `requirements.txt`). Used by tests and CI only.

| Package | Version | Licence (package metadata) | Licence file says | Pulled in by | URL |
|---|---|---|---|---|---|
| pytest | 9.0.3 | MIT | MIT | direct | [PyPI](https://pypi.org/project/pytest/9.0.3/) |
| pytest-cov | 7.1.0 | MIT | MIT (`LICENSE` in the wheel) | direct | [PyPI](https://pypi.org/project/pytest-cov/7.1.0/) |
| coverage | 7.18.1 | Apache-2.0 (metadata `License`; no SPDX field) | Apache-2.0 (`LICENSE.txt` in the wheel) | pytest-cov | [PyPI](https://pypi.org/project/coverage/7.18.1/) |
| httpx | 0.28.1 | BSD-3-Clause | BSD-3-Clause | direct | [PyPI](https://pypi.org/project/httpx/0.28.1/) |
| playwright | 1.49.1 | Apache-2.0 | Apache-2.0 (the bundled driver also carries MIT text) | direct | [PyPI](https://pypi.org/project/playwright/1.49.1/) |
| hypothesis | 6.179.0 | MPL-2.0 | MPL-2.0 (`LICENSE.txt` in the wheel) | direct | [PyPI](https://pypi.org/project/hypothesis/6.179.0/) |
| sortedcontainers | 2.4.0 | Apache-2.0 | Apache-2.0 | hypothesis | [PyPI](https://pypi.org/project/sortedcontainers/2.4.0/) |
| httpcore | 1.0.9 | BSD-3-Clause | BSD-3-Clause | httpx | [PyPI](https://pypi.org/project/httpcore/1.0.9/) |
| certifi | 2026.11.20 | **MPL-2.0** | MPL-2.0 | httpx | [PyPI](https://pypi.org/project/certifi/2026.11.20/) |
| greenlet | 3.1.1 | MIT | MIT (plus PSF text for some files) | playwright | [PyPI](https://pypi.org/project/greenlet/3.1.1/) |
| pyee | 12.0.0 | MIT | MIT | playwright | [PyPI](https://pypi.org/project/pyee/12.0.0/) |
| iniconfig | 2.3.1 | MIT | MIT | pytest | [PyPI](https://pypi.org/project/iniconfig/2.3.1/) |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | dual; both licence files shipped | pytest | [PyPI](https://pypi.org/project/packaging/26.4/) |
| pluggy | 1.7.0 | MIT | MIT | pytest | [PyPI](https://pypi.org/project/pluggy/1.7.0/) |
| Pygments | 2.21.1 | BSD-2-Clause | BSD-2-Clause | pytest | [PyPI](https://pypi.org/project/pygments/2.21.1/) |

### Flagged: non-permissive licence

- **certifi 2026.11.20, MPL-2.0** (weak copyleft, file-level). It comes in through `httpx`, which
  is a dev/test dependency (the test client). It is **not** in the Docker image, and we don't
  modify it, so MPL-2.0 puts no obligation on Banktab's code. If `httpx` ever becomes a runtime
  dependency, re-read this entry and ask the maintainer first.
- **typing_extensions, PSF-2.0**: permissive; listed because it is a different licence name.

## Not Python packages

| Item | Licence | Where used | Notes |
|---|---|---|---|
| Chromium (downloaded by `playwright install chromium`) | BSD-3-Clause plus the licences of its bundled parts | Browser tests and screenshots | Dev/CI only, not shipped. |
| axe-core | MPL-2.0 | Accessibility audits, run by hand | **Audit-only, not shipped, not vendored in this repo** (no copy of it is under `app/` or `tests/`). If a test ever vendors it, add it above. |
| `age` | BSD-3-Clause (verified 2026-12-25: [LICENSE](https://github.com/FiloSottile/age/blob/main/LICENSE) and [pkg.go.dev](https://pkg.go.dev/filippo.io/age)) | `tools/offsite_backup.py` (runs on the host) | Called as a program, not linked; not in the image. |
| `rclone` | MIT (verified 2026-12-25: [COPYING](https://github.com/rclone/rclone/blob/master/COPYING) and [pkg.go.dev](https://pkg.go.dev/github.com/rclone/rclone)) | `tools/offsite_backup.py` (runs on the host) | Called as a program; not in the image. |
| `python:3.13-slim` base image | Python: PSF-2.0; Debian packages: various, mostly GPL | `Dockerfile` | A base image is distributed as is; Banktab doesn't link to its GPL packages. |
| Yahoo Finance chart endpoint | Not a dependency; a network service | `app/vaults.py` | Sends ticker symbols only. Their terms apply to anyone using it; it can be switched off with `BANKTAB_NO_PRICES=1`. |

`age` and `rclone` licences were checked against two sources each: the project's own licence file
and pkg.go.dev's licence detection. Neither is bundled; re-check if that ever changes.

## CI-only tools

Installed by `.github/workflows/ci.yml`, never by `requirements*.txt`, and not shipped. The tool is
pinned; its own dependencies are resolved by pip at CI time and are not listed here.

| Tool | Version | Licence | Where used | Sources |
|---|---|---|---|---|
| pip-audit | 2.10.1 | Apache-2.0 | `audit` job in CI | PyPI classifier ("Apache Software License"), [pypi.org/project/pip-audit/2.10.1](https://pypi.org/project/pip-audit/2.10.1/); the shipped `LICENSE` file is Apache License 2.0 |

## Front end

None. `app/static/` is hand-written HTML, CSS and JavaScript. No framework, font, icon set,
analytics or CDN script. The CSP blocks third-party scripts.
