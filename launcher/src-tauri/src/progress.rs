//! What the Get Hermes screen shows while winget installs Hermes from the Microsoft Store: a step, the
//! numbers winget gives, a smoothed time estimate and a stall flag. Pure (times are passed in) so it is unit
//! tested; install.rs feeds it winget's output and writes `view()` to the state file the page polls.
//!
//! Where the numbers come from: winget's own progress lines only. The Store's install queue
//! (Windows.ApplicationModel.Store.Preview.InstallControl.AppInstallManager) would give bytes directly, but
//! Microsoft's documentation restricts it: "Access to this API is protected by a private capability that is
//! restricted to apps that are developed by Microsoft." (learn.microsoft.com, AppInstallManager, Remarks.) So
//! int3 does not call it. winget, a Microsoft app, does, and prints the result: for a Store install usually a
//! percentage bar (`██████▒▒▒▒  42%`), sometimes sizes (`1.20 GB / 2.80 GB`), sometimes nothing for a while.

use serde::{Deserialize, Serialize};

/// The checklist on the page. Ready is not here: only hermes::detect() says Hermes is installed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Step {
    Starting,
    Found,
    Downloading,
    Installing,
}

/// One progress reading from a line of winget output.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Reading {
    /// 0..=100
    pub percent: f64,
    /// (done, total) when winget printed sizes
    pub bytes: Option<(u64, u64)>,
}

/// Remove terminal escape sequences (ESC [ ... letter, ESC ] ... BEL) winget may write while redrawing.
pub fn strip_ansi(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut it = s.chars().peekable();
    while let Some(c) = it.next() {
        if c != '\u{1b}' {
            out.push(c);
            continue;
        }
        match it.peek() {
            Some('[') => {
                it.next();
                for d in it.by_ref() {
                    if d.is_ascii_alphabetic() || d == '~' {
                        break;
                    }
                }
            }
            Some(']') => {
                it.next();
                for d in it.by_ref() {
                    if d == '\u{7}' {
                        break;
                    }
                }
            }
            _ => {}
        }
    }
    out
}

fn unit(u: &str) -> Option<f64> {
    match u.to_ascii_uppercase().as_str() {
        "B" | "BYTES" => Some(1.0),
        "KB" | "KIB" => Some(1024.0),
        "MB" | "MIB" => Some(1024.0 * 1024.0),
        "GB" | "GIB" => Some(1024.0 * 1024.0 * 1024.0),
        "TB" | "TIB" => Some(1024.0f64.powi(4)),
        _ => None,
    }
}

fn number_before(s: &str) -> Option<f64> {
    let t = s.trim_end();
    let start = t.rfind(|c: char| !(c.is_ascii_digit() || c == '.' || c == ',')).map_or(0, |i| i + 1);
    t[start..].replace(',', ".").parse().ok()
}

/// "1.20 GB / 2.80 GB" anywhere in the line.
fn parse_bytes(l: &str) -> Option<(u64, u64)> {
    let (left, right) = l.split_once(" / ")?;
    let lw: Vec<&str> = left.split_whitespace().collect();
    let rw: Vec<&str> = right.split_whitespace().collect();
    let (ln, lu) = (lw.get(lw.len().checked_sub(2)?)?, lw.last()?);
    let (rn, ru) = (rw.first()?, rw.get(1)?);
    let done = ln.replace(',', ".").parse::<f64>().ok()? * unit(lu)?;
    let total = rn.replace(',', ".").parse::<f64>().ok()? * unit(ru)?;
    (total > 0.0 && done <= total * 1.001).then_some((done as u64, total as u64))
}

/// A progress reading, or None for a line that carries none (stage text, spinners, blanks).
pub fn parse(line: &str) -> Option<Reading> {
    let l = strip_ansi(line);
    if let Some((done, total)) = parse_bytes(&l) {
        return Some(Reading { percent: (done as f64 / total as f64 * 100.0).min(100.0), bytes: Some((done, total)) });
    }
    let pos = l.rfind('%')?;
    let p = number_before(&l[..pos])?;
    (0.0..=100.0).contains(&p).then_some(Reading { percent: p, bytes: None })
}

/// A stage line of winget's msstore install, by its plain text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stage {
    Found,
    /// "Starting package acquisition": the Store licence. Its own bar reaches 100% in seconds; not the download.
    Acquiring,
    /// "Starting package install" (Store: download + install, one bar) or "Downloading <url>"
    Transfer,
    /// "Successfully installed": winget's word; detect() still decides.
    Succeeded,
}

pub fn stage(line: &str) -> Option<Stage> {
    let l = strip_ansi(line).trim().to_ascii_lowercase();
    if l.starts_with("found ") {
        Some(Stage::Found)
    } else if l.starts_with("starting package acquisition") {
        Some(Stage::Acquiring)
    } else if l.starts_with("starting package install") || l.starts_with("downloading") || l.starts_with("installing") {
        Some(Stage::Transfer)
    } else if l.starts_with("successfully installed") {
        Some(Stage::Succeeded)
    } else {
        None
    }
}

/// Smoothing for the rate: each new rate sample (at least RATE_EVERY apart) moves the estimate this much.
const ALPHA: f64 = 0.3;
const RATE_EVERY: f64 = 2.0;
/// No estimate before this much progress time: the first seconds of a Store download are not its pace.
pub const ETA_AFTER: f64 = 30.0;
/// No new bytes or percent for this long while downloading: "The download seems stuck".
pub const STALL_AFTER: f64 = 120.0;

#[derive(Debug, Default)]
pub struct Tracker {
    step: Option<Step>,
    acquiring: bool,
    reading: Option<Reading>,
    first_progress: Option<f64>,
    last_advance: Option<f64>,
    rate_at: Option<(f64, f64)>, // (t, fraction) of the last rate sample
    rate: Option<f64>,           // fraction per second, smoothed
    transfer_since: Option<f64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct View {
    pub step: Step,
    pub percent: Option<f64>,
    pub bytes_done: Option<u64>,
    pub bytes_total: Option<u64>,
    pub eta_secs: Option<u64>,
    pub stalled: bool,
    /// downloading for a while and winget has given no number at all (the Store does not always report)
    pub no_numbers: bool,
}

impl Tracker {
    pub fn new() -> Self {
        Tracker { step: Some(Step::Starting), ..Default::default() }
    }

    fn advance_to(&mut self, s: Step) {
        if self.step.map_or(true, |cur| s > cur) {
            self.step = Some(s);
        }
    }

    /// Feed one line of winget output seen at time `t` (seconds from any fixed start).
    pub fn line(&mut self, t: f64, line: &str) {
        match stage(line) {
            Some(Stage::Found) => self.advance_to(Step::Found),
            Some(Stage::Acquiring) => {
                self.advance_to(Step::Found);
                self.acquiring = true;
            }
            Some(Stage::Transfer) => {
                self.acquiring = false;
                self.advance_to(Step::Downloading);
                self.transfer_since.get_or_insert(t);
            }
            Some(Stage::Succeeded) => self.advance_to(Step::Installing),
            None => {}
        }
        if self.acquiring || self.step < Some(Step::Downloading) {
            return; // the licence bar, or a bar before the transfer started: not the download
        }
        if let Some(r) = parse(line) {
            self.reading_at(t, r);
        }
    }

    fn reading_at(&mut self, t: f64, r: Reading) {
        let frac = r.percent / 100.0;
        let prev = self.reading.map_or(-1.0, |p| p.percent / 100.0);
        let more_bytes = match (r.bytes, self.reading.and_then(|p| p.bytes)) {
            (Some((d, _)), Some((pd, _))) => d > pd,
            _ => false,
        };
        if frac > prev || more_bytes || self.reading.is_none() {
            self.last_advance = Some(t);
        }
        self.first_progress.get_or_insert(t);
        match self.rate_at {
            None => self.rate_at = Some((t, frac)),
            Some((t0, f0)) if t - t0 >= RATE_EVERY => {
                let inst = ((frac - f0) / (t - t0)).max(0.0);
                self.rate = Some(match self.rate {
                    None => inst,
                    Some(r0) => ALPHA * inst + (1.0 - ALPHA) * r0,
                });
                self.rate_at = Some((t, frac));
            }
            _ => {}
        }
        self.reading = Some(r);
        if r.percent >= 100.0 {
            self.advance_to(Step::Installing);
        }
    }

    /// winget exited 0: the Store has done its part; installing until detect() sees Hermes.
    pub fn winget_succeeded(&mut self) {
        self.advance_to(Step::Installing);
    }

    pub fn view(&self, t: f64) -> View {
        let step = self.step.unwrap_or(Step::Starting);
        let downloading = step == Step::Downloading;
        let eta_secs = match (self.first_progress, self.rate, self.reading) {
            (Some(t0), Some(rate), Some(r)) if downloading && t - t0 >= ETA_AFTER && rate > 0.0 => {
                Some(((1.0 - r.percent / 100.0).max(0.0) / rate).round() as u64)
            }
            _ => None,
        };
        let stalled = downloading && self.last_advance.map_or(false, |a| t - a >= STALL_AFTER);
        let no_numbers = downloading && self.reading.is_none() && self.transfer_since.map_or(false, |s| t - s >= STALL_AFTER);
        View {
            step,
            percent: self.reading.map(|r| (r.percent * 10.0).round() / 10.0),
            bytes_done: self.reading.and_then(|r| r.bytes).map(|b| b.0),
            bytes_total: self.reading.and_then(|r| r.bytes).map(|b| b.1),
            eta_secs: if stalled { None } else { eta_secs },
            stalled,
            no_numbers,
        }
    }
}

/// "1.2 of 2.8 GB (43%) — about 6 min left", "43% — about 6 min left", "43%". The page shows this line.
pub fn describe(v: &View) -> String {
    let gb = |b: u64| b as f64 / (1024.0 * 1024.0 * 1024.0);
    let mut s = match (v.bytes_done, v.bytes_total, v.percent) {
        (Some(d), Some(t), Some(p)) => format!("{:.1} of {:.1} GB ({}%)", gb(d), gb(t), p.floor() as u64),
        (_, _, Some(p)) => format!("{}%", p.floor() as u64),
        _ => String::new(),
    };
    if let Some(e) = v.eta_secs {
        let left = if e < 60 { "less than a minute left".to_string() } else { format!("about {} min left", (e + 30) / 60) };
        s = if s.is_empty() { left } else { format!("{s} — {left}") };
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    const GB: u64 = 1024 * 1024 * 1024;

    #[test]
    fn percentage_bars_and_sizes_are_read_and_noise_is_not() {
        assert_eq!(parse("  ██████████▒▒▒▒▒▒▒▒▒▒  42%").unwrap(), Reading { percent: 42.0, bytes: None });
        assert_eq!(parse("\r  ███▒▒  7%  ").unwrap().percent, 7.0);
        assert_eq!(parse("\u{1b}[2K\u{1b}[0G  █████  99.5%").unwrap().percent, 99.5);
        let r = parse("  ██████▒▒▒▒  1.20 GB / 2.80 GB").unwrap();
        assert_eq!(r.bytes, Some(((1.2 * GB as f64) as u64, (2.8 * GB as f64) as u64)));
        assert!((r.percent - 42.857).abs() < 0.01);
        assert_eq!(parse("  ██  512 KB / 2.00 MB").unwrap().bytes, Some((512 * 1024, 2 * 1024 * 1024)));
        for noise in ["Found Hermes Agent [9PMXK8CZC7KR] Version Unknown", "   - ", "   \\ ", "", "Starting package install...",
                      "  ██  250%", "50 / 100", "Download 1.0 XB / 2.0 XB"] {
            assert_eq!(parse(noise), None, "{noise:?}");
        }
    }

    #[test]
    fn stage_lines_map_to_the_checklist_and_the_licence_bar_is_not_the_download() {
        let mut k = Tracker::new();
        assert_eq!(k.view(0.0).step, Step::Starting);
        k.line(1.0, "Found Hermes Agent [9PMXK8CZC7KR] Version Unknown");
        assert_eq!(k.view(1.0).step, Step::Found);
        k.line(2.0, "Starting package acquisition...");
        k.line(3.0, "  ██████████████████████████████  100%"); // the licence: must not look like a finished download
        assert_eq!(k.view(3.0).step, Step::Found);
        assert_eq!(k.view(3.0).percent, None);
        k.line(4.0, "Starting package install...");
        assert_eq!(k.view(4.0).step, Step::Downloading);
        k.line(5.0, "  ███▒▒▒▒▒▒▒  12%");
        assert_eq!(k.view(5.0).percent, Some(12.0));
        k.line(6.0, "  ██████████  100%");
        assert_eq!(k.view(6.0).step, Step::Installing);
        k.line(7.0, "Found something else later"); // never backwards
        assert_eq!(k.view(7.0).step, Step::Installing);
        let mut w = Tracker::new();
        w.line(1.0, "Starting package install...");
        w.winget_succeeded();
        assert_eq!(w.view(2.0).step, Step::Installing);
        let mut s = Tracker::new();
        s.line(1.0, "Successfully installed");
        assert_eq!(s.view(1.0).step, Step::Installing);
    }

    fn downloading() -> Tracker {
        let mut k = Tracker::new();
        k.line(0.0, "Starting package install...");
        k
    }

    #[test]
    fn the_estimate_comes_from_the_smoothed_rate_and_only_after_30_s() {
        let mut k = downloading();
        // 1% every 2 s = 0.5%/s: the rest of the way from p% takes (100-p)*2 s
        for i in 0..=14 {
            k.line(2.0 * i as f64, &format!("  ██  {}%", i));
        }
        assert_eq!(k.view(28.0).eta_secs, None, "not before 30 s of progress");
        k.line(30.0, "  ██  15%");
        let eta = k.view(30.0).eta_secs.unwrap();
        assert!((165..=175).contains(&eta), "{eta}");
        // a burst does not swing it: one fast sample moves the estimate only by ALPHA
        k.line(32.0, "  ██  25%");
        let after = k.view(32.0).eta_secs.unwrap();
        let unsmoothed = (75.0 / 5.0) as u64; // 10%/2 s would say 15 s
        assert!(after > 2 * unsmoothed, "smoothed {after} vs raw {unsmoothed}");
        assert!(after < eta);
    }

    #[test]
    fn redraws_faster_than_the_rate_window_do_not_count_as_samples() {
        let mut k = downloading();
        k.line(0.0, "  ██  0%");
        for i in 1..=10 {
            k.line(0.1 * i as f64, "  ██  1%"); // ten redraws inside 1 s
        }
        assert_eq!(k.rate, None);
        k.line(2.0, "  ██  2%");
        assert!((k.rate.unwrap() - 0.01).abs() < 1e-9); // 2% over 2 s
    }

    #[test]
    fn no_new_bytes_or_percent_for_120_s_is_a_stall_that_clears_when_progress_resumes() {
        let mut k = downloading();
        k.line(10.0, "  ██  1.00 GB / 2.80 GB");
        k.line(100.0, "  ██  1.00 GB / 2.80 GB"); // redrawn, no new bytes
        assert!(!k.view(129.0).stalled);
        assert!(k.view(130.0).stalled);
        assert_eq!(k.view(130.0).eta_secs, None, "no estimate while stuck");
        k.line(131.0, "  ██  1.01 GB / 2.80 GB");
        assert!(!k.view(131.0).stalled);
        // percent-only bars: the same rule
        let mut p = downloading();
        p.line(5.0, "  ██  30%");
        assert!(p.view(124.0).stalled == false && p.view(125.0).stalled);
        // never a stall outside the download (installing can be silent for minutes)
        p.line(126.0, "  ██  100%");
        assert!(!p.view(1000.0).stalled);
    }

    #[test]
    fn no_numbers_at_all_is_reported_as_such_not_as_a_stall() {
        let k = downloading();
        let v = k.view(119.0);
        assert!(!v.no_numbers && !v.stalled);
        let v = k.view(120.0);
        assert!(v.no_numbers && !v.stalled);
    }

    #[test]
    fn the_line_on_the_page() {
        let v = |p, d, t, e| View { step: Step::Downloading, percent: p, bytes_done: d, bytes_total: t, eta_secs: e,
                                    stalled: false, no_numbers: false };
        assert_eq!(describe(&v(Some(42.9), Some(GB + GB / 5), Some(2 * GB + 4 * GB / 5), Some(361))), "1.2 of 2.8 GB (42%) — about 6 min left");
        assert_eq!(describe(&v(Some(42.0), None, None, Some(45))), "42% — less than a minute left");
        assert_eq!(describe(&v(Some(42.0), None, None, None)), "42%");
        assert_eq!(describe(&v(None, None, None, None)), "");
    }
}
