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
* `catalog/<year>-<issue>/` holds an edition of the [Guide](https://guide.wisc.edu) course catalog, such as `catalog/2025-26-fall/`. Guide publishes each academic year's catalog in the fall and updates it in the spring, as a `courses` PDF (every course) and an `undergrad` PDF (programs and policies). A dated folder such as `catalog/2017-18-fall-2017-06-23/` is another build of an edition, found after the edition was archived; it is kind `reissue` and supersedes nothing.
* `dapir/top-100/<year>/` holds Data, Academic Planning and Institutional Research's [100 Largest Courses](https://data.wisc.edu/course-analysis/) workbook for an academic year, from 2010-11, each with fall, spring and combined sheets.
* `cdr/major-codes/<year>/` holds the Universities of Wisconsin's [Institutional List of CDR Major Codes](https://www.wisconsin.edu/education-reports-statistics/data-management/central-data-request/cdr-manual/) for an academic year: each program's CDR major code, its 2020 CIP code and its degrees by level. The publisher replaces the file at one URL, so each fetch is kept, named by the date printed on it.

This repository is intended to preserve the original source PDFs rather than transformed or normalized datasets.

### Editions and manifests

The catalog and DAPIR files follow Madgrades' [data history design](https://github.com/Madgrades/madgrades.com/blob/main/docs/DATA-HISTORY.md): every path names its edition, and nothing is ever replaced.

* [`sources.textproto`](sources.textproto) lists each source: publisher, landing page, grain and policy.
* `manifest/<source>.tsv` has one row per edition: an archive-wide `seq` (a larger one was learned later), the edition id (`guide-catalog:ay:2025-26:2`), the period it covers, its path, where and when it was fetched, and its size, sha256 and the sha256 of its text. Rows are only ever appended. A catalog's fall edition is `n` 1 and its spring update `n` 2, which supersedes it.
* Catalog PDFs are 12 to 70 MB each, about 1.3 GB for 2017-18 to 2025-26, too much to keep in git. A catalog edition's folder holds only `files.tsv`, which lists each PDF with its size, hashes and source URL; the PDF itself is an asset of the [`archive-assets`](https://github.com/Madgrades/madgrades-pdf-archive/releases/tag/archive-assets) release, named by its sha256. GitHub reports each asset's sha256, so CI checks every one against `files.tsv` without downloading it.

The vetting job checks every pull request: files under `catalog/`, `dapir/` and `cdr/` are only added, every file belongs to a manifest row, rows are only appended with new `seq`s, paths name their edition, hashes match, the release holds no asset that `files.tsv` doesn't pin, and each new file is what its source publishes (a CourseLeaf PDF, a workbook titled for its year, or the major codes list for its year).

To add an edition, fetch its files (guide.wisc.edu's `robots.txt` allows `/pdf/`), upload large ones, and append its row with `scripts/manifest.py add`:

```bash
asset="$(sha256sum courses.pdf | cut -c1-64).pdf"
cp courses.pdf "$asset" && gh release upload archive-assets "$asset"
python3 scripts/manifest.py add guide-catalog ay:2026-27 catalog/2026-27-fall/ \
  --url https://guide.wisc.edu/pdf/ --fetched-at 2027-08-20T12:00:00Z \
  --file courses.pdf=https://guide.wisc.edu/pdf/2026-2027-fall-courses.pdf \
  --file undergrad.pdf=https://guide.wisc.edu/pdf/2026-2027-fall-undergrad.pdf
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
