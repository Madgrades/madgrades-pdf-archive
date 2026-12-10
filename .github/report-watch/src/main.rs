//! Weekly report watch for the Madgrades PDF archive.
//!
//! Downloads any fall or spring grade-distribution report, or final DIR of any term, that
//! UW-Madison has published but `grades/` and `dir/` don't have yet, and lists
//! anything a person needs to look at. It never guesses: an unexpected page,
//! file or missing report becomes a problem, and the workflow turns problems
//! into an issue that pings a maintainer.
//!
//! Usage: report-watch [--root DIR] [--summary FILE]
//! Writes `added` and `problems` counts to $GITHUB_OUTPUT when it's set.
//! REPORT_WATCH_TODAY=YYYY-MM-DD pretends it's another day, for testing.

mod box_share;
mod html;
mod registrar;
mod summary;
mod term;
mod watch;

use anyhow::{Context, Result, anyhow, bail};
use std::{env, fs, io::Write as _, path::PathBuf, time::SystemTime};
use term::Date;

fn main() -> Result<()> {
    let mut root = PathBuf::from(".");
    let mut summary_path = None;
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        let value = args
            .next()
            .with_context(|| format!("{arg} needs a value"))?;
        match arg.as_str() {
            "--root" => root = value.into(),
            "--summary" => summary_path = Some(PathBuf::from(value)),
            _ => bail!("unknown argument {arg}"),
        }
    }

    let outcome = watch::Watch::new(root).run(today()?);
    let markdown = outcome.markdown();
    eprintln!("{markdown}");
    if let Some(path) = summary_path {
        fs::write(&path, &markdown).with_context(|| format!("writing {}", path.display()))?;
    }
    if let Ok(path) = env::var("GITHUB_OUTPUT") {
        let mut out = fs::OpenOptions::new()
            .append(true)
            .open(&path)
            .context("opening $GITHUB_OUTPUT")?;
        writeln!(
            out,
            "added={}\nproblems={}",
            outcome.added.len(),
            outcome.problems.len()
        )?;
    }
    Ok(())
}

fn today() -> Result<Date> {
    if let Ok(s) = env::var("REPORT_WATCH_TODAY") {
        return Date::parse(&s)
            .ok_or_else(|| anyhow!("REPORT_WATCH_TODAY must be YYYY-MM-DD, got {s:?}"));
    }
    let secs = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs();
    Date::from_unix_days(i64::try_from(secs / 86_400)?).ok_or_else(|| anyhow!("clock out of range"))
}
