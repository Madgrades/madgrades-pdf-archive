#!/usr/bin/env python3
"""Automated PDF vetting and narrow-scope auto-merge scorecard for madgrades-pdf-archive.

Zero external Python dependencies (Python 3 stdlib + poppler-utils pdfinfo/pdftotext).
Inspects changed files and individual commits against a base ref, enforces strictly
additive PDF-only scope and trusted actor/branch rules for auto-merge eligibility,
validates PDF structure and UW-Madison Registrar page 1 content, and emits a Markdown
scorecard and JSON summary.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

ALLOWED_PDF_PATH_RE = re.compile(
    r"^(?:grades/(?P<grades_term>[0-9]{4})-grades\.pdf|dir/(?P<dir_term>[0-9]{4})-dir\.pdf)$"
)
VALID_SEASON_DIGITS: dict[int, str] = {2: "Fall", 4: "Spring", 6: "Summer"}

TRUSTED_BOT_ACTOR = "github-actions[bot]"
TRUSTED_BOT_BRANCH = "report-watch/new-reports"

# Calibrated against the archived corpus:
# - grades PDFs: 1.5 MiB to 6.6 MiB, 370 to 493 pages
# - dir PDFs: 413 KiB to 4.3 MiB, 208 to 856 pages
MIN_PDF_BYTES = 100 * 1024  # 100 KiB
MAX_PDF_BYTES = 100 * 1024 * 1024  # 100 MiB
MIN_PDF_PAGES = 100

UW_MADISON_RE = re.compile(r"University\s+of\s+Wisconsin\s*-\s*Madison", re.IGNORECASE)
REGISTRAR_RE = re.compile(r"Office\s+of\s+the\s+Registrar", re.IGNORECASE)
GRADES_TITLE_RE = re.compile(r"Percentage\s+Distribution\s+of\s+Grades", re.IGNORECASE)
DIR_TITLE_RE = re.compile(r"Department\s+Instructional\s+Report", re.IGNORECASE)
TERM_LINE_RE = re.compile(r"\bTERM\s*:\s*0*([0-9]{3,4})\b", re.IGNORECASE)
PDFINFO_PAGES_RE = re.compile(r"^Pages:\s+([0-9]+)\s*$", re.MULTILINE)

SCORECARD_MARKER = "<!-- madgrades-vet-pdf-scorecard -->"


@dataclass(frozen=True)
class FileChange:
    status: str
    path: str


@dataclass(frozen=True)
class PrContext:
    head_repo: str | None = None
    base_repo: str | None = None
    head_ref: str | None = None
    actor: str | None = None

    @property
    def is_same_repo(self) -> bool:
        return bool(self.head_repo and self.base_repo and self.head_repo == self.base_repo)

    @property
    def is_trusted_branch(self) -> bool:
        return self.head_ref == TRUSTED_BOT_BRANCH

    @property
    def is_trusted_actor(self) -> bool:
        return self.actor == TRUSTED_BOT_ACTOR


@dataclass(frozen=True)
class PdfInspection:
    path: str
    kind: str
    term: int
    size_bytes: int
    has_pdf_header: bool
    pages: int | None
    parse_error: str | None
    page1_markers_ok: bool
    page1_term_ok: bool
    page1_season_year_ok: bool
    missing_markers: tuple[str, ...]


@dataclass(frozen=True)
class GateResult:
    name: str
    passed: bool
    summary: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class VetReport:
    changes: tuple[FileChange, ...]
    disallowed_changes: tuple[str, ...]
    commit_scope_violations: tuple[str, ...]
    narrow_scope_ok: bool
    same_repo_ok: bool
    trusted_actor_and_branch_ok: bool
    all_gates_passed: bool
    auto_merge_eligible: bool
    inspections: tuple[PdfInspection, ...]
    eligibility_gates: tuple[GateResult, ...]
    pdf_gates: tuple[GateResult, ...]


def parse_pdf_target_path(rel_path: str) -> tuple[str, int] | None:
    """Return (kind, term) if rel_path is an allowed 4-digit UW term PDF path."""
    normalized = rel_path.lstrip("./")
    m = ALLOWED_PDF_PATH_RE.match(normalized)
    if not m:
        return None
    if m.group("grades_term") is not None:
        kind = "grades"
        term = int(m.group("grades_term"))
    else:
        kind = "dir"
        term = int(m.group("dir_term"))
    if (term % 10) not in VALID_SEASON_DIGITS:
        return None
    return kind, term


def term_season_and_years(term: int) -> tuple[str, int, int]:
    """Decode a 4-digit UW term code into (season, academic_year_start, academic_year_end)."""
    season = VALID_SEASON_DIGITS[term % 10]
    end_year = 1900 + (term // 10)
    start_year = end_year - 1
    return season, start_year, end_year


def describe_change_violation(change: FileChange) -> str | None:
    """Return a human-readable violation string if change is not a strictly added allowed PDF."""
    status = change.status.upper()
    if status.startswith("R"):
        return f"renamed file ({status}): {change.path}"
    if status.startswith("C"):
        return f"copied file ({status}): {change.path}"
    if status == "M":
        return f"modified existing file: {change.path}"
    if status == "D":
        return f"deleted existing file: {change.path}"
    if status != "A":
        return f"unexpected git status {status}: {change.path}"
    if parse_pdf_target_path(change.path) is None:
        return f"disallowed path: {change.path}"
    return None


def check_strictly_additive_changes(changes: Sequence[FileChange]) -> tuple[bool, list[str]]:
    if not changes:
        return False, ["no files changed"]
    violations: list[str] = []
    for change in changes:
        violation = describe_change_violation(change)
        if violation is not None:
            violations.append(violation)
    return len(violations) == 0, violations


def check_per_commit_scope(
    commits: Sequence[tuple[str, Sequence[FileChange]]],
) -> list[str]:
    violations: list[str] = []
    for sha, commit_changes in commits:
        short_sha = sha[:12]
        for change in commit_changes:
            violation = describe_change_violation(change)
            if violation is not None:
                violations.append(f"{short_sha}: {violation}")
    return violations


def inspect_page1_text(kind: str, term: int, text: str) -> tuple[bool, bool, bool, list[str]]:
    missing: list[str] = []
    if not UW_MADISON_RE.search(text):
        missing.append("University of Wisconsin - Madison")
    if not REGISTRAR_RE.search(text):
        missing.append("Office of the Registrar")
    if kind == "grades":
        if not GRADES_TITLE_RE.search(text):
            missing.append("Percentage Distribution of Grades")
    elif kind == "dir":
        if not DIR_TITLE_RE.search(text):
            missing.append("Department Instructional Report")
    markers_ok = len(missing) == 0

    found_terms = [int(m.group(1)) for m in TERM_LINE_RE.finditer(text)]
    term_ok = term in found_terms
    if not term_ok:
        found_str = ", ".join(str(t) for t in found_terms) if found_terms else "none"
        missing.append(f"TERM : {term} (found: {found_str})")

    season, start_year, end_year = term_season_and_years(term)
    if kind == "grades":
        if season == "Summer":
            season_pat = re.compile(
                rf"\bSummer\s+(?:{end_year}|{start_year}-(?:{end_year}|{end_year % 100:02d}))\b",
                re.IGNORECASE,
            )
        else:
            season_pat = re.compile(
                rf"\b{season}\s+{start_year}-(?:{end_year}|{end_year % 100:02d})\b",
                re.IGNORECASE,
            )
        season_year_ok = bool(season_pat.search(text))
        if not season_year_ok:
            missing.append(f"{season} {start_year}-{end_year}")
    else:
        season_year_ok = True

    return markers_ok, term_ok, season_year_ok, missing


def run_pdfinfo(path: Path) -> tuple[int | None, str | None]:
    try:
        proc = subprocess.run(
            ["pdfinfo", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return None, f"pdfinfo invocation failed: {exc}"
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()
        msg = err[0] if err else f"exit code {proc.returncode}"
        return None, f"pdfinfo failed: {msg}"
    m = PDFINFO_PAGES_RE.search(proc.stdout)
    if not m:
        return None, "pdfinfo output missing Pages count"
    return int(m.group(1)), None


def run_pdftotext_page1(path: Path) -> tuple[str | None, str | None]:
    try:
        proc = subprocess.run(
            ["pdftotext", "-f", "1", "-l", "1", str(path), "-"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return None, f"pdftotext invocation failed: {exc}"
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()
        msg = err[0] if err else f"exit code {proc.returncode}"
        return None, f"pdftotext failed: {msg}"
    return proc.stdout, None


def inspect_pdf_file(
    path: Path,
    rel_path: str,
    kind: str,
    term: int,
    *,
    pdfinfo_fn: Callable[[Path], tuple[int | None, str | None]] = run_pdfinfo,
    pdftotext_fn: Callable[[Path], tuple[str | None, str | None]] = run_pdftotext_page1,
) -> PdfInspection:
    if not path.is_file():
        return PdfInspection(
            path=rel_path,
            kind=kind,
            term=term,
            size_bytes=0,
            has_pdf_header=False,
            pages=None,
            parse_error="file does not exist",
            page1_markers_ok=False,
            page1_term_ok=False,
            page1_season_year_ok=False,
            missing_markers=("file missing",),
        )

    size_bytes = path.stat().st_size
    with path.open("rb") as f:
        header = f.read(5)
    has_pdf_header = header == b"%PDF-"

    if not has_pdf_header:
        return PdfInspection(
            path=rel_path,
            kind=kind,
            term=term,
            size_bytes=size_bytes,
            has_pdf_header=False,
            pages=None,
            parse_error="missing %PDF- magic header",
            page1_markers_ok=False,
            page1_term_ok=False,
            page1_season_year_ok=False,
            missing_markers=("invalid PDF header",),
        )

    pages, info_err = pdfinfo_fn(path)
    if info_err is not None:
        return PdfInspection(
            path=rel_path,
            kind=kind,
            term=term,
            size_bytes=size_bytes,
            has_pdf_header=True,
            pages=pages,
            parse_error=info_err,
            page1_markers_ok=False,
            page1_term_ok=False,
            page1_season_year_ok=False,
            missing_markers=("unparseable PDF",),
        )

    text, text_err = pdftotext_fn(path)
    if text_err is not None or text is None:
        return PdfInspection(
            path=rel_path,
            kind=kind,
            term=term,
            size_bytes=size_bytes,
            has_pdf_header=True,
            pages=pages,
            parse_error=text_err or "pdftotext returned no output",
            page1_markers_ok=False,
            page1_term_ok=False,
            page1_season_year_ok=False,
            missing_markers=("page 1 text extraction failed",),
        )

    markers_ok, term_ok, season_year_ok, missing = inspect_page1_text(kind, term, text)
    return PdfInspection(
        path=rel_path,
        kind=kind,
        term=term,
        size_bytes=size_bytes,
        has_pdf_header=True,
        pages=pages,
        parse_error=None,
        page1_markers_ok=markers_ok,
        page1_term_ok=term_ok,
        page1_season_year_ok=season_year_ok,
        missing_markers=tuple(missing),
    )


def parse_name_status_lines(output: str) -> list[FileChange]:
    changes: list[FileChange] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].strip()
        # For renames/copies (R100 old new), record the destination path while preserving R/C status.
        path = parts[-1].strip()
        changes.append(FileChange(status=status, path=path))
    return changes


def git_pr_changes(repo: Path, base_ref: str, head_ref: str) -> list[FileChange]:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "diff",
            "--name-status",
            "--no-renames",
            f"{base_ref}...{head_ref}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse_name_status_lines(proc.stdout)


def git_commit_changes(
    repo: Path, base_ref: str, head_ref: str
) -> list[tuple[str, list[FileChange]]]:
    rev_proc = subprocess.run(
        ["git", "-C", str(repo), "rev-list", f"{base_ref}..{head_ref}"],
        capture_output=True,
        text=True,
        check=True,
    )
    shas = [line.strip() for line in rev_proc.stdout.splitlines() if line.strip()]
    results: list[tuple[str, list[FileChange]]] = []
    for sha in shas:
        dt_proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "diff-tree",
                "--no-commit-id",
                "--name-status",
                "--no-renames",
                "-r",
                "-m",
                "--first-parent",
                "--root",
                sha,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        results.append((sha, parse_name_status_lines(dt_proc.stdout)))
    return results


def vet_pr(
    repo: Path,
    changes: Sequence[FileChange],
    *,
    pr_context: PrContext | None = None,
    commit_changes: Sequence[tuple[str, Sequence[FileChange]]] | None = None,
    min_bytes: int = MIN_PDF_BYTES,
    max_bytes: int = MAX_PDF_BYTES,
    min_pages: int = MIN_PDF_PAGES,
    pdfinfo_fn: Callable[[Path], tuple[int | None, str | None]] = run_pdfinfo,
    pdftotext_fn: Callable[[Path], tuple[str | None, str | None]] = run_pdftotext_page1,
) -> VetReport:
    ctx = pr_context or PrContext()

    diff_additive_ok, diff_violations = check_strictly_additive_changes(changes)
    commit_violations = (
        check_per_commit_scope(commit_changes) if commit_changes is not None else []
    )
    narrow_scope_ok = diff_additive_ok and len(commit_violations) == 0

    same_repo_ok = ctx.is_same_repo
    trusted_actor_and_branch_ok = ctx.is_trusted_actor and ctx.is_trusted_branch

    same_repo_summary = (
        f"same repo ({ctx.base_repo})"
        if same_repo_ok
        else f"head={ctx.head_repo or 'unknown'}, base={ctx.base_repo or 'unknown'}"
    )
    actor_branch_summary = (
        f"{ctx.actor} on {ctx.head_ref}"
        if trusted_actor_and_branch_ok
        else (
            f"actor={ctx.actor or 'unknown'} (expected {TRUSTED_BOT_ACTOR}), "
            f"branch={ctx.head_ref or 'unknown'} (expected {TRUSTED_BOT_BRANCH})"
        )
    )
    scope_details = tuple((diff_violations + commit_violations)[:20])
    scope_summary = (
        f"{len(changes)} new PDF file(s), strictly additive"
        if narrow_scope_ok
        else f"{len(diff_violations) + len(commit_violations)} scope violation(s)"
    )

    eligibility_gates = (
        GateResult(
            name="Same-repo PR (no forks)",
            passed=same_repo_ok,
            summary=same_repo_summary,
        ),
        GateResult(
            name="Trusted bot actor and branch",
            passed=trusted_actor_and_branch_ok,
            summary=actor_branch_summary,
        ),
        GateResult(
            name="Strictly additive PDF-only diff",
            passed=narrow_scope_ok,
            summary=scope_summary,
            details=scope_details,
        ),
    )

    # Inspect every added or modified PDF file matching an allowed report path.
    inspections: list[PdfInspection] = []
    for change in changes:
        if change.status.upper() not in ("A", "M"):
            continue
        parsed = parse_pdf_target_path(change.path)
        if parsed is None:
            continue
        kind, term = parsed
        inspections.append(
            inspect_pdf_file(
                repo / change.path,
                change.path,
                kind,
                term,
                pdfinfo_fn=pdfinfo_fn,
                pdftotext_fn=pdftotext_fn,
            )
        )

    header_failures: list[str] = []
    size_failures: list[str] = []
    parse_page_failures: list[str] = []
    marker_failures: list[str] = []
    term_failures: list[str] = []

    for ins in inspections:
        if not ins.has_pdf_header:
            header_failures.append(f"{ins.path}: missing %PDF- header")
        if ins.size_bytes < min_bytes or ins.size_bytes > max_bytes:
            size_failures.append(
                f"{ins.path}: {ins.size_bytes:,} bytes (expected {min_bytes:,}..{max_bytes:,})"
            )
        if ins.parse_error is not None:
            parse_page_failures.append(f"{ins.path}: {ins.parse_error}")
        elif ins.pages is None or ins.pages < min_pages:
            parse_page_failures.append(
                f"{ins.path}: {ins.pages} pages (minimum {min_pages})"
            )
        if not ins.page1_markers_ok:
            marker_failures.append(
                f"{ins.path}: missing markers ({', '.join(ins.missing_markers)})"
            )
        if not ins.page1_term_ok or not ins.page1_season_year_ok:
            term_failures.append(
                f"{ins.path}: term/season mismatch ({', '.join(ins.missing_markers)})"
            )

    n_pdf = len(inspections)
    pdf_gates = (
        GateResult(
            name="Valid PDF header (%PDF-)",
            passed=len(header_failures) == 0,
            summary=f"{n_pdf} PDF(s) checked" if not header_failures else f"{len(header_failures)} invalid",
            details=tuple(header_failures[:20]),
        ),
        GateResult(
            name=f"File size within bounds ({min_bytes // 1024} KiB to {max_bytes // (1024 * 1024)} MiB)",
            passed=len(size_failures) == 0,
            summary=f"{n_pdf} PDF(s) checked" if not size_failures else f"{len(size_failures)} out of bounds",
            details=tuple(size_failures[:20]),
        ),
        GateResult(
            name=f"Clean PDF parse and page count (>= {min_pages} pages)",
            passed=len(parse_page_failures) == 0,
            summary=f"{n_pdf} PDF(s) checked" if not parse_page_failures else f"{len(parse_page_failures)} failed",
            details=tuple(parse_page_failures[:20]),
        ),
        GateResult(
            name="UW-Madison Registrar page 1 markers",
            passed=len(marker_failures) == 0,
            summary=f"{n_pdf} PDF(s) checked" if not marker_failures else f"{len(marker_failures)} missing markers",
            details=tuple(marker_failures[:20]),
        ),
        GateResult(
            name="Term code and season/year match filename",
            passed=len(term_failures) == 0,
            summary=f"{n_pdf} PDF(s) checked" if not term_failures else f"{len(term_failures)} mismatch(es)",
            details=tuple(term_failures[:20]),
        ),
    )

    all_gates_passed = all(g.passed for g in pdf_gates)
    auto_merge_eligible = (
        all(g.passed for g in eligibility_gates) and all_gates_passed
    )

    return VetReport(
        changes=tuple(changes),
        disallowed_changes=tuple(diff_violations),
        commit_scope_violations=tuple(commit_violations),
        narrow_scope_ok=narrow_scope_ok,
        same_repo_ok=same_repo_ok,
        trusted_actor_and_branch_ok=trusted_actor_and_branch_ok,
        all_gates_passed=all_gates_passed,
        auto_merge_eligible=auto_merge_eligible,
        inspections=tuple(inspections),
        eligibility_gates=eligibility_gates,
        pdf_gates=pdf_gates,
    )


def format_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MiB"
    return f"{size_bytes / 1024:.1f} KiB"


def render_markdown(report: VetReport) -> str:
    verdict = "PASS" if report.all_gates_passed else "FAIL"
    auto_decision = (
        "eligible (narrow-scope auto-merge will be enabled)"
        if report.auto_merge_eligible
        else "held for human review"
    )
    lines: list[str] = [
        SCORECARD_MARKER,
        f"## PDF Archive Vetting Scorecard: {verdict}",
        "",
        f"- **PDF integrity gates:** `{verdict}` ({len(report.inspections)} PDF(s) inspected)",
        f"- **Auto-merge decision:** `{auto_decision}`",
        f"- **Changed files:** {len(report.changes)}",
        "",
    ]

    if report.inspections:
        lines.extend(
            [
                "### Inspected PDFs",
                "",
                "| File | Kind | Term | Size | Pages | Markers | Term Match |",
                "| --- | --- | --- | ---: | ---: | --- | --- |",
            ]
        )
        for ins in report.inspections:
            pages_str = str(ins.pages) if ins.pages is not None else "error"
            markers_str = "PASS" if ins.page1_markers_ok else "FAIL"
            term_str = "PASS" if (ins.page1_term_ok and ins.page1_season_year_ok) else "FAIL"
            lines.append(
                f"| `{ins.path}` | {ins.kind} | `{ins.term}` | {format_size(ins.size_bytes)} | "
                f"{pages_str} | {markers_str} | {term_str} |"
            )
        lines.append("")

    lines.extend(
        [
            "### Auto-Merge Eligibility Gates",
            "",
            "| Gate | Status | Result |",
            "| --- | --- | --- |",
        ]
    )
    for g in report.eligibility_gates:
        lines.append(f"| {g.name} | {'PASS' if g.passed else 'FAIL'} | {g.summary} |")

    lines.extend(
        [
            "",
            "### PDF Integrity and Content Gates",
            "",
            "| Gate | Status | Result |",
            "| --- | --- | --- |",
        ]
    )
    for g in report.pdf_gates:
        lines.append(f"| {g.name} | {'PASS' if g.passed else 'FAIL'} | {g.summary} |")

    failed_with_details = [
        g for g in (*report.eligibility_gates, *report.pdf_gates) if not g.passed and g.details
    ]
    if failed_with_details:
        lines.append("")
        lines.append("### Gate Details")
        for g in failed_with_details:
            lines.append("")
            lines.append(f"**{g.name}**")
            for detail in g.details:
                lines.append(f"- `{detail}`")

    lines.append("")
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Vet a madgrades-pdf-archive pull request and emit a scorecard."
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Path to git repository")
    parser.add_argument("--base-ref", type=str, default=None, help="Base git ref for diff")
    parser.add_argument("--head-ref", type=str, default="HEAD", help="Head git ref for diff")
    parser.add_argument("--head-repo", type=str, default=None, help="PR head repo full name")
    parser.add_argument("--base-repo", type=str, default=None, help="PR base repo full name")
    parser.add_argument("--pr-head-branch", type=str, default=None, help="PR head branch name")
    parser.add_argument("--pr-actor", type=str, default=None, help="PR author login")
    parser.add_argument(
        "--check-files",
        type=str,
        default=None,
        help="Comma-separated list of repo-relative PDF paths to inspect as added files",
    )
    parser.add_argument("--markdown-out", type=Path, default=None, help="Write Markdown scorecard")
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON summary")
    parser.add_argument(
        "--no-fail",
        action="store_true",
        help="Exit 0 even when PDF gates fail (useful before posting PR comment)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    repo = args.repo.resolve()

    commit_changes: list[tuple[str, list[FileChange]]] | None = None
    if args.check_files is not None:
        changes = [
            FileChange(status="A", path=p.strip())
            for p in args.check_files.split(",")
            if p.strip()
        ]
    elif args.base_ref:
        changes = git_pr_changes(repo, args.base_ref, args.head_ref)
        commit_changes = git_commit_changes(repo, args.base_ref, args.head_ref)
    else:
        changes = []

    pr_context = PrContext(
        head_repo=args.head_repo or None,
        base_repo=args.base_repo or None,
        head_ref=args.pr_head_branch or None,
        actor=args.pr_actor or None,
    )

    report = vet_pr(
        repo=repo,
        changes=changes,
        pr_context=pr_context,
        commit_changes=commit_changes,
    )
    markdown = render_markdown(report)

    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(markdown, encoding="utf-8")
    else:
        print(markdown)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(asdict(report), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    if not report.all_gates_passed and not args.no_fail:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
