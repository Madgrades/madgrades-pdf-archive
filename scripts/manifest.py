#!/usr/bin/env python3
"""The archive's edition manifests: adding an edition, and vetting a change against them.

Zero external Python dependencies (Python 3 stdlib + poppler-utils pdfinfo and pdftotext).
docs/DATA-HISTORY.md in Madgrades/madgrades.com is the design. In short:

- manifest/<source>.tsv has one row per edition, append-only. `seq` is archive-wide and only
  grows, so a larger seq was learned later.
- An edition's path names it: a file, or a folder of files. A folder's sha256 is the sha256 of
  its sorted `sha256sum`-style file list.
- A folder may hold a files.tsv instead of large files: each file is then a release asset of the
  `archive-assets` release named by its sha256, and files.tsv pins it.
- Archived files are only ever added.

  manifest.py add SOURCE KEY PATH --url URL --fetched-at TS [--kind K] [--note N]
  manifest.py vet --base-ref REF [--github-repo OWNER/NAME --token T]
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
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Sequence

MANIFEST_DIR = "manifest"
COLUMNS = (
    "seq", "edition_id", "key", "n", "path", "url", "fetched_at", "published_on",
    "sha256", "bytes", "text_sha256", "supersedes", "kind", "note",
)
FILES_TSV = "files.tsv"
FILES_COLUMNS = ("name", "bytes", "sha256", "text_sha256", "url", "asset")
ASSETS_RELEASE = "archive-assets"
KINDS = ("first", "update", "reissue", "correction")
# Folders the manifest governs. grades/ and dir/ join when their backfill lands.
GOVERNED = ("catalog/", "dapir/", "cdr/")

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SOURCE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Period ids for a key, from DATA-HISTORY.md's calendar. Only the kinds in use so far.
KEY_RE = re.compile(r"^(?:term:[0-9]{4}|ay:(?P<start>[0-9]{4})-(?P<end>[0-9]{2}))$")
# Every edition of a source sits under a path that names its key.
SOURCE_PATHS = {
    # A dated folder, such as catalog/2017-18-fall-2017-06-23/, is another build of that edition
    # that was found after it was archived.
    "guide-catalog": re.compile(
        r"^catalog/(?P<year>[0-9]{4}-[0-9]{2})-(?P<issue>fall|spring)(?:-(?P<built>[0-9]{4}-[0-9]{2}-[0-9]{2}))?/$"
    ),
    "dapir-top-100": re.compile(r"^dapir/top-100/(?P<year>[0-9]{4}-[0-9]{2})/[^/]+\.xlsx$"),
    # The publisher replaces the file at one URL, so each fetch's file is named by its date.
    "cdr-major-codes": re.compile(r"^cdr/major-codes/(?P<year>[0-9]{4}-[0-9]{2})/[0-9]{4}-[0-9]{2}-[0-9]{2}-[^/]+\.pdf$"),
}
# A Guide edition's n: the fall edition is 1 and the spring update 2.
GUIDE_ISSUE_N = {"fall": 1, "spring": 2}
PDFINFO_FIELD_RE = re.compile(r"^(Pages|Title|Creator):\s*(.*?)\s*$", re.MULTILINE)
MIN_CATALOG_PAGES = 100
OLD_CATALOG_TITLE = "University of Wisconsin-Madison"


@dataclass(frozen=True)
class Asset:
    size: int
    sha256: str | None
    url: str


# ---------------------------------------------------------------- hashing


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pdf_text(data: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(data)
        handle.flush()
        return subprocess.run(
            ["pdftotext", "-enc", "UTF-8", handle.name, "-"],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", "replace")


def xlsx_text(data: bytes) -> str:
    """Every cell value and shared string, in part order: what changes when the data changes."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = sorted(
            name for name in archive.namelist()
            if name == "xl/sharedStrings.xml" or re.match(r"xl/worksheets/sheet[0-9]+\.xml$", name)
        )
        values = []
        for name in parts:
            xml = archive.read(name).decode("utf-8")
            values += re.findall(r"<(?:t|v)(?:\s[^>]*)?>([^<]*)</(?:t|v)>", xml)
    return "\n".join(values)


def text_sha256(name: str, data: bytes) -> str:
    """A hash of the extracted text, so a byte-only rewrite isn't mistaken for a reissue."""
    if name.endswith(".pdf"):
        return sha256_bytes(pdf_text(data).encode())
    if name.endswith(".xlsx"):
        return sha256_bytes(xlsx_text(data).encode())
    return sha256_bytes(data)


def folder_hash(entries: Sequence[tuple[str, str]]) -> str:
    """sha256 of a sorted `sha256sum`-style list of (name, hash)."""
    listing = "".join(f"{digest}  {name}\n" for name, digest in sorted(entries))
    return sha256_bytes(listing.encode())


# ---------------------------------------------------------------- parsing


def parse_tsv(text: str, columns: Sequence[str]) -> tuple[list[dict[str, str]], list[str]]:
    rows = list(csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE))
    if not rows or tuple(rows[0]) != tuple(columns):
        return [], ["header must be " + "\\t".join(columns)]
    parsed, problems = [], []
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != len(columns):
            problems.append(f"line {number}: {len(row)} fields, expected {len(columns)}")
            continue
        parsed.append(dict(zip(columns, row)))
    return parsed, problems


def format_tsv(rows: Sequence[Mapping[str, str]], columns: Sequence[str]) -> str:
    for row in rows:
        for column in columns:
            if any(c in row[column] for c in "\t\n\r"):
                raise ValueError(f"{column} holds a tab or newline: {row[column]!r}")
    lines = ["\t".join(columns)] + ["\t".join(row[c] for c in columns) for row in rows]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- checks


def check_row(source: str, row: dict[str, str]) -> list[str]:
    """One manifest row on its own: ids, key, path, kind and formats."""
    where = f"{MANIFEST_DIR}/{source}.tsv seq {row['seq']}"
    problems = []
    if not row["seq"].isdigit() or int(row["seq"]) < 1:
        problems.append(f"{where}: seq must be a positive integer")
    if not row["n"].isdigit() or int(row["n"]) < 1:
        return problems + [f"{where}: n must be a positive integer"]
    n = int(row["n"])
    key_match = KEY_RE.match(row["key"])
    if key_match is None:
        problems.append(f"{where}: key {row['key']!r} is not a period id like ay:2025-26 or term:1262")
    elif key_match.group("start") and (int(key_match.group("start")) + 1) % 100 != int(key_match.group("end")):
        problems.append(f"{where}: key {row['key']!r} is not one academic year")
    if row["edition_id"] != f"{source}:{row['key']}:{n}":
        problems.append(f"{where}: edition_id must be {source}:{row['key']}:{n}")
    if row["kind"] not in KINDS:
        problems.append(f"{where}: kind must be one of {', '.join(KINDS)}")
    elif (row["kind"] == "first") != (n == 1):
        problems.append(f"{where}: kind is first exactly when n is 1")
    path_re = SOURCE_PATHS.get(source)
    path_match = path_re.match(row["path"]) if path_re else None
    # A build older than the editions already archived supersedes none of them.
    earlier_build = bool(path_match and "built" in path_match.groupdict() and path_match.group("built"))
    expected_supersedes = "" if n == 1 or earlier_build else f"{source}:{row['key']}:{n - 1}"
    if earlier_build and row["kind"] != "reissue":
        problems.append(f"{where}: a dated build is kind reissue")
    if row["supersedes"] != expected_supersedes:
        problems.append(f"{where}: supersedes must be {expected_supersedes or 'empty'}")
    for column in ("sha256", "text_sha256"):
        if not SHA256_RE.match(row[column]):
            problems.append(f"{where}: {column} must be 64 lowercase hex digits")
    if not row["bytes"].isdigit():
        problems.append(f"{where}: bytes must be an integer")
    if not row["url"].startswith("https://"):
        problems.append(f"{where}: url must be https")
    try:
        datetime.strptime(row["fetched_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        problems.append(f"{where}: fetched_at must be a UTC timestamp like 2026-12-11T17:38:46Z")
    if row["published_on"] and not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", row["published_on"]):
        problems.append(f"{where}: published_on must be a date or empty")
    if path_re is None:
        problems.append(f"{where}: no path rule for source {source}")
    else:
        if path_match is None:
            problems.append(f"{where}: path {row['path']!r} does not follow {path_re.pattern}")
        elif key_match is not None and f"ay:{path_match.group('year')}" != row["key"]:
            problems.append(f"{where}: path {row['path']} does not name key {row['key']}")
        elif source == "guide-catalog" and not earlier_build and GUIDE_ISSUE_N[path_match.group("issue")] != n:
            problems.append(f"{where}: a Guide {path_match.group('issue')} edition is n {GUIDE_ISSUE_N[path_match.group('issue')]}")
    return problems


def check_manifests(
    base: Mapping[str, str], head: Mapping[str, str]
) -> tuple[dict[str, list[dict[str, str]]], set[str], list[str]]:
    """Checks every manifest: format, append-only, seq order. Returns rows, new seqs and problems."""
    problems = []
    rows_by_source: dict[str, list[dict[str, str]]] = {}
    for source in sorted(set(base) - set(head)):
        problems.append(f"{MANIFEST_DIR}/{source}.tsv was deleted")
    base_seqs: set[int] = set()
    for source, text in base.items():
        rows, _ = parse_tsv(text, COLUMNS)
        base_seqs |= {int(r["seq"]) for r in rows if r["seq"].isdigit()}
    seen_seqs: dict[int, str] = {}
    new_seqs: set[str] = set()
    for source, text in sorted(head.items()):
        name = f"{MANIFEST_DIR}/{source}.tsv"
        if not SOURCE_RE.match(source):
            problems.append(f"{name}: source ids are lowercase words joined by hyphens")
        old = base.get(source)
        if old is not None and text.splitlines()[: len(old.splitlines())] != old.splitlines():
            problems.append(f"{name}: existing rows were edited, reordered or removed; rows may only be appended")
        rows, parse_problems = parse_tsv(text, COLUMNS)
        problems += [f"{name}: {p}" for p in parse_problems]
        old_lines = set((old or "").splitlines())
        for row, line in zip(rows, text.splitlines()[1:]):
            problems += check_row(source, row)
            if not row["seq"].isdigit():
                continue
            seq = int(row["seq"])
            if seq in seen_seqs:
                problems.append(f"{name}: seq {seq} is also used in {seen_seqs[seq]}")
            seen_seqs[seq] = name
            if line not in old_lines:
                new_seqs.add(row["seq"])
                if base_seqs and seq <= max(base_seqs):
                    problems.append(f"{name}: new seq {seq} must be above every seq on the base ({max(base_seqs)})")
        editions: dict[str, int] = {}
        for row in rows:
            if row["n"].isdigit():
                n = int(row["n"])
                if n != editions.get(row["key"], 0) + 1:
                    problems.append(f"{name}: {row['edition_id']} follows edition {editions.get(row['key'], 0)} of {row['key']}")
                editions[row["key"]] = n
        rows_by_source[source] = rows
    return rows_by_source, new_seqs, problems


def check_files(
    rows_by_source: Mapping[str, list[dict[str, str]]],
    new_seqs: set[str],
    files: Mapping[str, bytes],
    assets: Mapping[str, Asset] | None,
    fetch: Callable[[str], bytes],
    pdfinfo: Callable[[Path], dict[str, str]],
    text_hash: Callable[[str, bytes], str] = text_sha256,
) -> list[str]:
    """Every governed file belongs to an edition whose hashes match; every asset is pinned."""
    problems = []
    claimed: set[str] = set()
    pinned_assets: set[str] = set()
    for source, rows in rows_by_source.items():
        for row in rows:
            where = row["edition_id"]
            path = row["path"]
            new = row["seq"] in new_seqs
            if path.endswith("/"):
                members = {p: d for p, d in files.items() if p.startswith(path)}
                claimed |= set(members)
                listing = members.get(path + FILES_TSV)
                if listing is None:
                    problems.append(f"{where}: {path}{FILES_TSV} is missing")
                    continue
                entries, parse_problems = parse_tsv(listing.decode("utf-8"), FILES_COLUMNS)
                problems += [f"{path}{FILES_TSV}: {p}" for p in parse_problems]
                extra = set(members) - {path + FILES_TSV}
                for stray in sorted(extra):
                    problems.append(f"{stray}: {where} keeps its files as release assets; only {FILES_TSV} goes in git")
                total = sum(int(e["bytes"]) for e in entries if e["bytes"].isdigit())
                if str(total) != row["bytes"]:
                    problems.append(f"{where}: bytes {row['bytes']}, its files add up to {total}")
                if folder_hash([(e["name"], e["sha256"]) for e in entries]) != row["sha256"]:
                    problems.append(f"{where}: sha256 does not match {path}{FILES_TSV}")
                if folder_hash([(e["name"], e["text_sha256"]) for e in entries]) != row["text_sha256"]:
                    problems.append(f"{where}: text_sha256 does not match {path}{FILES_TSV}")
                for entry in entries:
                    problems += check_asset_entry(source, row, entry, new, assets, fetch, pdfinfo, text_hash)
                    pinned_assets.add(entry["asset"])
            else:
                data = files.get(path)
                claimed.add(path)
                if data is None:
                    problems.append(f"{where}: {path} is missing")
                    continue
                if str(len(data)) != row["bytes"] or sha256_bytes(data) != row["sha256"]:
                    problems.append(f"{where}: {path} does not match its bytes and sha256")
                if new:
                    if text_hash(path, data) != row["text_sha256"]:
                        problems.append(f"{where}: {path} does not match its text_sha256")
                    problems += inspect_file(source, row, path, data, pdfinfo)
    for path in sorted(set(files) - claimed):
        problems.append(f"{path}: belongs to no manifest row")
    if assets is not None:
        for name in sorted(set(assets) - pinned_assets):
            problems.append(f"release {ASSETS_RELEASE} has {name}, which no files.tsv pins")
    return problems


def check_asset_entry(source, row, entry, new, assets, fetch, pdfinfo, text_hash) -> list[str]:
    where = f"{row['path']}{FILES_TSV} {entry['name']}"
    problems = []
    if not SHA256_RE.match(entry["sha256"]) or entry["asset"] != f"{entry['sha256']}{Path(entry['name']).suffix}":
        return [f"{where}: asset must be named by its sha256, e.g. <sha256>{Path(entry['name']).suffix}"]
    if assets is None:
        return [f"{where}: release {ASSETS_RELEASE} does not exist"]
    asset = assets.get(entry["asset"])
    if asset is None:
        return [f"{where}: release {ASSETS_RELEASE} is missing {entry['asset']}"]
    if str(asset.size) != entry["bytes"] or asset.sha256 != entry["sha256"]:
        problems.append(f"{where}: asset is {asset.size} bytes, sha256 {asset.sha256}; files.tsv disagrees")
    if new:
        data = fetch(asset.url)
        if sha256_bytes(data) != entry["sha256"]:
            problems.append(f"{where}: downloaded bytes do not match its sha256")
        elif text_hash(entry["name"], data) != entry["text_sha256"]:
            # pdftotext's output changes between poppler versions (22.02 and 26.01 differ on some
            # undergrad PDFs), so a PDF's text hash only holds for the poppler that recorded it.
            # The sha256 above already pins the bytes.
            if entry["name"].endswith(".pdf"):
                print(f"::warning::{where}: text_sha256 differs with this poppler", file=sys.stderr)
            else:
                problems.append(f"{where}: text_sha256 does not match")
        problems += inspect_file(source, row, entry["name"], data, pdfinfo)
    return problems


def inspect_file(source, row, name, data, pdfinfo) -> list[str]:
    """Checks that a new file is what its source publishes."""
    where = f"{row['edition_id']} {name}"
    if source == "guide-catalog":
        m = re.match(r"^(courses|undergrad)\.pdf$", name)
        if m is None:
            return [f"{where}: Guide files are named courses.pdf or undergrad.pdf"]
        if not data.startswith(b"%PDF-"):
            return [f"{where}: missing %PDF- header"]
        with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
            handle.write(data)
            handle.flush()
            info = pdfinfo(Path(handle.name))
        problems = []
        pages = info.get("Pages", "")
        if not pages.isdigit() or int(pages) < MIN_CATALOG_PAGES:
            problems.append(f"{where}: {pages or 'unknown'} pages, expected at least {MIN_CATALOG_PAGES}")
        if info.get("Creator") != "CourseLeaf":
            problems.append(f"{where}: PDF creator {info.get('Creator')!r}, expected CourseLeaf")
        # Titles vary: "2025-2026-fall-courses_2", "2022-2023_spring_undergraduate", "University of
        # Wisconsin-Madison 2020-2021 Fall edition", a spring update titled as its fall edition. A
        # title that names a year must name this one.
        start = int(row["key"][3:7])
        title = info.get("Title", "")
        named = re.search(r"(?<![0-9])(20[0-9]{2})[-_ ](?:20)?([0-9]{2})(?![0-9])", title)
        if named and (int(named.group(1)) != start or int(named.group(2)) != (start + 1) % 100):
            problems.append(f"{where}: PDF title {title!r} names another year than {row['key'][3:]}")
        if not named and not title.startswith(OLD_CATALOG_TITLE):
            problems.append(f"{where}: PDF title {title!r} names no year and isn't {OLD_CATALOG_TITLE!r}")
        return problems
    if source == "cdr-major-codes":
        if not data.startswith(b"%PDF-"):
            return [f"{where}: missing %PDF- header"]
        text = " ".join(pdf_text(data).split())
        year = f"{row['key'][3:7]}-{row['key'][8:10]}"
        problems = []
        if "Institutional List of CDR Major Codes" not in text:
            problems.append(f"{where}: not the Institutional List of CDR Major Codes")
        if f"{year} Academic Year" not in text:
            problems.append(f"{where}: not for the {year} academic year")
        return problems
    if source == "dapir-top-100":
        try:
            text = xlsx_text(data)
        except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as error:
            return [f"{where}: not a readable xlsx workbook ({error})"]
        fall = f"The 100 Largest Courses in Fall {row['key'][3:7]}"
        return [] if fall in text else [f"{where}: no sheet titled {fall!r}"]
    return []


def check_changes(changes: Sequence[tuple[str, str]], sources_text: str | None, sources: Sequence[str]) -> list[str]:
    problems = []
    for status, path in changes:
        if path.startswith(GOVERNED) and status != "A":
            problems.append(f"{path}: archived files may only be added (git status {status})")
        if path.startswith(f"{MANIFEST_DIR}/") and status not in ("A", "M"):
            problems.append(f"{path}: manifests may only be added or appended to (git status {status})")
    for source in sources:
        if sources_text is None or f'id: "{source}"' not in sources_text:
            problems.append(f"source {source} has a manifest but no entry in sources.textproto")
    return problems


# ---------------------------------------------------------------- git and GitHub


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)


def manifests_at(repo: Path, ref: str) -> dict[str, str]:
    listing = git(repo, "ls-tree", "--name-only", f"{ref}:{MANIFEST_DIR}")
    if listing.returncode != 0:
        return {}
    out = {}
    for name in listing.stdout.decode().split():
        if name.endswith(".tsv"):
            out[name[:-4]] = git(repo, "show", f"{ref}:{MANIFEST_DIR}/{name}").stdout.decode("utf-8")
    return out


def governed_files(repo: Path, ref: str) -> dict[str, bytes]:
    listing = git(repo, "ls-tree", "-r", "--name-only", ref, "--", *GOVERNED).stdout.decode()
    return {path: git(repo, "show", f"{ref}:{path}").stdout for path in listing.split("\n") if path}


def github_assets(repo_slug: str, token: str | None) -> Mapping[str, Asset] | None:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo_slug}/releases/tags/{ASSETS_RELEASE}",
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


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=600) as response:
        return response.read()


def run_pdfinfo(path: Path) -> dict[str, str]:
    result = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, check=False)
    return dict(PDFINFO_FIELD_RE.findall(result.stdout))


# ---------------------------------------------------------------- commands


def vet(args: argparse.Namespace) -> int:
    base = manifests_at(args.repo, args.base_ref)
    head = manifests_at(args.repo, args.head_ref)
    rows, new_seqs, problems = check_manifests(base, head)
    diff = git(args.repo, "diff", "--name-status", "--no-renames", f"{args.base_ref}...{args.head_ref}")
    changes = [(line.split("\t")[0], line.split("\t")[-1]) for line in diff.stdout.decode().splitlines() if line]
    sources_text = git(args.repo, "show", f"{args.head_ref}:sources.textproto")
    problems += check_changes(changes, sources_text.stdout.decode() if sources_text.returncode == 0 else None, sorted(head))
    needs_assets = any(row["path"].endswith("/") for source_rows in rows.values() for row in source_rows)
    assets = github_assets(args.github_repo, args.token) if needs_assets else {}
    problems += check_files(rows, new_seqs, governed_files(args.repo, args.head_ref), assets, download, run_pdfinfo)
    for problem in problems:
        print(f"::error::{problem}")
    print(f"{len(problems)} problem(s) in the manifests and the files they pin.")
    return 1 if problems else 0


def add(args: argparse.Namespace) -> int:
    """Appends one edition's row, hashing its file or folder. A folder's files go to files.tsv."""
    repo = args.repo
    manifest_path = repo / MANIFEST_DIR / f"{args.source}.tsv"
    rows = parse_tsv(manifest_path.read_text(), COLUMNS)[0] if manifest_path.exists() else []
    all_seqs = [
        int(r["seq"]) for p in (repo / MANIFEST_DIR).glob("*.tsv") for r in parse_tsv(p.read_text(), COLUMNS)[0]
    ]
    n = 1 + max((int(r["n"]) for r in rows if r["key"] == args.key), default=0)
    if args.path.endswith("/"):
        folder = repo / args.path
        entries = []
        for item in args.file:
            local, url = item.split("=", 1)
            data = Path(local).read_bytes()
            digest = sha256_bytes(data)
            name = Path(local).name
            entries.append({
                "name": name, "bytes": str(len(data)), "sha256": digest,
                "text_sha256": text_sha256(name, data), "url": url,
                "asset": f"{digest}{Path(name).suffix}",
            })
        entries.sort(key=lambda e: e["name"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / FILES_TSV).write_text(format_tsv(entries, FILES_COLUMNS))
        size = sum(int(e["bytes"]) for e in entries)
        digest = folder_hash([(e["name"], e["sha256"]) for e in entries])
        text_digest = folder_hash([(e["name"], e["text_sha256"]) for e in entries])
    else:
        data = (repo / args.path).read_bytes()
        size, digest, text_digest = len(data), sha256_bytes(data), text_sha256(args.path, data)
    row = {
        "seq": str(max(all_seqs, default=0) + 1),
        "edition_id": f"{args.source}:{args.key}:{n}",
        "key": args.key, "n": str(n), "path": args.path, "url": args.url,
        "fetched_at": args.fetched_at, "published_on": args.published_on or "",
        "sha256": digest, "bytes": str(size), "text_sha256": text_digest,
        "supersedes": "" if n == 1 or re.search(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}/$", args.path) else f"{args.source}:{args.key}:{n - 1}",
        "kind": args.kind or ("first" if n == 1 else "update"), "note": args.note or "",
    }
    problems = check_row(args.source, row)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    manifest_path.parent.mkdir(exist_ok=True)
    manifest_path.write_text(format_tsv([*rows, row], COLUMNS))
    print(f"{row['edition_id']} seq {row['seq']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path("."))
    commands = parser.add_subparsers(dest="command", required=True)
    vet_parser = commands.add_parser("vet")
    vet_parser.add_argument("--base-ref", required=True)
    vet_parser.add_argument("--head-ref", default="HEAD")
    vet_parser.add_argument("--github-repo", default="Madgrades/madgrades-pdf-archive")
    vet_parser.add_argument("--token", default=None)
    add_parser = commands.add_parser("add")
    add_parser.add_argument("source")
    add_parser.add_argument("key", help="a period id, e.g. ay:2025-26")
    add_parser.add_argument("path", help="the edition's file, or its folder ending in /")
    add_parser.add_argument("--url", required=True)
    add_parser.add_argument("--fetched-at", required=True)
    add_parser.add_argument("--published-on")
    add_parser.add_argument("--kind", choices=KINDS)
    add_parser.add_argument("--note")
    add_parser.add_argument("--file", action="append", default=[], help="LOCAL=URL, for a folder edition")
    args = parser.parse_args(argv)
    return vet(args) if args.command == "vet" else add(args)


if __name__ == "__main__":
    sys.exit(main())
