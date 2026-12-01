# Local mode on int3-pilot: deployment plan (NOT applied)

Status: design for owner approval, 2026-11-14. Nothing here has been run on the VM. Read-only
facts were gathered on 2026-11-14 with `ops.sh ssh` (commands quoted below).

## In plain language

We add local mode to the existing pilot server rather than renting a second one. Local-mode
companies get two new web addresses: one for the int3 app, one for the brain connection. Hosted
companies (marcuspilot, zack) keep the addresses they have today. Nothing about how they sign in or
chat changes.

The one shared piece is the brain service. It has to be updated to the local-mode code, which needs a
short restart (about a minute). We do that in a quiet window, take a backup and a disk snapshot first,
and check a hosted chat straight afterwards. If anything is wrong, we put the old version back in
about five minutes. The database changes only add things, so the old version keeps working with them.

## 1. Today (measured, read-only)

`ops.sh ssh --command "git -C /opt/int3 rev-parse --short HEAD; nproc; free -m; docker stats --no-stream"`:

| Fact | Value |
|---|---|
| Deployed commit | `2bc47f8` (local mode is `3de67d1`, M2 is `cafbf46` and later) |
| Machine | e2-highmem-2: 2 vCPU, 16,002 MiB |
| Memory used / available | 3,812 MiB used, 12,189 MiB available |
| Load average | 0.04 / 0.14 / 0.16 |
| Disk | 20 of 49 GB used |
| Hosted users | 6 (zack: priya, marcus, ada; marcuspilot: the same three names) |
| Per hosted user | Hermes 212–378 MiB + forwarder ~20 MiB + MCP sidecar ~41–45 MiB |
| Shared | brain 510 MiB, db 93, gateway 55, caddy 53, key-intake 42, launcher-edge 19, edge 11 |

**Risk found while reading:** `deploy/gcp/config.env` has `INT3_REF=spike/remote-thin-client`.
`vm/update.sh` checks out the **latest** commit of that branch. Anyone running update.sh today would
deploy local mode (M1 + M2) to the pilot by accident. Step 0 below fixes that.

## 2. What gets added

| Piece | How | New public host | Port (loopback) |
|---|---|---|---|
| Local launcher edge: a second instance of the launcher-edge proxy with its own allowlist (sign-in, me, compat, devices, `/launcher/local/*`, memory). It has no `/launcher/launch` and no BYOK. | compose service `launcher-edge-local` | `route_id local 8101 launcher-edge-local` | 8101 |
| Brain MCP endpoint (multi-user, no own credential) | existing `brain-mcp-local` service, added to the hosted overlay | `route_id mcp 8200 brain-mcp-local` | 8200 |
| Memory API | already part of the brain; reached through the local edge | (the `local` host) | — |
| Memory retention | `int3-purge-memories.timer` (in this commit) | — | — |

Both hosts are new random 16-hex IDs from `route_id`, exactly as the launcher and key-intake hosts were
made, and get their own TLS certificates through the existing Caddy (TLS-ALPN, 443 only). Brain
environment: `LOCAL_MCP_URL=https://<mcp>.app.int3labs.app/mcp` and
`LOCAL_MEMORY_URL=https://<local>.app.int3labs.app`, both required (`:?`) in the hosted overlay.

**Separation from hosted:**
- The existing hosted launcher edge's allowlist **drops** `/launcher/local/*` and the memory routes, so
  hosted users' address never serves local mode.
- The local edge does not serve `/launcher/launch` or BYOK.
- Every local route also returns 404 to a hosted tenant (`_require_local`).
- A brain token works only for a `launch_mode='local'`, non-cancelled tenant (`tokens.resolve_brain`).

**The brain MCP endpoint keeps sessions, so it is exactly one process.**
- Why: a confirmation card's answer arrives as a separate HTTP request and must reach the session that
  asked. The endpoint is therefore stateful Streamable HTTP, and sessions live in that one process's
  memory (`deploy/hermes/brain-mcp/local_server.py`).
- Pinned: no uvicorn workers, and `deploy: replicas: 1` in compose. Do not raise either.
- Scaling out later needs one of two things: the front proxy routes every request with a given
  `Mcp-Session-Id` to the same instance (sticky sessions), or sessions move to a shared store. Until
  then, more instances break confirmation cards.
- Caddy must pass `Mcp-Session-Id` through and must not buffer `text/event-stream`. Its default
  `reverse_proxy` does both.
- Limits:
  - an idle session closes after 30 minutes;
  - one user holds at most 5 open sessions, and the least recently used one is closed to make room;
  - the whole endpoint holds at most 1000;
  - a session opens only after the brain accepts the token (`POST /v1/session`, audited as
    `mcp_session`).
- A session id presented with any token other than the one that opened it answers 404, as if unknown.
- Restart: on SIGTERM, a pending confirmation answers at once with "int3 restarted … Please ask again".
  Hermes reopens its session on the next call. A hard kill (no SIGTERM) cannot answer; Hermes sees the
  stream drop.

## 3. Headroom

- **Memory.** Local-mode users have no per-user container on the VM: their Hermes runs on their PC.
  - New fixed cost: local edge ~20 MiB + brain MCP endpoint ~50–100 MiB (estimate, sized like the MCP
    sidecars; not measured on the VM).
  - Brain growth: small. The memory reranker is the model the brain already loads.
  - After the change: about 12 GB still available.
- **CPU** is the limit for local mode, because every local-mode question and memory recall runs in the
  shared brain.
  - Measured on the dev PC: one memory recall (embed + rerank 10) costs 73 ms. Assume about 150–250 ms on
    the VM's 2 vCPU (not measured).
  - The per-user limits cap a busy user at 30 brain + 60 memory calls a minute.
  - A pilot of 2–3 companies with up to about 30 active users fits.
  - Upgrade trigger: brain p95 latency over 2 s, or sustained load average over 1.5. Next size up is
    e2-highmem-4 (a stop/start, about 3 min).
- **Disk:** brain image rebuild ~1 GB; memories are KB per user.

## 4. Steps (owner runs, or approves me running each)

Status as of 2026-11-25. "Built" names the commit that added it on `spike/remote-thin-client`. Phase B
(steps 3–7) ran on int3-pilot on 2026-11-25 with the VM at `f0329925eb435a03379ba815e09569b154f5ee18`; no
rollback was needed. Step 8 is the Store-Hermes test.

0. **Pin the VM.** **Built** in `63fb8a3`; first-boot pin added in `1e12b94`:
   - `vm/update.sh` takes an explicit commit (`update.sh <sha>`) and refuses to run without one;
   - `config.env` keeps the branch only as the fetch source.
1. **Build before touching the VM.** `63fb8a3` was titled "steps 0 and 1" but built only the first item;
   the rest is the B0 commit after `7d7b46f`:
   - admin commands `set-launch-mode --tenant T --mode local|hosted` and
     `set-credential-sources --tenant T a,b,c`: **built** in `63fb8a3`;
   - the split allowlists (`launcher-edge.allowlist` hosted-only, `launcher-edge-local.allowlist`):
     **built** in B0 (`gated/test_route_proxy.py` proves each edge refuses the other's routes);
   - `launcher-edge-local` + `brain-mcp-local` in `compose.hosted.yml`, the brain's `LOCAL_MCP_URL` /
     `LOCAL_MEMORY_URL` required: **built** in B0;
   - `route_id local|mcp` in `stack-up.sh`: **built** in B0 (`vm/test_routes.sh`: existing ids unchanged).

   Full server suite plus a local-stack E2E on the hosted overlay: **done** for B0. Its SHA is the VM target.
2. **Quiet window** (Singapore evening). Announce to marcuspilot only if they are active: hosted
   sessions drop for about one to two minutes. **Checked 2026-11-24:** marcuspilot last seen 2026-11-08,
   no activity in the 7 days before.
3. **Safety copies.** **Done 2026-11-24, and again right before Phase B on 2026-11-25:**
   - `sudo systemctl start int3-backup` → `gs://int3-513810-int3-backups/2026-11-24T1551Z/`, then
     `…/2026-11-25T0428Z/`;
   - a disk snapshot → `int3-pilot-pre-local-2026-11-24`, then `int3-pilot-pre-local-2026-11-25-b`.
4. **Update to the pinned SHA:** done 2026-11-25 to `f0329925eb435a03379ba815e09569b154f5ee18` (this step
   also migrated, see step 5). The first time, follow RUNBOOK "One time: pin the existing VM"
   (the VM's own update.sh at `2bc47f8` is the old, unpinned one); it ends with `update.sh <sha>` (full
   40 characters), which restarts the shared stack (`stack-up.sh` now also creates the `local` and `mcp`
   routes and starts the local edge and the MCP endpoint). Per-user Hermes containers keep running.
5. **Migrate: a confirmation only.** The migration itself happens during step 4: the stack start runs the
   one-shot `init` service (the brain depends on it), which applies the control schema and runs
   `app.tenants.admin migrate` on every start. Seen on 2026-11-25: `init` brought control v2 → v4 and every
   tenant v3 → v5 while step 4 ran. Step 5 runs `migrate` again and must report "already at v5" for every
   tenant, then read the versions back (control 4, tenants 5). Additive: `user_memories` and `memory_audit`
   are new tables, `tenants.cancelled_at` and `allowed_credential_sources` are new columns with defaults.
   Between the brain's restart and `init` finishing, hosted routes that read the new columns can error for
   a few seconds; the brain does not check the schema version at start.

   **Launcher edges and their allowlists:** each edge reads its allowlist once, when it starts, from a
   bind-mounted file, and compose does not notice a changed file. `lib.sh compose()` therefore labels each
   edge with its allowlist's sha256, so `update.sh` (via `stack-up.sh`) recreates an edge exactly when its
   allowlist changed (`vm/test_edge_reload.sh`). Before that change (commit after `f032992`) an allowlist
   edit needed `compose up -d --force-recreate launcher-edge`; in Phase B the hosted edge was not recreated,
   which was harmless only because its list at `2bc47f8` already lacked the local routes.
6. **TLS for the two new hosts:** done 2026-11-25. The routes already exist after step 4; re-render Caddy and
   request certificates with the existing `enable-tls.sh` flow (production issuer). No DNS change: the
   `*.app` wildcard already points at the VM. Seen once: Let's Encrypt validated a host but answered
   "404 Certificate not found" on download, and Caddy gave up after one retry. Re-running `enable-tls.sh`
   (it restarts Caddy) fixed it. Check every new host from outside with certificate verification on.
7. **Hosted checks**, from outside (`smoke-external.py chat`): done 2026-11-25 on one zack user (sourced
   answer, real model); marcuspilot left untouched (idle, same container ids, same counts).
   - a sourced answer;
   - the launcher host unchanged;
   - `/launcher/local/policy` is **403 on the hosted host**: the hosted edge refuses it before it reaches
     the brain (it is not on `launcher-edge.allowlist`). On the local host a hosted tenant gets 404.
8. **Local checks**, on the synthetic local-mode tenant `zacklocal` (section 6, provisioned 2026-11-25),
   with a real launcher + the Microsoft Store Hermes:
   - question → `search_brain` → `[claim:N]` → `validate_citations`;
   - a propose card;
   - `int3_remember` → Memory tab;
   - the next-turn recall.

## 5. Rollback (about 5 minutes)

- **Trigger:** any hosted check in step 7 fails, or brain errors appear in `docker logs int3-brain-1`.
- **Code:** run `update.sh 2bc47f8`. It rebuilds the brain at the old code and restarts the shared stack.
  That puts the old, unpinned update.sh back on disk: a later move forward repeats the RUNBOOK one-time pin.
  The old code ignores the added tables and columns: migrations only add, and old code does not check
  the schema version (`backend/app/migrations.py`).
- **Hosts:** remove the two new routes and re-render Caddy. Local-mode launchers then fail closed:
  no brain token, so no brain.
- **Data:** none to undo. The new tables can be dropped later.
- **Worst case** (a database problem): restore the step 3 dump per RUNBOOK "Backups › Real
  restore", or recreate the VM disk from the snapshot. Either loses at most the minutes since step 3.

## 6. Provisioning a partner tenant in local mode

1. Provision as today, without per-user backends:
   - `app.tenants.admin provision --id <t> --name … --seed …` (synthetic data), or an empty tenant
     plus users;
   - no `provision-user.sh`: local-mode users have no VM container.
2. `app.launcher.admin set-launch-mode --tenant <t> --mode local` (new, step 1).
3. Optionally `set-credential-sources --tenant <t> api_key,local_endpoint,hermes_oauth`, which is the
   default. Add `personal_login` only if the company allows personal Claude Code / ChatGPT logins.
4. Invites:
   - `app.launcher.admin invite --tenant <t> --user <u> --server-url https://<local>.app.int3labs.app`,
     minted in an interactive SSH shell and sent out of band (as for marcuspilot);
   - the launcher takes its server from the link, so local-mode users never see the hosted host.
5. Give the partner `docs/PARTNER_GUIDE_LOCAL.md`.
6. Offboarding:
   - one user: `revoke-user`;
   - the whole company: `cancel-tenant`, which stops access at once (devices signed out, unused invites
     expired, every token of the tenant refused); memories are purged 30 days later by the timer and are
     gone from backups 30 days after that;
   - a company that comes back: `reinstate-tenant`, then new invites (RUNBOOK, memory retention).

## 7. Not covered

- Hermes Desktop from the Microsoft Store (MSIX) **was** run end to end on 2026-11-27/28, on a Windows 11
  PC against `zacklocal` on this VM, with Store build 2026.7855.419.0 (Hermes v0.23.4):
  - 11-27 with a dev launcher;
  - 11-28 with launcher v0.2.0 installed from its release asset.

  Each time: sign in, launch (Hermes's gateway stopped and replaced), question → `search_brain` →
  `[claim:N]` → `validate_citations`, and a cited answer. The VM audit shows `mcp_session`,
  `memory_recall`, `search_brain` and `validate_citations`. Those runs did not repeat the propose card or
  `int3_remember` on the Store build, and no partner has run it yet: the first partner session is still
  the first test on a PC we don't control. Only one Store build has been tested; re-check on each Hermes
  version bump (`LOCAL_MODE_DESIGN.md` §3.7).
- The VM's CPU cost per recall is an estimate (section 3).
- The backup alert still depends on `roles/monitoring.metricWriter` (unchanged).
