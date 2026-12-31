"""Outgoing email: the log fallback, SMTP delivery (587/465), and failure handling."""
import logging
import sqlite3
import types

import pytest
from fastapi.testclient import TestClient

from app import accounts, main
from tests.test_api import H, make_household, reset_app

PW = "correct horse battery"
SMTP_ENV = ("BUDGET_SMTP_HOST", "BUDGET_SMTP_PORT", "BUDGET_SMTP_USER",
            "BUDGET_SMTP_PASSWORD", "BUDGET_SMTP_FROM")


class FakeSMTP:
    """Records what would have gone over the wire. Both SMTP and SMTP_SSL land here."""
    instances = []
    ssl = False
    fail_with = None

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.started_tls = False
        self.login_args = None
        self.sent = []
        self.closed = False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, msg):
        if FakeSMTP.fail_with is not None:
            raise FakeSMTP.fail_with
        self.sent.append(msg)


class FakeSMTPSSL(FakeSMTP):
    ssl = True


class SyncThread:
    """Runs the background send inline so assertions are deterministic."""
    def __init__(self, target, daemon=None, name=None):
        self.target = target

    def start(self):
        self.target()


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_with = None
    monkeypatch.setattr(accounts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(accounts.smtplib, "SMTP_SSL", FakeSMTPSSL)
    monkeypatch.setattr(accounts, "threading", types.SimpleNamespace(Thread=SyncThread))
    for key in SMTP_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BUDGET_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("BUDGET_SMTP_USER", "mailer@example.com")
    monkeypatch.setenv("BUDGET_SMTP_PASSWORD", "smtp-secret-pw")
    monkeypatch.setenv("BUDGET_SMTP_FROM", "Budget <budget@example.com>")
    return FakeSMTP.instances


# ---------------------------------------------------------------- no SMTP

def test_without_smtp_the_message_is_logged_and_printed(monkeypatch, caplog, capsys, smtp):
    monkeypatch.delenv("BUDGET_SMTP_HOST")
    assert accounts.email_enabled() is False
    with caplog.at_level(logging.WARNING, logger="budget"):
        accounts.send_email("sam@example.com", "Confirm your email for Banktab",
                            "Open this link: https://budget.example.com/#/verify?token=abc")
    assert smtp == []
    assert "sam@example.com" in caplog.text
    assert "Confirm your email for Banktab" in caplog.text
    out = capsys.readouterr().out
    assert "email to sam@example.com" in out
    assert "https://budget.example.com/#/verify?token=abc" in out


def test_email_enabled_follows_the_host_variable(monkeypatch):
    monkeypatch.delenv("BUDGET_SMTP_HOST", raising=False)
    assert accounts.email_enabled() is False
    monkeypatch.setenv("BUDGET_SMTP_HOST", " ")
    assert accounts.email_enabled() is True


# ---------------------------------------------------------------- SMTP

def test_port_587_uses_starttls_and_login_then_sends(caplog, smtp):
    accounts.send_email("sam@example.com", "Reset your Banktab password",
                        "Choose a new password: https://budget.example.com/#/reset?token=xyz")
    assert len(smtp) == 1
    s = smtp[0]
    assert (s.host, s.port, s.timeout) == ("smtp.example.com", 587, 20)
    assert s.started_tls is True
    assert s.login_args == ("mailer@example.com", "smtp-secret-pw")
    assert s.closed is True
    assert len(s.sent) == 1
    msg = s.sent[0]
    assert msg["To"] == "sam@example.com"
    assert msg["From"] == "Budget <budget@example.com>"
    assert msg["Subject"] == "Reset your Banktab password"
    assert "https://budget.example.com/#/reset?token=xyz" in msg.get_content()
    # the SMTP password never appears in the message headers or the log
    assert "smtp-secret-pw" not in msg.as_string()
    assert "smtp-secret-pw" not in caplog.text


def test_port_465_uses_ssl_without_starttls_and_without_login(monkeypatch, smtp):
    monkeypatch.setenv("BUDGET_SMTP_PORT", "465")
    monkeypatch.delenv("BUDGET_SMTP_USER")
    monkeypatch.delenv("BUDGET_SMTP_PASSWORD")
    monkeypatch.setenv("BUDGET_SMTP_FROM", "Budget <budget@example.com>")
    accounts.send_email("sam@example.com", "Subject", "Body")
    assert len(smtp) == 1
    s = smtp[0]
    assert isinstance(s, FakeSMTPSSL)
    assert (s.port, s.started_tls, s.login_args) == (465, False, None)
    assert len(s.sent) == 1


def test_from_falls_back_to_the_smtp_user(monkeypatch, smtp):
    monkeypatch.delenv("BUDGET_SMTP_FROM")
    accounts.send_email("sam@example.com", "Subject", "Body")
    assert smtp[0].sent[0]["From"] == "mailer@example.com"


def test_a_refusing_smtp_server_is_logged_not_raised(caplog, smtp):
    FakeSMTP.fail_with = OSError("connection refused")
    with caplog.at_level(logging.ERROR, logger="budget"):
        accounts.send_email("sam@example.com", "Subject", "Body")
    assert any("Sending email to sam@example.com failed" in r.getMessage() for r in caplog.records)
    assert any(r.exc_info for r in caplog.records)
    assert "smtp-secret-pw" not in caplog.text


@pytest.mark.parametrize("bad_port", ["not-a-number", ""])
def test_bad_smtp_port_is_logged_not_raised(monkeypatch, caplog, smtp, bad_port):
    monkeypatch.setenv("BUDGET_SMTP_PORT", bad_port)
    with caplog.at_level(logging.ERROR, logger="budget"):
        accounts.send_email("sam@example.com", "Subject", "Body")
    assert any("Sending email to sam@example.com failed" in r.getMessage() for r in caplog.records)
    assert smtp == []


# ---------------------------------------------------------------- through the app

def _login(c):
    r = c.post("/api/login", headers=H, json={"username": "sam", "password": PW})
    assert r.status_code == 200


def test_invite_email_contains_the_link_and_no_password(tmp_path, monkeypatch, smtp):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Sam & Alex", "sam")
    monkeypatch.setattr(main, "BASE_URL", "https://budget.example.com")
    c = TestClient(main.app)
    _login(c)
    r = c.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW})
    assert r.status_code == 200 and r.json()["emailed"] is True
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    msg = smtp[0].sent[0]
    assert msg["To"] == "alex@example.com"
    assert "invited you" in msg["Subject"]
    body = msg.get_content()
    assert "https://budget.example.com/#/join?token=" in body
    assert r.json()["link"] in body
    assert PW not in msg.as_string()
    main._households.clear()
    if main._acct:
        main._acct.close()
        main._acct = None


def test_invite_with_a_newline_in_the_display_name_still_sends(tmp_path, monkeypatch, smtp, caplog):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Sam & Alex", "sam")
    monkeypatch.setattr(main, "BASE_URL", "https://budget.example.com")
    c = TestClient(main.app)
    _login(c)
    r = c.patch("/api/account", headers=H, json={"display_name": "Sam\nBcc: evil@example.com"})
    assert r.status_code == 200
    with caplog.at_level(logging.ERROR, logger="budget"):
        r = c.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW})
    assert r.status_code == 200 and r.json()["emailed"] is True
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    msg = smtp[0].sent[0]
    assert msg["To"] == "alex@example.com"
    assert "\nBcc:" not in str(msg["Subject"])
    main._households.clear()
    if main._acct:
        main._acct.close()
        main._acct = None


def test_invite_with_a_newline_in_the_household_name_still_sends(tmp_path, monkeypatch, smtp):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Sam\nX-Test: 1", "sam")
    monkeypatch.setattr(main, "BASE_URL", "https://budget.example.com")
    c = TestClient(main.app)
    _login(c)
    r = c.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW})
    assert r.status_code == 200 and r.json()["emailed"] is True
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    main._households.clear()
    if main._acct:
        main._acct.close()
        main._acct = None


def test_send_email_cleans_headers_with_line_breaks(monkeypatch, smtp):
    """Old saved rows (or a migration) can still hold a newline. The send must not fail."""
    monkeypatch.setenv("BUDGET_SMTP_FROM", "Budget\nBcc: evil@example.com <budget@example.com>")
    accounts.send_email("alex@example.com", "Sam\nBcc: evil@example.com invited you\r\nX-Test: 1", "Body")
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    msg = smtp[0].sent[0]
    assert str(msg["Subject"]) == "Sam Bcc: evil@example.com invited you X-Test: 1"
    assert "\n" not in str(msg["Subject"]) and "\r" not in str(msg["Subject"])
    assert "Budget Bcc: evil@example.com" in str(msg["From"])
    assert msg["Bcc"] is None and "\nBcc:" not in msg.as_string()


def test_send_email_cleans_a_newline_in_the_recipient_header(smtp):
    accounts.send_email("alex@example.com\nBcc: evil@example.com", "Subject", "Body")
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    msg = smtp[0].sent[0]
    assert "alex@example.com" in msg.as_string().splitlines()[1]
    assert msg["Bcc"] is None and "\nBcc:" not in msg.as_string()


def test_invite_still_sends_for_a_legacy_row_with_a_newline_in_its_names(tmp_path, monkeypatch, smtp):
    """A household or account saved before names were cleaned on write."""
    reset_app(monkeypatch, tmp_path)
    hid, uid = make_household(tmp_path, "Sam & Alex", "sam")
    conn = sqlite3.connect(tmp_path / "accounts.db")
    conn.execute("UPDATE households SET name=? WHERE id=?", ("Sam\nX-Test: 1", hid))
    conn.execute("UPDATE users SET display_name=? WHERE id=?", ("Sam\nBcc: evil@example.com", uid))
    conn.commit()
    conn.close()
    monkeypatch.setattr(main, "BASE_URL", "https://budget.example.com")
    c = TestClient(main.app)
    _login(c)
    r = c.post("/api/household/invites", headers=H, json={"email": "alex@example.com", "password": PW})
    assert r.status_code == 200 and r.json()["emailed"] is True
    assert len(smtp) == 1 and len(smtp[0].sent) == 1
    msg = smtp[0].sent[0]
    assert str(msg["Subject"]) == "Sam Bcc: evil@example.com invited you to Sam X-Test: 1"
    assert msg["Bcc"] is None
    main._households.clear()
    if main._acct:
        main._acct.close()
        main._acct = None
