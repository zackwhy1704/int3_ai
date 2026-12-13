//! One-click Hermes install: the Microsoft Store build of Hermes Desktop (product 9PMXK8CZC7KR, the one int3
//! is validated with) through winget's msstore source, with no window. winget missing or blocked, or a
//! non-zero exit, is a fallback: the caller opens the Store page instead, as before. A timeout, or a success
//! Hermes has not confirmed yet, is Pending: the Store may still be installing, so the caller says so. The launcher keeps polling hermes::detect() either way, so success is judged by
//! Hermes actually being installed, never by winget's word alone.
//!
//! What is logged (install.log in the launcher's data folder): the time, winget's exit code and the first
//! line of its output with this user's profile path and name removed. Nothing else.
//!
//! winget runs under a small detached helper (`int3.exe --install-hermes`, `helper()`), not under the window:
//! it holds `install.lock` open exclusively while it lives and writes `install-state.json` (the step, the
//! numbers, the estimate, the stall flag: progress.rs) every 2 s. The page polls that file. A reopened int3
//! finds the lock held and follows the running install instead of starting a second winget, and closing the
//! window does not stop the install.

use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub const STORE_ID: &str = "9PMXK8CZC7KR";

/// The exact command, as specified: Store source, both agreements accepted up front, silent.
pub const WINGET_ARGS: [&str; 8] = [
    "install", "--id", STORE_ID, "-s", "msstore",
    "--accept-package-agreements", "--accept-source-agreements", "--silent",
];

fn hidden(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    cmd
}

/// How long winget gets. The package is 2.8 GB (a first install took about 19 min on the test PC). Past
/// this winget is stopped, but the Store's own install queue carries on without it, so the result is
/// Pending, not a failure.
const TIMEOUT: Duration = Duration::from_secs(20 * 60);

#[derive(Debug, PartialEq)]
pub enum Outcome {
    /// winget exited 0 (and, after confirm(), Hermes is really installed).
    Installed,
    /// winget ran and failed: exit code and first line, already cleaned. The caller opens the Store page.
    Failed { code: Option<i32>, first: String },
    /// No answer yet, but the Store may still be installing in the background: winget timed out, or it
    /// said success and Hermes has not appeared yet. The caller keeps polling detect() and says so.
    Pending(&'static str),
    /// winget could not be started at all (not installed, or blocked from running).
    Unavailable(String),
}

/// The first line of output that carries words (not a spinner or progress bar), cleaned for the log.
pub fn first_line(output: &str, profile: &str, user: &str) -> String {
    output
        .split(['\r', '\n'])
        .map(str::trim)
        .find(|l| l.chars().any(char::is_alphabetic))
        .map(|l| clean(l, profile, user))
        .unwrap_or_default()
}

/// No paths with user names in the log: the profile path and the user name are replaced, case-insensitively,
/// and the result is capped.
pub fn clean(line: &str, profile: &str, user: &str) -> String {
    let mut out = line.to_string();
    for (needle, with) in [(profile, "%USERPROFILE%"), (user, "%USERNAME%")] {
        if needle.len() < 2 {
            continue;
        }
        let lower = out.to_lowercase();
        let n = needle.to_lowercase();
        let mut rebuilt = String::new();
        let mut i = 0;
        while let Some(pos) = lower[i..].find(&n) {
            rebuilt.push_str(&out[i..i + pos]);
            rebuilt.push_str(with);
            i += pos + n.len();
        }
        rebuilt.push_str(&out[i..]);
        out = rebuilt;
    }
    out.chars().take(200).collect()
}

/// Run winget hidden; `line` gets every line of its output (progress.rs makes sense of them), including each
/// redraw of a progress bar. Blocks until winget exits or the timeout.
pub fn run(mut line: impl FnMut(&str)) -> Outcome {
    let mut cmd = Command::new("winget");
    hidden(cmd.args(WINGET_ARGS).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()));
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return Outcome::Unavailable(e.kind().to_string()),
    };
    let mut stdout = child.stdout.take().expect("piped");
    let mut stderr = child.stderr.take().expect("piped");
    let err_reader = std::thread::spawn(move || {
        let mut s = Vec::new();
        let _ = stderr.read_to_end(&mut s);
        s
    });
    // Read stdout in chunks (winget redraws progress with \r), on this thread, with a watchdog for the timeout.
    let pid = child.id();
    let started = Instant::now();
    let done = Arc::new(AtomicBool::new(false));
    let seen = done.clone();
    let watchdog = std::thread::spawn(move || {
        while started.elapsed() < TIMEOUT {
            std::thread::sleep(Duration::from_secs(1));
            if seen.load(Ordering::SeqCst) {
                return false;
            }
        }
        let _ = hidden(Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"])).status();
        true
    });
    let mut all = Vec::new();
    let mut buf = [0u8; 4096];
    let mut pending = String::new();
    while let Ok(n) = stdout.read(&mut buf) {
        if n == 0 {
            break;
        }
        if all.len() < 64 * 1024 {
            all.extend_from_slice(&buf[..n]); // enough for the first line; a long bar redraw must not grow this
        }
        pending.push_str(&String::from_utf8_lossy(&buf[..n]));
        while let Some(pos) = pending.find(['\r', '\n']) {
            let l: String = pending.drain(..=pos).collect();
            line(&l);
        }
    }
    if !pending.is_empty() {
        line(&pending);
    }
    let status = child.wait();
    done.store(true, Ordering::SeqCst);
    let timed_out = watchdog.join().unwrap_or(false);
    all.extend_from_slice(&err_reader.join().unwrap_or_default());
    let profile = std::env::var("USERPROFILE").unwrap_or_default();
    let user = std::env::var("USERNAME").unwrap_or_default();
    let first = first_line(&String::from_utf8_lossy(&all), &profile, &user);
    if timed_out {
        return Outcome::Pending("winget timed out");
    }
    match status {
        Ok(s) if s.success() => Outcome::Installed,
        Ok(s) => Outcome::Failed { code: s.code(), first },
        Err(e) => Outcome::Failed { code: None, first: e.kind().to_string() },
    }
}

/// winget's exit 0 is not enough. Seen on this PC (2026-12-04, winget v1.29.380), just after Hermes was
/// uninstalled: the Store's install queue failed the item with 0x80240024 (WU_E_NO_UPDATE) after 11 s, yet
/// winget printed "Successfully installed" and exited 0. So a success stands only if Hermes is then actually
/// installed (`found`, i.e. hermes::detect()) within `tries` checks `wait` apart. Otherwise it is Pending: the
/// Store may still be working on it (seen: a queued item finishing minutes later), so the caller keeps
/// polling detect() and says so rather than implying failure.
pub fn confirm(outcome: Outcome, mut found: impl FnMut() -> bool, tries: u32, wait: Duration) -> Outcome {
    if outcome != Outcome::Installed {
        return outcome;
    }
    for i in 0..tries {
        if found() {
            return Outcome::Installed;
        }
        if i + 1 < tries {
            std::thread::sleep(wait);
        }
    }
    Outcome::Pending("winget reported success but Hermes is not installed yet")
}

/// One line per attempt: `<unix time> winget exit=<code|none|unavailable> first=<cleaned first line>`.
pub fn log_line(now_secs: u64, outcome: &Outcome) -> String {
    match outcome {
        Outcome::Installed => format!("{now_secs} winget exit=0\n"),
        Outcome::Failed { code, first } => {
            let c = code.map(|c| format!("0x{:08X}", c as u32)).unwrap_or_else(|| "none".into());
            format!("{now_secs} winget exit={c} first={first}\n")
        }
        Outcome::Unavailable(why) => format!("{now_secs} winget exit=unavailable first={why}\n"),
        Outcome::Pending(why) => format!("{now_secs} winget exit=pending first={why}\n"),
    }
}

// ── the detached helper and its state file ──────────────────────────────────────────────────────────────────

pub const STATE_FILE: &str = "install-state.json";
pub const LOCK_FILE: &str = "install.lock";
/// The helper rewrites the state this often (the page polls at the same pace), also when winget is silent,
/// so the estimate and the stall check move on with the clock.
pub const TICK: Duration = Duration::from_secs(2);

/// What the page reads. `outcome` stays None while winget runs.
#[derive(Debug, Clone, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct State {
    pub pid: u32,
    /// unix seconds
    pub started: u64,
    pub updated: u64,
    pub view: crate::progress::View,
    /// installed | pending | failed | unavailable
    pub outcome: Option<String>,
}

pub fn unix_now() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// Write the state atomically (temp file + rename), so the page never reads half a file.
pub fn write_state(dir: &std::path::Path, st: &State) -> std::io::Result<()> {
    std::fs::create_dir_all(dir)?;
    let tmp = dir.join(format!("{STATE_FILE}.tmp"));
    std::fs::write(&tmp, serde_json::to_vec(st).map_err(std::io::Error::other)?)?;
    std::fs::rename(tmp, dir.join(STATE_FILE))
}

pub fn read_state(dir: &std::path::Path) -> Option<State> {
    serde_json::from_slice(&std::fs::read(dir.join(STATE_FILE)).ok()?).ok()
}

/// Open the lock file exclusively (no sharing): only one helper at a time, and while it lives nobody else can
/// open it. Released by the OS when the helper exits, however it exits, so a crash never leaves it "running".
fn open_exclusive(path: &std::path::Path) -> std::io::Result<std::fs::File> {
    let mut o = std::fs::OpenOptions::new();
    o.read(true).write(true).create(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        o.share_mode(0);
    }
    o.open(path)
}

/// Is a helper installing right now? (Its exclusive lock is held: the open fails with a sharing violation.)
pub fn running(dir: &std::path::Path) -> bool {
    match open_exclusive(&dir.join(LOCK_FILE)) {
        Ok(_) => false,
        Err(e) => e.raw_os_error() == Some(32), // ERROR_SHARING_VIOLATION
    }
}

fn outcome_word(o: &Outcome) -> &'static str {
    match o {
        Outcome::Installed => "installed",
        Outcome::Pending(_) => "pending",
        Outcome::Failed { .. } => "failed",
        Outcome::Unavailable(_) => "unavailable",
    }
}

/// The helper's whole life (`int3.exe --install-hermes`): take the lock, run winget, keep the state file
/// current, then record the outcome and the install.log line. `found` is hermes::detect().is_some().
/// Returns at once if another helper holds the lock.
pub fn helper(dir: &std::path::Path, found: impl FnMut() -> bool) {
    helper_with(dir, |l| run(l), found, TICK)
}

/// helper() with winget replaced (tests): `winget` gets the line callback and returns the outcome.
pub fn helper_with(dir: &std::path::Path, winget: impl FnOnce(&mut dyn FnMut(&str)) -> Outcome,
                   found: impl FnMut() -> bool, tick: Duration) {
    use std::sync::Mutex;
    let _ = std::fs::create_dir_all(dir);
    let Ok(_lock) = open_exclusive(&dir.join(LOCK_FILE)) else { return };
    let t0 = Instant::now();
    let started = unix_now();
    let tracker = Arc::new(Mutex::new(crate::progress::Tracker::new()));
    let snapshot = {
        let tracker = tracker.clone();
        move |outcome: Option<String>| State {
            pid: std::process::id(),
            started,
            updated: unix_now(),
            view: tracker.lock().map(|k| k.view(t0.elapsed().as_secs_f64())).unwrap_or_else(|p| p.into_inner().view(0.0)),
            outcome,
        }
    };
    let _ = write_state(dir, &snapshot(None));
    let done = Arc::new(AtomicBool::new(false));
    let ticker = {
        let (done, dir, snapshot) = (done.clone(), dir.to_path_buf(), snapshot.clone());
        std::thread::spawn(move || {
            while !done.load(Ordering::SeqCst) {
                let _ = write_state(&dir, &snapshot(None));
                let until = Instant::now() + tick;
                while Instant::now() < until && !done.load(Ordering::SeqCst) {
                    std::thread::sleep(Duration::from_millis(50));
                }
            }
        })
    };
    let feed = tracker.clone();
    let mut on_line = move |l: &str| {
        if let Ok(mut k) = feed.lock() {
            k.line(t0.elapsed().as_secs_f64(), l);
        }
    };
    let outcome = winget(&mut on_line);
    if outcome == Outcome::Installed {
        if let Ok(mut k) = tracker.lock() {
            k.winget_succeeded();
        }
    }
    // ~90 s: detect() itself takes about a second.
    let outcome = confirm(outcome, found, if tick < Duration::from_secs(1) { 3 } else { 45 }, Duration::from_millis(if tick < Duration::from_secs(1) { 1 } else { 1000 }));
    done.store(true, Ordering::SeqCst);
    let _ = ticker.join();
    let _ = write_state(dir, &snapshot(Some(outcome_word(&outcome).to_string())));
    let _ = (|| {
        use std::io::Write;
        std::fs::OpenOptions::new().create(true).append(true).open(dir.join("install.log"))?
            .write_all(log_line(unix_now(), &outcome).as_bytes())
    })();
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_command_is_the_store_build_with_agreements_accepted_and_silent() {
        assert_eq!(&WINGET_ARGS[..5], &["install", "--id", "9PMXK8CZC7KR", "-s", "msstore"]);
        for flag in ["--accept-package-agreements", "--accept-source-agreements", "--silent"] {
            assert!(WINGET_ARGS.contains(&flag), "{flag}");
        }
    }

    #[test]
    fn the_log_never_holds_the_profile_path_or_user_name() {
        let out = "\r   - \r   \\ \rThe file C:\\Users\\Jane Doe\\AppData\\x could not be read by jane doe\r\nmore";
        let first = first_line(out, r"C:\Users\Jane Doe", "Jane Doe");
        assert_eq!(first, r"The file %USERPROFILE%\AppData\x could not be read by %USERNAME%");
        let line = log_line(1, &Outcome::Failed { code: Some(-1978335212), first });
        assert!(line.starts_with("1 winget exit=0x8A150014 first=The file %USERPROFILE%"), "{line}");
        assert!(!line.to_lowercase().contains("jane"));
    }

    #[test]
    fn a_winget_success_stands_only_once_hermes_is_really_installed() {
        let ms = Duration::from_millis(1);
        let mut calls = 0;
        assert_eq!(confirm(Outcome::Installed, || { calls += 1; calls == 3 }, 5, ms), Outcome::Installed);
        assert_eq!(calls, 3);
        // not there yet is NOT a failure: the Store may still be installing, so the caller keeps polling
        let never = confirm(Outcome::Installed, || false, 3, ms);
        assert_eq!(never, Outcome::Pending("winget reported success but Hermes is not installed yet"));
        assert_eq!(log_line(1, &never), "1 winget exit=pending first=winget reported success but Hermes is not installed yet\n");
        assert_eq!(log_line(2, &Outcome::Pending("winget timed out")), "2 winget exit=pending first=winget timed out\n");
        // a failure is passed through untouched, without checking
        let failed = Outcome::Failed { code: Some(1), first: "x".into() };
        assert_eq!(confirm(Outcome::Failed { code: Some(1), first: "x".into() }, || panic!("not called"), 3, ms), failed);
    }

    #[test]
    fn a_long_first_line_is_capped() {
        assert_eq!(clean(&"x".repeat(500), "", "").chars().count(), 200);
    }

    fn scratch(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("int3-install-test-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        d
    }

    #[test]
    fn the_helper_writes_progress_while_winget_runs_then_the_outcome_and_one_log_line() {
        use crate::progress::Step;
        let dir = scratch("helper");
        let seen = std::sync::Mutex::new(Vec::new());
        let d2 = dir.clone();
        helper_with(&dir, |line| {
            for l in ["Found Hermes Agent [9PMXK8CZC7KR] Version Unknown\r\n", "Starting package acquisition...\r\n",
                      "  ██████████  100%\r", "Starting package install...\r\n", "  ███▒▒▒▒▒▒▒  30%\r"] {
                line(l);
            }
            std::thread::sleep(Duration::from_millis(150)); // the ticker writes meanwhile
            let mid = read_state(&d2).expect("state while running");
            assert!(running(&d2) || cfg!(not(windows)), "the lock is held while winget runs");
            seen.lock().unwrap().push(mid);
            line("  ██████████  100%\r");
            Outcome::Installed
        }, || true, Duration::from_millis(20));
        let mid = seen.lock().unwrap().pop().unwrap();
        assert_eq!(mid.outcome, None);
        assert_eq!(mid.view.step, Step::Downloading);
        assert_eq!(mid.view.percent, Some(30.0));
        assert_eq!(mid.pid, std::process::id());
        let end = read_state(&dir).unwrap();
        assert_eq!(end.outcome.as_deref(), Some("installed"));
        assert_eq!(end.view.step, Step::Installing); // Ready is the page's call (detect)
        assert!(!running(&dir), "the lock is released when the helper ends");
        let log = std::fs::read_to_string(dir.join("install.log")).unwrap();
        assert_eq!(log.lines().count(), 1);
        assert!(log.trim_end().ends_with("winget exit=0"), "{log}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(windows)]
    #[test]
    fn a_second_helper_while_one_runs_does_nothing_no_second_winget() {
        let dir = scratch("second");
        let d2 = dir.clone();
        let mut second_ran = false;
        helper_with(&dir, |_line| {
            assert!(running(&d2));
            helper_with(&d2, |_| { second_ran = true; Outcome::Installed }, || true, Duration::from_millis(20));
            Outcome::Pending("winget timed out")
        }, || true, Duration::from_millis(20));
        assert!(!second_ran, "the second helper must not start winget");
        assert_eq!(read_state(&dir).unwrap().outcome.as_deref(), Some("pending"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_failed_winget_and_an_unconfirmed_success_are_recorded_as_such() {
        let dir = scratch("failed");
        helper_with(&dir, |_| Outcome::Failed { code: Some(1), first: "x".into() }, || panic!("not checked"), Duration::from_millis(20));
        assert_eq!(read_state(&dir).unwrap().outcome.as_deref(), Some("failed"));
        helper_with(&dir, |_| Outcome::Installed, || false, Duration::from_millis(20));
        assert_eq!(read_state(&dir).unwrap().outcome.as_deref(), Some("pending"));
        assert_eq!(std::fs::read_to_string(dir.join("install.log")).unwrap().lines().count(), 2);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
