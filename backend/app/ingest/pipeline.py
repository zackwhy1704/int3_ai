"""Items become PROPOSALS, never claims (docs/M5_M365_INGEST_DESIGN.md §1.2, §6).

process_item() takes one `pending` item (the quarantine rules already passed it at accept()):
  1. extraction (claims.extract_item, the same key reuse and verbatim-quote rule as document ingest) with
     the model's own sensitive flag; a flagged item is quarantined and its text removed, with no proposal
  2. for each extracted claim, in order:
       duplicate  the scope's active claim has the same key and the same fact (claims.is_change) -> dropped
       merged     a pending proposal has the same key and value -> this item is added as more evidence
       capped     the source already made its daily_cap proposals today -> not proposed
       proposed   a new pending proposal from the source's placeholder user; when the scope already holds a
                  different value for the key, the result names it (`would_replace`) and the owner's review
                  shows the same conflict (capture.list_proposals)
  3. the item's status records the best outcome; the audit records counts, categories and token usage

All writes use the tenant's INGEST role, which cannot write claims (app/tenants/admin.py). An item is only
ever handed to the model here, and only items in `pending` (never a quarantined one).
"""

from __future__ import annotations

import logging

from .. import claims as claims_mod
from ..db import control_conn, ingest_conn
from .store import audit

log = logging.getLogger("ingest")

_PRIORITY = ("proposed", "merged", "capped", "duplicate")


def _norm(s: str | None) -> str:
    return " ".join((s or "").lower().split())


def _active_claim(t, scope, subject, attribute, condition):
    return t.execute(
        "SELECT cl.id, cl.value FROM claims cl WHERE cl.scope_id = %s AND cl.subject = %s AND cl.attribute = %s"
        " AND cl.condition IS NOT DISTINCT FROM %s AND cl.superseded_by IS NULL",
        (scope, subject, attribute, condition)).fetchone()


def _pending_same(t, scope, c):
    for p in t.execute(
            "SELECT id, value FROM proposals WHERE scope_id = %s AND status = 'pending' AND subject = %s"
            " AND attribute = %s AND condition IS NOT DISTINCT FROM %s",
            (scope, c["subject"], c["attribute"], c["condition"])).fetchall():
        if _norm(p["value"]) == _norm(c["value"]):
            return p["id"]
    return None


def _proposed_today(t, proposer: str) -> int:
    return t.execute("SELECT count(*) AS n FROM proposals WHERE proposer_user_id = %s"
                     " AND created_at >= date_trunc('day', now())", (proposer,)).fetchone()["n"]


def label_for(t, src: dict, item: dict) -> str:
    if item.get("forwarded_by"):
        u = t.execute("SELECT name FROM users WHERE id = %s", (item["forwarded_by"],)).fetchone()
        if u:
            return f"{src['label']} by {u['name']}"
    return src["label"]


def process_item(src: dict, item_id: int) -> dict:
    tenant, scope = src["tenant_id"], src["scope_id"]
    usage: dict = {}
    with ingest_conn(tenant) as t:
        item = t.execute("SELECT * FROM ingest_items WHERE id = %s AND source_id = %s AND status = 'pending'",
                         (item_id, src["id"])).fetchone()
        if item is None:
            return {"status": "not_pending", "proposals": []}
        try:
            extracted, sensitive = claims_mod.extract_item(t, item["text"], scope, usage=usage)
        except Exception as e:  # model unavailable: leave the item pending for the next run
            log.warning("extraction failed for item %s: %s", item_id, type(e).__name__)
            with control_conn() as c:
                audit(c, tenant_id=tenant, source_id=src["id"], item_hash=item["external_hash"], action="error",
                      detail=type(e).__name__)
            return {"status": "error", "proposals": []}
        with control_conn() as c:
            audit(c, tenant_id=tenant, source_id=src["id"], item_hash=item["external_hash"], action="extracted",
                  count=len(extracted), input_tokens=usage.get("input_tokens"),
                  output_tokens=usage.get("output_tokens"))
        if sensitive:
            t.execute("UPDATE ingest_items SET status = 'quarantined', reason = %s, text = NULL, subject = NULL"
                      " WHERE id = %s", (f"model:{sensitive}", item_id))
            with control_conn() as c:
                audit(c, tenant_id=tenant, source_id=src["id"], item_hash=item["external_hash"],
                      action="sensitive", detail=sensitive)
            return {"status": "quarantined", "reason": f"model:{sensitive}", "proposals": []}
        if not extracted:
            t.execute("UPDATE ingest_items SET status = 'no_claims' WHERE id = %s", (item_id,))
            with control_conn() as c:
                audit(c, tenant_id=tenant, source_id=src["id"], item_hash=item["external_hash"], action="no_claims")
            return {"status": "no_claims", "proposals": []}

        label = label_for(t, src, item)
        outcomes, proposals = [], []
        for c in extracted:
            active = _active_claim(t, scope, c["subject"], c["attribute"], c["condition"])
            if active is not None and not claims_mod.is_change(active["value"], c["value"]):
                outcomes.append("duplicate")
                continue
            pid = _pending_same(t, scope, c)
            if pid is not None:
                t.execute("INSERT INTO proposal_sources (proposal_id, item_id, label) VALUES (%s, %s, %s)"
                          " ON CONFLICT DO NOTHING", (pid, item_id, label))
                outcomes.append("merged")
                proposals.append({"proposal_id": str(pid), "merged": True})
                continue
            if _proposed_today(t, src["proposer_user_id"]) >= src["daily_cap"]:
                outcomes.append("capped")
                continue
            pid = t.execute(
                "INSERT INTO proposals (scope_id, subject, attribute, condition, value, quote, proposer_user_id,"
                " session_label) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (scope, c["subject"], c["attribute"], c["condition"], c["value"], c["quote"][:500],
                 src["proposer_user_id"], label)).fetchone()["id"]
            t.execute("INSERT INTO proposal_sources (proposal_id, item_id, label) VALUES (%s, %s, %s)",
                      (pid, item_id, label))
            outcomes.append("proposed")
            proposals.append({"proposal_id": str(pid), "would_replace": active["value"] if active else None})
        status = next((o for o in _PRIORITY if o in outcomes), "duplicate")
        t.execute("UPDATE ingest_items SET status = %s WHERE id = %s", (status, item_id))
    with control_conn() as cc:
        for o in _PRIORITY:
            if outcomes.count(o):
                audit(cc, tenant_id=tenant, source_id=src["id"], item_hash=item["external_hash"], action=o,
                      count=outcomes.count(o))
    return {"status": status, "proposals": proposals, "outcomes": outcomes}


def process_pending(src: dict, limit: int = 50) -> list[dict]:
    """Every pending item of one active source, oldest first."""
    if src["state"] != "active":
        return []
    with ingest_conn(src["tenant_id"]) as t:
        ids = [r["id"] for r in t.execute(
            "SELECT id FROM ingest_items WHERE source_id = %s AND status = 'pending' ORDER BY id LIMIT %s",
            (src["id"], limit)).fetchall()]
    return [process_item(src, i) for i in ids]
