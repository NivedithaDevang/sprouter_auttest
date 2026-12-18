from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import automation.utils.otp_handler as otp_handler


def _message(*, sender="otp@example.test", subject="Email verification", text=None):
    return SimpleNamespace(
        sender=[SimpleNamespace(email=sender)],
        subject=subject,
        text=SimpleNamespace(body=text),
        html=SimpleNamespace(body=None),
    )


def test_get_otp_uses_mailosaur_recipient_and_checkpoint(monkeypatch, capsys):
    received_after = datetime.now(timezone.utc)
    calls = {}

    class Messages:
        def get(self, server_id, criteria, **kwargs):
            calls["server_id"] = server_id
            calls["criteria"] = criteria
            calls["kwargs"] = kwargs
            return _message(text="Your verification code is 123456.")

    client = SimpleNamespace(messages=Messages())
    monkeypatch.setenv("MAILOSAUR_API_KEY", "test-api-key")
    monkeypatch.setenv("OTP_SENDER", "Sprouter <otp@example.test>")
    monkeypatch.setenv("OTP_SUBJECT", "verification")
    monkeypatch.setattr(otp_handler, "MAILOSAUR_SERVER_ID", "server123")
    monkeypatch.setattr(otp_handler, "MailosaurClient", lambda key: client)

    assert otp_handler.get_otp("signup@example.test", received_after) == "123456"
    assert calls["server_id"] == "server123"
    assert calls["criteria"].sent_to == "signup@example.test"
    assert calls["criteria"].sent_from == "otp@example.test"
    assert calls["criteria"].subject == "verification"
    assert calls["kwargs"]["received_after"] == received_after
    assert calls["kwargs"]["timeout"] == otp_handler.OTP_TIMEOUT_MS
    assert "123456" not in capsys.readouterr().out


def test_get_otp_extracts_spaced_digits_from_html(monkeypatch):
    class Messages:
        def get(self, *_args, **_kwargs):
            message = _message(text=None)
            message.html.body = (
                "<p>Your OTP:</p><span>1</span><span>2</span><span>3</span>"
                "<span>4</span><span>5</span><span>6</span>"
            )
            return message

    monkeypatch.setenv("MAILOSAUR_API_KEY", "test-api-key")
    monkeypatch.setenv("OTP_SENDER", "")
    monkeypatch.setenv("OTP_SUBJECT", "")
    monkeypatch.setattr(otp_handler, "MAILOSAUR_SERVER_ID", "server123")
    monkeypatch.setattr(
        otp_handler,
        "MailosaurClient",
        lambda _key: SimpleNamespace(messages=Messages()),
    )

    assert otp_handler.get_otp(
        "signup@example.test", datetime.now(timezone.utc)
    ) == "123456"


def test_get_otp_rejects_naive_checkpoint():
    with pytest.raises(ValueError, match="timezone-aware"):
        otp_handler.get_otp("signup@example.test", datetime.now())


def test_validate_inbox_connection_checks_configured_server(monkeypatch):
    calls = []

    class Servers:
        def get(self, server_id):
            calls.append(server_id)

    monkeypatch.setenv("MAILOSAUR_API_KEY", "test-api-key")
    monkeypatch.setattr(otp_handler, "MAILOSAUR_SERVER_ID", "server123")
    monkeypatch.setattr(
        otp_handler,
        "MailosaurClient",
        lambda _key: SimpleNamespace(servers=Servers()),
    )

    otp_handler.validate_inbox_connection()

    assert calls == ["server123"]
