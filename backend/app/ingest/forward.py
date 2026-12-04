"""Phase 0: an email forwarded to a company's int3 address becomes an item (docs/M5_M365_INGEST_DESIGN.md §7).

handle(raw) accepts a forward only when ALL of these hold, else it is DROPPED (audited, nothing stored):
  1. it was sent to a known, active forwarding source: <mailbox>+<address_tag>@<domain>
  2. our receiving mail server vouches for it: an Authentication-Results header whose authserv-id is ours
     (INGEST_TRUSTED_AUTHSERV_ID) says dkim=pass AND spf=pass, and the DKIM signing domain (header.d)
     aligns with the From domain. Headers from any other authserv-id are ignored: a sender can write their
     own "dkim=pass", only our server's header counts. With no trusted id configured, nothing is accepted.
  3. the From address is an ACTIVE user of that source's tenant (placeholders and strangers are not)
Then the plain-text body (or the HTML body as text) goes to store.accept(): rules quarantine first.
Attachments are ignored (off in phase 0).
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import re

from .. import config
from ..db import control_conn, ingest_conn
from . import store

_TAG = re.compile(r"^[^+@\s]+\+([a-z0-9]{16,64})@([^@\s>]+)$", re.IGNORECASE)


def _recipients(msg) -> list[str]:
    out = []
    for h in ("Delivered-To", "X-Original-To", "To", "Cc"):
        for v in msg.get_all(h, []):
            out += [a for _, a in email.utils.getaddresses([str(v)]) if a]
    return out


def address_tag(msg) -> str | None:
    """The plus-tag of the first recipient on the int3 forwarding domain (INGEST_FORWARD_DOMAIN, if set)."""
    for addr in _recipients(msg):
        m = _TAG.match(addr.strip())
        if m and (not config.INGEST_FORWARD_DOMAIN or m.group(2).lower() == config.INGEST_FORWARD_DOMAIN.lower()):
            return m.group(1).lower()
    return None


def _results(header: str) -> tuple[str, dict[str, str], str | None]:
    """(authserv-id, {method: result}, dkim header.d) from one Authentication-Results header (RFC 8601)."""
    parts = [p.strip() for p in re.sub(r"\([^)]*\)", "", header).split(";")]
    authserv = parts[0].split()[0].lower() if parts and parts[0] else ""
    results, dkim_d = {}, None
    for p in parts[1:]:
        m = re.match(r"(?i)(dkim|spf|dmarc|arc)\s*=\s*([a-z]+)", p)
        if not m:
            continue
        method, result = m.group(1).lower(), m.group(2).lower()
        if method == "dkim" and result == "pass":
            d = re.search(r"(?i)header\.d\s*=\s*([^\s;]+)", p)
            dkim_d = dkim_d or (d.group(1).lower() if d else None)
        results.setdefault(method, result)
        if result == "pass":
            results[method] = "pass"
    return authserv, results, dkim_d


def _aligned(signing: str | None, from_domain: str) -> bool:
    return bool(signing) and (from_domain == signing or from_domain.endswith("." + signing))


def authenticated(msg, from_domain: str) -> str | None:
    """None when our trusted server says DKIM and SPF passed for an aligned domain; else the reason."""
    trusted = config.INGEST_TRUSTED_AUTHSERV_ID.lower()
    if not trusted:
        return "no_trusted_server"
    ours = [_results(str(h)) for h in msg.get_all("Authentication-Results", [])]
    ours = [r for r in ours if r[0] == trusted]
    if not ours:
        return "not_vouched"
    _, results, dkim_d = ours[0]  # the topmost: added last, by our own server
    if results.get("dkim") != "pass":
        return "dkim_fail"
    if results.get("spf") != "pass":
        return "spf_fail"
    if not _aligned(dkim_d, from_domain):
        return "dkim_not_aligned"
    return None


def body_of(msg) -> tuple[str, bool]:
    """(body, is_html): the text/plain part if any, else the HTML part. Attachments are never read."""
    plain = msg.get_body(preferencelist=("plain",))
    if plain is not None:
        return plain.get_content(), False
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        return html.get_content(), True
    return "", False


def _drop(tenant_id, source_id, reason) -> dict:
    with control_conn() as c:
        store.audit(c, tenant_id=tenant_id, source_id=source_id, action="dropped", detail=reason)
    return {"status": "dropped", "reason": reason}


def handle(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    tag = address_tag(msg)
    if tag is None:
        return _drop(None, None, "no_address")
    with control_conn() as c:
        src = c.execute("SELECT * FROM ingest_sources WHERE address_tag = %s AND kind = 'forward'", (tag,)).fetchone()
    if src is None:
        return _drop(None, None, "unknown_address")
    if src["state"] != "active":
        return _drop(src["tenant_id"], src["id"], f"source_{src['state']}")
    _, sender = email.utils.parseaddr(str(msg.get("From", "")))
    sender = sender.strip().lower()
    if "@" not in sender:
        return _drop(src["tenant_id"], src["id"], "no_sender")
    reason = authenticated(msg, sender.rsplit("@", 1)[1])
    if reason:
        return _drop(src["tenant_id"], src["id"], reason)
    with ingest_conn(src["tenant_id"]) as t:
        user = t.execute("SELECT id FROM users WHERE email = %s AND active", (sender,)).fetchone()
    if user is None:
        return _drop(src["tenant_id"], src["id"], "not_a_tenant_user")
    body, is_html = body_of(msg)
    external_id = str(msg.get("Message-ID", "")).strip() or store.item_hash(raw.decode("utf-8", "replace"))
    try:
        received = email.utils.parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        received = None
    return store.accept(src, external_id=external_id, body=body, subject=str(msg.get("Subject", "")),
                        is_html=is_html, received_at=received, forwarded_by=user["id"])
