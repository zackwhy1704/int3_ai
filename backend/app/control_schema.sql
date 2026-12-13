-- Control plane: which tenant a verified identity belongs to, and live sessions.
-- Holds no customer documents.

CREATE TABLE IF NOT EXISTS tenants (
    id            text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9_]{1,38}$'),
    name          text NOT NULL,
    -- Per-tenant sign-in policy, editable without a code change
    -- (python -m app.tenants.admin configure ...).
    google_domain text,   -- if set, Google sign-ins must carry this hosted domain (hd)
    ms_tenant_id  text,   -- Microsoft sign-ins are accepted only from this Entra tenant
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Pilot constraint: one email belongs to exactly one tenant (email is the key).
-- The provider subject is bound on first sign-in and must match afterwards, so a
-- changed or spoofed email claim cannot take over an existing identity.
CREATE TABLE IF NOT EXISTS identities (
    email       text PRIMARY KEY CHECK (email = lower(email)),
    tenant_id   text NOT NULL REFERENCES tenants(id),
    user_id     text NOT NULL,
    google_sub  text UNIQUE,
    ms_subject  text UNIQUE,   -- "<tid>:<oid>"
    invited_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS login_attempts (
    state         text PRIMARY KEY,
    nonce         text NOT NULL,
    code_verifier text NOT NULL,
    provider      text NOT NULL,
    expires_at    timestamptz NOT NULL,
    used_at       timestamptz
);

-- Only the SHA-256 of the session id is stored.
CREATE TABLE IF NOT EXISTS sessions (
    id_hash     text PRIMARY KEY,
    email       text NOT NULL REFERENCES identities(email) ON DELETE CASCADE,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    user_id     text NOT NULL,
    csrf_token  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);

-- Service tokens: non-interactive bearer credentials for the /v1/ machine
-- surface (the MCP server). A token maps to exactly one tenant + acting user;
-- scopes are still resolved per-request from that user's memberships, so the
-- token's reach is never broader than the user's. Only the SHA-256 of the token
-- is stored, as with sessions. No session row is created — the token resolves
-- straight to (tenant, user). Revoked by setting revoked_at (kept, not deleted,
-- for audit).
CREATE TABLE IF NOT EXISTS service_tokens (
    token_hash  text PRIMARY KEY,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    user_id     text NOT NULL,
    label       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    revoked_at  timestamptz
);

-- Per-tenant provider configuration for the gateway (BYOK custodian).
-- One row per (tenant, provider): the provider's base_url, who owns the key
-- (ours|theirs), the model allowlist, the envelope-encrypted provider key, and
-- a daily spend cap (mandatory when key_owner='ours' — enforced by the gateway,
-- not a DB constraint, so a bundled tenant with no cap refuses to serve).
-- key_ciphertext is an envelope blob (gateway/keyvault.py); the plaintext key
-- is never stored here. The gateway reads this table (SELECT only) and decrypts
-- with the KEK from its env; the admin CLI (operator creds) writes it.
CREATE TABLE IF NOT EXISTS tenant_providers (
    tenant_id       text NOT NULL REFERENCES tenants(id),
    provider        text NOT NULL,
    base_url        text NOT NULL,
    key_owner       text NOT NULL CHECK (key_owner IN ('ours', 'theirs')),
    model_allowlist text[] NOT NULL DEFAULT '{}',
    key_ciphertext  text,
    daily_cap_usd   numeric,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, provider)
);

-- Retrieval-bound citation tracking (A4).
-- Stores the set of claim_ids and chunk_ids returned by /v1/search or
-- /v1/brain_ask, keyed to session_id + tenant_id. The /v1/validate endpoint
-- checks that a cited claim_id is in the retrieval set for the current
-- session, preventing hallucinated or out-of-retrieval citations.
--
-- Security: session_id and tenant_id bind the retrieval to the principal
-- that performed it. A different session or tenant cannot validate against
-- this row (tested by test_v1_validate_foreign_retrieval,
-- test_v1_validate_foreign_principal).
CREATE TABLE IF NOT EXISTS retrievals (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id  text NOT NULL,
    tenant_id   text NOT NULL,
    claim_ids   integer[] NOT NULL,
    chunk_ids   integer[] NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL DEFAULT now() + interval '1 hour'
);
CREATE INDEX IF NOT EXISTS retrievals_session ON retrievals(session_id, tenant_id);
CREATE INDEX IF NOT EXISTS retrievals_expires ON retrievals(expires_at);

-- Per-tenant daily spend counter (item e: per-tenant daily cap).
-- The gateway reads this before each call (fail-fast 429 when the tenant has
-- reached its daily_cap_usd) and increments it after, so the cap survives a
-- gateway restart — an in-memory counter would reset and let spend run past the
-- cap, which matters most when key_owner='ours' (we pay).
--
-- spend_usd is an ESTIMATE from an approximate per-model price table: the cap is
-- a guardrail and this feeds the client-facing usage view, not an invoice.
--
-- Privilege: this is the ONLY control-DB table the least-privilege gateway role
-- may write (GRANT SELECT, INSERT, UPDATE in admin.init()). The gateway still
-- holds no write on service_tokens or tenant_providers — a compromised gateway
-- can inflate a usage row but cannot mint a token or rewrite a key/allowlist
-- (enforced at boot by service_auth.assert_least_privilege).
CREATE TABLE IF NOT EXISTS tenant_usage (
    tenant_id       text NOT NULL REFERENCES tenants(id),
    day             date NOT NULL,
    spend_usd       numeric NOT NULL DEFAULT 0,
    request_count   integer NOT NULL DEFAULT 0,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, day)
);

-- Single-use BYOK key-entry links (Phase 2b). A one-time token (sha256 at rest, like
-- service_tokens) lets a tenant admin POST their provider key to the ENCRYPT-ONLY intake
-- service over TLS. No token and no key are stored here — only the hash + non-secret metadata.
-- The intake never writes this table or tenant_providers directly: it calls the SECURITY DEFINER
-- functions below (owned by the NOLOGIN key_writer role), so a compromised intake can neither
-- read a key (it holds only the keyvault PUBLIC key) nor bypass the owner/single-use checks.
CREATE TABLE IF NOT EXISTS key_entry_links (
    token_hash  text PRIMARY KEY,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    provider    text NOT NULL,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    fail_count  integer NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  text NOT NULL
);
CREATE INDEX IF NOT EXISTS key_entry_links_expires ON key_entry_links(expires_at);

-- NOLOGIN role that OWNS (and thus whose privileges back) the SECURITY DEFINER functions.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'key_writer') THEN CREATE ROLE key_writer NOLOGIN; END IF;
END $$;
GRANT SELECT, UPDATE ON key_entry_links TO key_writer;
GRANT SELECT, UPDATE (key_ciphertext, updated_at) ON tenant_providers TO key_writer;

-- validate-then-consume: the intake validates the key FIRST, then calls this to store it
-- atomically. Locks the link row; requires it unused + unexpired; requires the provider row with
-- key_owner='theirs' (rejects 'ours'); sets used_at; writes the v2 ciphertext. Returns the
-- outcome so the caller can log the event — never the key. SET search_path pins resolution.
CREATE OR REPLACE FUNCTION consume_key_link(p_token_hash text, p_ciphertext text, p_fingerprint text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE v_tenant text; v_provider text; v_had boolean;
BEGIN
  SELECT tenant_id, provider INTO v_tenant, v_provider FROM key_entry_links
    WHERE token_hash = p_token_hash AND used_at IS NULL AND expires_at > now() FOR UPDATE;
  IF NOT FOUND THEN RETURN 'gone'; END IF;                 -- used, expired, or no such link
  SELECT (key_ciphertext IS NOT NULL) INTO v_had FROM tenant_providers
    WHERE tenant_id = v_tenant AND provider = v_provider AND key_owner = 'theirs' FOR UPDATE;
  IF NOT FOUND THEN RETURN 'rejected_owner'; END IF;       -- no provider row, or key_owner='ours'
  UPDATE key_entry_links SET used_at = now() WHERE token_hash = p_token_hash;
  UPDATE tenant_providers SET key_ciphertext = p_ciphertext, updated_at = now()
    WHERE tenant_id = v_tenant AND provider = v_provider;
  RETURN CASE WHEN v_had THEN 'replaced' ELSE 'stored' END;
END $$;

-- Count a failed validation; burn (mark used) the link after 3. Returns the new count, or -1
-- if the link is already gone.
CREATE OR REPLACE FUNCTION record_key_link_failure(p_token_hash text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE v_n integer;
BEGIN
  UPDATE key_entry_links SET fail_count = fail_count + 1
    WHERE token_hash = p_token_hash AND used_at IS NULL AND expires_at > now()
    RETURNING fail_count INTO v_n;
  IF NOT FOUND THEN RETURN -1; END IF;
  IF v_n >= 3 THEN UPDATE key_entry_links SET used_at = now() WHERE token_hash = p_token_hash; END IF;
  RETURN v_n;
END $$;

ALTER FUNCTION consume_key_link(text, text, text) OWNER TO key_writer;
ALTER FUNCTION record_key_link_failure(text) OWNER TO key_writer;
REVOKE EXECUTE ON FUNCTION consume_key_link(text, text, text) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION record_key_link_failure(text) FROM PUBLIC;

-- ── Launcher (M0) ────────────────────────────────────────────────────────────
-- The Company Brain Launcher signs a user in on a device, lists their brains by name, and
-- hands stock Hermes Desktop a SHORT-LIVED desktop token for that user's gated backend.
-- No brain content is ever stored here. Every secret is stored as its SHA-256 only.

-- The per-user gated backend the launcher connects to. Written by provision-user.sh (operator
-- credentials). ingress_secret_hash authenticates that backend's ingress to /launcher/introspect
-- and BINDS it: an ingress can only ever check tokens for its own backend_id.
CREATE TABLE IF NOT EXISTS user_backends (
    tenant_id           text NOT NULL REFERENCES tenants(id),
    user_id             text NOT NULL,
    backend_id          text NOT NULL UNIQUE,
    url                 text NOT NULL,          -- what the desktop dials (the ingress)
    hermes_release      text NOT NULL,          -- e.g. v0.22.6
    ingress_secret_hash text NOT NULL UNIQUE,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id)
);

-- Single-use invite codes (delivered out of band, e.g. WhatsApp). Minted by the operator CLI.
CREATE TABLE IF NOT EXISTS launcher_invites (
    token_hash  text PRIMARY KEY,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    user_id     text NOT NULL,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    created_by  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per signed-in launcher install. Revoking a device revokes every token it holds.
CREATE TABLE IF NOT EXISTS launcher_devices (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   text NOT NULL REFERENCES tenants(id),
    user_id     text NOT NULL,
    label       text NOT NULL,
    platform    text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    revoked_at  timestamptz
);

-- access (15 min, launcher API), refresh (30 d, single use, rotated; reuse revokes the device),
-- desktop (12 h, bound to one backend; the only token written into Hermes's connections.json).
CREATE TABLE IF NOT EXISTS launcher_tokens (
    token_hash  text PRIMARY KEY,
    kind        text NOT NULL CHECK (kind IN ('access', 'refresh', 'desktop')),
    device_id   uuid NOT NULL REFERENCES launcher_devices(id) ON DELETE CASCADE,
    backend_id  text,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    revoked_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK ((kind = 'desktop') = (backend_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS launcher_tokens_device ON launcher_tokens(device_id);

-- Hermes Desktop builds the launcher knows about. state: supported (tested against our backend),
-- untested (warn, allow), blocked (refuse). registry_version = the connections.json version whose
-- shape we verified for that release. Exactly one release is the backend pin.
CREATE TABLE IF NOT EXISTS hermes_compat (
    release          text PRIMARY KEY,
    state            text NOT NULL CHECK (state IN ('supported', 'untested', 'blocked')),
    registry_version integer NOT NULL,
    is_backend       boolean NOT NULL DEFAULT false,
    note             text NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS hermes_compat_one_backend ON hermes_compat(is_backend) WHERE is_backend;
-- local_state (control v5): the same verdict for LOCAL mode (stock Hermes on the user's PC, our brain over MCP),
-- which does not depend on the backend pin. `state` stays the hosted verdict. GET /launcher/compat returns both
-- with the caller's mode, and the launcher shows the one for that mode. Additive: added once, and only on that
-- run are the releases validated live in local mode marked supported (v0.23.3 from source 2026-11-24, v0.23.4
-- Store build 2026-11-27), so an operator's later change survives every init/migrate. Every other row: untested.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'public' AND table_name = 'hermes_compat' AND column_name = 'local_state') THEN
    ALTER TABLE hermes_compat ADD COLUMN local_state text NOT NULL DEFAULT 'untested'
      CONSTRAINT hermes_compat_local_state_check CHECK (local_state IN ('supported', 'untested', 'blocked'));
    UPDATE hermes_compat SET local_state = 'supported' WHERE release IN ('v0.23.3', 'v0.23.4');
  END IF;
END $$;
-- Observed native package versions (MSIX quads are timestamp-derived, msix-shared.mjs:98-107, so
-- they cannot be computed from the tag; record what an official install actually reports).
CREATE TABLE IF NOT EXISTS hermes_desktop_builds (
    platform         text NOT NULL CHECK (platform IN ('windows', 'macos')),
    package_version  text NOT NULL,
    release          text NOT NULL REFERENCES hermes_compat(release),
    PRIMARY KEY (platform, package_version)
);

-- v0.22.6 is the backend pin (build-base.sh). connections.json shape: REGISTRY_VERSION 2
-- (connection-registry.ts:40) and the {encoding:'plain'} token envelope (main.ts:8066-8106), both
-- byte-identical to v0.21.7. A v0.21.7 desktop against a v0.22.6 backend has not been tested.
-- v0.23.x and v1.0.3: REGISTRY_VERSION 2 (apps/desktop/electron/connection-registry.ts:43 at both v0.23 tags, :50 @v1.0.3). The state
-- hosted `state` stays 'untested' until a hosted desktop is tested against the v0.22.6 backend. local_state:
-- supported for the releases validated live in local mode (docs/LOCAL_MODE_DESIGN.md §3.7); v0.23.1 was
-- validated from source before the live runs, so it stays untested.
INSERT INTO hermes_compat (release, state, local_state, registry_version, is_backend, note) VALUES
    ('v0.22.6', 'supported', 'untested',  2, true,  'backend pin; route allowlist re-measured for this release'),
    ('v0.21.7', 'untested',  'untested',  2, false, 'previous pin; desktop not tested against the v0.22.6 backend'),
    ('v0.23.1', 'untested',  'untested',  2, false, 'local mode validated (M1/M2, from source); hosted desktop not tested'),
    ('v0.23.3', 'untested',  'supported', 2, false, 'local mode validated live 2026-11-24 (from source); refuses the brain while a Hermes Cloud agent is connected (design §3.7)'),
    ('v0.23.4', 'untested',  'supported', 2, false, 'local mode validated live 2026-11-27 (Store build)'),
    ('v0.23.5', 'untested',  'supported', 2, false, 'Store 2026.7946.591.0: local mode validated live 2026-12-02 (checks a, b2, c, g with Claude); hosted not tested'),
    ('v1.0.3',  'untested',  'supported', 2, false, 'Store 2026.8299.1770.0: local mode validated live 2026-12-13 from a fresh install (checks a, b2, c, g, h with Claude); Nous default plugins off; hosted not tested')
ON CONFLICT (release) DO NOTHING;

-- BYOK key-entry link minted from the launcher by a tenant admin. Same NOLOGIN key_writer owner
-- as consume_key_link, so the API role never gets INSERT on key_entry_links or SELECT on
-- tenant_providers. Returns: no_provider | not_byok | created | created_replacing.
GRANT INSERT ON key_entry_links TO key_writer;
GRANT SELECT (tenant_id, provider, key_owner) ON tenant_providers TO key_writer;
CREATE OR REPLACE FUNCTION create_key_link(p_token_hash text, p_tenant text, p_provider text,
                                           p_ttl_hours numeric, p_created_by text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE v_owner text; v_had boolean;
BEGIN
  SELECT key_owner, (key_ciphertext IS NOT NULL) INTO v_owner, v_had FROM tenant_providers
    WHERE tenant_id = p_tenant AND provider = p_provider;
  IF NOT FOUND THEN RETURN 'no_provider'; END IF;
  IF v_owner <> 'theirs' THEN RETURN 'not_byok'; END IF;
  INSERT INTO key_entry_links (token_hash, tenant_id, provider, expires_at, created_by)
    VALUES (p_token_hash, p_tenant, p_provider,
            now() + make_interval(secs => greatest(0, least(p_ttl_hours, 24)) * 3600), p_created_by);
  RETURN CASE WHEN v_had THEN 'created_replacing' ELSE 'created' END;
END $$;
ALTER FUNCTION create_key_link(text, text, text, numeric, text) OWNER TO key_writer;
REVOKE EXECUTE ON FUNCTION create_key_link(text, text, text, numeric, text) FROM PUBLIC;

-- ── Local mode (M1, docs/LOCAL_MODE_DESIGN.md) ─────────────────────────────────────────────────
-- A tenant runs either the hosted pilot (one gated Hermes container per user) or local mode (stock
-- Hermes on the user's PC, our brain over MCP). Existing tenants stay hosted.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS launch_mode text NOT NULL DEFAULT 'hosted';
ALTER TABLE tenants DROP CONSTRAINT IF EXISTS tenants_launch_mode_check;
ALTER TABLE tenants ADD CONSTRAINT tenants_launch_mode_check CHECK (launch_mode IN ('hosted', 'local'));

-- brain: 24 h, one device, local mode only. Sent by Hermes to the brain MCP endpoint as a header
-- and checked on EVERY call (revocation, expiry, the device's Hermes-setup report).
ALTER TABLE launcher_tokens DROP CONSTRAINT IF EXISTS launcher_tokens_kind_check;
ALTER TABLE launcher_tokens ADD CONSTRAINT launcher_tokens_kind_check
    CHECK (kind IN ('access', 'refresh', 'desktop', 'brain'));

-- The launcher's latest report of the local Hermes setup, judged server-side against the policy
-- (app/launcher/local_policy.py). The brain refuses a device whose latest report is not ok.
CREATE TABLE IF NOT EXISTS launcher_posture (
    device_id      uuid PRIMARY KEY REFERENCES launcher_devices(id) ON DELETE CASCADE,
    reported_at    timestamptz NOT NULL DEFAULT now(),
    hermes_version text NOT NULL DEFAULT '',
    report         jsonb NOT NULL,
    ok             boolean NOT NULL,
    reasons        text[] NOT NULL DEFAULT '{}'
);

-- Every brain call from local mode: who, which tool, the question, what was returned (claim ids),
-- and the outcome. Append-only for the API role (no UPDATE/DELETE grant).
CREATE TABLE IF NOT EXISTS brain_audit (
    id            bigserial PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    tenant_id     text NOT NULL,
    user_id       text NOT NULL,
    device_id     uuid,
    tool          text NOT NULL,
    query         text,
    retrieval_id  uuid,
    claim_ids     int[] NOT NULL DEFAULT '{}',
    invalid_ids   int[] NOT NULL DEFAULT '{}',
    outcome       text NOT NULL CHECK (outcome IN ('ok', 'empty', 'refused', 'rate_limited', 'error'))
);
CREATE INDEX IF NOT EXISTS brain_audit_user_day ON brain_audit(tenant_id, user_id, at);
-- not_found (control v4): a /v1 call that raised 404 (e.g. an unknown scope id). Re-applied on every init.
ALTER TABLE brain_audit DROP CONSTRAINT IF EXISTS brain_audit_outcome_check;
ALTER TABLE brain_audit ADD CONSTRAINT brain_audit_outcome_check
    CHECK (outcome IN ('ok', 'empty', 'refused', 'not_found', 'rate_limited', 'error'));

-- Which kinds of AI-model credential a local-mode tenant accepts on users' PCs (local_policy.py).
-- Default: the user's own API key, a model on their own machine, or a sign-in done in Hermes's own
-- Providers screen. NOT a personal Claude Code / ChatGPT CLI login reused from the PC.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS allowed_credential_sources text[] NOT NULL
    DEFAULT '{api_key,local_endpoint,hermes_oauth}';

-- Local mode M2: a cancelled tenant loses brain + memory access at once (devices revoked); its memories
-- are purged MEMORY_RETENTION_DAYS later. Every memory deletion is recorded here (counts, never content).
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS cancelled_at timestamptz;
CREATE TABLE IF NOT EXISTS memory_audit (
    id         bigserial PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    tenant_id  text NOT NULL,
    user_id    text,
    device_id  uuid,
    action     text NOT NULL CHECK (action IN ('delete_one', 'delete_all', 'purge')),
    count      int NOT NULL,
    actor      text NOT NULL CHECK (actor IN ('user', 'assistant', 'retention', 'operator'))
);

-- v6: the installed Hermes package version on every local posture report (admin `unrecorded-versions`),
-- and, on brain-token search rows, whether a validate_citations for that retrieval followed
-- (NULL = not applicable; false = the answer built on this search was never validated).
ALTER TABLE launcher_posture ADD COLUMN IF NOT EXISTS package_version text NOT NULL DEFAULT '';
ALTER TABLE brain_audit ADD COLUMN IF NOT EXISTS validated boolean;

-- v7 (M5 phase 0, docs/M5_M365_INGEST_DESIGN.md): where ingested content comes from, and what happened to
-- it. A source feeds exactly one scope of one tenant and proposes as its own placeholder user (M5-D3).
-- Created by an operator (admin CLI); the runtime role only reads it.
CREATE TABLE IF NOT EXISTS ingest_sources (
    id               text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9-]{1,40}$'),
    tenant_id        text NOT NULL REFERENCES tenants(id),
    kind             text NOT NULL CHECK (kind IN ('forward')),
    scope_id         text NOT NULL,
    label            text NOT NULL,
    -- forward: the random plus-tag of the int3 address this source receives on (never guessable)
    address_tag      text UNIQUE CHECK (address_tag ~ '^[a-z0-9]{16,64}$'),
    proposer_user_id text NOT NULL,
    daily_cap        int NOT NULL DEFAULT 20 CHECK (daily_cap > 0),
    state            text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'paused', 'revoked')),
    created_at       timestamptz NOT NULL DEFAULT now()
);
-- Every ingestion step, counts and categories only, never content (§8.4). Append-only for the runtime role.
CREATE TABLE IF NOT EXISTS ingest_audit (
    id            bigserial PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    tenant_id     text,
    source_id     text,
    item_hash     text,
    action        text NOT NULL CHECK (action IN (
                      'accepted', 'quarantined', 'dropped', 'extracted', 'proposed', 'duplicate', 'merged',
                      'capped', 'no_claims', 'sensitive', 'error', 'expired', 'purged', 'revoked')),
    detail        text,
    count         int NOT NULL DEFAULT 1,
    input_tokens  int,
    output_tokens int
);
CREATE INDEX IF NOT EXISTS ingest_audit_source_day ON ingest_audit(source_id, at);

-- v8 (M5): a forwarded message whose handling RAISED (e.g. the database was down) is not acked: it stays in
-- the mailbox and is retried on the next worker run, up to INGEST_MAX_ATTEMPTS; then it is acked and an
-- 'error' audit row records that it was given up. Keyed by a hash of the mailbox-local id; no content.
CREATE TABLE IF NOT EXISTS ingest_mail_failures (
    uid_hash   text PRIMARY KEY,
    attempts   int NOT NULL,
    last_error text NOT NULL,
    first_at   timestamptz NOT NULL DEFAULT now(),
    last_at    timestamptz NOT NULL DEFAULT now()
);

-- v9 (M5): audit retention (INGEST_AUDIT_DAYS) without giving the runtime role DELETE on the audit: this one
-- function deletes ingest_audit rows older than the given days, never fewer than 30. Owned by the operator
-- role that applies this file; the runtime role may only EXECUTE it (granted in admin.init).
CREATE OR REPLACE FUNCTION expire_ingest_audit(p_days int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n int;
BEGIN
    DELETE FROM ingest_audit WHERE at < now() - make_interval(days => greatest(p_days, 30));
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
REVOKE EXECUTE ON FUNCTION expire_ingest_audit(int) FROM PUBLIC;

-- v10 (M6, docs/M6_SIGNIN_DESIGN.md): how each device signed in (tokens.open_device_session).
ALTER TABLE launcher_devices ADD COLUMN IF NOT EXISTS method text NOT NULL DEFAULT 'invite'
    CHECK (method IN ('invite', 'email_code', 'microsoft'));

-- v10 (M6): which sign-in methods a tenant's users may use (an edge allows a route, the tenant decides).
-- Invite-only by default: a tenant that existed before M6, or one created later, gets email codes only through
-- `set-signin-methods` (an operator decision per tenant). SET DEFAULT also corrects a DB built while the
-- default was briefly {invite,email_code} (dev only; never deployed); it does not change any row.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS signin_methods text[] NOT NULL DEFAULT '{invite}';
ALTER TABLE tenants ALTER COLUMN signin_methods SET DEFAULT '{invite}';

-- v10 (M6): one row per `email/start`, for ANY typed email (an unknown one included: enumeration-safe).
-- Never the email, the code or the client IP in plaintext: keyed HMACs (app/launcher/signin.py). tenant_id and
-- user_id are set only when a code was really sent, which is the only way a verify can succeed.
CREATE TABLE IF NOT EXISTS signin_challenges (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email_key   text NOT NULL,
    ip_key      text NOT NULL,
    tenant_id   text,
    user_id     text,
    code_mac    text NOT NULL,
    attempts    int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    consumed_at timestamptz,
    dead_at     timestamptz
);
CREATE INDEX IF NOT EXISTS signin_challenges_email ON signin_challenges(email_key, created_at);
CREATE INDEX IF NOT EXISTS signin_challenges_ip ON signin_challenges(ip_key, created_at);

-- v10 (M6): sign-in audit, counts and categories only: never the email, the code or the challenge id.
CREATE TABLE IF NOT EXISTS signin_audit (
    id        bigserial PRIMARY KEY,
    at        timestamptz NOT NULL DEFAULT now(),
    method    text NOT NULL,
    event     text NOT NULL CHECK (event IN (
                  'start', 'sent', 'send_failed', 'bounced', 'verified', 'wrong_code', 'dead', 'locked',
                  'rate_limited', 'unlocked', 'too_many_devices')),
    tenant_id text,
    user_id   text,
    email_key text,
    ip_key    text,
    device_id uuid,
    detail    text
);
CREATE INDEX IF NOT EXISTS signin_audit_email ON signin_audit(email_key, event, at);
CREATE INDEX IF NOT EXISTS signin_audit_ip ON signin_audit(ip_key, event, at);
CREATE INDEX IF NOT EXISTS signin_audit_at ON signin_audit(at);

-- v10 (M6): retention (M6-D11) without DELETE grants for the runtime role: challenges older than a day, audit
-- rows older than p_days (never fewer than 30). Returns the audit rows deleted.
CREATE OR REPLACE FUNCTION expire_signin(p_days int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n int;
BEGIN
    DELETE FROM signin_challenges WHERE created_at < now() - interval '1 day';
    DELETE FROM signin_audit WHERE at < now() - make_interval(days => greatest(p_days, 30));
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
REVOKE EXECUTE ON FUNCTION expire_signin(int) FROM PUBLIC;

-- v10 (M6-D3): the email domains a tenant has shown it owns; `add-user` refuses an email outside them (catches
-- typos, and Microsoft sign-in, phase C, reuses the list). Empty = add-user refuses everything.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS email_domains text[] NOT NULL DEFAULT '{}';
