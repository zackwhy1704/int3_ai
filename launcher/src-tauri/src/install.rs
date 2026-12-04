//! One-click Hermes install: the Microsoft Store build of Hermes Desktop (product 9PMXK8CZC7KR, the one int3
//! is validated with) through winget's msstore source, with no window. winget missing or blocked, or a
//! non-zero exit, is a fallback: the caller opens the Store page instead, as before. A timeout, or a success
//! Hermes has not confirmed yet, is Pending: the Store may still be installing, so the caller says so. The launcher keeps polling hermes::detect() either way, so success is judged by
//! Hermes actually being installed, never by winget's word alone.
//!
//! What is logged (install.log in the launcher's data folder): the time, winget's exit code and the first
//! line of its output with this user's profile path and name removed. Nothing else.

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

/// A coarse, user-facing stage for one line of winget output, or None for lines that say nothing new
/// (progress bars, spinners, blank lines).
pub fn stage_of(line: &str) -> Option<&'static str> {
    let l = line.trim().to_ascii_lowercase();
    if l.starts_with("found ") {
        Some("Found Hermes in the Microsoft Store.")
    } else if l.starts_with("downloading") || l.contains("verified installer hash") {
        Some("Downloading Hermes…")
    } else if l.starts_with("starting package install") || l.starts_with("installing") {
        Some("Installing Hermes…")
    } else if l.starts_with("successfully installed") {
        Some("The Store says Hermes is installed. Checking…")
    } else {
        None
    }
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

/// Run winget hidden; `progress` gets each new stage. Blocks until winget exits or the timeout.
pub fn run(mut progress: impl FnMut(&'static str)) -> Outcome {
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
    let mut last: Option<&'static str> = None;
    while let Ok(n) = stdout.read(&mut buf) {
        if n == 0 {
            break;
        }
        all.extend_from_slice(&buf[..n]);
        pending.push_str(&String::from_utf8_lossy(&buf[..n]));
        while let Some(pos) = pending.find(['\r', '\n']) {
            let line: String = pending.drain(..=pos).collect();
            if let Some(s) = stage_of(&line) {
                if last != Some(s) {
                    last = Some(s);
                    progress(s);
                }
            }
        }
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
    fn winget_lines_map_to_a_few_plain_stages() {
        assert_eq!(stage_of("Found Hermes Agent [9PMXK8CZC7KR] Version Unknown"), Some("Found Hermes in the Microsoft Store."));
        assert_eq!(stage_of("Downloading https://example.invalid/x.msixbundle"), Some("Downloading Hermes…"));
        assert_eq!(stage_of("Starting package install..."), Some("Installing Hermes…"));
        assert_eq!(stage_of("Successfully installed"), Some("The Store says Hermes is installed. Checking…"));
        assert_eq!(stage_of("  ██████▒▒▒▒  40%"), None);
        assert_eq!(stage_of("   - "), None);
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
}
