# int3 hosted pilot — runbook

One VM in `asia-southeast1` running the same stack as a local launcher-mode stack, with Caddy as the
only public listener. Everything is in this folder. Settings: `config.env`. The base domain
(`INT3_BASE_DOMAIN`) is one setting; every public hostname is `<random-id>.<base>`, so certificate
transparency logs reveal no partner or person.

```
Hermes Desktop / int3 launcher
        │ https only (443)
      Caddy ─ per-host certificate, Host rewritten to loopback, X-Forwarded-* removed
        │ 127.0.0.1 only
  launcher edge · key intake · one ingress auth proxy per user
        │
  brain · gateway · db · one gated Hermes backend + MCP sidecar per user (internal networks)
```

**https only.** `.app` is HSTS preloaded. Port 80 is closed and Caddy has no http listener or redirect;
certificates use TLS-ALPN-01 on 443. `provision-user.sh` refuses a non-https public URL, `admin invite`
refuses a non-https server, and the launcher refuses any non-https, non-loopback backend or link and
follows no redirects.

**Why Host is rewritten, not `dashboard.public_url`.** Stock Hermes bound to 127.0.0.1 answers a public
Host with 400 on HTTP and refuses it on `/api/ws` (`web_server_boundary.py:84-108,197-222` @v0.22.6).
Declaring the host in `dashboard.public_url` (the source of `trusted_public_hosts`) also works: measured on
the gated image, a public Host then gets 200, and a `?token=` websocket gets 101. But it needs one more
per-user Hermes setting, and it engages Hermes's dashboard auth gate even on a loopback bind
(`web_server.py:368-377`), a path `make demo` never exercises. It adds no protection here: every request
has already passed our ingress token check and route allowlist. So Caddy rewrites Host instead, and the
backend sees byte-for-byte what it sees on a tested local stack. The only Host-derived URLs in Hermes are
in `mcp.py:77` and `webapp.py:266`, and neither route is on our allowlist. Revisit if Hermes starts building
user-visible links from Host.

## Network and access

| | |
|---|---|
| VPC | `int3-net` (dedicated: the project's `default` network has SSH and RDP open to the internet) |
| Inbound | tcp/443 from anywhere; tcp/22 from `35.235.240.0/20` (IAP) only |
| SSH | `bash deploy/gcp/ops.sh ssh` (IAP + OS Login; the VM has no project SSH keys) |

## Sizing and cost

Measured on the local stack (`memory.peak`, one chat turn): a user's backend + sidecar + ingress peaked
at 420 MiB; shared services at about 0.85 GiB. 3 partners × 3 users ≈ 4.6 GiB, about 5.6 GiB with the OS,
budgeted ×1.5 for tool-heavy turns (not measured) ≈ 8.5 GiB, which rules out 8 GB machines.

`e2-highmem-2` (2 vCPU, 16 GB) ≈ $81/month, 50 GB balanced disk $5.50, static IP about $3.65, the rest
under $2: **about $92/month** (third-party price listing; confirm in Google's calculator). CPU under
concurrent use is not measured. To upgrade: stop, `gcloud compute instances set-machine-type`, start.
A stopped VM still bills disk and IP, about $9/month.

## First-time setup, in order

**1. Infrastructure** (your PC). Idempotent; requests no certificates; prints the static IP.
```bash
INT3_SHA=<full 40-character SHA of the reviewed commit on INT3_REF> bash deploy/gcp/infra.sh
# e.g. INT3_SHA=84ca02f673717b24057eea4537ac32b58036f82c bash deploy/gcp/infra.sh
```
The VM then installs Docker, clones this repo at exactly that commit, generates its non-model secrets into Secret Manager
(`int3-stack-env`), builds the pinned Hermes image, and starts the stack. Follow it with
`bash deploy/gcp/ops.sh ssh -- sudo journalctl -u int3-stack -f`.

**2. Anthropic key.** You store it; nobody else handles it. In Cloud Shell, so it stays out of local history:
```bash
read -rsp "Anthropic key: " K; echo
printf '%s' "$K" | gcloud secrets create int3-anthropic-api-key --project=int3-513810 \
  --replication-policy=user-managed --locations=asia-southeast1 --data-file=-
unset K
```
Then pick it up: `sudo systemctl restart int3-stack`. To rotate: `gcloud secrets versions add
int3-anthropic-api-key --data-file=-`, restart, and re-provision (each tenant holds an encrypted copy).

**3. DNS** (you, at Porkbun, for `int3labs.app`): `A  *.app  →  <static IP>`. Check:
`nslookup anything.app.int3labs.app`. Confirm to the operator. **No certificate is requested before this.**

**4. TLS** (on the VM). Staging first, so a mistake cannot hit production rate limits. The script also
checks public DNS itself and refuses if the wildcard does not point at this VM.
```bash
sudo bash /opt/int3/deploy/gcp/vm/enable-tls.sh --owner-confirmed-dns --staging
sudo bash /opt/int3/deploy/gcp/vm/enable-tls.sh --owner-confirmed-dns --production
```

**5. Uptime check** (your PC), with the launcher hostname from `sudo cat /var/lib/int3/routes.tsv`:
```bash
bash deploy/gcp/ops.sh uptime <launcher-id>.app.int3labs.app
```
Alerts go to the gcloud account's address unless `INT3_ALERT_EMAIL` is set in your environment.

## A new partner

```bash
bash deploy/gcp/ops.sh ssh
sudo bash /opt/int3/deploy/gcp/provision-partner.sh <name> [--cap-usd 5] [--ttl-hours 72]
```
Creates a synthetic tenant (the fictional Brindlewood seed), users priya, marcus and ada, each with a
gated backend and a random hostname, and prints three single-use invite links **to your terminal only**:
it refuses if its output is piped or redirected. `--no-invites` provisions without minting any. Each backend takes about 420 MiB. Run it again for fresh
invites. The cap is per tenant, per day, and we pay it.

## A new partner in local mode: `partnerlocal` (prepared, not run)

Not run yet: the owner decides when. This is the path `zacklocal` was provisioned with on 2026-11-25
(`docs/LOCAL_MODE_DEPLOY_PLAN.md` §6), with one difference: `partnerlocal` keeps the **default** credential
sources, with no `personal_login`. Synthetic data only (the fictional Brindlewood seed under its own email
domain). Users priya, marcus and ada. Local-mode users get **no** VM container and **no** `provision-user.sh`.
**No invites are minted here.** Minting them is a separate decision (§6 step 4).

```bash
bash deploy/gcp/ops.sh ssh
sudo -i
cd /opt/int3 && . deploy/gcp/vm/lib.sh && load_secrets
B=int3-brain-1; ADM=(-e ADMIN_DB_USER -e ADMIN_DB_PASSWORD)
q() { docker exec -e PGPASSWORD="$ADMIN_DB_PASSWORD" int3-db-1 psql -U "$ADMIN_DB_USER" -d control -tAc "$1"; }

# 0. Preconditions: control at v5 or later, and no tenant of that name.
q "select max(version) from schema_migrations"                      # expect 5 (or more)
q "select count(*) from tenants where id = 'partnerlocal'"          # expect 0; stop if not

# 1. Provision from the synthetic seed, under its own email domain.
seed=/tmp/seed-partnerlocal
docker exec $B sh -c "rm -rf $seed && cp -r /app/seed/brindlewood $seed && sed -i 's/@brindlewood\.example/@partnerlocal.example/' $seed/users.yaml"
docker exec "${ADM[@]}" $B python -m app.tenants.admin provision --id partnerlocal --name "partnerlocal (synthetic demo data)" --seed $seed
docker exec $B rm -rf $seed

# 2. Local mode.
docker exec "${ADM[@]}" $B python -m app.launcher.admin set-launch-mode --tenant partnerlocal --mode local

# 3. Credential sources: the default, written out so the intent is on record (no personal_login).
docker exec "${ADM[@]}" $B python -m app.launcher.admin set-credential-sources --tenant partnerlocal api_key,local_endpoint,hermes_oauth

# 4. Verify.
q "select id, launch_mode, array_to_string(allowed_credential_sources, ','), cancelled_at is null from tenants where id = 'partnerlocal'"
                                                                    # expect partnerlocal|local|api_key,local_endpoint,hermes_oauth|t
docker ps --format '{{.Names}}' | grep -c partnerlocal              # expect 0 (no per-user containers)
q "select count(*) from launcher_invites where tenant_id = 'partnerlocal'"   # expect 0
bash deploy/gcp/vm/db-counts.sh int3-db-1 "$ADMIN_DB_USER" "$ADMIN_DB_PASSWORD" | grep partnerlocal
                                                                    # expect claims 59, documents 18 (the seed)
```

Undo, if it is not wanted after all: `python -m app.launcher.admin cancel-tenant --tenant partnerlocal`
(as in §6 step 6; nothing has signed in, so there is nothing to revoke).

## Installer

Published as GitHub releases (the repo is public), not code-signed (Smart App Control must be Off or
Evaluation, `docs/CODE_SIGNING.md`), with a `SHA256SUMS` asset and the SHA-256 in the release notes. Build:
`launcher/README.md`.

**Self-update (from 0.2.1):**
- Each release also carries `latest.json`. The launcher fetches it from `releases/latest/download/latest.json`.
- That path only resolves the newest release that is **not** a pre-release. So launcher releases from
  `launcher-v0.2.1` on are full releases, marked latest; 0.2.0 and earlier stay pre-releases.
- The installer named in `latest.json` must be signed with the updater key (`launcher/release.ps1` does it).
  The launcher refuses anything else.
- **The key:** the updater private key and its DPAPI-protected password are kept only on the release PC, in
  `%USERPROFILE%\.int3-release\` (`updater.key`, `updater.key.password.dpapi`; folder readable by that Windows
  user only). The public key is in `launcher/src-tauri/tauri.conf.json`.
- **If the key is lost**, released launchers can't verify new updates: make a new key, release, and every user
  reinstalls once.
- **A hosted-only launcher release** would also become "latest" and reach local-mode users. Release only
  builds that work for both.
- **Launcher 0.3.0 (M6 email sign-in): released, hold lifted (2026-12-13).** It is safe for invite-only
  testers. The launcher opens on the **invite** screen unless the server's public flag
  `GET /launcher/auth/email/available` says `email_signin_available: true`. That flag means mail is
  configured (`MAIL_SMTP_HOST`, `MAIL_FROM`) and the sender is healthy (queue not full; no send failure,
  breaker or full queue in the last 15 minutes). The flag is server-wide, says nothing about any tenant or
  email, and is cached for 60 s. No known server, an older server, or no answer also means the invite
  screen. Email first (with **Have an invite link?**) appears only on a server where codes really go out.
  Before switching `email_code` on for a tenant, still check that a code arrives.

| Tag | Asset | For |
|---|---|---|
| `launcher-v0.3.0` | `int3_0.3.0_x64-setup.exe`, `latest.json`, `SHA256SUMS` | local mode, Latest: Hermes v1.0.3 (Nous default plugins off), invite screen unless the server's mail works, Get Hermes whenever Hermes is gone. 0.2.1/0.2.2 self-update |
| `launcher-v0.2.2` | `int3_0.2.2_x64-setup.exe`, `latest.json`, `SHA256SUMS` | local mode: Review tab for scope owners |
| `launcher-v0.2.1` | `int3_0.2.1_x64-setup.exe`, `latest.json` | local mode: self-update, one-click Hermes install, onboarding off. 0.2.0 users reinstall once (0.2.0 has no updater) |
| `launcher-v0.2.0` | `int3_0.2.0_x64-setup.exe` | local mode (`docs/PARTNER_GUIDE_LOCAL.md`): Store Hermes (`Hermes Agent.exe`), Get Hermes, gateway stop on launch, local-mode compat verdicts |
| `launcher-v0.1.1` | `int3_0.1.1_x64-setup.exe` | hosted pilot (`docs/PARTNER_GUIDE_HOSTED.md` still links it; v0.2.0 is not yet tested against a hosted backend through the launcher) |

## Day to day

| | |
|---|---|
| State | `bash deploy/gcp/ops.sh status` |
| Stop / start | `bash deploy/gcp/ops.sh stop` / `start`. All containers return on start |
| Stack log | `sudo journalctl -u int3-stack` |
| Any compose command | Always through lib.sh, never a bare `docker compose`: `sudo bash -c '. /opt/int3/deploy/gcp/vm/lib.sh && load_secrets && compose ps'` (or `logs brain`, `restart brain`, …). It loads the secrets and the public URLs from `/var/lib/int3/local-urls.env` (written by `stack-up.sh` on every start; absent before the first start, so nothing can start with missing values). |
| Caddy log | `sudo docker logs int3-caddy` (no access log, by design) |
| Update | `sudo bash /opt/int3/deploy/gcp/vm/update.sh <commit-sha>` moves to that one reviewed commit (it must be on `INT3_REF`; a branch name, a typo or a commit from elsewhere is refused before anything changes) and restarts the shared stack. The VM never updates itself. A change to the gated image reaches a user only when that user is re-provisioned. |
| Caddy on update | **Automatic** (`lib.sh caddy_update`), before the checkout and the brain update. `update.sh` renders the Caddyfile with the **target** commit's renderer and the live file's issuer. If the result is unchanged, nothing is touched. If it changed: it is validated inside `int3-caddy`, written **in place** (the Caddyfile is a single-file bind mount, and a replaced file would be invisible to the container), and Caddy reloads. Then the running config (admin API) is compared with the new Caddyfile adapted. If Caddy still runs the old config, `int3-caddy` is restarted (a few seconds of downtime for every site) and checked again. update.sh **stops before the brain update, still at the old commit**, if the render fails, the new Caddyfile is invalid (nothing changed), Caddy is not running, or even a restart doesn't load the new config (the previous Caddyfile is put back). Read the `[update] caddy:` lines. No Caddyfile yet (before `enable-tls.sh`): skipped. Tests: `vm/test_update.sh`. Before this (753f908, 2026-12-10) it was done by hand; M6-D12 needs Caddy first, because new edges behind an old Caddyfile would accept a forged client-IP header. |
| Revoke a person | `sudo docker exec … python -m app.launcher.admin revoke-user --tenant T --user U`; their tokens stop within about 30 s |
| Record a Hermes build | `app.launcher.admin record-build --platform windows --package-version V --release v0.22.6` |

### One time: pin the existing VM (it runs `2bc47f8`, with the OLD update.sh)

The pilot VM is at `2bc47f882a5c99d3e07c1ed09ad24d6c5051e795`, older than pinned updates. Its
`/opt/int3/deploy/gcp/vm/update.sh` is the old one: it **ignores any argument** and deploys whatever the
branch head is. **Do not run update.sh on it** until the steps below have put the new one on disk. This is
done once, in the quiet window, as the first move to the reviewed commit (deploy plan step 4).

**Always write the full 40-character SHA** (never a short one): it names exactly one commit and is
what `git rev-parse HEAD` prints back, so the before/after check is a plain string compare. The example
below is the local-mode target reviewed on 2026-11-24.

```bash
bash deploy/gcp/ops.sh ssh
cd /opt/int3
sudo git rev-parse HEAD                              # expect 2bc47f882a5c99d3e07c1ed09ad24d6c5051e795; stop if not
SHA=84ca02f673717b24057eea4537ac32b58036f82c         # the reviewed commit, full 40-character SHA
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || echo "STOP: not a full 40-character SHA"
sudo git fetch -q origin spike/remote-thin-client     # INT3_REF in config.env
sudo git rev-parse -q --verify "$SHA^{commit}"        # must print $SHA itself; stop if empty
sudo git merge-base --is-ancestor "$SHA" FETCH_HEAD && echo "on INT3_REF"   # must print it; stop if not
sudo git checkout -q --detach "$SHA"                  # files only: nothing restarts yet
sudo bash deploy/gcp/vm/update.sh "$SHA"              # the NEW update.sh: re-checks, installs units, restarts
sudo git rev-parse HEAD                              # must print $SHA
```

`update.sh` prints `[update] 84ca02f -> 84ca02f` (the checkout already moved). From then on every move
is `update.sh <full 40-character SHA>`. **A rollback to `2bc47f882a5c99d3e07c1ed09ad24d6c5051e795`
brings the old update.sh back**: to move forward again after one, repeat this section rather than
running update.sh.

A **new** VM never needs this: `infra.sh` sets `int3-sha` metadata
(`INT3_SHA=84ca02f673717b24057eea4537ac32b58036f82c bash deploy/gcp/infra.sh`, always the full
40-character SHA; refused without one), and `vm/startup.sh` clones and checks out exactly that commit,
refusing if it is missing or not on `INT3_REF` (`vm/test_startup.sh`).

## Backups

`int3-backup.timer`, daily at 02:00 Singapore time, to `gs://int3-513810-int3-backups/<timestamp>/`:
`pg_dumpall`, a counts manifest, and a tar per user's Hermes volume. Objects are deleted after 30 days.
The bucket is private and the VM can write and read but not delete.

`int3-purge-memories.timer`, daily at 03:00 Singapore time (local mode only): deletes the assistant
memories of tenants cancelled more than `MEMORY_RETENTION_DAYS` (default 30) ago and audits it with counts
(`app.launcher.admin purge-memories`; `cancel-tenant --tenant T` starts the clock, signs everyone out and
expires invites not yet used; from then on sign-in, refresh and every launcher and brain token of T are
refused). A purged memory stays in backups until they expire, so the worst case is 30 + 30 days. Run by
hand: `sudo systemctl start int3-purge-memories; sudo journalctl -u int3-purge-memories`.

`purge-memories --days N` purges every tenant cancelled more than N days ago. A window shorter than
`MEMORY_RETENTION_DAYS` is refused unless `--tenant T` names the one tenant to purge (a test, or a company
that asked for early deletion): `purge-memories --days 0 --tenant T`.

### Email ingestion (M5 phase 0): a forward source and its two timers (prepared, not activated)

Nothing is read from a mailbox until the brain has `INGEST_MAILBOX`, `INGEST_FORWARD_DOMAIN` and
`INGEST_TRUSTED_AUTHSERV_ID` set in `deploy/hermes/.env`. All three are empty by default. Until then the
worker only proposes from items already stored, and with no trusted receiving server every forward is
dropped as `no_trusted_server`.

Create a forward source for a company. Run it with the operator environment, like `set-launch-mode` above
(`docker exec "${ADM[@]}" $B ...`):

    python -m app.launcher.admin ingest-add-source --tenant T --id ops-forward --scope operations [--cap 20]
    python -m app.launcher.admin ingest-sources --tenant T

The address tag is printed once. The company's forwarding address is `<ingest mailbox>+<tag>@<mail domain>`.
Deliver it to the company's owner out of band, like an invite.

Only forwards from an active user's company address are accepted: DKIM and SPF must pass at our receiving
server, and DKIM must align with the From domain. Anything else is dropped with a reason and nothing is
stored.

Two timers run as the brain's own roles, with no operator secret. `startup.sh` and `update.sh` enable both;
`stack-up.sh` does not, the same as the memory-purge timer.

- `int3-ingest-worker.timer`, every 10 minutes:
  - reads the mailbox and files each forward as accepted, quarantined or dropped;
  - then proposes from the pending items;
  - if handling a message raised an error, the message stays in the mailbox for the next run, up to
    `INGEST_MAX_ATTEMPTS` times (default 5);
  - after the last attempt the message is acked and an `error` audit row records that it was given up.
- `int3-ingest-expire.timer`, daily at 03:30 Singapore time (M5-D7):
  - item text is deleted after 14 days;
  - the metadata of items that never became a proposal is deleted after 90 days;
  - audit rows are deleted after 1 year.

Check both. These show counts only, never content:

    systemctl list-timers 'int3-ingest-*'
    sudo journalctl -u int3-ingest-worker --since today    # one line of counts per run
    sudo journalctl -u int3-ingest-expire -n 5
    ls -l /var/lib/int3/last-ingest-worker.ok /var/lib/int3/last-ingest-expire.ok   # time of the last success
    python -m app.launcher.admin ingest-stats --tenant T --days 7   # outcomes and quarantine categories

To run one by hand: `sudo systemctl start int3-ingest-worker` (or `int3-ingest-expire`).

To stop ingestion:
- for everyone: `sudo systemctl disable --now int3-ingest-worker.timer`;
- for one company: `cancel-tenant`.

Local-mode checks (counts only, no content):
- `app.launcher.admin unrecorded-versions [--days 7]`: Hermes packages that launchers reported in their
  posture checks but `record-build` has not mapped to a release. The Store auto-updates Hermes; test each
  one, then `record-build`.
- `app.launcher.admin unvalidated-searches [--days 7] [--tenant T]`: brain searches whose answer was never
  checked with `validate_citations` (per user). A model on the user's PC is told to validate, but may not.

A cancelled company that comes back: `app.launcher.admin reinstate-tenant --tenant T`. It clears the
cancellation only. Every device stays signed out and old invites stay expired, so invite each user again.
Memories already purged stay gone; the command prints how many were.

`int3-restore-test.timer`, weekly: the newest dump goes into a throwaway Postgres with no network, and
its counts must equal the manifest. Run by hand: `sudo systemctl start int3-restore-test; sudo journalctl
-u int3-restore-test`.

**Alert** (needs `roles/monitoring.metricWriter` on the VM's service account, granted by `infra.sh`):
`int3-backup-metrics.timer` runs every 10 minutes. It publishes:
- the age of the last good backup and restore test;
- the age of the last good ingestion worker run (minutes) and retention run (hours), from their `.ok` files;
- how many forwarded messages the worker gave up on in the last 24 h (`worker --given-up-hours 24`);
- M6 sign-in, over the last hour: emails locked out, and codes held back by the circuit breaker or a full
  send queue (`python -m app.launcher.signin --alarms-hours 1`, counts from the sign-in audit).

`bash deploy/gcp/ops.sh backup-alert` sets the backup policy: backup older than 26 h, or restore test older
than 8 days. `bash deploy/gcp/ops.sh ingest-alert` sets the ingestion policy: no good worker run in 1 h, no
good retention run in 26 h, or any given-up message. `bash deploy/gcp/ops.sh signin-alert` sets the sign-in
policy: any lockout or any held-back code in the last hour. Not created yet; run it when email sign-in is
switched on for a tenant. All three email the 'int3 alerts' channel. These are gauges, not log-based
metrics: the containers log to json-file on the VM, so Cloud Logging never sees the brain's log lines.

**Real restore:** stop the stack, remove the `int3_pgdata` volume, start only the database through lib.sh
(it loads the secrets and the public URLs that `stack-up.sh` recorded in `/var/lib/int3/local-urls.env`):
`sudo bash -c '. /opt/int3/deploy/gcp/vm/lib.sh && load_secrets && compose up -d db'`, then
`gunzip -c postgres.sql.gz | docker exec -i int3-db-1 psql -U brain -d postgres`, then start the stack.
Secrets come from Secret Manager, and **without `int3-stack-env` the encrypted provider keys cannot be
decrypted**: never delete that secret. Hermes volumes: untar into `hermes-home-int3-<tenant>-<user>`.

## Signing in (M6: email codes; built, not deployed)

Launchers from 0.3.0 sign in with a work email and a 6-digit code when the server's mail works, and keep
invites behind **Have an invite link?**. Otherwise they open on the invite screen. The design is in `docs/M6_SIGNIN_DESIGN.md`; the partner-facing steps are in
`docs/PARTNER_GUIDE_LOCAL.md` "Signing in".

**Launcher 0.3.0 is released** and opens on the invite screen while this server has no working mail
(`email_signin_available` false; "Installer" above). Email sign-in shows only once mail works.

**Default: invites only.** Every tenant is `{invite}`, including the ones that existed before control v10.
Email codes are on for a tenant only after an operator switches them on. Until a mail provider is
configured on the VM, don't switch them on for anyone: starts still answer 200, but every code ends as
`send_failed`.

**Mail settings the brain will need** (names only; the provider, Amazon SES ap-southeast-1 or Postmark, is
the partner company's choice, M6-D1). They are not yet passed to the brain service in
`deploy/hermes/docker-compose.yml`. That wiring comes with the provider:

| Setting | Where it will live |
|---|---|
| `MAIL_SMTP_HOST`, `MAIL_SMTP_PORT` (587) | `deploy/hermes/.env` |
| `MAIL_SMTP_USER` | `deploy/hermes/.env` |
| `MAIL_SMTP_PASSWORD` | Secret Manager, loaded like the other secrets (`fetch-secrets.sh`); never in `.env` or git |
| `MAIL_SMTP_TLS` | `starttls` (the brain refuses `none` in production; `none` is for the local fake only) |
| `MAIL_FROM` | `deploy/hermes/.env`: a sender on the company-domain subdomain (M6-D2), with SPF/DKIM/DMARC set up |

Optional, with working defaults: `SIGNIN_IP_START_PER_HOUR` (20), `SIGNIN_IP_VERIFY_PER_HOUR` (60),
`SIGNIN_GLOBAL_SEND_PER_HOUR` (500, the circuit breaker), `SIGNIN_SEND_QUEUE_MAX` (1000 queued mails per
brain process), `SIGNIN_AUDIT_DAYS` (365). `SIGNIN_TRUSTED_PEERS` is already set by the deploy compose (the
two edges). The brain trusts the edge's client-IP header only from those peers. Caddy sets that header only
on the two sign-in routes, and overwrites whatever value the client sent.

**Switching a tenant on** (in the brain container, `python -m app.launcher.admin ...`):
1. `set-email-domains --tenant T <domain>[,<domain>]`: the domains the company has shown it owns.
2. `add-user --tenant T --email <work email> --name "<name>"`, for each person not yet in the tenant.
3. `set-signin-methods --tenant T invite,email_code`. Both ways now work.
4. `bash deploy/gcp/ops.sh signin-alert`, once.
5. Later, when everyone has signed in once: `set-signin-methods --tenant T email_code` turns invites off and
   expires the tenant's unused invites in the same step. Devices already signed in stay signed in.

**Day to day**
- `signin-stats --tenant T [--days 7]`: counts only. If `sent` is far above `verified`, the company's
  mail filter is probably holding the codes; ask their IT team to allow the sender.
- `signin-unlock --email <address>`: lifts a lockout. A lockout means 3 codes died from wrong tries
  within 24 h; it blocks new codes for that email for 24 h. The unlock is audited.
- `deactivate-user --tenant T --user U`: for leavers. It signs out all their devices at once, expires
  their unused invites and refuses new codes. Their refresh fails too.
- Alerts: a lockout may be someone guessing codes for that person. Check `signin-stats`; unlock only
  after talking to the person. A breaker or queue alert means codes are not going out at all: check the
  provider, and `docker logs` of the brain for `sign-in code not sent` lines (they hold no email address).

**Limits** (M6-D4/D6):
- a code lasts 10 minutes and allows 5 tries;
- per email: 1 code a minute, 5 an hour, 10 a day;
- 5 signed-in devices per person (email-code sign-in only).
Codes are sent by one dedicated sender thread per brain process, never by a request thread. A restart
drops queued codes, and the user asks for a new one.

**Built-in server:** releases are built with none until the company's permanent sign-in hostname exists
(`launcher/README.md` "Built-in server"). Until then, a PC's first sign-in uses an invite link.

## What lives where

| | |
|---|---|
| Anthropic key, DB passwords, keyvault key | Secret Manager; on the VM in `/run/int3/stack.env` (tmpfs) and, because Docker keeps container env, in `/var/lib/docker` (root only, encrypted disk) |
| Hostname table | `/var/lib/int3/routes.tsv` (not secret; labels never reach the Caddyfile or DNS). **Not backed up beyond the VM disk**: losing it needs re-provisioning |
| Certificates | Docker volume `int3-caddy_caddy_data` |
| Invites | Printed once; the database keeps only a hash |
