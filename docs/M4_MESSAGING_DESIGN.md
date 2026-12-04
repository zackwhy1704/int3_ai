# M4: Slack and Telegram in local mode (design only)

Status: design, 2026-12-04. No code yet. Citations are `path:line` in the Hermes **v0.23.5** source (the Store
build this PC runs, 2026.7946.591.0) unless marked otherwise. "To test" marks what the source doesn't settle
and must be shown on this PC (§6).

## In plain language

A partner wants to ask the company brain from Slack or Telegram as well as from the Hermes window. Hermes
can do this: its background process (the "gateway") holds the Slack and Telegram connections. Both platforms
are *pull*, so the PC only dials out and no port is opened.

Three things make it harder than it sounds:

1. **The gateway outlives the Hermes window and int3.** Our brain token is baked into that process when it
   starts, so a new token means restarting it. Today int3 restarts it at every **Launch Hermes**; with
   messaging, it would also have to restart it about once a day while nobody is looking, without dropping
   messages. Telegram keeps messages queued meanwhile; Slack has to be tested.
2. **Anything posted to a channel is shared with the whole channel.** A brain answer in a Slack channel or
   Telegram group reaches people who may not be allowed to see it. The safe default is **direct messages
   with the owner only**.
3. **Every user needs their own Slack app and their own Telegram bot.** Two PCs can't share one bot.

Recommendation: DM-only, owner-only, Slack and Telegram only, with int3 running in the background to keep the
token fresh and the setup checked. About **11–14 working days**, most of it in the launcher.

## 1. How the gateway runs on Windows (Store build v0.23.5)

| Question | Answer | Evidence |
|---|---|---|
| What process? | `hermes gateway`, Hermes's Python agent backend (`python.exe -m hermes_cli.main …` from the Store package). The same process serves Desktop's chats and hosts the messaging platforms | Seen live 2026-11-25 (v0.23.4) and today (v0.23.5, `python.exe` under `WindowsApps\NousResearchInc.HermesAgent_…`); `LOCAL_MODE_DESIGN.md` §3.5; adapters run inside the gateway (`gateway/run_adapters.py`, the platform loop at `:1395`) |
| Who starts it? | Desktop runs `hermes gateway ensure` at start: attach to the per-host gateway, or start it | `apps/desktop/electron/local-gateway.ts:8-13` (ensure, 60 s deadline), `:15-16` |
| Does it survive Desktop closing? | **Yes.** Desktop keeps only the short CLI client and "Never retain/kill[s] its detached owner" | `local-gateway.ts:21` ("The gateway this starts outlives…"), `:39`; seen live 2026-11-25 |
| Does it survive sign-out or reboot? | No: it's a plain user process. It comes back at sign-in only if "run at login" is installed | `website/docs/user-guide/windows-native.md:253` (log in → gateway available, log out → gone) |
| Start / stop | `hermes gateway start` (background); `hermes gateway stop` writes a planned-stop marker, drains for at most `agent.restart_drain_timeout` (capped at 30 s), then force-kills; `status` merges the task, the Startup entry and the live PID | `windows-native.md:240-242`, `:247` |
| "Run at login" | `hermes gateway install` registers Scheduled Task `Hermes_Gateway` (logon trigger, `InteractiveToken` + `LeastPrivilege`; UAC once to register, never elevated when running), with a Startup-folder fallback | `hermes_cli/gateway_windows.py:1-7`; `windows-native.md:218-230`, `:403` |
| Is "run at login" ever automatic? | No. Only `hermes gateway install`, a `Y` on a real terminal, or `HERMES_GATEWAY_INSTALL_START_ON_LOGIN=1`. A scripted `gateway start` never touches it | `windows-native.md:249` |
| Does Desktop restart it by itself? | Yes, in places: Telegram's **Create with QR** writes the bot token into `.env` "and restarts the gateway" | `website/docs/user-guide/messaging/telegram.md:13` |
| Messaging status | Desktop and the dashboard show per-platform state; "Messaging gateway stopped" is a valid state | `website/docs/user-guide/messaging/index.md:17-29` |

## 2. Conflict with int3's per-launch `gateway stop`

**Today (design §3.7, `launcher/src-tauri/src/local.rs` `stop_gateway`):** every **Launch Hermes**:
1. stops the gateway (`hermes gateway stop`, confirmed by PID);
2. writes the setup and a fresh brain token;
3. lets Desktop start a new gateway.

If a session is busy, Hermes refuses to stop, and int3 refuses the launch and changes nothing.

**Why a restart is unavoidable:**
- **The token.** The int3 MCP entry's `Authorization: Bearer ${INT3_BRAIN_TOKEN}` is expanded when the MCP
  config is loaded (`tools/mcp_tool_discovery.py:91-92`: "`${VAR}` refs are interpolated earlier, at config
  load"; `tools/mcp_tool_config.py:571-575`).
- **`/reload` doesn't reach live chats.** `reload.env` re-reads `.env`, but "built agents keep their
  credential pool until `/new`" (`gateway/session_tui_ops.py:143-148`).
- **`reload.mcp` is per session.** It's addressed to one session the caller controls (`:155-158`,
  `gateway/session_policy_refresh.py:5-7`), so there's no single "refresh everyone" call.
- **The lockdown.** A session with a turn running keeps the policy it started with
  (`session_policy_refresh.py:7-8`), so changes to toolsets, approvals or MCP settings only reach every
  chat through a fresh process.

**What changes with messaging:**
- A user's Slack and Telegram chats live in that same process. A restart drops their connections for a few
  seconds.
- The token lives 24 h, so a gateway left running (Desktop closed, or "run at login") needs a new token
  every day even if the user never clicks Launch.
- Without int3 running, nothing refreshes the token. The brain then refuses and the bot answers "reopen
  int3". That fails safe, but it's useless.

**Proposal: int3 keeps running in the background, and restarts the gateway with the fresh token only when it is idle.**

1. **int3 starts at sign-in, minimized to the tray** (a new launcher option, on when messaging is set up).
   That's also what keeps the setup watcher (§3.7) and posture reports alive while Hermes's window is
   closed. Today they stop when int3 closes.
2. **Rotate about 4 h before the token expires:**
   1. report posture;
   2. mint the new token;
   3. write `.env`;
   4. wait until the gateway is idle (`hermes gateway stop` refuses while a session works, so retry every
      5 min; the old token stays valid meanwhile);
   5. run `hermes gateway stop` (drains, ≤ 30 s), then `hermes gateway start` (non-interactive, so it never
      touches "run at login", `windows-native.md:249`);
   6. confirm the platforms are connected again.
3. **Messages during the gap:**
   - Telegram keeps updates in the Bot API queue for up to 24 h, and the adapter answers the backlog on
     start by default; already-handled updates aren't answered twice (`telegram.md:105-111`).
   - Slack: Hermes doesn't document it; Socket Mode events sent while no connection is open must be tested
     (§6, T4).
4. **Launch Hermes keeps today's behaviour** (stop, write, start), with the same "busy, try again" refusal.
   It now also tells the user their Slack/Telegram connection restarts for a few seconds.
5. **"Run at login" (`Hermes_Gateway` task):**
   - Allowed but not needed: int3's tray start covers it, and a gateway the task starts before int3 is
     restarted by int3's first rotation.
   - Posture reports whether the task is installed (information only).

**Alternatives considered:**
- **A longer brain token for messaging devices (7 days).** Fewer restarts. It's still revocable at once,
  since every call checks the device, tenant and setup. But int3 not running means a week of answers with an
  unwatched setup. Not recommended.
- **Each chat runs `/reload-mcp` itself** (`gateway/slash_commands.py:1095`). It's manual, and it leaves the
  lockdown stale. Rejected.
- **Stop at every launch, no tray** (today). Messaging dies within 24 h of the last launch. Only acceptable
  if partners rarely use messaging.

## 3. Setup in int3

### 3.1 Who holds what

| Item | Where | Through int3's server? |
|---|---|---|
| Slack bot token (`xoxb-`) and app-level token (`xapp-`) | Hermes's `.env` on the PC (`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`), entered in **Hermes's own Messaging page** | **Never.** The launcher reports only that they are present |
| Telegram bot token | Hermes's `.env` (`TELEGRAM_BOT_TOKEN`), via Hermes's Messaging page | **Never** |
| The owner's Slack member ID and Telegram user ID | Hermes's `.env` (`SLACK_ALLOWED_USERS`, `TELEGRAM_ALLOWED_USERS`), **and pinned on int3's server per user** | Yes: they are identifiers, not secrets (§3.3) |
| Which platforms a company allows; DM-only or channels | int3's server (tenant settings, admin CLI) | Yes (policy) |

Rule: int3 never reads a messaging secret's value. Same as model keys today, `local.rs` reports labels only.

### 3.2 Each user brings their own Slack app and Telegram bot

- **Telegram:** one bot per gateway. A second poller on the same token gets 409 conflicts and ends as
  `token_in_use_elsewhere` (`telegram.md:1604`). So each user creates their own bot with @BotFather and sets
  **Allow Groups: off** (`/setjoingroups`).
- **Slack:** each user's gateway holds its own Socket Mode connection. Hermes doesn't document several
  gateways on one app; we expect Slack to spread events across the app's connections, which would put one
  user's DM on another user's PC (to test, T5). Until that's disproved, **one Slack app per user**,
  installed into the company workspace from an int3-provided manifest:
  - Socket Mode on;
  - DM-only scopes: `im:history`, `im:read`, `im:write`, `chat:write`, `users:read`; events `message.im`;
  - **no** `channels:history`, `groups:history`, `app_mentions:read` (Slack then never delivers channel
    messages, `website/docs/user-guide/messaging/slack.md:100,145-154`).

  A Slack workspace admin approves each app. That's a real cost for the partner (decision D3).
- **Hermes's other routes stay off:**
  - Team Gateway and **Link accounts in Nous Portal** are shared Nous bots (`telegram.md:17-24`);
    Hermes Cloud is already refused.
  - Hermes Relay is experimental and routes messages through a connector service (`messaging/relay.md:10`,
    `:87`).
  - Telegram's **Create with QR** is to test (T6): until we know it doesn't involve a Nous service, the guide
    uses BotFather.

### 3.3 The owner allowlist

- The gateway's default is deny. With `<PLATFORM>_ALLOWED_USERS` set, only listed users are served
  (`gateway/authz_mixin.py:855-939`). Unknown DMs are ignored, not answered with a pairing code, once an
  allowlist exists (`:941-951`).
- **Pinning:** the first good report pins the single ID found in each allowlist to that int3 user, on the
  server. Later reports must match it. Changing it needs an admin (`admin.py reset-messaging-owner`, new).
  This stops a user quietly adding a colleague, whose questions would be answered from *this* user's scopes.
- **Caveat:** an allowlist is platform-wide. `TELEGRAM_ALLOWED_USERS` also admits the owner inside any group
  the bot is in (`authz_mixin.py:931-939`), and once an allowlist is set, Hermes's `group_policy` is no
  longer consulted (`:911-919`). So group chats are blocked by the platform settings above (Telegram's Allow
  Groups: off; Slack's DM-only scopes), plus §3.4.

### 3.4 What posture checks (server-side verdict, as today)

New report fields (labels, IDs and booleans only; read back from `.env` and `config.yaml` like the rest):

| Check | Refused when | Source |
|---|---|---|
| Platforms | Any messaging platform credential other than the tenant's allowed set (Slack, Telegram) is present | env names per platform, e.g. `plugins/platforms/slack/gateway_env.py:22`, `telegram/gateway_env.py:12` |
| Owner only | An allowlist is empty, holds more than one ID, holds `*` (`authz_mixin.py:939`), or differs from the pinned ID | `slack/gateway_env.py:28`, `telegram/gateway_env.py:24` |
| No open doors | `SLACK_ALLOW_ALL_USERS`, `TELEGRAM_ALLOW_ALL_USERS`, `*_ALLOW_BOTS`, `GATEWAY_ALLOWED_USERS`, `GATEWAY_ALLOW_ALL_USERS` (`authz_mixin.py:895,909,919`) or `TELEGRAM_GROUP_ALLOWED_CHATS` / `TELEGRAM_GROUP_ALLOWED_USERS` (`:907-908`, `telegram/gateway_env.py:27`) is set | as cited |
| Slack DM-only | `SLACK_ALLOWED_CHANNELS` is not exactly the int3 sentinel, or `SLACK_FREE_RESPONSE_CHANNELS` is set. A non-empty allowlist silences every channel and group DM not on it (`slack/adapter.py:4251-4255`); one-to-one DMs skip that gate (`:4742`). So a sentinel ID that matches no channel means DMs only | `slack/adapter.py:6575-6577`, `:7033-7036` |
| Telegram polling only | `TELEGRAM_WEBHOOK_URL` is set (webhook mode opens a listener, `telegram/adapter.py:2919-2925`, `:2863-2881`) | as cited |
| Telegram no groups | Optional (decision D5): the launcher calls Telegram `getMe` locally with the token and reports only `can_join_groups`; refused if true | Telegram Bot API |
| No home channel elsewhere | `SLACK_HOME_CHANNEL` / `TELEGRAM_HOME_CHANNEL` set to anything but the owner's DM (scheduled deliveries go there; `slack/gateway_env.py:8-16`) | as cited |
| No relay | `GATEWAY_RELAY_URL` or `gateway.relay_url` set | `messaging/relay.md:87` |
| Old launcher | The messaging fields are missing → refused with "Update int3" (fail closed, as for onboarding) | — |

These join today's checks; the lockdown (toolsets, approvals, MCP) is unchanged and applies to messaging chats
too.

## 4. Leak analysis

| Path | What it exposes | Control |
|---|---|---|
| Brain answer in a **DM** | The owner's own question and the passages they may already see. The text is stored on Slack's or Telegram's servers; Slack workspace admins on some plans can export DMs; Telegram bot chats are not end-to-end encrypted | Owner-only allowlist; stated in the partner guide. For a model running on the PC, "nothing goes to an AI provider" stays true, but answers do reach the messaging provider |
| Brain answer in a **channel / group** | Everything the owner can see, posted to everyone in the channel, including people outside the owner's scopes | **DM-only** (recommended): Slack DM-only scopes and the posture sentinel; Telegram Allow Groups off |
| Another user's question answered from this user's scopes | Scope content to the wrong person | Pinned single-owner allowlist |
| Shared bot or app | One user's messages delivered to another PC | One bot/app per user (§3.2) |
| Nous-routed messaging (Team Gateway, Portal link, Relay) | Message content through Nous services | Posture refuses relay; the guide forbids the shared Nous bots; Hermes Cloud is already refused |
| Scheduled deliveries | Cron output to a home channel | `cronjob` toolset is disabled already; home channel must be the owner's DM |
| Approval / "save for the company" cards in chat | A confirmation card in Slack or Telegram | To test (T7); the propose rules are unchanged |

**Options for channels**, if a company wants them later (decision D2):
- **(a) DM-only.** Recommended for the pilot.
- **(b) Admin-allowlisted channels.** The tenant lists Slack channel IDs and posture checks
  `SLACK_ALLOWED_CHANNELS` against the list. The brain *can't* tell a channel question from a DM: one gateway
  and one token serve both, and the MCP call carries no chat. So any of the owner's scopes can land in an
  allowed channel; the admin vouches for the channel's audience.
- **(c) Channels only with company-wide knowledge.** When channels are allowed for a user, the server issues
  that device a brain token limited to the "everyone" scope, for all surfaces (Desktop too). It's
  enforceable server-side, but the user then loses their team scopes in Desktop.

The per-user scope rules (a user only sees their memberships) are unchanged in every option. What they don't
cover is *who else reads the reply*, which is why channels need (b) or (c).

## 5. Effort

| Piece | Days |
|---|---|
| Launcher: tray mode, start at sign-in, background watcher, token rotation with idle wait and drained restart | 4–5 |
| Launcher: Messaging page (setup steps, Slack manifest download, status, pinned IDs shown), report fields | 2 |
| Server: report fields, `evaluate()` checks, owner-ID pinning, tenant messaging settings, admin commands, tests with no-op proofs | 2–3 |
| Docs: partner guide (Slack app, BotFather, DM-only, what is stored where), runbook | 1 |
| Live tests on this PC (§6) | 2–3 |
| **Total** | **11–14** |

## 6. What must be tested on this PC (synthetic data only)

Setup: a free Slack workspace made for testing, with two test users; one Telegram test bot per test user
(BotFather); the zacklocal tenant; synthetic brain claims only.

| # | Test | Pass |
|---|---|---|
| T1 | A DM to the Slack bot and to the Telegram bot asks a brain question | Cited answer; audit shows the calls |
| T2 | A message from a non-owner account | Ignored, no reply, no pairing code |
| T3 | The owner posts in a channel/group the bot is in (Slack: invite the bot; Telegram: Allow Groups off, so it can't be added) | No reply in the channel |
| T4 | Token rotation while idle: messages sent to both bots during the restart | Telegram backlog answered; **Slack: record whether events sent during the gap arrive** (decides whether rotation needs a quiet-hours window) |
| T5 | Two gateways (two Hermes homes) on one Slack app | Record where events go. If they're split, one app per user is required |
| T6 | Telegram **Create with QR** in Hermes Desktop | Record every host contacted (per-process sampler). Allowed only if no Nous service is involved |
| T7 | "Remember for operations…" from Slack and Telegram | The confirmation card works in chat, or the limitation is documented |
| T8 | Weakenings: allow-all, a second ID, `*`, a channel in `SLACK_ALLOWED_CHANNELS`, `TELEGRAM_WEBHOOK_URL`, relay URL | Each refused within ~15 s, the bot answers "the company brain is off", and fixing it recovers |
| T9 | int3 closed for 25 h with the gateway running | The brain refuses with the expiry message; nothing else answers |
| T10 | Busy session at rotation time | Rotation waits and retries; no message lost |

## 7. Decisions needed

- **D1: Background int3.** May int3 start at sign-in in the tray to rotate the token and watch the setup?
  (Recommended. Without it, messaging stops within a day of the last launch.)
- **D2: Channels.** DM-only for the pilot (recommended), or (b) admin-allowlisted channels, or (c) channels
  with a company-wide-only token?
- **D3: Slack app per user.** Accept that each partner user needs a Slack workspace admin to approve their own
  int3-manifest app (until T5 proves sharing is safe)?
- **D4: Owner pinning.** Pin each user's Slack/Telegram ID on first use, admin reset to change (recommended),
  or let users change it freely?
- **D5: Telegram group check.** May the launcher use the Telegram token *locally* (never sent to int3) to call
  `getMe` and enforce "Allow Groups: off"? Otherwise group-blocking relies on the user following the guide.
- **D6: Token life for messaging devices.** Keep 24 h with background rotation (recommended), or allow longer?
- **D7: Scope.** Slack and Telegram only for M4 (others refused by posture)?
