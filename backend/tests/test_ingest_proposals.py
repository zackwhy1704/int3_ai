"""M5 phase 0, proposals from items (docs/M5_M365_INGEST_DESIGN.md §1.2, §6). The model is faked here (the
live extraction runs in the E2E); everything else is real Postgres. Run: scripts/run-tests.sh backend

Invariants proven here:
  - an item becomes PROPOSALS through claims.extract_item, never claims: the claims table is unchanged
  - de-duplication: the same fact as the scope's active claim is dropped; the same pending proposal gets
    the new item as more evidence (one proposal, several sources)
  - a different value for an existing key is proposed with a supersede hint (would_replace) and shows as a
    conflict in the owner's review list (capture.list_proposals)
  - the per-source daily cap stops new proposals for the day
  - the model's sensitive flag quarantines the item and removes its text; no proposal
  - items already quarantined by the rules are never given to the model (zero model calls)
"""

from __future__ import annotations

import pytest

from types import SimpleNamespace

from app import capture, llm
from app.db import control_conn, tenant_conn
from app.ingest import pipeline, store

from .test_ingest_core import SCOPE, SOURCE, TENANT, source  # noqa: F401  (fixture)

DOCK = "From Monday the Leeds dock closes at 6pm on weekdays."
FIRE = "Reminder: fire doors are now checked every Monday and Thursday morning."
FIRE_SAME = "As before, fire doors are checked every Monday morning."


class FakeModel:
    """Stands in for llm.structured: extraction returns `claims` (or a sensitive flag); the supersede judge
    says changed unless the normalised values match. Counts every call."""

    def __init__(self):
        self.calls = 0
        self.claims: list[dict] = []
        self.sensitive: str | None = None

    def __call__(self, system, user, schema, max_tokens=1024, usage=None):
        self.calls += 1
        if usage is not None:
            usage["input_tokens"] = usage.get("input_tokens", 0) + 1000
            usage["output_tokens"] = usage.get("output_tokens", 0) + 100
        props = schema["properties"]
        if "sensitive" in props:
            if self.sensitive:
                return {"claims": [], "sensitive": {"flag": True, "category": self.sensitive}}
            return {"claims": self.claims, "sensitive": {"flag": False, "category": "none"}}
        if "changed" in props:
            a, b = user.split("\n")
            return {"changed": a.split(":", 1)[1].strip().lower() != b.split(":", 1)[1].strip().lower()}
        raise AssertionError("unexpected model call")


@pytest.fixture()
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(llm, "structured", fake)
    return fake


def claim(subject, attribute, value, quote, condition=""):
    return {"subject": subject, "attribute": attribute, "condition": condition, "value": value, "quote": quote}


def _accept(src, n: int, body: str) -> int:
    r = store.accept(src, external_id=f"<msg{n}@example.test>", subject="fwd", body=body)
    assert r["status"] == "pending", r
    return r["item_id"]


def _claims_count() -> int:
    with tenant_conn(TENANT) as t:
        return t.execute("SELECT count(*) AS n FROM claims").fetchone()["n"]


def _item(item_id) -> dict:
    with tenant_conn(TENANT) as t:
        return t.execute("SELECT * FROM ingest_items WHERE id = %s", (item_id,)).fetchone()


def _sources_of(pid) -> list[dict]:
    with tenant_conn(TENANT) as t:
        return t.execute("SELECT item_id, label FROM proposal_sources WHERE proposal_id = %s ORDER BY item_id",
                         (pid,)).fetchall()


def test_a_fact_becomes_a_proposal_never_a_claim(source, model):
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    before = _claims_count()
    item = _accept(source, 1, DOCK)
    r = pipeline.process_item(source, item)
    assert r["status"] == "proposed" and len(r["proposals"]) == 1 and r["proposals"][0]["would_replace"] is None
    assert _claims_count() == before
    with tenant_conn(TENANT) as t:
        p = t.execute("SELECT * FROM proposals WHERE id = %s", (r["proposals"][0]["proposal_id"],)).fetchone()
    assert p["status"] == "pending" and p["proposer_user_id"] == f"src-{SOURCE}" and p["scope_id"] == SCOPE
    assert p["value"] == "6pm" and p["session_label"] == "Email: forwarded"
    assert _sources_of(p["id"]) == [{"item_id": item, "label": "Email: forwarded"}]
    assert _item(item)["status"] == "proposed"
    with control_conn() as c:
        ex = c.execute("SELECT input_tokens, output_tokens FROM ingest_audit WHERE source_id = %s"
                       " AND action = 'extracted'", (SOURCE,)).fetchone()
    assert ex == {"input_tokens": 1000, "output_tokens": 100}


def test_the_forwarding_user_is_named_on_the_proposal(source, model):
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    r = store.accept(source, external_id="<f@x>", body=DOCK, forwarded_by="priya")
    out = pipeline.process_item(source, r["item_id"])
    assert _sources_of(out["proposals"][0]["proposal_id"])[0]["label"] == "Email: forwarded by Priya N."


def test_the_same_fact_as_an_active_claim_is_dropped(source, model):
    model.claims = [claim("fire doors", "check frequency", "every Monday morning", "fire doors are checked every Monday morning")]
    item = _accept(source, 2, FIRE_SAME)
    r = pipeline.process_item(source, item)
    assert r["status"] == "duplicate" and r["proposals"] == []
    assert _item(item)["status"] == "duplicate"


def test_a_changed_value_is_proposed_with_a_supersede_hint_the_owner_sees(source, model, client):
    model.claims = [claim("fire doors", "check frequency", "every Monday and Thursday morning",
                          "fire doors are now checked every Monday and Thursday morning")]
    r = pipeline.process_item(source, _accept(source, 3, FIRE))
    assert r["status"] == "proposed" and r["proposals"][0]["would_replace"] == "every Monday morning"
    with tenant_conn(TENANT) as t:  # the owner's review, as capture sees a principal (conn, user, scopes)
        ada = SimpleNamespace(user_id="ada", conn=t, scopes=[s["scope_id"] for s in t.execute(
            "SELECT scope_id FROM memberships WHERE user_id = 'ada'").fetchall()])
        listed = [p for p in capture.list_proposals(ada, scope=SCOPE) if p["proposer"] == f"src-{SOURCE}"]
    assert listed and listed[0]["conflict"]["existing_value"] == "every Monday morning"


def test_the_same_pending_fact_gets_more_evidence_not_another_proposal(source, model):
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    first_item = _accept(source, 4, DOCK)
    first = pipeline.process_item(source, first_item)
    second_item = _accept(source, 5, "Confirming: " + DOCK)
    model.claims = [claim("leeds dock", "weekday closing time", "6PM ", "the Leeds dock closes at 6pm on weekdays")]
    second = pipeline.process_item(source, second_item)
    assert second["status"] == "merged"
    pid = first["proposals"][0]["proposal_id"]
    assert second["proposals"][0]["proposal_id"] == pid
    assert [s["item_id"] for s in _sources_of(pid)] == [first_item, second_item]
    with tenant_conn(TENANT) as t:
        assert t.execute("SELECT count(*) AS n FROM proposals WHERE proposer_user_id = %s",
                         (f"src-{SOURCE}",)).fetchone()["n"] == 1


def test_the_daily_cap_stops_new_proposals(source, model):
    # the fixture source has a cap of 5
    for n in range(6):
        model.claims = [claim(f"bay {n}", "max pallet height", f"{n + 1} metres", "max pallet height")]
        r = pipeline.process_item(source, _accept(source, 10 + n, f"Bay {n}: max pallet height is {n + 1} metres."))
        assert r["status"] == ("proposed" if n < 5 else "capped"), (n, r)
    with tenant_conn(TENANT) as t:
        assert t.execute("SELECT count(*) AS n FROM proposals WHERE proposer_user_id = %s",
                         (f"src-{SOURCE}",)).fetchone()["n"] == 5


def test_the_models_sensitive_flag_quarantines_and_removes_the_text(source, model):
    model.sensitive = "personal"
    item = _accept(source, 20, "Notes about a colleague's situation that the rules do not recognise.")
    r = pipeline.process_item(source, item)
    assert r == {"status": "quarantined", "reason": "model:personal", "proposals": []}
    row = _item(item)
    assert row["status"] == "quarantined" and row["text"] is None and row["subject"] is None


def test_a_quote_that_is_not_in_the_email_is_dropped(source, model):
    model.claims = [claim("leeds dock", "weekday closing time", "7pm", "the dock closes at 7pm")]
    r = pipeline.process_item(source, _accept(source, 21, DOCK))
    assert r["status"] == "no_claims"


def test_items_quarantined_by_the_rules_never_reach_the_model(source, model):
    store.accept(source, external_id="<nric@x>", body="Her NRIC is S1234567D.")
    store.accept(source, external_id="<pay@x>", body="Her salary is S$5,000.")
    assert pipeline.process_pending(source) == []
    assert model.calls == 0
