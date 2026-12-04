"""
/v1/ API — used by the desktop MCP server (RemoteBrainProvider).

Auth: ALL endpoints use Principal = Depends(v1_principal) from
app.auth.principal. v1_principal accepts a service bearer token (the machine
path — no cookie, no CSRF) when an Authorization: Bearer header is present, and
otherwise falls back to the Phase-A session cookie. CSRF is not enforced on
/v1/ because it is a machine surface, not a browser one; authentication and
tenant/user scoping are unchanged. Browser routes (/api/ask, /auth/logout)
keep csrf_protected.

Endpoints:
  POST /v1/brain_ask      — PRIMARY tool: full passage-level Q&A pipeline with
                            structured citations ([claim:N]), refusal gate, and
                            retrieval binding. Use this for answering questions.
  POST /v1/search         — SECONDARY tool: claim-level semantic search returning
                            CURRENT claims only, with cross-encoder refusal gate.
                            Use for browsing/exploring claims, not for answering.
  GET  /v1/claims/{id}    — single claim with supersede metadata
  GET  /v1/sources        — document sources accessible to the user
  POST /v1/validate       — retrieval-bound citation check (A4)

Deleted vs main:
  - /v1/validate-claims (not ported; replaced by /v1/validate, see RECONCILE.md §4a)
  - scopes.py imports (replaced by p.scopes / p.resolve(brain_id))
  - BRAIN_AUTH / BRAIN_DEV_USER / OIDC_AUDIENCE (removed entirely)
  - backend/app/oidc.py (main's copy; pilot's auth/oidc.py is authoritative)

Citation format (frozen after Gate 3): [claim:N]
"""

import hashlib
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import answer as answer_mod
from .. import capture
from .. import llm
from ..auth.principal import Principal, v1_principal
from ..db import control_conn
from ..embed import embed_query
from ..launcher.brain_auth import VALIDATE_NEXT, model_is_local, record_for
from ..rerank import rerank as _rerank

log = logging.getLogger("v1")

router = APIRouter(prefix="/v1")

# Cross-encoder logit below which the question is refused.
# Measured on seed questions: see answer.py and app/calibrate.py.
_REFUSE_THRESHOLD = answer_mod.REFUSE_THRESHOLD


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class SearchRequest(BaseModel):
    query: str
    brain_id: str | None = None  # if set, restrict to that one scope


class SearchResult(BaseModel):
    claimId: int
    content: str
    sourceTitle: str
    sourceId: str
    score: float
    asOf: str
    supersededBy: int | None = None
    previousValue: str | None = None  # value of the claim superseded BY this one
    # M5: the scope owner edited this claim's value before approving it, so the source's quote does not
    # say this value. The content carries the same marker (EDITED_MARKER) so the model always sees it.
    editedBy: str | None = None
    originalValue: str | None = None


# Appended to an edited claim's content in search results (docs/M5_M365_INGEST_DESIGN.md §5).
EDITED_MARKER = "[value edited by {name} from the source's wording]"


class SearchResponse(BaseModel):
    results: list[SearchResult]
    retrieval_id: str  # UUID for use with POST /v1/validate
    # Local mode, model on the user's PC (M3): the next thing the model must do with these results.
    next_step: str | None = None


class Claim(BaseModel):
    id: int
    subject: str
    attribute: str
    value: str
    condition: str | None
    asOf: str
    supersededBy: int | None
    sourceId: str
    scope: str


class Source(BaseModel):
    id: str
    title: str
    kind: str
    scope: str
    updatedAt: str


class BrainAskRequest(BaseModel):
    question: str
    brain_id: str | None = None


class BrainAskResponse(BaseModel):
    refused: bool
    message: str | None = None
    suggested_owner: str | None = None
    answer: str | None = None
    citations: list[dict] | None = None
    answered_from: list[str] | None = None
    facts: list[dict] | None = None
    cached: bool = False
    retrieval_id: str | None = None  # UUID for use with POST /v1/validate


class ValidateRequest(BaseModel):
    retrieval_id: str
    claim_ids: list[int]


class ValidateResponse(BaseModel):
    valid: list[int]
    invalid: list[int]


def _uuid_or_none(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Internal: record a retrieval in the control DB
# ---------------------------------------------------------------------------


def _record_retrieval(
    session_id: str, tenant_id: str, claim_ids: list[int], chunk_ids: list[int]
) -> str:
    """Insert a retrievals row in the CONTROL DB and return the UUID.

    The retrieval is keyed to session_id + tenant_id so only the principal
    that performed the retrieval can validate against it (tested by
    test_v1_validate_foreign_retrieval, test_v1_validate_foreign_principal).
    """
    rid = str(uuid.uuid4())
    with control_conn() as conn:
        conn.execute(
            """
            INSERT INTO retrievals (id, session_id, tenant_id, claim_ids, chunk_ids)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (rid, session_id, tenant_id, claim_ids, chunk_ids),
        )
    return rid


# ---------------------------------------------------------------------------
# POST /v1/search
# ---------------------------------------------------------------------------

# Find the claim that was superseded BY a given current claim (i.e. the previous value).
_PREV_VALUE_SQL = """
    SELECT value FROM claims
    WHERE superseded_by = %(current_id)s
      AND scope_id = ANY(%(scopes)s)
    LIMIT 1
"""


@router.post("/search", response_model=SearchResponse)
def search(
    body: SearchRequest, p: Principal = Depends(v1_principal)
) -> SearchResponse:
    """
    Secondary tool: claim-level semantic search. Use brain_ask for answering questions.

    Returns CURRENT claims only (superseded_by IS NULL), with cross-encoder
    refusal gate. When a current claim replaced an older one, previousValue
    is included. Returns a retrieval_id for use with POST /v1/validate.

    Security: scope filter is in the SQL WHERE clause (enforced server-side,
    tested by test_v1_brain_id_not_in_principal_scopes_returns_404,
    test_v1_cross_scope_excluded_unit, test_v1_search_cross_tenant_excluded,
    test_v1_search_cross_scope_real).
    Refusal gate: cross-encoder threshold = REFUSE_THRESHOLD = 0 (measured;
    tested by test_v1_refusal_gate_applied).
    """
    if not body.query.strip():
        raise HTTPException(422, "query must not be blank")

    # p.resolve() enforces the scope boundary; 404 for inaccessible brains
    # (indistinguishable from non-existent).
    scopes = p.resolve(body.brain_id)

    vec = embed_query(body.query)

    # Search ALL matching chunks (left-join), not just those with extracted claims.
    rows = p.conn.execute(
        """
        SELECT
            c.id            AS chunk_id,
            cl.id           AS claim_id,
            cl.value        AS value,
            cl.subject      AS subject,
            cl.attribute    AS attribute,
            cl.condition    AS condition,
            cl.valid_from   AS as_of,
            cl.superseded_by AS superseded_by,
            cl.scope_id     AS scope_id,
            cl.original_value AS original_value,
            eu.name         AS edited_by_name,
            cl.edited_by    AS edited_by,
            d.id            AS doc_id,
            d.title         AS doc_title,
            d.source        AS source,
            d.owner         AS owner,
            d.effective_date AS effective_date,
            c.text          AS chunk_text,
            1 - (c.embedding <=> %(vec)s) AS score
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        LEFT JOIN claims cl ON cl.source_chunk_id = c.id
                            AND cl.superseded_by IS NULL
                            AND cl.scope_id = ANY(%(scopes)s)
        LEFT JOIN users eu ON eu.id = cl.edited_by
        WHERE c.scope_id = ANY(%(scopes)s)
        ORDER BY c.embedding <=> %(vec)s
        LIMIT %(k)s
        """,
        {"vec": vec, "scopes": scopes, "k": 20},
    ).fetchall()

    # Build chunk-level hits for cross-encoder reranking.
    chunk_hits_list: list[dict] = []
    chunk_to_rows: dict[int, list[dict]] = {}
    seen_chunks: set[int] = set()
    for row in rows:
        cid = row["chunk_id"]
        if cid not in seen_chunks:
            seen_chunks.add(cid)
            chunk_hits_list.append(
                {
                    "chunk_id": cid,
                    "doc_title": row["doc_title"],
                    "text": row["chunk_text"] or "",
                    "scope": row["scope_id"] or "",
                    "document_id": row["doc_id"],
                    "source": row["source"],
                    "owner": row["owner"],
                    "effective_date": row["effective_date"],
                    "score": float(row["score"]),
                }
            )
        chunk_to_rows.setdefault(cid, []).append(row)

    # Apply cross-encoder reranking and refusal gate.
    ranked = _rerank(body.query, chunk_hits_list)
    context = [h for h in ranked if h["relevance"] >= _REFUSE_THRESHOLD]

    if not context:
        # Record an empty retrieval so validate calls still work correctly.
        rid = _record_retrieval(p.session_id, p.tenant_id, [], [])
        record_for(p, "search_brain", query=body.query, retrieval_id=rid, outcome="empty")
        return SearchResponse(results=[], retrieval_id=rid)

    # Build SearchResult objects from the chunks that passed the gate.
    results: list[SearchResult] = []
    seen_claims: set[int] = set()
    all_chunk_ids: list[int] = []
    all_claim_ids: list[int] = []

    for h in context:
        cid = h["chunk_id"]
        all_chunk_ids.append(cid)
        for row in chunk_to_rows.get(cid, []):
            if row["claim_id"] is None:
                continue  # chunk has no extracted claim
            claim_id = row["claim_id"]
            if claim_id in seen_claims:
                continue
            seen_claims.add(claim_id)
            all_claim_ids.append(claim_id)

            content = claim_text(row["subject"], row["attribute"], row["condition"], row["value"])
            edited_by = (row["edited_by_name"] or row["edited_by"]) if row["edited_by"] else None
            if edited_by:
                content = f"{content} {EDITED_MARKER.format(name=edited_by)}"

            # Find previous value: the claim that was superseded BY this current claim.
            prev_row = p.conn.execute(
                _PREV_VALUE_SQL,
                {"current_id": claim_id, "scopes": scopes},
            ).fetchone()
            prev_value = prev_row["value"] if prev_row else None

            results.append(
                SearchResult(
                    claimId=claim_id,
                    content=content,
                    sourceTitle=row["doc_title"],
                    sourceId=row["doc_id"],
                    score=round(float(h["relevance"]), 4),
                    asOf=str(row["as_of"]),
                    supersededBy=None,  # current claims have superseded_by IS NULL
                    previousValue=prev_value,
                    editedBy=edited_by,
                    originalValue=row["original_value"] if edited_by else None,
                )
            )

    # Record the retrieval in the CONTROL DB (not the tenant DB).
    rid = _record_retrieval(p.session_id, p.tenant_id, all_claim_ids, all_chunk_ids)
    # Local mode (brain token): every search that returned claims is "unvalidated" until a
    # validate_citations for this retrieval follows (brain_audit.validated). A model on the user's PC
    # is also told so in the result itself; it may still skip the call, but the audit shows it.
    via_brain = getattr(p, "via", None) == "brain"
    record_for(p, "search_brain", query=body.query, retrieval_id=rid, claim_ids=all_claim_ids,
               **({"validated": False} if via_brain else {}))
    next_step = VALIDATE_NEXT if via_brain and model_is_local(p.device_id) else None
    return SearchResponse(results=results, retrieval_id=rid, next_step=next_step)


# ---------------------------------------------------------------------------
# GET /v1/claims/{claim_id}
# ---------------------------------------------------------------------------

_CLAIM_SQL = """
    SELECT
        cl.id, cl.subject, cl.attribute, cl.value, cl.condition,
        cl.valid_from, cl.superseded_by, cl.scope_id,
        d.id AS doc_id
    FROM claims cl
    JOIN chunks c ON c.id = cl.source_chunk_id
    JOIN documents d ON d.id = c.document_id
    WHERE cl.id = %(id)s
      AND cl.scope_id = ANY(%(scopes)s)
"""


@router.get("/claims/{claim_id}", response_model=Claim)
def get_claim(claim_id: str, p: Principal = Depends(v1_principal)) -> Claim:
    try:
        cid = int(claim_id)
    except ValueError:
        raise HTTPException(422, "claim_id must be an integer string") from None

    row = p.conn.execute(_CLAIM_SQL, {"id": cid, "scopes": p.scopes}).fetchone()
    if row is None:
        raise HTTPException(404, "claim not found")

    return Claim(
        id=row["id"],
        subject=row["subject"],
        attribute=row["attribute"],
        value=row["value"],
        condition=row["condition"],
        asOf=str(row["valid_from"]),
        supersededBy=row["superseded_by"],
        sourceId=row["doc_id"],
        scope=row["scope_id"],
    )


# ---------------------------------------------------------------------------
# GET /v1/sources
# ---------------------------------------------------------------------------

_SOURCES_SQL = """
    SELECT
        d.id,
        d.title,
        d.authority    AS kind,
        d.scope_id     AS scope,
        d.effective_date AS updated_at
    FROM documents d
    WHERE d.scope_id = ANY(%(scopes)s)
    ORDER BY d.effective_date DESC, d.title
"""


@router.get("/sources", response_model=list[Source])
def list_sources(
    scope: list[str] = Query(default=[]),
    p: Principal = Depends(v1_principal),
) -> list[Source]:
    if scope:
        scopes = [s for s in scope if s in p.scopes]
    else:
        scopes = p.scopes

    if not scopes:
        return []

    rows = p.conn.execute(_SOURCES_SQL, {"scopes": scopes}).fetchall()
    return [
        Source(
            id=row["id"],
            title=row["title"],
            kind=row["kind"],
            scope=row["scope"],
            updatedAt=str(row["updated_at"]),
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# POST /v1/brain_ask — the /api/ask pipeline for agent use
# ---------------------------------------------------------------------------


@router.post("/brain_ask", response_model=BrainAskResponse)
def brain_ask(
    body: BrainAskRequest, p: Principal = Depends(v1_principal)
) -> BrainAskResponse:
    """Primary tool: passage-level Q&A with structured citations.

    Runs the full retrieval-augmented pipeline (embed → search → rerank →
    refusal gate → LLM answer with [claim:N] citations). Returns a
    retrieval_id for POST /v1/validate (structural citation invariant).
    Use this endpoint for answering questions; use /v1/search only for
    browsing individual claims.

    Security: claim_ids recorded are ALL retrieved claim IDs (before model
    selection), not just the model's cited claims. This ensures validate() can
    check any claim the model might cite. Tested by:
      test_brain_ask_retrieval_validates_own_citations — cited claims are valid
      test_brain_ask_retrieval_rejects_foreign_claim  — non-retrieved claim is invalid
    FAIL-WITHOUT-FIX: if we used result.get("citations") chunk_ids instead of
    retrieved_claim_ids, the retrieval set would only contain model-cited chunks;
    a claim from a retrieved-but-not-cited chunk would be rejected even though it
    came from a legitimate retrieval. The test_brain_ask_retrieval_validates_own_citations
    test would catch this by checking claims from the full retrieved set.
    """
    scopes = p.resolve(body.brain_id)
    try:
        result = answer_mod.ask(p.conn, body.question, scopes)
    except llm.Unavailable:
        raise HTTPException(
            503,
            "The model could not be reached, and there is no earlier "
            "answer to this question for your access to fall back on.",
        ) from None

    # Use ALL retrieved claim IDs (before model selection), not just cited ones.
    # answer_mod.ask passes through retrieved_claim_ids and retrieved_chunk_ids
    # from answer_live (S4). On a cached answer these may be absent; fall back to
    # extracting chunk IDs from citations (cached answer has the model's cited set).
    claim_ids: list[int] = result.get("retrieved_claim_ids") or []
    chunk_ids: list[int] = result.get("retrieved_chunk_ids") or []
    if not chunk_ids:
        # Cached answer path — extract chunk IDs from citations as best-effort.
        for citation in result.get("citations", []) or []:
            if "chunk_id" in citation:
                chunk_ids.append(citation["chunk_id"])

    rid = _record_retrieval(p.session_id, p.tenant_id, claim_ids, chunk_ids)

    return BrainAskResponse(
        refused=result.get("refused", False),
        message=result.get("message"),
        suggested_owner=result.get("suggested_owner"),
        answer=result.get("answer"),
        citations=result.get("citations"),
        answered_from=result.get("answered_from"),
        facts=result.get("facts"),
        cached=result.get("cached", False),
        retrieval_id=rid,
    )


# ---------------------------------------------------------------------------
# POST /v1/validate — retrieval-bound citation check (A4)
#
# Replaces /v1/validate-claims from main (not ported; see RECONCILE.md §4a).
#
# Security invariants tested:
#   test_v1_validate_foreign_retrieval    — different session → all invalid
#   test_v1_validate_foreign_principal    — same tenant, different user → all invalid
#   test_v1_validate_expired_retrieval    — expired → all invalid
#   test_v1_validate_claim_not_in_retrieval — in-scope but not retrieved → invalid
# ---------------------------------------------------------------------------


@router.post("/validate", response_model=ValidateResponse)
def validate(
    body: ValidateRequest, p: Principal = Depends(v1_principal)
) -> ValidateResponse:
    """Check that claim IDs came from a previous retrieval by this principal.

    The retrieval must:
    - exist and not be expired
    - be keyed to p.session_id and p.tenant_id (not another session or tenant)

    Each claim_id in the request is valid only if it appears in the retrieval's
    claim_ids list. Anything else — hallucinated IDs, out-of-scope IDs, IDs from
    a different retrieval — is returned in invalid[].
    """
    if not body.claim_ids:
        record_for(p, "validate_citations", retrieval_id=_uuid_or_none(body.retrieval_id))
        return ValidateResponse(valid=[], invalid=[])

    with control_conn() as conn:
        row = conn.execute(
            """
            SELECT claim_ids, expires_at
            FROM retrievals
            WHERE id = %s
              AND session_id = %s
              AND tenant_id = %s
            """,
            (body.retrieval_id, p.session_id, p.tenant_id),
        ).fetchone()

    if row is None:
        # Not found, wrong session, or wrong tenant — all claim IDs are invalid.
        record_for(p, "validate_citations", invalid_ids=body.claim_ids)
        return ValidateResponse(valid=[], invalid=body.claim_ids)

    from datetime import datetime, timezone

    if row["expires_at"].replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        record_for(p, "validate_citations", retrieval_id=body.retrieval_id, invalid_ids=body.claim_ids)
        return ValidateResponse(valid=[], invalid=body.claim_ids)

    retrieved_set: set[int] = set(row["claim_ids"] or [])
    valid: list[int] = []
    invalid: list[int] = []
    for cid in body.claim_ids:
        if cid in retrieved_set:
            valid.append(cid)
        else:
            invalid.append(cid)

    # validated=true: this retrieval's answer was checked (brain_auth.UNVALIDATED_SQL pairs it with the search).
    record_for(p, "validate_citations", retrieval_id=body.retrieval_id, claim_ids=valid,
               invalid_ids=invalid, validated=True)
    return ValidateResponse(valid=valid, invalid=invalid)


# ---------------------------------------------------------------------------
# Phase 2 capture: propose / list / approve / reject (service-principal auth).
# Scope membership is required to propose; scope OWNERSHIP AND membership to
# list/approve/reject (both enforced in app.capture — the owner sees proposals'
# conflicting claims, which are scope content, so a non-member owner is refused).
# Human confirmation is enforced at the MCP sidecar by elicitation before these
# are ever called.
# ---------------------------------------------------------------------------


class ProposeClaimRequest(BaseModel):
    scope: str
    subject: str
    attribute: str
    value: str
    quote: str
    condition: str | None = None
    session_label: str | None = None  # display-only; never used for authorisation


def claim_text(subject, attribute, condition, value) -> str:
    """A claim as one self-contained line, e.g. "Leeds loading dock — closing time (From December):
    Closes at 6pm on Fridays". Same shape as capture_statement (schema.sql), so a search result reads
    like the statement the owner approved. Missing parts are left out, never printed as "None"."""
    head = " — ".join(str(x).strip() for x in (subject, attribute) if x and str(x).strip())
    cond = f" ({condition.strip()})" if condition and condition.strip() else ""
    return f"{head}{cond}: {value}" if head or cond else str(value)


class PreviewRequest(BaseModel):
    subject: str
    attribute: str
    value: str
    condition: str | None = None
    scope: str | None = None  # local mode: checked and named for the confirmation card


@router.post("/session")
def open_session(p: Principal = Depends(v1_principal)) -> dict:
    """Local mode: the brain MCP endpoint asks this before it opens an MCP session for a brain token,
    so a dead or refused token never gets one (brain_principal checks it like any call). `user_key`
    is an opaque per-user key for the endpoint's per-user session cap; it names no one."""
    if p.via != "brain":
        raise HTTPException(403, "brain tokens only")
    record_for(p, "mcp_session")
    return {"user_key": hashlib.sha256(f"{p.tenant_id}\0{p.user_id}".encode()).hexdigest()[:32]}


@router.post("/proposal_preview")
def proposal_preview(body: PreviewRequest, p: Principal = Depends(v1_principal)) -> dict:
    # The exact statement that would be stored/embedded — the sidecar shows this at
    # propose-time so the human confirms the real text (built by capture_statement).
    record_for(p, "proposal_preview",
               query=(f"{body.scope}: " if body.scope else "") + f"{body.subject} / {body.attribute}")
    return capture.preview(p, subject=body.subject, attribute=body.attribute,
                           value=body.value, condition=body.condition, scope=body.scope)


@router.post("/propose_claim")
def propose_claim(body: ProposeClaimRequest, p: Principal = Depends(v1_principal)) -> dict:
    record_for(p, "propose_claim", query=f"{body.scope}: {body.subject} / {body.attribute} = {body.value}")
    return capture.propose(
        p, scope=body.scope, subject=body.subject, attribute=body.attribute,
        value=body.value, quote=body.quote, condition=body.condition,
        session_label=body.session_label,
    )


@router.get("/proposals")
def list_proposals(scope: str = Query(...), p: Principal = Depends(v1_principal)) -> dict:
    record_for(p, "list_proposals", query=scope)
    return {"proposals": capture.list_proposals(p, scope=scope)}


@router.get("/proposal/{proposal_id}")
def get_proposal(proposal_id: str, p: Principal = Depends(v1_principal)) -> dict:
    # Owner-only full detail (statement, quote, proposer, timestamp, conflict) so
    # the sidecar's approve elicitation shows what will be stored, not just an id.
    record_for(p, "get_proposal", query=proposal_id)
    return capture.get_proposal(p, proposal_id=proposal_id)


class ApproveRequest(BaseModel):
    proposal_id: str
    supersede_anyway: bool = False


@router.post("/approve_proposal")
def approve_proposal(body: ApproveRequest, p: Principal = Depends(v1_principal)) -> dict:
    record_for(p, "approve_proposal", query=body.proposal_id)
    return capture.approve(p, proposal_id=body.proposal_id, supersede_anyway=body.supersede_anyway)


class RejectRequest(BaseModel):
    proposal_id: str


@router.post("/reject_proposal")
def reject_proposal(body: RejectRequest, p: Principal = Depends(v1_principal)) -> dict:
    record_for(p, "reject_proposal", query=body.proposal_id)
    return capture.reject(p, proposal_id=body.proposal_id)
