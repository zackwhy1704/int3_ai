"""Print the ops-forward source's address tag (captured by the caller into an env var, never shown)."""
from app import config
from app.tenants.admin import admin_conn

with admin_conn(config.CONTROL_DB) as c:
    print(c.execute("SELECT address_tag FROM ingest_sources WHERE id = 'ops-forward'").fetchone()["address_tag"])
