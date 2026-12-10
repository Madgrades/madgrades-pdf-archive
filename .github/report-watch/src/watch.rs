//! One run: fetch the pages, download what's new, note what's overdue.
//! All network and filesystem access lives here; parsing is in the other modules.

use crate::box_share::{self, SharedLink};
use crate::registrar::{self, GradeLink};
use crate::summary::Outcome;
use crate::term::{self, Date, Kind, Season, Term};
use anyhow::{Context, Result, anyhow, bail};
use std::fs;
use std::io::Read;
use std::path::PathBuf;
use std::time::Duration;

const USER_AGENT: &str = "Mozilla/5.0 (compatible; madgrades-report-watch; +https://github.com/Madgrades/madgrades-pdf-archive)";
const MIN_PDF_BYTES: usize = 300_000;
const MAX_PDF_BYTES: u64 = 200_000_000;

pub struct Watch {
    http: ureq::Agent,
    root: PathBuf,
    outcome: Outcome,
}

impl Watch {
    pub fn new(root: PathBuf) -> Self {
        let http = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(120))
            .user_agent(USER_AGENT)
            .build();
        Watch {
            http,
            root,
            outcome: Outcome::default(),
        }
    }

    pub fn run(mut self, today: Date) -> Outcome {
        if let Err(e) = self.grades() {
            self.outcome.problems.push(format!("Grade reports: {e:#}"));
        }
        if let Err(e) = self.dirs() {
            self.outcome.problems.push(format!("DIR reports: {e:#}"));
        }
        self.overdue(today);
        self.outcome
    }

    fn grades(&mut self) -> Result<()> {
        let page = self.page(registrar::GRADES_PAGE)?;
        let links = registrar::grade_links(&page).with_context(|| registrar::GRADES_PAGE)?;
        let latest = self.latest(Kind::Grades)?;
        self.outcome.log.push(format!(
            "grades: {} links on the page, newest archived {}",
            links.len(),
            describe(latest)
        ));
        for GradeLink { term, href } in links.into_iter().filter(|l| Some(l.term) > latest) {
            if let Err(e) = self.add_grades(term, &href) {
                self.outcome
                    .problems
                    .push(format!("`{}` from {href}: {e:#}", Kind::Grades.path(term)));
            }
        }
        Ok(())
    }

    fn add_grades(&mut self, term: Term, href: &str) -> Result<()> {
        let share = SharedLink::parse(href)
            .ok_or_else(|| anyhow!("not a Box share link, so it needs a look"))?;
        let page = self.page(href)?;
        let [file] = &box_share::files(&page)[..] else {
            bail!(
                "the Box page doesn't list exactly one file (a folder, a login wall, or Box changed its page)"
            );
        };
        // Box names these like "report-gradedistribution-2025-2026spring.pdf"; a
        // mismatch means the table and the file disagree, so a person should look.
        let name = file.name.to_lowercase();
        let other_season = if term.season() == Season::Fall {
            "spring"
        } else {
            "fall"
        };
        if name.contains(other_season) {
            bail!(
                "the table says {:?} but Box names the file \"{}\"",
                term.season(),
                file.name
            );
        }
        let bytes = self.pdf(&share.download_url(file))?;
        self.save(Kind::Grades, term, &bytes, href)
    }

    fn dirs(&mut self) -> Result<()> {
        let folder = match self.page(registrar::DIR_PAGE) {
            Ok(page) => registrar::dir_folder(&page).ok_or_else(|| {
                anyhow!(
                    "{} has no \"DIR Reports\" link anymore",
                    registrar::DIR_PAGE
                )
            })?,
            Err(e) => {
                self.outcome.problems.push(format!(
                    "DIR page: {e:#}. Checked the last known DIR folder instead."
                ));
                registrar::KNOWN_DIR_FOLDER.to_string()
            }
        };
        let share = SharedLink::parse(&folder)
            .ok_or_else(|| anyhow!("the DIR link {folder} isn't a Box share anymore"))?;
        let files = box_share::files(&self.page(&folder)?);
        if files.is_empty() {
            bail!("the DIR folder {folder} lists no files (Box may have changed its page)");
        }
        let latest = self.latest(Kind::Dir)?;
        self.outcome.log.push(format!(
            "dir: {} files in {folder}, newest archived {}",
            files.len(),
            describe(latest)
        ));
        // Any final DIR not archived yet, not only one newer than the newest: the
        // summer DIR comes out after the next fall's.
        for file in &files {
            let Some(term) = box_share::final_dir_term(&file.name)
                .filter(|t| !self.root.join(Kind::Dir.path(*t)).exists())
            else {
                continue;
            };
            let saved = self
                .pdf(&share.download_url(file))
                .and_then(|bytes| self.save(Kind::Dir, term, &bytes, &folder));
            if let Err(e) = saved {
                self.outcome.problems.push(format!(
                    "`{}` (\"{}\"): {e:#}",
                    Kind::Dir.path(term),
                    file.name
                ));
            }
        }
        Ok(())
    }

    fn overdue(&mut self, today: Date) {
        for (kind, term) in term::expected_by(today) {
            let path = kind.path(term);
            if !self.root.join(&path).exists() {
                self.outcome.problems.push(format!(
                    "`{path}` should be published by now, but it wasn't found."
                ));
            }
        }
    }

    /// Fetch an HTML page. registrar.wisc.edu is behind an AWS firewall that
    /// sometimes answers automated requests with a challenge instead of the page.
    fn page(&self, url: &str) -> Result<String> {
        let resp = self
            .http
            .get(url)
            .call()
            .with_context(|| format!("fetching {url}"))?;
        if resp.header("x-amzn-waf-action").is_some() || resp.status() != 200 {
            bail!(
                "{url} answered with a bot challenge (HTTP {}) instead of the page. Open it in a browser and add any new report by hand",
                resp.status()
            );
        }
        let body = resp.into_string()?;
        if body.trim().is_empty() {
            bail!("{url} returned an empty page");
        }
        Ok(body)
    }

    fn pdf(&self, url: &str) -> Result<Vec<u8>> {
        let resp = self.http.get(url).call().context("downloading")?;
        let mut bytes = Vec::new();
        resp.into_reader()
            .take(MAX_PDF_BYTES)
            .read_to_end(&mut bytes)?;
        check_pdf(&bytes)?;
        Ok(bytes)
    }

    /// Newest term archived for a kind, from the file names in grades/ or dir/.
    fn latest(&self, kind: Kind) -> Result<Option<Term>> {
        let dir = self.root.join(kind.dir_name());
        let mut newest = None;
        for entry in fs::read_dir(&dir).with_context(|| format!("reading {}", dir.display()))? {
            let name = entry?.file_name();
            newest = newest.max(name.to_str().and_then(|n| kind.term_of_file(n)));
        }
        Ok(newest)
    }

    fn save(&mut self, kind: Kind, term: Term, bytes: &[u8], source: &str) -> Result<()> {
        let path = kind.path(term);
        fs::write(self.root.join(&path), bytes).with_context(|| format!("writing {path}"))?;
        self.outcome
            .log
            .push(format!("added {path} ({} bytes)", bytes.len()));
        self.outcome.added.push((path, source.to_string()));
        Ok(())
    }
}

fn describe(latest: Option<Term>) -> String {
    latest.map_or_else(|| "none".to_string(), |t| t.to_string())
}

/// A real report starts with the PDF magic bytes and is hundreds of KB or more;
/// anything else is an error page, a login wall or a truncated download.
pub fn check_pdf(bytes: &[u8]) -> Result<()> {
    if !bytes.starts_with(b"%PDF-") {
        bail!("the download isn't a PDF");
    }
    if bytes.len() < MIN_PDF_BYTES {
        bail!(
            "the download is only {} bytes, too small for a full report",
            bytes.len()
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    #[gtest]
    fn accepts_only_full_pdfs() {
        let mut pdf = b"%PDF-1.6\n".to_vec();
        pdf.resize(MIN_PDF_BYTES, b' ');
        expect_that!(check_pdf(&pdf), ok(anything()));
        expect_that!(
            check_pdf(b"<html>sign in</html>"),
            err(displays_as(contains_substring("isn't a PDF")))
        );
        expect_that!(
            check_pdf(b"%PDF-1.6 tiny"),
            err(displays_as(contains_substring("too small")))
        );
    }
}
