"""M5 phase 0, the int3 app's Review page API (docs/M5_M365_INGEST_DESIGN.md §5). Real Postgres; the model
is faked for extraction (test_ingest_proposals.FakeModel). Run: scripts/run-tests.sh backend

Invariants proven here:
  - only a scope OWNER sees a queue and a badge count, only for scopes they own; a member who owns nothing
    gets none, and cannot approve, edit or reject (403)
  - the queue shows the proposer by name, the source label and up to 300 chars of the email around the
    quote, and the conflict with the scope's active claim
  - approve writes the claim through approve_workflow_proposal (decided_by = the owner); a value that
    would replace a DOCUMENT-authority claim needs supersede_anyway (409 otherwise)
  - edit corrects the value, keeps the original, then approves; reject records the decision
  - there is no batch action; the routes are local mode only (404 for a hosted company)
"""

from __future__ import annotations

import pytest

from app import llm
from app.db import tenant_conn
from app.ingest import pipeline, store

from .test_ingest_core import SCOPE, SOURCE, TENANT, source  # noqa: F401  (fixture)
from .test_ingest_proposals import DOCK, FIRE, FakeModel, claim
from .test_launcher import _bearer, _sign_in
from .test_launcher_local import local_tenant  # noqa: F401  (fixture)


@pytest.fixture()
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(llm, "structured", fake)
    return fake


@pytest.fixture()
def ada(client, local_tenant):
    return _bearer(_sign_in(client, "ada")["access_token"])


@pytest.fixture()
def priya(client, local_tenant):
    return _bearer(_sign_in(client, "priya")["access_token"])


def _propose(src, model, n, body, c) -> str:
    model.claims = [c]
    item = store.accept(src, external_id=f"<r{n}@example.test>", body=body, forwarded_by="priya")["item_id"]
    out = pipeline.process_item(src, item)
    assert out["status"] == "proposed", out
    return out["proposals"][0]["proposal_id"]


def _ours(queue: dict) -> list[dict]:
    return [p for s in queue["scopes"] for p in s["proposals"] if p["proposer"] == f"src-{SOURCE}"]


def test_only_an_owner_gets_a_queue_and_a_badge(client, source, model, ada, priya):
    _propose(source, model, 1, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                            "the Leeds dock closes at 6pm on weekdays"))
    a = client.get("/launcher/review/count", headers=ada).json()
    assert a["owner"] is True and a["pending"] >= 1
    assert client.get("/launcher/review/count", headers=priya).json() == {"owner": False, "pending": 0}
    assert client.get("/launcher/review/proposals", headers=priya).json() == {"scopes": []}
    names = [s["scope"] for s in client.get("/launcher/review/proposals", headers=ada).json()["scopes"]]
    assert SCOPE in names and "finance" not in names  # marcus's scope never shows for ada


def test_the_queue_shows_source_context_and_conflict(client, source, model, ada):
    _propose(source, model, 2, "Hello all. " + FIRE + " Thanks, Priya",
             claim("fire doors", "check frequency", "every Monday and Thursday morning",
                   "fire doors are now checked every Monday and Thursday morning"))
    (p,) = _ours(client.get("/launcher/review/proposals", headers=ada).json())
    assert p["proposer_name"] == "Email: forwarded"
    assert p["statement"] == "fire doors — check frequency: every Monday and Thursday morning"
    (s,) = p["sources"]
    assert s["label"] == "Email: forwarded by Priya N." and p["quote"] in s["context"]
    assert s["context"].startswith("Hello all.") and len(s["context"]) <= 302
    assert p["conflict"]["existing_value"] == "every Monday morning" and p["conflict"]["authority"] == "document"


def test_approve_needs_supersede_for_a_document_claim_then_writes_the_claim(client, source, model, ada):
    pid = _propose(source, model, 3, FIRE, claim("fire doors", "check frequency", "every Monday and Thursday morning",
                                                 "fire doors are now checked every Monday and Thursday morning"))
    r = client.post(f"/launcher/review/proposals/{pid}/approve", json={}, headers=ada)
    assert r.status_code == 409 and "document-authority" in r.json()["detail"]
    r = client.post(f"/launcher/review/proposals/{pid}/approve", json={"supersede_anyway": True}, headers=ada)
    assert r.status_code == 200, r.text
    with tenant_conn(TENANT) as t:
        pr = t.execute("SELECT status, decided_by, resulting_claim_id FROM proposals WHERE id = %s", (pid,)).fetchone()
        cl = t.execute("SELECT value, superseded_by FROM claims WHERE id = %s", (pr["resulting_claim_id"],)).fetchone()
        old = t.execute("SELECT superseded_by FROM claims WHERE subject = 'fire doors' AND attribute = 'check frequency'"
                        " AND value = 'every Monday morning'").fetchone()
        title = t.execute("SELECT d.title FROM claims c JOIN chunks ch ON ch.id = c.source_chunk_id JOIN documents d"
                          " ON d.id = ch.document_id WHERE c.id = %s", (pr["resulting_claim_id"],)).fetchone()["title"]
        # put the seed back: the new claim and its record go; a claim it superseded is current again
        remove_approved_claim(t, pr["resulting_claim_id"])
    assert pr["status"] == "approved" and pr["decided_by"] == "ada"
    assert cl["value"] == "every Monday and Thursday morning" and cl["superseded_by"] is None
    assert old["superseded_by"] == pr["resulting_claim_id"]
    assert title.endswith("Email: forwarded")


def remove_approved_claim(t, new_claim_id):
    from app.tenants.admin import admin_tenant_conn
    with admin_tenant_conn(TENANT, vector=False) as a:
        a.execute("ALTER TABLE claims DISABLE TRIGGER claims_append_only")
        try:
            a.execute("UPDATE claims SET superseded_by = NULL WHERE superseded_by = %s", (new_claim_id,))
            doc = a.execute("SELECT ch.document_id, ch.id FROM claims c JOIN chunks ch ON ch.id = c.source_chunk_id"
                            " WHERE c.id = %s", (new_claim_id,)).fetchone()
            a.execute("UPDATE proposals SET resulting_claim_id = NULL WHERE resulting_claim_id = %s", (new_claim_id,))
            a.execute("DELETE FROM claims WHERE id = %s", (new_claim_id,))
            a.execute("DELETE FROM chunks WHERE id = %s", (doc["id"],))
            a.execute("DELETE FROM documents WHERE id = %s", (doc["document_id"],))
        finally:
            a.execute("ALTER TABLE claims ENABLE TRIGGER claims_append_only")


def test_edit_keeps_the_original_and_approves_the_correction(client, source, model, ada):
    pid = _propose(source, model, 4, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                                 "the Leeds dock closes at 6pm on weekdays"))
    r = client.post(f"/launcher/review/proposals/{pid}/edit", json={"value": "6:30pm", "condition": ""}, headers=ada)
    assert r.status_code == 200, r.text
    with tenant_conn(TENANT) as t:
        pr = t.execute("SELECT status, value, original_value, edited_by, resulting_claim_id FROM proposals"
                       " WHERE id = %s", (pid,)).fetchone()
        value = t.execute("SELECT value FROM claims WHERE id = %s", (pr["resulting_claim_id"],)).fetchone()["value"]
        remove_approved_claim(t, pr["resulting_claim_id"])
    assert pr["status"] == "approved" and pr["value"] == "6:30pm" and pr["original_value"] == "6pm"
    assert pr["edited_by"] == "ada" and value == "6:30pm"


def test_reject_and_non_owner_and_no_batch(client, source, model, ada, priya):
    pid = _propose(source, model, 5, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                                 "the Leeds dock closes at 6pm on weekdays"))
    for action in ("approve", "edit", "reject"):
        body = {"value": "7pm"} if action == "edit" else {}
        assert client.post(f"/launcher/review/proposals/{pid}/{action}", json=body, headers=priya).status_code == 403
    assert client.post("/launcher/review/proposals/approve-all", json={}, headers=ada).status_code in (404, 405)
    assert client.post("/launcher/review/proposals/not-a-uuid/approve", json={}, headers=ada).status_code == 404
    r = client.post(f"/launcher/review/proposals/{pid}/reject", json={}, headers=ada)
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert _ours(client.get("/launcher/review/proposals", headers=ada).json()) == []


def test_review_is_local_mode_only(client, source, model):
    hosted = _bearer(_sign_in(client, "ada")["access_token"])  # no local_tenant fixture: brindlewood is hosted
    assert client.get("/launcher/review/count", headers=hosted).status_code == 404
    assert client.get("/launcher/review/proposals", headers=hosted).status_code == 404


# ── an edited claim says so wherever it is cited (audit of 6769253, item 1) ───────────────────


def _search(client, token: str, query: str) -> list[dict]:
    r = client.post("/v1/search", json={"query": query}, headers=_bearer(token))
    assert r.status_code == 200, r.text
    return r.json()["results"]


def test_an_edited_claim_is_marked_in_search_brain(client, source, model, ada):
    from .test_launcher_local import _brain_token
    pid = _propose(source, model, 6, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                                 "the Leeds dock closes at 6pm on weekdays"))
    r = client.post(f"/launcher/review/proposals/{pid}/edit", json={"value": "7pm"}, headers=ada)
    assert r.status_code == 200, r.text
    claim_id = r.json()["claim_id"]
    with tenant_conn(TENANT) as t:
        row = t.execute("SELECT value, quote, edited_by, original_value FROM claims WHERE id = %s", (claim_id,)).fetchone()
    try:
        # the quote is still the email's words (6pm): the claim records who changed what
        assert row == {"value": "7pm", "quote": "the Leeds dock closes at 6pm on weekdays",
                       "edited_by": "ada", "original_value": "6pm"}
        brain, _ = _brain_token(client, "priya")  # local mode: exactly what Hermes's search_brain calls
        hit = next(h for h in _search(client, brain, "When does the Leeds dock close on weekdays?")
                   if h["claimId"] == claim_id)
        assert hit["content"].endswith("7pm [value edited by Ada L. from the source's wording]"), hit["content"]
        assert hit["editedBy"] == "Ada L." and hit["originalValue"] == "6pm"
    finally:
        with tenant_conn(TENANT) as t:
            remove_approved_claim(t, claim_id)


def test_only_a_changed_value_marks_the_claim_edited(client, source, model, ada):
    """A condition-only correction, or the same value with stray spaces, is applied but not marked: the
    claim's value still matches the source's quote."""
    from app import capture
    from .test_launcher_local import _brain_token
    pid = _propose(source, model, 8, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                                 "the Leeds dock closes at 6pm on weekdays"))
    r = client.post(f"/launcher/review/proposals/{pid}/edit",
                    json={"value": "  6pm ", "condition": "from Monday"}, headers=ada)
    assert r.status_code == 200, r.text
    claim_id = r.json()["claim_id"]
    try:
        with tenant_conn(TENANT) as t:
            row = t.execute("SELECT value, condition, edited_by, original_value FROM claims WHERE id = %s",
                            (claim_id,)).fetchone()
            prop = t.execute("SELECT edited_by, original_value FROM proposals WHERE id = %s", (pid,)).fetchone()
        assert row == {"value": "6pm", "condition": capture._norm_condition("from Monday"),
                       "edited_by": None, "original_value": None}
        assert prop == {"edited_by": None, "original_value": None}
        brain, _ = _brain_token(client, "priya")
        hit = next(h for h in _search(client, brain, "When does the Leeds dock close on weekdays?")
                   if h["claimId"] == claim_id)
        assert "edited" not in hit["content"] and hit["editedBy"] is None
    finally:
        with tenant_conn(TENANT) as t:
            remove_approved_claim(t, claim_id)


def test_an_unedited_approval_carries_no_marker_and_the_edit_fields_are_append_only(client, source, model, ada):
    from .test_launcher_local import _brain_token
    import psycopg
    pid = _propose(source, model, 7, DOCK, claim("leeds dock", "weekday closing time", "6pm",
                                                 "the Leeds dock closes at 6pm on weekdays"))
    # an "edit" that changes nothing is an ordinary approval
    r = client.post(f"/launcher/review/proposals/{pid}/edit", json={"value": "6pm"}, headers=ada)
    claim_id = r.json()["claim_id"]
    try:
        brain, _ = _brain_token(client, "priya")
        hit = next(h for h in _search(client, brain, "When does the Leeds dock close on weekdays?")
                   if h["claimId"] == claim_id)
        assert "edited" not in hit["content"] and hit["editedBy"] is None and hit["originalValue"] is None
        from app.tenants.admin import admin_tenant_conn
        with admin_tenant_conn(TENANT, vector=False) as a, pytest.raises(psycopg.errors.RaiseException):
            a.execute("UPDATE claims SET edited_by = 'ada', original_value = '5pm' WHERE id = %s", (claim_id,))
    finally:
        with tenant_conn(TENANT) as t:
            remove_approved_claim(t, claim_id)
