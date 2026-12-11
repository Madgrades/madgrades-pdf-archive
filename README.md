# madgrades-pdf-archive

An archive of publicly available UW–Madison academic PDF reports used by Madgrades and related data-processing projects.

## Using this data

The reports in this repository are commonly used by projects such as [Madgrades](https://madgrades.com) to help students explore historical course and grade information.

These reports should be interpreted with care. They were not necessarily designed for the purposes of external analysis, and errors can be introduced through extraction, interpretation, or differences in university terminology and reporting practices.

Grade distributions are also only one source of information when evaluating a course. Students may want to consider other sources, including instructors, other students, university resources, course descriptions, and their own academic interests and goals.

The goal of this archive is to preserve access to useful public records for informational and research purposes while encouraging responsible interpretation.

## Departmental Instructional Report (DIR) data

The University of Wisconsin–Madison has stated that it does not endorse republication of Departmental Instructional Report (DIR) data on external websites.

Although DIR reports are publicly available, they are primarily intended for internal administrative use. Their terminology, structure, and organization reflect university academic systems and business processes, and those details may need to be understood before drawing conclusions from the data.

Madgrades acknowledges this position while also recognizing the value of public access to these records for informational and research purposes.

When using DIR data:

* **Understand the context.** These reports were created for internal university purposes and may not map directly to external interpretations or use cases.
* **Interpret cautiously.** Apparent patterns in the data may depend on university-specific terminology, reporting rules, or extraction assumptions.
* **Use responsibly.** Do not use the data to harass, target, or otherwise cause harm to individuals.

## Repository contents

One PDF from each available term should be stored in the appropriate directory:

* `grades` contains published tabular [course grade-distribution reports](https://registrar.wisc.edu/grade-reports/) under **Course grade-distribution reports**.

  * Pre-2014 grade-distribution reports are also available [here](https://uwmadison.app.box.com/s/40rmvbsws0yzbcmb7gj2yc8ufpqvotds).
* `dir` contains published tabular [final Departmental Instructional Reports (DIR)](https://registrar.wisc.edu/curricular-build/#dir), for fall, spring and summer terms. The registrar's DIR folder only keeps the latest year's reports, and summer DIRs from 2021 to 2025 (`1216` to `1256`) weren't archived while they were posted, so those five are missing.

* `catalog` pins the [Guide](https://guide.wisc.edu) course catalog's whole-catalog PDFs. A catalog edition is an academic year, printed in a fall issue and a spring update, each with a `courses` PDF (every course) and an `undergrad` PDF (programs and policies). They are 12 to 70 MB each, too big for git, so each edition's PDFs are assets of the release `catalog-<edition>`, such as `catalog-2025-2026`, and [`catalog/manifest.csv`](catalog/manifest.csv) pins each one by size and sha256.
* `dapir` holds the Office of Data, Academic Planning and Institutional Research's yearly [100 Largest Courses](https://data.wisc.edu/course-analysis/) workbooks, one per academic year from 2010-2011, each with fall, spring and combined sheets. [`dapir/manifest.csv`](dapir/manifest.csv) gives each one's source link, retrieval date and sha256.

This repository is intended to preserve the original source PDFs rather than transformed or normalized datasets.

### Catalog and DAPIR files are append-only

Rows in both manifests are only ever appended, and archived files are never replaced. A reissued file is a new row with the next `revision`, and a catalog PDF's revision 2 is named `2025-2026-fall-courses-r2.pdf`. The vetting job checks every pull request: canonical names, rows only appended, every catalog asset's size and sha256 (as GitHub reports them) against its row, no asset that no row pins, and each new PDF's page count, CourseLeaf as its creator and its title (the edition, or the university's name in older PDFs).

To add a catalog PDF, download it from `https://guide.wisc.edu/pdf/<edition>-<issue>-<kind>.pdf` (`robots.txt` allows `/pdf/`), upload it to its edition's release, then append its row in a pull request:

```bash
gh release create catalog-2026-2027 --title "Catalog 2026-2027" --latest=false \
  --notes "Guide catalog PDFs for 2026-2027, pinned by catalog/manifest.csv."
gh release upload catalog-2026-2027 2026-2027-fall-courses.pdf
echo "2026-2027,fall,courses,1,2026-2027-fall-courses.pdf,$(stat -c %s 2026-2027-fall-courses.pdf),$(sha256sum 2026-2027-fall-courses.pdf | cut -c1-64),https://guide.wisc.edu/pdf/2026-2027-fall-courses.pdf,$(date +%F)" >> catalog/manifest.csv
```

## Contributing

Contributions are welcome, particularly for:

* adding newly published semester reports
* filling gaps in the archive
* correcting misplaced or incorrect source files

Please submit changes through a pull request.

Changes to this repository trigger downstream processing used by Madgrades, with no one acting:

1. Every day, [madgrades-course-data](https://github.com/Madgrades/madgrades-course-data) checks this repository's `main`. When it has moved, it extracts the PDFs again and opens a pull request with the new data, which merges on its own once its checks pass.
2. [madgrades-course-db](https://github.com/Madgrades/madgrades-course-db) then picks up the new course data, builds its database, and publishes a release once its own checks pass.
3. The Madgrades API loads the new release within the hour, and [Madgrades](https://madgrades.com) shows it.

Any failed check stops the update at that pull request for a person to look at.

An administrator will review and approve pull requests before they are merged.

## Automated updates

A weekly GitHub Action (`.github/workflows/report-watch.yml`) runs a small Rust tool (`.github/report-watch`). It reads the registrar's grade-report table and the DIR Reports Box folder, and downloads any fall or spring grade report newer than what's archived, and any final DIR (fall, spring or summer) that isn't archived yet. It then opens a pull request with the new reports, and dispatches the PDF vetting workflow (`.github/workflows/vet-pdf.yml`) on it, since a pull request opened with the Actions token starts no checks by itself. When the pull request only adds valid PDFs, the vetting enables auto-merge, and `main`'s branch rules make GitHub wait for the check. It doesn't guess: a page layout change, a bot challenge from the registrar's site, a download that isn't a real PDF, or a report that should be out by now but isn't all open (or comment on) an issue labeled `report-watch` that mentions the maintainer. So does any failure of the workflow itself.

To run it locally:

```bash
cd .github/report-watch && cargo run -- --root ../..
```
