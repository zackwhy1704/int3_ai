"""/launcher/* — the API the Company Brain Launcher calls.

What crosses this boundary is identity, brain NAMES, a backend URL and short-lived tokens.
Never brain content: no documents, chunks, claims or answers are served here, and the
launcher never calls the brain's content routes.

Auth:
  /launcher/auth/invite, /launcher/auth/refresh   public (the credential is in the body)
  /launcher/auth/email/start, .../email/verify    public, rate-limited (M6: email one-time code)
  /launcher/auth/email/available                  public, cacheable: may the launcher offer email sign-in
  /launcher/introspect                            the backend's ingress (its own secret)
  everything else                                 a launcher access token (Bearer)

Local mode (/launcher/local/*): the launcher writes the policy into the user's own Hermes, reports
what it reads back, and only a good report gets a brain token (docs/LOCAL_MODE_DESIGN.md).

Review (/launcher/review/*, local mode, M5): the one exception to "never brain content": a scope OWNER's
queue of pending proposals for the scopes they own (statement, quote, the source's context), and their
decisions, through app.capture exactly as approval in Hermes chat (docs/M5_M365_INGEST_DESIGN.md §5).
"""

import ipaddress
import json
import logging
import secrets
import socket
import uuid
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import config
from ..auth.principal import Principal, _bearer, _principal_for, _tenant_name
from ..db import control_conn, tenant_conn
from ..ingest import review
from . import local_policy, memory, signin, tokens
from .brain_auth import brain_principal, record_for

log = logging.getLogger("launcher")
router = APIRouter(prefix="/launcher")

_UNAUTH = HTTPException(401, "not signed in")


def launcher_principal(request: Request) -> Iterator[Principal]:
    """Identity from a launcher access token. Scopes come from memberships on every request
    (via _principal_for), exactly as for browser sessions and service tokens."""
    token = _bearer(request)
    if token is None:
        raise _UNAUTH
    with control_conn() as control:
        row = tokens.resolve_access(control, token)
    if row is None:
        raise _UNAUTH
    tenant_name = _tenant_name(row["tenant_id"])
    if tenant_name is None:
        raise _UNAUTH
    yield from _principal_for(
        row["tenant_id"],
        tenant_name,
        row["user_id"],
        email=None,
        session_id=f"lnch:{row['device_id']}",
        csrf_token="",
    )


def _device_id(p: Principal) -> str:
    return p.session_id.removeprefix("lnch:")


def _is_admin(p: Principal) -> bool:
    row = p.conn.execute("SELECT is_admin FROM users WHERE id = %s", (p.user_id,)).fetchone()
    return bool(row and row["is_admin"])


# ── sign-in / device session ────────────────────────────────────────────────


class InviteRedeem(BaseModel):
    invite: str = Field(max_length=200)
    label: str = Field(min_length=1, max_length=64)
    platform: str = Field(pattern="^(windows|macos)$")


@router.get("/healthz")
def healthz() -> dict:
    """Uptime check: the API answers and the control DB is reachable. Reveals nothing else."""
    try:
        with control_conn() as control:
            control.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(503, "unavailable") from None
    return {"ok": True}


@router.post("/auth/invite")
def redeem_invite(body: InviteRedeem) -> dict:
    with control_conn() as control:
        session = tokens.redeem_invite(control, body.invite.strip(), body.label.strip(), body.platform)
    if session is None:
        raise HTTPException(401, "invite is invalid, used or expired")
    return session


# M6: sign-in by email one-time code (app/launcher/signin.py, docs/M6_SIGNIN_DESIGN.md).


class EmailStart(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    # accepted for symmetry with verify; the device is only created at verify
    label: str | None = Field(default=None, max_length=64)
    platform: str | None = Field(default=None, pattern="^(windows|macos)$")


class EmailVerify(BaseModel):
    challenge: str = Field(max_length=64)
    code: str = Field(max_length=16)
    label: str = Field(min_length=1, max_length=64)
    platform: str = Field(pattern="^(windows|macos)$")


_RATE_LIMITED = JSONResponse({"error": "rate_limited"}, status_code=429)


def _trusted_peers() -> set[str]:
    """The edges' addresses (M6-D12): SIGNIN_TRUSTED_PEERS names them (compose service names or IPs)."""
    out: set[str] = set()
    for name in filter(None, (n.strip() for n in config.SIGNIN_TRUSTED_PEERS.split(","))):
        try:
            out.update(ai[4][0] for ai in socket.getaddrinfo(name, None))
        except OSError:
            continue  # an edge that is down is simply not trusted
    return out


def client_ip(request: Request) -> str | None:
    """The caller's address for the per-IP sign-in limits. X-Int3-Client-IP is believed only from an edge
    (Caddy sets it from the TCP peer and overwrites a client value; route_proxy forwards it only on the
    sign-in routes). Anything else, a malformed value included: None = the one shared bucket."""
    value = request.headers.get("x-int3-client-ip")
    if not value or request.client is None or request.client.host not in _trusted_peers():
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


@router.get("/auth/email/available")
def email_signin_available(response: Response) -> dict:
    """Public and cacheable: whether this server can send sign-in codes (mail configured, sender healthy).
    Server-wide; says nothing about any tenant, user or email. The launcher opens on the invite screen
    unless this is true, so invite-only testers are never shown an email screen that cannot work."""
    response.headers["Cache-Control"] = "public, max-age=60"
    return {"email_signin_available": signin.email_available()}


@router.post("/auth/email/start")
def email_start(body: EmailStart, request: Request):
    """ALWAYS the same 200 for every email (known, unknown, inactive, cancelled, email codes off). The code
    is sent, if at all, by the dedicated sender thread (launcher/sender.py); this request only queues it, so
    a slow or failing mail server never holds a request thread."""
    try:
        with control_conn() as control:
            challenge, code = signin.start(control, body.email, client_ip(request))
    except signin.RateLimited:
        return _RATE_LIMITED
    if not signin.deliver(challenge, body.email, code):
        with control_conn() as control:  # sending is backed up for everyone: same 200, counted for the alert
            signin.audit(control, "rate_limited", detail="queue_full")
    return {"challenge": challenge, "expires_in": signin.expires_in(),
            "resend_after": config.SIGNIN_EMAIL_GAP_SECONDS}


@router.post("/auth/email/verify")
def email_verify(body: EmailVerify, request: Request):
    """Tokens (as /auth/invite), or ONE generic 401 for every failure: wrong, expired, used, dead, an unknown
    email's challenge, a deactivated user, a tenant with email codes off."""
    try:
        with control_conn() as control:
            out = signin.verify(control, body.challenge, body.code, client_ip(request),
                                body.label.strip(), body.platform)
    except signin.RateLimited:
        return _RATE_LIMITED
    except signin.TooManyDevices:
        return JSONResponse({"error": "too_many_devices", "max": config.SIGNIN_MAX_DEVICES}, status_code=409)
    if "session" in out:
        return out["session"]
    return JSONResponse({"error": "code_wrong_or_expired", "attempts_left": out["attempts_left"]},
                        status_code=401)


class Refresh(BaseModel):
    refresh_token: str = Field(max_length=200)


@router.post("/auth/refresh")
def refresh(body: Refresh) -> dict:
    with control_conn() as control:
        session = tokens.refresh(control, body.refresh_token)
    if session is None:
        raise _UNAUTH
    return session


@router.post("/auth/revoke")
def revoke_this_device(p: Principal = Depends(launcher_principal)) -> dict:
    with control_conn() as control:
        tokens.revoke_device(control, _device_id(p))
    return {"revoked": True}


@router.get("/devices")
def devices(p: Principal = Depends(launcher_principal)) -> list[dict]:
    with control_conn() as control:
        rows = control.execute(
            "SELECT id, label, platform, created_at, last_seen, revoked_at IS NOT NULL AS revoked"
            " FROM launcher_devices WHERE tenant_id = %s AND user_id = %s ORDER BY created_at",
            (p.tenant_id, p.user_id),
        ).fetchall()
    current = _device_id(p)
    return [{**r, "id": str(r["id"]), "current": str(r["id"]) == current} for r in rows]


@router.post("/devices/{device_id}/revoke")
def revoke_device(device_id: str, p: Principal = Depends(launcher_principal)) -> dict:
    try:
        device_id = str(uuid.UUID(device_id))
    except ValueError:  # not a uuid: indistinguishable from someone else's device
        raise HTTPException(404, "device not found") from None
    with control_conn() as control:
        own = control.execute(
            "SELECT 1 FROM launcher_devices WHERE id = %s AND tenant_id = %s AND user_id = %s",
            (device_id, p.tenant_id, p.user_id),
        ).fetchone()
        if own is None:
            raise HTTPException(404, "device not found")
        tokens.revoke_device(control, device_id)
    return {"revoked": True}


# ── library + launch ────────────────────────────────────────────────────────


def _launch_mode(tenant_id: str) -> str:
    with control_conn() as control:
        row = control.execute("SELECT launch_mode FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
    return row["launch_mode"] if row else "hosted"


@router.get("/me")
def me(p: Principal = Depends(launcher_principal)) -> dict:
    """Who is signed in and the brains they may use — by name only."""
    brains = p.conn.execute(
        "SELECT id, name, kind FROM scopes WHERE id = ANY(%s) ORDER BY kind = 'everyone' DESC, name",
        (p.scopes,),
    ).fetchall()
    return {
        "user": {"id": p.user_id, "name": p.name, "email": p.email, "is_admin": _is_admin(p)},
        "tenant": {"id": p.tenant_id, "name": p.tenant_name, "launch_mode": _launch_mode(p.tenant_id)},
        "brains": [{"id": b["id"], "name": b["name"], "kind": b["kind"]} for b in brains],
    }


def _compat(control, mode: str) -> dict:
    """Per release: `state` (hosted: this desktop against our backend pin) and `local_state` (local mode:
    stock Hermes on the PC, our brain over MCP). `mode` is the caller's tenant mode; the launcher shows that
    mode's verdict (hermes.rs policy)."""
    releases = control.execute(
        "SELECT release, state, local_state, registry_version, is_backend FROM hermes_compat ORDER BY release"
    ).fetchall()
    builds = control.execute(
        "SELECT platform, package_version, release FROM hermes_desktop_builds"
        " ORDER BY platform, package_version"
    ).fetchall()
    backend = next((r["release"] for r in releases if r["is_backend"]), None)
    return {"mode": mode, "backend_release": backend, "releases": releases, "desktop_builds": builds}


@router.get("/compat")
def compat(p: Principal = Depends(launcher_principal)) -> dict:
    mode = _launch_mode(p.tenant_id)
    with control_conn() as control:
        return _compat(control, mode)


@router.post("/launch")
def launch(p: Principal = Depends(launcher_principal)) -> dict:
    """Mint this device's desktop token for the user's own backend. The launcher writes it,
    with the URL, into Hermes's connections.json and starts Hermes."""
    with control_conn() as control:
        backend = control.execute(
            "SELECT backend_id, url, hermes_release FROM user_backends"
            " WHERE tenant_id = %s AND user_id = %s",
            (p.tenant_id, p.user_id),
        ).fetchone()
        if backend is None:
            raise HTTPException(409, "no backend is provisioned for this user yet")
        token, expires = tokens.mint_desktop(control, _device_id(p), backend["backend_id"])
        compat_info = _compat(control, "hosted")  # /launch is the hosted path
    return {
        "backend": {
            "id": backend["backend_id"],
            "url": backend["url"],
            "hermes_release": backend["hermes_release"],
            "label": f"int3 - {p.user_id}@{p.tenant_id}",
        },
        "desktop_token": token,
        "expires_at": expires.isoformat(),
        "hermes": compat_info,
    }


# ── account (admin only) ────────────────────────────────────────────────────


class ByokLink(BaseModel):
    provider: str = Field(default="anthropic", pattern="^[a-z0-9_-]{1,32}$")


@router.post("/byok/link")
def byok_link(body: ByokLink, p: Principal = Depends(launcher_principal)) -> dict:
    """A single-use BYOK key-entry link (same intake flow as admin_keys.py mint-key-link).
    The launcher opens it in the system browser: the key goes browser -> intake over TLS and
    never passes through the launcher."""
    if not _is_admin(p):
        raise HTTPException(403, "only a tenant admin can set the provider key")
    if not config.KEY_INTAKE_BASE_URL:
        raise HTTPException(503, "key entry is not configured on this server")
    link = "cb_keylink_" + secrets.token_hex(32)
    with control_conn() as control:
        outcome = control.execute(
            "SELECT create_key_link(%s, %s, %s, %s, %s) AS r",
            (tokens.hash_token(link), p.tenant_id, body.provider, 2, f"launcher:{p.user_id}"),
        ).fetchone()["r"]
    if outcome in ("no_provider", "not_byok"):
        raise HTTPException(409, f"provider {body.provider} is not set up for your own key")
    log.info("launcher byok link minted: tenant=%s outcome=%s", p.tenant_id, outcome)
    return {
        "url": f"{config.KEY_INTAKE_BASE_URL.rstrip('/')}/key/{link}",
        "expires_in_hours": 2,
        "replaces_existing_key": outcome == "created_replacing",
    }


# ── ingress ─────────────────────────────────────────────────────────────────


class Introspect(BaseModel):
    token: str = Field(max_length=200)


@router.post("/introspect")
def introspect(body: Introspect, request: Request) -> dict:
    """Called by a backend's ingress for every desktop token it sees (it caches briefly).
    The ingress authenticates with its own secret, which also fixes WHICH backend is asking."""
    with control_conn() as control:
        backend_id = tokens.backend_for_ingress(control, _bearer(request) or "")
        if backend_id is None:
            raise HTTPException(401, "unknown ingress")
        row = tokens.introspect(control, body.token, backend_id)
    if row is None:
        return {"active": False}
    with tenant_conn(row["tenant_id"]) as conn:
        user = conn.execute(
            "SELECT 1 FROM users WHERE id = %s AND active", (row["user_id"],)
        ).fetchone()
    if user is None:
        return {"active": False}
    return {"active": True, "expires_at": row["expires_at"].isoformat()}


# ── local mode (M1) ─────────────────────────────────────────────────────────


def _require_local(p: Principal) -> list[str]:
    """404 unless the tenant runs local mode; else its allowed model-credential sources."""
    with control_conn() as control:
        row = control.execute(
            "SELECT launch_mode, allowed_credential_sources FROM tenants WHERE id = %s", (p.tenant_id,)
        ).fetchone()
    if row is None or row["launch_mode"] != "local":
        raise HTTPException(404, "this company does not use local mode")
    return list(row["allowed_credential_sources"])


@router.get("/local/policy")
def local_policy_route(p: Principal = Depends(launcher_principal)) -> dict:
    """The Hermes setup to apply on this PC. Contains no secret; the brain token comes later."""
    allowed = _require_local(p)
    return {**local_policy.policy(config.LOCAL_MCP_URL, allowed, config.LOCAL_MEMORY_URL),
            "allowed_credential_sources": allowed}


class PostureReport(BaseModel):
    hermes_version: str = Field(default="", max_length=64)
    # The installed Hermes package (MSIX) version, what record-build keys on. Older launchers send none.
    package_version: str = Field(default="", max_length=64, pattern=r"^[0-9A-Za-z.\-]*$")
    report: dict


@router.post("/local/posture")
def local_posture(body: PostureReport, p: Principal = Depends(launcher_principal)) -> dict:
    """The launcher's reading of the local Hermes setup. Judged HERE; the latest verdict decides
    whether this device's brain token is honoured (checked on every brain call)."""
    allowed = _require_local(p)
    if len(json.dumps(body.report)) > 16_384:
        raise HTTPException(413, "report too large")
    ok, reasons = local_policy.evaluate(body.report, config.LOCAL_MCP_URL, allowed, config.LOCAL_MEMORY_URL)
    # A Hermes Cloud agent in Hermes's connections.json means this PC's Hermes home (brain token in .env)
    # may already be uploaded (local_policy.evaluate). Refusing only while the entry is there would let
    # "back up, then delete the entry" keep a working token, so the device is signed out at once: every
    # token it holds, the brain token included, stops working, and only a new sign-in brings it back.
    # Only a positive detection does this; an unreadable registry (None) is a plain refusal.
    signed_out = local_policy.hermes_cloud_detected(body.report)
    with control_conn() as control:
        control.execute(
            "INSERT INTO launcher_posture (device_id, reported_at, hermes_version, package_version, report, ok,"
            " reasons) VALUES (%s, now(), %s, %s, %s, %s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET reported_at = now(),"
            " hermes_version = EXCLUDED.hermes_version, package_version = EXCLUDED.package_version,"
            " report = EXCLUDED.report, ok = EXCLUDED.ok, reasons = EXCLUDED.reasons",
            (_device_id(p), body.hermes_version, body.package_version, json.dumps(body.report), ok, reasons),
        )
        if signed_out:
            tokens.revoke_device(control, _device_id(p))
    if signed_out:
        reasons = [r for r in reasons if r != local_policy.CLOUD_REASON] + [local_policy.CLOUD_SIGNED_OUT]
        log.warning("local posture: Hermes Cloud connected for %s/%s; device signed out", p.tenant_id, p.user_id)
    elif not ok:
        log.info("local posture refused for %s/%s: %s", p.tenant_id, p.user_id, "; ".join(reasons))
    return {"ok": ok, "reasons": reasons, "signed_out": signed_out}


@router.post("/local/launch")
def local_launch(p: Principal = Depends(launcher_principal)) -> dict:
    """Mint this device's brain token, only after a fresh, good setup report."""
    _require_local(p)
    with control_conn() as control:
        posture = control.execute(
            "SELECT ok, reasons, extract(epoch FROM now() - reported_at) AS age"
            " FROM launcher_posture WHERE device_id = %s",
            (_device_id(p),),
        ).fetchone()
        if posture is None or posture["age"] > config.LOCAL_POSTURE_MAX_AGE_SECONDS:
            raise HTTPException(409, "report the Hermes setup first")
        if not posture["ok"]:
            raise HTTPException(409, "Hermes setup refused: " + "; ".join(posture["reasons"]))
        token, expires = tokens.mint_brain(control, _device_id(p))
    return {"brain_token": token, "expires_at": expires.isoformat(), "mcp_url": config.LOCAL_MCP_URL}


# ── local mode (M2): the employee's assistant memory, kept here ────────────────
# The int3 memory plugin inside Hermes calls save/recall/forget with the BRAIN token (same gate as the
# brain: live token, good setup report, limits). The int3 app lists and deletes with the launcher token.
# The server decides whose memory it is from the token; no request names a user.


class MemorySave(BaseModel):
    content: str = Field(min_length=1, max_length=memory.MAX_CONTENT)
    session: str | None = Field(default=None, max_length=200)
    kind: str = Field(default="fact", pattern="^(fact|preference)$")


class MemoryRecall(BaseModel):
    query: str = Field(max_length=4000)
    k: int = Field(default=memory.RECALL_K, ge=1, le=memory.RECALL_K)


class MemoryForget(BaseModel):
    id: int


class MemoryDelete(BaseModel):
    id: int | None = None
    all: bool = False


@router.post("/local/memory/save")
def memory_save(body: MemorySave, p: Principal = Depends(brain_principal)) -> dict:
    record_for(p, "memory_save")  # content is NOT copied into the audit
    try:
        return memory.save(p.conn, p.user_id, body.content, body.session, body.kind)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.post("/local/memory/recall")
def memory_recall(body: MemoryRecall, p: Principal = Depends(brain_principal)) -> dict:
    record_for(p, "memory_recall")
    return {"preferences": memory.preferences(p.conn, p.user_id),
            "memories": memory.recall(p.conn, p.user_id, body.query, body.k)}


@router.post("/local/memory/forget")
def memory_forget(body: MemoryForget, p: Principal = Depends(brain_principal)) -> dict:
    n = memory.delete_one(p.conn, p.user_id, body.id)
    record_for(p, "memory_forget", outcome="ok" if n else "empty")
    if n:
        memory.audit(p.tenant_id, p.user_id, "delete_one", n, "assistant", p.device_id)
    return {"deleted": n}


@router.get("/local/memory")
def memory_list(limit: int = 100, offset: int = 0, p: Principal = Depends(launcher_principal)) -> dict:
    """The user's own memories, newest first, for the int3 app's Memory tab."""
    _require_local(p)
    return memory.list_all(p.conn, p.user_id, limit, offset)


@router.post("/local/memory/delete")
def memory_delete(body: MemoryDelete, p: Principal = Depends(launcher_principal)) -> dict:
    """Delete one memory (``id``) or all of them (``all: true``). Hard delete, audited (counts only)."""
    _require_local(p)
    if body.all == (body.id is not None):
        raise HTTPException(422, "give either an id or all=true")
    if body.all:
        n = memory.delete_all(p.conn, p.user_id)
        action = "delete_all"
    else:
        n = memory.delete_one(p.conn, p.user_id, body.id)
        action = "delete_one"
        if n == 0:
            raise HTTPException(404, "memory not found")
    memory.audit(p.tenant_id, p.user_id, action, n, "user", _device_id(p))
    return {"deleted": n}


# ── review (M5): a scope owner's proposals queue ────────────────────────────


class ReviewDecision(BaseModel):
    supersede_anyway: bool = False


class ReviewEdit(BaseModel):
    value: str = Field(min_length=1, max_length=500)
    condition: str | None = Field(default=None, max_length=200)
    supersede_anyway: bool = False


@router.get("/review/count")
def review_count(p: Principal = Depends(launcher_principal)) -> dict:
    """{"owner": does this user own a scope, "pending": proposals waiting in their scopes} (the badge)."""
    _require_local(p)
    return review.count(p)


@router.get("/review/proposals")
def review_proposals(p: Principal = Depends(launcher_principal)) -> dict:
    _require_local(p)
    return review.queue(p)


@router.post("/review/proposals/{proposal_id}/approve")
def review_approve(proposal_id: str, body: ReviewDecision, p: Principal = Depends(launcher_principal)) -> dict:
    _require_local(p)
    return review.approve(p, proposal_id, body.supersede_anyway)


@router.post("/review/proposals/{proposal_id}/edit")
def review_edit(proposal_id: str, body: ReviewEdit, p: Principal = Depends(launcher_principal)) -> dict:
    """Edit the value (and condition), then approve: one decision."""
    _require_local(p)
    return review.edit_and_approve(p, proposal_id, body.value, body.condition, body.supersede_anyway)


@router.post("/review/proposals/{proposal_id}/reject")
def review_reject(proposal_id: str, p: Principal = Depends(launcher_principal)) -> dict:
    _require_local(p)
    return review.reject(p, proposal_id)
