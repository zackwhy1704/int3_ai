"""M5 phase 0, ingest core (docs/M5_M365_INGEST_DESIGN.md §1.2, §3.3, §3.5, §3.7). Real Postgres, in the
tools container: scripts/run-tests.sh backend

Invariants proven here:
  - the INGEST role can add items and proposals but can NOT write claims, documents or chunks (Postgres
    refuses), cannot open another tenant's database, and can delete nothing but its own ingest_items
    (retention runs as this role)
  - the quarantine rules: NRIC/FIN with checksum (M-series on the pattern), card numbers with Luhn, and
    the credential / pay / HR-medical / bulk-personal patterns; an ordinary business fact passes
  - accept(): a rules hit is stored `quarantined` with its category and NO text or subject (a DB CHECK
    enforces it too); a clean item is stored `pending` with its text expiring after INGEST_TEXT_DAYS; a
    repeat of the same message changes nothing; the audit never holds content
  - ingest-expire nulls expired text and deletes old non-proposal metadata
  - cancel-tenant revokes the sources, withdraws pending proposals from items and deletes every item
  - ingest-stats prints counts by outcome and category for one tenant and never a row's content
"""

from __future__ import annotations

import datetime as dt

import psycopg
import pytest

from app import config
from app.db import control_conn, ingest_password, ingest_role, tenant_conn
from app.ingest import rules, store
from app.launcher import admin
from app.tenants.admin import admin_conn, admin_tenant_conn, apply_ingest_grants

TENANT = "brindlewood"
SOURCE = "ops-forward"
SCOPE = "operations"
FACT = "Hi team, from Monday the Leeds dock closes at 6pm on weekdays. Please plan collections before then."


def _ing(dbname: str = "t_brindlewood", tenant: str = TENANT):
    return psycopg.connect(host=config.DB_HOST, port=config.DB_PORT, dbname=dbname, user=ingest_role(tenant),
                           password=ingest_password(tenant), autocommit=True)


@pytest.fixture()
def source(client, capsys):
    admin.main(["ingest-add-source", "--tenant", TENANT, "--id", SOURCE, "--scope", SCOPE, "--cap", "5"])
    capsys.readouterr()
    with control_conn() as c:
        row = store.source(c, SOURCE)
    yield row
    with admin_conn(config.CONTROL_DB) as c:
        c.execute("DELETE FROM ingest_sources WHERE id = %s", (SOURCE,))
        c.execute("DELETE FROM ingest_audit WHERE source_id = %s OR (tenant_id = %s AND action = 'purged')",
                  (SOURCE, TENANT))
        c.execute("UPDATE tenants SET cancelled_at = NULL WHERE id = %s", (TENANT,))
    with admin_tenant_conn(TENANT, vector=False) as t:
        t.execute("DELETE FROM proposal_sources")
        t.execute("DELETE FROM proposals WHERE proposer_user_id = %s", (f"src-{SOURCE}",))
        t.execute("DELETE FROM ingest_items")


# ── the ingest role ─────────────────────────────────────────────────────────────


@pytest.fixture()
def current_grants(client):
    """Apply the ingest grants exactly as the code under test writes them (migrate runs them only once per
    schema version, so a change to apply_ingest_grants must not hide behind an already-migrated DB)."""
    with admin_tenant_conn(TENANT, vector=False) as t:
        apply_ingest_grants(t, TENANT)


def test_the_ingest_role_cannot_write_claims_documents_or_chunks(client, current_grants, source):
    """Ingestion only ever proposes: Postgres itself refuses every content write by the ingest role."""
    with _ing() as conn:
        for stmt in (
            "INSERT INTO claims (subject, attribute, value, quote, valid_from, source_chunk_id, scope_id)"
            " VALUES ('dock', 'closing time', '6pm', 'q', '2026-12-04', 1, 'operations')",
            "UPDATE claims SET superseded_by = NULL",
            "DELETE FROM claims",
            "INSERT INTO documents (id, scope_id, title, source, owner, effective_date, body)"
            " VALUES ('x', 'operations', 'x', 'x', 'x', '2026-12-04', 'x')",
            "INSERT INTO chunks (document_id, scope_id, ord, text, embedding) SELECT document_id, scope_id, 99,"
            " 'x', embedding FROM chunks LIMIT 1",
            "UPDATE proposals SET status = 'approved'",
            "DELETE FROM proposals",
            "INSERT INTO users (id, name, title, email) VALUES ('x', 'x', 'x', 'x@x.invalid')",
            "INSERT INTO memberships VALUES ('ada', 'finance')",
            "CREATE TABLE sneaky (id int)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(stmt)
        def priv(tbl, p):
            return conn.execute("SELECT has_table_privilege(current_user, %s, %s)", (tbl, p)).fetchone()[0]
        assert not any(priv(t, p) for t in ("claims", "documents", "chunks")
                       for p in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"))
        assert priv("ingest_items", "INSERT") and priv("proposals", "INSERT") and priv("proposal_sources", "INSERT")
        assert not priv("proposals", "UPDATE") and priv("ingest_items", "DELETE")  # retention only
        assert conn.execute("SELECT has_function_privilege(current_user,"
                            " 'approve_workflow_proposal(uuid,text,boolean,vector)', 'EXECUTE')").fetchone()[0] is False


@pytest.mark.parametrize("dbname", ["t_hollowmere", "t_brindlewood_labs", "control", "postgres"])
def test_the_ingest_role_cannot_open_other_databases(client, dbname):
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        _ing(dbname)


# ── the quarantine rules ────────────────────────────────────────────────────────


@pytest.mark.parametrize("text, category", [
    ("Her NRIC is S1234567D, please update the record.", "national_id"),        # valid S checksum
    ("FIN G1234567X on the work pass.", "national_id"),                          # valid G checksum
    ("New M-series FIN M1234567K arrived.", "national_id"),                       # M: pattern alone
    ("Card 4111 1111 1111 1111 exp 12/29", "payment_card"),
    ("Card no. 5500-0000-0000-0004", "payment_card"),
    ("The wifi password: Brindle2026!", "credential"),
    ("Your OTP is 482913", "credential"),
    # built from parts so this file never looks like a leaked key to a secret scanner
    ("-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow", "credential"),
    ("key " + "sk-" + "ant-" + "api03-" + "A" * 24 + " for the test", "credential"),
    ("Marcus's salary goes to S$6,200 from January.", "pay"),
    ("Bonus this year is 3 months, about SGD 18,000.", "pay"),
    ("Priya is on medical leave until Friday.", "hr_medical"),
    ("He handed in his resignation today.", "hr_medical"),
    ("Out on MC tomorrow.", "hr_medical"),
    (", ".join(f"p{i}@example.com" for i in range(12)), "bulk_personal"),
])
def test_sensitive_text_is_caught(text, category):
    assert rules.check(text) == category


@pytest.mark.parametrize("text", [
    FACT,
    "Order S1234567A was shipped",                 # NRIC-shaped, wrong checksum: a product code
    "Ticket 4111 1111 1111 1112 escalated",         # card-shaped, fails Luhn
    "The bonus pallet goes to bay 4",               # pay word without an amount
    "Price is now S$12.50 per carton",              # an amount without a pay word
    "The termination fee for the dock lease is in the contract",  # 'termination' is an HR word: see below
    "Call the depot on 6123 4567",
])
def test_ordinary_text_passes_or_is_flagged_conservatively(text):
    cat = rules.check(text)
    if "termination" in text:
        assert cat == "hr_medical"  # conservative on purpose: a false positive costs a proposal, not a leak
    else:
        assert cat is None, cat


def test_nric_checksums():
    assert rules.nric_valid("S", "1234567", "D") and rules.nric_valid("T", "1234567", "J")
    assert rules.nric_valid("F", "1234567", "N") and rules.nric_valid("G", "1234567", "X")
    assert not rules.nric_valid("S", "1234567", "A")


# ── accept / expire / purge ─────────────────────────────────────────────────────


def _items() -> list[dict]:
    with tenant_conn(TENANT) as t:
        return t.execute("SELECT * FROM ingest_items ORDER BY id").fetchall()


def _audit() -> list[dict]:
    with control_conn() as c:
        return c.execute("SELECT * FROM ingest_audit WHERE source_id = %s ORDER BY id", (SOURCE,)).fetchall()


def test_a_sensitive_item_is_quarantined_with_no_text_and_a_clean_one_is_kept_briefly(source):
    q = store.accept(source, external_id="<m1@example.test>", subject="Payroll",
                     body="Marcus's salary goes to S$6,200 from January.")
    ok = store.accept(source, external_id="<m2@example.test>", subject="Leeds dock hours", body=FACT)
    assert q["status"] == "quarantined" and q["reason"] == "pay"
    assert ok["status"] == "pending" and ok["reason"] is None
    quarantined, kept = _items()
    assert quarantined["status"] == "quarantined" and quarantined["text"] is None and quarantined["subject"] is None
    assert quarantined["reason"] == "pay"
    assert kept["text"] == FACT and kept["subject"] == "Leeds dock hours"
    left = kept["expires_at"] - dt.datetime.now(dt.timezone.utc)
    assert dt.timedelta(days=config.INGEST_TEXT_DAYS - 1) < left <= dt.timedelta(days=config.INGEST_TEXT_DAYS)
    # the message id is stored hashed, never as given
    assert all("example.test" not in (i["external_hash"] or "") for i in _items())
    # the same message again: nothing changes
    assert store.accept(source, external_id="<m2@example.test>", body=FACT)["status"] == "seen"
    assert len(_items()) == 2
    # the audit has outcomes and categories, never content
    audit = _audit()
    assert [a["action"] for a in audit] == ["quarantined", "accepted"] and audit[0]["detail"] == "pay"
    assert not any("6,200" in str(v) or "Leeds" in str(v) for a in audit for v in a.values())


def test_the_database_refuses_a_quarantined_item_with_text(source):
    with _ing() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO ingest_items (source_id, external_hash, received_at, text, status, reason,"
                     " expires_at) VALUES (%s, 'h', now(), 'secret', 'quarantined', 'pay', now())", (SOURCE,))


def test_a_paused_or_revoked_source_accepts_nothing(source):
    assert store.accept({**source, "state": "paused"}, external_id="<m3@x>", body=FACT)["status"] == "source_paused"
    assert _items() == []


def test_expire_nulls_old_text_and_deletes_old_metadata(source, capsys, monkeypatch):
    store.accept(source, external_id="<old@x>", body=FACT)
    store.accept(source, external_id="<q@x>", body="password: hunter2")
    with admin_tenant_conn(TENANT, vector=False) as t:
        t.execute("UPDATE ingest_items SET expires_at = now() - interval '1 day' WHERE status = 'pending'")
        t.execute("UPDATE ingest_items SET created_at = now() - make_interval(days => %s)"
                  " WHERE status = 'quarantined'", (config.INGEST_META_DAYS + 1,))
    # from here on, the brain's own roles only (as on the VM): any operator connection would exit
    import app.tenants.admin as tenants_admin
    monkeypatch.setattr(tenants_admin, "ADMIN_USER", "")
    admin.main(["ingest-expire"])
    assert "1 item text(s) expired, 1 old item record(s) deleted" in capsys.readouterr().out
    (left,) = _items()
    assert left["status"] == "pending" and left["text"] is None and left["subject"] is None


def test_cancel_purges_ingestion_at_once(source, capsys):
    store.accept(source, external_id="<a@x>", body=FACT)
    store.accept(source, external_id="<b@x>", body="password: hunter2")
    (item,) = [i for i in _items() if i["status"] == "pending"]
    with admin_tenant_conn(TENANT, vector=False) as t:  # a pending proposal that came from the item
        pid = t.execute(
            "INSERT INTO proposals (scope_id, subject, attribute, value, quote, proposer_user_id)"
            " VALUES (%s, 'leeds dock', 'weekday closing time', '6pm', 'closes at 6pm', %s) RETURNING id",
            (SCOPE, f"src-{SOURCE}")).fetchone()["id"]
        t.execute("INSERT INTO proposal_sources VALUES (%s, %s, 'Email: forwarded')", (pid, item["id"]))
    admin.main(["cancel-tenant", "--tenant", TENANT])
    out = capsys.readouterr().out
    assert "ingestion: 1 source(s) revoked, 1 pending proposal(s) withdrawn, 2 item(s) deleted" in out
    assert _items() == []
    with tenant_conn(TENANT) as t:
        assert t.execute("SELECT status FROM proposals WHERE id = %s", (pid,)).fetchone()["status"] == "withdrawn"
    with control_conn() as c:
        assert store.source(c, SOURCE)["state"] == "revoked"
    assert store.accept(store.source(control_conn(), SOURCE), external_id="<c@x>", body=FACT)["status"] \
        == "source_revoked"


def test_the_placeholder_proposer_cannot_sign_in(source):
    with tenant_conn(TENANT) as t:
        u = t.execute("SELECT active, email FROM users WHERE id = %s", (f"src-{SOURCE}",)).fetchone()
    assert u["active"] is False and u["email"].endswith("@ingest.invalid")
    with control_conn() as c:
        assert c.execute("SELECT 1 FROM identities WHERE email = %s", (u["email"],)).fetchone() is None


def test_audit_retention_deletes_only_old_rows_and_never_under_30_days(client):
    with admin_conn(config.CONTROL_DB) as c:
        c.execute("INSERT INTO ingest_audit (at, source_id, action) VALUES"
                  " (now() - interval '400 days', 'retention-test', 'accepted'),"
                  " (now() - interval '10 days', 'retention-test', 'accepted')")
    try:
        with control_conn() as c:  # the runtime role: EXECUTE on the function, no DELETE on the table
            assert c.execute("SELECT has_table_privilege(current_user, 'ingest_audit', 'DELETE') AS d").fetchone()["d"] is False
            c.execute("SELECT expire_ingest_audit(0)")  # asks for 0 days: the floor keeps the last 30
            left = c.execute("SELECT at > now() - interval '30 days' AS recent FROM ingest_audit"
                             " WHERE source_id = 'retention-test'").fetchall()
        assert left == [{"recent": True}]
    finally:
        with admin_conn(config.CONTROL_DB) as c:
            c.execute("DELETE FROM ingest_audit WHERE source_id = 'retention-test'")


def test_ingest_stats_prints_counts_by_outcome_and_category_and_no_content(source, capsys):
    store.accept(source, external_id="<s1@x>", body=FACT)
    store.accept(source, external_id="<s2@x>", body="Her NRIC is S1234567D, please file it.")
    store.accept(source, external_id="<s3@x>", body="password: hunter2")
    leak = "Priya salary 9000 SGD"
    with admin_conn(config.CONTROL_DB) as c:
        for tenant, action, detail, at in [
            (TENANT, "sensitive", "hr_medical", "now()"),
            (TENANT, "sensitive", leak, "now()"),                          # not a label: printed as 'other'
            (TENANT, "dropped", "dkim_fail", "now()"),
            (TENANT, "error", "gave up after 5 attempts: OperationalError", "now()"),
            ("hollowmere", "quarantined", "pay", "now()"),                # another tenant: not counted
            (TENANT, "quarantined", "pay", "now() - interval '30 days'"),  # outside the window
        ]:
            c.execute(f"INSERT INTO ingest_audit (at, tenant_id, source_id, action, detail)"
                      f" VALUES ({at}, %s, %s, %s, %s)", (tenant, SOURCE, action, detail))
    capsys.readouterr()
    admin.main(["ingest-stats", "--tenant", TENANT, "--days", "7"])
    out = capsys.readouterr().out
    head = out.split("  not attributable")[0]
    assert head.splitlines()[1:] == [
        "  accepted: 1",
        "  dropped: 1",
        "      dkim_fail: 1",
        "  error: 1",
        "      OperationalError: 1",
        "  quarantined: 2",
        "      credential: 1",
        "      national_id: 1",
        "  sensitive: 2",
        "      hr_medical: 1",
        "      other: 1",
        "  model tokens: 0 in, 0 out",
    ], out
    for secret in (leak, "9000", "S1234567D", "hunter2", "Leeds", "pay:"):
        assert secret not in out
    with pytest.raises(SystemExit):
        admin.main(["ingest-stats", "--tenant", "no-such-tenant"])
