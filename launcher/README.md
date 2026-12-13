# int3 launcher (M1 — Windows alpha)

A small desktop app (Tauri 2, ~1.7 MB installer) that signs you in with an invite link, shows
the brains you can use **by name only**, and launches the **stock** Hermes Desktop already
connected to your own company-brain backend. It never modifies Hermes: it writes Hermes's own
`connections.json` (v2 registry) and starts the app. Identifier `ai.int3.launcher` (final: the
WebView2 profile and the installer's upgrade identity hang off it; never change it).

| | |
|---|---|
| Sign in | (0.3.0) the **invite** screen (paste `https://<server>/invite#cb_inv_…`, single use), unless the known server's public `GET /launcher/auth/email/available` says `email_signin_available: true` (mail configured, sender healthy): then work email and the 6-digit code mailed to it first, with **Have an invite link?**. No known server, an older server or no answer: invite screen. Which server email sign-in uses: see **Built-in server** below |
| Hermes gone | Launch, a refocus of the int3 window, or the check before Launch that finds Hermes removed or not answering switches to **Get Hermes** with the reason ("Hermes was removed" / "Hermes isn't responding"); once Hermes is ready again, **Back to the Library** |
| Library | brain names from `GET /launcher/me` |
| Launch | `POST /launcher/launch` → a 12 h desktop token for *your* backend, written into Hermes's registry as **int3 - &lt;user&gt;@&lt;tenant&gt;**; Hermes started |
| Account | name, company, role, server health, signed-in devices (sign out others), **admin only:** set the company model key (opens the key-entry page in the browser) |
| Switch user / Sign out | revokes this device on the server, removes our entries from Hermes's registry (Hermes falls back to its local connection), forgets the refresh token |
| No Hermes | Before sign-in, a **Get Hermes** screen (`ui/` `untilHermesInstalled`): **Get Hermes (free, Microsoft Store)** opens `ms-windows-store://pdp/?ProductId=9PMXK8CZC7KR` (Hermes Agent by Nous Research Inc.; id from winget's msstore record of the installed package and the Store listing), the screen re-checks every 3 s (`hermes_present`, no sign-in needed). **Install Hermes** starts the detached install helper (`int3.exe --install-hermes`, `install.rs`) and shows a checklist Found → Downloading (numbers from winget's output, `progress.rs`) → Installing → Ready, with Watch in Microsoft Store and a stall notice after 120 s without progress; reopening int3 follows the running install. Once Hermes is found after an install it followed, the screen shows "✓ Hermes is installed", sends a Windows notification and waits for Continue; otherwise it moves to sign-in by itself. "Installed" means ready: package Status Ok, its folder and `Hermes Agent.exe` present, and `hermes --version` answering within 15 s (`hermes.rs` `assess`); until then the Library disables Launch with "Hermes isn't ready" and **Set up Hermes** (back to this screen). Launch runs every external command with a limit (`cmd.rs`) off the UI thread and shows "Setting up Hermes… (step n of m)". **Store blocked on your PC?** opens Nous's product page (below) with a note that the non-Store build is untested. Previously **Get Hermes Desktop** opened Nous's product page, `https://hermes-agent.nousresearch.com/desktop` (linked from Hermes v0.22.6 `website/docs/user-guide/desktop.md:25`; it carries the Microsoft Store listing and the `.appinstaller`). On Windows builds below 22621 the launcher says Hermes needs Windows 11 22H2 (`apps/desktop/BUILDING.md:14`). |

What it keeps on this computer: `%APPDATA%\int3\launcher.json` = `{"server": "<origin>"}`, and
the refresh token in Windows Credential Manager (`int3Launcher`). No brain content, no provider
keys. The page never sees a token: every call is a Rust command (`src-tauri/src/main.rs`), and
WebView2 autofill is off (`tauri.conf.json`) so the invite link is never saved by the webview.

## What Hermes itself keeps on disk (not the launcher's to control)

Stock Hermes Desktop keeps a **durable cache of recent transcript tails** in its own Local
Storage so a reopened chat paints instantly: `apps/desktop/src/store/transcript-tail-cache.ts`
@v0.22.6, up to 50 sessions (`MAX_ENTRIES`), at most 256 KB per entry, keyed per connection,
no setting to turn it off. So the last answers a user saw from their brain **are on that
laptop** inside Hermes's profile (`%APPDATA%\Hermes\Local Storage` for a packaged install), even
after the launcher signs out. Observed in the M1 no-brain-content scan.

Decision for the MVP (owner, 2026-11-04): **document, no wipe.** Wiping Hermes's Local Storage
on sign-out would also erase Hermes's own UI preferences and is a write into Hermes's data. Told
to partners in `docs/PARTNER_GUIDE.md`. Revisit before any customer with a shared-laptop or
data-at-rest requirement (options: wipe on sign-out, ask Nous for a setting).

## Install (partners)

See `docs/PARTNER_GUIDE.md`. Short version: check **Windows Security › App & browser control ›
Smart App Control**; if it is **On**, the unsigned installer is blocked outright (no "Run anyway") until
we ship a signed build (`docs/CODE_SIGNING.md`). If it is Evaluation or Off: download
`int3_<version>_x64-setup.exe`, click **More info → Run anyway** on the SmartScreen prompt (unsigned),
install the official Hermes Desktop (Windows 11 22H2+), paste your invite link, **Launch Hermes**.

## Build and test (developers)

```bash
cd launcher
npm ci                                  # @tauri-apps/cli 2.12.1 (exact)
npm test                                # cargo test: registry merge/refusals, invite parsing, version policy, OS build parse
./node_modules/.bin/tauri build         # unsigned for the updater: fails at the updater-signing step; use release.ps1
```

**Built-in server** (`INT3_DEFAULT_SERVER`, M6). Email sign-in needs to know which int3 server to ask before
anyone has signed in. The launcher uses, first that exists: `CB_LAUNCHER_SERVER` (tests, the local stack), the
server this PC last signed in to (`launcher.json` keeps it after sign-out), then the server built into the
installer. Only `https://<host>` (or http on loopback) is used. **Releases are built with no built-in server
until the company's permanent sign-in hostname exists**: a public installer lives on for months, so a temporary,
IP-derived or tunnel name would keep sending new PCs to an address that later belongs to someone else. Until
then, the first sign-in on a new PC is an invite link (**Have an invite link?**); after that the PC remembers
its server and uses email codes. When the permanent name exists, build with
`release.ps1 -BuiltInServer https://<permanent-name>`. The script refuses an IP address, wildcard-DNS names
(sslip.io, nip.io), tunnel names, localhost and single-label names. It also refuses to run if
`INT3_DEFAULT_SERVER` is already set in the shell, because cargo would bake in a stray value. Tested by
`powershell -File launcher\test_release_guard.ps1` (no keys needed; it never builds).

**Self-update** (`src-tauri/src/update.rs`, Tauri updater plugin). The launcher checks the `latest.json` asset
of this repo's newest GitHub release (`tauri.conf.json` `plugins.updater.endpoints`) on start and before each
launch, and installs a strictly newer version with one click (NSIS, passive). Every installer must carry a
signature made with int3's updater key; the public key is built in (`plugins.updater.pubkey`), so a bad or
missing signature is refused and the running version keeps working. `releases/latest/download/...` only
resolves the newest release that is **not** a pre-release, so launcher releases from 0.2.1 on are published
as full releases. Launchers before 0.2.1 have no updater: their users reinstall once.

**Release build:** `powershell -File launcher\release.ps1 -OutDir <folder> -Notes "<text>"` builds the signed
installer and writes `int3_<version>_x64-setup.exe`, `SHA256SUMS` and `latest.json` into `<folder>`. The
private key and its DPAPI-protected password are read from `%USERPROFILE%\.int3-release` on the release PC
(never in the repo, never printed). Losing that key means existing launchers can't update: they reinstall
once from a build made with a new key.

Test hook, **debug builds only** (`cfg(debug_assertions)`; a release build never reads it):
`CB_LAUNCHER_UPDATE_URL=https://127.0.0.1:<port>/latest.json` points the updater at a local manifest (https on
this PC only; the signature check is unchanged). The 0.2.1 proof ran with a release build, before this was
restricted (released 0.2.1 still honours it; 0.2.2 will not).

Contract test against Hermes's own registry normalizer (needs a hermes-agent checkout at the
backend's pinned tag with `npm ci` done, and Node ≥ 26 for v0.22.6):

```bash
(cd src-tauri && CB_CONTRACT_OUT=/tmp/cb-contract cargo test emit_contract_fixtures)
HERMES_DESKTOP_SRC=<hermes-agent>/apps/desktop CB_CONTRACT_OUT=/tmp/cb-contract \
  <hermes-agent>/node_modules/.bin/tsx contract/registry-contract.mts
```

Local end-to-end against the compose stack: `e2e/stack-up.sh` brings up an isolated project in
`INGRESS_MODE=launcher` with priya + ada and writes one invite link per user. To launch a
from-source Hermes instead of an installed MSIX, start the launcher with
`CB_LAUNCHER_HERMES_EXE`, `CB_LAUNCHER_HERMES_ARGS_JSON`, `CB_LAUNCHER_HERMES_CWD` and
`CB_LAUNCHER_USER_DATA_DIR` (see `src-tauri/src/hermes.rs`); `CB_LAUNCHER_DATA_DIR` and
`CB_LAUNCHER_KEYRING_SERVICE` isolate a test run's own state.

### Testing an official Microsoft Store Hermes (Windows 11 22H2+)

```bash
bash launcher/e2e/stack-up.sh                       # once, if no launcher-mode stack is up (INVITE_DIR=…)
bash deploy/hermes/store-test.sh --user priya       # invite -> clipboard (never printed); or --out <file>
# install int3 + Store Hermes, paste the invite, Launch; note the version the launcher shows
bash deploy/hermes/store-test.sh --record <package-version> --release v0.22.6
```

`--record` writes `hermes_desktop_builds`; from then on the launcher reports that build with the
release's state (`supported` for v0.22.6) instead of "untested".

## Local mode (M1)

For a tenant with `launch_mode = 'local'`, Launch does not connect Hermes to a hosted backend. It sets up
the user's own Hermes and points it at the int3 brain (docs/LOCAL_MODE_DESIGN.md):

1. fetch `/launcher/local/policy`;
2. apply it with Hermes's own `hermes config set`;
3. write the int3 block into `SOUL.md`, and `HERMES_WRITE_SAFE_ROOT` into Hermes's `.env`;
4. read `config.yaml` back and send it to `/launcher/local/posture`;
5. only on an ok verdict, write `INT3_BRAIN_TOKEN` and start Hermes.

While the launcher runs, it re-reports within about 15 s of any change to `config.yaml`, `.env` or
`plugins/`. Sign-out removes the token from `.env`.

| Dev/test override | Default |
|---|---|
| `CB_LAUNCHER_HERMES_HOME` | where Hermes Desktop itself puts it (`local.rs` `resolve_desktop_home`): `HERMES_HOME`, else the user's registry `HERMES_HOME`, else `%LOCALAPPDATA%\hermes`, else a legacy `~\.hermes` if only that exists |
| `CB_LAUNCHER_HERMES_CLI` | the MSIX alias `%LOCALAPPDATA%\Microsoft\WindowsApps\hermes.exe`, else `hermes` |
| `CB_LAUNCHER_WORKSPACE` | `%USERPROFILE%\int3-workspace` |
| `CB_LAUNCHER_HERMES_SCHEME` | `hermes` (dev Desktop registers `hermes-dev`) |

## Known limits (alpha)

- Windows only. Unsigned installer: a SmartScreen click-through where Smart App Control is Off or in
  Evaluation, and **blocked with no override where it is On** (seen on the Windows 11 dev PC: an unsigned
  binary fails with "An Application Control policy has blocked this file"). No auto-update.
- Local mode signs the device out as soon as Hermes's `connections.json` holds a Hermes Cloud agent (v0.23.3
  Settings › Backup & Transfer uploads `.env` and chats; docs/LOCAL_MODE_DESIGN.md §3.7). A new invite is
  needed to sign in again.
- Packaged Hermes is detected via MSIX only (Store / out-of-store App Installer), which needs
  Windows 11 22H2. Hermes on Windows 10 exists only as Nous's source install (`install.ps1`),
  which the launcher does not detect.
- An MSIX install has not been exercised end to end yet (the dev machine is Windows 10); the
  e2e used a from-source v0.22.6 build through the dev-command hook.
- Every installed Hermes build is "untested" until its package version is recorded (above). Untested
  warns on screen and still launches, showing the exact version; only "blocked" builds are refused.
- A dev-command Hermes is not restarted by the launcher; a packaged one is (after you confirm).
