#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! int3 launcher (M1, Windows alpha). Sign in with your work email (M6) or an invite link, see your brains by
//! name, launch STOCK Hermes Desktop against your own gated backend, switch user, sign out.
//!
//! On disk this launcher keeps launcher.json = {"server": "<origin>", "home": "<last origin>"} and, after a one-click Hermes
//! install, install.log (exit codes only, install.rs); the refresh token is in Windows Credential
//! Manager. No brain content is stored anywhere by it.

mod api;
mod cmd;
mod hermes;
mod install;
mod local;
mod progress;
mod registry;
mod review;
mod update;

use api::{ApiError, Session};
use reqwest::Method;
use serde_json::{json, Value};
use std::path::PathBuf;
use tauri::{Manager, State};

/// Nous's end-user download page for Hermes Desktop, as linked from the v0.22.6 docs
/// (website/docs/user-guide/desktop.md:25 "Hermes Desktop product page"). GitHub releases carry
/// no installers; the product page links the Microsoft Store listing and the .appinstaller.
const HERMES_DOWNLOAD: &str = "https://hermes-agent.nousresearch.com/desktop";

fn data_dir() -> PathBuf {
    std::env::var("CB_LAUNCHER_DATA_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(std::env::var("APPDATA").unwrap_or_default()).join("int3"))
}

fn config_path() -> PathBuf {
    data_dir().join("launcher.json")
}

fn load_config() -> Value {
    std::fs::read_to_string(config_path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or(Value::Null)
}

fn load_server() -> Option<String> {
    load_config()["server"].as_str().map(str::to_string)
}

/// M6: the server this PC last signed in to. Kept after sign-out / switch user (it is not a credential), so the
/// next person signs in with their work email without an invite link.
fn load_home() -> Option<String> {
    let c = load_config();
    c["home"].as_str().or(c["server"].as_str()).map(str::to_string)
}

/// launcher.json = {"server": <signed-in server>, "home": <last server>}. Signing out drops "server" only.
fn save_server(server: Option<&str>) -> Result<(), String> {
    let home = server.map(str::to_string).or_else(load_home);
    let value = match (server, home) {
        (Some(s), _) => json!({ "server": s, "home": s }),
        (None, Some(h)) => json!({ "home": h }),
        (None, None) => {
            return match std::fs::remove_file(config_path()) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.to_string()),
                _ => Ok(()),
            }
        }
    };
    std::fs::create_dir_all(data_dir()).map_err(|e| e.to_string())?;
    std::fs::write(config_path(), value.to_string()).map_err(|e| e.to_string())
}

/// Where email sign-in goes, first that exists: CB_LAUNCHER_SERVER (tests, local stack), the server this PC last
/// signed in to, the build's INT3_DEFAULT_SERVER (only via `release.ps1 -BuiltInServer`, and left empty until the
/// company's permanent sign-in hostname exists: launcher/README.md "Built-in server"). Only https
/// (or http on loopback) is used. None: the first sign-in on this PC needs an invite link.
fn pick_server(env: Option<String>, home: Option<String>, built_in: Option<&str>) -> Option<String> {
    [env, home, built_in.map(str::to_string)]
        .into_iter()
        .flatten()
        .map(|s| s.trim().trim_end_matches('/').to_string())
        .find(|s| url::Url::parse(s).map_or(false, |u| api::is_secure_url(&u) && u.path() == "/"))
}

fn signin_server() -> Option<String> {
    pick_server(std::env::var("CB_LAUNCHER_SERVER").ok(), load_home(), option_env!("INT3_DEFAULT_SERVER"))
}

fn device_label() -> String {
    std::env::var("COMPUTERNAME").unwrap_or_else(|_| "Windows PC".into())
}

/// Errors cross to the page as {kind, message}; `signed_out` sends it back to the sign-in screen.
fn err(e: ApiError) -> Value {
    match e {
        ApiError::SignedOut => json!({"kind": "signed_out", "message": "You are signed out on this device."}),
        other => json!({"kind": "error", "message": other.to_string()}),
    }
}

fn fail(message: impl Into<String>) -> Value {
    json!({"kind": "error", "message": message.into()})
}

/// The sign-in screen to open on: email first only when this PC knows an int3 server AND that server says email
/// sign-in works (mail configured, sender healthy). Otherwise the invite screen, which always works.
fn email_first(server_known: bool, server_flag: bool) -> bool {
    server_known && server_flag
}

#[tauri::command]
async fn status(session: State<'_, Session>) -> Result<Value, Value> {
    let server = signin_server();
    let flag = match &server {
        Some(s) => session.email_signin_available(s).await,
        None => false,
    };
    Ok(json!({"signed_in": session.has_refresh(), "server": session.server(), "server_known": server.is_some(),
              "email_signin": email_first(server.is_some(), flag)}))
}

#[tauri::command]
async fn sign_in(session: State<'_, Session>, invite_link: String) -> Result<Value, Value> {
    let server = session.sign_in(&invite_link, &device_label()).await.map_err(err)?;
    save_server(Some(&server)).map_err(fail)?;
    me(session).await
}

/// M6: email the person a sign-in code. The page gets {expires_in, resend_after}; never the challenge.
#[tauri::command]
async fn email_start(session: State<'_, Session>, email: String) -> Result<Value, Value> {
    let server = signin_server().ok_or_else(|| fail("This PC doesn't know your int3 server yet. Use the invite link you were sent."))?;
    session.email_start(&server, &email, &device_label()).await.map_err(fail)
}

/// M6: the code, sent once; on success this device is signed in (as after an invite).
#[tauri::command]
async fn email_verify(session: State<'_, Session>, code: String) -> Result<Value, Value> {
    let server = session.email_verify(&code, &device_label()).await.map_err(fail)?;
    save_server(Some(&server)).map_err(fail)?;
    me(session).await
}

#[tauri::command]
fn email_cancel(session: State<'_, Session>) {
    session.forget_challenge();
}

#[tauri::command]
async fn me(session: State<'_, Session>) -> Result<Value, Value> {
    session.authed(Method::GET, "/launcher/me", None).await.map_err(err)
}

#[tauri::command]
async fn account(session: State<'_, Session>) -> Result<Value, Value> {
    let me = session.authed(Method::GET, "/launcher/me", None).await.map_err(err)?;
    let devices = session.authed(Method::GET, "/launcher/devices", None).await.map_err(err)?;
    let compat = session.authed(Method::GET, "/launcher/compat", None).await.map_err(err)?;
    Ok(json!({"me": me, "devices": devices, "server": session.server(), "backend_release": compat["backend_release"]}))
}

#[tauri::command]
async fn revoke_device(session: State<'_, Session>, device_id: String) -> Result<Value, Value> {
    if !device_id.chars().all(|c| c.is_ascii_hexdigit() || c == '-') {
        return Err(fail("bad device id"));
    }
    session.authed(Method::POST, &format!("/launcher/devices/{device_id}/revoke"), None).await.map_err(err)
}

/// Admin only: mint a one-time key-entry link and open it in the default browser. The provider
/// key goes browser -> key intake; it never passes through the launcher.
#[tauri::command]
async fn byok_link(session: State<'_, Session>) -> Result<Value, Value> {
    let link = session.authed(Method::POST, "/launcher/byok/link", Some(json!({"provider": "anthropic"}))).await.map_err(err)?;
    let url = link["url"].as_str().unwrap_or_default();
    let parsed = url::Url::parse(url).map_err(|_| fail("the server returned a bad link"))?;
    if !api::is_secure_url(&parsed) {
        return Err(fail("the server returned a bad link"));
    }
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", parsed.as_str()]).spawn().map_err(|e| fail(e.to_string()))?;
    Ok(json!({"opened": true, "expires_in_hours": link["expires_in_hours"], "replaces_existing_key": link["replaces_existing_key"]}))
}

/// Local mode M2: the user's own memories as kept by int3 (newest first).
#[tauri::command]
async fn memory_list(session: State<'_, Session>) -> Result<Value, Value> {
    session.authed(Method::GET, "/launcher/local/memory?limit=200", None).await.map_err(err)
}

/// Delete one memory (`id`) or all of them (`all`). The server audits it (counts only).
#[tauri::command]
async fn memory_delete(session: State<'_, Session>, id: Option<i64>, all: bool) -> Result<Value, Value> {
    let body = if all { json!({"all": true}) } else { json!({"id": id.ok_or_else(|| fail("no memory chosen"))?}) };
    session.authed(Method::POST, "/launcher/local/memory/delete", Some(body)).await.map_err(err)
}

/// Open Nous's download page (a constant: the page cannot choose what is opened). The fallback when the
/// Microsoft Store is blocked; that build is untested with int3.
#[tauri::command]
fn open_hermes_download() -> Result<(), Value> {
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", HERMES_DOWNLOAD]).spawn().map_err(|e| fail(e.to_string()))?;
    Ok(())
}

/// Hermes Desktop's Microsoft Store product page, opened in the Store app (a constant, like the download
/// link). Product id 9PMXK8CZC7KR: winget maps the installed package (NousResearchInc.HermesAgent
/// 2026.7855.419.0) to it in the msstore source, the msstore listing is "Hermes Agent" by Nous Research Inc.,
/// and it is the id in apps.microsoft.com/detail/9PMXK8CZC7KR (docs/PARTNER_GUIDE_HOSTED.md).
const HERMES_STORE: &str = "ms-windows-store://pdp/?ProductId=9PMXK8CZC7KR";

#[tauri::command]
fn open_hermes_store() -> Result<(), Value> {
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", HERMES_STORE]).spawn().map_err(|e| fail(e.to_string()))?;
    Ok(())
}

/// One click: install the Store build of Hermes with winget, hidden, under the detached helper (install.rs):
/// `int3.exe --install-hermes`. Returns at once; the page polls `install_progress`. If a helper is already
/// running (another click, or an install started before int3 was reopened) nothing new starts.
#[tauri::command]
fn install_hermes() -> Result<Value, Value> {
    let dir = data_dir();
    if install::running(&dir) {
        return Ok(json!({"started": false, "running": true}));
    }
    let _ = std::fs::remove_file(dir.join(install::STATE_FILE)); // a finished earlier attempt is not this one
    let exe = std::env::current_exe().map_err(|e| fail(e.to_string()))?;
    let mut cmd = std::process::Command::new(exe);
    cmd.arg(HELPER_ARG).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // its own process group, no console: it outlives the window and is not closed with it
        cmd.creation_flags(0x0000_0008 /* DETACHED_PROCESS */ | 0x0000_0200 /* CREATE_NEW_PROCESS_GROUP */);
    }
    cmd.spawn().map_err(|e| fail(format!("could not start the installer: {e}")))?;
    Ok(json!({"started": true}))
}

/// The install as the page shows it: is a helper running, its step and numbers (progress.rs), the line to
/// show ("1.2 of 2.8 GB (42%) — about 6 min left"), the outcome once winget is done, and the seconds since
/// it started. `orphaned`: a state without an outcome and no helper (it was killed): nothing is installing.
#[tauri::command]
fn install_progress() -> Value {
    let dir = data_dir();
    let running = install::running(&dir);
    match install::read_state(&dir) {
        None => json!({"running": running, "state": null}),
        Some(st) => json!({
            "running": running,
            "orphaned": !running && st.outcome.is_none(),
            "line": progress::describe(&st.view),
            "elapsed": install::unix_now().saturating_sub(st.started),
            "state": st,
        }),
    }
}

/// "Try again" after a stall: stop the running helper and its winget (the whole process tree), then start
/// a fresh one. The Store's own queue may still hold the item; winget picks it up again.
/// Async with the waiting on a blocking thread: a synchronous Tauri command runs on the UI thread, and this
/// one kills a process tree (10 s at most) and then waits up to 5 s for the lock.
#[tauri::command]
async fn install_retry() -> Result<Value, Value> {
    blocking(|| {
        let dir = data_dir();
        if let (true, Some(st)) = (install::running(&dir), install::read_state(&dir)) {
            let _ = cmd::run(std::process::Command::new("taskkill").args(["/PID", &st.pid.to_string(), "/T", "/F"]),
                             std::time::Duration::from_secs(10));
            for _ in 0..50 {
                if !install::running(&dir) {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(100));
            }
        }
        install_hermes()
    })
    .await?
}

/// The Store's own Downloads page, where the user can watch (or pause, or retry) the download.
const STORE_DOWNLOADS: &str = "ms-windows-store://downloadsandupdates";

#[tauri::command]
fn open_store_downloads() -> Result<(), Value> {
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", STORE_DOWNLOADS]).spawn().map_err(|e| fail(e.to_string()))?;
    Ok(())
}

/// The Windows notification when Hermes has been installed (the page asks once, when it sees Hermes appear
/// after an install it was following).
#[tauri::command]
fn notify_hermes_installed(app: tauri::AppHandle) {
    use tauri_plugin_notification::NotificationExt;
    let _ = app.notification().builder().title("Hermes is installed")
        .body("int3 is ready. Open int3 to sign in.").show();
}

pub const HELPER_ARG: &str = "--install-hermes";

/// Is Hermes Desktop installed? No sign-in needed: the "Get Hermes" screen polls this every 3 s before
/// sign-in. detect() runs a PowerShell MSIX query (~1 s), so it runs off the UI thread.
/// Blocking work (external commands, file writes) on a blocking thread: never on the UI thread, never on the
/// async workers the page's other calls need.
async fn blocking<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> Result<T, Value> {
    tauri::async_runtime::spawn_blocking(f).await.map_err(|e| fail(e.to_string()))
}

/// hermes::readiness as the page sees it: found (ready), or installing (the package is there, not usable
/// yet, and why), plus the Windows build check.
async fn readiness_json() -> Result<(Option<hermes::Install>, Value), Value> {
    let (r, build) = blocking(|| (hermes::readiness(), hermes::os_build())).await?;
    let (install, why) = match r {
        hermes::Readiness::Ready(i) => (Some(i), None),
        hermes::Readiness::NotReady(w) => (None, Some(w)),
        hermes::Readiness::Absent => (None, None),
    };
    let v = json!({
        "found": install.is_some(),
        "version": install.as_ref().map(|i| i.version.clone()),
        "installing": why.is_some(),
        "why": why,
        "download": HERMES_DOWNLOAD,
        "os_build": build,
        "os_supported": build.map_or(true, |b| b >= hermes::MSIX_MIN_BUILD),
    });
    Ok((install, v))
}

/// Is Hermes Desktop installed AND ready (hermes::assess)? No sign-in needed: the "Get Hermes" screen polls
/// this every 3 s before sign-in.
#[tauri::command]
async fn hermes_present() -> Result<Value, Value> {
    Ok(readiness_json().await?.1)
}

#[tauri::command]
async fn hermes_status(session: State<'_, Session>) -> Result<Value, Value> {
    let (install, v) = readiness_json().await?;
    let Some(install) = install else { return Ok(v) };
    let compat = session.authed(Method::GET, "/launcher/compat", None).await.map_err(err)?;
    let policy = hermes::policy(&install, &compat);
    let running = blocking(move || hermes::running(&install)).await?;
    Ok(json!({"found": true, "version": v["version"], "policy": policy, "running": running}))
}

/// "Setting up Hermes… (step n of m)": the page shows each launch step as it starts.
fn step(app: &tauri::AppHandle, n: u32, m: u32, what: &str) {
    use tauri::Emitter;
    let _ = app.emit("int3-launch-step", json!({"n": n, "m": m, "what": what}));
}

/// Launch found Hermes gone or not answering: `hermes_missing` makes the page switch to the Get Hermes screen
/// with this reason (and back to the Library once Hermes is ready again), instead of an error line.
fn hermes_missing(absent: bool, why: &str) -> Value {
    if absent {
        json!({"kind": "hermes_missing", "reason": "removed",
               "message": "Hermes was removed from this PC. Install it again to carry on."})
    } else {
        json!({"kind": "hermes_missing", "reason": "not_responding",
               "message": format!("Hermes isn't responding ({why}). int3 carries on by itself once it is ready, or install it again here.")})
    }
}

/// The first launch step: Hermes must be ready (installed AND answering), else `hermes_missing`.
async fn ready_install() -> Result<hermes::Install, Value> {
    match blocking(hermes::readiness).await? {
        hermes::Readiness::Ready(i) => Ok(i),
        hermes::Readiness::NotReady(why) => Err(hermes_missing(false, &why)),
        hermes::Readiness::Absent => Err(hermes_missing(true, "")),
    }
}

/// Launch: refuse early (no Hermes, blocked version, a connections.json we cannot write safely,
/// or a running Hermes the user has not agreed to restart), THEN mint the desktop token, write it
/// into every Hermes userData folder, and start Hermes.
#[tauri::command]
async fn launch(app: tauri::AppHandle, session: State<'_, Session>, restart: bool) -> Result<Value, Value> {
    const M: u32 = 4;
    step(&app, 1, M, "Checking Hermes");
    let install = ready_install().await?;
    step(&app, 2, M, "Checking this Hermes version with int3");
    let compat = session.authed(Method::GET, "/launcher/compat", None).await.map_err(err)?;
    let policy = hermes::policy(&install, &compat);
    if policy.state == "blocked" {
        return Err(fail(policy.message));
    }
    let mut existing = Vec::new();
    for dir in &install.user_data_dirs {
        let text = registry::read(dir).map_err(|e| fail(format!("cannot read {}: {e}", dir.display())))?;
        registry::merge_signout(text.as_deref()).map_err(|e| fail(e.to_string()))?; // readability pre-check only
        existing.push(text);
    }
    let probe = install.clone();
    let running = blocking(move || hermes::running(&probe)).await?;
    if running && !restart {
        return Ok(json!({"needs_restart": true}));
    }

    step(&app, 3, M, "Connecting Hermes to int3");
    let me = session.authed(Method::GET, "/launcher/me", None).await.map_err(err)?;
    let grant = session.authed(Method::POST, "/launcher/launch", None).await.map_err(err)?;
    let id = format!("cb-{}-{}", me["tenant"]["id"].as_str().unwrap_or("t"), me["user"]["id"].as_str().unwrap_or("u"));
    let url = grant["backend"]["url"].as_str().unwrap_or_default().to_string();
    if !url::Url::parse(&url).map_or(false, |u| api::is_secure_url(&u)) {
        return Err(fail("the server returned a backend address that is not https"));
    }
    let entry = registry::our_entry(&id, grant["backend"]["label"].as_str().unwrap_or("int3"), &url,
                                    grant["desktop_token"].as_str().unwrap_or_default());
    for (dir, text) in install.user_data_dirs.iter().zip(existing) {
        let merged = registry::merge_launch(text.as_deref(), entry.clone()).map_err(|e| fail(e.to_string()))?;
        registry::write_atomic(dir, &merged).map_err(|e| fail(format!("cannot write {}: {e}", dir.display())))?;
    }
    step(&app, 4, M, "Starting Hermes");
    blocking(move || {
        if running {
            hermes::stop(&install);
        }
        hermes::start(&install)
    })
    .await?
    .map_err(|e| fail(format!("could not start Hermes: {e}")))?;
    Ok(json!({
        "launched": true,
        "label": grant["backend"]["label"],
        "expires_at": grant["expires_at"],
        "policy": policy,
        "backend_online": session.backend_online(&url).await,
    }))
}

/// Sign out (also how you switch user): revoke this device, remove our entries from Hermes's
/// connections.json (primary falls back to "local"), forget the server and the refresh token.
/// Local mode: apply the server's policy to this PC's own Hermes, report what Hermes's config now
/// says, and only on a good verdict write the brain token and start Hermes (docs/LOCAL_MODE_DESIGN.md).
#[tauri::command]
async fn launch_local(app: tauri::AppHandle, session: State<'_, Session>, restart: bool) -> Result<Value, Value> {
    // Six steps, each shown on the page as it starts. Every external command in them has its own limit
    // (cmd.rs; hermes.rs and local.rs name each one), every blocking step runs on a blocking thread, and any
    // failure ends the launch with a plain message. The brain token is written last, only after a good
    // verdict, so a failed launch never leaves a half-configured Hermes connected.
    const M: u32 = 6;
    step(&app, 1, M, "Checking Hermes");
    let install = ready_install().await?;
    local::set_registry_dirs(install.user_data_dirs.clone()); // the report checks connections.json for Hermes Cloud
    // The local-mode verdict for this build (compat `mode` is local here): blocked refuses before anything changes.
    step(&app, 2, M, "Checking this Hermes version with int3");
    let compat = session.authed(Method::GET, "/launcher/compat", None).await.map_err(err)?;
    let version = hermes::policy(&install, &compat);
    if version.state == "blocked" {
        return Err(fail(version.message));
    }
    let probe = install.clone();
    let running = blocking(move || hermes::running(&probe)).await?;
    if running && !restart {
        return Ok(json!({"needs_restart": true}));
    }
    let policy = session.authed(Method::GET, "/launcher/local/policy", None).await.map_err(err)?;
    let me = session.authed(Method::GET, "/launcher/me", None).await.map_err(err)?;
    // Always, even with no window open: Desktop's agent backend (the gateway) outlives the window and keeps
    // the brain token and config it loaded. Desktop starts a fresh one that reads what we write next. Not
    // confirmed stopped = stop here: nothing written, no token minted.
    step(&app, 3, M, "Stopping Hermes's background process");
    let stopping = install.clone();
    blocking(move || {
        if running {
            hermes::stop(&stopping);
        }
        local::stop_gateway()
    })
    .await?
    .map_err(fail)?;
    step(&app, 4, M, "Applying your company's settings");
    let brains = me["brains"].clone();
    let applied = policy.clone();
    let (workspace, synced) = blocking(move || local::apply(&applied, &brains)).await?.map_err(fail)?;
    if synced {
        return Err(fail(format!(
            "{} is inside a synced folder (OneDrive or similar). int3 keeps the assistant's files out of synced folders.",
            workspace.display()
        )));
    }
    step(&app, 5, M, "Checking the setup with int3");
    let mcp_name = policy["mcp_server_name"].as_str().unwrap_or("int3_brain").to_string();
    let verdict = report_posture(&session, &mcp_name, synced, &install.version).await?;
    if verdict["signed_out"] == true {
        forget_device(&session).await;
        return Err(fail(format!("int3 couldn't set up Hermes safely: {}", join_reasons(&verdict))));
    }
    if verdict["ok"] != true {
        local::set_token(None).map_err(fail)?;
        return Err(fail(format!("int3 couldn't set up Hermes safely: {}", join_reasons(&verdict))));
    }
    step(&app, 6, M, "Starting Hermes");
    let grant = session.authed(Method::POST, "/launcher/local/launch", None).await.map_err(err)?;
    local::set_token(grant["brain_token"].as_str()).map_err(fail)?;
    let starting = install.clone();
    blocking(move || hermes::start(&starting)).await?.map_err(|e| fail(format!("could not start Hermes: {e}")))?;
    start_watch(app, mcp_name, install.version.clone());
    Ok(json!({
        "launched": true,
        "mode": "local",
        "policy": version,
        "workspace": workspace.to_string_lossy(),
        "expires_at": grant["expires_at"],
    }))
}

/// The server signed this device out (it saw a Hermes Cloud agent in Hermes's connections.json, so
/// this PC's Hermes home may be uploaded): forget it here as Sign out does. The brain token leaves
/// .env; the person signs in again (email code, or an invite).
async fn forget_device(session: &Session) {
    session.sign_out().await;
    let _ = local::set_token(None);
    let _ = save_server(None);
}

/// Every posture report carries the Hermes version: the CLI's version line and the installed package's
/// version (what record-build and the server's `unrecorded-versions` key on).
async fn report_posture(session: &Session, mcp_name: &str, synced: bool, package_version: &str) -> Result<Value, Value> {
    let (name, version) = (mcp_name.to_string(), package_version.to_string());
    // `hermes --version` (15 s at most) and the file reads: off the async workers.
    let body = blocking(move || json!({"hermes_version": local::hermes_version(), "package_version": version,
                                       "report": local::report(&name, synced)})).await?;
    session.authed(Method::POST, "/launcher/local/posture", Some(body)).await.map_err(err)
}

fn join_reasons(verdict: &Value) -> String {
    verdict["reasons"].as_array().map(|r| r.iter().filter_map(Value::as_str).collect::<Vec<_>>().join("; ")).unwrap_or_default()
}

/// While the launcher runs, re-report whenever Hermes's config, .env or plugins change, so the brain
/// stops answering soon after the setup is weakened (it checks the latest verdict on every call).
fn start_watch(app: tauri::AppHandle, mcp_name: String, package_version: String) {
    use std::sync::atomic::{AtomicBool, Ordering};
    use tauri::Emitter;
    static RUNNING: AtomicBool = AtomicBool::new(false);
    if RUNNING.swap(true, Ordering::SeqCst) {
        return;
    }
    tauri::async_runtime::spawn(async move {
        // Content, not modification times: a file put back with an older timestamp (a restored backup) is a
        // change too.
        let mut last = local::watched_digest();
        let mut refused = false;
        loop {
            tokio_sleep(15).await;
            let session = app.state::<Session>();
            if !session.has_refresh() {
                break;
            }
            let now = local::watched_digest();
            if now != last {
                last = now;
                let synced = local::prepare_workspace(&local::workspace("int3-workspace")).map(|(_, s)| s).unwrap_or(true);
                if let Ok(verdict) = report_posture(&session, &mcp_name, synced, &package_version).await {
                    if verdict["signed_out"] == true {
                        forget_device(&session).await;
                        let _ = app.emit("int3-signed-out", join_reasons(&verdict)); // the page shows why, now
                        break;
                    }
                    // The brain stops at once on a refused report; the page says why, and says so again
                    // when a later report is good (the brain answers again without a new launch).
                    if verdict["ok"] != true {
                        refused = true;
                        let _ = app.emit("int3-posture-refused", join_reasons(&verdict));
                    } else if refused {
                        refused = false;
                        let _ = app.emit("int3-posture-ok", ());
                    }
                }
            }
        }
        RUNNING.store(false, Ordering::SeqCst);
    });
}

async fn tokio_sleep(secs: u64) {
    let (tx, rx) = std::sync::mpsc::channel::<()>();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_secs(secs));
        let _ = tx.send(());
    });
    let _ = tauri::async_runtime::spawn_blocking(move || rx.recv()).await;
}

/// The updater (update.rs): the configured endpoint, or the local test one; only strictly newer versions.
fn updater(app: &tauri::AppHandle) -> Result<tauri_plugin_updater::Updater, String> {
    use tauri_plugin_updater::UpdaterExt;
    let mut b = app.updater_builder().version_comparator(|current, release| update::is_newer(&current, &release.version));
    if let Some(u) = update::test_endpoint_from_env() {
        b = b.endpoints(vec![u]).map_err(|e| e.to_string())?;
    }
    b.build().map_err(|e| e.to_string())
}

#[tauri::command]
fn app_version(app: tauri::AppHandle) -> String {
    app.package_info().version.to_string()
}

/// Is a newer int3 published? Never an error for the page: a failed check just says so.
#[tauri::command]
async fn check_update(app: tauri::AppHandle) -> Value {
    let current = app.package_info().version.to_string();
    let checked = match updater(&app) {
        Ok(up) => up.check().await.map_err(|e| e.to_string()),
        Err(e) => Err(e),
    };
    match checked {
        Ok(Some(u)) => json!({"available": true, "version": u.version, "current": current}),
        Ok(None) => json!({"available": false, "current": current}),
        Err(e) => json!({"available": false, "current": current, "error": e}),
    }
}

/// "Update int3": check again, download, verify the signature against the built-in key, and run the
/// installer (passive). On Windows the launcher exits there and the installer starts the new version. Any
/// failure is returned and this version keeps running (update::install_flow).
#[tauri::command]
async fn install_update(app: tauri::AppHandle) -> Value {
    use std::sync::{Arc, Mutex};
    let up = match updater(&app) {
        Ok(u) => u,
        Err(e) => return update::install_flow(async { Err(e) }, || async { Ok(()) }).await,
    };
    let slot: Arc<Mutex<Option<tauri_plugin_updater::Update>>> = Arc::new(Mutex::new(None));
    let found = slot.clone();
    let check = async move {
        match up.check().await {
            Ok(Some(u)) => {
                let v = u.version.clone();
                *found.lock().map_err(|e| e.to_string())? = Some(u);
                Ok(Some(v))
            }
            Ok(None) => Ok(None),
            Err(e) => Err(e.to_string()),
        }
    };
    update::install_flow(check, || async move {
        let u = slot.lock().map_err(|e| e.to_string())?.take().ok_or("the update went away")?;
        u.download_and_install(|_, _| {}, || {}).await.map_err(|e| e.to_string())
    })
    .await
}

/// The Review badge (M5): {owner, pending}. A Windows notification when more proposals are waiting than at
/// the last check (review::should_notify). The page polls this every 60 s and on focus.
#[tauri::command]
async fn review_count(app: tauri::AppHandle, session: State<'_, Session>) -> Result<Value, Value> {
    use std::sync::atomic::{AtomicI64, Ordering};
    use tauri_plugin_notification::NotificationExt;
    static LAST_SEEN: AtomicI64 = AtomicI64::new(0);
    let r = session.authed(Method::GET, "/launcher/review/count", None).await.map_err(err)?;
    let pending = r["pending"].as_i64().unwrap_or(0);
    let last = LAST_SEEN.swap(pending, Ordering::SeqCst);
    if r["owner"] == true && review::should_notify(last, pending) {
        let _ = app.notification().builder().title("int3: facts to review").body(review::notice_body(pending)).show();
    }
    Ok(r)
}

#[tauri::command]
async fn review_list(session: State<'_, Session>) -> Result<Value, Value> {
    session.authed(Method::GET, "/launcher/review/proposals", None).await.map_err(err)
}

/// One decision on one proposal: approve, edit (value + condition, then approve) or reject.
#[tauri::command]
async fn review_decide(session: State<'_, Session>, id: String, action: String, value: Option<String>,
                       condition: Option<String>, supersede_anyway: Option<bool>) -> Result<Value, Value> {
    let path = review::decision_path(&id, &action).ok_or_else(|| fail("not a review action"))?;
    let mut body = json!({"supersede_anyway": supersede_anyway.unwrap_or(false)});
    if action == "edit" {
        body["value"] = json!(value.unwrap_or_default());
        body["condition"] = json!(condition);
    }
    session.authed(Method::POST, &path, Some(body)).await.map_err(err)
}

/// Open Hermes's own Providers settings, so the model key or sign-in never passes through int3.
#[tauri::command]
fn open_providers() -> Result<(), Value> {
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", &local::providers_link()]).spawn().map_err(|e| fail(e.to_string()))?;
    Ok(())
}

#[tauri::command]
async fn sign_out(session: State<'_, Session>) -> Result<Value, Value> {
    session.sign_out().await;
    // Local mode: the brain token leaves this PC with the session (the server revoked it already).
    let _ = local::set_token(None);
    let mut cleaned = 0;
    if let Some(install) = blocking(hermes::detect).await? {
        for dir in &install.user_data_dirs {
            let text = registry::read(dir).map_err(|e| fail(e.to_string()))?;
            if let Some(merged) = registry::merge_signout(text.as_deref()).map_err(|e| fail(e.to_string()))? {
                registry::write_atomic(dir, &merged).map_err(|e| fail(e.to_string()))?;
                cleaned += 1;
            }
        }
    }
    save_server(None).map_err(fail)?;
    Ok(json!({"signed_out": true, "registries_cleaned": cleaned}))
}

fn main() {
    // The detached install helper (install.rs): no window, no Tauri; it ends when winget does.
    if std::env::args().nth(1).as_deref() == Some(HELPER_ARG) {
        install::helper(&data_dir(), || hermes::detect().is_some());
        return;
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_notification::init())
        .manage(Session::new(load_server()))
        .invoke_handler(tauri::generate_handler![status, sign_in, email_start, email_verify, email_cancel, me, account, revoke_device, byok_link, hermes_status, hermes_present, open_hermes_download, open_hermes_store, install_hermes, install_progress, install_retry, open_store_downloads, notify_hermes_installed, launch, launch_local, open_providers, memory_list, memory_delete, sign_out, app_version, check_update, install_update, review_count, review_list, review_decide])
        .run(tauri::generate_context!())
        .expect("error while running the int3 launcher");
}

#[cfg(test)]
mod tests {
    use super::{email_first, hermes_missing, load_home, load_server, pick_server, save_server};

    #[test]
    fn launch_without_a_ready_hermes_sends_the_page_to_get_hermes_with_the_reason() {
        let gone = hermes_missing(true, "");
        assert_eq!(gone["kind"], "hermes_missing");
        assert_eq!(gone["reason"], "removed");
        assert!(gone["message"].as_str().unwrap().starts_with("Hermes was removed"));
        let stuck = hermes_missing(false, "it doesn't answer");
        assert_eq!(stuck["kind"], "hermes_missing");
        assert_eq!(stuck["reason"], "not_responding");
        assert!(stuck["message"].as_str().unwrap().starts_with("Hermes isn't responding (it doesn't answer)"));
    }

    /// A launch step that hangs runs on a blocking thread (`blocking`): other work, standing in for the page's
    /// other calls and repaints, carries on meanwhile, and the hung command itself ends as a timeout error.
    #[test]
    fn a_hung_launch_step_is_a_timeout_and_nothing_else_waits_for_it() {
        use std::time::{Duration, Instant};
        tauri::async_runtime::block_on(async {
            let t = Instant::now();
            let hung = tauri::async_runtime::spawn(super::blocking(|| {
                let mut c = std::process::Command::new(if cfg!(windows) { "ping" } else { "sleep" });
                if cfg!(windows) { c.args(["-n", "30", "127.0.0.1"]); } else { c.arg("30"); }
                crate::cmd::run(&mut c, Duration::from_secs(2))
            }));
            // meanwhile: another command answers at once
            let other = tauri::async_runtime::spawn(async { "answered" });
            assert_eq!(other.await.unwrap(), "answered");
            assert!(t.elapsed() < Duration::from_millis(1500), "the other call waited {:?} for the hung step", t.elapsed());
            let r = hung.await.unwrap().unwrap();
            assert_eq!(r.unwrap_err(), crate::cmd::RunError::Timeout(Duration::from_secs(2)));
            assert!(t.elapsed() < Duration::from_secs(10), "the hung step ended after {:?}", t.elapsed());
        });
    }

    #[test]
    fn the_invite_screen_unless_a_known_server_says_email_works() {
        assert!(!email_first(false, false), "no known server: invite");
        assert!(!email_first(false, true));
        assert!(!email_first(true, false), "server known, mail not working: invite");
        assert!(email_first(true, true), "server known and mail works: email first");
    }

    #[test]
    fn email_sign_in_server_precedence_and_only_secure_origins() {
        let some = |s: &str| Some(s.to_string());
        assert_eq!(pick_server(some("http://127.0.0.1:8000"), some("https://a.example"), Some("https://b.example")).as_deref(),
                   Some("http://127.0.0.1:8000"));
        assert_eq!(pick_server(None, some("https://a.example/"), Some("https://b.example")).as_deref(), Some("https://a.example"));
        assert_eq!(pick_server(None, None, Some("https://b.example")).as_deref(), Some("https://b.example"));
        assert_eq!(pick_server(some("http://a.example"), None, None), None, "plain http off loopback");
        assert_eq!(pick_server(some("https://a.example/invite"), None, None), None, "an origin, not a path");
        assert_eq!(pick_server(some("not a url"), some("https://a.example"), None).as_deref(), Some("https://a.example"));
        assert_eq!(pick_server(None, None, None), None);
    }

    #[test]
    fn sign_out_keeps_only_the_last_server_and_nothing_else_is_written() {
        let dir = std::env::temp_dir().join(format!("int3-launcher-test-{}", std::process::id()));
        std::env::set_var("CB_LAUNCHER_DATA_DIR", &dir);
        save_server(Some("https://a.example")).unwrap();
        assert_eq!(load_server().as_deref(), Some("https://a.example"));
        save_server(None).unwrap();
        assert_eq!(load_server(), None);
        assert_eq!(load_home().as_deref(), Some("https://a.example"));
        let on_disk: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(dir.join("launcher.json")).unwrap()).unwrap();
        assert_eq!(on_disk, serde_json::json!({"home": "https://a.example"}), "no code, challenge or token on disk");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
