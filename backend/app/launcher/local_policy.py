"""Local mode: the Hermes setup we require on a user's PC, and the server-side judgement of the
launcher's report of it (docs/LOCAL_MODE_DESIGN.md §3.1; Hermes v0.23.1 citations there).

The launcher applies POLICY with Hermes's own `hermes config set`, reads config.yaml back, and
reports what it found. The verdict is made HERE, so a launcher cannot simply claim "ok". This is
detection, not prevention: the PC is the user's, and a determined user can fake a report. Its job
is to stop accidental or casual weakening, and to make the brain refuse when the setup drifts.
"""

from typing import Any

WORKSPACE_DIRNAME = "int3-workspace"
MCP_SERVER_NAME = "int3_brain"

# How the model credential got onto the PC (reported by label only, never the secret):
#   api_key        a key the user pasted (Hermes .env or its credential pool)
#   local_endpoint a model served on this PC (loopback base_url)
#   hermes_oauth   a sign-in done in Hermes's own Providers screen (auth.json)
#   personal_login a Claude Code / Codex CLI login Hermes adopted from the PC
#                  (agent/credential_sources.py:25-50 @v0.23.1, auth.adopt_external_logins)
#   custom_endpoint a non-local OpenAI-compatible endpoint
CREDENTIAL_SOURCES = ("api_key", "local_endpoint", "hermes_oauth", "personal_login", "custom_endpoint")
DEFAULT_ALLOWED_SOURCES = ("api_key", "local_endpoint", "hermes_oauth")

# Folder names of cloud sync clients. A write root under any of them is refused even if the launcher
# says the workspace is not synced (defence in depth: the launcher's own check could be wrong).
SYNC_SEGMENTS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud drive", "iclouddrive", "box")

# Hermes's own shared-metrics consent answer (hermes_cli/observability/shared_metrics_consent.py:53-90
# @v0.23.1): enabled/send PLUS the current offer_version is "decided", so no "Share with Nous" prompt.
SHARED_METRICS_OFFER_VERSION = 2

# Toolsets that must stay off (hermes v0.23.1 toolsets.py names). `memory` is deliberately absent:
# gating that toolset off also hides an external memory provider's tools (memory_manager_tools.py).
REQUIRED_DISABLED_TOOLSETS = (
    "terminal", "code_execution", "browser", "web", "search", "x_search", "computer_use",
    "image_gen", "video_gen", "tts", "connections", "delegation", "cronjob", "desktop_ui", "kanban",
)

# The only Hermes plugin local mode installs: the int3 memory provider (launcher/hermes-plugin/int3).
MEMORY_PLUGIN = "int3"

# Nous catalog plugins Hermes v1.0 installs into every new home and ENABLES (hermes_cli/default_plugins.py:1-8,
# 10-19 @v1.0.3; plugin-catalog/<name>.yaml `default:`): a Gemini model provider, the phone connector (push
# relay, a `push` gateway platform and mobile_* tools reaching a paired phone's calendar, contacts, location,
# health) and two messaging gateways (QQ, WeChat). The launcher stops the install (security.allow_lazy_installs
# below) and switches these off by name at every launch (`plugins.disabled`, "won't load even if also in
# enabled": website plugins.md, Enabled vs. disabled). Tolerated ONLY when reported disabled; any other plugin,
# or one of these switched on, is refused by name. Re-check this list on every Hermes version bump.
NOUS_DEFAULT_PLUGINS = ("google", "hermes-mobile-app-connector", "qqbot", "weixin")

MCP_TOOLS = ("search_brain", "validate_citations", "propose_claim", "list_proposals",
             "approve_proposal", "reject_proposal")

# M3, a model on this PC (docs/LOCAL_MODE_DESIGN.md §3.4, L4). Hermes's side tasks each pick their own
# model; "auto" inherits the main one, but when that fails the auto chain tries OpenRouter, Nous Portal,
# Anthropic and any API-key provider it has credentials for (agent/auxiliary_client.py:1-8 @Store
# 2026.7946.591.0). So with a local model the launcher pins EVERY task to that same endpoint
# (hermes_cli/config_defaults.py `auxiliary`: a task with a provider, model or base_url is pinned,
# agent/auxiliary_task_config.py:123-139), and posture refuses any cloud credential Hermes could fall
# back to. Re-check this list on every Hermes version bump.
AUX_TASKS = (
    "vision", "compression", "approval", "review", "mcp", "title_generation", "memory_query_rewrite",
    "tts_audio_tags", "voice_chat", "triage_specifier", "kanban_decomposer", "profile_describer",
    "goal_judge", "group_router", "curator", "monitor", "background_review", "moa_reference",
    "moa_aggregator",
)
LOCAL_MODEL_CONFIG = {
    # Never borrow the PC's Claude Code / Codex CLI login, whatever the tenant allows: with a model on
    # this PC nothing may reach a cloud model.
    "auth.adopt_external_logins": False,
    # Background fetches Hermes documents a switch for (hermes_cli/config_defaults.py @Store
    # 2026.7946.591.0): the curated OpenRouter / Nous Portal model-list manifest (:1984-1986), the plugin
    # update check (:1671, 0 = off) and passive version checks (:2293-2295). Hermes has NO switch for its
    # live plugin catalog (plugin_catalog.py:40,444; 6 h cache) or models.dev (:2012, URL only): those
    # still go out (design §3.7).
    "model_catalog.enabled": False,
    "plugins.auto_update_check_hours": 0,
    "updates.check": False,
}
# What the launcher reports for those three (report["network_fetches"]) when they are set as above.
LOCAL_MODEL_FETCHES = {"model_catalog": False, "plugin_update_check_hours": 0, "update_check": False}

# Hermes Desktop's first-run onboarding (docs/LOCAL_MODE_DESIGN.md §3.7, cited @v0.23.5):
# - onboarding.run: on a fresh install Desktop opens an onboarding chat and reserves a Nous free-tier trial,
#   a cloud model (hermes_cli/onboarding_run.py:41-51). The settings int3 writes don't make a home
#   "used" (hermes_cli/install_state.py:34-41), so without this a new partner PC gets it. `false` = never
#   show it ("managed installs can pin it"). Hermes reads it from the ROOT profile's config.yaml, which
#   is the home the launcher reports.
# - onboarding.profile_build: "off" stops the first-message offer to build a user profile into memory
#   (agent/onboarding.py profile_build_mode: only the string "off", any case, counts as off).
ONBOARDING_CONFIG = {"onboarding.run": False, "onboarding.profile_build": "off"}
# What the launcher reports (report["onboarding"]) when they are set as above.
ONBOARDING_REPORT = {"run": False, "profile_build": "off"}
ONBOARDING_OLD_LAUNCHER = ("this version of int3 can't check Hermes's first-run setup. Update int3, then "
                           "click Launch Hermes again")

SOUL_BEGIN = "<!-- int3:begin (managed by the int3 launcher; edits inside are replaced) -->"
SOUL_END = "<!-- int3:end -->"
SOUL_BLOCK = """## Company knowledge (int3)
For questions about the company, its policies, people, prices, processes or history, use the
int3 brain: call `search_brain`, answer ONLY from the passages it returns, and cite every fact
as [claim:ID] using the ids shown. Before you send the answer, call `validate_citations` with the
retrieval_id and the ids you cited, and drop anything it reports as invalid. If the brain returns
no passages, say the company knowledge has no reliable source for it; do not guess.
If a passage ends with "[value edited by NAME from the source's wording]", say so next to that fact
(for example "6:30pm, edited by Ada L. from the source's wording").
If a brain tool says your int3 access expired or was refused, tell the user to reopen int3.

## Saving: company knowledge or personal memory
- FIRST: if the user asks you to remember or save something WITHOUT saying who it is for (no
  "for <a team>", "for the company", "for me", and not about themselves), ALWAYS ask before saving:
  "Should I save this for the company (which scope?) or just for you?". Do this even when it
  sounds like a fact about the business. Save nothing until they answer.
- "Remember for <a team> / for the company …": call `propose_claim` with that scope's id, so the
  owner of that scope can approve it. NEVER save company facts with `int3_remember`.
- "Remember that I …", "for me", the user's own preferences, or their personal notes: call
  `int3_remember`.
- Use only the scope ids listed under "Your int3 scopes" below; never invent one. The card the
  user confirms shows the scope; if they want a different one, propose again with that one.
- Never state the status of a proposal you could not see (for example after a refusal): say you
  can't check it."""


def policy(mcp_url: str, allowed_sources: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_SOURCES,
           memory_url: str = "") -> dict[str, Any]:
    """What the launcher must apply. Values are written with `hermes config set` (config.yaml) or
    into .env (UPPER_SNAKE). The brain token itself is NOT here: it is minted only after a good
    report."""
    return {
        "config": {
            "agent.disabled_toolsets": list(REQUIRED_DISABLED_TOOLSETS),
            "memory.memory_enabled": False,
            "memory.user_profile_enabled": False,
            "memory.nudge_interval": 0,
            "memory.provider": MEMORY_PLUGIN,
            "approvals.mode": "manual",
            "approvals.cron_mode": "deny",
            "approvals.unattended_mode": "deny",
            # Tool lookup off: with ~15 toolsets disabled only a few tools are left, so listing them
            # directly is cheaper than the tool_search bridge and the model can call search_brain
            # first time. Measured on turn (a), 2 runs each at 10e1083+session fix: input 61.6k/61.3k
            # -> 45.5k/45.4k tokens, 5 -> 3 API calls, 4 -> 2 tool calls, 1 -> 0 failed calls.
            "tools.tool_search.enabled": "off",
            "telemetry.shared_metrics.enabled": False,
            "telemetry.shared_metrics.send": False,
            "telemetry.shared_metrics.offer_version": SHARED_METRICS_OFFER_VERSION,
            # Never borrow the PC's Claude Code / Codex CLI login unless the tenant allows it.
            "auth.adopt_external_logins": "personal_login" in allowed_sources,
            # No silent second model (design §3.1): when the chosen model fails, Hermes says so.
            "fallback_providers": [],
            "skills.inline_shell": False,
            # Hermes v1.0 installs catalog plugins on its own (CLI starts, Desktop's preflight, the gateway);
            # nothing is fetched where this is off (hermes_cli/default_plugins.py:21-22, 323-327 @v1.0.3).
            "security.allow_lazy_installs": False,
            # Desktop's first-run onboarding chat and the first-message profile offer (design §3.7):
            # documented switches, website/docs/user-guide/configuration.md:3416-3424 @v0.23.5.
            **ONBOARDING_CONFIG,
            f"mcp_servers.{MCP_SERVER_NAME}": {
                "url": mcp_url,
                "headers": {"Authorization": "Bearer ${INT3_BRAIN_TOKEN}"},
                # resources/prompts off: Hermes would otherwise add list_resources/read_resource/
                # list_prompts/get_prompt for this server (v0.23.1 tools/mcp_tool_registration.py:
                # 190-191, tools/mcp_tool_schema.py:332-335); the endpoint serves neither.
                "tools": {"include": list(MCP_TOOLS), "resources": False, "prompts": False},
                # Covers the user's time on a confirmation card: the endpoint's approval window plus
                # two brain calls (local_server.py: 90 + 2 * 15 = 120) plus 15 s margin for network and
                # scheduling, so the endpoint's clear "no answer, ask again" arrives before Hermes's
                # generic timeout.
                "timeout": 135,
            },
        },
        "workspace_dirname": WORKSPACE_DIRNAME,
        "soul": {"begin": SOUL_BEGIN, "end": SOUL_END, "block": SOUL_BLOCK},
        "mcp_server_name": MCP_SERVER_NAME,
        "memory_plugin": MEMORY_PLUGIN,
        # Switched off by name at every launch (`plugins.disabled`, and out of `plugins.enabled`).
        "plugins_off": list(NOUS_DEFAULT_PLUGINS),
        "memory_url": memory_url,
        # Applied only when Hermes's model is served on this PC (a loopback base_url): every side task
        # pinned to it, plus these settings.
        "local_model": {"aux_tasks": list(AUX_TASKS), "config": dict(LOCAL_MODEL_CONFIG)},
    }


CLOUD_REASON = ("Hermes is connected to Hermes Cloud. Moving an agent there copies your int3 access and chats "
                "off this PC, so the int3 brain is off while it is connected. Remove the Hermes Cloud "
                "connection in Hermes, then reopen int3")
# What the posture route says instead of CLOUD_REASON when it signs the device out (only a new sign-in helps).
CLOUD_SIGNED_OUT = ("Hermes is connected to Hermes Cloud, which can copy your int3 access and chats off this PC, "
                    "so int3 signed this device out. Remove the Hermes Cloud connection in Hermes, then ask "
                    "your int3 admin for a new invite to sign in again")


def hermes_cloud_detected(report: dict[str, Any]) -> bool:
    """The launcher positively saw a Hermes Cloud agent in Hermes's connections.json (launcher
    local.rs hermes_cloud_in: an entry with `kind: "cloud"` or a *.agents.nousresearch.com host).
    False for false, a missing field (older launcher) and null (unreadable): those only refuse."""
    return report.get("hermes_cloud") is True


def _in_sync_folder(path: str) -> bool:
    segments = [s.strip().lower() for s in path.replace("/", "\\").split("\\") if s.strip()]
    return any(seg == name or seg.startswith((name + " ", name + "-"))
               for seg in segments for name in SYNC_SEGMENTS)


LOCAL_MODEL_OLD_LAUNCHER = ("this version of int3 can't check a model running on this PC. Update int3, "
                            "or choose another model in int3 › Choose AI model")


def _local_model_reasons(report: dict[str, Any]) -> list[str]:
    """With a model on this PC nothing may reach a cloud model (M3): every side task on the same local
    endpoint, no fallback model, no personal login to borrow, and no cloud credential Hermes could fall
    back to. Fail closed: a launcher that does not report these fields is refused."""
    if "model_local" not in report or not isinstance(report.get("cloud_credentials"), list) \
            or not isinstance(report.get("aux_routes"), dict) or "fallback_providers_count" not in report \
            or not isinstance(report.get("network_fetches"), dict):
        return [LOCAL_MODEL_OLD_LAUNCHER]
    reasons = []
    fetches = report["network_fetches"]
    on = sorted(k for k, v in LOCAL_MODEL_FETCHES.items() if fetches.get(k) != v)
    if on:
        reasons.append("Hermes's background downloads of model lists or updates are switched back on ("
                       + ", ".join(on) + "). Reopen int3 to switch them off")
    routes = report["aux_routes"]
    off = sorted(t for t in AUX_TASKS if routes.get(t) != "local")
    if off:
        reasons.append("Hermes's side tasks may use a model other than the one on this PC: " + ", ".join(off)
                       + ". Reopen int3 to set them back")
    if report.get("adopt_external_logins") is not False:
        reasons.append("Hermes may borrow a Claude Code or ChatGPT login on this PC")
    creds = sorted(str(c) for c in report["cloud_credentials"])
    if creds:
        reasons.append("you chose a model on this PC, but Hermes also holds cloud AI credentials it could fall "
                       "back to (" + ", ".join(creds) + "). Remove them in Hermes's Providers settings, then "
                       "reopen int3")
    return reasons


def _onboarding_reasons(report: dict[str, Any]) -> list[str]:
    """Hermes's first-run onboarding chat (with its Nous trial) and the profile offer must both be off.
    Fail closed: a launcher that does not report them is refused (approved 2026-12-04)."""
    ob = report.get("onboarding")
    if not isinstance(ob, dict):
        return [ONBOARDING_OLD_LAUNCHER]
    reasons = []
    if ob.get("run") is not ONBOARDING_REPORT["run"]:
        reasons.append("Hermes's first-run onboarding chat is switched back on (onboarding.run). It can start a "
                       "Nous trial model. Reopen int3 to switch it off")
    if ob.get("profile_build") != ONBOARDING_REPORT["profile_build"]:
        reasons.append("Hermes's offer to build a profile of you is switched back on (onboarding.profile_build). "
                       "Reopen int3 to switch it off")
    return reasons


def evaluate(report: dict[str, Any], mcp_url: str,
             allowed_sources: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_SOURCES,
             memory_url: str = "") -> tuple[bool, list[str]]:
    """(ok, reasons) for the launcher's report of the local Hermes setup. Fail closed: a missing or
    malformed field is a reason."""
    reasons: list[str] = []
    allowed = set(allowed_sources)

    disabled = report.get("disabled_toolsets")
    if not isinstance(disabled, list):
        reasons.append("disabled toolsets not reported")
    else:
        missing = sorted(set(REQUIRED_DISABLED_TOOLSETS) - {str(x) for x in disabled})
        if missing:
            reasons.append("tools switched back on: " + ", ".join(missing))

    if report.get("approvals_mode") != "manual":
        reasons.append(f"approvals mode is {report.get('approvals_mode')!r}, not 'manual'")
    if report.get("cron_mode") != "deny":
        reasons.append("scheduled jobs may run dangerous commands")
    if report.get("memory_enabled") is not False or report.get("user_profile_enabled") is not False:
        reasons.append("Hermes's own memory is on")

    servers = report.get("mcp_servers")
    if not isinstance(servers, list):
        reasons.append("MCP servers not reported")
    else:
        extra = sorted(str(s) for s in servers if s != MCP_SERVER_NAME)
        if extra:
            reasons.append("other MCP servers added: " + ", ".join(extra))
        if MCP_SERVER_NAME not in servers:
            reasons.append("the int3 brain entry is missing")
    if report.get("mcp_url") != mcp_url:
        reasons.append("the int3 brain entry points somewhere else")

    plugins = report.get("plugins")
    if not isinstance(plugins, list):
        reasons.append("plugins not reported")
    else:
        # plugin_states: name -> enabled | disabled | not_enabled, as Hermes reads plugins.enabled/disabled.
        # An older launcher sends none: then every plugin but int3's is refused, as before.
        states = report.get("plugin_states")
        states = states if isinstance(states, dict) else {}
        extra = sorted(str(x) for x in plugins if x != MEMORY_PLUGIN)
        unknown = [x for x in extra if x not in NOUS_DEFAULT_PLUGINS]
        switched_on = [x for x in extra if x in NOUS_DEFAULT_PLUGINS and states.get(x) != "disabled"]
        if unknown:
            reasons.append("extra Hermes plugins installed: " + ", ".join(unknown))
        if switched_on:
            reasons.append("Hermes plugins switched on: " + ", ".join(switched_on)
                           + ". int3 switches them off at each launch: click Launch Hermes again")
    # Tolerated only when absent (a launcher older than this check does not report it).
    if "allow_lazy_installs" in report and report.get("allow_lazy_installs") is not False:
        reasons.append("Hermes may install plugins by itself (security.allow_lazy_installs)")
    # The int3 memory provider must be the active one (an older launcher reports no field: tolerated
    # only when absent, so an M1 report still passes until the launcher is updated).
    if "memory_provider" in report and report.get("memory_provider") != MEMORY_PLUGIN:
        reasons.append("the int3 memory is switched off or replaced in Hermes")
    if "memory_plugin_intact" in report and report.get("memory_plugin_intact") is not True:
        reasons.append("the int3 memory plugin is missing or was changed")
    if memory_url and "memory_url" in report and report.get("memory_url") != memory_url:
        reasons.append("the int3 memory points somewhere else")

    root = report.get("write_safe_root")
    if not isinstance(root, str) or not root.rstrip("\\/").lower().endswith(WORKSPACE_DIRNAME):
        reasons.append("file writes are not confined to the int3 workspace")
    if report.get("workspace_synced") is not False or (isinstance(root, str) and _in_sync_folder(root)):
        reasons.append("the int3 workspace is inside a synced folder (OneDrive or similar)")

    if report.get("telemetry_enabled") is not False:
        reasons.append("sharing usage data with Nous is on")
    if report.get("inline_shell") is not False:
        reasons.append("skills may run commands (skills.inline_shell)")
    if report.get("mcp_resources") is not False or report.get("mcp_prompts") is not False:
        reasons.append("the int3 brain entry has MCP resources or prompts switched back on")
    if report.get("tool_search") != "off":
        reasons.append("Hermes's tool lookup is switched back on (tools.tool_search)")

    # Hermes v0.23.3 Settings > Backup & Transfer moves this agent into a Hermes Cloud agent: it uploads
    # `hermes backup` of the whole Hermes home, .env (the brain token) and state.db (chats) included
    # (hermes_cli/backup.py:172-174, apps/desktop/src/lib/agent-transfer.ts:365-391). Every transfer
    # first saves that agent in Hermes's connections.json (backup-settings.tsx:186 before :188), which
    # the launcher reports. Tolerated only when absent, so an older launcher's report still passes.
    if "hermes_cloud" in report and report.get("hermes_cloud") is not False:
        reasons.append(CLOUD_REASON)

    reasons += _onboarding_reasons(report)

    # Tolerated only when absent (a launcher older than M3 does not report it).
    if "fallback_providers_count" in report and report.get("fallback_providers_count") != 0:
        reasons.append("Hermes has a fallback AI model set (fallback_providers)")

    local_model = report.get("model_local") is True or (
        "model_local" not in report and "local_endpoint" in (report.get("credential_sources") or []))
    if local_model:
        reasons += _local_model_reasons(report)
    elif report.get("adopt_external_logins") is not False and "personal_login" not in allowed:
        reasons.append("Hermes may reuse a personal Claude Code or ChatGPT login on this PC")
    sources = report.get("credential_sources")
    if not isinstance(sources, list):
        reasons.append("AI model credentials not reported")
    else:
        bad = sorted({str(s) for s in sources} - allowed)
        if bad:
            label = {"personal_login": "a personal Claude Code or ChatGPT login",
                     "custom_endpoint": "a model server elsewhere on the network",
                     "api_key": "an API key", "hermes_oauth": "a sign-in in Hermes",
                     "local_endpoint": "a model on this PC"}
            reasons.append("this company doesn't allow the AI model to use "
                           + ", ".join(label.get(b, f"unknown credential '{b}'") for b in bad)
                           + ". Choose another model in int3 › Choose AI model")

    return (not reasons, reasons)
