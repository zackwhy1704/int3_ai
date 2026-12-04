# M5: Teams and email feed the brain (Microsoft 365), design only

Status: design, 2026-12-04. No code, no Azure or Microsoft 365 resources created. M4 (Slack/Telegram) is dropped;
`docs/M4_MESSAGING_DESIGN.md` stays as a record.

Citations:
- **Our repo:** `path:line` at commit `0515861`.
- **Microsoft Learn:** "MS Learn" plus the page's own *updated* date, as read on 2026-12-04.
- **Anthropic pricing and policy:** "Anthropic" plus the page.

"To test" marks what the docs don't settle; those go to the developer-tenant tests in §9.

## In plain language

Companies already decide things in a few shared places: an `ops@` shared mailbox, a `#warehouse` Teams channel.
M5 reads **only those named places**. A model pulls out candidate facts ("dock closes 6pm"), and each one goes
to the right scope owner as a **proposal**, exactly like a fact a colleague proposes in Hermes today. Nothing
becomes company knowledge until the owner approves it in the int3 app (or in Hermes chat).

The safeguards are in the plumbing, not the prompt:
- Microsoft itself limits int3 to the named mailboxes and to the teams where an owner installed our app.
- int3 never stores raw emails.
- Anything that looks like salary, HR, health or a password is quarantined. It's never proposed and never
  sent to the AI model.
- Cancelling the company stops the feed and deletes its pending items at once.

**Decided: phase 0 first** (§7). That's **≈ 15–16 working days**: the forwarding source, the ingest core, the
quarantine and the approval page. Staff forward an email to a per-company int3 address and it becomes a
proposal. It needs no Microsoft admin consent, and it proves whether owners actually approve what email
produces. The Microsoft 365 connector is **≈ 17–18 more days** (≈ 33 in total), built only if phase 0 shows
that value.

**Processing location (sales must state it):** ingestion sends email text to int3's AI provider, whatever
model the company chose for chat (§4.1).

## 1. Reuse: today's capture path, and how Microsoft 365 content enters it

### 1.1 What exists

| Piece | Where | What it does |
|---|---|---|
| Claims are append-only | `backend/app/schema.sql:59-92` (trigger `:78-92`, `:105-107`) | A value never changes. A new value inserts a row and sets the old row's `superseded_by`. The key is (scope, subject, attribute, condition) (`claims.py:7-9`, `schema.sql:74-76`) |
| Source authority | `schema.sql:39-47` | `document` > `chat` > `note` / `workflow`. An approved proposal is a `workflow` record |
| Extraction | `backend/app/claims.py:20-37` (prompt), `:81-110` (`extract`) | One model call per passage returns (subject, attribute, condition, value, quote). It reuses existing key wording (`:33-36`), and **drops any claim whose quote isn't verbatim in the passage** (`:98-100`) |
| Supersede judgement | `claims.py:113-124` | Equal normalised values mean "unchanged". Otherwise a narrow model call decides same-fact vs changed. `record()` `:127-167` handles new, unchanged, superseded and out-of-order "historic" values |
| Proposals | `schema.sql:109-140`, `capture.py:108-126` | A pending proposal is **never retrieved** by the brain (`schema.sql:110-111`). The proposer and timestamps come from the server. The rate limit is per proposer per hour (`capture.py:110-117`, `config.py:18`, default 30) |
| Review | `capture.py:147-155` (owner, and member of the scope), `:158-177` (list with the conflicting active claim), `:187-190` (self-approval denied unless the scope opts in, `schema.sql:142-144`) | Only the scope owner reviews |
| Approve | `capture.py:193-212` → SQL `approve_workflow_proposal` `schema.sql:170-210` (SECURITY DEFINER; the runtime role can only EXECUTE it) | Writes the document, chunk and claim, supersedes the old claim, and returns 409 when the active claim has `document` authority unless `supersede_anyway` |
| Statement text | `schema.sql:151-156` `capture_statement` | The one builder for the stored, embedded and shown text |
| Surfaces | MCP/HTTP `api/v1.py:588-637` (`proposal_preview`, `propose_claim`, `proposals`, `approve_proposal`, `reject_proposal`); operator CLI `tenants/proposals.py:1-8` | Hermes chat approval uses these |
| Model and embeddings | `llm.py:8` (`claude-sonnet-5-5` default), `:15-29` structured JSON; `embed.py:6` (bge-small, 384-d, runs locally in the container) | |

### 1.2 How Microsoft 365 content enters the same path

```
source (mailbox folder / channel)
  → item: one email (thread-aware), or one channel "window" (a root post + its replies, closed after 2 h quiet)
  → normalise (HTML→text, strip signatures, quoted history and disclaimers)
  → filters (§3.2): sender domain, folder, attachments
  → sensitive check, rules first (§3.3): hit → QUARANTINE (no model call, no proposal)
  → extract (claims.extract with a source-aware prompt; quote must be verbatim)
  → model's own sensitive flag / confidence (§6): flagged → QUARANTINE, low confidence → drop
  → noise control (§6): duplicate of an active claim → drop; same pending key and value → merge evidence;
    changed value → proposal marked "would replace …"; per-source daily cap
  → proposals row (status pending), proposer = the source
  → scope owner reviews in the int3 app or in Hermes chat → approve_workflow_proposal (unchanged)
```

Never straight into claims: the ingest worker's database role gets INSERT on the new ingest tables and EXECUTE
on one new SECURITY DEFINER function, `propose_from_source(...)`, and nothing on `claims`, `documents` or
`chunks`. That's the same pattern as `approve_workflow_proposal` (`schema.sql:158-169`).

### 1.3 Schema additions (tenant DB unless noted)

- **`ingest_sources`** (control DB):
  - id, int3 tenant, M365 tenant ID;
  - kind (`mailbox_folder` | `channel` | `forward`);
  - Graph IDs: mailbox UPN + folder ID, or team ID + channel ID;
  - target int3 **scope**;
  - filters, daily cap, state (`active` | `paused` | `revoked`), delta link / watermark.

  One source feeds exactly one scope, chosen by the tenant admin.
- **`ingest_items`:**
  - source, Graph item ID **hash**, received/modified time, web link;
  - normalised text (needed to check quotes and as evidence), `expires_at`;
  - outcome (`proposed` | `duplicate` | `quarantined` | `filtered` | `capped` | `low_confidence` |
    `deleted_at_source`).

  No raw MIME, no attachments.
- **`proposal_sources`:** proposal ID, item ID, web link, label (`Email: ops@`, `Teams: #warehouse`). Several
  items can back one proposal (merged evidence).
- **Proposer.** `proposals.proposer_user_id` is a NOT NULL FK to `users` (`schema.sql:128`). Decision M5-D3:
  - **(a)** One inactive synthetic user per source (`name` = "Teams: #warehouse", e-mail `@ingest.invalid`,
    no memberships, can't sign in). No change to `approve_workflow_proposal`. The record's title becomes
    "ops workflow — 2026-12-04 — Teams: #warehouse" (`schema.sql:196-197`). The self-approval rule still holds,
    and the existing per-proposer rate limit becomes a per-source limit for free.
  - **(b)** Make the column nullable, add a `source_id` with a CHECK that exactly one is set, and change the
    approve function.

  **Decided: (a).**
- **Audit:** `ingest_audit` (control DB, append-only like `brain_audit`). See §8.4.

## 2. Microsoft 365 access

### 2.1 App registration

- **One multi-tenant app** registered in int3's own Entra tenant ("int3 knowledge ingest").
- **Credential:** a certificate (not a client secret). The private key lives in Secret Manager (§8.1).
- **Token:** client-credentials flow against each **client's** tenant authority, so one app works for every
  company and holds no per-client secret.

### 2.2 Minimum permissions

**(a) Named shared mailboxes only: application access, scoped in Exchange.**
- Application permission `Mail.Read` (Graph). `Mail.ReadBasic.All` would suffice for delta but excludes
  `body` (MS Learn, "message: delta", updated 2026-11-13, permissions table; "RBAC for Applications in Exchange
  Online", updated 2026-10-27: `Application Mail.ReadBasic` excludes "body, previewBody, attachments").
- **Grant it through Exchange RBAC for Applications, not through Entra consent.**
  - The Exchange admin creates a **management scope** and assigns the role `Application Mail.Read` to our
    service principal with `-CustomResourceScope`.
  - RBAC for Applications "replaces Application Access Policies" (MS Learn RBAC for Applications, updated
    2026-10-27, Overview).
- **The trap:** if `Mail.Read` is *also* consented in Entra, the grants are unioned and the scoping does
  nothing (same page, FAQ "Why does my application still have access…").
  - So our app registration requests **no** Graph application mail permission.
  - Admin consent only creates the service principal (§2.3).
- **Delegated permissions are rejected for this:** they'd need a signed-in user whose own access spans the
  mailbox, and would stop when that person leaves.

**(b) Named Teams channels only: resource-specific consent (RSC).**
- RSC application permission **`ChannelMessage.Read.Group`**, "Read and receive all of this team's channel
  messages", app-only (MS Learn, "Resource-Specific Consent", updated 2026-11-02, table "RSC permissions for
  teams and channels").
- It is granted by **installing our Teams app in a team**. "Only administrators or resource owners can grant
  app-only RSC permissions" (same page, "Access scenarios"). Tenant-wide controls for Teams RSC sit in the
  Entra admin center (same page, RSC modes table).
- **Limit:** RSC is per *team*, not per channel. The app "automatically extend[s] to all of the team's
  channels except private and shared channels", and reaches private/shared channels only where it is
  explicitly added (same page, "RSC permissions for teams and channels").
  - **Decided (M5-D4): a dedicated knowledge team is required.** The boundary is Microsoft's (where the app is
    installed), not int3's.
  - int3 reads every standard channel of that team and does **no channel filtering of its own**.
  - The admin guide says: put only knowledge channels in that team; never install the app in a general team.
- **Reading:** `GET /teams/{team}/channels/{channel}/messages` accepts `ChannelMessage.Read.Group` as its
  least-privileged application permission, returns up to 50 messages per page, and supports
  `$expand=replies` (MS Learn, "List channel messages", updated 2026-04-10).
- **Rejected:** tenant-wide `ChannelMessage.Read.All` (every channel of every team).
- **Cost:** "Starting August 25, 2025, the Teams APIs are no longer metered" (MS Learn, "Metered APIs and
  services", updated 2026-04-03). No billing setup is needed.

### 2.3 What the client's admin clicks, and what they see

| Step | Who | What they do | What they see |
|---|---|---|---|
| 1 | Global Admin or Privileged Role Admin | Open int3's admin-consent link `https://login.microsoftonline.com/{tenant}/adminconsent?client_id=…` (MS Learn, "Grant tenant-wide admin consent", updated 2026-08-27, "Construct the URL…") | The consent screen with our app name, the publisher (verified or "unverified", to test), and **only** "Sign in and read user profile". This creates our service principal in their tenant |
| 2 | Exchange admin (Organization Management) | Put the chosen shared mailboxes in a mail-enabled security group `int3-ingest`, then run three cmdlets: `New-ServicePrincipal`, `New-ManagementScope -RecipientRestrictionFilter "MemberOfGroup -eq '<group DN>'"`, `New-ManagementRoleAssignment -App <sp> -Role "Application Mail.Read" -CustomResourceScope <scope>` | PowerShell only; no portal UI today (RBAC for Applications page, "Configuration Instructions", migration steps; nested group members are out of scope). Changes take 30 min – 2 h (page "Limitations") |
| 3 | Exchange admin | `Test-ServicePrincipalAuthorization -Identity <sp> -Resource <mailbox>` | `InScope True` for each chosen mailbox, `False` for a personal one. We ask for this screenshot as proof |
| 4 | Teams admin | Allow our custom app (upload it to the org catalogue), and allow team owners to consent to RSC | Teams admin center / Entra settings (to test: exact screens) |
| 5 | Team owner | Add the int3 app to the knowledge team (or private channel) | Teams' install dialog listing the RSC permission ("Read and receive all of this team's channel messages") |
| 6 | int3 tenant admin | In int3, map each mailbox folder and channel to an int3 scope, and set the filters and cap | int3 admin commands (later a page) |

int3 supplies a one-page admin guide with these steps and the exact cmdlets.

### 2.4 Change notifications vs delta polling

Our VM accepts only 443 through Caddy (`deploy/gcp/infra.sh:26`; Caddy sites rendered by
`deploy/gcp/vm/lib.sh:71`).

| | Webhooks (change notifications) | Delta / polling |
|---|---|---|
| Inbound | A new **public** HTTPS POST route that must answer the validation handshake within 10 s and every notification within 3 s, or Microsoft marks it "slow" then "drop" and loses notifications for good (MS Learn, "Receive change notifications through webhooks", updated 2026-04-22) | None: outbound only |
| Renewals | Subscriptions last ≤ 3 days for Teams `chatMessage` and < 7 days for Outlook `message` (< 1 day with resource data). Teams subscriptions over 1 h need a `lifecycleNotificationUrl` (MS Learn, "subscription resource type", updated 2026-09-17) | None. The delta link is stored |
| Message content | Either encrypted resource data (needs our encryption certificate) or a GET per notification (MS Learn, "Teams chatMessage change notifications", updated 2026-04-03) | Comes back in the delta page |
| Latency | Under a minute | The poll interval (10 min proposed). Fine for knowledge that waits for an owner anyway |
| Deletions | `deleted` change type | Mail delta returns `@removed` with `reason: deleted` (message delta page). For Teams, `deletedDateTime` on a re-read (to test whether polling sees it) |

**Recommendation: polling.**
- **Mail:** `GET /users/{mailbox}/mailFolders/{id}/messages/delta`, filtered by `receivedDateTime ge <start>`,
  stored `@odata.deltaLink`, every 10 min.
- **Teams:** page `…/channels/{id}/messages?$expand=replies` (sorted by the last change in each reply chain)
  until older than the watermark.
- Nothing new is exposed on 443, nothing to renew, and no "drop" state.
- Revisit webhooks only if a customer needs sub-minute freshness.

## 3. Scope and privacy

### 3.1 What is read

- **Only** mailbox folders and channels an int3 admin mapped to a scope.
- **Never personal inboxes:**
  - Microsoft refuses them (the RBAC scope covers only group members).
  - int3 refuses them too: the worker calls only configured mailbox and folder IDs, and checks each response's
    mailbox against the source row.
- **Default folder:** a dedicated folder (`Inbox/int3`) that a mail rule fills, not the whole Inbox (M5-D5).

### 3.2 Filters (per source)

- **Sender domains:** default the company's own verified domains, so customers' and vendors' emails are
  dropped unless the admin adds their domains.
- **Folder, or Teams channel ID:** the source *is* the filter.
- **Attachments:** off by default. If on: text extracted from PDF and DOCX only, ≤ 2 MB, run through the same
  sensitive check.
- **Skip list:** automated senders (`no-reply`), calendar items, NDRs and Teams system events (`messageType` ≠
  `message`).
- **Subject or keyword exclude list.**

### 3.3 Sensitive content: quarantine, never propose

**Rules first, model second.** The rules run on our server before any model call; an item they catch never
reaches the model. They can't recognise everything, so the model sees whatever they let through, including
sensitive text they missed. Its own flag is the second net, not a guarantee.

**Layer 1: rules, on our server, before any model call.**
- **Singapore IDs:** NRIC/FIN (`[STFGM]\d{7}[A-Z]` plus checksum); passport numbers in context.
- **Payment data:** card numbers (Luhn), IBAN, bank account numbers in context ("account no").
- **Credentials:** `password:`/`pwd`, OTPs, private-key headers, token formats (AWS, GitHub, Slack, Anthropic,
  JWT).
- **Pay:** salary words (`salary|bonus|increment|payslip|CPF|compensation`) near money amounts.
- **HR and medical:** `disciplinary|termination|resign|MC|medical|diagnos|pregnan|grievance|performance
  review`.
- **Bulk personal data:** more than N e-mail addresses or phone numbers in one item.

A hit sets the item to **quarantined**. The model never sees it and no proposal is made.

**Layer 2: the extraction call's own judgement.**
- The schema gains `sensitive: {category, reason}`. A flagged item is quarantined the same way, and its
  claims are discarded.
- By then the model has already seen the text: layer 2 limits what is *kept*, not what the provider sees.

**What a quarantined item keeps:**
- source, time, web link, category, and the rule or model reason;
- **no text**. Its text is deleted when it's quarantined.

The admin sees "3 items quarantined (pay ×2, credential ×1)" with links that open the item in Outlook or Teams
under the admin's own Microsoft rights. **A quarantined item is never released** (M5-D6). If the fact matters,
someone proposes it in Hermes in their own words.

### 3.4 PDPA (Singapore) notes

These are notes, not legal advice. Source: PDPC Advisory Guidelines on Key Concepts (rev. 17 May 2022) and on
Selected Topics (rev. May 2024).

- **Our role.** int3 processes for the client under contract, so we're a **data intermediary**. A data
  intermediary is generally subject to the Protection, Retention Limitation and Data Breach Notification
  obligations; the client keeps the others: consent, purpose, notification, access and correction.
- **What the client must do.** Tell staff, and anyone who writes to `ops@`, that the mailbox feeds the company
  knowledge base (purpose and notification). The admin guide includes suggested wording.
- **Retention limitation.** The PDPA sets no fixed period, so we set short ones (§3.5).
- **Transfer limitation (s 26).**
  - The VM is in Singapore (asia-southeast1).
  - The AI provider is the cross-border leg: Anthropic API, US by default.
  - We document Anthropic's commitments (no training on API data by default; 30-day deletion; §4) as the
    "comparable protection" basis.
  - US-only inference is an option at 1.1× price (Anthropic pricing, "Data residency pricing"). It doesn't
    keep data in Singapore.
- **Breach notification.** We notify the client as soon as practicable. The client assesses whether it's
  notifiable (≥ 500 individuals means the PDPC must be told).
- **Data minimisation is the design:** named sources, rules-first quarantine, no raw storage, short expiry.

### 3.5 What is stored, and for how long

| Data | Stored? | How long |
|---|---|---|
| Raw email (MIME, headers, attachments) | **No** | Not at all |
| Normalised text of an item | Yes, in the tenant DB `ingest_items.text` | Until its proposals are decided, max **14 days**. Then the text is nulled and the metadata kept |
| Text of a quarantined, filtered or duplicate item | **No** (nulled at that decision) | Metadata 90 days |
| Approved fact | The claim's statement plus a quote ≤ 500 chars (`capture.py:35`, `:119`), with source label and link | Company knowledge, append-only |
| Delta links, watermarks | Control DB | While the source is active |
| Audit rows | Control DB, no content | 1 year (M5-D7) |

### 3.6 Deletion at the source

- When delta returns `@removed` (mail) or a re-read shows `deletedDateTime` (Teams):
  - the item's text is deleted at once;
  - its **pending** proposals are withdrawn (a new status `withdrawn`; the owner sees "source deleted").
- An **approved** claim is company knowledge the owner adopted. Claims are append-only (`schema.sql:78-92`).
  Options (M5-D8):
  - **(a, decided)** Flag it to the owner ("its source email was deleted: keep, or retire?"). Retire =
    supersede with a "retired" record. The claim stays unless the owner retires it.
  - **(b)** Auto-retire.
  - **(c)** Ignore.
- **Decided (M5-D8): (a), flag to the owner.**
- An approved claim's quote can hold a person's words. **No "redact quote" command yet** (M5-D8): an erasure
  request is handled by the owner retiring the claim. The quote stays in the append-only history until a
  redact path is designed.

### 3.7 Purge when a company cancels

`cancel-tenant` (`backend/app/launcher/admin.py:99`, `:182-199`) gains these steps, all immediate:
1. Every `ingest_sources` row goes to `revoked`; polling stops.
2. `ingest_items` text and every quarantine record are deleted.
3. Pending source proposals are withdrawn and their text purged.
4. The M365 tenant mapping is deleted.
5. The admin is told to remove our service principal and Exchange role assignment (we can't do it for them).

Approved claims follow the tenant's existing retention. Memories purge after `MEMORY_RETENTION_DAYS`
(`config.py:73`, `memory.py:116-125`); M5 adds nothing longer.

## 4. Model, key, cost and what the AI provider sees

- **Model:** Claude Sonnet 5.5 (`claude-sonnet-5-5`, already our default, `llm.py:8`) for extraction and the
  supersede judge, with effort `low`. Claude Haiku 5.5 is an option for the judge only, after an eval on
  `supersede_eval.py` cases. Opus isn't needed.
- **Whose key (decided, M5-D1): int3's key**, to be held by the partner company. Until then, the existing key
  is used on synthetic data only. Local-mode tenants have no server-side key of their own
  (`launcher-edge-local.allowlist:6-7`).

**Cost per 100 emails** (Anthropic pricing page, read 2026-12-04):
- Sonnet 5.5 costs $2 / $10 per MTok input / output; cache reads $0.10; Batch API −50 % ($1 / $5).
- Haiku 5.5 costs $0.10 / $0.50 for prompts ≤ 100K tokens.
- Assumptions: about 1,300 tokens of email after cleaning; the instructions plus the scope's existing keys
  (`claims.py:82-89`) about 2,200 tokens, cacheable; about 600 output tokens including thinking at low effort;
  1 judge call per 5 emails (~200 in / 20 out).

| Model / mode | Input | Output | Total / 100 emails |
|---|---|---|---|
| Sonnet 5.5, no cache | 350K × $2 = $0.70 | 60K × $10 = $0.60 | **≈ $1.30** |
| Sonnet 5.5, prefix cached | 130K × $2 + 220K × $0.10 = $0.28 | $0.60 | **≈ $0.90** |
| Sonnet 5.5, Batch API | $0.35 | $0.30 | **≈ $0.65** (results within hours; fine for knowledge) |
| Haiku 5.5 | 350K × $0.10 = $0.035 | 60K × $0.50 = $0.03 | **≈ $0.07** (quality to be shown on our eval) |

So a company sending 1,000 qualifying items a month costs about **$7–13** on Sonnet 5.5. These are estimates;
the dev-tenant run measures real token counts (T12).

**What the AI provider sees:**
- the cleaned text of an item that passed the filters and the rules;
- the scope's existing claim keys (subject | attribute | condition);
- the extraction instructions.

**What it never sees:**
- quarantined items, attachments (unless enabled), the mailbox name or other headers, or anything from other
  sources or tenants.

**Anthropic's terms** (Anthropic Privacy Center, "Is my data used for model training?" and "How long do you
store my organization's data?"; found via search, to re-read before launch):
- inputs from the Anthropic API aren't used for training by default;
- they're deleted within 30 days, with stated exceptions (zero-data-retention agreements, usage-policy
  enforcement, legal requirements).

### 4.1 Processing location (sales must state it)

Ingestion is **server-side and uses int3's AI provider** (the Anthropic API; US processing by default, §3.4).
That holds **regardless of the model the company chose for chat**:
- A company whose Hermes runs a model **on its own PCs (Ollama or similar, local mode M3)** still has its
  ingested email text processed by the AI provider. "Nothing goes to an AI provider" is true for their chats,
  **not** for ingestion.
- Hosted or local mode makes no difference: ingestion never runs on the client's PC.
- What is sent is exactly the §4 list: the cleaned text of items that passed the filters and the quarantine
  rules, plus the scope's claim keys.

So:
- **Sales materials and the order form must state this.** Suggested wording: "Email and Teams ingestion is
  processed by int3's AI provider (Anthropic, United States), even if your assistant runs on a model on your
  own computers."
- Ingestion is **off until the company turns it on**: a source exists only when an int3 admin creates it.
- The partner guide says it in the same words.

## 5. The approval page in the int3 app

- **Who sees it:** a **Review** tab, shown only to users who own at least one scope (from `/launcher/me`). The
  badge is the pending count across their scopes.
- **Queue:** pending proposals per scope (the owner picks the scope), newest first. Each row shows:
  - the statement (`capture_statement`);
  - the quote, highlighted inside up to 300 chars of context;
  - the proposer label ("Email: ops@", "Teams: #warehouse", or a colleague's name for Hermes proposals);
  - the received time;
  - "Open source": the Outlook/Teams web link, opened in the browser under the owner's own Microsoft rights;
  - if one exists, the **conflict** ("would replace: dock closes 6pm (document: Warehouse SOP)") from
    `capture.py:136-144`;
  - merged evidence ("also in 2 other emails").
- **Actions:**
  - **Approve:** calls `capture.approve`. A document-authority conflict asks "replace anyway?", which sends
    `supersede_anyway`.
  - **Edit then approve:** the owner edits value or condition. The pending row is updated by the owner, the
    edit is recorded (`edited_by`, `edited_at`, original value kept in `proposal_sources`), then approved.
  - **Reject.**
  - **No batch approve and no batch reject** (decided, M5-D9): each fact is an owner's decision.
- **Badge and notification:** the launcher polls `GET /launcher/review/count` every 60 s while open, and on
  focus. **A Windows notification** shows when the count rises (decided, M5-D9).
- **API on the local edge:** new launcher-token routes in `routes.py`, added to
  `deploy/hermes/gated/launcher-edge-local.allowlist` after line 23:
  - `GET  /launcher/review/count`
  - `GET  /launcher/review/proposals`
  - `POST /launcher/review/proposals/*`, i.e. `/{id}/approve`, `/{id}/edit`, `/{id}/reject`.

  Each route calls the same `capture` functions, so owner, membership and self-approval checks stay where they
  are (`capture.py:147-155`, `:187-190`).

  **Local edge only** (decided, M5-D10). `test_route_proxy.py` proves the hosted edge refuses them.
- **Approval in Hermes chat still works:** `list_proposals` / `approve_proposal` / `reject_proposal`
  (`api/v1.py:608-637`) read the same table, so source proposals appear there with their source label. The SOUL
  rules (`local_policy.py` SOUL block) are unchanged.

## 6. Noise control

| Control | How | Reuses |
|---|---|---|
| Duplicate of an active claim | Same key, and `is_change()` false: drop, item outcome `duplicate` | `claims.py:121-124`, `capture.py:98-105` |
| Duplicate pending proposal | Same key and same normalised value already pending: attach this item as more evidence, no new row | new |
| Near-duplicate wording | Embed the statement; cosine ≥ 0.92 to an active claim of the scope: shown as "similar to …" (not dropped) | `embed.py` |
| Supersede ("dock now closes 7pm") | Same key, and `is_change()` true: a proposal marked **would replace**; approval supersedes atomically. Key reuse relies on the prompt's reuse rule (`claims.py:33-36`) | `schema.sql:187-206` |
| Older than the active claim | `received` before the active claim's `valid_from`: dropped as historic (mirrors `claims.py:140-162`) | — |
| Per-source daily cap | Default 20 proposals per source per day. Over the cap: the item is kept as `capped` and retried the next day, at most twice, then dropped | new |
| Confidence threshold | Extraction returns `confidence` 0–1 and a `kind` (rule/decision vs chatter or question). Proposals need ≥ 0.7 and `kind` = rule; the threshold is tunable per source | new |
| Verbatim quote | Already enforced: the claim is dropped if the quote isn't in the text | `claims.py:98-100` |
| Owner fatigue | If an owner rejects > 80 % of a source's proposals over 2 weeks, the source is auto-paused and the admin told | new |

## 7. Phase 0: a forwarding address (no admin consent)

**How it works:**
- Each tenant gets an address like `<scope-tag>+<random>@in.<our mail domain>`.
- A staff member forwards an email. A poller picks it up from a mailbox **int3 owns**:
  - outbound only, nothing new on 443;
  - decided (M5-D2): a Microsoft 365 Business Basic mailbox on the company domain, bought later;
  - the code reads it through a **pluggable source interface**, tested against a local fake mailbox until then.
- **The sender must be a tenant user**, or the forward is dropped:
  - the `From` must match an active user's e-mail in that tenant (`schema.sql:4-10`);
  - DKIM and SPF must both pass (`Authentication-Results`).
- **Proposer:** the source's placeholder user ("Email: forwarded", M5-D3). The forwarding user is recorded on
  the item and shown on the card ("forwarded by Priya"). So an owner can approve a fact they forwarded
  themselves.
- The scope comes from the address tag, or the user's only scope.
- Then the same filters → quarantine → extract → noise control → proposal pipeline. The approval page is the
  same.

| | Phase 0: forwarding | Full M365 connector |
|---|---|---|
| Client admin work | None | Consent, Exchange PowerShell, Teams app (§2.3) |
| Microsoft-side access | None | Named mailboxes and teams |
| Coverage | Only what staff choose to forward | Everything in the named folders and channels |
| Noise and PII | Low: a human picked it | Higher: needs every control in §3.3 and §6 |
| Proposer | Placeholder per source, plus the forwarding user on the item | Placeholder per source |
| Teams | No (a Teams "forward to email" works per message) | Yes |
| Effort | **≈ 15–16 days**: forwarding source 4–5, ingest core 5, quarantine 2, approval page 4 (§9) | **≈ 17–18 more days** on top of phase 0 (§9) |
| What it proves | Whether owners approve email-derived facts, and the cost per approved fact | — |

**Recommendation: ship phase 0 first,** with the approval page (§5), and measure for 4 weeks:
- proposals per week;
- approval rate;
- time to decision;
- quarantine hits.

Build the connector if the approval rate is above about 50 % and companies ask for less manual forwarding.
Our mail domain and mailbox provider are decision M5-D2.

## 8. Security

### 8.1 Token and credential storage

- **App credential:** our M365 app's certificate private key is a Secret Manager secret (`int3-m365-app-cert`).
  It's pulled at boot the way `int3-stack-env` is (`deploy/gcp/vm/fetch-secrets.sh:3-4`, `:43`, tmpfs, root
  only).
  - Mounted only into the new `ingest` container; not into `brain`, the edges or per-user containers.
  - The certificate is rotated yearly with two certificates overlapping.
- **Access tokens:** in memory only, 1 h life, never written.
- **No per-client secret exists:** a client tenant is just a tenant ID plus our app.
- **Phase 0 mailbox credentials:** also in Secret Manager.

### 8.2 Tenant isolation

- **Our tenant ↔ their tenant.** `ingest_sources` maps each int3 tenant to exactly one M365 tenant ID; the
  mapping is set by an int3 operator, never from a request.
- **Every Graph call:**
  - uses that tenant's authority;
  - targets only IDs from that tenant's source rows;
  - checks the response's tenant, mailbox and team against the row before keeping anything (defence against a
    misconfigured Exchange scope).
- **Database.** The worker writes each item through that tenant's own DB connection (the existing tenant DB
  boundary, `schema.sql:110`) with the INSERT/EXECUTE-only role (§1.2).
- **Model prompts** carry one item and one scope's keys, never mixed.
- **Tests** cover a crafted cross-tenant ID being refused (T10).

### 8.3 If a client revokes consent

Possible causes:
- the service principal is deleted (Exchange removes its role assignments automatically: RBAC for Applications
  FAQ, "If I delete a service principal…");
- the role assignment is removed;
- the app is uninstalled from a team.

int3 sees the token request fail, or a 401/403 from Graph. Then:
- the source goes to `revoked` and polling stops;
- the tenant admin and int3 ops are notified;
- pending proposals stay for owners to decide, but **no new reads** happen;
- item text still held is deleted after 7 days unless consent is restored.

Nothing retries in a loop.

### 8.4 Audit rows (control DB, append-only, no content)

`ingest_audit`:
- time, int3 tenant, source ID, item-ID hash;
- action (`read`, `filtered`, `quarantined:<category>`, `extracted`, `proposed`, `duplicate`, `merged`,
  `capped`, `deleted_at_source`, `withdrawn`, `revoked`, `consent_restored`);
- counts, model and input/output tokens (cost per source);
- the actor for admin actions (source changes, pause and resume).

Owner decisions are already on `proposals.decided_by/decided_at` (`schema.sql:135-137`).

**Admin commands** (in `app.launcher.admin`, like `unvalidated-searches`):
- `ingest-sources`
- `ingest-report --days 7` (per-source counts and cost)
- `ingest-pause` / `ingest-resume`

## 9. Effort and test plan

| Part | Days |
|---|---|
| Ingest core: tables, `propose_from_source`, normaliser, extraction prompt v2 (sensitive, confidence, kind), noise control, caps, audit, admin commands | 5 |
| Sensitive detection (rules + model flag), quarantine | 2 |
| Approval page: launcher Review tab, badge, API, allowlists, edge tests | 4 |
| **Phase 0:** owned mailbox poller, sender verification, address tags, docs | 4–5 |
| M365 app: registration, certificate in Secret Manager, token client, consent flow, tenant mapping | 3 |
| Mail connector: delta, folder and domain filters, deletions, revocation | 3 |
| Teams connector: RSC app manifest, install check, channel polling, reply windows, deletions | 4 |
| Cancel purge, source-deletion handling (no redact command, M5-D8) | 2 |
| Docs: client admin guide (cmdlets, screenshots), partner guide, runbook, PDPA notes | 2 |
| Live tests (below) | 3–4 |
| **Phase 0 (the first four rows)** | **≈ 15–16** |
| **Microsoft 365 connector (the remaining rows)** | **≈ 17–18** |
| **Full M5** | **≈ 32–34** |

**Test plan.** A Microsoft 365 developer/test tenant (availability of Microsoft's free developer sandbox to
check), synthetic people and content only. Run against zacklocal on the VM via a dev deploy; marcuspilot is
untouched.

| # | Test | Pass |
|---|---|---|
| T1 | Consent with our app: the screen shows only the user-profile permission | Screenshot; service principal created |
| T2 | Exchange scope: `Test-ServicePrincipalAuthorization` against `ops@` (in the group) and `alice@` (personal) | `InScope` True / False |
| T3 | Graph read of `alice@` with our token | 403, and int3 refuses before calling (not a configured source) |
| T4 | Entra `Mail.Read` added by mistake | Our setup check (`ingest-sources --verify`) detects the tenant-wide grant and refuses to run the source |
| T5 | Teams app installed in the dedicated team "Knowledge" only; facts posted there and in a general team | The Knowledge-team fact is proposed; the general team is never read (Graph refuses; audit shows no read) |
| T6 | Synthetic "dock closes 6pm" email → proposal → owner approves in the int3 app → Hermes answers with a citation | Cited answer; `proposals.decided_by` = owner |
| T7 | "Dock now closes 7pm" later | Proposal marked "would replace"; approve supersedes |
| T8 | Synthetic salary, NRIC-format number, password and medical emails | Quarantined; **no model call** (token audit = 0 for those items); no text stored |
| T9 | Same fact in 3 emails | One proposal with 3 pieces of evidence |
| T10 | Cross-tenant: a second dev tenant mapped to brindlewood; crafted IDs swapped | Refused; nothing written |
| T11 | Revoke: delete the service principal | Source `revoked` within one poll; no retries; admin notified |
| T12 | 100 synthetic emails through Sonnet 5.5 (and Batch) | Measured tokens and $ against the §4 estimate |
| T13 | Delete a source email after proposing (pending) and after approving | Pending withdrawn; approved flagged to the owner |
| T14 | `cancel-tenant` | Sources revoked, item and quarantine text gone, pending withdrawn, report printed |
| T15 | Hermes chat approval of a source proposal | Works unchanged, with the source label shown |
| T16 | Phase 0: forward from a user, from a non-user, and a spoofed `From` | Proposal / dropped / dropped (DKIM) |

## 10. Decisions (2026-12-04)

| # | Decision |
|---|---|
| M5-D1 | int3's model key, to be held by the partner company. Until then, the existing key on synthetic data only |
| M5-D2 | Phase 0 first. The forwarding mailbox is a Microsoft 365 Business Basic mailbox on the company domain, bought later. Build against a pluggable source and a local fake mailbox |
| M5-D3 | One placeholder user per source |
| M5-D4 | A dedicated knowledge team is required. No int3-side channel filtering |
| M5-D5 | A dedicated folder filled by a mail rule |
| M5-D6 | A quarantined item is never released |
| M5-D7 | Item text 14 days, quarantine and filter metadata 90 days, audit 1 year |
| M5-D8 | Flag approved claims whose source was deleted to the owner. No redact command yet |
| M5-D9 | No batch approve (and no batch reject). A Windows notification for new items |
| M5-D10 | The Review routes are on the local edge only |
| M5-D11 | Unverified publisher for the pilot |
