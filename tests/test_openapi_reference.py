"""The API reference (docs/openapi.json) stays in step with the app, and /docs stays off.

Regenerate the reference after changing any route:  python tools/openapi.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "docs" / "openapi.json"
TOOL_PATH = ROOT / "tools" / "openapi.py"
REGENERATE = "python tools/openapi.py"

# Routes that stay out of the reference on purpose: the retired GET export links (they answer 405),
# the MCP method hint (POST /mcp is the real one), and the front-end files and app-shell fallback.
NOT_IN_REFERENCE = {
    ("/api/export.csv", ("GET", "HEAD")),
    ("/api/tags/{tid}/export.csv", ("GET", "HEAD")),
    ("/mcp", ("DELETE", "GET", "PATCH", "PUT")),
    ("/sw.js", ("GET",)),
    ("/manifest.webmanifest", ("GET",)),
    ("/{path:path}", ("GET",)),
}


def _app():
    from app import main
    return main.app


def _tool():
    spec = importlib.util.spec_from_file_location("openapi_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _committed() -> str:
    # Read raw bytes so CRLF and lone CR survive: universal newlines would hide them.
    return SPEC_PATH.read_bytes().decode("utf-8")


def _run_tool(*args: str, env: dict | None = None, cwd: Path | None = None):
    full_env = dict(os.environ)
    full_env["BUDGET_DATA_DIR"] = str(Path(cwd or ROOT) / "no-data-here")
    if env:
        full_env.update(env)
    return subprocess.run([sys.executable, str(TOOL_PATH), *args], capture_output=True, text=True,
                          env=full_env, cwd=str(cwd or ROOT), timeout=120)


# ---------------------------------------------------------------- the live app keeps the docs off

@pytest.mark.parametrize("path", [
    "/docs", "/docs/", "/docs//", "/redoc", "/redoc/",
    "/openapi.json", "/openapi.json/", "/docs/oauth2-redirect", "/docs/oauth2-redirect/",
])
def test_builtin_docs_urls_return_404(path):
    r = TestClient(_app()).get(path)
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


@pytest.mark.parametrize("path", ["/docs-not", "/redocs", "/openapi.jsonx", "/docs/oauth2-redirect/more"])
def test_paths_that_merely_start_like_the_docs_still_serve_the_app_shell(path):
    r = TestClient(_app()).get(path)
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


@pytest.mark.parametrize("path,kind", [
    ("/sw.js", "javascript"), ("/manifest.webmanifest", "manifest"), ("/static/app.js", "javascript"),
])
def test_service_worker_manifest_and_static_files_are_not_swallowed_by_the_docs_404(path, kind):
    r = TestClient(_app()).get(path)
    assert r.status_code == 200
    assert kind in r.headers["content-type"]


def test_app_shell_and_api_404_still_work():
    c = TestClient(_app())
    shell = c.get("/bank")
    assert shell.status_code == 200
    assert "text/html" in shell.headers["content-type"]
    api = c.get("/api/does-not-exist")
    assert api.status_code == 404
    assert api.headers["content-type"].startswith("application/json")


def test_retired_export_links_still_answer_405_not_404():
    r = TestClient(_app()).get("/api/export.csv")
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


def test_docs_urls_do_not_appear_as_api_routes():
    paths = json.loads(_committed())["paths"]
    assert not any(p in ("/docs", "/redoc", "/openapi.json") for p in paths)


# ---------------------------------------------------------------- the committed file matches the app

def test_committed_reference_matches_the_app():
    tool = _tool()
    expected = tool.render(tool.build())
    actual = _committed()
    if actual != expected:
        pytest.fail(f"docs/openapi.json is out of date with the app. Regenerate it with: {REGENERATE}")


def test_tool_check_mode_reports_a_stale_file(tmp_path):
    ok = _run_tool("--check")
    assert ok.returncode == 0, ok.stderr

    stale = tmp_path / "openapi.json"
    stale.write_text(_committed().replace('"Banktab API"', '"Old title"'), encoding="utf-8")
    bad = _run_tool("--check", "--out", str(stale))
    assert bad.returncode == 1
    assert "is out of date" in bad.stderr
    assert REGENERATE in bad.stderr

    missing = _run_tool("--check", "--out", str(tmp_path / "absent.json"))
    assert missing.returncode == 1
    assert REGENERATE in missing.stderr


def test_crlf_copy_is_out_of_date_and_fails_the_lf_check(tmp_path):
    """Regression: universal newlines turned CRLF into LF before comparing, so both checks passed."""
    crlf = SPEC_PATH.read_bytes().replace(b"\n", b"\r\n")
    copy = tmp_path / "openapi.json"
    copy.write_bytes(crlf)
    bad = _run_tool("--check", "--out", str(copy))
    assert bad.returncode == 1
    assert "is out of date" in bad.stderr
    assert "Traceback" not in bad.stderr
    # The LF assertion reads the file the same way the tool now does, so it sees the CR.
    text = crlf.decode("utf-8")
    assert "\r" in text
    assert json.dumps(json.loads(text), indent=2, sort_keys=True, ensure_ascii=False) + "\n" != text


def test_non_utf8_copy_is_reported_as_out_of_date(tmp_path):
    bad_bytes = tmp_path / "openapi.json"
    bad_bytes.write_bytes(b"\xff\xfe not utf-8")
    res = _run_tool("--check", "--out", str(bad_bytes))
    assert res.returncode == 1
    assert "is out of date" in res.stderr
    assert "Traceback" not in res.stderr


def test_out_to_a_directory_is_a_short_error(tmp_path):
    res = _run_tool("--out", str(tmp_path))
    assert res.returncode == 1
    assert res.stderr.startswith("error: ")
    assert "Traceback" not in res.stderr


def test_check_out_a_directory_is_a_short_error(tmp_path):
    res = _run_tool("--check", "--out", str(tmp_path))
    assert res.returncode == 1
    assert res.stderr.startswith("error: ")
    assert "Traceback" not in res.stderr


def test_out_into_an_unwritable_folder_is_a_short_error(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        if os.access(ro, os.W_OK):
            pytest.skip("running as a user that ignores folder permissions")
        res = _run_tool("--out", str(ro / "x.json"))
        assert res.returncode == 1
        assert res.stderr.startswith("error: ")
        assert "Traceback" not in res.stderr
    finally:
        ro.chmod(0o755)


def test_tool_writes_identical_bytes_from_any_working_directory(tmp_path):
    out = tmp_path / "nested" / "openapi.json"
    res = _run_tool("--out", str(out), cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert out.read_bytes() == SPEC_PATH.read_bytes()


def test_reference_does_not_depend_on_environment_or_data(tmp_path):
    """Server URL, data folder and mail settings in the environment must not leak into the file."""
    env = {
        "BUDGET_BASE_URL": "https://secret-host.example.test",
        "BUDGET_SMTP_HOST": "smtp.example.test",
        "BUDGET_SMTP_USER": "mailer@example.test",
        "BUDGET_SMTP_PASSWORD": "hunter2-smtp-secret",
        "BUDGET_SMTP_FROM": "Budget <budget@example.test>",
        "BUDGET_SOURCE_URL": "https://source.example.test/banktab",
        "BUDGET_PASSWORD": "hunter2-password",
    }
    out = tmp_path / "openapi.json"
    res = _run_tool("--out", str(out), env=env, cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert out.read_bytes() == SPEC_PATH.read_bytes()
    text = out.read_text(encoding="utf-8")
    for leaked in env.values():
        assert leaked not in text
    for word in ("secret-host", "hunter2", "smtp.example", "data/households", "accounts.db"):
        assert word not in text


# ---------------------------------------------------------------- shape, stability, readability

def test_reference_is_sorted_lf_and_stable():
    text = _committed()
    assert "\r" not in text
    assert text.endswith("}\n") and not text.endswith("\n\n")
    spec = json.loads(text)
    # Re-serialising with the same rules gives back the exact file: keys are sorted at every level.
    assert json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n" == text
    tool = _tool()
    assert tool.render(tool.build()) == tool.render(tool.build())
    assert text.startswith('{\n  "components": {')


def test_reference_metadata():
    spec = json.loads(_committed())
    from app import main
    assert spec["openapi"].startswith("3.1.")
    assert spec["info"]["title"] == "Banktab API"
    assert spec["info"]["version"] == main.VERSION
    assert spec["info"]["description"]
    assert "servers" not in spec  # no deployment address baked in
    assert "http://" not in _committed() and "https://" not in _committed()


# ---------------------------------------------------------------- every route appears, labelled

def test_every_api_route_appears_in_the_reference():
    spec = json.loads(_committed())
    in_file = {(path, method.upper()) for path, ops in spec["paths"].items() for method in ops}
    from_routes: set[tuple[str, str]] = set()
    for route in _app().routes:
        if not isinstance(route, APIRoute):
            continue
        if route.include_in_schema:
            for method in route.methods:
                from_routes.add((route.path, method))
        else:
            key = (route.path, tuple(sorted(route.methods)))
            assert key in NOT_IN_REFERENCE, f"route {route.path} is hidden from the API reference without a reason"
    assert from_routes == in_file, {
        "missing from docs/openapi.json": sorted(from_routes - in_file),
        "not a route in the app": sorted(in_file - from_routes),
    }
    assert len(in_file) > 100


def test_no_api_route_is_hidden_except_the_retired_export_links():
    hidden = set()
    for route in _app().routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/") and not route.include_in_schema:
            hidden.add((route.path, tuple(sorted(route.methods))))
    assert hidden == {
        ("/api/export.csv", ("GET", "HEAD")),
        ("/api/tags/{tid}/export.csv", ("GET", "HEAD")),
    }


def test_reference_only_lists_api_routes():
    paths = json.loads(_committed())["paths"]
    odd = [p for p in paths if not (p.startswith("/api/") or p == "/mcp")]
    assert not odd, odd


def test_every_operation_has_a_summary_and_a_known_tag():
    spec = json.loads(_committed())
    declared = {t["name"]: t.get("description", "") for t in spec.get("tags", [])}
    assert declared and all(declared.values())
    used = set()
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            where = f"{method.upper()} {path}"
            summary = op.get("summary")
            assert isinstance(summary, str) and summary.strip(), f"no summary: {where}"
            assert summary == summary.strip() and "\n" not in summary and len(summary) <= 100, where
            tags = op.get("tags")
            assert isinstance(tags, list) and len(tags) == 1, f"no single tag: {where}"
            assert tags[0] in declared, f"unknown tag {tags[0]!r}: {where}"
            used.add(tags[0])
    assert used == set(declared), f"unused tag descriptions: {sorted(set(declared) - used)}"


def test_operation_ids_are_unique_and_request_json_bodies_are_named():
    spec = json.loads(_committed())
    ids = [op["operationId"] for ops in spec["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"[A-Za-z0-9_]+", i) for i in ids)
    schemas = spec["components"]["schemas"]
    bodies = 0
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            body = op.get("requestBody")
            if body is None:
                continue
            bodies += 1
            schema = body["content"]["application/json"]["schema"]
            # Either a named schema directly, or an optional body (anyOf with a null branch) of one.
            branches = [schema] if "$ref" in schema else [
                b for b in schema.get("anyOf", []) if b.get("type") != "null"]
            assert branches, f"{method.upper()} {path} has an unnamed body: {schema}"
            for branch in branches:
                ref = branch.get("$ref", "")
                assert ref.startswith("#/components/schemas/"), f"{method.upper()} {path} has an unnamed body"
                assert ref.rsplit("/", 1)[1] in schemas, f"{method.upper()} {path} points at a missing schema"
    assert bodies > 50


def test_no_secret_looking_keys_or_values_in_reference():
    text = _committed()
    for needle in ("password_hash", "totp_secret", "server_secret", "btai_", "token_hash", "device.key"):
        assert needle not in text
