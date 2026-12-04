//! Launcher self-update (Tauri updater plugin). The endpoint is the `latest.json` asset of the newest GitHub
//! release of this repo (tauri.conf.json `plugins.updater`); every installer it names must carry a signature
//! made with int3's updater key, checked against the public key built into this launcher. A missing, bad or
//! mismatched signature, a failed download or an older version is refused, and this version keeps running.
//!
//! On Windows a good update runs the NSIS installer in passive mode and the launcher exits; the installer
//! starts the new version.
//!
//! Test hook (debug builds only; not compiled into a release): CB_LAUNCHER_UPDATE_URL replaces the endpoint,
//! only for an https URL on this PC (127.0.0.1 or localhost). It cannot weaken the signature check, which
//! always uses the built-in public key.

use semver::Version;
use serde_json::{json, Value};
use std::future::Future;

/// Only a strictly newer version is an update: never the same one, never a downgrade (a stale or replayed
/// latest.json). Pre-release versions order by semver (0.2.2-test is newer than 0.2.1, older than 0.2.2).
pub fn is_newer(current: &Version, remote: &Version) -> bool {
    remote > current
}

/// The same comparison on strings; anything that is not a version is never newer (tests the comparator).
#[cfg(test)]
pub fn newer_str(current: &str, remote: &str) -> bool {
    match (Version::parse(current.trim()), Version::parse(remote.trim().trim_start_matches('v'))) {
        (Ok(c), Ok(r)) => is_newer(&c, &r),
        _ => false,
    }
}

/// The test endpoint from CB_LAUNCHER_UPDATE_URL. Debug builds only: in a release build the variable is
/// never read (the code is not compiled in), so a shipped launcher always uses tauri.conf.json's endpoint.
pub fn test_endpoint_from_env() -> Option<url::Url> {
    #[cfg(debug_assertions)]
    {
        test_endpoint(std::env::var("CB_LAUNCHER_UPDATE_URL").ok().as_deref())
    }
    #[cfg(not(debug_assertions))]
    {
        None
    }
}

/// An https URL on this PC, else None.
#[cfg(any(debug_assertions, test))]
pub fn test_endpoint(raw: Option<&str>) -> Option<url::Url> {
    let u = url::Url::parse(raw?.trim()).ok()?;
    let local = matches!(u.host_str(), Some("127.0.0.1") | Some("localhost"));
    (u.scheme() == "https" && local).then_some(u)
}

/// Check, then install. `check` gives the newer version or None; `install` downloads, verifies the signature
/// and runs the installer (on Windows the process exits inside it when that works). Any error comes back as
/// a message and nothing on this PC changes: this version keeps working.
pub async fn install_flow<CF, IF, IFut>(check: CF, install: IF) -> Value
where
    CF: Future<Output = Result<Option<String>, String>>,
    IF: FnOnce() -> IFut,
    IFut: Future<Output = Result<(), String>>,
{
    match check.await {
        Err(e) => json!({"installed": false,
                         "error": format!("int3 couldn't check for an update ({e}). This version keeps working.")}),
        Ok(None) => json!({"installed": false, "latest": true}),
        Ok(Some(v)) => match install().await {
            Ok(()) => json!({"installed": true, "version": v}),
            Err(e) => json!({"installed": false, "version": v,
                             "error": format!("int3 couldn't install {v} ({e}). This version keeps working; try again later.")}),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_strictly_newer_version_is_an_update() {
        assert!(newer_str("0.2.0", "0.2.1"));
        assert!(newer_str("0.2.1", "0.2.2-test"));
        assert!(newer_str("0.2.1", "v0.3.0"));
        assert!(!newer_str("0.2.1", "0.2.1"), "the same version");
        assert!(!newer_str("0.2.1", "0.2.0"), "a downgrade");
        assert!(!newer_str("0.2.2", "0.2.2-test"), "a pre-release of the installed version");
        assert!(!newer_str("0.2.1", "latest"), "not a version");
        assert!(!newer_str("0.2.1", ""));
        assert!(!newer_str("garbage", "0.2.1"));
    }

    #[test]
    fn the_test_endpoint_is_https_on_this_pc_only() {
        assert!(test_endpoint(Some("https://127.0.0.1:8443/latest.json")).is_some());
        assert!(test_endpoint(Some("https://localhost:8443/latest.json")).is_some());
        assert!(test_endpoint(Some("http://127.0.0.1:8443/latest.json")).is_none(), "plain http");
        assert!(test_endpoint(Some("https://example.com/latest.json")).is_none(), "not this PC");
        assert!(test_endpoint(Some("https://127.0.0.1.example.com/latest.json")).is_none());
        assert!(test_endpoint(None).is_none());
    }

    #[test]
    fn the_update_url_hook_exists_only_in_debug_builds() {
        // `cargo test --release` (how the suite runs) proves the release side, `cargo test` the debug side.
        std::env::set_var("CB_LAUNCHER_UPDATE_URL", "https://127.0.0.1:8443/latest.json");
        let got = test_endpoint_from_env();
        std::env::remove_var("CB_LAUNCHER_UPDATE_URL");
        assert_eq!(got.is_some(), cfg!(debug_assertions), "release builds must ignore CB_LAUNCHER_UPDATE_URL");
    }

    #[test]
    fn a_refused_or_failed_update_leaves_this_version_working() {
        let run = |check: Result<Option<String>, String>, install: Result<(), String>| {
            let mut installer_ran = false;
            let v = tauri::async_runtime::block_on(install_flow(async { check }, || {
                installer_ran = true;
                async { install }
            }));
            (v, installer_ran)
        };
        // the signature does not match int3's key: refused before anything is installed
        let (v, ran) = run(Ok(Some("0.2.2".into())), Err("the signature verification failed".into()));
        assert_eq!(v["installed"], false);
        assert!(ran);
        let msg = v["error"].as_str().unwrap();
        assert!(msg.contains("couldn't install 0.2.2") && msg.contains("This version keeps working"), "{msg}");
        // the endpoint is unreachable: no installer is even tried
        let (v, ran) = run(Err("error sending request".into()), Ok(()));
        assert_eq!(v["installed"], false);
        assert!(!ran);
        assert!(v["error"].as_str().unwrap().contains("This version keeps working"));
        // nothing newer: nothing to install
        let (v, ran) = run(Ok(None), Ok(()));
        assert_eq!(v, json!({"installed": false, "latest": true}));
        assert!(!ran);
        // a good update
        let (v, _) = run(Ok(Some("0.2.2".into())), Ok(()));
        assert_eq!(v, json!({"installed": true, "version": "0.2.2"}));
    }
}
