//! The outcome of a run, written as Markdown for the PR body or alert issue.

use std::fmt::Write as _;

#[derive(Debug, Default)]
pub struct Outcome {
    /// (repo path, source URL) of each report added.
    pub added: Vec<(String, String)>,
    /// Anything a person should look at. Any entry opens or bumps the alert issue.
    pub problems: Vec<String>,
    pub log: Vec<String>,
}

impl Outcome {
    pub fn markdown(&self) -> String {
        let mut s = String::new();
        if !self.added.is_empty() {
            s.push_str("**Added:**\n");
            for (path, source) in &self.added {
                let _ = writeln!(s, "- `{path}` from {source}");
            }
            s.push('\n');
        }
        if !self.problems.is_empty() {
            s.push_str("**Needs a human:**\n");
            for p in &self.problems {
                let _ = writeln!(s, "- {p}");
            }
            s.push('\n');
        }
        if self.added.is_empty() && self.problems.is_empty() {
            s.push_str("No new reports, and nothing is overdue.\n\n");
        }
        s.push_str("<details><summary>Log</summary>\n\n");
        for line in &self.log {
            let _ = writeln!(s, "- {line}");
        }
        s.push_str("\n</details>\n");
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    #[gtest]
    fn lists_additions_and_problems() {
        let outcome = Outcome {
            added: vec![("dir/1272-dir.pdf".into(), "https://box".into())],
            problems: vec!["grades/1272-grades.pdf is overdue".into()],
            log: vec!["read 12 rows".into()],
        };
        let md = outcome.markdown();
        expect_that!(
            md,
            contains_substring("- `dir/1272-dir.pdf` from https://box")
        );
        expect_that!(
            md,
            contains_substring("**Needs a human:**\n- grades/1272-grades.pdf is overdue")
        );
        expect_that!(md, not(contains_substring("nothing is overdue")));
    }

    #[gtest]
    fn says_when_nothing_happened() {
        expect_that!(Outcome::default().markdown(), starts_with("No new reports"));
    }
}
