"""The int3 app's Review page (docs/M5_M365_INGEST_DESIGN.md §5): a scope owner's queue of pending
proposals, from any proposer (ingestion sources and colleagues in Hermes alike), with the source and its
context, and approve / edit-then-approve / reject. No batch actions (M5-D9).

Every decision goes through app.capture (owner + membership check, self-approval rule, the
document-authority 409, approve_workflow_proposal), exactly as approval in Hermes chat does.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException

from .. import capture

CONTEXT_CHARS = 300


def _owned_scopes(p) -> list[dict]:
    return p.conn.execute(
        "SELECT id, name FROM scopes WHERE owner_user_id = %s AND id = ANY(%s) ORDER BY name",
        (p.user_id, p.scopes)).fetchall()


def count(p) -> dict:
    owned = [s["id"] for s in _owned_scopes(p)]
    n = p.conn.execute("SELECT count(*) AS n FROM proposals WHERE status = 'pending' AND scope_id = ANY(%s)",
                       (owned,)).fetchone()["n"] if owned else 0
    return {"owner": bool(owned), "pending": n}


def _context(text: str | None, quote: str) -> str | None:
    """Up to CONTEXT_CHARS of the item around the quote, or None once the item's text has expired."""
    if not text:
        return None
    at = text.find(quote)
    if at < 0:
        return text[:CONTEXT_CHARS]
    pad = max(0, (CONTEXT_CHARS - len(quote)) // 2)
    start, end = max(0, at - pad), min(len(text), at + len(quote) + pad)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def queue(p) -> dict:
    scopes = []
    for s in _owned_scopes(p):
        items = []
        for prop in capture.list_proposals(p, scope=s["id"]):
            proposer = p.conn.execute("SELECT name FROM users WHERE id = %s", (prop["proposer"],)).fetchone()
            sources = p.conn.execute(
                "SELECT ps.label, i.received_at, i.text FROM proposal_sources ps"
                " JOIN ingest_items i ON i.id = ps.item_id WHERE ps.proposal_id = %s ORDER BY i.received_at",
                (prop["proposal_id"],)).fetchall()
            items.append({
                **prop,
                "proposer_name": proposer["name"] if proposer else prop["proposer"],
                "sources": [{"label": r["label"], "received_at": r["received_at"].isoformat(),
                             "context": _context(r["text"], prop["quote"])} for r in sources],
            })
        scopes.append({"scope": s["id"], "name": s["name"], "proposals": items})
    return {"scopes": scopes}


def _pid(proposal_id: str) -> str:
    try:
        return str(uuid.UUID(proposal_id))
    except ValueError:
        raise HTTPException(404, "no such proposal") from None


def approve(p, proposal_id: str, supersede_anyway: bool = False) -> dict:
    return capture.approve(p, proposal_id=_pid(proposal_id), supersede_anyway=supersede_anyway)


def reject(p, proposal_id: str) -> dict:
    return capture.reject(p, proposal_id=_pid(proposal_id))


def edit_and_approve(p, proposal_id: str, value: str, condition: str | None,
                     supersede_anyway: bool = False) -> dict:
    """The owner corrects the value (and/or condition), then approves. Only if the VALUE actually changed
    (ignoring surrounding spaces) is the original value kept on the proposal (original_value) and the edit
    recorded (edited_by, edited_at); the approved claim carries both, and search marks it "value edited by
    <owner> from the source's wording" (its quote is the source's). Same value: an ordinary approval."""
    pid = _pid(proposal_id)
    value = (value or "").strip()
    if not value or len(value) > 500:
        raise HTTPException(422, "the value must be 1-500 characters")
    pr = capture._load_pending(p, pid)
    capture._deny_non_owner_or_self(p, pr)
    # None = keep the proposal's condition (the Review page edits the value only); "" clears it
    condition = pr["condition"] if condition is None else capture._norm_condition(condition)
    if value != (pr["value"] or "").strip():
        # only a changed VALUE marks the claim edited: its citation then says the value differs from the quote
        p.conn.execute(
            "UPDATE proposals SET original_value = coalesce(original_value, value), value = %s, condition = %s,"
            " edited_by = %s, edited_at = now() WHERE id = %s AND status = 'pending'",
            (value, condition, p.user_id, pid))
    elif condition != pr["condition"]:  # a condition-only correction: no value marker
        p.conn.execute("UPDATE proposals SET condition = %s WHERE id = %s AND status = 'pending'", (condition, pid))
    return capture.approve(p, proposal_id=pid, supersede_anyway=supersede_anyway)
