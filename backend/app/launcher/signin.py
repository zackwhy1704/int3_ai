"""M6 launcher sign-in by email one-time code (docs/M6_SIGNIN_DESIGN.md §1-§2).

    start(email)  ->  ALWAYS the same answer (an opaque challenge id), whatever the email
    deliver(...)  ->  after the response (a background task): only for an active user of a tenant that
                      allows email codes, within the limits and not locked: send the code
    verify(challenge, code)  ->  a device session (tokens.open_device_session(..., "email_code")) or the
                      one generic failure, the same for every reason

Never revealing whether an email exists:
  * `start` does the same work for every email: a per-IP check, one challenge row with a fresh code's MAC,
    one audit row. Looking the email up, the per-email limits, the lockout and the send all happen in
    `deliver`, after the response has gone.
  * A challenge whose code was never sent has no tenant/user, so `verify` fails on it exactly as on a wrong
    code: same status, same body, same attempt countdown, same death after SIGNIN_MAX_ATTEMPTS.

Nothing stored or logged in plaintext: the email, the client IP and the code are keyed HMACs (a key derived
from TENANT_DB_KEY, like the tenant roles' passwords), so a database dump alone recovers none of them; the
code's MAC also covers the challenge id, so a code is bound to the challenge (the launcher) that asked.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
import uuid
from datetime import timedelta

from .. import config, mail
from ..db import control_conn, tenant_conn
from . import tokens

log = logging.getLogger("launcher.signin")

METHOD = "email_code"
_LIVE = "consumed_at IS NULL AND dead_at IS NULL AND expires_at > now()"


class RateLimited(Exception):
    """Too many sign-in calls from this client network (429)."""


class TooManyDevices(Exception):
    """The code was right, but the user already has SIGNIN_MAX_DEVICES signed-in devices (409)."""


def _key() -> bytes:
    if not config.TENANT_DB_KEY:
        raise RuntimeError("TENANT_DB_KEY is not set")
    return hmac.new(config.TENANT_DB_KEY.encode(), b"signin-code", hashlib.sha256).digest()


def _mac(label: str, value: str) -> str:
    return hmac.new(_key(), f"{label}:{value}".encode(), hashlib.sha256).hexdigest()


def normalise(email: str) -> str:
    return email.strip().lower()


def email_key(email: str) -> str:
    return _mac("email", normalise(email))


def ip_key(ip: str | None) -> str:
    # No trusted client address (no edge in front, or D12's header absent): one shared bucket.
    return _mac("ip", ip or "unknown")


def code_mac(challenge_id: str, code: str) -> str:
    return _mac("code", f"{challenge_id}:{code}")


def audit(c, event: str, *, tenant_id=None, user_id=None, email_key=None, ip_key=None, device_id=None,
          detail=None, method: str = METHOD) -> None:
    c.execute(
        "INSERT INTO signin_audit (method, event, tenant_id, user_id, email_key, ip_key, device_id, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (method, event, tenant_id, user_id, email_key, ip_key, device_id, detail))


def _count(c, sql: str, args: tuple) -> int:
    return c.execute(f"SELECT count(*) AS n FROM {sql}", args).fetchone()["n"]


# ── start ───────────────────────────────────────────────────────────────────


def start(control, email: str, ip: str | None) -> tuple[str, str]:
    """(challenge id, code). Same work and the same answer for every email; the caller schedules
    deliver(challenge_id, email, code) to run after the response. RateLimited past the per-IP limit."""
    ek, ik = email_key(email), ip_key(ip)
    if _count(control, "signin_challenges WHERE ip_key = %s AND created_at > now() - interval '1 hour'",
              (ik,)) >= config.SIGNIN_IP_START_PER_HOUR:
        audit(control, "rate_limited", email_key=ek, ip_key=ik, detail="ip_start")
        raise RateLimited()
    challenge_id = str(uuid.uuid4())
    code = f"{secrets.randbelow(10**6):06d}"
    control.execute(
        "INSERT INTO signin_challenges (id, email_key, ip_key, code_mac, expires_at)"
        " VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s))",
        (challenge_id, ek, ik, code_mac(challenge_id, code), config.SIGNIN_CODE_MINUTES))
    audit(control, "start", email_key=ek, ip_key=ik)
    return challenge_id, code


def _user_active(tenant_id: str, user_id: str) -> bool:
    with tenant_conn(tenant_id) as t:
        return t.execute("SELECT 1 FROM users WHERE id = %s AND active", (user_id,)).fetchone() is not None


def _target(control, email: str):
    """(tenant_id, user_id) of an active user of a non-cancelled tenant that allows email codes, else None."""
    row = control.execute(
        "SELECT i.tenant_id, i.user_id FROM identities i JOIN tenants tn ON tn.id = i.tenant_id"
        " WHERE i.email = %s AND tn.cancelled_at IS NULL AND %s = ANY(tn.signin_methods)",
        (normalise(email), METHOD)).fetchone()
    if row is None or not _user_active(row["tenant_id"], row["user_id"]):
        return None
    return row


def _still_allowed(control, tenant_id: str, user_id: str) -> bool:
    """At verify time: the identity still exists, the tenant is live and allows email codes, the user is active."""
    row = control.execute(
        "SELECT 1 FROM identities i JOIN tenants tn ON tn.id = i.tenant_id"
        " WHERE i.tenant_id = %s AND i.user_id = %s AND tn.cancelled_at IS NULL AND %s = ANY(tn.signin_methods)",
        (tenant_id, user_id, METHOD)).fetchone()
    return row is not None and _user_active(tenant_id, user_id)


def locked(control, ek: str) -> bool:
    """A lockout (SIGNIN_LOCK_HOURS) started and not lifted by signin-unlock since."""
    return control.execute(
        "SELECT 1 FROM signin_audit l WHERE l.email_key = %s AND l.event = 'locked'"
        " AND l.at > now() - make_interval(hours => %s)"
        " AND NOT EXISTS (SELECT 1 FROM signin_audit u WHERE u.email_key = l.email_key"
        "                 AND u.event = 'unlocked' AND u.at >= l.at)",
        (ek, config.SIGNIN_LOCK_HOURS)).fetchone() is not None


def _send_limit(control, ek: str) -> str | None:
    """Which send limit (if any) stops a code to this email now. Counts codes really issued (challenges with
    a user), so unknown emails never use anyone's budget."""
    issued = "signin_challenges WHERE email_key = %s AND user_id IS NOT NULL AND created_at > now() - %s::interval"
    if _count(control, issued, (ek, f"{config.SIGNIN_EMAIL_GAP_SECONDS} seconds")) >= 1:
        return "email_gap"
    if _count(control, issued, (ek, "1 hour")) >= config.SIGNIN_EMAIL_PER_HOUR:
        return "email_hour"
    if _count(control, issued, (ek, "1 day")) >= config.SIGNIN_EMAIL_PER_DAY:
        return "email_day"
    if _count(control, "signin_challenges WHERE user_id IS NOT NULL AND created_at > now() - interval '1 hour'",
              ()) >= config.SIGNIN_GLOBAL_SEND_PER_HOUR:
        log.error("sign-in mail circuit breaker open: %s codes in the last hour; sending paused",
                  config.SIGNIN_GLOBAL_SEND_PER_HOUR)
        return "breaker"
    return None


def deliver(challenge_id: str, email: str, code: str, sleep=time.sleep) -> None:
    """The background half of start: send the code if, and only if, the email is a live user's, the tenant
    allows email codes, no limit is hit and the email is not locked. Issuing the code (setting the user on
    the challenge) also retires that email's older live codes: one live code per email. Never raises."""
    try:
        with control_conn() as c:
            target = _target(c, email)
            if target is None:
                return
            ek = email_key(email)
            with c.transaction():
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (ek,))
                if locked(c, ek):
                    return  # silent; the lockout itself was audited and alerted
                why = _send_limit(c, ek)
                if why is not None:
                    audit(c, "rate_limited", tenant_id=target["tenant_id"], user_id=target["user_id"],
                          email_key=ek, detail=why)
                    return
                issued = c.execute(
                    f"UPDATE signin_challenges SET tenant_id = %s, user_id = %s WHERE id = %s AND {_LIVE}"
                    " RETURNING id", (target["tenant_id"], target["user_id"], challenge_id)).fetchone()
                if issued is None:
                    return
                c.execute(f"UPDATE signin_challenges SET dead_at = now() WHERE email_key = %s AND id <> %s"
                          f" AND {_LIVE}", (ek, challenge_id))
            subject, text, html = mail.signin_code_message(code, config.SIGNIN_CODE_MINUTES)
            for pause in (*config.SIGNIN_SEND_RETRY_SECONDS, None):
                try:
                    mail.mailer().send(normalise(email), subject, text, html)
                    audit(c, "sent", tenant_id=target["tenant_id"], user_id=target["user_id"], email_key=ek)
                    return
                except mail.MailError as e:
                    reason = str(e)
                    if pause is None:
                        break
                    sleep(pause)
            audit(c, "send_failed", tenant_id=target["tenant_id"], user_id=target["user_id"], email_key=ek,
                  detail=reason[:120])
            log.warning("sign-in code not sent: tenant=%s (%s)", target["tenant_id"], reason[:120])
    except Exception:  # a background task must not die loudly with the email in a traceback
        log.exception("sign-in delivery failed")


# ── verify ──────────────────────────────────────────────────────────────────


def _maybe_lock(control, ek: str) -> None:
    since = control.execute(
        "SELECT greatest(now() - make_interval(hours => %s),"
        " (SELECT max(at) FROM signin_audit WHERE email_key = %s AND event IN ('locked', 'unlocked'))) AS t",
        (config.SIGNIN_LOCK_HOURS, ek)).fetchone()["t"]
    dead = _count(control, "signin_audit WHERE email_key = %s AND event = 'dead' AND at > %s", (ek, since))
    if dead >= config.SIGNIN_LOCK_AFTER_DEAD and not locked(control, ek):
        audit(control, "locked", email_key=ek, detail=f"dead={dead}")
        log.error("sign-in lockout: %s dead codes for one email within %sh; new sign-ins locked",
                  dead, config.SIGNIN_LOCK_HOURS)


def verify(control, challenge_id: str, code: str, ip: str | None, label: str, platform: str) -> dict:
    """{"session": {...}} on success, else {"attempts_left": n} (the caller answers the generic 401).
    RateLimited past the per-IP limit; TooManyDevices when the code is right but the user is at the cap."""
    ik = ip_key(ip)
    if _count(control, "signin_audit WHERE ip_key = %s AND event IN ('verified', 'wrong_code')"
                       " AND at > now() - interval '1 hour'", (ik,)) >= config.SIGNIN_IP_VERIFY_PER_HOUR:
        audit(control, "rate_limited", ip_key=ik, detail="ip_verify")
        raise RateLimited()
    try:
        challenge_id = str(uuid.UUID(challenge_id))
    except ValueError:
        return {"attempts_left": 0}
    row = control.execute(
        f"UPDATE signin_challenges SET attempts = attempts + 1 WHERE id = %s AND {_LIVE} AND attempts < %s"
        " RETURNING email_key, tenant_id, user_id, code_mac, attempts",
        (challenge_id, config.SIGNIN_MAX_ATTEMPTS)).fetchone()
    if row is None:
        return {"attempts_left": 0}  # unknown, expired, used, dead or out of attempts
    ek, tenant_id, user_id = row["email_key"], row["tenant_id"], row["user_id"]
    right = hmac.compare_digest(row["code_mac"], code_mac(challenge_id, code.strip()))
    if (right and tenant_id is not None and not locked(control, ek)
            and _still_allowed(control, tenant_id, user_id)):
        live = _count(control, "launcher_devices WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL",
                      (tenant_id, user_id))
        if live >= config.SIGNIN_MAX_DEVICES:
            audit(control, "too_many_devices", tenant_id=tenant_id, user_id=user_id, email_key=ek, ip_key=ik)
            raise TooManyDevices()
        won = control.execute(f"UPDATE signin_challenges SET consumed_at = now() WHERE id = %s AND {_LIVE}"
                              " RETURNING id", (challenge_id,)).fetchone()
        if won is not None:
            session = tokens.open_device_session(control, tenant_id, user_id, label, platform, METHOD)
            audit(control, "verified", tenant_id=tenant_id, user_id=user_id, email_key=ek, ip_key=ik,
                  device_id=session["device_id"])
            return {"session": session}
    audit(control, "wrong_code", tenant_id=tenant_id, user_id=user_id, email_key=ek, ip_key=ik)
    left = config.SIGNIN_MAX_ATTEMPTS - row["attempts"]
    if left <= 0:
        control.execute("UPDATE signin_challenges SET dead_at = now() WHERE id = %s AND dead_at IS NULL",
                        (challenge_id,))
        audit(control, "dead", tenant_id=tenant_id, user_id=user_id, email_key=ek, ip_key=ik)
        _maybe_lock(control, ek)
    return {"attempts_left": max(left, 0)}


def unlock(control, email: str, by: str) -> bool:
    """Operator: lift a lockout. True if one was active. Audited (and the dead count restarts)."""
    ek = email_key(email)
    was = locked(control, ek)
    audit(control, "unlocked", email_key=ek, detail=by[:64])
    return was


def expires_in() -> int:
    return int(timedelta(minutes=config.SIGNIN_CODE_MINUTES).total_seconds())
