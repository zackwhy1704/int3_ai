//! Every external command the launcher waits for goes through `run`: hidden window, no stdin, output read on
//! side threads, and a hard timeout after which the command and everything it started are killed
//! (`taskkill /T /F`). A command that hangs (a Hermes CLI call on a half-installed package, seen on
//! 2026-12-13) therefore ends as a plain error instead of leaving Launch waiting forever.

use std::io::Read;
use std::process::{Command, Output, Stdio};
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[derive(Debug, PartialEq)]
pub enum RunError {
    /// The command could not be started (not found, access denied …).
    Spawn(String),
    /// Still running after the timeout; it has been killed.
    Timeout(Duration),
}

impl std::fmt::Display for RunError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            RunError::Spawn(e) => write!(f, "could not start it ({e})"),
            RunError::Timeout(d) => write!(f, "no answer within {} s", d.as_secs()),
        }
    }
}

pub fn hidden(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    cmd
}

/// Kill a process and its children (best effort).
pub fn kill_tree(pid: u32) {
    #[cfg(windows)]
    {
        let _ = hidden(Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("kill").args(["-9", &pid.to_string()]).status();
    }
}

/// Run `cmd` to completion or until `timeout`, whichever comes first.
pub fn run(cmd: &mut Command, timeout: Duration) -> Result<Output, RunError> {
    hidden(cmd).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| RunError::Spawn(e.kind().to_string()))?;
    let mut out = child.stdout.take().expect("piped");
    let mut err = child.stderr.take().expect("piped");
    // Readers on their own threads: a full pipe must not stall the child, and a child that hangs must not
    // stall us (they end when the pipes close, i.e. when the process tree is gone).
    let r_out = std::thread::spawn(move || {
        let mut v = Vec::new();
        let _ = out.read_to_end(&mut v);
        v
    });
    let r_err = std::thread::spawn(move || {
        let mut v = Vec::new();
        let _ = err.read_to_end(&mut v);
        v
    });
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s,
            Ok(None) if started.elapsed() >= timeout => {
                kill_tree(child.id());
                let _ = child.kill();
                let _ = child.wait();
                // The readers end once the tree is gone; don't wait for them if a grandchild kept a pipe.
                return Err(RunError::Timeout(timeout));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(50)),
            Err(e) => return Err(RunError::Spawn(e.kind().to_string())),
        }
    };
    Ok(Output { status, stdout: r_out.join().unwrap_or_default(), stderr: r_err.join().unwrap_or_default() })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A command that would run for ~30 s.
    fn hangs() -> Command {
        if cfg!(windows) {
            let mut c = Command::new("ping");
            c.args(["-n", "30", "127.0.0.1"]);
            c
        } else {
            let mut c = Command::new("sleep");
            c.arg("30");
            c
        }
    }

    #[test]
    fn a_command_that_hangs_ends_as_a_timeout_and_is_killed() {
        let t = Instant::now();
        let mut c = hangs();
        let r = run(&mut c, Duration::from_millis(800));
        assert_eq!(r.unwrap_err(), RunError::Timeout(Duration::from_millis(800)));
        assert!(t.elapsed() < Duration::from_secs(8), "returned after {:?}", t.elapsed());
    }

    #[test]
    fn a_quick_command_returns_its_output() {
        let mut c = if cfg!(windows) {
            let mut c = Command::new("cmd");
            c.args(["/C", "echo hello"]);
            c
        } else {
            let mut c = Command::new("echo");
            c.arg("hello");
            c
        };
        let o = run(&mut c, Duration::from_secs(20)).unwrap();
        assert!(o.status.success());
        assert!(String::from_utf8_lossy(&o.stdout).contains("hello"));
    }

    #[test]
    fn a_missing_command_is_a_spawn_error_not_a_hang() {
        let r = run(&mut Command::new("int3-no-such-command-xyz"), Duration::from_secs(5));
        assert!(matches!(r, Err(RunError::Spawn(_))));
    }
}
