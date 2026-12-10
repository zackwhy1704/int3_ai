"""M6 mail sender (app/mail.py): the SMTP interface, against the local fake (Mailpit, compose dev profile).

  docker compose --profile dev up -d mailpit   # then scripts/run-tests.sh backend
"""

from __future__ import annotations

import json
import os
import re
import secrets
import urllib.request

import pytest

from app import config, mail

MAILPIT = os.environ.get("MAILPIT_API_URL", "http://mailpit:8025")


def mailpit(path: str, method: str = "GET"):
    req = urllib.request.Request(MAILPIT + path, method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        body = r.read()
    return json.loads(body) if body else None


def mailpit_messages_to(to: str) -> list[dict]:
    found = mailpit(f"/api/v1/search?query={urllib.request.quote('to:' + to)}")
    return found["messages"]


def mailpit_text(message_id: str) -> str:
    return mailpit(f"/api/v1/message/{message_id}")["Text"]


def test_the_code_email_carries_the_code_and_the_warning_and_no_link_or_image():
    subject, text, html = mail.signin_code_message("042917", 10)
    assert subject == "Your int3 sign-in code"
    for part in (text, html):
        assert "042917" in part and "10 minutes" in part
        assert "never ask for this code" in part and "ignore this email" in part
        assert not re.search(r"https?://|www\.|<a\b|<img\b", part, re.I)


def test_unconfigured_mail_refuses_to_send(monkeypatch):
    monkeypatch.setattr(config, "MAIL_SMTP_HOST", "")
    with pytest.raises(mail.MailError):
        mail.mailer().send("a@brindlewood.example", "s", "t", "<p>h</p>")


def test_production_refuses_plaintext_smtp(monkeypatch):
    monkeypatch.setattr(config, "ENV", "production")
    with pytest.raises(mail.MailError):
        mail.SmtpMailer("mailpit", 1025, "", "", "int3 <no-reply@int3.invalid>", "none")


def test_a_refused_send_names_no_recipient(monkeypatch):
    m = mail.SmtpMailer("127.0.0.1", 9, "", "", "int3 <no-reply@int3.invalid>", "none", timeout=2)
    with pytest.raises(mail.MailError) as e:
        m.send("leaky.person@brindlewood.example", "s", "t", "<p>h</p>")
    assert "leaky" not in str(e.value)


def test_the_smtp_sender_delivers_to_the_local_fake():
    to = f"mail-test-{secrets.token_hex(4)}@brindlewood.example"
    subject, text, html = mail.signin_code_message("318604", 10)
    mail.mailer().send(to, subject, text, html)
    msgs = mailpit_messages_to(to)
    assert len(msgs) == 1 and msgs[0]["Subject"] == subject
    assert "318604" in mailpit_text(msgs[0]["ID"])
