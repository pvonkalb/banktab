"""Every route that reads a request body obeys the same size rules.

The middleware refuses a streamed body with no Content-Length (411) and anything over
MAX_BODY (413) before the route runs. The AI connector and debug event routes add their own
smaller limit on top, so they must not be a way around the shared rule.
"""
import pytest
from fastapi.testclient import TestClient

from app import main
from tests.test_api import H, reset_app, make_household

CHUNKED = {"transfer-encoding": "chunked"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Home", "sam")
    yield TestClient(main.app)
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


@pytest.mark.parametrize("method,path", [
    ("POST", "/mcp"),
    ("POST", "/api/debug/abc/events"),
    ("DELETE", "/api/ai-keys/1"),
    ("PATCH", "/api/account"),
    ("PUT", "/api/tags/1"),
])
def test_a_streamed_body_without_a_length_is_refused_on_write_methods(client, method, path):
    r = client.request(method, path, headers={**H, **CHUNKED}, content=iter([b"{}"]))
    assert r.status_code == 411
    assert r.json()["detail"] == "Content-Length required"


def test_a_content_length_over_the_shared_limit_is_refused_before_the_route(client):
    # Over MAX_BODY: the middleware refuses it without reading any of the body, even though
    # the body sent here is tiny and the route would refuse it for a different reason.
    r = client.post("/mcp", headers={**H, "content-length": str(main.MAX_BODY + 1)},
                    content=b"{}")
    assert r.status_code == 413
    assert r.json()["detail"] == "That's too big to upload."


def test_the_mcp_route_refuses_a_body_over_its_own_limit(client):
    body = b'{"jsonrpc":"2.0","id":1,"method":"ping","pad":"' + b"x" * main.AI_MAX_REQUEST + b'"}'
    assert len(body) < main.MAX_BODY
    r = client.post("/mcp", headers={**H, "content-type": "application/json"}, content=body)
    assert r.status_code == 413
    assert r.json()["detail"] == "Too big"
