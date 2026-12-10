//! Public Box shared links: what a shared page lists and how to download it.
//!
//! Box pages embed their listing as JSON, so reading it needs no browser.
//! If Box changes that, parsing finds nothing and the caller reports it.

use crate::html;
use crate::term::Term;
use regex::Regex;
use std::sync::LazyLock;

static SHARED: LazyLock<Regex> = LazyLock::new(|| {
    html::pattern(r"^https?://([a-z0-9-]+)\.(?:app\.)?box\.com/s/([A-Za-z0-9]+)/?$")
});
static ITEM: LazyLock<Regex> =
    LazyLock::new(|| html::pattern(r#""typedID":"(f_\d+)".*?"name":"([^"]+)""#));
// Not \b: summer DIRs are named like "2026 Final Summer DIR_1266.pdf".
static TERM_CODE: LazyLock<Regex> =
    LazyLock::new(|| html::pattern(r"(?:^|[^0-9])(1\d\d\d)(?:[^0-9]|$)"));

/// A `https://<org>.box.com/s/<name>` link, to a file or a folder.
#[derive(Debug, PartialEq, Eq)]
pub struct SharedLink {
    org: String,
    name: String,
}

impl SharedLink {
    pub fn parse(url: &str) -> Option<Self> {
        let c = SHARED.captures(url)?;
        Some(SharedLink {
            org: c[1].to_string(),
            name: c[2].to_string(),
        })
    }

    /// Direct download of one file in this share (the file itself or one in the folder).
    pub fn download_url(&self, file: &BoxFile) -> String {
        format!(
            "https://{}.app.box.com/index.php?rm=box_download_shared_file&shared_name={}&file_id={}",
            self.org, self.name, file.id
        )
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct BoxFile {
    pub id: String,
    pub name: String,
}

/// Files listed on a shared page: every file in a folder, or the one file of a file share.
pub fn files(page: &str) -> Vec<BoxFile> {
    ITEM.captures_iter(page)
        .map(|c| BoxFile {
            id: c[1].to_string(),
            name: c[2].to_string(),
        })
        .collect()
}

/// The term of a final DIR in the DIR folder, from names like
/// "Fall 2026 (1272) Final DIR.pdf" and "2026 Final Summer DIR_1266.pdf".
/// None for other files (DIR calls, missing-instructor lists).
pub fn final_dir_term(name: &str) -> Option<Term> {
    let is_pdf = std::path::Path::new(name)
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("pdf"));
    let name_lower = name.to_lowercase();
    if !is_pdf || !(name_lower.contains("final dir") || name_lower.contains("final summer dir")) {
        return None;
    }
    TERM_CODE.captures(name).and_then(|c| Term::parse(&c[1]))
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    const FOLDER: &str = include_str!("../tests/fixtures/box-dir-folder.html");
    const FILE: &str = include_str!("../tests/fixtures/box-file-1264-grades.html");

    #[gtest]
    fn parses_shared_links() {
        let link =
            SharedLink::parse("https://uwmadison.app.box.com/s/mimn0wq5o24y5nca4lx9lxsedci43lje")
                .unwrap();
        expect_that!(
            link.download_url(&BoxFile {
                id: "f_1".into(),
                name: String::new()
            }),
            eq(
                "https://uwmadison.app.box.com/index.php?rm=box_download_shared_file&shared_name=mimn0wq5o24y5nca4lx9lxsedci43lje&file_id=f_1"
            )
        );
        expect_that!(
            SharedLink::parse("https://uwmadison.box.com/s/abc123"),
            some(anything())
        );
        expect_that!(
            SharedLink::parse("https://uwmadison.box.com/v/curricularbuild"),
            none()
        );
        expect_that!(
            SharedLink::parse("https://evil.example/s/abc?x=uwmadison.box.com/s/a"),
            none()
        );
    }

    #[gtest]
    fn lists_the_recorded_dir_folder() {
        let names: Vec<String> = files(FOLDER).into_iter().map(|f| f.name).collect();
        expect_that!(
            names,
            unordered_elements_are![
                eq("Fall 2026 (1272) Final DIR.pdf"),
                eq("Missing Principal Instructor 1272.pdf"),
                eq("Active Sections with Zero Enrollment 1272.pdf"),
                eq("Fall 2026 (1272) DIR Call .pdf"),
                eq("2026 Final Summer DIR_1266.pdf"),
            ]
        );
    }

    #[gtest]
    fn reads_the_recorded_file_share() {
        let found: Vec<(String, String)> =
            files(FILE).into_iter().map(|f| (f.id, f.name)).collect();
        expect_that!(
            found,
            elements_are![(
                eq("f_2353122863346"),
                eq("report-gradedistribution-2025-2026spring.pdf")
            )]
        );
    }

    #[gtest]
    fn picks_only_final_dirs() {
        let terms: Vec<String> = files(FOLDER)
            .iter()
            .filter_map(|f| final_dir_term(&f.name))
            .map(|t| t.to_string())
            .collect();
        expect_that!(terms, elements_are![eq("1272"), eq("1266")]);
    }
}
