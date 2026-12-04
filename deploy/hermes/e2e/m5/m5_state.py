"""Print the M5 E2E state: items (status, reason, whether text is held), proposals from the source, and the
audit (actions per item hash, prefix only). No email text is printed except the proposed statement."""
from app import config
from app.tenants.admin import admin_conn, admin_tenant_conn

with admin_tenant_conn("brindlewood", vector=False) as t:
    print("items:")
    for r in t.execute("SELECT id, status, reason, forwarded_by, text IS NOT NULL AS has_text,"
                       " left(external_hash, 8) AS h FROM ingest_items ORDER BY id"):
        print(f"  #{r['id']} {r['status']:<11} reason={r['reason']} by={r['forwarded_by']} text_held={r['has_text']} hash={r['h']}")
    print("proposals from src-ops-forward:")
    for r in t.execute("SELECT id, status, capture_statement(subject, attribute, condition, value) AS s, session_label,"
                       " decided_by FROM proposals WHERE proposer_user_id = 'src-ops-forward' ORDER BY created_at"):
        print(f"  {r['id']} {r['status']} [{r['session_label']}] {r['s']} decided_by={r['decided_by']}")
    print(f"claims total: {t.execute('SELECT count(*) AS n FROM claims').fetchone()['n']}")
with admin_conn(config.CONTROL_DB) as c:
    print("audit (source ops-forward or dropped):")
    for r in c.execute("SELECT left(item_hash, 8) AS h, action, detail, input_tokens, output_tokens FROM ingest_audit"
                       " WHERE source_id = 'ops-forward' ORDER BY id"):
        print(f"  {r['h']} {r['action']:<11} {r['detail'] or ''} tokens={r['input_tokens']}/{r['output_tokens']}")
