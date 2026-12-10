//! UW-Madison term codes, report kinds, and when each report is due.

use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Season {
    Fall,
    Spring,
    Summer,
}

/// A term code, e.g. 1272 for Fall 2026. Grade reports are fall and spring
/// only; summer terms (ending in 6) have a final DIR.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Term(u32);

impl Term {
    /// The term of an academic year, named by the calendar year it ends in:
    /// 2026-2027 has Fall 2026 (1272), Spring 2027 (1274) and Summer 2027 (1276).
    pub fn new(academic_year_end: u16, season: Season) -> Self {
        let base = (u32::from(academic_year_end) - 1900) * 10;
        Term(
            base + match season {
                Season::Fall => 2,
                Season::Spring => 4,
                Season::Summer => 6,
            },
        )
    }

    /// Parse a code like "1272". Rejects malformed codes.
    pub fn parse(code: &str) -> Option<Self> {
        let n: u32 = code.parse().ok()?;
        ((1000..10_000).contains(&n) && matches!(n % 10, 2 | 4 | 6)).then_some(Term(n))
    }

    pub fn season(self) -> Season {
        match self.0 % 10 {
            2 => Season::Fall,
            4 => Season::Spring,
            _ => Season::Summer,
        }
    }
}

impl fmt::Display for Term {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Grades,
    Dir,
}

impl Kind {
    pub fn dir_name(self) -> &'static str {
        match self {
            Kind::Grades => "grades",
            Kind::Dir => "dir",
        }
    }

    /// Repo-relative path of a report, e.g. "dir/1272-dir.pdf".
    pub fn path(self, term: Term) -> String {
        format!("{0}/{term}-{0}.pdf", self.dir_name())
    }

    /// The term in an archived file name like "1272-dir.pdf".
    pub fn term_of_file(self, file_name: &str) -> Option<Term> {
        let code = file_name.strip_suffix(&format!("-{}.pdf", self.dir_name()))?;
        Term::parse(code)
    }
}

/// A calendar date. Only used to decide what should be published by now.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Date {
    pub year: u16,
    pub month: u8,
    pub day: u8,
}

impl Date {
    pub fn parse(s: &str) -> Option<Self> {
        let mut parts = s.splitn(3, '-');
        let date = Date {
            year: parts.next()?.parse().ok()?,
            month: parts.next()?.parse().ok()?,
            day: parts.next()?.parse().ok()?,
        };
        ((1..=12).contains(&date.month) && (1..=31).contains(&date.day)).then_some(date)
    }

    /// Days since 1970-01-01 to a date (Howard Hinnant's civil_from_days).
    pub fn from_unix_days(days: i64) -> Option<Self> {
        let z = days + 719_468;
        let era = z.div_euclid(146_097);
        let doe = z - era * 146_097;
        let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let day = doy - (153 * mp + 2) / 5 + 1;
        let month = if mp < 10 { mp + 3 } else { mp - 9 };
        let year = yoe + era * 400 + i64::from(month <= 2);
        Some(Date {
            year: year.try_into().ok()?,
            month: month.try_into().ok()?,
            day: day.try_into().ok()?,
        })
    }

    fn on_or_after(self, month: u8, day: u8) -> bool {
        (self.month, self.day) >= (month, day)
    }
}

/// The newest report of each kind that should be published by `today`.
///
/// The registrar posts grade reports "in early February and mid-July". Final
/// DIRs have appeared around late November (fall) and summer (spring). The
/// deadlines leave a few weeks of slack before a missing report pings a human.
pub fn expected_by(today: Date) -> [(Kind, Term); 2] {
    let y = today.year;
    let grades = if today.on_or_after(8, 1) {
        Term::new(y, Season::Spring)
    } else if today.on_or_after(3, 1) {
        Term::new(y, Season::Fall)
    } else {
        Term::new(y - 1, Season::Spring)
    };
    let dir = if today.on_or_after(12, 15) {
        Term::new(y + 1, Season::Fall)
    } else if today.on_or_after(8, 1) {
        Term::new(y, Season::Spring)
    } else {
        Term::new(y, Season::Fall)
    };
    [(Kind::Grades, grades), (Kind::Dir, dir)]
}

#[cfg(test)]
mod tests {
    use super::*;
    use googletest::prelude::*;

    fn date(s: &str) -> Date {
        Date::parse(s).unwrap()
    }

    #[gtest]
    fn term_codes_follow_academic_year() {
        expect_that!(Term::new(2026, Season::Fall).to_string(), eq("1262"));
        expect_that!(Term::new(2026, Season::Spring).to_string(), eq("1264"));
        expect_that!(Term::new(2027, Season::Fall).to_string(), eq("1272"));
        expect_that!(
            Term::parse("1272").map(Term::season),
            some(eq(Season::Fall))
        );
    }

    #[gtest]
    fn summer_terms_end_in_6() {
        expect_that!(Term::new(2026, Season::Summer).to_string(), eq("1266"));
        expect_that!(
            Term::parse("1266").map(Term::season),
            some(eq(Season::Summer))
        );
    }

    #[gtest]
    fn junk_is_not_a_term() {
        expect_that!(Term::parse("1268"), none());
        expect_that!(Term::parse("972"), none());
        expect_that!(Term::parse("12x2"), none());
    }

    #[gtest]
    fn archive_file_names() {
        expect_that!(
            Kind::Dir.path(Term::new(2027, Season::Fall)),
            eq("dir/1272-dir.pdf")
        );
        expect_that!(
            Kind::Grades.term_of_file("1264-grades.pdf"),
            some(eq(Term::new(2026, Season::Spring)))
        );
        expect_that!(Kind::Grades.term_of_file("1264-dir.pdf"), none());
        expect_that!(
            Kind::Dir.term_of_file("1166-dir.pdf"),
            some(eq(Term::new(2016, Season::Summer)))
        );
    }

    #[gtest]
    fn unix_days_to_dates() {
        expect_that!(Date::from_unix_days(0), some(eq(date("1970-01-01"))));
        expect_that!(Date::from_unix_days(20_793), some(eq(date("2026-12-06"))));
        expect_that!(Date::from_unix_days(20_513), some(eq(date("2026-03-01"))));
    }

    #[gtest]
    fn what_is_due_through_the_year() {
        let due = |d: &str| expected_by(date(d)).map(|(k, t)| k.path(t));
        expect_that!(
            due("2026-02-20"),
            elements_are![eq("grades/1254-grades.pdf"), eq("dir/1262-dir.pdf")]
        );
        expect_that!(
            due("2026-03-01"),
            elements_are![eq("grades/1262-grades.pdf"), eq("dir/1262-dir.pdf")]
        );
        expect_that!(
            due("2026-08-01"),
            elements_are![eq("grades/1264-grades.pdf"), eq("dir/1264-dir.pdf")]
        );
        expect_that!(
            due("2026-12-15"),
            elements_are![eq("grades/1264-grades.pdf"), eq("dir/1272-dir.pdf")]
        );
        expect_that!(
            due("2027-03-05"),
            elements_are![eq("grades/1272-grades.pdf"), eq("dir/1272-dir.pdf")]
        );
    }
}
