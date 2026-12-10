"""Versioned schema migrations, recorded per database in schema_migrations and
applied idempotently by app.tenants.admin.migrate
(CLI: `python -m app.tenants.admin migrate`).

Phase 2 capture is tenant-version 1: the proposals table, the workflow authority,
the allow_self_approval flag, the SECURITY DEFINER approve function, and the
capture grant posture (writer role owns the function; runtime has EXECUTE only).
A migration re-applies the current schema + capture grants idempotently and
records the version — so a PRE-Phase-2 tenant DB gains everything, and a current
one is a no-op. The control DB has no Phase 2 change (proposals live per tenant);
it only gets the schema_migrations bookkeeping.
"""

# v1: capture schema + the SECURITY DEFINER write path.
# v2: REVOKE EXECUTE on the capture functions FROM PUBLIC (default-deny execute).
# v3: users.is_admin (launcher: admin-only usage + BYOK link).
# v4: user_memories (local mode M2: hosted per-employee memory).
# v5: user_memories.kind (fact | preference).
# v6: M5 ingestion: ingest_items, proposal_sources, proposals 'withdrawn' + edit columns, the ingest role.
# v7: claims.edited_by / original_value (an owner's edit is marked on the claim and in search).
# v8: the ingest role may DELETE ingest_items (retention runs as the brain's own roles, not an operator).
TENANT_VERSION = 8
# v2: launcher tables (invites, devices, tokens, user_backends, hermes_compat). Applied by
# admin.init(), which re-runs control_schema.sql idempotently.
# v3: tenants.cancelled_at + memory_audit (local mode M2).
# v4: brain_audit.outcome allows 'not_found' (the audit row is written after the handler).
# v5: hermes_compat.local_state (a local-mode verdict per release, separate from the hosted `state`).
# v6: launcher_posture.package_version and brain_audit.validated (local-mode citations).
# v7: M5 ingestion: ingest_sources and ingest_audit.
# v8: ingest_mail_failures (retry a forward whose handling raised, up to INGEST_MAX_ATTEMPTS).
# v9: expire_ingest_audit(days), the audit retention the runtime role may EXECUTE (no DELETE grant).
# v10: M6 sign-in: launcher_devices.method (+ signin tables, tenants.signin_methods, below).
CONTROL_VERSION = 10


def ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version int PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )


def current(conn) -> int:
    ensure_table(conn)
    return conn.execute("SELECT coalesce(max(version), 0) AS v FROM schema_migrations").fetchone()["v"]


def record(conn, version: int) -> None:
    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT DO NOTHING", (version,))
