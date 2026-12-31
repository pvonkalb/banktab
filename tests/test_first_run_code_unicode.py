"""A setup code typed with non-ASCII characters is a plain wrong code, not a server error."""
import json

import pytest
from fastapi.testclient import TestClient

from app import main
from tests.test_api import H, reset_app


@pytest.mark.parametrize("code", [
    "ÉÉÉÉ-ÉÉÉÉ",
    "١٢٣٤-٥٦٧٨",
    "１２３４-５６７８",
    "ABCD-EF\u200bG",            # zero-width space inside an otherwise ASCII code
    "😀😀😀😀-😀😀😀😀",
])
def test_a_non_ascii_setup_code_is_a_plain_refusal(tmp_path, monkeypatch, code):
    reset_app(monkeypatch, tmp_path)
    c = TestClient(main.app, raise_server_exceptions=False)
    try:
        assert c.get("/api/config").json()["first_run"] is True
        bad = {"code": code, "name": "Sam", "login": "sam",
               "password": "correct horse battery", "household": "Home"}
        r = c.post("/api/first-run", headers={**H, "content-type": "application/json"},
                   content=json.dumps(bad))
        assert r.status_code == 400, (r.status_code, r.text[:200])
        assert "setup code isn't right" in r.json()["detail"]
        # The refusal must not use up the one-time code.
        good = {**bad, "code": main._setup_code}
        ok = c.post("/api/first-run", headers=H, json=good)
        assert ok.status_code == 200, (ok.status_code, ok.text[:200])
    finally:
        for conn in list(main._households.values()) + [main._acct]:
            if conn:
                conn.close()


def test_an_unpaired_surrogate_setup_code_is_refused_not_500(tmp_path, monkeypatch):
    """A lone surrogate can arrive in raw JSON. The parser refuses it as a bad request,
    never a server error, and leaves the one-time code unused."""
    reset_app(monkeypatch, tmp_path)
    c = TestClient(main.app, raise_server_exceptions=False)
    try:
        assert c.get("/api/config").json()["first_run"] is True
        bad = {"code": "\ud800\ud800-\ud800\ud800", "name": "Sam", "login": "sam",
               "password": "correct horse battery", "household": "Home"}
        # Raw content: httpx cannot encode an unpaired surrogate in its own json= path.
        r = c.post("/api/first-run", headers={**H, "content-type": "application/json"},
                   content=json.dumps(bad))
        assert r.status_code in (400, 422), (r.status_code, r.text[:200])
        ok = c.post("/api/first-run", headers=H, json={**bad, "code": main._setup_code})
        assert ok.status_code == 200, (ok.status_code, ok.text[:200])
    finally:
        for conn in list(main._households.values()) + [main._acct]:
            if conn:
                conn.close()
