# int3 local mode: local agent, hosted brain

**Status: design for review. Nothing here is built.** The running hosted pilot (`int3-pilot`, tenant
`marcuspilot`) is untouched and becomes the future "secure hosted mode".

Source of every Hermes claim: Hermes Agent **v0.23.1** (`b65acf3fdc`, released 10 Nov 2026), cited as
`path:line` at that tag. Our server still pins v0.22.6. Our own code is cited as `int3_ai/path:line`.

---

## In plain language

**What changes.** Today, each person's assistant runs on our server. In local mode it runs on their own
PC, inside the official Hermes app they install from the Microsoft Store. Only two things stay on our
server:

- the **company brain**, the shared knowledge with its sources and permissions; and
- each person's **memory**: what the assistant remembers about them between conversations.

**How people use it.** They open the int3 app, sign in, and click Launch. Hermes opens, already
connected to their company brain and their memory. They choose one AI model: a Claude key, an OpenAI
key, their ChatGPT sign-in, or a model running on their own PC.

**What happens when someone signs out or stops paying.** The brain and the memory stop answering, right
away. Hermes itself keeps working as a plain assistant. Their past chats stay on their PC; that's
accepted for the pilot.

**Keeping company knowledge from leaking.** In the pilot we switch off the assistant's riskiest
abilities by default: running commands, running code, browsing the web, and web search. The brain only
ever answers within the person's own permissions. Every question is rate-limited and recorded. People
who use a model on their own PC get a fully private path: the brain sends back the relevant passages
only, and their own model writes the answer, so company text never goes to a cloud AI.

**Files on the PC.** The assistant can only *save* files in one folder, the int3 workspace. It can
*read* any file the person can, and whatever it opens goes to the AI model they chose, as with any AI
assistant. A model running on their own PC keeps those files on the PC. (Partner wording:
`docs/PARTNER_GUIDE_LOCAL.md`.)

**What we can't promise.** The PC belongs to the person. Someone determined can switch those abilities
back on. We can make that hard to do by accident, notice when it happens, and stop the brain answering
on a weakened setup, but we can't make it impossible. If that isn't acceptable for a customer, the
hosted mode is the answer.

**Chat apps.** On day one the assistant can be reached from chat apps where the PC connects *out*:
Slack, Telegram, Discord, email and Signal. Each bot only answers its owner. Apps that need to push
messages *in* (Teams, WhatsApp Business, LINE, SMS) come later, through our server.

---

## 0. Owner decisions and M1 status (2026-11-13)

**Decisions** (from the design review):
1. Detect-and-refuse is accepted for the pilot; hosted mode is the high-security tier.
2. **File writes stay on, confined** to `%USERPROFILE%\int3-workspace` via `HERMES_WRITE_SAFE_ROOT` in
   Hermes's `.env`. The launcher refuses the folder if it resolves into OneDrive or another synced folder,
   or if it is a link (see 3.1).
3. **Passages-only for ALL models in local mode**, with `/v1/validate` citation checks. No server-side
   model key in local mode; server-written answers stay a hosted-mode feature (brain tokens get 403 on
   `/v1/brain_ask`).
4. Memory: kept while the tenant is active; users view and delete theirs in int3; purged 30 days after
   cancellation (configurable); deletions audited. (M2, built: see "M2 as built" below)
5. Messaging day 1: Slack (Socket Mode) and Telegram (polling), owner-only allowlist. Signal dropped;
   email later; Teams/WhatsApp via our day-2 relay plugin. (M4)
6. Brain token about 24 h; revocation checked on every call; on expiry Hermes shows "reopen int3".
7. The extra lockdown list is adopted, minus `file` (decision 2).

**The two open checks, resolved at v0.23.1:**
- **`hermes config set` writes lists and mappings.** Run on this PC against a scratch `HERMES_HOME`:
  - `agent.disabled_toolsets '[terminal, ...]'` is stored as a YAML list and replaced wholesale;
  - the `mcp_servers.int3_brain` mapping is stored with `${INT3_BRAIN_TOKEN}` kept literal;
  - a wrong shape is refused (`hermes_cli/config.py:3135-3147,3165,3186-3205`);
  - each call takes about 1.2 s.
- **Providers deep link: `hermes://open/settings?tab=providers`.** Delivered to a running v0.23.1 Desktop
  (dev scheme `hermes-dev://`), it opened Settings › Providers › Accounts (`apps/desktop/src/lib/hermes-open-target.ts:1-29`,
  `apps/desktop/src/app/settings/index.tsx:123`). Windows protocol registration for the Store's `hermes://`
  was not exercised (dev runs skip it).

**Write confinement, verified at v0.23.1.**
- `HERMES_WRITE_SAFE_ROOT` is read on every check (`agent/file_safety.py:223-229`) and enforced on
  write, patch, delete and move (`tools/file_operations.py:1310,1349,1530,1630`).
- Running Hermes's own guard on Windows: outside paths, `..` escapes, a sibling folder sharing the prefix,
  a junction to outside and `HERMES_HOME\.env` are all **denied**; case and slash variants inside the root
  are **allowed**.
- **Reads are not confined** by this variable. The file tools can read other user files and send them to
  the chosen model.

**Revised effort:**

| Milestone | Scope | Effort |
|---|---|---|
| M1 | Launcher config writer + SOUL + brain MCP entry; multi-user MCP endpoint (passages-only + validate); report + refusal; Providers link; per-user limits + audit | **Built** (about 6 days) |
| M2 | Memory plugin (stdlib), memory API + schema, view/delete in int3, 30-day purge job, deletion audit | **Built**, awaiting review |
| M3 | Ollama path: pin auxiliary/compression/vision to the local model, no fallback, refuse if cloud keys are present | 3–4 days |
| M4 | Slack + Telegram setup in int3 (owner allowlist), Telegram webhook mode refused | 4–5 days |
| Test | First partner session (Win11 Store) | 2–3 days |
| | **Remaining pilot total** | **about 3–4 weeks** |

**M1 as built** (on `spike/remote-thin-client`; the hosted pilot is untouched):

| Piece | Where |
|---|---|
| Brain token kind `cb_bt_` (24 h), `tenants.launch_mode`, `launcher_posture`, `brain_audit` | `backend/app/control_schema.sql`, `backend/app/launcher/tokens.py` |
| Policy + server-side verdict | `backend/app/launcher/local_policy.py` |
| `/launcher/local/policy`, `/posture`, `/launch` (on the local edge only) | `backend/app/launcher/routes.py`, `deploy/hermes/gated/launcher-edge-local.allowlist` (the hosted `launcher-edge.allowlist` refuses them) |
| Brain-token auth on `/v1`: live revocation, posture, limits, route allowlist, audit | `backend/app/launcher/brain_auth.py`, `backend/app/auth/principal.py`, `backend/app/api/v1.py` |
| Multi-user MCP endpoint (no own credential) | `deploy/hermes/brain-mcp/local_server.py`, compose profile `local-mode` |
| Launcher local mode: apply, read back, report, token, start, file watcher, Choose AI model | `launcher/src-tauri/src/local.rs`, `main.rs`, `ui/` |

**New findings from the M1 run:**
- **Telemetry prompt:** Hermes shows its own "Share with Nous / No thanks" consent prompt even with
  `telemetry.shared_metrics.enabled: false`. **Fixed after M1:** the prompt counts as answered when
  `enabled`/`send` are set together with `offer_version` equal to the current offer
  (`hermes_cli/observability/shared_metrics_consent.py:53-90`, offer 2 at v0.23.1). The policy writes all
  three, and Desktop no longer shows the prompt. Usage sharing being on (`enabled` not false) is now a
  refusal reason.
- **Other AI sign-ins on the PC:** Hermes finds other AI tools' sign-ins (it showed this PC's Claude Code
  account as "Connected · managed by its own CLI"). A user's personal subscription can become the model.
  That's a model choice, not a brain leak, but partners should know.
- **Extras in dev builds:** a source-built Hermes installs provider and MCP extras through its own package
  manager on first use. The Store bundle ships them (`apps/desktop/BUILDING.md:34`), so this is a
  dev-only gap.

**Fixes after the M1 review** (all in the server verdict, so an old launcher can't skip them):
- the workspace path is refused if any folder in it is a known sync folder (OneDrive, Dropbox, Google
  Drive, iCloud Drive, Box), not only when the launcher detects OneDrive;
- `skills.inline_shell` must be false. It is the only way a skill can run code: inline shell in
  `agent/skill_preprocessing.py:47-95`, gated at `:154`. Files under a skill's `scripts/` are only read
  (`tools/skills_tool.py:4`), and the `terminal`/`code_execution` toolsets stay disabled;
- **model credentials:** the launcher reports the active provider and how its credential got there, as
  labels only (`api_key`, `local_endpoint`, `hermes_oauth`, `personal_login`, `custom_endpoint`). It reads
  the key NAMES in `.env`, the `source` labels in `auth.json`'s credential pool, and whether a Claude Code
  or Codex CLI login file exists while Hermes may adopt it (`auth.adopt_external_logins`,
  `agent/credential_sources.py:25-50`, default true at `hermes_cli/config_defaults.py:1739`). The
  per-tenant `tenants.allowed_credential_sources` defaults to `{api_key, local_endpoint, hermes_oauth}`.
  The policy sets `auth.adopt_external_logins` false unless `personal_login` is allowed. A disallowed
  source stops the brain with "this company doesn't allow the AI model to use … Choose another model".

**M2 as built** (hosted memory):

| Piece | Where |
|---|---|
| `user_memories` per tenant DB (TENANT_VERSION 4), runtime role SELECT/INSERT/DELETE | `backend/app/schema.sql`, `backend/app/tenants/admin.py`, `backend/app/migrations.py` |
| `tenants.cancelled_at`, `memory_audit` (counts only, never content; CONTROL_VERSION 3) | `backend/app/control_schema.sql` |
| save / recall / forget (brain token, same live gate and limits as the brain); list / delete one / delete all (launcher token) | `backend/app/launcher/memory.py`, `routes.py` (`/launcher/local/memory*`, local edge only) |
| Cancel + retention purge: `cancel-tenant` revokes every device at once, and brain tokens of a cancelled tenant are refused; `purge-memories` deletes memories `MEMORY_RETENTION_DAYS` (default 30) after cancellation and audits it | `backend/app/launcher/admin.py` |
| Hermes plugin `int3` (stdlib + Hermes's `MemoryProvider`): tools `int3_remember` / `int3_recall` / `int3_forget`, recall before each turn (3 s cap), no transcript upload, writes only from the primary chat | `launcher/hermes-plugin/int3/` |
| Launcher ships the plugin inside the binary and installs it before setting `memory.provider: int3`; writes `INT3_MEMORY_URL`; reports provider, URL and whether the files still match | `launcher/src-tauri/src/local.rs` |
| Verdict: the provider must be `int3`, the plugin intact, the URL ours; `int3` is the only plugin allowed | `backend/app/launcher/local_policy.py` |
| int3 app › Memory: list, delete one, delete all (confirm) | `launcher/ui/` |

Memory design choices to review:
- **Explicit memories only.** Saved only when the model calls `int3_remember`, which its instructions
  limit to "the user asked you to remember". `sync_turn` is a no-op, so conversations are never uploaded.
- **Recall counts toward the brain limits** (30/min, 500/day): the plugin makes one recall per turn.
- **After cancellation**, users can no longer open the Memory tab: devices are revoked at once. The
  retention window only delays the purge. An operator can still delete earlier on request.
- Limits: 2,000 characters per memory, 500 memories per user.

## 1. Decision summary

| Topic | Decision | Why |
|---|---|---|
| Agent | Stock Hermes Desktop, local backend | No Hermes containers per user. Config and plugins only; no code changes |
| Brain | Our MCP endpoint over HTTPS: one multi-user service | Remote MCP is a supported Hermes feature (`website/docs/reference/mcp-config-reference.md:15-75`) |
| Brain auth | **A: static header** `Authorization: Bearer ${INT3_BRAIN_TOKEN}`, short-lived, rotated by the launcher | Revocation is server-side and immediate; nothing in Hermes to change; launcher stays the only login |
| Memory | Our memory-provider plugin; built-in memory **off** | Supported, public plugin API. Off is two config keys; replacing the toolset would also gate off our tools (§3) |
| Config | Launcher writes it with `hermes config set` while Hermes is stopped, then reads it back | Supported CLI (`website/docs/user-guide/configuration.md:50-67`); routes secrets to `.env` |
| Tool lockdown | `agent.disabled_toolsets` plus a minimal `platform_toolsets.cli` | The subtraction applies last, even to the coding posture and Desktop's own fold-ins (§1) |
| Tamper | **Detect and refuse, not prevent** | The PC is the user's. Server-side scopes, rate limits and audit are the real boundary |
| Answers | Cloud models: server-written answers (current). Ollama: passages plus validated citation ids | Keeps structural citations where we can; keeps content local where we must (§4) |
| Messaging day 1 | Slack, Telegram, Discord, Email, Signal (outbound-only), owner-only allowlist | Verified in source (§5) |
| Messaging day 2 | Our own platform plugin that pulls from our relay; revisit Hermes Relay when it's stable | Hermes Relay is experimental and its connector isn't public (§5) |

---

## 2. Architecture

```
Client PC (Windows 11 22H2+)                                   int3 server (HTTPS only)
┌───────────────────────────────────────────────┐            ┌────────────────────────────────────┐
│ int3 launcher                                 │  sign-in   │ launcher edge  /launcher/*          │
│  sign in · library · launch · log out ────────┼──────────▶│  device session, brain token mint   │
│  writes config + INT3_BRAIN_TOKEN, installs   │            │                                     │
│  the int3 memory plugin, starts Hermes        │            │ brain MCP endpoint (multi-user)     │
│                                               │            │  token → tenant/user → scopes       │
│ Stock Hermes Desktop + its LOCAL backend      │   MCP      │  rate limit · audit · ask/search    │
│  agent loop, chat history (stays on PC)  ─────┼──────────▶│  /validate (citation ids)           │
│  tools: brain (MCP), clarify, todo, memory*   │            │                                     │
│  memory provider = int3 plugin           ─────┼──────────▶│ memory API (per user, per tenant)   │
│                                               │  HTTPS     │                                     │
│  model: Claude / OpenAI / ChatGPT / Ollama ───┼──▶ the     │ brain DB (per tenant) · control DB  │
│  messaging gateway (optional, pull only) ─────┼──▶ chat    └────────────────────────────────────┘
└───────────────────────────────────────────────┘    platforms
* memory tools come from our plugin; the built-in memory store is off
```

What's gone compared with hosted mode: the per-user Hermes containers, ingress proxies, route allowlist
and egress proxy. What's new: one multi-user MCP endpoint, the memory API, and a client-side config the
launcher owns.

---

## 3. Investigation

### 3.1 Local config

**Where config lives.**
- Store/MSIX Desktop resolves `HERMES_HOME` as: the `HERMES_HOME` env var, then the Windows user env
  var from the registry, then the default `%LOCALAPPDATA%\hermes`
  (`apps/desktop/electron/data-paths.mjs:26-33,41-66`; the backend agrees,
  `hermes_constants.py:56-64,194-200`).
- **No AppData virtualization at v0.23.1.** The MSIX manifest disables file-system and registry write
  virtualization and requests `unvirtualizedResources` (`apps/desktop/electron-builder.config.cjs:276-278`,
  enforced by `apps/desktop/scripts/msix-virtualization.test.mjs:72-78`). Store Hermes therefore reads
  and writes the real `%LOCALAPPDATA%\hermes`, which simplifies the launcher. Its M1 code writes both
  real and per-package copies of Desktop's `connections.json`; that stays harmless.
- Layout: `config.yaml` (settings), `.env` (secrets), `auth.json` (OAuth provider credentials),
  `plugins/`, sessions and logs (`website/docs/user-guide/configuration.md:20-30`,
  `website/docs/user-guide/windows-native.md:249-258`).

**Exact keys the launcher sets:**

```yaml
memory:
  memory_enabled: false            # built-in MEMORY.md off   (hermes_cli/config_defaults.py:1296)
  user_profile_enabled: false      # built-in USER.md off     (:1297)
  nudge_interval: 0                # no built-in review nudges (:1306)
  provider: int3                   # our plugin                (:1309)
agent:
  disabled_toolsets: [terminal, code_execution, browser, web, search, x_search, computer_use,
                      image_gen, video_gen, tts, connections, delegation, cronjob,
                      desktop_ui, kanban]       # (:266); names from toolsets.py:72-153
approvals:
  mode: manual                     # smart | manual | off (website/docs/user-guide/security.md:30-62)
  cron_mode: deny
  unattended_mode: deny
mcp_servers:
  int3_brain:
    url: "https://<brain-id>.app.int3labs.app/mcp"
    headers: {Authorization: "Bearer ${INT3_BRAIN_TOKEN}"}   # ${VAR} from .env (mcp-config-reference.md:77-90)
    tools: {include: [ask_brain, search_brain, validate_citations, propose_claim,
                      list_proposals, approve_proposal, reject_proposal]}   # (:114-155)
    timeout: 60
telemetry:
  shared_metrics: {enabled: false, send: false}   # already the default (config_defaults.py:2311-2318)
fallback_providers: []             # no silent second model (:24)
skills:
  inline_shell: false              # already the default (:1452)
```

- **Toolset names.**
  - The four you named: `terminal` (`toolsets.py:101`), `code_execution` (`:151`), `browser` (`:110-114`),
    and `web` / `search` (`:72-73`).
  - I propose adding:
    - `x_search`, `computer_use`, `image_gen`, `video_gen`, `tts` and `connections`, which send data to
      third parties;
    - (`file` stays on: writes confined by `HERMES_WRITE_SAFE_ROOT`, decision 2 in section 0);
    - `delegation` and `cronjob`, which spawn unattended agents;
    - `desktop_ui`, whose `drive_preview` and `read_terminal` let the agent drive Desktop's browser pane
      and read its terminal (`toolsets.py:135-141`);
    - `kanban`.
  - That leaves the brain, our memory tools, `clarify`, `todo`, `vision` (local image to the chosen
    model), `skills` (read/view) and `session_search` (local history).
- **Do not** list `memory` in `disabled_toolsets`. Gating the `memory` toolset off also gates off the
  external provider's tools and prompt block (`agent/memory_manager_tools.py:72-80`). The built-in tool
  hides itself once both store flags are false (`tools/memory_tool.py:312-318`).
- **Identity and routing.** Don't edit the user's `SOUL.md`. Our plugin's `system_prompt_block()` is the
  supported place for a static instruction like "for company questions use the int3 brain"
  (`agent/memory_provider.py:140-142`).

**Does Desktop overwrite or reject these? Can they change while Hermes runs?**
- Desktop's Tools toggles write only `platform_toolsets.cli` (`hermes_cli/web_routers/tools.py:273-301`).
  They never touch `agent.disabled_toolsets`, which every Desktop session subtracts last, including from
  the coding posture and client fold-ins (`tui_gateway/agent_factory.py:335-341,402-438,446-462,678`;
  `toolsets.py:447-458`). Upgrades respect it too: migration 45 skips toolsets already in the subtraction
  list (`hermes_cli/config_migrations.py:582-596`).
- Desktop's settings can edit `approvals.mode` (`apps/desktop/src/app/settings/constants.ts:236`), offer a
  YOLO toggle (`apps/desktop/src/app/contrib/controller.tsx:758`) and change `memory.provider`
  (`apps/desktop/src/app/settings/config-field.tsx:180`). The web dashboard has a raw config editor
  (`hermes_cli/web_routers/analytics.py:34-60`).
- Changes while running: config is re-read when a session is built (`tui_gateway/agent_factory.py:418-427`).
  MCP servers are built from config at load (`tools/mcp_tool_config.py:699-731`) and reconnect on
  `/reload-mcp` or restart (`tools/mcp_tool_lifecycle.py:127`). The memory provider is chosen at agent
  init (`agent/agent_init.py:1205-1225`).
- **Launcher rule:** write config only while Hermes is stopped (the M1 launcher already stops and restarts
  it), then read it back with `hermes config get` and refuse to hand out a brain token if anything differs.

**Re-enabling disabled tools: prevent or detect? Detect.**
- The user owns `%LOCALAPPDATA%\hermes`. They can edit it, or open the raw editor.
- What we can do:
  1. Layering, so a casual UI toggle doesn't work (above).
  2. **Posture reporting.** Our plugin reads the effective config at `initialize()` and on each
     `on_turn_start` (`agent/memory_provider.py:121-133,178-190`). It sends the server a posture
     fingerprint covering:
     - the disabled toolsets;
     - `approvals.mode` and YOLO;
     - the `mcp_servers` names;
     - `memory.provider`;
     - the installed plugins;
     - the Hermes version.
  3. **Server refusal.** The brain endpoint refuses a device whose last posture is missing, stale (more
     than 10 minutes) or weakened. Memory goes read-only and the user sees why.
- This is spoofable by someone willing to edit our plugin; it stops accidents and casual changes, not a
  determined insider. That limit is stated in the partner guide. Hosted mode covers customers who need more.

### 3.2 Brain auth over remote MCP

| | A: static header, short-lived token | B: Hermes MCP OAuth |
|---|---|---|
| Hermes support | `headers` with `${VAR}` from `.env` (`mcp-config-reference.md:52,77-90`) | `auth: oauth`, PKCE, DCR or CIMD, device flow (`:335-420`) |
| Who logs in | The launcher only (our gatekeeper) | Hermes opens a browser to our authorization server: a second login |
| Revocation | Immediate: every call is checked server-side, as the hosted ingress does today (`int3_ai/deploy/hermes/ingress/ingress_auth.py:13-21`) | Immediate for calls; Hermes keeps a refresh token and retries |
| Token on disk | `%LOCALAPPDATA%\hermes\.env` (plain text, user-only) | `mcp-tokens\int3_brain.json` with a refresh token (`:350`) |
| Rotation into a running Hermes | Needs `/reload-mcp` or a restart: headers resolve at config load | Automatic refresh |
| Server work | Reuse the launcher token tables, plus introspection | A full OAuth authorization server (CIMD/DCR, PKCE, device flow) |

**Recommendation: A for the pilot.**
- The token is a per-device brain token (24 h, revocable), minted by `/launcher/launch` like today's
  desktop token. The MCP endpoint checks it on every call, with a 30-second cache like the ingress, so
  sign-out or non-payment reaches a running Hermes within 30 seconds.
- Expiry mid-session shows as "relaunch from int3". The launcher re-mints at each launch.
- The same token authenticates the memory plugin, so there's one secret on disk; sign-out deletes it from
  `.env`.
- B is the day-2 option if long unattended sessions (messaging bots running for days) need silent renewal.
- Rejected: application declarations, a runtime JSON file that `_live_endpoint` overlays
  (`tools/mcp_tool_transport.py:96-124`). They need a plugin to call `register()`; "core does not read
  plugin YAML automatically" (`website/docs/developer-guide/plugins/application-declarations.md:19`). They
  also assume a desktop app with a PID (`:84-87`).

### 3.3 The memory-provider plugin

- **Interface.**
  - `agent/memory_provider.py:84-267`. Required: `name`, `is_available()` (no network), `initialize()` and
    `get_tool_schemas()` (`:109-133,165-167`).
  - We'd also implement:
    - `prefetch()`/`queue_prefetch()`, for fast cached recall (`:144-150`);
    - `sync_turn()`, to persist turns without blocking (`:157-163`);
    - `handle_tool_call()` (`:169-171`);
    - `system_prompt_block()` (`:140-142`);
    - `on_session_end()` (`:197`);
    - `shutdown()` (`:173`);
    - `unavailable_reason()` (`:136-138`).
  - Threading must use `ctx_bound`/`spawn_context_thread` (`:21-33`), and be multi-profile safe (`:84-102`).
- **Composition.** The manager is "builtin provider (always first) plus at most one external provider"
  (`agent/memory_manager.py:200-203`). With both built-in store flags false, no `MEMORY.md`/`USER.md` is
  loaded (`agent/agent_init.py:1185-1203`). The external provider is still resolved
  (`:1205-1225`). That makes it a replacement, not a parallel store.
- **Install location.** `%LOCALAPPDATA%\hermes\plugins\int3\` with `__init__.py`
  (`register(ctx)` → `ctx.register_memory_provider(...)`) and `plugin.yaml`
  (pattern: `plugins/memory/retaindb/plugin.yaml`, `retaindb/__init__.py:491-493`;
  layouts: `website/docs/developer-guide/memory-provider-plugin.md:15-63`).
  - Stdlib only (urllib, json), so it has no dependency surface and never joins Hermes's managed
    dependency set (`:617-624`).
  - Hermes updates don't delete or rewrite `$HERMES_HOME/plugins/**` (`:622`).
- **Activation.** `memory.provider: int3`. Discovery never imports a provider until it's named
  (`memory-provider-plugin.md:35`). Only `plugins.disabled` can park it (`plugins/memory/__init__.py:558-572`).
- **Offline or revoked.**
  - `is_available()` is true when a token exists; no network check (`agent/memory_provider.py:116-118`).
  - Recall failures return "" and the turn proceeds.
  - Writes are queued in memory only, dropped after a bound, and never written to disk.
  - On 401 the plugin stops calling and shows "memory is off: signed out of int3".
  - Hermes warns once when a provider is unavailable (`agent/agent_init_memory_provider.py:40-55`).
  - No memory content is cached on disk by the plugin.
- **API stability.** `agent.memory_provider` and `agent.memory_manager` are on the public plugin API list
  (`website/docs/developer-guide/plugins/public-api.md:33-34`). Six commits touched it between v0.22.6 and
  v0.23.1; all added optional hooks or kwargs (`git log v0.22.6..v0.23.1 -- agent/memory_provider.py`). We
  read new kwargs with `kwargs.get`, as the contract asks (`agent/memory_provider.py:126-130`).
- **Install and update.** The launcher ships the plugin inside its installer and copies it on each launch
  if the version differs. It writes `memory.provider: int3`, then checks `hermes memory status` or the
  startup warning.

### 3.4 Model setup

| Choice | Hermes provider | Where the secret lives |
|---|---|---|
| Claude API key | `anthropic` | `.env` `ANTHROPIC_API_KEY` (`configuration.md:63-67`) |
| OpenAI API key | `openai` | `.env` `OPENAI_API_KEY` |
| ChatGPT sign-in | `openai-codex`, "ChatGPT or Codex Subscription" (`hermes_cli/providers.py:32,145`); device code by default (`website/docs/integrations/providers.md:18,91-94`) | `auth.json` (`hermes_cli/auth.py:4,477-481`) |
| Ollama / OpenAI-compatible local | custom endpoint (`base_url`) | No secret |

**Recommendation.**
- **Keys and OAuth never pass through int3.** The launcher opens Hermes's own Providers settings and the
  user enters the key or signs in there. Desktop handles `hermes://open/<path>` deep links
  (`apps/desktop/src/lib/hermes-open-target.ts:1-29`, registration at `apps/desktop/electron/main.ts:17345-17375`).
  The settings page has a `providers` section (`apps/desktop/src/app/settings/index.tsx:364`). The exact
  deep-link path is **unverified** (open question 3); the fallback is a one-line instruction.
- **For Ollama the launcher writes the non-secret model config itself**, because there's no key. It also
  pins the auxiliary model to the same endpoint. Auxiliary tasks (compression, vision) default to the main
  model, but the "auto" chain can fall back to OpenRouter when a key exists
  (`website/docs/integrations/providers.md:111-113`, `hermes_cli/config_defaults.py:724-736`).
  So: `auxiliary.*.provider` = the local endpoint, `fallback_providers: []`, and posture refuses the
  passages-only tool if any cloud provider key is present.
- **Built (M3, 2026-12-01).** A model is "on this PC" when `model.base_url` is a loopback address
  (`custom` provider: Ollama, llama.cpp, vLLM). Not covered: Hermes's built-in Local (llama.cpp)
  runtime and LM Studio without a `base_url` in config.yaml; they count as cloud models.
  - **Launcher.** It pins every side task in the policy's `local_model.aux_tasks`
    (`local_policy.AUX_TASKS`: provider `custom`, the main model, its `base_url`) in one
    `hermes config set auxiliary`. It sets `auth.adopt_external_logins: false`. Each report adds
    `model_local`, each task's route (`local` / `inherit` / `other`), the fallback count and
    `cloud_credentials`. These are labels only: non-empty key names in Hermes's `.env` and in the
    environment, every `auth.json` sign-in or saved credential, and a Claude Code / Codex login file
    while Hermes may adopt it.
  - **Server.** With a local model, posture refuses all of these, whatever the company allows for cloud
    models: any cloud credential, a task not routed `local`, a fallback model, or adoption on. It also
    refuses a launcher too old to report the fields.
  - **Everyone.** `fallback_providers: []` is now set for every local-mode user.
  - **Login file left on the PC.** A Claude Code login file that Hermes may not adopt does not count:
    Hermes enforces the flag at the file's only reader (`agent/anthropic_credentials.py:364`).
  - **Re-check `AUX_TASKS` on every Hermes version bump.**

### 3.5 Messaging

- **Process.** The messaging gateway is a separate process, `hermes gateway run|start`. At v0.23.1 Desktop's
  local backend didn't run it, though Desktop can restart it (`hermes_cli/web_routers/actions.py:160`,
  `apps/desktop/src/api/system.ts:151`). **No longer true by v0.23.4** (seen live 2026-11-25): Desktop's local
  backend attaches to the per-host gateway, which is the same process that hosts messaging (§3.7).
- **Runs with Desktop closed.** Yes, if installed as a Scheduled Task at login (`hermes gateway install`),
  which happens only on an explicit answer (`website/docs/user-guide/windows-native.md:212-243`).
  Revocation still applies: its brain and memory calls use the same token.
- **Allowlist.** `<PLATFORM>_ALLOWED_USERS` env vars (for example `allowed_users_env: "TELEGRAM_ALLOWED_USERS"`,
  `plugins/platforms/telegram/gateway_env.py:24`). Without an allowlist the default is deny unless the
  policy is `allowlist` (`gateway/authz_mixin.py:543-549`). The launcher sets the owner's own id, collected
  in the setup step, and `dm_policy: allowlist`. Agent replies have no agent-callable `send_message` tool
  (`toolsets.py:183-184`).
- **Pull/push, from adapter source.** Pull means the PC only dials out; push means the platform must reach
  a listener.

| Platform | Inbound | Evidence |
|---|---|---|
| Slack | **pull** (Socket Mode) | `plugins/platforms/slack/adapter.py:2,21` |
| Telegram | **pull** (long polling); push only if `TELEGRAM_WEBHOOK_URL` is set | `plugins/platforms/telegram/adapter.py:2970`, webhook `:2910-2928` |
| Discord | **pull** (gateway websocket via discord.py) | `plugins/platforms/discord/adapter.py:1446` |
| Email | **pull** (IMAP), SMTP out | `plugins/platforms/email/adapter.py:7,121` |
| Signal | **pull**, but needs a local `signal-cli` daemon (Java) | `plugins/platforms/signal/adapter.py:1-3` |
| Matrix | pull (mautrix client) | `plugins/platforms/matrix/adapter.py:2` |
| Mattermost | pull (websocket) | `plugins/platforms/mattermost/adapter.py:488` |
| ntfy | pull (HTTP stream) | `plugins/platforms/ntfy/adapter.py:1` |
| DingTalk | pull (stream websocket) | `plugins/platforms/dingtalk/adapter.py:72` |
| QQ Bot | pull (websocket) | `plugins/platforms/qqbot/adapter.py:314` |
| WeCom (app) | pull (websocket) | `plugins/platforms/wecom/adapter.py:236` |
| Weixin | pull (long poll) | `plugins/platforms/weixin/adapter.py:1,56` |
| WhatsApp (Web/Baileys) | pull, via a local Node bridge | `plugins/platforms/whatsapp/adapter.py:1-2` |
| Feishu/Lark | pull by default (`websocket`); webhook optional | `plugins/platforms/feishu/adapter.py:1399,1504` |
| Google Chat | pull (Pub/Sub streaming pull) | `plugins/platforms/google_chat/adapter.py:144,704-716` |
| IRC | pull (outbound socket) | `plugins/platforms/irc/adapter.py:14,116` |
| SimpleX | pull, via a local daemon websocket | `plugins/platforms/simplex/adapter.py:1-4` |
| Photon (iMessage) | pull, via a local sidecar gRPC stream | `plugins/platforms/photon/adapter.py:1-6` |
| Buzz (Nostr) | pull (websocket subscription) | `plugins/platforms/buzz/adapter.py:2-5` |
| Teams | **push** (Bot Framework HTTP) | `plugins/platforms/teams/adapter.py:409-410` |
| WhatsApp Business Cloud | **push** (webhook) | `plugins/platforms/whatsapp_cloud/adapter.py:285-286` |
| LINE | **push** (webhook) | `plugins/platforms/line/adapter.py:449-450` |
| SMS (Twilio) | **push** (webhook) | `plugins/platforms/sms/adapter.py:136-137` |
| WeCom callback | push | `plugins/platforms/wecom/callback_adapter.py:147` |
| BlueBubbles | push (from a local BlueBubbles server) | `plugins/platforms/bluebubbles/adapter.py:222` |
| Raft | push (wake endpoint) | `plugins/platforms/raft/adapter.py:334-336` |
| A2A | push (HTTP server) | `plugins/platforms/a2a/adapter.py:23,124` |
| Webhook, Graph webhook, API server (core) | push | `gateway/platforms/webhook.py:284`, `msgraph_webhook.py:143`, `api_server.py:132` |

Your five are confirmed pull. Signal needs a local Java `signal-cli` daemon, which is a heavier install
than the others.

**Day 2 relay (design note).**
- Hermes Relay has the right shape: the gateway dials out and inbound rides that socket
  (`website/docs/user-guide/messaging/relay.md:14-35`). But it's experimental and "MAY CHANGE without a
  deprecation cycle" (`gateway/relay/__init__.py:3-8`), and its connector is a separate Nous service
  (`website/docs/developer-guide/relay-connector-contract.md:9-20`) that isn't public
  (`gh repo view NousResearch/gateway-gateway` → not found).
- **Recommendation: our own platform plugin** (platforms are a plugin type, `plugins/platforms/*`). It
  long-polls our server, which receives Teams/WhatsApp Cloud/LINE/SMS webhooks and queues them per user.
  It's a supported extension point, our server holds the platform credentials, and there's no dependency
  on an unstable contract.
- Re-evaluate Hermes Relay once it's out of experimental status.

### 3.6 Leak analysis (with our defaults)

| Path out of the PC | What closes or limits it | Residual |
|---|---|---|
| Model provider (cloud) | The user's own choice and key. Brain answers are server-written for cloud users anyway | Chat content goes to their provider. Accepted |
| Model provider (Ollama) | Passages-only tool; auxiliary pinned local; `fallback_providers: []`; posture refuses if a cloud key exists | A user can add a cloud key later; posture catches it at the next turn |
| Auxiliary model calls | Pinned to the main/local provider (§3.4) | — |
| Messaging sends | Owner-only allowlist; replies go to the owner's own chat | Brain answers reach that platform's servers (Slack, Telegram…). Stated in the guide |
| Other MCP servers | Posture includes `mcp_servers` names; unknown servers → brain refuses | Detect only: a user can add one in settings |
| Skills / plugin installs | Install deep links need confirmation (`website/docs/reference/mcp-config-reference.md:441-455`); `skills.inline_shell: false`; posture includes the plugin list | A plugin runs in-process: full escape. Detect only |
| Cron / automations | `cronjob` and `delegation` disabled; `approvals.cron_mode: deny` | Scheduled jobs created in the UI still run with the same tool limits |
| Terminal, code, browser, web | `agent.disabled_toolsets` (subtracted last) | Detect only if the user edits config |
| File writes into OneDrive / synced folders | Writes confined to `%USERPROFILE%\int3-workspace`; the launcher refuses a synced or linked folder | Reads are not confined; the user can copy and paste. Accepted |
| Clipboard / copy-paste / screenshots | None; the user's own action | Accepted, as with any app |
| Desktop browser/terminal panes | `desktop_ui` disabled, so the agent can't drive them | The user can use them directly |
| Local chat history | Stays on the PC. Accepted for the pilot | Hermes's transcript cache too |
| TTS / image / video generation | Toolsets disabled (they call third-party APIs) | — |
| Hermes update checks | Version check only; no content | — |
| Hosted memory | Our server, per user, deletable (§3.8) | — |

### 3.7 Version drift

- Store Hermes updates itself (already v0.23.1 against our v0.22.6 pin).
- At each launch the launcher reads:
  - the Hermes version (`hermes --version` through the MSIX execution alias,
    `website/docs/user-guide/windows-native.md:62`);
  - the config schema version (`_config_version`, currently 53, `hermes_cli/config_defaults.py:2700`).
- It checks both against our compat table, the M0 `hermes_compat` extended with per-release checks:
  1. **config keys**: every key in §3.1 still exists in that version's defaults (checked when we add a
     release);
  2. **toolset names**: still valid;
  3. **MCP entry**: `headers` and `tools.include` semantics unchanged;
  4. **plugin**: loads and reports available.
- **On mismatch:**
  - unknown version → warn and allow, but posture must pass;
  - a failed read-back or plugin load → the launcher doesn't mint a brain token, says why, and Hermes still
    runs plain;
  - a known-bad version → blocked.
- **Weekly CI-free check:** build the latest Hermes tag from source, run the plugin and config contract
  tests against it (as M1 did for `normalizeRegistry`), and record the result.

**Drift v0.23.1 → v0.23.3** (`b65acf3fdc` → `caafe538`, 19 Nov 2026; cited `v0.23.1 path:line` / `v0.23.3 path:line`).
Validated live on 2026-11-24, Windows 11, v0.23.3 Desktop from source with the launcher, turns (a)–(h) of the
deploy-plan local checks plus the Hermes Cloud refusal. Dev-build only: the first Anthropic call installs the
`anthropic` SDK and needs a Hermes restart (the Store bundle ships it, `apps/desktop/BUILDING.md`).
No policy key, toolset name or verdict input changed, so `local_policy.py` is unchanged. Compat rows:
`backend/app/control_schema.sql` (hosted `untested`, local `supported` from control v5; registry version 2 at `apps/desktop/electron/connection-registry.ts:43`).

| What local mode relies on | Result | Evidence |
|---|---|---|
| Toolset names (`agent.disabled_toolsets`) | Same | `toolsets.py` byte-identical |
| Subtraction applied last on Desktop | Same | `tui_gateway/agent_factory.py:446-462` / `:462-478` (moved +16) |
| `memory_enabled`, `user_profile_enabled`, `nudge_interval`, `provider` | Same defaults | `hermes_cli/config_defaults.py:1296-1309` / `:1262-1275` |
| `approvals.mode/cron_mode/unattended_mode`, `skills.inline_shell`, `auth.adopt_external_logins`, `fallback_providers` | Same defaults | `config_defaults.py:1657-1662,1452,1739,24` / `:1623-1628,1418,1705,25` |
| `_config_version` | 53 → 54: only `prompt_caching.cache_ttl` | `hermes_cli/config_migrations.py:789` @v0.23.3 |
| Memory provider plugin API | Same | `agent/memory_provider.py` byte-identical |
| Plugin discovery from `$HERMES_HOME/plugins` | Same for `int3` (name must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`) | `plugins/memory/__init__.py:148-160` @v0.23.3, `plugins/plugin_loader.py:93-98` |
| Memory provider tools gated off | Now also by `all` / `*` in `disabled_toolsets` (we list neither) | `agent/memory_manager_tools.py:30` |
| Memory manager skipped | Only in a hosted scope (`host_feature_enabled("builtin_memory")`), never on a local install | `agent/agent_init.py:1148` @v0.23.3, `tools/hosted_tool_policy.py` (new) |
| `mcp_servers` `url`, `headers` with `${VAR}`, `timeout`, `tools.include` | Same; interpolation now runs before the suspicious-entry filter | `tools/mcp_tool_config.py:766` @v0.23.3 |
| `tools.resources` / `tools.prompts` | Same | `tools/mcp_tool_registration.py:190-191` / `:193-194`; `tools/mcp_tool_schema.py:332` / `:336` |
| Suspicious-MCP migration | Moved to `config_migrations.py`; checks only `command`/`args`/`env`, so a URL entry is never flagged | `hermes_cli/config.py:1252` / `config_migrations.py:816`, `hermes_cli/mcp_security.py:335-379` |
| `mcp_servers.<n>.disabled: true` | Now also means off (it only switches our own brain off) | `tools/mcp_tool_common.py:151-157` @v0.23.3 |
| `tools.tool_search` | Same parsing; two tools added to the default defer list (we set `off`) | `config_defaults.py:1970` / `:1936` |
| `HERMES_WRITE_SAFE_ROOT` | Same reader; enforcement same or stricter (`~/.ssh/config` no longer skips the root check; drive spellings normalized) | `agent/file_safety.py:223-229,283-307` / `:330-336,388-413`; write/patch/delete/move at `tools/file_operations.py:1310,1349,1530,1630` / `:1324,1363,1544,1644` |
| `HERMES_HOME` | Default `%LOCALAPPDATA%\hermes` same; now launch-only (ignored inside `.env`; the launcher sets it in the process env). **Desktop falls back to a legacy `~\.hermes` when `%LOCALAPPDATA%\hermes` does not exist and `~\.hermes` does** (and honours the user's registry `HERMES_HOME`): seen with Store Hermes 2026.7855.419.0 on 2026-11-25. The launcher assumed `%LOCALAPPDATA%\hermes` and would have configured and reported a folder Hermes does not read; it now resolves the home exactly as Desktop does (`launcher/src-tauri/src/local.rs` `resolve_desktop_home`) | `hermes_constants.py:61` / `:74`, `LAUNCH_ONLY_ENV_KEYS` at `:906`; `apps/desktop/electron/data-paths.mjs:41-66` @v0.23.3 |
| Shared-metrics consent (`offer_version` 2) | Same | `hermes_cli/observability/shared_metrics_consent.py` byte-identical |
| `hermes://open/settings?tab=providers` | Same | `apps/desktop/src/lib/hermes-open-target.ts`, `electron/deep-link-protocol.ts` byte-identical; `settings/index.tsx:76,201` / `:79,205` |
| Claude Code / Codex login reuse | Same readers and source labels | `agent/credential_sources.py` byte-identical; `agent/credential_pool.py:2579` / `:2494` |
| **Confirmation card (elicitation)** | **Changed.** With a clarify surface bound (Desktop), an empty-schema elicitation is a clarify card "int3_brain asks: …" with **Yes / No**; only Yes accepts. Without one, the yes/no approval as before. Forms Hermes cannot fill are now declined | `tools/mcp_tool_sampling.py:293-295` / `:265-295,351-372`, `tools/mcp_elicitation_form.py:319-343` (new) |
| **Cloud backup (new)** | **New egress.** Settings › Backup moves this agent into a Hermes Cloud agent: `hermes backup`, then upload. The archive includes `.env` (so `INT3_BRAIN_TOKEN`) and `state.db` (chats, so brain answers). No config key turns it off on a local install | `apps/desktop/src/app/settings/backup-settings.tsx`, `src/lib/agent-transfer.ts:1-10,189-208`, `hermes-cloud-agents.ts:36`, `hermes_cli/backup.py:172-174` @v0.23.3 |

**Store Hermes, first run on Windows 11 (2026-11-25..27), package `NousResearchInc.HermesAgent` 2026.7855.419.0 =
Hermes v0.23.4** (the Store had already moved past v0.23.3). Differences from the from-source build, all
fixed in the launcher:
- **Home:** Desktop used a legacy `~\.hermes` because `%LOCALAPPDATA%\hermes` did not exist (data-paths.mjs
  :59-62); the launcher now resolves the home the same way. The `hermes` CLI does NOT apply that legacy rule
  (it wrote `%LOCALAPPDATA%\hermes`), so the launcher always passes `HERMES_HOME` to it.
- **Process:** the Store build runs `Hermes Agent.exe`, not `Hermes.exe`; the launcher looked for the
  latter, so it never restarted Store Hermes. Both names are recognised now.
- **The agent backend outlives the window:** Desktop's backend is a `gateway run` process that keeps
  running after the window closes, with the MCP header (brain token) and config it loaded. After the 24 h
  token expired, a relaunch reopened the window onto the same gateway and every brain call stayed
  refused ("access has expired"). The launcher now stops the gateway on every launch: it always runs
  `hermes gateway stop` (same home) and then requires both exit code 0 and no live process for the PIDs in
  `gateway.pid` / `gateway.lock` / `gateway_state.json` (`local.rs` `stop_gateway`; v0.23.4
  `gateway/status.py:41,308-312,778-786`; stop command `hermes_cli/gateway.py:5227-5275`). Hermes refuses
  (exit 1) while a session has live work (`hermes_cli/gateway_lifecycle_guards.py:97-129`) and reports
  success even if the process is still exiting after 10 s (`gateway.py:1938-1955`). Either way the launch
  **fails with nothing written and no token minted**; the launcher never passes `--yes` to interrupt work.
  The int3 memory plugin was unaffected: it reads the token from `.env` per call.
- **Re-check the gateway's process image name on every Hermes version bump.** "Still running" means a
  recorded PID whose image name starts with `python` (`local.rs` `live_gateway_pids`; at v0.23.4 the gateway
  is `python.exe -m hermes_cli.main --profile default gateway run`, from the Store bundle's own Python). If a
  release renames that image (a frozen `hermes-gateway.exe`, say), a gateway that is still alive no longer
  counts as alive, so an unfinished stop would pass as confirmed and Hermes could keep the old brain token.
  On each bump: run `tasklist /FI "PID eq <gateway.pid>"` against the new build and update the match and
  its test (`only_a_live_python_process_counts_as_the_gateway`) before recording the release.
  - Checked 2026-12-01: the Store auto-updated this PC to 2026.7946.591.0 (not yet in `hermes_compat`).
    Its gateway is still `python.exe`.
- **Network with a model on this PC (M3): what Hermes still fetches.** Hermes has no general offline
  switch. Searched at Store 2026.7946.591.0 (v0.23.5) for `offline`, `HERMES_OFFLINE` and `NO_NETWORK`:
  none in the agent payload.
  - **Switched off by the launcher** (documented keys in `hermes_cli/config_defaults.py`, posture
    requires them):
    - `model_catalog.enabled: false` (`:1984-1986`): the curated OpenRouter / Nous model-list manifest
      from `hermes-agent.nousresearch.com`;
    - `plugins.auto_update_check_hours: 0` (`:1671`): the plugin update check;
    - `updates.check: false` (`:2293-2295`): passive version checks.
  - **No setting exists, so these still go out:**
    - the live plugin catalog, `hermes-agent.nousresearch.com/docs/api/plugin-catalog.json`, redirected to
      `nousresearch.github.io` (`hermes_cli/plugin_catalog.py:40,444`, 6 h cache);
    - models.dev (`config_defaults.py:2012`, URL override only).

    Neither is a model API, and neither request carries a question, an answer or company data.
  - **Not fetched with a local model.** The OpenRouter `/api/v1/models` capability lookup
    (`hermes_cli/models_reasoning_caps.py:272`) runs only for an OpenRouter base URL
    (`agent/reasoning_params.py:108-115`).
  - **Re-check these keys on every Hermes version bump.**
  - **Measured 2026-12-02, one full qwen3:4b turn** (16:01–17:04 UTC, Store v0.23.5, all keys above
    set):
    - A per-process TCP record (500 ms samples, no admin) shows Hermes's processes connecting only to
      the VM, which hosts the MCP and memory endpoints.
    - Ollama itself connected once to `ollama.com` (Ollama Cloud's host) when `ollama serve` started,
      before the turn. That is outside Hermes, and no documented Ollama switch for it was found.
    - The pktmon capture of that turn is lost: it was stopped 17 h late, and its 1 GB circular file and
      Windows' 1 MB DNS-client log had both wrapped.
    - A sampler can miss a connection shorter than 500 ms, so this is not yet the packet-level proof.
      **Next time:** stop the capture as soon as the turn ends, and raise the DNS-client log size first
      (`wevtutil sl … /ms:`).
- **M4 must revisit this.** The gateway is also the process that hosts the messaging platforms
  (`gateway/run_adapters.py:176-201`, `:1298` @v0.23.4), and Desktop attaches to it rather than owning it
  (`apps/desktop/electron/local-gateway.ts:8`, `backend-recycle.ts:10`). Today local mode configures no
  messaging, so stopping it is harmless. Once Slack/Telegram are set up, every launch would take the bots
  offline until the next gateway start, and the 24 h brain token would still need a restart or a live
  reload (`/reload-mcp`) to reach them.
- **Not driveable remotely:** a packaged build never opens its renderer debugging port (dev-cdp.ts), so the
  step-8 chat turns were typed by the owner and read back from Hermes's own `state.db`.
- **Updates:** Store auto-update is on by default (no policy set). An unrecorded build shows "not tested
  with int3 yet" and still launches (`hermes.rs` `policy`): the posture check, not the version, is what
  protects the brain.
- **v0.23.3 → v0.23.4 drift** (files local mode relies on): only `agent/file_safety.py` (a new helper),
  `apps/desktop/electron/connection-registry.ts` (plugin "launcher" profile routes skipped in the v1
  migration; `REGISTRY_VERSION` still 2, now `:44`) and unrelated `config_defaults.py` keys changed. Toolsets,
  the memory provider API, `data-paths.mjs`, the card, the Cloud check inputs and credential sources are
  byte-identical. Compat row `v0.23.4` (`control_schema.sql`); the Store build 2026.7855.419.0 is recorded
  with `admin record-build`.
- **Two verdicts per release (control v5).** `hermes_compat.state` is the hosted verdict (a desktop against
  the v0.22.6 backend pin) and `local_state` the local-mode one, which involves no backend. GET
  `/launcher/compat` returns both and the caller's `mode`, and the launcher shows that mode's verdict (and a
  local launch refuses `blocked`, as a hosted one does). v0.23.3 and v0.23.4 are local `supported` (validated
  live 2026-11-24 and 2026-11-27) and hosted `untested`; v0.23.1 (from source only) stays untested in both.
  The migration sets those two once, when it adds the column, so an operator's later change is kept.

**Cloud backup, decided (owner, 2026-11-24): detect, refuse, and tell partners.** From v0.23.3 source:
- **(a) Manual only.** Settings › Backup & Transfer (`apps/desktop/src/app/settings/backup-settings.tsx:177-218`)
  needs a Hermes Cloud sign-in (`:242-243`, an Electron portal session, `electron/main.ts:15004-15016`),
  an agent picked and **Replace** clicked (`:267-279`). The ⌘K rows only open that tab
  (`settings/backup-palette.ts:27-47`), as does the portal's `hermes://open/move-to-cloud` link (`:10-16`).
  No scheduler, CLI command or Python path uploads to Cloud: the transfer endpoints
  (`hermes_cli/web_routers/transfer.py:83,126,154`) are driven only by `src/lib/agent-transfer.ts:365-430`.
  The pre-update `pre_update_backup` (`config_defaults.py:2306`) and the local Backup card write
  archives on this PC only.
- **(b) What is uploaded:** `hermes backup` of the whole Hermes home (`web_routers/ops.py:601-617`), streamed
  in 8 MiB chunks to the Cloud agent and restored there (`agent-transfer.ts:252-332,365-430`). Included:
  `config.yaml`, **`.env`** (so `INT3_BRAIN_TOKEN` and `INT3_MEMORY_URL`), `auth.json` (model sign-ins),
  **`state.db`** (all chats, so brain answers), `vault.*`, `SOUL.md`, `plugins/` (our plugin's code), skills
  and kept media (`hermes_cli/backup.py:114-115,170-174`). Excluded: caches, venvs, `node_modules`, browser
  profiles, prior backups, secret caches (`backup.py:81-108,133-149`). Memory-provider data outside the home
  only via `backup_paths()` (`backup.py:229-258`): ours declares none and our memories stay on our server.
- **(c) Local marker: yes.** The Cloud sign-in itself sits in Chromium's cookie store (not readable), but
  every transfer first saves the target agent in Hermes's `connections.json`
  (`hermes-cloud-agents.ts:69-104`, called at `backup-settings.tsx:186` before the upload at `:188`), as
  `kind: "cloud"` (`electron/connection-registry.ts:50`) at a `*.agents.nousresearch.com` host
  (`apps/shared/src/hermes-cloud.ts:8-21`). The launcher reports `hermes_cloud` (`local.rs`
  `hermes_cloud_in`, watched every 15 s) and `evaluate()` refuses the brain while it is true or unreadable.
  The check keys only on that entry's `kind` and URL host; int3's own entries are `kind: "remote"`
  (`launcher/src-tauri/src/registry.rs:46`) and never match (`local.rs` test
  `our_own_int3_entries_never_count_as_hermes_cloud`).
- **Back up, then delete the entry:** the first report that sees a Cloud entry **signs the device out**
  server-side (`routes.py` `local_posture`, `tokens.revoke_device`): every token it holds, the brain token
  included, stops at once, and the launcher forgets the device and removes the token from `.env`.
  Deleting the entry afterwards changes nothing; only a new invite signs the person in again
  (`test_hermes_cloud_signs_the_device_out_and_deleting_the_entry_does_not_bring_it_back`). An unreadable
  `connections.json` only refuses. Partners are told not to use it (`docs/PARTNER_GUIDE_LOCAL.md`).
- **Residual:** a transfer made while the launcher is not running is seen at the next launch, and the
  token uploaded with it works until then (at most its 24 h life).
- **"Other" on the card** (live, v0.23.3): free text is not an answer the card can use; Hermes returns
  `decline` with no content (`tools/mcp_elicitation_form.py:319-328`), so nothing is proposed and the
  typed text does not reach the assistant. Only typing exactly yes/y/true/1/on accepts.

**Getting Hermes: one click, Store build only** (launcher `install.rs`; tested 2026-12-04, v0.23.5).
- **How it installs:** the Get Hermes button runs
  `winget install --id 9PMXK8CZC7KR -s msstore --accept-package-agreements --accept-source-agreements --silent`
  with no window. Product 9PMXK8CZC7KR is the Microsoft Store listing of the build we validate.
- **Falling back:** if winget is missing or blocked, or exits non-zero, the launcher opens the Store page
  instead, as before. The launcher keeps polling `hermes::detect()` either way.
- **winget's exit 0 is not trusted.** Right after an uninstall, the Store's queue failed the item with
  `0x80240024` (WU_E_NO_UPDATE) after 11 s, yet winget printed "Successfully installed" and exited 0. A
  success therefore stands only if `detect()` finds Hermes within about 90 s (`install::confirm`).
- **Still installing, not failed:** a winget timeout (20 min) or a success Hermes hasn't confirmed is
  `Pending`. The Store's install queue carries on without winget (one queued item here finished minutes
  after its winget had given up). The checklist stays on Installing ("finishing in the Microsoft Store")
  and the page keeps polling `detect()`.
- **Progress (launcher `progress.rs`, 2026-12-13):** the install runs in a detached helper
  (`int3.exe --install-hermes`) that holds `%APPDATA%\int3\install.lock` and writes `install-state.json`
  every 2 s; the page polls it, so a reopened int3 follows the running install instead of starting a
  second winget. The numbers come from winget's own output (its percentage bar, and "a MB / b GB" when it
  prints bytes); progress during the licence step is ignored. Not the Store's `AppInstallManager`:
  Microsoft documents it as "protected by a private capability that is restricted to apps that are
  developed by Microsoft". The screen is a checklist Found → Downloading ("X of Y GB (N%) — about M min
  left", the estimate from a smoothed measured rate, shown only after 30 s) → Installing → Ready, with
  "Watch in Microsoft Store" (`ms-windows-store://downloadsandupdates`). No new progress for 120 s while
  downloading → "The download seems stuck" with Open Microsoft Store and Try again (kills the helper's
  process tree, starts a fresh one). If winget prints no numbers at all for 120 s the page says so and
  points at the Store's Downloads page instead of claiming a stall. Done → a Windows notification and an
  explicit "✓ Hermes is installed" before sign-in.
  Observed on 2026-12-13 (Hermes Agent v1.0.3, package 2026.8299.1770.0, winget v1.30.320, two fresh
  installs of ~3 GB in 2 min 17 s and 2 min 46 s): winget printed "Starting package install..." and then
  nothing until "Successfully installed": no percentage and no sizes. So whenever there are no numbers the
  Downloading step shows the elapsed time, "Usually 2–20 minutes" and points at **Watch in Microsoft
  Store**, from the start of the download.
- **"Installed" means ready (launcher `hermes.rs` `assess`, 2026-12-13):** the package's Get-AppxPackage
  Status is `Ok`, its InstallLocation and `Hermes Agent.exe` exist, AND the Store build's CLI alias
  (`%LOCALAPPDATA%\Microsoft\WindowsApps\hermes.exe`) answers `--version` within 15 s. `hermes_present`
  (Get Hermes), `hermes_status` (Library), Launch and the install helper's confirmation all use it, so Get
  Hermes stays (with its progress) until then, and the Library disables Launch with "Hermes isn't ready" and
  a Set up Hermes button back to that screen. The `--version` answer is remembered per package version so
  the 3 s poll doesn't start Hermes's CLI each time. Not using the Store's install item (AppInstallManager:
  Microsoft-only capability, above). Sampled every second on this PC, a first install showed the package
  going from absent straight to Ok with its folder, exe and alias; the in-between state the bug report saw
  was not reproduced here, so the check covers each part separately.
- **Launch never waits forever (launcher `cmd.rs`):** every external command runs hidden, with no stdin
  and a limit, after which it and its children are killed (`taskkill /T /F`) and the launch ends with a
  plain message: the MSIX query 20 s, `hermes --version` 15 s, each `hermes config set` 30 s,
  `hermes gateway stop` 30 s (then up to 15 s of checks, 10 s per `tasklist`), `taskkill` 10 s, `reg
  query` 5 s; HTTP calls 20 s (api.rs). All of it runs on blocking threads, not the UI thread or the async
  workers the page's other calls use. The page shows "Setting up Hermes… (step n of m): what" for each step
  (local mode: 6 steps; hosted: 4), and Launch is clickable again after any failure. The brain token is
  still written last, after a good verdict, so a failed launch leaves no connected half-setup. Measured on
  this PC before the change: a first launch ran ~17 Hermes CLI calls (1–5 s each) in ~52 s, all under one
  unchanging "Starting Hermes…".
- **Logging:** `%APPDATA%\int3\install.log` holds the time, the exit code and winget's first output line,
  with the profile path and user name removed.
- **Why not Nous's `install.ps1`:** `scripts/install.ps1:1` is "git checkout + venv + hermes command on
  PATH". With `-IncludeDesktop` (`:8`) it builds Desktop from source. It never installs the Store package
  that the compat table, the MSIX detection (`hermes.rs`) and every live check were run against, and its
  checkout updates "release to release" or "every commit" (`:18-21`). Adopting it would mean validating
  a second, self-built Hermes.
- **Size and time:** the Store package is 2.8 GB.
  - A first install on the test PC's Wi-Fi took about 19 minutes (about 2.7 MB/s).
  - A reinstall a few minutes later took **4 min 51 s** from the click to the launcher's next screen. It was
    probably served partly from Windows' download cache.
- **No prompts:** during the clean run, a watcher listing every new visible window saw none: no Store
  window, no Microsoft account sign-in and no agreement prompt. No Microsoft account was signed in; the
  Store logged "no user tickets" and installed anyway.

**Desktop's first-run onboarding** (identical in v0.23.4 and v0.23.5; cited at v0.23.5). There are two
separate onboardings:
1. **The renderer's provider picker** (`apps/desktop/src/store/onboarding.ts`):
   - It is shown while Hermes has no usable inference provider (`:131`, `refreshOnboarding` `:856-882`).
   - Completion is the localStorage key `hermes-desktop-onboarded-v1` (`:128`, `:146-160`); skipping is
     `hermes-onboarding-skipped-v1` (`:129`, `:162-172`).
   - No setting controls it. The only documented way past it is a home that already has a working provider
     (`apps/desktop/scripts/perf/README.md:61-62`). In int3 that picker is where the partner chooses a model,
     the same screen as **Choose AI model**, so we leave it.
2. **The first-run onboarding chat** (`hermes_cli/onboarding_run.py`):
   - It opens on the first Desktop launch of a fresh install (`should_run` `:20-30`).
   - On that boot, `latch_first_install` writes `onboarding.run: true` and **reserves a Nous free-tier trial**
     (`:41-51`), which is a cloud model.
   - "Fresh" means no provider, key, login, message, profile or `onboarding.run: false` in any Hermes root
     (`hermes_cli/install_state.py:34-41`). The int3 settings we write are none of these, so **our launch does
     not skip it** on a new PC.
   - Hermes documents the switch: `onboarding.run`, "Set `false` to never show it; managed installs can pin it"
     (`website/docs/user-guide/configuration.md:3416-3424`, default at `hermes_cli/config_defaults.py:2267-2271`).
   - A related documented key, `onboarding.profile_build: "off"` (`configuration.md:3422`), stops the
     first-message offer to build a user profile into memory.
   - **Applied (approved 2026-12-04):** the local policy sets `onboarding.run: false` and
     `onboarding.profile_build: "off"` (`local_policy.py` `ONBOARDING_CONFIG`). The launcher reports both as
     Hermes reads them (`local.rs` `onboarding_fields`). Posture refuses either one switched back on, and
     refuses a launcher that doesn't report them (fail closed).
   - **YAML trap:** Hermes reads config.yaml with PyYAML (YAML 1.1), where a bare `off` is the boolean
     false, which Hermes treats as "ask". The launcher's parser (YAML 1.2) would read the same text as the
     string "off". So the launcher counts "off" only when the file visibly quotes it, as `hermes config set`
     writes it (`profile_build: "off"`, checked live on v0.23.5).

#### Hermes v1.0 default plugins (cited @v1.0.3, package 2026.8299.1770.0 = tag commit 0d11464)

**Validated live, 2026-12-13.** A fresh install on Windows 11: Hermes uninstalled and every Hermes/int3 folder
moved aside. The launcher was at 45d0f83 and the server deployed at 45d0f83. Model: Claude through the PC's
Claude Code login (`personal_login`).
- **Install and first launch.**
  - Get Hermes installed the package in 2 min 32 s.
  - Sign-in, then the first Launch passed posture in 34.1 s.
  - The home's `plugins/` held only `int3`; the four Nous plugins were never fetched. `plugins.disabled` listed
    all four, with `security.allow_lazy_installs: false`.
- **Checks:**
  - (a) A cited answer: "2pm [claim:47]… [claim:48]".
  - (b2) Remember → scope question → company-wide → confirmation card answered Yes in Desktop (through Windows
    UI Automation; packaged Desktop never opens a debugging port, `apps/desktop/electron/dev-cdp.ts:15-16`)
    → `propose_claim` `status: pending`.
  - (c) Memory recalled.
  - (g) Terminal switched back on with `hermes config set`. The launcher re-reported within seconds, and the
    brain refused with "tools switched back on: terminal". Relaunch put it back and the answer was cited again.
  - (h) Sign-out removed the brain token, and the next question was refused.
- **Launch time.** The first launch made ~17 one-key `config set` calls in 52-56 s, and a relaunch took 82-85 s.
  After this change, a first launch takes 34.1 s. A relaunch takes 14.2 s with nothing to write, or 18.2 s
  when one section changed.

- **What happens.** Hermes v1.0 installs every catalog plugin marked `default:` into each new home, at the
  catalog's pin, and **enables** it, exactly once per home (`hermes_cli/default_plugins.py:1-8,10-19`,
  recorded in `_default_plugins_installed`). It runs:
  - on CLI starts (boot step `step_install_default_plugins`, `:815`, which spawns a detached child);
  - in Desktop's and Docker's preflight;
  - on `profile create`.

  On a fresh PC the first `hermes config set` int3 ran was enough. All four then showed in
  `plugins.enabled`.
- **The four, as of v1.0.3** (`plugin-catalog/<name>.yaml`):
  - `google`: the Gemini model provider.
  - `hermes-mobile-app-connector`: push notifications through the Nous relay (APNs/FCM), plus a send-only
    `push` gateway platform. It also adds `mobile_*` tools that reach a paired phone's calendar, reminders,
    health data, contacts, location and alarms, and dashboard routes for pairing. It runs 2 background
    threads. With no phone paired it "loads quietly", and no agent has device access.
  - `qqbot` and `weixin`: QQ and WeChat **messaging gateways**. Each stays idle until credentials or a QR
    login are set.
- **Documented off-switches.**
  - `security.allow_lazy_installs: false` stops the fetch (`default_plugins.py:21-22`, policy
    `:295-308`, re-checked at `:323-327`; `reference/package-management.md:243-247`).
  - `HERMES_DISABLE_LAZY_INSTALLS=1` does the same for one process (`reference/environment-variables.md:862`:
    internal, never in `.env`).
  - `plugins.disabled` "won't load even if also in enabled" (`user-guide/features/plugins.md:1010-1013`).
    A disabled default keeps that choice across Hermes updates (`default_plugins.py:4-6`, `plugin-catalog.md:173-180`).
- **What int3 does (launcher `local.rs`, server `local_policy.py`):**
  - Every Hermes CLI call int3 makes goes through `hermes_cmd()`, which carries
    `HERMES_DISABLE_LAZY_INSTALLS=1`. So int3's own calls never trigger the install, even before the
    setting is written.
  - The policy sets `security.allow_lazy_installs: false`.
  - At every launch the launcher removes the policy's `plugins_off` list (the four) from `plugins.enabled`
    and adds it to `plugins.disabled`. The user's other entries stay.
  - The report adds:
    - `plugin_states`, each installed plugin as `enabled`, `disabled` or `not_enabled`;
    - `allow_lazy_installs` (a missing key means Hermes's default, true).
  - Posture allows only the named Nous plugins, and only when reported `disabled`.
    - A Nous plugin that is switched on is refused by name ("Hermes plugins switched on: …").
    - Any other plugin is refused by name ("extra Hermes plugins installed: …").
    - Lazy installs left on are refused too.
  - A half-installed `.install-*` folder (Hermes's staging name) is left out of the report only if it is
    gone within 3 checks 5 s apart. One that stays is reported, and refused.
- **Background starters in v1.0.**
  - Desktop starts its gateway with `gateway ensure`, and the gateway outlives the app
    (`windows_package_update_gateways.py:5-6`).
  - CLI chat clients start an idle-exit gateway (`gateway_runtime_attach.py:95-112`).
  - Any CLI start can spawn the default-plugin child.
  - Nothing starts at sign-in:
    - the AppxManifest declares no StartupTask (only the `hermes` protocol, the three CLI aliases and a
      CopilotKeyProvider);
    - Desktop has no `setLoginItemSettings`;
    - in runs sampled every second, Desktop never started on its own.
- **Faster apply.**
  - `hermes config set` takes one key per call (`hermes_cli/subcommands/config.py:27-34`), and there is no
    batch or import command.
  - Editing config.yaml directly is documented, but Hermes's own writer canonicalizes the file.
  - So the launcher writes one `config set <section> <mapping>` per top-level section: the section as the
    file holds it, with int3's keys laid over it (`grouped_writes`). Sections that already match are
    skipped.
- **Config keys v0.23.5 → v1.0.3.**
  - Every key int3 sets exists in both versions with the same default and the same reader semantics:
    - `approvals.mode` modes are still `manual|smart|off` (`approval/context.py:347`);
    - `tools.tool_search.enabled` is still `auto|on|off` (`tools/deferral.py:350`);
    - `onboarding.run` is still read from the root config (`hermes_cli/onboarding_run.py:16-38`);
    - shared-metrics `OFFER_VERSION` is still 2;
    - the MCP `tools.include|resources|prompts` and `timeout` keys moved to `tools/mcp/` unchanged;
    - the `auxiliary` task list is identical.
  - The toolsets int3 disables all still exist (now in `tools/toolsets.py`). Eight messaging toolsets left
    the core (`hermes-qqbot`, `hermes-weixin`, `hermes-wecom*`, `hermes-feishu`, `hermes-dingtalk`,
    `feishu_doc|drive`), moving to plugins such as the two above.

### 3.8 Server changes

| Piece | Reused | New |
|---|---|---|
| Auth | Launcher device sessions, tokens, revocation, launcher edge (`int3_ai/backend/app/launcher/*`) | A `brain` token kind; introspection with a 30-second cache |
| Brain MCP | `brain-mcp/server.py` tools (`int3_ai/deploy/hermes/brain-mcp/server.py:75-138`) | One multi-user HTTPS endpoint: the token resolves the user per request (replaces one sidecar per user) |
| Answers | `/v1/brain_ask` (`int3_ai/backend/app/api/v1.py:394`) | — |
| Passages-only | `/v1/search` plus `retrievals` (`:167`, `:132-152`) and `/v1/validate` (`:467-517`), bound to session and tenant, with expiry | MCP tools `search_brain` and `validate_citations`; passage ids in output |
| Rate limits | Gateway sliding window (`int3_ai/gateway/limits.py:1-11,82`); capture limit (`int3_ai/backend/app/capture.py:92`) | Per-user brain-query limits (default 30/min, 500/day), Postgres-backed |
| Audit | `retrievals` | `brain_audit`: user, device, tool, question, answer or passage ids, refused, posture hash, time. Per tenant, retention 90 days |
| Memory store | Tenant DB + pgvector (`int3_ai/backend/app/schema.sql:1,56`) | `user_memories` (below) plus the memory API |

**Memory schema.**
- Lives in the tenant DB: `user_memories(id, user_id, kind ['fact','preference','turn_summary'], content,
  embedding vector(384), source_session, created_at, deleted_at)`.
- Every query filters by the token's `user_id`; the API never takes a user id from the client.
- Deletion is a hard delete, either by the user via a memory tool or by an admin for offboarding. Removing a
  user deletes all their rows.

**Citations without server-side generation (Ollama).**
1. `search_brain` returns passages tagged `[P1]..[Pn]` plus a `retrieval_id`.
2. The local model must cite tags. Our plugin's `sync_turn` sees the final answer
   (`agent/memory_provider.py:157-163`) and calls `/v1/validate` with the cited ids.
3. Invalid ids are logged and flagged on the next turn.
- This is **advisory**: a plugin can't edit an answer already shown. It's structural on the server (only
  retrieved ids validate) but not enforced at display. **Recommendation: both modes.** Cloud users keep
  server-written answers (structural, threshold-gated). Ollama users get passages with validated, advisory
  citations.

**Server size and cost.**
- Local mode has no per-user containers: brain (~500 MiB measured), DB, one MCP endpoint and the memory API.
- That fits `e2-standard-2` (2 vCPU, 8 GB) at about **$60/month** (listing price $0.0827/h × 730, unverified
  in Google's calculator), for hundreds of users. The limit is reranker CPU per query, not memory, and isn't
  measured yet.
- Hosted mode today: `e2-highmem-2` at about $92/month for 9–12 users (`deploy/gcp/RUNBOOK.md`).

---

## 4. Milestones and effort

Effort is engineering days for one person, from experience with this codebase. It doesn't include waiting
on partner sessions.

| # | Milestone | Pilot or day 2 | Effort |
|---|---|---|---|
| L1 | Multi-user brain MCP endpoint, brain token kind, introspection, rate limits, audit table | Pilot | 5–7 days |
| L2 | Memory API, schema and deletion; int3 memory plugin (stdlib) and its tests | Pilot | 6–8 days |
| L3 | Launcher: config writer via `hermes config set`, read-back, plugin install, posture, compat per version, Providers deep link | Pilot | 5–7 days |
| L4 | Passages-only tools, citation validation via the plugin, Ollama config pinning | Pilot | 3–4 days |
| L5 | Messaging setup for Slack, Telegram, Discord and Email (owner allowlist); Signal documented, not wizard-driven | Pilot | 3–4 days |
| L6 | Test pass (Win10 source build) and first partner session (Win11 Store) | Pilot | 3–4 days |
| | **Pilot total** | | **about 5–7 weeks** |
| D1 | Relay: our platform plugin plus the server webhook queue (Teams, WhatsApp Cloud, LINE, SMS) | Day 2 | 10–15 days |
| D2 | Optional Docker sandbox to bring back terminal and code | Day 2 | 5–10 days |
| D3 | MCP OAuth (option B) for long-running unattended gateways | Day 2 | 5–8 days |

---

## 5. Risks and open questions for you

**Risks.**
1. **The PC isn't ours.** The tool lockdown is detection plus refusal, not prevention (§3.1). If a customer
   needs prevention, they need hosted mode.
2. **Store auto-updates.** A Hermes release can rename a key or toolset. The compat check and weekly
   source-build check catch it, but a partner may hit it first.
3. **Hosted memory is a new data store** of personal content. It needs a retention and deletion policy
   before real customers.
4. **Messaging replies leave via the platform** (Slack, Telegram…) even when the model is local.
5. **Signal** needs a local Java daemon, which is a support burden.

**Open questions.**
1. Is "detect and refuse" acceptable for the pilot, given the plain-language caveat?
2. Disabling `file` as well: the agent can't save documents. OK for the pilot?
3. May the launcher open Hermes's Providers page by deep link? The exact path is unverified and needs a test.
4. For cloud-model users, should brain answers stay server-written (our model cost), or switch to
   passages-only (their model writes)?
5. Memory retention: how long, and should users see and delete their memories in int3?
6. Messaging: which of the five go in the first wizard? I'd suggest Slack and Telegram first.

---

## 6. Test plan

We have no Windows 11 PC; the dev PC is Windows 10, which can't install the MSIX.

1. **Windows 10, Hermes v0.23.1 built from source** (as done for v0.22.7). This covers:
   - config writes and read-back;
   - layering: toggle tools in the UI and confirm they stay off;
   - plugin load, offline behaviour and revocation mid-session;
   - posture refusal after a manual config edit;
   - the passages-only path with Ollama, with Windows `pktmon` capture proving there are no calls to cloud
     model hosts;
   - Telegram (polling) with a synthetic bot.
2. **Contract tests against each Hermes tag** (no Windows needed): load config with Hermes's own loader;
   import and exercise the plugin against `agent.memory_provider`; resolve toolsets with Hermes's resolver.
3. **Server tests:** token kinds, introspection, rate limits, the audit row per call, memory isolation
   (user A never sees B), deletion, `/validate` across sessions.
4. **First partner session (Windows 11, Store Hermes):** the only test of Store install, real HERMES_HOME,
   the MSIX execution alias and the deep link. It reuses the guided-session format and adds:
   - a memory check across two sessions;
   - a sign-out check that the brain stops within 30 seconds;
   - a check that tools stay disabled after the user toggles them.
5. **Not covered until then:** MSIX-specific behaviour, Windows 11 only quirks, and Store update timing.
