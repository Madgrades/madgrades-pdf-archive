#!/usr/bin/env python3
"""Vets the catalog and DAPIR archives: their manifests, the files they pin and append-only history.

Zero external Python dependencies (Python 3 stdlib + poppler-utils pdfinfo). Catalog PDFs are
release assets, one release per edition, so the manifest in git is what pins them: every row must
match its asset's GitHub-reported sha256 and size. DAPIR workbooks are small and live in git.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Mapping, Sequence

CATALOG_MANIFEST = "catalog/manifest.csv"
CATALOG_HEADER = (
    "edition", "issue", "kind", "revision", "file", "bytes", "sha256", "source_url", "retrieved_on",
)
CATALOG_FILE_RE = re.compile(
    r"^(?P<edition>[0-9]{4}-[0-9]{4})-(?P<issue>fall|spring)-(?P<kind>courses|undergrad)"
    r"(?:-r(?P<revision>[0-9]+))?\.pdf$"
)
CATALOG_SOURCE = "https://guide.wisc.edu/pdf/{edition}-{issue}-{kind}.pdf"
# The smallest archived catalog PDF is about 12 MB; GitHub caps an asset at 2 GiB.
MIN_CATALOG_BYTES = 1024 * 1024
MIN_CATALOG_PAGES = 100
OLD_CATALOG_TITLE = "University of Wisconsin-Madison"

DAPIR_MANIFEST = "dapir/manifest.csv"
DAPIR_HEADER = ("file", "academic_year", "bytes", "sha256", "source_url", "retrieved_on")
DAPIR_FILE_RE = re.compile(r"^dapir/top100/(?P<year>[0-9]{4}-[0-9]{4})-top100\.xlsx$")

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PDFINFO_FIELD_RE = re.compile(r"^(Pages|Title|Creator):\s*(.*?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Asset:
    size: int
    sha256: str | None
    url: str


AssetsFn = Callable[[str], Mapping[str, Asset] | None]
FetchFn = Callable[[str], bytes]
PdfinfoFn = Callable[[Path], dict[str, str]]


def release_tag(edition: str) -> str:
    return f"catalog-{edition}"


def catalog_file_name(edition: str, issue: str, kind: str, revision: int) -> str:
    suffix = "" if revision == 1 else f"-r{revision}"
    return f"{edition}-{issue}-{kind}{suffix}.pdf"


def check_academic_year(value: str) -> str | None:
    m = re.fullmatch(r"([0-9]{4})-([0-9]{4})", value)
    if m is None or int(m.group(2)) != int(m.group(1)) + 1:
        return f"not an academic year like 2025-2026: {value!r}"
    return None


def check_date(value: str) -> str | None:
    try:
        date.fromisoformat(value)
    except ValueError:
        return f"not an ISO date: {value!r}"
    return None


def parse_manifest(text: str, header: Sequence[str]) -> tuple[list[dict[str, str]], list[str]]:
    """Parses a manifest. Its header must match exactly, so a column can't move silently."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or tuple(rows[0]) != tuple(header):
        return [], [f"header must be {','.join(header)}"]
    problems = []
    parsed = []
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            problems.append(f"line {number}: {len(row)} fields, expected {len(header)}")
            continue
        parsed.append(dict(zip(header, row)))
    return parsed, problems


def check_append_only(base_text: str | None, head_text: str | None, path: str) -> list[str]:
    """A manifest may only gain lines at its end: every line on the base must stay as it was."""
    if base_text is None:
        return []
    if head_text is None:
        return [f"{path} was deleted"]
    base_lines = base_text.splitlines()
    head_lines = head_text.splitlines()
    if head_lines[: len(base_lines)] != base_lines:
        return [f"{path}: existing rows were edited, reordered or removed; rows may only be appended"]
    return []


def check_catalog_rows(rows: Sequence[dict[str, str]]) -> list[str]:
    problems = []
    seen: dict[tuple[str, str, str], int] = {}
    for row in rows:
        where = row["file"] or "(no file)"
        for problem in (check_academic_year(row["edition"]), check_date(row["retrieved_on"])):
            if problem:
                problems.append(f"{where}: {problem}")
        if row["issue"] not in ("fall", "spring"):
            problems.append(f"{where}: issue must be fall or spring")
        if row["kind"] not in ("courses", "undergrad"):
            problems.append(f"{where}: kind must be courses or undergrad")
        if not row["revision"].isdigit() or int(row["revision"]) < 1:
            problems.append(f"{where}: revision must be a positive integer")
            continue
        revision = int(row["revision"])
        expected = catalog_file_name(row["edition"], row["issue"], row["kind"], revision)
        if row["file"] != expected:
            problems.append(f"{where}: file must be named {expected}")
        if not row["bytes"].isdigit():
            problems.append(f"{where}: bytes must be an integer")
        if not SHA256_RE.match(row["sha256"]):
            problems.append(f"{where}: sha256 must be 64 lowercase hex digits")
        source = CATALOG_SOURCE.format(**row)
        if row["source_url"] != source:
            problems.append(f"{where}: source_url must be {source}")
        key = (row["edition"], row["issue"], row["kind"])
        previous = seen.get(key, 0)
        if revision != previous + 1:
            problems.append(f"{where}: revision {revision} follows revision {previous}")
        seen[key] = max(previous, revision)
    return problems


def check_catalog_assets(rows: Sequence[dict[str, str]], assets_fn: AssetsFn) -> list[str]:
    """Every row's asset exists with its sha256 and size, and no release holds anything else."""
    problems = []
    by_edition: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        by_edition.setdefault(row["edition"], []).append(row)
    for edition, edition_rows in sorted(by_edition.items()):
        tag = release_tag(edition)
        assets = assets_fn(tag)
        if assets is None:
            problems.append(f"release {tag} does not exist")
            continue
        expected = {row["file"] for row in edition_rows}
        for name in sorted(set(assets) - expected):
            problems.append(f"release {tag} has {name}, which no manifest row pins")
        for row in edition_rows:
            asset = assets.get(row["file"])
            if asset is None:
                problems.append(f"release {tag} is missing {row['file']}")
                continue
            if str(asset.size) != row["bytes"]:
                problems.append(f"{row['file']}: asset is {asset.size} bytes, manifest says {row['bytes']}")
            if asset.sha256 != row["sha256"]:
                problems.append(f"{row['file']}: asset sha256 {asset.sha256}, manifest says {row['sha256']}")
    return problems


def inspect_catalog_pdf(
    row: dict[str, str], data: bytes, pdfinfo_fn: PdfinfoFn
) -> list[str]:
    """Checks a newly archived PDF's bytes: hash, header, page count and CourseLeaf's title."""
    where = row["file"]
    problems = []
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        problems.append(f"{where}: downloaded bytes do not match the manifest sha256")
    if not data.startswith(b"%PDF-"):
        problems.append(f"{where}: missing %PDF- header")
    if len(data) < MIN_CATALOG_BYTES:
        problems.append(f"{where}: {len(data):,} bytes, expected at least {MIN_CATALOG_BYTES:,}")
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(data)
        handle.flush()
        info = pdfinfo_fn(Path(handle.name))
    pages = info.get("Pages", "")
    if not pages.isdigit() or int(pages) < MIN_CATALOG_PAGES:
        problems.append(f"{where}: {pages or 'unknown'} pages, expected at least {MIN_CATALOG_PAGES}")
    # Newer CourseLeaf PDFs are titled after the file Guide serves, e.g. 2025-2026-fall-courses_2;
    # older ones carry the university's name.
    title = info.get("Title", "")
    title_prefix = f"{row['edition']}-{row['issue']}-{row['kind']}"
    if not title.startswith(title_prefix) and title != OLD_CATALOG_TITLE:
        problems.append(
            f"{where}: PDF title {title!r} is neither {OLD_CATALOG_TITLE!r} nor starts with {title_prefix}"
        )
    if info.get("Creator") != "CourseLeaf":
        problems.append(f"{where}: PDF creator {info.get('Creator')!r}, expected CourseLeaf")
    return problems


def check_dapir_rows(
    rows: Sequence[dict[str, str]], files: Mapping[str, bytes]
) -> list[str]:
    """Every workbook under dapir/ is in the manifest with its hash, and every row's file exists."""
    problems = []
    listed = set()
    for row in rows:
        where = row["file"]
        if where in listed:
            problems.append(f"{where}: listed twice")
        listed.add(where)
        m = DAPIR_FILE_RE.match(where)
        if m is None:
            problems.append(f"{where}: must be dapir/top100/<YYYY-YYYY>-top100.xlsx")
            continue
        for problem in (check_academic_year(row["academic_year"]), check_date(row["retrieved_on"])):
            if problem:
                problems.append(f"{where}: {problem}")
        if m.group("year") != row["academic_year"]:
            problems.append(f"{where}: academic_year {row['academic_year']} does not match the name")
        if not row["source_url"].startswith("https://uwmadison.") or "box.com/" not in row["source_url"]:
            problems.append(f"{where}: source_url must be the UW-Madison Box link data.wisc.edu gives")
        data = files.get(where)
        if data is None:
            problems.append(f"{where}: file is missing")
            continue
        if str(len(data)) != row["bytes"]:
            problems.append(f"{where}: file is {len(data)} bytes, manifest says {row['bytes']}")
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            problems.append(f"{where}: sha256 does not match the manifest")
        problems.extend(inspect_top100_workbook(where, row["academic_year"], data))
    for path in sorted(set(files) - listed):
        problems.append(f"{path}: not in {DAPIR_MANIFEST}")
    return problems


def inspect_top100_workbook(where: str, academic_year: str, data: bytes) -> list[str]:
    """The workbook is an xlsx whose strings name the fall term of its academic year."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            strings = archive.read("xl/sharedStrings.xml").decode("utf-8")
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as error:
        return [f"{where}: not a readable xlsx workbook ({error})"]
    fall = f"The 100 Largest Courses in Fall {academic_year[:4]}"
    if fall not in strings:
        return [f"{where}: no sheet titled {fall!r}"]
    return []


def check_path_changes(changes: Sequence[tuple[str, str]]) -> list[str]:
    """Archived files are never modified, renamed or deleted; manifests are checked by content."""
    problems = []
    for status, path in changes:
        if not path.startswith(("catalog/", "dapir/")):
            continue
        if path in (CATALOG_MANIFEST, DAPIR_MANIFEST):
            continue
        if status != "A":
            problems.append(f"{path}: archived files may only be added (git status {status})")
        elif path.startswith("catalog/"):
            problems.append(f"{path}: catalog PDFs are release assets, not files in git")
    return problems


def vet(
    *,
    base: Callable[[str], str | None],
    head: Callable[[str], str | None],
    head_files: Mapping[str, bytes],
    changes: Sequence[tuple[str, str]],
    assets_fn: AssetsFn,
    fetch_fn: FetchFn,
    pdfinfo_fn: PdfinfoFn,
) -> list[str]:
    problems = check_path_changes(changes)

    base_catalog = base(CATALOG_MANIFEST)
    head_catalog = head(CATALOG_MANIFEST)
    problems += check_append_only(base_catalog, head_catalog, CATALOG_MANIFEST)
    if head_catalog is not None:
        rows, parse_problems = parse_manifest(head_catalog, CATALOG_HEADER)
        problems += [f"{CATALOG_MANIFEST}: {p}" for p in parse_problems]
        problems += check_catalog_rows(rows)
        problems += check_catalog_assets(rows, assets_fn)
        known = {line for line in (base_catalog or "").splitlines()}
        new_rows = [row for row, line in zip(rows, head_catalog.splitlines()[1:]) if line not in known]
        for row in new_rows:
            assets = assets_fn(release_tag(row["edition"])) or {}
            asset = assets.get(row["file"])
            if asset is not None:
                problems += inspect_catalog_pdf(row, fetch_fn(asset.url), pdfinfo_fn)

    head_dapir = head(DAPIR_MANIFEST)
    problems += check_append_only(base(DAPIR_MANIFEST), head_dapir, DAPIR_MANIFEST)
    if head_dapir is not None:
        rows, parse_problems = parse_manifest(head_dapir, DAPIR_HEADER)
        problems += [f"{DAPIR_MANIFEST}: {p}" for p in parse_problems]
        problems += check_dapir_rows(rows, head_files)
    elif head_files:
        problems.append(f"files under dapir/ but no {DAPIR_MANIFEST}")
    return problems


def git_show(repo: Path, ref: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{ref}:{path}"],
        capture_output=True, text=True, check=False,
    )
    return result.stdout if result.returncode == 0 else None


def git_changes(repo: Path, base_ref: str, head_ref: str) -> list[tuple[str, str]]:
    out = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-status", "--no-renames", f"{base_ref}...{head_ref}"],
        capture_output=True, text=True, check=True,
    ).stdout
    return [(line.split("\t")[0], line.split("\t")[-1]) for line in out.splitlines() if line]


def dapir_files(repo: Path) -> dict[str, bytes]:
    root = repo / "dapir"
    if not root.is_dir():
        return {}
    return {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.relative_to(repo).as_posix() != DAPIR_MANIFEST
    }


def github_assets(repo_slug: str, token: str | None) -> AssetsFn:
    def fetch(tag: str) -> Mapping[str, Asset] | None:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo_slug}/releases/tags/{tag}",
            headers={"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                release = json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
        assets = {}
        for asset in release.get("assets", []):
            digest = asset.get("digest") or ""
            assets[asset["name"]] = Asset(
                size=asset["size"],
                sha256=digest.removeprefix("sha256:") if digest.startswith("sha256:") else None,
                url=asset["browser_download_url"],
            )
        return assets

    return fetch


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=600) as response:
        return response.read()


def run_pdfinfo(path: Path) -> dict[str, str]:
    result = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, check=False)
    return dict(PDFINFO_FIELD_RE.findall(result.stdout))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--head-ref", default="HEAD")
    parser.add_argument("--github-repo", required=True, help="owner/name holding the catalog releases")
    parser.add_argument("--token", default=None)
    args = parser.parse_args(argv)

    problems = vet(
        base=lambda path: git_show(args.repo, args.base_ref, path),
        head=lambda path: git_show(args.repo, args.head_ref, path),
        head_files=dapir_files(args.repo),
        changes=git_changes(args.repo, args.base_ref, args.head_ref),
        assets_fn=github_assets(args.github_repo, args.token),
        fetch_fn=download,
        pdfinfo_fn=run_pdfinfo,
    )
    for problem in problems:
        print(f"::error::{problem}")
    print(f"{len(problems)} problem(s) in the catalog and DAPIR archives.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
