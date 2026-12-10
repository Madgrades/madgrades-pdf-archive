#!/usr/bin/env python3
"""Unit and integration tests for scripts/vet_pdf_pr.py."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vet_pdf_pr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

TRUSTED_CONTEXT = vet_pdf_pr.PrContext(
    head_repo="Madgrades/madgrades-pdf-archive",
    base_repo="Madgrades/madgrades-pdf-archive",
    head_ref="report-watch/new-reports",
    actor="github-actions[bot]",
)


def build_minimal_pdf(page1_lines: list[str], num_pages: int, min_bytes: int = 0) -> bytes:
    """Build a valid multi-page PDF with real text on page 1 for pdfinfo/pdftotext tests."""
    # Objects:
    # 1: Catalog
    # 2: Pages
    # 3: Font (Helvetica)
    # 4: Page 1 content stream
    # 5..(4 + num_pages): Page objects
    def pdf_escape(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text_ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(page1_lines):
        if idx > 0:
            text_ops.append("0 -16 Td")
        text_ops.append(f"({pdf_escape(line)}) Tj")
    text_ops.append("ET")
    stream_bytes = "\n".join(text_ops).encode("ascii")

    page_ids = list(range(5, 5 + num_pages))
    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {num_pages} >>\nendobj\n".encode(
            "ascii"
        ),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"4 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]
    for idx, pid in enumerate(page_ids):
        if idx == 0:
            obj = (
                f"{pid} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>\nendobj\n"
            )
        else:
            obj = (
                f"{pid} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n"
            )
        objects.append(obj.encode("ascii"))

    out = bytearray(b"%PDF-1.4\n")
    # Pad with a PDF comment before objects so size thresholds can be tested cleanly.
    if min_bytes > 0:
        pad_len = max(0, min_bytes - len(out))
        chunk = b"%" + (b"0" * 78) + b"\n"
        reps = (pad_len // len(chunk)) + 1
        out.extend(chunk * reps)

    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_offset = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def grades_page1_lines(term: int, season_year: str) -> list[str]:
    return [
        "Percentage Distribution of Grades",
        f"TERM : {term}",
        season_year,
        "Office of the Registrar",
        "University of Wisconsin - Madison",
        "(Non-Cross Listed)",
    ]


def dir_page1_lines(term: int) -> list[str]:
    return [
        "DEPARTMENT INSTRUCTIONAL REPORT",
        "University of Wisconsin-Madison",
        "Office of the Registrar",
        "Run Date: 12/01/2026 10:00:00 AM",
        f"TERM: {term}",
    ]


class TestPathAndTermParsing(unittest.TestCase):
    def test_valid_paths(self) -> None:
        self.assertEqual(vet_pdf_pr.parse_pdf_target_path("grades/1272-grades.pdf"), ("grades", 1272))
        self.assertEqual(vet_pdf_pr.parse_pdf_target_path("dir/1274-dir.pdf"), ("dir", 1274))
        self.assertEqual(vet_pdf_pr.parse_pdf_target_path("dir/1276-dir.pdf"), ("dir", 1276))

    def test_invalid_paths(self) -> None:
        for bad in [
            "grades/994-grades.pdf",
            "grades/1272-dir.pdf",
            "dir/1272-grades.pdf",
            "grades/1271-grades.pdf",
            "grades/sub/1272-grades.pdf",
            ".github/workflows/vet-pdf.yml",
            "scripts/vet_pdf_pr.py",
            "Dockerfile",
            "README.md",
        ]:
            self.assertIsNone(vet_pdf_pr.parse_pdf_target_path(bad), msg=f"expected None for {bad}")

    def test_term_season_and_years(self) -> None:
        self.assertEqual(vet_pdf_pr.term_season_and_years(1262), ("Fall", 2025, 2026))
        self.assertEqual(vet_pdf_pr.term_season_and_years(1264), ("Spring", 2025, 2026))
        self.assertEqual(vet_pdf_pr.term_season_and_years(1272), ("Fall", 2026, 2027))


class TestVetPdfPrSynthetic(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmpdir.name)
        (self.repo / "grades").mkdir()
        (self.repo / "dir").mkdir()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _write_pdf(self, rel_path: str, data: bytes) -> None:
        target = self.repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def test_valid_new_grades_pdf_passes_and_is_automerge_eligible(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertTrue(report.all_gates_passed)
        self.assertTrue(report.narrow_scope_ok)
        self.assertTrue(report.auto_merge_eligible)
        self.assertEqual(len(report.inspections), 1)
        self.assertEqual(report.inspections[0].pages, 120)

    def test_valid_new_dir_pdf_passes_and_is_automerge_eligible(self) -> None:
        rel = "dir/1272-dir.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                dir_page1_lines(1272),
                num_pages=110,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertTrue(report.all_gates_passed)
        self.assertTrue(report.narrow_scope_ok)
        self.assertTrue(report.auto_merge_eligible)

    def test_modified_existing_pdf_fails_automerge(self) -> None:
        rel = "grades/1264-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1264, "Spring 2025-2026"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("M", rel)]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertFalse(report.narrow_scope_ok)
        self.assertFalse(report.auto_merge_eligible)
        self.assertTrue(any("modified existing file" in v for v in report.disallowed_changes))

    def test_deleted_pdf_fails_automerge(self) -> None:
        changes = [vet_pdf_pr.FileChange("D", "grades/1264-grades.pdf")]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertFalse(report.narrow_scope_ok)
        self.assertFalse(report.auto_merge_eligible)
        self.assertTrue(any("deleted existing file" in v for v in report.disallowed_changes))

    def test_renamed_pdf_fails_automerge(self) -> None:
        changes = [vet_pdf_pr.FileChange("R100", "grades/1272-grades.pdf")]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertFalse(report.narrow_scope_ok)
        self.assertFalse(report.auto_merge_eligible)

    def test_workflow_edit_fails_automerge(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [
            vet_pdf_pr.FileChange("A", rel),
            vet_pdf_pr.FileChange("M", ".github/workflows/vet-pdf.yml"),
        ]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertTrue(report.all_gates_passed)
        self.assertFalse(report.narrow_scope_ok)
        self.assertFalse(report.auto_merge_eligible)

    def test_fork_pr_fails_automerge(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        fork_ctx = vet_pdf_pr.PrContext(
            head_repo="attacker/madgrades-pdf-archive",
            base_repo="Madgrades/madgrades-pdf-archive",
            head_ref="report-watch/new-reports",
            actor="github-actions[bot]",
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(
            self.repo,
            changes,
            pr_context=fork_ctx,
            commit_changes=[("abcdef1234567890", changes)],
        )
        self.assertTrue(report.all_gates_passed)
        self.assertFalse(report.same_repo_ok)
        self.assertFalse(report.auto_merge_eligible)

    def test_wrong_branch_or_actor_fails_automerge(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        for bad_ctx in [
            vet_pdf_pr.PrContext(
                head_repo="Madgrades/madgrades-pdf-archive",
                base_repo="Madgrades/madgrades-pdf-archive",
                head_ref="other-branch",
                actor="github-actions[bot]",
            ),
            vet_pdf_pr.PrContext(
                head_repo="Madgrades/madgrades-pdf-archive",
                base_repo="Madgrades/madgrades-pdf-archive",
                head_ref="report-watch/new-reports",
                actor="some-human",
            ),
        ]:
            report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=bad_ctx)
            self.assertFalse(report.trusted_actor_and_branch_ok)
            self.assertFalse(report.auto_merge_eligible)

    def test_corrupted_non_pdf_file_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(rel, b"<html><body>404 Not Found</body></html>" * 5000)
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.auto_merge_eligible)
        self.assertFalse(report.inspections[0].has_pdf_header)

    def test_corrupted_pdf_with_valid_magic_header_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(rel, b"%PDF-1.4\n" + (b"corrupted binary garbage" * 6000))
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.auto_merge_eligible)
        self.assertIsNotNone(report.inspections[0].parse_error)

    def test_wrong_term_code_vs_pdf_header_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1264, "Spring 2025-2026"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.auto_merge_eligible)
        self.assertFalse(report.inspections[0].page1_term_ok)
        self.assertFalse(report.inspections[0].page1_season_year_ok)

    def test_grades_wrong_season_with_matching_term_code_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Spring 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertTrue(report.inspections[0].page1_term_ok)
        self.assertFalse(report.inspections[0].page1_season_year_ok)

    def test_dir_wrong_term_code_fails(self) -> None:
        rel = "dir/1272-dir.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                dir_page1_lines(1264),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.inspections[0].page1_term_ok)

    def test_too_few_pages_pdf_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=5,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.auto_merge_eligible)
        self.assertEqual(report.inspections[0].pages, 5)

    def test_too_small_pdf_fails(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=0,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        self.assertFalse(report.all_gates_passed)
        self.assertFalse(report.auto_merge_eligible)

    def test_markdown_scorecard_format(self) -> None:
        rel = "grades/1272-grades.pdf"
        self._write_pdf(
            rel,
            build_minimal_pdf(
                grades_page1_lines(1272, "Fall 2026-2027"),
                num_pages=120,
                min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
            ),
        )
        changes = [vet_pdf_pr.FileChange("A", rel)]
        report = vet_pdf_pr.vet_pr(self.repo, changes, pr_context=TRUSTED_CONTEXT)
        md = vet_pdf_pr.render_markdown(report)
        self.assertIn(vet_pdf_pr.SCORECARD_MARKER, md)
        self.assertIn("PDF Archive Vetting Scorecard: PASS", md)
        self.assertIn("eligible (narrow-scope auto-merge will be enabled)", md)
        self.assertNotIn("\u2014", md)


class TestGitCommitScopeIntegration(unittest.TestCase):
    def test_reverted_workflow_edit_in_intermediate_commit_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def git(*args: str) -> None:
                subprocess.run(
                    ["git", "-C", str(repo), *args],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            git("init", "-b", "main")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            git("add", "README.md")
            git("-c", "commit.gpgsign=false", "commit", "-m", "Initial commit")

            git("checkout", "-b", "report-watch/new-reports")
            wf = repo / ".github" / "workflows" / "evil.yml"
            wf.parent.mkdir(parents=True)
            wf.write_text("name: evil\n", encoding="utf-8")
            git("add", ".github/workflows/evil.yml")
            git("-c", "commit.gpgsign=false", "commit", "-m", "Sneak workflow")

            # Revert the workflow file and add a valid PDF in the second commit.
            wf.unlink()
            pdf_rel = "grades/1272-grades.pdf"
            pdf_path = repo / pdf_rel
            pdf_path.parent.mkdir(parents=True)
            pdf_path.write_bytes(
                build_minimal_pdf(
                    grades_page1_lines(1272, "Fall 2026-2027"),
                    num_pages=120,
                    min_bytes=vet_pdf_pr.MIN_PDF_BYTES,
                )
            )
            git("add", "-A")
            git("-c", "commit.gpgsign=false", "commit", "-m", "Revert workflow and add PDF")

            changes = vet_pdf_pr.git_pr_changes(repo, "main", "HEAD")
            commit_changes = vet_pdf_pr.git_commit_changes(repo, "main", "HEAD")
            report = vet_pdf_pr.vet_pr(
                repo,
                changes,
                pr_context=TRUSTED_CONTEXT,
                commit_changes=commit_changes,
            )
            # Net diff looks clean, but per-commit check MUST catch the intermediate commit.
            self.assertEqual(changes, [vet_pdf_pr.FileChange("A", pdf_rel)])
            self.assertFalse(report.narrow_scope_ok)
            self.assertFalse(report.auto_merge_eligible)
            self.assertTrue(len(report.commit_scope_violations) >= 1)


class TestRealArchivedPdfs(unittest.TestCase):
    def test_real_archived_grades_and_dir_pdfs_pass(self) -> None:
        samples = [
            "grades/1264-grades.pdf",
            "grades/1214-grades.pdf",
            "dir/1264-dir.pdf",
        ]
        existing = [p for p in samples if (REPO_ROOT / p).is_file()]
        self.assertEqual(len(existing), len(samples), msg="expected real archived PDFs in repo")

        changes = [vet_pdf_pr.FileChange("A", p) for p in existing]
        report = vet_pdf_pr.vet_pr(
            REPO_ROOT,
            changes,
            pr_context=TRUSTED_CONTEXT,
            commit_changes=[("1234567890abcdef", changes)],
        )
        self.assertTrue(report.all_gates_passed, msg=vet_pdf_pr.render_markdown(report))
        self.assertTrue(report.auto_merge_eligible)


if __name__ == "__main__":
    unittest.main()
