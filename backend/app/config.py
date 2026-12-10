"""Runtime settings, read once from the environment.

The API process gets only what it needs at runtime: the control-plane role's
password and the key that derives each tenant role's password. The Postgres
superuser credentials are given only to the one-shot `init` and `tools`
containers (see app/tenants/admin.py); nothing in this module reads them.
"""

import os

ENV = os.environ.get("ENV", "development")
APP_ORIGIN = os.environ.get("APP_ORIGIN", "http://localhost:5173")

DB_HOST = os.environ.get("DB_HOST", "db")
DB_PORT = int(os.environ.get("DB_PORT", "5432"))

# Phase 2 capture: per-user cap on propose_claim calls per hour (0 disables).
PROPOSAL_RATE_PER_HOUR = int(os.environ.get("PROPOSAL_RATE_PER_HOUR", "30"))
CONTROL_DB = "control"
CONTROL_ROLE = "app_control"
CONTROL_PASSWORD = os.environ.get("APP_CONTROL_PASSWORD", "")
TENANT_DB_KEY = os.environ.get("TENANT_DB_KEY", "")

# Least-privilege role for the GATEWAY's token verification: SELECT on
# service_tokens only (no mint, no session access). The gateway is the tier
# nearest the per-user container; with app_control it could mint a token for
# any user and read their brain. admin.init() creates this role and its grant.
GATEWAY_DB_ROLE = "gateway_auth"
GATEWAY_DB_PASSWORD = os.environ.get("GATEWAY_DB_PASSWORD", "")

# Encrypt-only key-intake role (Phase 2b). Provisioned by admin.init() only when the password is
# set; absent -> the role is not created and the intake service cannot run (feature disabled).
KEY_INTAKE_DB_ROLE = "key_intake"
KEY_INTAKE_DB_PASSWORD = os.environ.get("KEY_INTAKE_DB_PASSWORD", "")

SESSION_IDLE_MINUTES = 30
SESSION_ABSOLUTE_HOURS = 8
SESSION_COOKIE = "__Host-session"
LOGIN_COOKIE = "__Host-login"

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
MS_CLIENT_ID = os.environ.get("MS_CLIENT_ID", "")
MS_CLIENT_SECRET = os.environ.get("MS_CLIENT_SECRET", "")

# Local test identity provider (navikt/mock-oauth2-server). Development and tests only:
# startup refuses to run with it configured when ENV=production.
MOCK_OIDC_URL = os.environ.get("MOCK_OIDC_URL", "")  # as the backend reaches it
MOCK_OIDC_PUBLIC_URL = os.environ.get(
    "MOCK_OIDC_PUBLIC_URL", ""
)  # as the browser reaches it

# Launcher (M0). Lifetimes of the three launcher token kinds and of an invite code.
LAUNCHER_ACCESS_MINUTES = 15
LAUNCHER_REFRESH_DAYS = 30
LAUNCHER_DESKTOP_HOURS = 12
LAUNCHER_INVITE_MAX_HOURS = 168
# Local mode (M1). The brain token lives a working day; revocation is checked on every call.
LAUNCHER_BRAIN_HOURS = 24
# A launch needs a Hermes-setup report this fresh (the launcher writes, reads back, reports, launches).
LOCAL_POSTURE_MAX_AGE_SECONDS = 600
# Per-user brain limits in local mode (successful calls).
BRAIN_RATE_PER_MINUTE = int(os.environ.get("BRAIN_RATE_PER_MINUTE", "30"))
BRAIN_RATE_PER_DAY = int(os.environ.get("BRAIN_RATE_PER_DAY", "500"))
# Local mode M2: the memory plugin has its own quota (one recall per chat turn plus saves), so memory
# never uses up the brain's.
MEMORY_RATE_PER_MINUTE = int(os.environ.get("MEMORY_RATE_PER_MINUTE", "60"))
MEMORY_RATE_PER_DAY = int(os.environ.get("MEMORY_RATE_PER_DAY", "2000"))
# Local mode M2: where the int3 memory plugin reaches the memory API (the LOCAL launcher edge, public
# URL; the hosted edge does not serve /launcher/local/*), and how long a cancelled tenant's memories
# are kept before the purge.
LOCAL_MEMORY_URL = os.environ.get("LOCAL_MEMORY_URL", "http://127.0.0.1:8101")
MEMORY_RETENTION_DAYS = int(os.environ.get("MEMORY_RETENTION_DAYS", "30"))
# M5 ingestion (docs/M5_M365_INGEST_DESIGN.md §3.5, decided M5-D7): an item's text is kept at most this many
# days; quarantined/filtered/duplicate item metadata 90 days; ingest audit rows a year.
INGEST_TEXT_DAYS = int(os.environ.get("INGEST_TEXT_DAYS", "14"))
INGEST_META_DAYS = int(os.environ.get("INGEST_META_DAYS", "90"))
INGEST_AUDIT_DAYS = int(os.environ.get("INGEST_AUDIT_DAYS", "365"))
# Default proposals one source may create per day (§6); per source in ingest_sources.daily_cap.
INGEST_DAILY_CAP = int(os.environ.get("INGEST_DAILY_CAP", "20"))
# Phase 0 forwarding (§7): where forwards are read (dir:<path> is the local fake until the real mailbox
# exists), the int3 forwarding domain (if set, only recipients on it count), and the authserv-id of OUR
# receiving mail server: only its Authentication-Results header is believed. Empty = accept nothing.
INGEST_MAILBOX = os.environ.get("INGEST_MAILBOX", "")
INGEST_FORWARD_DOMAIN = os.environ.get("INGEST_FORWARD_DOMAIN", "")
INGEST_TRUSTED_AUTHSERV_ID = os.environ.get("INGEST_TRUSTED_AUTHSERV_ID", "")
# A forward whose handling raised is retried on later runs this many times in all, then given up (audited).
INGEST_MAX_ATTEMPTS = int(os.environ.get("INGEST_MAX_ATTEMPTS", "5"))
# The brain MCP endpoint the launcher writes into the local Hermes config.
LOCAL_MCP_URL = os.environ.get("LOCAL_MCP_URL", "http://127.0.0.1:8200/mcp")
# Public base URL of the key-intake service; the BYOK link the launcher opens is <base>/key/<token>.
KEY_INTAKE_BASE_URL = os.environ.get("KEY_INTAKE_BASE_URL", "")

# M6 outgoing mail (app/mail.py): SMTP to the provider (M6-D1: SES Singapore or Postmark, the partner
# company's choice), or to the local fake (Mailpit, compose dev profile). Empty host = mail not configured:
# a sign-in code is then never sent (audited send_failed).
MAIL_SMTP_HOST = os.environ.get("MAIL_SMTP_HOST", "")
MAIL_SMTP_PORT = int(os.environ.get("MAIL_SMTP_PORT", "587"))
MAIL_SMTP_USER = os.environ.get("MAIL_SMTP_USER", "")
MAIL_SMTP_PASSWORD = os.environ.get("MAIL_SMTP_PASSWORD", "")
MAIL_SMTP_TLS = os.environ.get("MAIL_SMTP_TLS", "starttls")
MAIL_FROM = os.environ.get("MAIL_FROM", "")

# M6 email-code sign-in (docs/M6_SIGNIN_DESIGN.md §2, decided M6-D4/D6/D11).
SIGNIN_CODE_MINUTES = 10
SIGNIN_MAX_ATTEMPTS = 5                 # per code; the 5th wrong one kills it
SIGNIN_EMAIL_GAP_SECONDS = 60           # codes sent per email: 1 per 60 s ...
SIGNIN_EMAIL_PER_HOUR = 5               # ... 5 per hour ...
SIGNIN_EMAIL_PER_DAY = 10               # ... 10 per day (past a limit: same 200, nothing sent)
SIGNIN_IP_START_PER_HOUR = int(os.environ.get("SIGNIN_IP_START_PER_HOUR", "20"))
SIGNIN_IP_VERIFY_PER_HOUR = int(os.environ.get("SIGNIN_IP_VERIFY_PER_HOUR", "60"))
SIGNIN_GLOBAL_SEND_PER_HOUR = int(os.environ.get("SIGNIN_GLOBAL_SEND_PER_HOUR", "500"))  # circuit breaker
SIGNIN_LOCK_AFTER_DEAD = 3              # dead codes for one email within SIGNIN_LOCK_HOURS ...
SIGNIN_LOCK_HOURS = 24                  # ... lock new sign-ins for that email this long
SIGNIN_MAX_DEVICES = 5                  # active launcher devices per user (email-code sign-in)
SIGNIN_AUDIT_DAYS = int(os.environ.get("SIGNIN_AUDIT_DAYS", "365"))
SIGNIN_SEND_RETRY_SECONDS = (2, 8, 20)  # a failed send is retried after these pauses (~30 s), then audited;
                                        # by the sender thread (launcher/sender.py), never a sleep on a request thread
SIGNIN_SEND_QUEUE_MAX = int(os.environ.get("SIGNIN_SEND_QUEUE_MAX", "1000"))  # queued sign-in mails per brain process
# M6-D12: the hops whose X-Int3-Client-IP header the brain believes (the launcher edges; comma-separated compose
# service names or IPs). Empty = never believed: every caller shares one per-IP bucket.
SIGNIN_TRUSTED_PEERS = os.environ.get("SIGNIN_TRUSTED_PEERS", "")
