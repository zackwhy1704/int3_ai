"""Outgoing transactional mail (M6: launcher sign-in codes) behind one small interface.

The brain only speaks SMTP, so the provider (Amazon SES ap-southeast-1 or Postmark, M6-D1, chosen by the
partner company) is a configuration change, not a code change:

    MAIL_SMTP_HOST, MAIL_SMTP_PORT, MAIL_SMTP_USER, MAIL_SMTP_PASSWORD (from the secret store, like the
    other secrets), MAIL_SMTP_TLS (starttls | none), MAIL_FROM

Until the provider exists the local fake is Mailpit (docker compose --profile dev), which speaks the same
SMTP and lets tests read what was "sent" over its HTTP API; nothing leaves the PC.

Nothing here logs a recipient, a subject or a body: callers audit counts and categories only.
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

from . import config


class MailError(Exception):
    """The message was not accepted (not configured, refused, unreachable). Carries no recipient."""


class Mailer(Protocol):
    def send(self, to: str, subject: str, text: str, html: str) -> None: ...


class SmtpMailer:
    def __init__(self, host: str, port: int, user: str, password: str, sender: str, tls: str,
                 timeout: float = 10.0):
        if tls not in ("starttls", "none"):
            raise MailError(f"MAIL_SMTP_TLS must be starttls or none, not {tls!r}")
        if tls == "none" and config.ENV == "production":
            raise MailError("MAIL_SMTP_TLS=none is for the local fake only; production needs starttls")
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender, self.tls, self.timeout = sender, tls, timeout

    def send(self, to: str, subject: str, text: str, html: str) -> None:
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(text)
        msg.add_alternative(html, subtype="html")
        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as s:
                if self.tls == "starttls":
                    s.starttls(context=ssl.create_default_context())
                if self.user:
                    s.login(self.user, self.password)
                s.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            # the exception text can quote the recipient (e.g. SMTPRecipientsRefused): keep only its type
            raise MailError(f"smtp send failed: {type(e).__name__}") from None


class UnconfiguredMailer:
    def send(self, to: str, subject: str, text: str, html: str) -> None:
        raise MailError("mail is not configured (MAIL_SMTP_HOST is empty)")


def mailer() -> Mailer:
    """The configured sender. Read on each call so a test (or an operator) can change the settings."""
    if not config.MAIL_SMTP_HOST or not config.MAIL_FROM:
        return UnconfiguredMailer()
    return SmtpMailer(config.MAIL_SMTP_HOST, config.MAIL_SMTP_PORT, config.MAIL_SMTP_USER,
                      config.MAIL_SMTP_PASSWORD, config.MAIL_FROM, config.MAIL_SMTP_TLS)


def signin_code_message(code: str, minutes: int) -> tuple[str, str, str]:
    """(subject, text, html) of the sign-in code email (M6 design §3): the code, its life, the never-share
    warning. No link, no image, no tenant or company data."""
    subject = "Your int3 sign-in code"
    text = (
        f"Your int3 sign-in code is {code}\n\n"
        f"It expires in {minutes} minutes.\n\n"
        "int3 staff will never ask for this code. Don't share it with anyone.\n"
        "If you didn't ask for it, ignore this email.\n"
    )
    html = (
        '<!doctype html><html><body style="font-family:sans-serif">'
        f"<p>Your int3 sign-in code is</p><p style=\"font-size:28px;letter-spacing:4px\"><b>{code}</b></p>"
        f"<p>It expires in {minutes} minutes.</p>"
        "<p>int3 staff will never ask for this code. Don't share it with anyone.<br>"
        "If you didn't ask for it, ignore this email.</p>"
        "</body></html>"
    )
    return subject, text, html
