"""Ingested items (docs/M5_M365_INGEST_DESIGN.md §1.3, §3.3, §3.5, §3.7).

accept()   one item from a source: the quarantine rules run FIRST, on our server. A hit stores the item as
           `quarantined` with its category and NO text or subject, and no model ever sees it. Otherwise the
           normalised text is stored `pending`, kept at most INGEST_TEXT_DAYS.
expire()   operator / daily timer: null text past its expiry, delete item metadata of non-proposal outcomes
           after INGEST_META_DAYS, delete audit rows after INGEST_AUDIT_DAYS.
purge_tenant()  on cancel: revoke the tenant's sources, withdraw pending proposals that came from items,
           delete every item (and so every quarantine record).

Writes go through the tenant's INGEST role (db.ingest_conn), which cannot write claims. The audit
(control DB) holds counts and categories only, never content. The external message id is stored hashed.
"""

from __future__ import annotations

import datetime as dt
import hashlib

from .. import config
from ..db import control_conn, ingest_conn
from . import rules
from .normalise import normalise

UTC = dt.timezone.utc


def item_hash(external_id: str) -> str:
    return hashlib.sha256(external_id.encode()).hexdigest()


def audit(control, *, tenant_id, source_id, action, item_hash=None, detail=None, count=1,
          input_tokens=None, output_tokens=None) -> None:
    control.execute(
        "INSERT INTO ingest_audit (tenant_id, source_id, item_hash, action, detail, count, input_tokens,"
        " output_tokens) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, source_id, item_hash, action, detail, count, input_tokens, output_tokens))


def source(control, source_id: str) -> dict | None:
    return control.execute("SELECT * FROM ingest_sources WHERE id = %s", (source_id,)).fetchone()


def accept(src: dict, *, external_id: str, body: str, subject: str = "", is_html: bool = False,
           received_at: dt.datetime | None = None, forwarded_by: str | None = None) -> dict:
    """Store one item from `src` (an ingest_sources row). Returns {"status", "item_id"|None, "reason"}.
    Idempotent per (source, external id): a repeat is reported as `seen` and changes nothing."""
    if src["state"] != "active":
        return {"status": "source_" + src["state"], "item_id": None, "reason": None}
    h = item_hash(external_id)
    text = normalise(body, is_html=is_html)
    subject = (subject or "").strip()[:300]
    category = rules.check(subject + "\n" + text)  # layer 1, before anything is stored or sent
    received_at = received_at or dt.datetime.now(UTC)
    expires = dt.datetime.now(UTC) + dt.timedelta(days=config.INGEST_TEXT_DAYS)
    with ingest_conn(src["tenant_id"]) as t:
        row = t.execute(
            "INSERT INTO ingest_items (source_id, external_hash, received_at, forwarded_by, subject, text,"
            " status, reason, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (source_id, external_hash) DO NOTHING RETURNING id",
            (src["id"], h, received_at, forwarded_by,
             None if category else subject, None if category else text,
             "quarantined" if category else "pending", category, expires)).fetchone()
    if row is None:
        return {"status": "seen", "item_id": None, "reason": None}
    with control_conn() as c:
        audit(c, tenant_id=src["tenant_id"], source_id=src["id"], item_hash=h,
              action="quarantined" if category else "accepted", detail=category)
    return {"status": "quarantined" if category else "pending", "item_id": row["id"], "reason": category}


def expire(tenant_ids: list[str]) -> dict[str, int]:
    """Retention (M5-D7), run daily by int3-ingest-expire.timer AS THE BRAIN'S OWN ROLES (no operator secret):
    each tenant's ingest role nulls text past its expiry and deletes items that never became a proposal after
    INGEST_META_DAYS; the control role deletes audit rows after INGEST_AUDIT_DAYS through
    expire_ingest_audit() (it holds no DELETE on the audit)."""
    out = {"text_expired": 0, "meta_deleted": 0, "audit_deleted": 0}
    for tid in tenant_ids:
        with ingest_conn(tid) as t:
            out["text_expired"] += t.execute(
                "UPDATE ingest_items SET text = NULL, subject = NULL"
                " WHERE text IS NOT NULL AND expires_at < now()").rowcount
            out["meta_deleted"] += t.execute(
                "DELETE FROM ingest_items i WHERE i.created_at < now() - make_interval(days => %s)"
                " AND NOT EXISTS (SELECT 1 FROM proposal_sources ps WHERE ps.item_id = i.id)",
                (config.INGEST_META_DAYS,)).rowcount
    with control_conn() as c:
        out["audit_deleted"] = c.execute("SELECT expire_ingest_audit(%s) AS n",
                                         (config.INGEST_AUDIT_DAYS,)).fetchone()["n"]
        if out["text_expired"]:
            audit(c, tenant_id=None, source_id=None, action="expired", count=out["text_expired"])
    return out


def purge_tenant(admin_tenant_conn, control, tenant_id: str) -> dict[str, int]:
    """Cancellation (§3.7), immediate: sources revoked, pending proposals from items withdrawn, every item
    deleted (text, quarantine records and all). Approved claims are untouched (company knowledge)."""
    revoked = control.execute(
        "UPDATE ingest_sources SET state = 'revoked' WHERE tenant_id = %s AND state <> 'revoked'",
        (tenant_id,)).rowcount
    with admin_tenant_conn(tenant_id, vector=False) as t:
        withdrawn = t.execute(
            "UPDATE proposals SET status = 'withdrawn', decided_by = 'operator:cancel', decided_at = now()"
            " WHERE status = 'pending' AND id IN (SELECT proposal_id FROM proposal_sources)").rowcount
        items = t.execute("DELETE FROM ingest_items").rowcount
    audit(control, tenant_id=tenant_id, source_id=None, action="purged", count=items,
          detail=f"sources_revoked={revoked} proposals_withdrawn={withdrawn}")
    return {"sources_revoked": revoked, "proposals_withdrawn": withdrawn, "items_deleted": items}
