//! Reading the registrar's pages: where each report is linked from.

use crate::html;
use crate::term::{Season, Term};
use anyhow::{Result, anyhow, bail};
use regex::Regex;
use std::sync::LazyLock;

pub const GRADES_PAGE: &str = "https://registrar.wisc.edu/grade-reports/";
pub const DIR_PAGE: &str = "https://registrar.wisc.edu/curricular-build/";

/// The DIR folder as last seen, used when the registrar page can't be read.
/// It lives on public Box, outside the registrar's bot firewall.
pub const KNOWN_DIR_FOLDER: &str = "https://uwmadison.box.com/s/o2l673on7zwn07fq9u3pb4rvxm8rdtwe";

static YEARS: LazyLock<Regex> = LazyLock::new(|| html::pattern(r"^(\d{4})\D{1,5}(\d{4})$"));
static HREF: LazyLock<Regex> = LazyLock::new(|| html::pattern(r#"href="([^"]+)""#));

/// A grade-distribution report link from the registrar's table.
#[derive(Debug, PartialEq, Eq)]
pub struct GradeLink {
    pub term: Term,
    pub href: String,
}

/// What the grade-reports page's "Course Grade-Distribution Reports" table links to.
/// Rows are "2025 – 2026 | Fall | Spring"; a cell without a link isn't posted yet.
pub fn grade_links(page: &str) -> Result<Vec<GradeLink>> {
    let heading = "Course Grade-Distribution Reports";
    let start = page
        .find(heading)
        .ok_or_else(|| anyhow!("the page has no \"{heading}\" section anymore"))?;
    let section = &page[start..];
    let end = section
        .find("</table>")
        .ok_or_else(|| anyhow!("no table under \"{heading}\""))?;

    let mut links = Vec::new();
    for cells in html::table_rows(&section[..end]) {
        let [year_cell, fall, spring, ..] = cells[..] else {
            bail!(
                "a row of the grade table has {} columns, expected Year | Fall | Spring",
                cells.len()
            );
        };
        let label = html::text(year_cell);
        let years = YEARS
            .captures(&label)
            .ok_or_else(|| anyhow!("unexpected year label {label:?} in the grade table"))?;
        let (first, last): (u16, u16) = (years[1].parse()?, years[2].parse()?);
        if last != first + 1 {
            bail!("unexpected year label {label:?} in the grade table");
        }
        for (cell, season) in [(fall, Season::Fall), (spring, Season::Spring)] {
            if let Some(href) = HREF.captures(cell) {
                links.push(GradeLink {
                    term: Term::new(last, season),
                    href: html::decode_entities(&href[1]),
                });
            }
        }
    }
    if links.is_empty() {
        bail!("the grade table has no report links");
    }
    Ok(links)
}

/// The "DIR Reports" Box folder linked from the curricular-build page.
pub fn dir_folder(page: &str) -> Option<String> {
    html::links(page)
        .into_iter()
        .find(|(_, text)| text == "DIR Reports")
        .map(|(href, _)| href)
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    const GRADES: &str = include_str!("../tests/fixtures/grade-reports.html");
    const CURRICULAR: &str = include_str!("../tests/fixtures/curricular-build.html");

    /// (term code, href) pairs, so a failure prints every link.
    fn pairs(links: &[GradeLink]) -> Vec<(String, String)> {
        links
            .iter()
            .map(|l| (l.term.to_string(), l.href.clone()))
            .collect()
    }

    #[gtest]
    fn reads_every_term_from_the_recorded_grades_page() {
        let links = pairs(&grade_links(GRADES).unwrap());
        expect_that!(links.len(), eq(24));
        expect_that!(
            links[..2],
            elements_are![
                (eq("1262"), ends_with("h17p8z5rcqlrbkg0k2digdqz9q10o5ta")),
                (eq("1264"), ends_with("21zpan3buar6ry40e9voxq69olxcfw7r")),
            ]
        );
        expect_that!(links.last(), some((eq("1154"), anything())));
    }

    #[gtest]
    fn skips_cells_that_are_not_posted_yet() {
        let page = "Course Grade-Distribution Reports<table><tr><td>2026 &#8211; 2027</td><td><a href=\"https://uwmadison.box.com/s/new\">Report</a></td><td></td></tr></table>";
        expect_that!(
            pairs(&grade_links(page).unwrap()),
            elements_are![(eq("1272"), eq("https://uwmadison.box.com/s/new"))]
        );
    }

    #[gtest]
    fn layout_changes_are_errors_not_silence() {
        expect_that!(
            grade_links("<html>moved</html>"),
            err(displays_as(contains_substring(
                "no \"Course Grade-Distribution Reports\""
            )))
        );
        let odd_year = "Course Grade-Distribution Reports<table><tr><td>Fall 2026</td><td></td><td></td></tr></table>";
        expect_that!(
            grade_links(odd_year),
            err(displays_as(contains_substring("unexpected year label")))
        );
    }

    #[gtest]
    fn finds_the_dir_folder() {
        expect_that!(dir_folder(CURRICULAR), some(eq(KNOWN_DIR_FOLDER)));
        expect_that!(dir_folder("<a href=\"x\">Other</a>"), none());
    }
}
