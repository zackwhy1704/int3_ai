# M6: launcher sign-in without invite links (design only)

Status: **design, not built.** No code, no VM change, no external account. The open decisions are in §10.

## 0. Goal and shape

Today, to sign in to the int3 launcher, a person needs a single-use invite link minted by the operator and
delivered out of band (`app.launcher.admin invite`, `tokens.redeem_invite`). Each link works once, on one
PC, and expires. A new PC or a "Switch user" means a new link.

M6 goal: a person whom an admin has added by work email signs in to the launcher **themselves, on any PC,
at any time**.

- **B (first): email one-time code.** Enter work email, receive a 6-digit code by email, enter it.
- **C (later): "Sign in with Microsoft"** (Entra ID, multi-tenant): a second button on the same screen.

Both methods end at the same point: **"a verified email (or Microsoft subject) for tenant X, user U"**.
From there the existing device and token flow runs **unchanged**: a `launcher_devices` row, an access
token (15 min) and a rotating refresh token (30 days), revocation, and the brain token for local mode.
The only refactor is to pull the tail of `redeem_invite` (from "insert the device" onwards) into one
function both methods call:

```
open_device_session(control, tenant_id, user_id, label, platform, method)  -> token pair
    method in {invite, email_code, microsoft}   (recorded on the device and in the audit)
```

Invites stay as a third caller of the same function until a tenant turns them off (§5).

## 1. The flow (B)

```
 launcher                         edge (allowlist)            brain
 ────────                         ────────────────            ─────
 [Work email]  ──POST /launcher/auth/email/start {email,label,platform}──►
                                                              look up identities(email) → active user
                                                              of a non-cancelled tenant whose sign-in
                                                              methods include email_code?
                                                              ALWAYS: create a challenge row, answer
                                                              the SAME 200 {challenge, expires_in: 600,
                                                              resend_after: 60}
                                                              only if real: send the code (in the
                                                              background, after the response)
 [6-digit code] ──POST /launcher/auth/email/verify {challenge,code,label,platform}──►
                                                              check: challenge live, attempts < 5,
                                                              HMAC(code) matches, user still active
                                                              → open_device_session(...) → tokens
                                                              (same response as /auth/invite today)
```

**Never revealing whether an email exists.** Whatever the email:
- `start` always returns 200 with the same body shape: an opaque challenge id, the same `expires_in` and
  the same `resend_after`.
- A challenge row is stored even for an unknown email: no user, no code. `verify` on such a challenge
  then fails exactly like a wrong code, including the attempt count and the lockout.
- The response is sent **before** any mail work. Sending runs as a background task, so response time
  does not depend on whether a mail was sent. The test plan sets a timing bound (§7).
- Rate limits and lockouts are keyed on the email *as typed* (a keyed hash of it), not on the user, so
  they behave the same for real and unknown emails.

**Why `verify` takes a challenge id and not the email.** The code is bound to the launcher that asked
for it: the challenge id lives only in that launcher's memory. Someone who reads the email (§2 threats)
still needs the challenge id, and someone who has the challenge id still needs the mailbox. The email
itself carries the code only, no link: mail scanners that follow links (Defender Safe Links and others)
cannot consume or leak a sign-in.

**Switch user** (Account → Switch user) works as today: this device is revoked (`/launcher/auth/revoke`)
and the launcher shows the sign-in screen. The next person signs in with their own email, which creates
a new device. Switching back is just signing in again, with no new invite to mint.

**A new PC:** install int3, enter the work email, enter the code. Each PC is its own device, listed under
Account → Signed-in devices, and can be signed out there or by `revoke-user`. An optional per-user device
cap is a decision (§10, D6).

**Who is "added by an admin":** a row in `identities` (email → tenant, user) and an **active** user in the
tenant's `users`. Today the operator creates these (`provision`, or the seed). M6 adds an operator
command `add-user --tenant T --email E --name N [--scopes ...]`. A tenant-admin screen is later work
(§10, D3).

## 2. Code security

| Property | Design |
|---|---|
| Format | 6 digits from `secrets.randbelow(10**6)`, zero-padded |
| Life | 10 minutes (`expires_at`) |
| Single use | `consumed_at` set atomically in the same `UPDATE … RETURNING` that checks it, like `redeem_invite` |
| One live code per email | a new `start` for the same email marks earlier live challenges dead, so only the newest code works |
| At rest | **HMAC-SHA256 with a server key, over (challenge id, code).** A plain hash of a 6-digit code is reversed by trying all 10^6 values. The key is derived like the ingest-role password (`HMAC(TENANT_DB_KEY, "signin-code")`), so a database dump alone cannot recover codes |
| Attempts | at most 5 `verify` calls per challenge. The 5th wrong one kills it (`dead_at`), and further tries get the same generic failure |
| Response on failure | always 401 `{"error": "code_wrong_or_expired", "attempts_left": n}` for wrong, expired, used, dead, unknown-email challenges and deactivated users alike (n counts down the same way for all of them) |

**Rate limits** (per rolling window; one keyed hash per email and per client IP, so no plaintext is stored):

| Limit | Value (proposed) | Effect when hit |
|---|---|---|
| codes sent per email | 1 per 60 s; 5 per hour; 10 per day | `start` still answers 200 with the same shape (no enumeration), but nothing is sent. The UI already shows "Send a new code" only after 60 s |
| `start` per IP | 20 per hour | 429 "Too many attempts from this network. Try again later." |
| `verify` per IP | 60 per hour | 429, same text |
| global send circuit breaker | 500 codes per hour across all tenants | sending pauses and ops is alerted. Protects cost and the sender's reputation |

**Lockout:** 3 dead challenges (15 wrong codes) for one email within 24 h lock **new sign-ins** for that
email for 24 h. Existing devices keep working. The lockout does not reveal itself: `start` still answers
200 and `verify` still answers the generic 401. The operator can lift it (`signin-unlock --email E`).
Every lockout is an audit row and raises an ops alert, so a real attack is seen.

**Brute force, worked out:** an attacker gets at most 5 guesses per code and at most 10 codes per email
per day. With the lockout that falls to 15 wrong guesses per day, a probability of about 1.5 × 10⁻⁵ per
day. Each attempt also needs a fresh `start`, which emails the real user a code they didn't ask for, and
every lockout alerts ops. Over a year of continuous attack the chance is about 0.5%, and the attack would
not go unnoticed. An 8-digit code would cut that 100-fold (§10, D4).

**Lockout as denial of service:** an attacker who knows an email can keep it locked. Only new sign-ins
are affected, the operator can unlock, and the alert shows who is targeted. Accepted for the pilot.

**Audit** (`signin_audit`, control DB). One row per event:
- events: `start`, `sent`, `send_failed`, `bounced`, `verified`, `wrong_code`, `dead`, `locked`,
  `rate_limited`, `unlocked`;
- columns: method, tenant and user (only once known), email hash, IP hash, device id after `verified`;
- **never** the email, the code or the challenge id.

Retention is 1 year like `ingest_audit` (§10, D11). `admin signin-stats --tenant T --days 7` prints
counts only, like `ingest-stats`.

**Logs:** no email, code or challenge id in any log line. Concretely:
- route handlers log tenant and device ids only, as `redeem_invite` does today;
- request bodies are never logged (uvicorn access logs carry method, path and status);
- `route_proxy.py` records method and path only;
- Caddy has no access log by design;
- a test runs the whole flow with `caplog` and asserts that neither the email nor the code appears (§7).

**Threats:**

| Threat | Answer |
|---|---|
| **Enumeration** (is this person a customer?) | identical `start` and `verify` responses and timing for unknown emails; limits keyed on the typed email |
| **Brute force** of a code | 5 attempts per code, one live code per email, per-email and per-IP limits, 24 h lockout, alert (numbers above) |
| **Email interception** (forwarding rule, shared mailbox, compromised mailbox) | the code alone is useless without the challenge id held by the requesting launcher. It dies after 10 minutes and on first use. A mailbox compromise is still a real risk, and C (Microsoft sign-in with the customer's MFA) is the stronger method for customers who need it |
| **Someone who has left the company** | **they can't start a new sign-in**: when the admin deactivates the user or removes the identity, `start` treats the email as unknown. **Their existing devices lose data access at once already:** every launcher-token and brain-token request goes through `_principal_for`, which loads only `active` users, so a deactivated user gets 401 on the next call. What is left: **refresh (`tokens.refresh`) checks `identities`, not `users.active`**, so a leaver's device keeps rotating tokens that are then refused, and it stays listed as signed in. M6 tidies this: deactivation revokes every device of the user in the same transaction, and refresh also requires an active user (§10, D9). `revoke-user` already revokes devices, and since `fc1eb0a` it also expires unused invites |
| **Code reuse / replay** | single use, set atomically |
| **Email bombing** (flooding someone's inbox with codes) | 1 code per 60 s and 10 per day per email, plus the global circuit breaker |
| **Phishing** ("send me the code you got") | the email says: "int3 staff will never ask for this code. If you didn't ask for it, ignore this email." |

## 3. Sending the email

The code is sent **from int3's own sending domain** (a dedicated subdomain, e.g. `<mail subdomain of
int3's domain>`), **not** from the customer's domain: int3 owns that domain's DNS, and the customer has
nothing to set up. SPF, DKIM and DMARC are set on that subdomain:
- SPF: include the provider's servers;
- DKIM: 2048-bit keys from the provider;
- DMARC: `p=quarantine`, then `p=reject` once reports are clean, with reports to an ops mailbox.

The customer's IT may still need to allow-list the sender if their filter quarantines new senders. That
goes in the partner guide.

| Option | How | Deliverability | Cost (list prices; check when choosing) | Notes |
|---|---|---|---|---|
| **Amazon SES**, ap-southeast-1 (Singapore) | SMTP or API, from the brain container | good once out of the sandbox, with DKIM and DMARC on our subdomain; dedicated IP not needed at this volume | about US$0.10 per 1,000 emails | the recipient address and code are processed in Singapore, the same region as the VM. Needs an AWS account and a production-access request (1–2 days) |
| **Postmark** (transactional only) | SMTP or API | very good: transactional-only shared pools, fast delivery | about US$15 per month for 10,000 | US-hosted (recipient address and code go to the US). Simplest to set up |
| Microsoft 365 (int3's own tenant) | Graph `sendMail` from a mailbox (SMTP AUTH is being retired in Exchange Online) | fine at low volume | included in a mailbox licence | per-mailbox sending limits; app permission `Mail.Send` must be scoped to one mailbox; mixes sign-in codes into a human mailbox |
| Google Workspace SMTP relay | SMTP relay | fine at low volume | included in Workspace | daily relay limits; int3 has no Workspace for this today |

**Recommendation: Amazon SES in ap-southeast-1**, behind an **SMTP interface** in the brain:
- it keeps the recipient address and code in Singapore, next to the VM;
- it is the cheapest;
- it separates transactional mail from people's mailboxes.

**Postmark** is the fallback if a non-AWS account is preferred. Because the brain only speaks SMTP
(`MAIL_SMTP_HOST`, `MAIL_SMTP_PORT`, `MAIL_SMTP_USER`, the password from Secret Manager like the other
secrets, `MAIL_FROM`), changing provider is a config change. The local test fake (Mailpit, §7) speaks the
same SMTP. No account is created by this design (§10, D1, D2).

**Slow, bounced or never-arriving email:**
- The launcher says: "We've sent a code to the address you entered, if it belongs to an int3 user. It
  can take a minute. Check junk or quarantine." **Send a new code** appears after 60 s.
- A send failure is retried by the background task 3 times over about 30 s, then audited as
  `send_failed`. The user is not told: telling them would reveal that the email exists.
- Bounces and complaints come back from the provider (SES: SNS notification; Postmark: webhook) to a
  receiving route that only writes `bounced` audit rows. This is phase B2: B ships without it, and ops
  reads bounces in the provider console meanwhile.
- `signin-stats` shows sent versus verified per tenant, so a customer whose filter eats the codes shows
  up as "sent, never verified".

**The email:**
- subject: "Your int3 sign-in code";
- body: the code, "It expires in 10 minutes", the never-share warning, and "If you didn't ask for this,
  ignore this email";
- plain text plus a minimal HTML part, no links and no images;
- no company data and no tenant name (the tenant name could help a phisher).

## 4. Where it lives

**Routes** (`backend/app/launcher/routes.py`, launcher auth section):

| Route | Auth | Edges |
|---|---|---|
| `POST /launcher/auth/email/start` | none (rate-limited) | local edge; hosted edge per §10, D5 |
| `POST /launcher/auth/email/verify` | the challenge id | local edge; hosted edge per §10, D5 |
| (C) `POST /launcher/auth/microsoft/finish` | an authorisation code with PKCE | same as above |
| (B2) `POST /launcher/mail/events` | the provider's signature | **neither edge**: a separate allow-listed path on Caddy for the provider, or polling. Decided with D1 |

**Allowlist changes:** add two lines to `launcher-edge-local.allowlist` (and to `launcher-edge.allowlist`
if D5 says hosted too):
```
POST /launcher/auth/email/start   # M6: ask for a sign-in code (same answer for every email)
POST /launcher/auth/email/verify  # M6: code -> device session
```
`test_route_proxy.py` gains cases so each edge refuses what the other doesn't serve.
`tenants.signin_methods` gates the routes per tenant (§5): an edge allows a route, and the tenant decides
whether its users may use it.

**Client IP for per-IP limits:** today the brain never sees the caller's address:
- Caddy removes `X-Forwarded-*` on purpose, because Hermes trusts loopback peers;
- `route_proxy.py` reaches the brain from the compose network.

M6 adds **one header that only our own hops set**:
1. Caddy sets `X-Int3-Client-IP` from `{remote_host}` and overwrites any value the client sent.
2. `route_proxy.py` forwards that header only on the two sign-in routes and drops it everywhere else.
3. The brain trusts it only from the edge containers.

Covered by `test_render_caddy.py` and `test_route_proxy.py` (§10, D12). Without it, per-IP limits fall
back to a single global bucket, which is safe but coarse.

**Launcher screens** (`launcher/ui`, Rust commands in `src-tauri/src/api.rs`):

1. **Sign in.**
   - Text: "Sign in to int3".
   - Field **Work email** (type email, autofocus).
   - Button **Send code**.
   - Below: a divider and, once C ships, the button **Sign in with Microsoft**.
   - At the bottom: a small link "Have an invite link?", which opens today's invite field while invites
     are allowed.
2. **Enter code.**
   - Text: "Enter the 6-digit code we sent to <the email typed>. It expires in 10 minutes."
   - One code field: numeric, 6 characters, accepts a paste of the whole code.
   - Button **Sign in**.
   - Links: **Send a new code** (enabled after 60 s), **Use a different email**.

Errors are plain and never reveal existence:

| Situation | Message |
|---|---|
| wrong code, n tries left | "That code isn't right. You have n tries left." |
| code dead, expired or used | "This code can't be used any more. Send a new code." |
| rate limited (429) | "Too many attempts from this network. Try again in an hour." |
| offline | "Can't reach int3. Check your internet connection." |
| tenant has email codes turned off (§5) | the same "That code isn't right" path. The admin tells their users which method to use |

The code lives only in the code field and is sent once. The challenge id stays in memory, not on disk.

Launcher version: **0.3.0**, which keeps the invite screen behind "Have an invite link?". 0.2.x users get
it through the self-updater. The hosted pilot's 0.1.1 is unaffected.

## 5. Migration

- **Phase 1 (ship B):**
  - new column `tenants.signin_methods text[]`, defaulting to `{invite}` (audit of 3314c59): every tenant,
    existing or new, stays invite-only until an operator runs
    `admin set-signin-methods --tenant T invite,email_code` for it;
  - invites keep working exactly as today;
  - devices already signed in are untouched (sign-in method only matters at sign-in);
  - the launcher shows the email screen first, with invites one click away.
- **Phase 2 (per tenant, when the admin is ready):**
  - `admin set-signin-methods --tenant T email_code` (later `email_code,microsoft`) turns invites off for
    that tenant;
  - `/auth/invite` then refuses that tenant's invites with the generic 401;
  - unused invites are expired in the same transaction, so nothing old lingers;
  - devices stay signed in.
- **Cleanup (later):** once no tenant allows invites, the launcher hides the link. The invite code
  stays, for an operator-only emergency path.

The never-expiring invite option (`--no-expiry`, commit `fc1eb0a`, not deployed) is a stop-gap that M6
makes unnecessary. Keeping or dropping it is decision D8.

## 6. C later: "Sign in with Microsoft" (effort only, no build)

**What Entra needs:**
- One **app registration** in int3's own Entra tenant:
  - type: multi-tenant ("Accounts in any organizational directory");
  - **public client** (a desktop app has no secret), with **PKCE** and a **loopback redirect**
    (`http://127.0.0.1` on an ephemeral port; Entra accepts any port for loopback on public clients);
  - delegated scopes `openid profile email` only (no Graph data access).
- **Admin consent:** many customer tenants block user consent, especially for apps from an **unverified
  publisher**, which int3 is today (M5-D11). So each customer's admin either:
  - consents once through the admin-consent URL (one click, low-privilege scopes); or
  - int3 completes **Microsoft publisher verification**, which needs a Microsoft AI Cloud Partner Program
    (MPN) ID, so that users can consent themselves where their tenant allows it (§10, D10).

**Matching a Microsoft user to an int3 tenant:**
1. The ID token's issuer must be `login.microsoftonline.com/<tid>/v2.0` with a valid signature (JWKS).
   Its `tid` must equal `tenants.ms_tenant_id`, which already exists in the control schema and is used by
   the web sign-in.
2. The identity is then bound to **`tid:oid`** (`identities.ms_subject`, already there), **not** to the
   email. The `email` and `preferred_username` claims can be changed by a tenant admin (the "nOAuth"
   pattern), so they are used only **once**, to find the identity an admin added: the email must match
   **and** its domain must be one of the tenant's verified email domains. From then on `tid:oid` is
   authoritative. `backend/app/auth/oidc.py` already does exactly this for the web app (`tid` required,
   subject `"<tid>:<oid>"`, issuer templated per `tid`), so C reuses it rather than reinventing it.
3. Optionally, Entra's `xms_edov` claim (the email domain is owner-verified) adds a further check (verify
   availability when building).

**Why B already fits:** C produces the same "verified identity for tenant X, user U" and calls the same
`open_device_session(..., method="microsoft")`. It adds one route (`/auth/microsoft/finish`; the launcher
opens the browser to the authorise URL itself), one Rust loopback listener, and one button on the same
screen. The audit, `signin_methods` gating, lockout-free design (Microsoft enforces the customer's own MFA
and conditional access), revocation and device list are all B's, unchanged.

**Effort for C:** about 4–6 days:
- app registration and consent flow: 0.5 day;
- launcher loopback, PKCE and browser hand-off: 2 days;
- backend route reusing `oidc.py`: 1 day;
- tests with the existing `mock-oidc` dev container: 1 day;
- a real-tenant check with a test Entra tenant: 0.5–1 day;
- plus publisher verification if chosen (elapsed time, mostly waiting).

## 7. Effort for B and the test plan

| Part | Effort |
|---|---|
| Schema (control v10): `signin_challenges`, `signin_audit`, `tenants.signin_methods`, `launcher_devices.method`; grants to the runtime role | 0.5 d |
| `open_device_session` refactor; `start` / `verify`; HMAC; limits; lockout; deactivation closing (D9) | 3 d |
| Mailer (SMTP interface, background send with retry, the email text); config and secret | 1 d |
| Client-IP header (Caddy, route_proxy, brain) and allowlists | 1 d |
| Admin commands: `add-user`, `set-signin-methods`, `signin-unlock`, `signin-stats` | 1 d |
| Launcher 0.3.0: two screens, Rust commands, errors | 2 d |
| Tests (below) and a local end-to-end with the real launcher | 2 d |
| RUNBOOK, partner-guide section ("Signing in"), release | 0.5 d |
| Provider setup and DNS (after D1/D2): account, domain verification, SPF/DKIM/DMARC, leaving the SES sandbox, a deliverability check into an M365 and a Gmail inbox | 1 d active, plus 1–2 days waiting |
| **Total for B** | **about 12 days** (B2 bounce handling: +1 d) |

**Test plan** (synthetic data only; no real mailbox):

- **A local fake mail server: Mailpit** in the compose `dev` profile (SMTP in, HTTP API to read messages),
  like `mock-oidc`. Tests read the code from Mailpit's API; nothing leaves the PC. Emails are the seed's
  `@brindlewood.example` addresses.
- **Backend (`tests/test_signin_email.py`):**
  - The happy path: start, read the code from Mailpit, verify, get tokens, call `/launcher/me`.
  - The device appears in Account, and revoking it ends it.
  - **Enumeration:**
    - unknown, inactive, cancelled-tenant and email-codes-off emails get byte-identical `start`
      responses;
    - `verify` on their challenges matches a real wrong code;
    - the `start` time for known and unknown emails stays within a bound (the sending runs after the
      response).
  - **Codes:**
    - expiry (time moved forward in SQL);
    - single use;
    - one live code per email;
    - 5 attempts then dead;
    - the HMAC is not a plain hash (stored value ≠ sha256(code)).
  - **Limits:**
    - per-email send limits (nothing sent past the limit, the same 200);
    - per-IP 429s;
    - lockout after 3 dead codes, and `signin-unlock`;
    - the global circuit breaker.
  - **Leavers:**
    - a deactivated user cannot start;
    - their existing device gets 401 on the next launcher and brain call (already true), and with D9 its
      refresh is refused and the device shows as signed out;
    - `revoke-user` ends everything.
  - **Gating:** `signin_methods` without `invite` refuses invites and expires unused ones; existing
    devices survive.
  - **Logs and audit:**
    - a `caplog` scan over the whole flow finds no email, code or challenge id;
    - the audit rows have the right events and no plaintext.
- **Edges:** the `test_route_proxy.py` allowlist cases; client-IP header cases in `test_render_caddy.py`
  and `test_route_proxy.py` (a client-sent value is overwritten, and the header is dropped on other
  routes).
- **Launcher:** Rust unit tests for the new commands (no code persisted).
- **UI:** the UAT driver (`uat.py`) runs both screens against the local stack plus Mailpit, including
  "Send a new code" timing and each error message.
- **No CI** (as for every milestone so far): `scripts/run-tests.sh backend proxy caddy shell`, plus
  `cargo test`.

## 8. Data model (sketch)

```sql
-- control v10
ALTER TABLE tenants ADD COLUMN signin_methods text[] NOT NULL DEFAULT '{invite}';  -- email_code per tenant
ALTER TABLE launcher_devices ADD COLUMN method text NOT NULL DEFAULT 'invite';

CREATE TABLE signin_challenges (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),  -- the opaque challenge returned to the launcher
    email_key   text NOT NULL,          -- HMAC(server key, lower(email)): limits and lockout, never the email
    ip_key      text,                   -- HMAC of the client IP (when known)
    tenant_id   text, user_id text,     -- NULL when the email is not an active user (enumeration-safe)
    code_mac    text,                   -- HMAC(server key, id || code); NULL when nothing was sent
    attempts    int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    consumed_at timestamptz, dead_at timestamptz
);
CREATE TABLE signin_audit (id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(),
    method text NOT NULL, event text NOT NULL, tenant_id text, user_id text,
    email_key text, ip_key text, device_id uuid, detail text);   -- counts and labels only
```

Challenges older than 24 h are deleted by the daily retention timer. The audit is kept per D11.

## 9. What stays exactly as it is

- device rows, the access and refresh tokens, refresh rotation with reuse detection;
- the brain token and the local-mode posture gate, memories, Review;
- `cancel-tenant`, `reinstate-tenant`, `revoke-user` (plus D9);
- the hosted pilot (0.1.1) and every existing signed-in device.

## 10. Decisions needed

| # | Decision | Recommendation |
|---|---|---|
| D1 | Email provider | **Amazon SES, ap-southeast-1** (cheapest; data stays in Singapore); Postmark as the simpler fallback |
| D2 | Sending domain | a dedicated subdomain of int3's own domain, with SPF, DKIM and DMARC (quarantine, then reject) |
| D3 | Who adds users, and restricting emails to a tenant's domains | the operator CLI `add-user` now; a per-tenant list of verified email domains that `add-user` enforces (catches typos, and C reuses it); a tenant-admin screen later |
| D4 | Code parameters | 6 digits, 10 min, 5 attempts, 1/60 s, 5/h, 10/day per email, 24 h lockout after 3 dead codes, plus an ops alert. Or 8 digits for 100× margin |
| D5 | Hosted edge too? | **yes**: sign-in isn't mode-specific and the hosted pilot benefits later. Harmless for 0.1.1, which never calls it |
| D6 | Device cap per user | 5 active devices; the oldest must be signed out first (the Account screen shows them) |
| D7 | Switch user | unchanged: it revokes this device (no shared-PC "remembered users") |
| D8 | Invites | default `{invite}` (changed after the audit of 3314c59; email codes on per tenant with `set-signin-methods`); turn invites off per tenant after its users have signed in once. **Drop the never-expiring invite** (`fc1eb0a`, not deployed) since M6 replaces it, or deploy it only as a stop-gap |
| D9 | Leavers' existing devices (data access already stops at once) | **both**: deactivation revokes all the user's devices in the same transaction, **and** refresh also requires `users.active`, so nothing keeps rotating (defence in depth) |
| D10 | C: consent | per-customer admin consent for the pilot; start Microsoft publisher verification (needs an MPN ID) in parallel |
| D11 | Sign-in audit retention | 1 year, like the ingestion audit |
| D12 | Client IP | Caddy sets `X-Int3-Client-IP`, forwarded by the edge on the sign-in routes only |
| D13 | Order | B (about 12 d), then B2 bounces (+1 d), then C (4–6 d) |
