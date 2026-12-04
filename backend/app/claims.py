"""Truth layer: extract dated claims from chunks, and supersede on real change.

Two separate model calls, never merged:
- extract(): pulls (subject, attribute, condition, value, quote) out of a passage.
- judge():   a narrow binary call on two value strings: same fact or changed?

A claim's key is (scope, subject, attribute, condition). Only a claim with the
same key can supersede another, so a conditional exception ("45 days for annual
contracts") and the default rule ("30 days") always coexist.
"""

import logging

import psycopg

from . import llm

log = logging.getLogger("claims")

EXTRACT_SYSTEM = (
    "You extract factual claims from a company document passage. Extract only "
    "claims that state a specific rule or value: a duration, amount, limit, date, "
    "rate, deadline or named owner. For each claim give:\n"
    "- subject: what the claim is about, short and lowercase (e.g. 'enterprise customers')\n"
    "- attribute: the property, short and lowercase (e.g. 'refund window')\n"
    "- condition: lowercase qualifier that limits who or what the claim applies to, "
    "or an empty string if it applies to everyone. A condition can qualify the thing "
    "(e.g. 'annual contract'), the PEOPLE it applies to (e.g. 'board members', "
    "'warehouse staff', 'new starters'), or the time (e.g. 'fridays'). Phrases like "
    "'for board members', 'only for managers' or 'on Fridays' are conditions.\n"
    "- value: the value, as stated\n"
    "- quote: the exact sentence from the passage that states it, copied verbatim\n"
    "If an existing key below describes the same subject, attribute and condition, "
    "reuse its exact wording. Never drop or change a qualifier to match an existing "
    "key: a claim that applies only to some people or cases is a different key from "
    "one that applies to everyone. Return an empty list if the passage states no such value."
)

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "attribute": {"type": "string"},
                    "condition": {"type": "string"},
                    "value": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["subject", "attribute", "condition", "value", "quote"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}

JUDGE_SYSTEM = (
    "You compare two values recorded for the same attribute of the same thing. "
    "Answer changed=false if they state the same fact, even if worded differently "
    "(e.g. '14 days' and 'fourteen days' and 'two weeks'). Answer changed=true only "
    "if the fact itself is different."
)

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"changed": {"type": "boolean"}},
    "required": ["changed"],
    "additionalProperties": False,
}


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


# M5 ingestion: the same extraction, for a forwarded email, plus the model's own sensitive-content flag
# (layer 2 of docs/M5_M365_INGEST_DESIGN.md §3.3; the rules in app/ingest/rules.py ran first).
EXTRACT_ITEM_SYSTEM = EXTRACT_SYSTEM + (
    "\n\nThe passage is an email someone forwarded to the company knowledge base. Extract only lasting "
    "company rules or values (opening hours, prices, limits, deadlines, owners), not one-off arrangements, "
    "questions or chit-chat. Also judge the whole email: set sensitive.flag to true if it contains personal "
    "information about an individual's pay, health, HR or disciplinary matters, identity numbers, bank or "
    "card details, or credentials, and give the category (pay, hr_medical, national_id, payment, credential, "
    "personal); otherwise false with category 'none'. When sensitive.flag is true, return no claims."
)
EXTRACT_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": EXTRACT_SCHEMA["properties"]["claims"],
        "sensitive": {
            "type": "object",
            "properties": {"flag": {"type": "boolean"}, "category": {"type": "string"}},
            "required": ["flag", "category"],
            "additionalProperties": False,
        },
    },
    "required": ["claims", "sensitive"],
    "additionalProperties": False,
}


def _keys_prompt(conn: psycopg.Connection, scope_id: str, text: str) -> str:
    keys = conn.execute(
        "SELECT DISTINCT subject, attribute, coalesce(condition, '') AS condition"
        " FROM claims WHERE scope_id = %s ORDER BY 1, 2, 3",
        (scope_id,),
    ).fetchall()
    key_lines = "\n".join(
        f"- {k['subject']} | {k['attribute']} | {k['condition']}" for k in keys
    )
    return f"Existing keys (subject | attribute | condition):\n{key_lines or '(none)'}\n\nPassage:\n{text}"


def extract_item(conn: psycopg.Connection, text: str, scope_id: str,
                 usage: dict | None = None) -> tuple[list[dict], str | None]:
    """(claims, sensitive category or None) for an ingested email. Same key reuse and the same verbatim
    quote rule as extract(); a flagged email yields no claims."""
    out = llm.structured(EXTRACT_ITEM_SYSTEM, _keys_prompt(conn, scope_id, text), EXTRACT_ITEM_SCHEMA,
                         max_tokens=2048, usage=usage)
    s = out.get("sensitive") or {}
    if s.get("flag"):
        return [], (str(s.get("category") or "personal").strip().lower()[:40] or "personal")
    return _verbatim(out["claims"], text), None


def extract(conn: psycopg.Connection, text: str, scope_id: str) -> list[dict]:
    out = llm.structured(
        EXTRACT_SYSTEM,
        _keys_prompt(conn, scope_id, text),
        EXTRACT_SCHEMA,
        max_tokens=2048,
    )
    return _verbatim(out["claims"], text)


def _verbatim(raw: list[dict], text: str) -> list[dict]:
    claims = []
    for c in raw:
        if c["quote"] not in text:
            # length only: an ingested email's quote can hold personal data, and logs are not the place
            log.warning("dropped claim, quote not verbatim in passage (%d chars)", len(c["quote"]))
            continue
        claims.append(
            {
                "subject": _norm(c["subject"]),
                "attribute": _norm(c["attribute"]),
                "condition": _norm(c["condition"]) or None,
                "value": c["value"].strip(),
                "quote": c["quote"],
            }
        )
    return claims


def judge(old_value: str, new_value: str) -> bool:
    """True if the two value strings state different facts. Model call only."""
    out = llm.structured(
        JUDGE_SYSTEM, f"Value A: {old_value}\nValue B: {new_value}", JUDGE_SCHEMA
    )
    return out["changed"]


def is_change(old_value: str, new_value: str) -> bool:
    if _norm(old_value) == _norm(new_value):
        return False
    return judge(old_value, new_value)


def record(
    conn: psycopg.Connection, claim: dict, chunk_id: int, scope_id: str, valid_from
) -> str:
    """Append one claim. Returns 'new', 'unchanged', 'superseded' or 'historic'."""
    current = conn.execute(
        "SELECT id, value, valid_from FROM claims"
        " WHERE scope_id = %s AND subject = %s AND attribute = %s"
        " AND condition IS NOT DISTINCT FROM %s AND superseded_by IS NULL",
        (scope_id, claim["subject"], claim["attribute"], claim["condition"]),
    ).fetchone()
    if current is not None and not is_change(current["value"], claim["value"]):
        return "unchanged"

    new_is_older = current is not None and valid_from < current["valid_from"]
    with conn.transaction():
        new_id = conn.execute(
            "INSERT INTO claims (subject, attribute, condition, value, quote, valid_from,"
            " superseded_by, source_chunk_id, scope_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                claim["subject"],
                claim["attribute"],
                claim["condition"],
                claim["value"],
                claim["quote"],
                valid_from,
                current["id"] if new_is_older else None,
                chunk_id,
                scope_id,
            ),
        ).fetchone()["id"]
        if current is None:
            return "new"
        if new_is_older:
            # Arrived out of order: it is history, already superseded by the current claim.
            return "historic"
        conn.execute(
            "UPDATE claims SET superseded_by = %s WHERE id = %s",
            (new_id, current["id"]),
        )
    return "superseded"


def extract_all(conn: psycopg.Connection) -> None:
    """Extract claims from every chunk, oldest document first.

    Claim-selection rule: among sources dated the same day, the highest-authority
    source is ingested first, so it becomes the claim of record and lower-authority
    restatements of the same value are recorded as 'unchanged'."""
    chunks = conn.execute(
        "SELECT c.id, c.text, c.scope_id, d.effective_date FROM chunks c"
        " JOIN documents d ON d.id = c.document_id"
        " ORDER BY d.effective_date,"
        "  CASE d.authority WHEN 'document' THEN 0 WHEN 'chat' THEN 1 ELSE 2 END,"
        "  d.id, c.ord"
    ).fetchall()
    for ch in chunks:
        for claim in extract(conn, ch["text"], ch["scope_id"]):
            outcome = record(
                conn, claim, ch["id"], ch["scope_id"], ch["effective_date"]
            )
            log.info(
                "claim %s | %s | %s = %s -> %s",
                claim["subject"],
                claim["attribute"],
                claim["condition"],
                claim["value"],
                outcome,
            )
