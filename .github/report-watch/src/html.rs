//! Just enough HTML handling for the registrar's pages: links, table cells, text.

use regex::Regex;
use std::sync::LazyLock;

/// Compile a literal pattern. Every pattern in this crate is exercised by tests.
#[expect(
    clippy::expect_used,
    reason = "literal patterns, each covered by a test"
)]
pub fn pattern(p: &str) -> Regex {
    Regex::new(p).expect("valid regex literal")
}

static TAG: LazyLock<Regex> = LazyLock::new(|| pattern(r"<[^>]+>"));
static NUMERIC_ENTITY: LazyLock<Regex> = LazyLock::new(|| pattern(r"&#(\d+);"));
static LINK: LazyLock<Regex> =
    LazyLock::new(|| pattern(r#"(?s)<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>"#));
static ROW: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?s)<tr[^>]*>(.*?)</tr>"));
static CELL: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?s)<td[^>]*>(.*?)</td>"));

/// Replace the entities WordPress emits (`&#8211;`, `&amp;`, `&nbsp;`).
pub fn decode_entities(s: &str) -> String {
    let s = NUMERIC_ENTITY.replace_all(s, |c: &regex::Captures| {
        c[1].parse()
            .ok()
            .and_then(char::from_u32)
            .map(String::from)
            .unwrap_or_default()
    });
    s.replace("&amp;", "&").replace("&nbsp;", " ")
}

/// Visible text of an HTML fragment, whitespace collapsed.
pub fn text(fragment: &str) -> String {
    let decoded = decode_entities(&TAG.replace_all(fragment, " "));
    decoded.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Every link as (href, visible text).
pub fn links(html: &str) -> Vec<(String, String)> {
    LINK.captures_iter(html)
        .map(|c| (decode_entities(&c[1]), text(&c[2])))
        .collect()
}

/// Table rows as lists of raw cell HTML (header rows have no `<td>` and are skipped).
pub fn table_rows(table: &str) -> Vec<Vec<&str>> {
    ROW.captures_iter(table)
        .filter_map(|row| row.get(1))
        .map(|row| {
            CELL.captures_iter(row.as_str())
                .filter_map(|c| c.get(1))
                .map(|m| m.as_str())
                .collect::<Vec<_>>()
        })
        .filter(|cells| !cells.is_empty())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    #[gtest]
    fn decodes_wordpress_entities() {
        expect_that!(text("2025 &#8211; 2026"), eq("2025 – 2026"));
        expect_that!(text("<b>DIR Reports</b>&nbsp;"), eq("DIR Reports"));
        expect_that!(decode_entities("a&#038;b &amp; c"), eq("a&b & c"));
    }

    #[gtest]
    fn finds_links_and_cells() {
        let html = r#"<table><tr><th>Year</th></tr><tr><td>2025</td><td><a href="x?a=1&amp;b=2">Report</a></td></tr></table>"#;
        expect_that!(links(html), elements_are![(eq("x?a=1&b=2"), eq("Report"))]);
        expect_that!(
            table_rows(html),
            elements_are![elements_are![eq(&"2025"), contains_substring("Report")]]
        );
    }
}
