#!/usr/bin/env python3
"""Unit tests for scripts/vet_sources.py."""

from __future__ import annotations

import hashlib
import io
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vet_sources  # noqa: E402

HEADER = ",".join(vet_sources.CATALOG_HEADER)
PDF = b"%PDF-1.4\n" + b"x" * (2 * 1024 * 1024)
PDF_SHA = hashlib.sha256(PDF).hexdigest()
GOOD_INFO = {"Pages": "2920", "Title": "2025-2026-fall-courses_2", "Creator": "CourseLeaf"}


def catalog_row(file="2025-2026-fall-courses.pdf", revision="1", sha=PDF_SHA, size=len(PDF)) -> str:
    return (
        f"2025-2026,fall,courses,{revision},{file},{size},{sha},"
        f"https://guide.wisc.edu/pdf/2025-2026-fall-courses.pdf,2026-12-11"
    )


def workbook(title: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", f"<sst><si><t>{title}</t></si></sst>")
    return buffer.getvalue()


def dapir_manifest(data: bytes, year="2025-2026") -> str:
    return (
        ",".join(vet_sources.DAPIR_HEADER) + "\n"
        f"dapir/top100/{year}-top100.xlsx,{year},{len(data)},{hashlib.sha256(data).hexdigest()},"
        "https://uwmadison.box.com/s/abc,2026-12-11\n"
    )


def run(base=None, head=None, files=None, changes=(), assets=None, info=GOOD_INFO):
    base = base or {}
    head = head or {}
    fetched = []

    def fetch(url):
        fetched.append(url)
        return PDF

    problems = vet_sources.vet(
        base=base.get,
        head=head.get,
        head_files=files or {},
        changes=list(changes),
        assets_fn=lambda tag: (assets or {}).get(tag),
        fetch_fn=fetch,
        pdfinfo_fn=lambda path: info,
    )
    return problems, fetched


ASSETS = {
    "catalog-2025-2026": {
        "2025-2026-fall-courses.pdf": vet_sources.Asset(size=len(PDF), sha256=PDF_SHA, url="u1"),
    }
}


class CatalogTest(unittest.TestCase):
    def test_a_new_row_matching_its_asset_passes_and_is_downloaded(self):
        head = {vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{catalog_row()}\n"}
        problems, fetched = run(head=head, assets=ASSETS)
        self.assertEqual(problems, [])
        self.assertEqual(fetched, ["u1"])

    def test_an_existing_row_is_checked_by_digest_without_a_download(self):
        text = f"{HEADER}\n{catalog_row()}\n"
        problems, fetched = run(base={vet_sources.CATALOG_MANIFEST: text}, head={vet_sources.CATALOG_MANIFEST: text}, assets=ASSETS)
        self.assertEqual(problems, [])
        self.assertEqual(fetched, [])

    def test_a_replaced_asset_fails(self):
        text = f"{HEADER}\n{catalog_row()}\n"
        assets = {"catalog-2025-2026": {"2025-2026-fall-courses.pdf": vet_sources.Asset(len(PDF), "0" * 64, "u1")}}
        problems, _ = run(base={vet_sources.CATALOG_MANIFEST: text}, head={vet_sources.CATALOG_MANIFEST: text}, assets=assets)
        self.assertTrue(any("asset sha256" in p for p in problems), problems)

    def test_an_edited_row_fails(self):
        base = f"{HEADER}\n{catalog_row()}\n"
        head = f"{HEADER}\n{catalog_row().replace('2026-12-11', '2026-12-12')}\n"
        problems, _ = run(base={vet_sources.CATALOG_MANIFEST: base}, head={vet_sources.CATALOG_MANIFEST: head}, assets=ASSETS)
        self.assertTrue(any("may only be appended" in p for p in problems), problems)

    def test_a_stray_asset_fails(self):
        assets = {"catalog-2025-2026": {**ASSETS["catalog-2025-2026"], "extra.pdf": vet_sources.Asset(1, PDF_SHA, "u2")}}
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{catalog_row()}\n"}, assets=assets)
        self.assertTrue(any("extra.pdf" in p for p in problems), problems)

    def test_a_missing_release_fails(self):
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{catalog_row()}\n"}, assets={})
        self.assertIn("release catalog-2025-2026 does not exist", problems)

    def test_a_reissue_is_a_new_revision_with_its_own_name(self):
        rows = [catalog_row(), catalog_row(file="2025-2026-fall-courses-r2.pdf", revision="2")]
        assets = {"catalog-2025-2026": {
            "2025-2026-fall-courses.pdf": vet_sources.Asset(len(PDF), PDF_SHA, "u1"),
            "2025-2026-fall-courses-r2.pdf": vet_sources.Asset(len(PDF), PDF_SHA, "u2"),
        }}
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: HEADER + "\n" + "\n".join(rows) + "\n"}, assets=assets)
        self.assertEqual(problems, [])

    def test_a_skipped_revision_fails(self):
        row = catalog_row(file="2025-2026-fall-courses-r3.pdf", revision="3")
        assets = {"catalog-2025-2026": {"2025-2026-fall-courses-r3.pdf": vet_sources.Asset(len(PDF), PDF_SHA, "u")}}
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{row}\n"}, assets=assets)
        self.assertTrue(any("revision 3 follows revision 0" in p for p in problems), problems)

    def test_a_pdf_titled_for_another_edition_fails(self):
        info = {**GOOD_INFO, "Title": "2024-2025-fall-courses_2"}
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{catalog_row()}\n"}, assets=ASSETS, info=info)
        self.assertTrue(any("PDF title" in p for p in problems), problems)

    def test_an_older_pdf_titled_with_the_university_passes(self):
        info = {**GOOD_INFO, "Title": "University of Wisconsin-Madison"}
        problems, _ = run(head={vet_sources.CATALOG_MANIFEST: f"{HEADER}\n{catalog_row()}\n"}, assets=ASSETS, info=info)
        self.assertEqual(problems, [])

    def test_a_pdf_committed_to_git_fails(self):
        problems, _ = run(changes=[("A", "catalog/2025-2026-fall-courses.pdf")])
        self.assertTrue(any("release assets" in p for p in problems), problems)


class DapirTest(unittest.TestCase):
    def test_a_listed_workbook_passes(self):
        data = workbook("The 100 Largest Courses in Fall 2025")
        files = {"dapir/top100/2025-2026-top100.xlsx": data}
        problems, _ = run(head={vet_sources.DAPIR_MANIFEST: dapir_manifest(data)}, files=files,
                          changes=[("A", "dapir/top100/2025-2026-top100.xlsx")])
        self.assertEqual(problems, [])

    def test_a_modified_workbook_fails(self):
        data = workbook("The 100 Largest Courses in Fall 2025")
        files = {"dapir/top100/2025-2026-top100.xlsx": data}
        problems, _ = run(head={vet_sources.DAPIR_MANIFEST: dapir_manifest(data)}, files=files,
                          changes=[("M", "dapir/top100/2025-2026-top100.xlsx")])
        self.assertTrue(any("may only be added" in p for p in problems), problems)

    def test_an_unlisted_file_fails(self):
        data = workbook("The 100 Largest Courses in Fall 2025")
        files = {"dapir/top100/2025-2026-top100.xlsx": data, "dapir/top100/extra.xlsx": data}
        problems, _ = run(head={vet_sources.DAPIR_MANIFEST: dapir_manifest(data)}, files=files)
        self.assertIn("dapir/top100/extra.xlsx: not in dapir/manifest.csv", problems)

    def test_a_workbook_for_another_year_fails(self):
        data = workbook("The 100 Largest Courses in Fall 2024")
        files = {"dapir/top100/2025-2026-top100.xlsx": data}
        problems, _ = run(head={vet_sources.DAPIR_MANIFEST: dapir_manifest(data)}, files=files)
        self.assertTrue(any("no sheet titled" in p for p in problems), problems)

    def test_a_hash_mismatch_fails(self):
        data = workbook("The 100 Largest Courses in Fall 2025")
        files = {"dapir/top100/2025-2026-top100.xlsx": data + b"x"}
        problems, _ = run(head={vet_sources.DAPIR_MANIFEST: dapir_manifest(data)}, files=files)
        self.assertTrue(any("sha256 does not match" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
