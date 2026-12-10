"""Operator commands. Run with Postgres superuser credentials, never from the API process.

    python -m app.tenants.admin init
    python -m app.tenants.admin provision --id acme --name "Acme Pte Ltd" \
        --admin-email ops@acme.example [--admin-name "Ops"] \
        [--google-domain acme.example] [--ms-tenant-id <guid>] [--seed seed/acme]
    python -m app.tenants.admin configure --id acme [--google-domain D | --no-google-domain] \
        [--ms-tenant-id G | --no-ms-tenant-id]

Isolation is enforced by Postgres:
- CONNECT on every database is revoked from PUBLIC. The control database accepts only
  app_control; each tenant database accepts only its own role t_<id>.
- Tenant roles own nothing. They get SELECT on content tables and write access only to
  the answer cache. The claims table is not writable at all by the runtime role, on top
  of the append-only trigger.
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg

from psycopg import sql
from psycopg.rows import dict_row

from .. import config, migrations, seed
from ..db import ingest_password, ingest_role, tenant_db_name, tenant_password

ADMIN_USER = os.environ.get("ADMIN_DB_USER", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_DB_PASSWORD", "")
APP_DIR = Path(__file__).resolve().parent.parent


def admin_conn(dbname: str) -> psycopg.Connection:
    if not ADMIN_USER:
        sys.exit(
            "ADMIN_DB_USER / ADMIN_DB_PASSWORD are not set: run this in the tools container"
        )
    conn = psycopg.connect(
        host=config.DB_HOST,
        port=config.DB_PORT,
        dbname=dbname,
        user=ADMIN_USER,
        password=ADMIN_PASSWORD,
        row_factory=dict_row,
        autocommit=True,
    )
    return conn


def admin_tenant_conn(tenant_id: str, vector: bool = True) -> psycopg.Connection:
    from pgvector.psycopg import register_vector

    conn = admin_conn(tenant_db_name(tenant_id))
    if vector:
        register_vector(conn)
    return conn


def role_exists(conn, role: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        is not None
    )


def init() -> None:
    """Create the control-plane role and schema. Idempotent."""
    with admin_conn(config.CONTROL_DB) as conn:
        if not role_exists(conn, config.CONTROL_ROLE):
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(config.CONTROL_ROLE),
                    sql.Literal(config.CONTROL_PASSWORD),
                )
            )
        else:
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(config.CONTROL_ROLE),
                    sql.Literal(config.CONTROL_PASSWORD),
                )
            )
        for db in ("postgres", config.CONTROL_DB):
            conn.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(db)
                )
            )
        conn.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(config.CONTROL_DB), sql.Identifier(config.CONTROL_ROLE)
            )
        )
        conn.execute((APP_DIR / "control_schema.sql").read_text())
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.execute(
            sql.SQL("""
            GRANT USAGE ON SCHEMA public TO {r};
            GRANT SELECT ON tenants TO {r};
            GRANT SELECT ON identities TO {r};
            GRANT UPDATE (google_sub, ms_subject) ON identities TO {r};
            GRANT SELECT, INSERT, UPDATE, DELETE ON login_attempts, sessions TO {r};
            GRANT SELECT, INSERT, UPDATE, DELETE ON service_tokens TO {r};
            GRANT SELECT, INSERT ON retrievals TO {r};
            GRANT SELECT ON user_backends, hermes_compat, hermes_desktop_builds TO {r};
            GRANT SELECT ON launcher_invites TO {r};
            GRANT UPDATE (used_at) ON launcher_invites TO {r};
            GRANT SELECT, INSERT ON launcher_devices, launcher_tokens TO {r};
            GRANT UPDATE (last_seen, revoked_at) ON launcher_devices TO {r};
            GRANT UPDATE (used_at, revoked_at) ON launcher_tokens TO {r};
            GRANT SELECT, INSERT, UPDATE ON launcher_posture TO {r};
            GRANT SELECT, INSERT ON brain_audit TO {r};
            GRANT SELECT, INSERT ON memory_audit TO {r};
            GRANT USAGE ON SEQUENCE memory_audit_id_seq TO {r};
            GRANT USAGE ON SEQUENCE brain_audit_id_seq TO {r};
            GRANT EXECUTE ON FUNCTION create_key_link(text, text, text, numeric, text) TO {r};
            GRANT SELECT ON ingest_sources TO {r};
            GRANT SELECT, INSERT ON ingest_audit TO {r};
            GRANT USAGE ON SEQUENCE ingest_audit_id_seq TO {r};
            GRANT SELECT, INSERT, UPDATE, DELETE ON ingest_mail_failures TO {r};
            GRANT EXECUTE ON FUNCTION expire_ingest_audit(int) TO {r};
            GRANT SELECT, INSERT, UPDATE ON signin_challenges TO {r};
            GRANT SELECT, INSERT ON signin_audit TO {r};
            GRANT USAGE ON SEQUENCE signin_audit_id_seq TO {r};
            GRANT EXECUTE ON FUNCTION expire_signin(int) TO {r};
        """).format(r=sql.Identifier(config.CONTROL_ROLE))
        )
        # key_writer OWNS the SECURITY DEFINER key functions (consume_key_link,
        # record_key_link_failure, create_key_link), so their bodies run with ITS privileges.
        # After the REVOKE ... FROM PUBLIC above it needs schema USAGE or none of their tables
        # resolve ("relation does not exist"). NOLOGIN: nobody can connect as it.
        conn.execute("GRANT USAGE ON SCHEMA public TO key_writer")

        # Least-privilege gateway role: SELECT on service_tokens (verify tokens)
        # and tenant_providers (routing/keys), plus SELECT/INSERT/UPDATE on the
        # tenant_usage counter ALONE (item e: durable daily cap). No write on
        # service_tokens or tenant_providers, no sessions, no identities, no
        # DELETE anywhere. A compromised gateway can inflate a usage row but
        # cannot mint a token, read a session, or rewrite a key/allowlist — the
        # boot self-check (service_auth.assert_least_privilege) refuses to start
        # if the role can mutate either sensitive table. Created only when a
        # password is configured.
        if config.GATEWAY_DB_PASSWORD:
            gw = sql.Identifier(config.GATEWAY_DB_ROLE)
            if not role_exists(conn, config.GATEWAY_DB_ROLE):
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        gw, sql.Literal(config.GATEWAY_DB_PASSWORD)
                    )
                )
            else:
                conn.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        gw, sql.Literal(config.GATEWAY_DB_PASSWORD)
                    )
                )
            # Grant the minimal set below. The REVOKE ALL ... FROM gw first
            # strips grants made TO gateway_auth itself (a fix-forward if a prior
            # run over-granted) — it does NOT touch PUBLIC grants. That is
            # acceptable here because this control DB already revokes ALL on the
            # schema from PUBLIC (line ~98) and never grants table privileges to
            # PUBLIC, so PUBLIC confers nothing. The exhaustive has_table_privilege
            # test (test_gateway_db_role.py) is what actually guarantees the role
            # holds exactly these privileges (SELECT on service_tokens +
            # tenant_providers; SELECT/INSERT/UPDATE on tenant_usage) and nothing
            # else, PUBLIC included.
            conn.execute(
                sql.SQL("""
                GRANT CONNECT ON DATABASE {db} TO {g};
                GRANT USAGE ON SCHEMA public TO {g};
                REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {g};
                GRANT SELECT ON service_tokens TO {g};
                GRANT SELECT ON tenant_providers TO {g};
                GRANT SELECT, INSERT, UPDATE ON tenant_usage TO {g};
            """).format(db=sql.Identifier(config.CONTROL_DB), g=gw)
            )
        # Encrypt-only key-intake role (Phase 2b): the internet-facing intake connects as this.
        # It may ONLY SELECT non-secret link/provider columns (never key_ciphertext) and EXECUTE
        # the two SECURITY DEFINER functions — it cannot write tenant_providers/key_entry_links
        # directly, cannot read any key, and holds no KEK/private key (keyvault v2). Password from
        # KEY_INTAKE_DB_PASSWORD; absent -> role not provisioned (intake disabled).
        if getattr(config, "KEY_INTAKE_DB_PASSWORD", None):
            ki = sql.Identifier(getattr(config, "KEY_INTAKE_DB_ROLE", "key_intake"))
            if not role_exists(conn, getattr(config, "KEY_INTAKE_DB_ROLE", "key_intake")):
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ki, sql.Literal(config.KEY_INTAKE_DB_PASSWORD)))
            else:
                conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(ki, sql.Literal(config.KEY_INTAKE_DB_PASSWORD)))
            conn.execute(
                sql.SQL("""
                GRANT CONNECT ON DATABASE {db} TO {k};
                GRANT USAGE ON SCHEMA public TO {k};
                REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {k};
                GRANT SELECT (token_hash, tenant_id, provider, expires_at, used_at, fail_count) ON key_entry_links TO {k};
                GRANT SELECT (tenant_id, provider, base_url, key_owner) ON tenant_providers TO {k};
                GRANT EXECUTE ON FUNCTION consume_key_link(text, text, text) TO {k};
                GRANT EXECUTE ON FUNCTION record_key_link_failure(text) TO {k};
            """).format(db=sql.Identifier(config.CONTROL_DB), k=ki)
            )
    with admin_conn(config.CONTROL_DB) as conn:
        migrations.ensure_table(conn)
        migrations.record(conn, migrations.CONTROL_VERSION)
    print("control plane ready")


def _grant_tenant_base(tconn, db: str) -> None:
    """Base runtime grants: read content, write answer_cache + proposals. The
    runtime role has NO direct write on documents/chunks/claims — those go through
    the SECURITY DEFINER function (see apply_capture_grants)."""
    tconn.execute(
        sql.SQL("""
        GRANT USAGE ON SCHEMA public TO {r};
        GRANT SELECT ON users, scopes, memberships, documents, chunks, claims TO {r};
        GRANT SELECT, INSERT, UPDATE ON answer_cache TO {r};
        GRANT SELECT, INSERT, UPDATE ON proposals TO {r};
        GRANT SELECT, INSERT, DELETE ON user_memories TO {r};
        GRANT USAGE ON SEQUENCE user_memories_id_seq TO {r};
        GRANT SELECT ON ingest_items, proposal_sources TO {r};
    """).format(r=sql.Identifier(db))
    )


def apply_ingest_grants(tconn, tenant_id: str) -> None:
    """The INGEST role (<db>_ing, M5): a LOGIN role for the ingestion worker. It may read what extraction
    and de-duplication need, add ingested items, and add PROPOSALS with their source links. It holds no
    write on claims, documents or chunks, so ingestion can only ever propose; a scope owner approves
    through approve_workflow_proposal as for any proposal. REVOKE first so a re-run fixes any drift."""
    db, ing = tenant_db_name(tenant_id), ingest_role(tenant_id)
    if not role_exists(tconn, ing):
        tconn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(ing), sql.Literal(ingest_password(tenant_id))))
    else:
        tconn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(ing), sql.Literal(ingest_password(tenant_id))))
    tconn.execute(
        sql.SQL("""
        GRANT CONNECT ON DATABASE {db} TO {i};
        GRANT USAGE ON SCHEMA public TO {i};
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {i};
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {i};
        GRANT SELECT ON users, scopes, memberships, documents, chunks, claims, proposals TO {i};
        -- DELETE: the retention (store.expire) and nothing else deletes items; never claims
        GRANT SELECT, INSERT, UPDATE, DELETE ON ingest_items TO {i};
        GRANT USAGE ON SEQUENCE ingest_items_id_seq TO {i};
        GRANT INSERT ON proposals TO {i};
        GRANT SELECT, INSERT ON proposal_sources TO {i};
        GRANT EXECUTE ON FUNCTION {cs} TO {i};
    """).format(db=sql.Identifier(db), i=sql.Identifier(ing), cs=sql.SQL(_CS))
    )


_FN = "approve_workflow_proposal(uuid, text, boolean, vector)"
_CS = "capture_statement(text, text, text, text)"


def apply_capture_grants(tconn, db: str) -> None:
    """Narrow the capture write path: a dedicated NOLOGIN writer role (<db>_wr)
    owns the SECURITY DEFINER approve function and holds the content writes; the
    runtime role only EXECUTEs the function and cannot write documents/chunks/
    claims directly (REVOKE handles DBs that had the earlier broad grant)."""
    wr = f"{db}_wr"
    if not role_exists(tconn, wr):
        tconn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(wr)))
    tconn.execute(
        sql.SQL("""
        GRANT USAGE ON SCHEMA public TO {wr};
        GRANT SELECT ON scopes, users, documents, chunks, claims, proposals TO {wr};
        GRANT INSERT ON documents TO {wr};
        GRANT INSERT ON chunks TO {wr};
        GRANT INSERT, UPDATE ON claims TO {wr};
        GRANT UPDATE ON proposals TO {wr};
        GRANT USAGE ON SEQUENCE chunks_id_seq, claims_id_seq TO {wr};
        ALTER FUNCTION {fn} OWNER TO {wr};
        -- EXECUTE is default-DENY: revoke PUBLIC, grant only the roles that need it.
        REVOKE EXECUTE ON FUNCTION {fn} FROM PUBLIC;
        REVOKE EXECUTE ON FUNCTION {cs} FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {fn} TO {r};
        GRANT EXECUTE ON FUNCTION {cs} TO {r};
        GRANT EXECUTE ON FUNCTION {cs} TO {wr};
        REVOKE INSERT ON documents FROM {r};
        REVOKE INSERT ON chunks FROM {r};
        REVOKE INSERT, UPDATE ON claims FROM {r};
        REVOKE USAGE ON SEQUENCE chunks_id_seq, claims_id_seq FROM {r};
    """).format(wr=sql.Identifier(wr), r=sql.Identifier(db), fn=sql.SQL(_FN), cs=sql.SQL(_CS))
    )


def _bring_tenant_current(tconn, db: str) -> None:
    """Apply the current schema + grant posture idempotently and record the tenant
    migration version. Used by provision (fresh DB) and migrate (existing DB)."""
    tconn.execute((APP_DIR / "schema.sql").read_text())
    tconn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    _grant_tenant_base(tconn, db)
    apply_capture_grants(tconn, db)
    apply_ingest_grants(tconn, db.removeprefix("t_"))
    migrations.ensure_table(tconn)
    migrations.record(tconn, migrations.TENANT_VERSION)


def migrate() -> None:
    """Apply pending migrations to the control DB and every tenant DB. Idempotent."""
    with admin_conn(config.CONTROL_DB) as conn:
        at = migrations.current(conn)
        if at < migrations.CONTROL_VERSION:
            # Apply the control schema (idempotent, as init() does) BEFORE recording the version:
            # recording alone would mark e.g. v4 without its brain_audit 'not_found' outcome.
            conn.execute((APP_DIR / "control_schema.sql").read_text())
            migrations.record(conn, migrations.CONTROL_VERSION)
            print(f"migrated control: v{at} -> v{migrations.CONTROL_VERSION}")
        tenant_ids = [r["id"] for r in conn.execute("SELECT id FROM tenants ORDER BY id")]
    for tid in tenant_ids:
        db = tenant_db_name(tid)
        with admin_tenant_conn(tid, vector=False) as tconn:
            at = migrations.current(tconn)
            if at < migrations.TENANT_VERSION:
                _bring_tenant_current(tconn, db)
                print(f"migrated {db}: v{at} -> v{migrations.TENANT_VERSION}")
            else:
                print(f"{db}: already at v{at}")


def provision(
    tenant_id: str,
    name: str,
    admin_email: str | None,
    admin_name: str,
    google_domain: str | None,
    ms_tenant_id: str | None,
    seed_dir: Path | None,
) -> None:
    db = tenant_db_name(tenant_id)
    if not seed_dir and not admin_email:
        sys.exit("--admin-email is required without --seed")
    with admin_conn(config.CONTROL_DB) as control:
        if control.execute(
            "SELECT 1 FROM tenants WHERE id = %s", (tenant_id,)
        ).fetchone():
            sys.exit(f"tenant {tenant_id} already exists")
        if role_exists(control, db):
            sys.exit(f"role {db} already exists")
        control.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(db), sql.Literal(tenant_password(tenant_id))
            )
        )
        control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
    try:
        _provision_database(
            tenant_id,
            name,
            admin_email,
            admin_name,
            google_domain,
            ms_tenant_id,
            seed_dir,
        )
    except BaseException:
        # Leave nothing half-made: no tenant row, no database, no role.
        with admin_conn(config.CONTROL_DB) as control:
            control.execute("DELETE FROM identities WHERE tenant_id = %s", (tenant_id,))
            control.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
            control.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(db)
                )
            )
            control.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(f"{db}_wr"))
            )
            control.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(f"{db}_ing"))
            )
            control.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(db))
            )
        raise


def _provision_database(
    tenant_id, name, admin_email, admin_name, google_domain, ms_tenant_id, seed_dir
) -> None:
    db = tenant_db_name(tenant_id)
    with admin_conn(config.CONTROL_DB) as control:
        control.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db))
        )
        control.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(db), sql.Identifier(db)
            )
        )

    with admin_tenant_conn(tenant_id, vector=False) as tconn:
        _bring_tenant_current(tconn, db)

    with admin_tenant_conn(tenant_id) as tconn:
        if seed_dir:
            seed.load_documents(tconn, seed_dir)
            seed.load_claims(tconn, seed_dir)
        else:
            tconn.execute(
                "INSERT INTO users (id, name, title, email, is_admin)"
                " VALUES ('admin', %s, 'Admin', %s, true)",
                (admin_name, admin_email.lower()),
            )
            tconn.execute(
                "INSERT INTO scopes VALUES ('company-wide', 'Company-wide', 'everyone',"
                " 'Shared with everyone in the company.', 'admin')"
            )
            tconn.execute("INSERT INTO memberships VALUES ('admin', 'company-wide')")
        users = tconn.execute("SELECT id, email FROM users").fetchall()

    with admin_conn(config.CONTROL_DB) as control:
        control.execute(
            "INSERT INTO tenants (id, name, google_domain, ms_tenant_id)"
            " VALUES (%s, %s, %s, %s)",
            (tenant_id, name, google_domain, ms_tenant_id),
        )
        for u in users:
            control.execute(
                "INSERT INTO identities (email, tenant_id, user_id) VALUES (%s, %s, %s)",
                (u["email"], tenant_id, u["id"]),
            )
    print(f"tenant {tenant_id} provisioned: database {db}, {len(users)} user(s)")


def configure(tenant_id: str, google_domain, ms_tenant_id) -> None:
    """Set sign-in policy. `...` means leave unchanged; None clears it."""
    with admin_conn(config.CONTROL_DB) as control:
        if google_domain is not ...:
            control.execute(
                "UPDATE tenants SET google_domain = %s WHERE id = %s",
                (google_domain, tenant_id),
            )
        if ms_tenant_id is not ...:
            control.execute(
                "UPDATE tenants SET ms_tenant_id = %s WHERE id = %s",
                (ms_tenant_id, tenant_id),
            )
        print(
            control.execute(
                "SELECT * FROM tenants WHERE id = %s", (tenant_id,)
            ).fetchone()
        )


def exists(tenant_id: str) -> bool:
    with admin_conn(config.CONTROL_DB) as control:
        return (
            control.execute(
                "SELECT 1 FROM tenants WHERE id = %s", (tenant_id,)
            ).fetchone()
            is not None
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("migrate")
    p = sub.add_parser("provision")
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--admin-email")
    p.add_argument("--admin-name", default="Admin")
    p.add_argument("--google-domain")
    p.add_argument("--ms-tenant-id")
    p.add_argument("--seed", type=Path)
    c = sub.add_parser("configure")
    c.add_argument("--id", required=True)
    c.add_argument("--google-domain", default=...)
    c.add_argument("--no-google-domain", action="store_true")
    c.add_argument("--ms-tenant-id", default=...)
    c.add_argument("--no-ms-tenant-id", action="store_true")
    a = ap.parse_args()
    if a.cmd == "init":
        init()
    elif a.cmd == "migrate":
        migrate()
    elif a.cmd == "provision":
        provision(
            a.id,
            a.name,
            a.admin_email,
            a.admin_name,
            a.google_domain,
            a.ms_tenant_id,
            a.seed,
        )
    else:
        configure(
            a.id,
            None if a.no_google_domain else a.google_domain,
            None if a.no_ms_tenant_id else a.ms_tenant_id,
        )


if __name__ == "__main__":
    main()
