#!/usr/bin/env python3
"""Unit tests for scripts/manifest.py."""

from __future__ import annotations

import io
import sys
import unittest
from unittest import mock
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import manifest  # noqa: E402

HEADER = "\t".join(manifest.COLUMNS)
PDF = b"%PDF-1.4\n" + b"x" * 1000
PDF_SHA = manifest.sha256_bytes(PDF)
BLOBS: dict[str, bytes] = {}
GOOD_INFO = {"Pages": "2920", "Title": "2025-2026-fall-courses_2", "Creator": "CourseLeaf"}


def fake_text_hash(name: str, data: bytes) -> str:
    return manifest.sha256_bytes(b"text:" + data)


def workbook(title: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", f"<sst><si><t>{title}</t></si></sst>")
    return buffer.getvalue()


def row(**overrides) -> dict[str, str]:
    base = {
        "seq": "1", "edition_id": "guide-catalog:ay:2025-26:1", "key": "ay:2025-26", "n": "1",
        "path": "catalog/2025-26-fall/", "url": "https://guide.wisc.edu/pdf/",
        "fetched_at": "2026-12-11T17:27:00Z", "published_on": "", "sha256": "", "bytes": "",
        "text_sha256": "", "supersedes": "", "kind": "first", "note": "",
    }
    base.update(overrides)
    return base


def catalog_edition(data=PDF, **overrides):
    """A Guide edition holding courses.pdf as an asset: its manifest row and files.tsv."""
    sha = manifest.sha256_bytes(data)
    entry = {
        "name": "courses.pdf", "bytes": str(len(data)), "sha256": sha,
        "text_sha256": fake_text_hash("courses.pdf", data),
        "url": "https://guide.wisc.edu/pdf/2025-2026-fall-courses.pdf", "asset": f"{sha}.pdf",
    }
    files_tsv = manifest.format_tsv([entry], manifest.FILES_COLUMNS).encode()
    r = row(
        sha256=manifest.folder_hash([("courses.pdf", sha)]),
        text_sha256=manifest.folder_hash([("courses.pdf", entry["text_sha256"])]),
        bytes=str(len(data)), **overrides,
    )
    files = {f"{r['path']}files.tsv": files_tsv}
    BLOBS[f"u-{sha[:8]}"] = data
    assets = {f"{sha}.pdf": manifest.Asset(len(data), sha, f"u-{sha[:8]}")}
    return r, files, assets


def tsv(*rows) -> str:
    return manifest.format_tsv(list(rows), manifest.COLUMNS)


def vet(base, head, files, assets, info=GOOD_INFO):
    rows, new_seqs, problems = manifest.check_manifests(base, head)
    fetched = []

    def fetch(url):
        fetched.append(url)
        return BLOBS[url]

    problems += manifest.check_files(
        rows, new_seqs, files, assets, fetch, lambda path: info, text_hash=fake_text_hash
    )
    return problems, fetched


class ManifestTest(unittest.TestCase):
    def test_a_new_catalog_edition_passes_and_its_asset_is_downloaded(self):
        r, files, assets = catalog_edition()
        problems, fetched = vet({}, {"guide-catalog": tsv(r)}, files, assets)
        self.assertEqual(problems, [])
        self.assertEqual(fetched, [f"u-{PDF_SHA[:8]}"])

    def test_an_archived_edition_is_checked_by_digest_without_a_download(self):
        r, files, assets = catalog_edition()
        text = tsv(r)
        problems, fetched = vet({"guide-catalog": text}, {"guide-catalog": text}, files, assets)
        self.assertEqual(problems, [])
        self.assertEqual(fetched, [])

    def test_a_replaced_asset_fails(self):
        r, files, assets = catalog_edition()
        name = next(iter(assets))
        assets[name] = manifest.Asset(assets[name].size, "0" * 64, assets[name].url)
        text = tsv(r)
        problems, _ = vet({"guide-catalog": text}, {"guide-catalog": text}, files, assets)
        self.assertTrue(any("files.tsv disagrees" in p for p in problems), problems)

    def test_an_unpinned_asset_fails(self):
        r, files, assets = catalog_edition()
        assets["stray.pdf"] = manifest.Asset(1, PDF_SHA, "u2")
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets)
        self.assertIn("release archive-assets has stray.pdf, which no files.tsv pins", problems)

    def test_an_edited_row_fails(self):
        r, files, assets = catalog_edition()
        problems, _ = vet(
            {"guide-catalog": tsv(r)}, {"guide-catalog": tsv({**r, "note": "edited"})}, files, assets
        )
        self.assertTrue(any("may only be appended" in p for p in problems), problems)

    def test_a_spring_update_is_edition_two_superseding_the_fall(self):
        fall, files, assets = catalog_edition()
        spring, spring_files, spring_assets = catalog_edition(
            data=PDF + b"spring", seq="2", edition_id="guide-catalog:ay:2025-26:2", n="2",
            path="catalog/2025-26-spring/", supersedes="guide-catalog:ay:2025-26:1", kind="update",
        )
        info = {**GOOD_INFO, "Title": "2025-2026-spring-courses_1"}
        problems, _ = vet(
            {}, {"guide-catalog": tsv(fall, spring)}, {**files, **spring_files}, {**assets, **spring_assets}, info
        )
        self.assertEqual([p for p in problems if "PDF title" not in p], [])

    def test_an_earlier_build_found_later_supersedes_nothing(self):
        fall, files, assets = catalog_edition()
        build, build_files, build_assets = catalog_edition(
            data=PDF + b"june", seq="2", edition_id="guide-catalog:ay:2025-26:2", n="2",
            path="catalog/2025-26-fall-2025-06-23/", kind="reissue",
        )
        problems, _ = vet(
            {}, {"guide-catalog": tsv(fall, build)}, {**files, **build_files}, {**assets, **build_assets}
        )
        self.assertEqual(problems, [])
        build["supersedes"], build["kind"] = "guide-catalog:ay:2025-26:1", "update"
        problems, _ = vet(
            {}, {"guide-catalog": tsv(fall, build)}, {**files, **build_files}, {**assets, **build_assets}
        )
        self.assertTrue(any("a dated build is kind reissue" in p for p in problems), problems)
        self.assertTrue(any("supersedes must be empty" in p for p in problems), problems)

    def test_a_spring_folder_as_edition_one_fails(self):
        r, files, assets = catalog_edition(path="catalog/2025-26-spring/")
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets)
        self.assertTrue(any("a Guide spring edition is n 2" in p for p in problems), problems)

    def test_a_path_for_another_year_fails(self):
        r, files, assets = catalog_edition(path="catalog/2024-25-fall/")
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets)
        self.assertTrue(any("does not name key" in p for p in problems), problems)

    def test_a_new_seq_below_the_base_fails(self):
        r, files, assets = catalog_edition(seq="5")
        dapir = row(seq="7", edition_id="dapir-top-100:ay:2010-11:1", key="ay:2010-11")
        problems = manifest.check_manifests(
            {"dapir-top-100": tsv(dapir)}, {"dapir-top-100": tsv(dapir), "guide-catalog": tsv(r)}
        )[2]
        self.assertTrue(any("must be above every seq on the base (7)" in p for p in problems), problems)

    def test_a_reused_seq_fails(self):
        r, _, _ = catalog_edition()
        dapir = row(edition_id="dapir-top-100:ay:2010-11:1", key="ay:2010-11", path="dapir/top-100/2010-11/a.xlsx")
        problems = manifest.check_manifests({}, {"dapir-top-100": tsv(dapir), "guide-catalog": tsv(r)})[2]
        self.assertTrue(any("seq 1 is also used" in p for p in problems), problems)

    def test_a_large_file_committed_beside_files_tsv_fails(self):
        r, files, assets = catalog_edition()
        files["catalog/2025-26-fall/courses.pdf"] = PDF
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets)
        self.assertTrue(any("only files.tsv goes in git" in p for p in problems), problems)

    def test_a_pdf_not_from_courseleaf_fails(self):
        r, files, assets = catalog_edition()
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets, {**GOOD_INFO, "Creator": "Word"})
        self.assertTrue(any("expected CourseLeaf" in p for p in problems), problems)

    def test_titles_naming_this_year_pass_and_another_year_fail(self):
        r, files, assets = catalog_edition()
        for title in ("University of Wisconsin-Madison 2025-2026 Fall edition", "2025-26-fall-courses",
                      "University of Wisconsin-Madison - DRAFT COPY", "2025-2026_spring_courses"):
            problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets, {**GOOD_INFO, "Title": title})
            self.assertEqual(problems, [], title)
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets, {**GOOD_INFO, "Title": "2024-2025-fall-courses"})
        self.assertTrue(any("names another year" in p for p in problems), problems)
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets, {**GOOD_INFO, "Title": "Courses"})
        self.assertTrue(any("names no year" in p for p in problems), problems)

    def test_an_older_pdf_titled_with_the_university_passes(self):
        r, files, assets = catalog_edition()
        info = {**GOOD_INFO, "Title": "University of Wisconsin-Madison"}
        problems, _ = vet({}, {"guide-catalog": tsv(r)}, files, assets, info)
        self.assertEqual(problems, [])


class CdrTest(unittest.TestCase):
    TITLE = "The University of Wisconsin System\nInstitutional List of CDR Major Codes\n2025-26 Academic Year\n"

    def edition(self, text, name="2026-04-01-IV-Major-Codes.pdf"):
        data = b"%PDF-1.6 " + text.encode()
        path = f"cdr/major-codes/2025-26/{name}"
        r = row(
            edition_id="cdr-major-codes:ay:2025-26:1", key="ay:2025-26", path=path,
            url="https://www.wisconsin.edu/x/IV-Major-Codes.pdf", sha256=manifest.sha256_bytes(data),
            bytes=str(len(data)), text_sha256=fake_text_hash(path, data),
        )
        return r, {path: data}

    def vet(self, text, **kwargs):
        r, files = self.edition(text, **kwargs)
        with mock.patch.object(manifest, "pdf_text", lambda data: data[9:].decode()):
            return vet({}, {"cdr-major-codes": tsv(r)}, files, {})[0]

    def test_the_list_for_its_year_passes(self):
        self.assertEqual(self.vet(self.TITLE), [])

    def test_another_year_fails(self):
        problems = self.vet(self.TITLE.replace("2025-26", "2024-25"))
        self.assertTrue(any("2025-26 academic year" in p for p in problems), problems)

    def test_another_document_fails(self):
        problems = self.vet("2025-26 Academic Year")
        self.assertTrue(any("not the Institutional List" in p for p in problems), problems)

    def test_an_undated_file_name_fails(self):
        problems = self.vet(self.TITLE, name="IV-Major-Codes.pdf")
        self.assertTrue(any("does not follow" in p for p in problems), problems)


class DapirTest(unittest.TestCase):
    def edition(self, data, year="2025-26"):
        path = f"dapir/top-100/{year}/{year}_100_Largest_Courses.xlsx"
        r = row(
            edition_id=f"dapir-top-100:ay:{year}:1", key=f"ay:{year}", path=path,
            url="https://uwmadison.box.com/s/abc", sha256=manifest.sha256_bytes(data),
            bytes=str(len(data)), text_sha256=fake_text_hash(path, data),
        )
        return r, {path: data}

    def test_a_listed_workbook_passes(self):
        r, files = self.edition(workbook("The 100 Largest Courses in Fall 2025"))
        problems, _ = vet({}, {"dapir-top-100": tsv(r)}, files, {})
        self.assertEqual(problems, [])

    def test_a_workbook_for_another_year_fails(self):
        r, files = self.edition(workbook("The 100 Largest Courses in Fall 2024"))
        problems, _ = vet({}, {"dapir-top-100": tsv(r)}, files, {})
        self.assertTrue(any("no sheet titled" in p for p in problems), problems)

    def test_a_changed_workbook_fails(self):
        r, files = self.edition(workbook("The 100 Largest Courses in Fall 2025"))
        files = {path: data + b"x" for path, data in files.items()}
        problems, _ = vet({}, {"dapir-top-100": tsv(r)}, files, {})
        self.assertTrue(any("does not match its bytes and sha256" in p for p in problems), problems)

    def test_a_file_in_no_row_fails(self):
        r, files = self.edition(workbook("The 100 Largest Courses in Fall 2025"))
        files["dapir/top-100/2025-26/extra.xlsx"] = b"x"
        problems, _ = vet({}, {"dapir-top-100": tsv(r)}, files, {})
        self.assertIn("dapir/top-100/2025-26/extra.xlsx: belongs to no manifest row", problems)


class ChangesTest(unittest.TestCase):
    def test_modifying_an_archived_file_fails(self):
        problems = manifest.check_changes([("M", "dapir/top-100/2025-26/a.xlsx")], 'id: "x"', [])
        self.assertEqual(problems, ["dapir/top-100/2025-26/a.xlsx: archived files may only be added (git status M)"])

    def test_a_source_needs_a_registry_entry(self):
        problems = manifest.check_changes([], 'id: "guide-catalog"', ["guide-catalog", "dapir-top-100"])
        self.assertEqual(problems, ["source dapir-top-100 has a manifest but no entry in sources.textproto"])


class HashTest(unittest.TestCase):
    def test_folder_hash_is_sha256sum_of_the_sorted_listing(self):
        expected = manifest.sha256_bytes(f"{'b' * 64}  a.pdf\n{'a' * 64}  b.pdf\n".encode())
        self.assertEqual(manifest.folder_hash([("b.pdf", "a" * 64), ("a.pdf", "b" * 64)]), expected)

    def test_xlsx_text_ignores_zip_metadata(self):
        a = workbook("The 100 Largest Courses in Fall 2025")
        self.assertEqual(manifest.xlsx_text(a), "The 100 Largest Courses in Fall 2025")


if __name__ == "__main__":
    unittest.main()
