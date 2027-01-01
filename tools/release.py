"""Build, pack, hash and record a release from one set of facts.

Commands:
    prepare --tag <tag> [--date YYYY-MM-DD] [--body PATH]
    render --tag <tag>
    published --tag <tag> --release-id N --published-at YYYY-MM-DDTHH:MM:SSZ

prepare checks the local git state, runs the unit tests, the UI smoke check
and the source self-test, builds the one-folder app with PyInstaller, packs it
into an application ZIP, packs the source ZIP from the tag with git archive,
hashes the files and writes every release record from one facts file:
release/<tag>/release.json.

The first prepare run without release/<tag>/NOTES_BODY.md writes a notes
skeleton and stops. Edit the skeleton, then run prepare again.

From the facts file, the commands render or rewrite every record:
    release/<tag>/SHA256SUMS.txt
    release/<tag>/PRE_RELEASE_NOTES.md      (from release/<tag>/NOTES_BODY.md)
    release/<tag>/GITHUB_PUBLISH.md
    README.md                              (marker blocks at the end and under "## Download")
    docs/PRE_RELEASE_CHECKLIST.md          (marker block at the end)

Placeholders for NOTES_BODY.md use double braces, for example {{tag}} or
{{download_table}}. {{download_table}} is required; {{source_section}} is
optional. Inline placeholders: tag, version, tag_object, commit,
short_commit, branch, date, date_iso, release_url, source_files, unit_tests,
smoke_checks, self_test_checks, exe_name, exe_download_name, exe_size,
exe_mib, exe_sha256, zip_name, zip_size, zip_mib, zip_sha256, sums_name,
sums_size and sums_sha256. For new releases, exe_name, exe_download_name,
exe_size, exe_mib and exe_sha256 describe the application ZIP asset
(Universal Download Link Resolver.zip); for older facts they still describe
the single executable. The publication placeholders release_id, published_at
and published_date cannot be used in release notes; release notes are written
before publication.

README.md keeps its CRLF line endings. The other records use LF.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vikingfile_resolver import __version__  # noqa: E402
from vikingfile_resolver.updates import RELEASES_REPO, parse_version  # noqa: E402

SCHEMA = 1
EXE_NAME = "Universal Download Link Resolver.exe"
INSTALLER_LAUNCHER_NAME = "Install Universal Download Link Resolver.cmd"
APP_DIR_NAME = "Universal Download Link Resolver"
APP_ZIP_NAME = "Universal Download Link Resolver.zip"
ZIP_PREFIX = "universal-download-link-resolver"
SUMS_NAME = "SHA256SUMS.txt"
NOTES_NAME = "PRE_RELEASE_NOTES.md"
NOTES_BODY_NAME = "NOTES_BODY.md"
PUBLISH_GUIDE_NAME = "GITHUB_PUBLISH.md"
FACTS_NAME = "release.json"
SPEC_NAME = "Universal Download Link Resolver.spec"
DISCLAIMER_PREFIX = "This is an independent helper."
CURRENT_START = "<!-- release-current:start -->"
CURRENT_END = "<!-- release-current:end -->"
COMMAND_TIMEOUT_SECONDS = 1800

PUBLISHED_PLACEHOLDERS = ("release_id", "published_at", "published_date")
BLOCK_PLACEHOLDERS = ("download_table", "source_section")
INLINE_PLACEHOLDERS = (
    "tag",
    "version",
    "tag_object",
    "commit",
    "short_commit",
    "branch",
    "date",
    "date_iso",
    "release_url",
    "source_files",
    "unit_tests",
    "smoke_checks",
    "self_test_checks",
    "exe_name",
    "exe_download_name",
    "exe_size",
    "exe_mib",
    "exe_sha256",
    "zip_name",
    "zip_size",
    "zip_mib",
    "zip_sha256",
    "sums_name",
    "sums_size",
    "sums_sha256",
)
KNOWN_PLACEHOLDERS = frozenset(INLINE_PLACEHOLDERS + BLOCK_PLACEHOLDERS)

_PLACEHOLDER_RE = re.compile(r"\{\{([^{}]*)\}\}")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_RELEASE_ID_RE = re.compile(r"^[0-9]{1,20}$")


class ReleaseError(Exception):
    """A release step that stopped with a message for the user."""


@dataclass(frozen=True)
class PrepareOutcome:
    """Result of prepare: either the release facts or the path of the notes skeleton."""

    facts: dict | None
    notes_template: Path | None = None


# ---------------------------------------------------------------------------
# Small validators and formatters
# ---------------------------------------------------------------------------


def validate_tag(tag: object) -> object:
    """Return the parsed version for a release tag such as v2.2.0-pre.4."""
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ReleaseError(
            f"Tag {tag!r} must start with 'v' (for example v2.2.0 or v2.2.0-pre.4)."
        )
    parsed = parse_version(tag)
    if parsed is None or "v" + parsed.text != tag:
        raise ReleaseError(
            f"Tag {tag!r} is not a valid version tag. Use v followed by major.minor.patch and "
            "an optional pre-release part, for example v2.2.0 or v2.2.0-pre.4, with no build metadata."
        )
    return parsed


def validate_date(text: object) -> str:
    """Return a checked YYYY-MM-DD date string."""
    if not isinstance(text, str) or not _DATE_RE.match(text):
        raise ReleaseError(f"Date {text!r} is not valid. Use YYYY-MM-DD, for example 2026-12-27.")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ReleaseError(f"Date {text!r} is not a real calendar date: {exc}") from exc
    return text


def validate_timestamp(text: object) -> str:
    """Return a checked GitHub published_at value such as 2026-12-27T10:00:00Z."""
    if not isinstance(text, str) or not _TIMESTAMP_RE.match(text):
        raise ReleaseError(
            f"Published time {text!r} is not valid. Use UTC in the form YYYY-MM-DDTHH:MM:SSZ."
        )
    try:
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ReleaseError(f"Published time {text!r} is not a real time: {exc}") from exc
    return text


def validate_release_id(value: object) -> int:
    """Return a checked positive GitHub release id."""
    if isinstance(value, bool):
        raise ReleaseError("Release id must be a positive whole number.")
    text = str(value).strip() if isinstance(value, (int, str)) else ""
    if not _RELEASE_ID_RE.match(text) or int(text) <= 0:
        raise ReleaseError(f"Release id {value!r} is not a positive whole number.")
    return int(text)


def format_date(iso_date: str) -> str:
    value = date.fromisoformat(iso_date)
    return f"{value.strftime('%B')} {value.day}, {value.year}"


def format_size(size: int) -> str:
    return f"{size:,}"


def format_mib(size: int) -> str:
    return f"{size / (1024 * 1024):,.1f} MiB"


def release_url(tag: str) -> str:
    return f"https://github.com/{RELEASES_REPO}/releases/tag/{tag}"


def source_zip_name(version: str) -> str:
    return f"{ZIP_PREFIX}-{version}-source.zip"


def asset_download_name(name: str) -> str:
    """Return the GitHub asset name: spaces become dots."""
    return name.replace(" ", ".")


def package_is_zip(facts: dict) -> bool:
    """True when the app asset is the one-folder ZIP instead of a legacy single executable."""
    return facts["assets"]["exe"]["name"] == APP_ZIP_NAME


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_document(path: Path) -> tuple[str, str]:
    """Return the text with LF endings and the line ending the file uses."""
    raw = Path(path).read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    return raw.decode("utf-8").replace("\r\n", "\n"), newline


def write_document(path: Path, text: str, newline: str) -> None:
    normalized = text.replace("\r\n", "\n")
    data = normalized.replace("\n", newline).encode("utf-8")
    Path(path).write_bytes(data)


def _read_required(path: Path, root: Path) -> tuple[str, str]:
    if not path.is_file():
        raise ReleaseError(f"Missing document {_relative(path, root)}.")
    return read_document(path)


def _relative(path: Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(path)


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# ---------------------------------------------------------------------------
# Notes template, sums and generated text
# ---------------------------------------------------------------------------


def check_notes_body(body: str) -> None:
    """Check the author notes template before any build step runs."""
    if "{{download_table}}" not in body:
        raise ReleaseError(
            f"{NOTES_BODY_NAME} must contain {{{{download_table}}}} where the asset table goes."
        )
    for match in _PLACEHOLDER_RE.finditer(body):
        name = match.group(1).strip()
        if name in PUBLISHED_PLACEHOLDERS:
            raise ReleaseError(
                f"{NOTES_BODY_NAME}: {{{{{name}}}}} can only be used after publication; "
                "release notes are written before publication."
            )
        if name not in KNOWN_PLACEHOLDERS:
            raise ReleaseError(f"{NOTES_BODY_NAME}: Unknown placeholder {{{{{match.group(1)}}}}}.")
    rest = _PLACEHOLDER_RE.sub("", body)
    if "{{" in rest or "}}" in rest:
        raise ReleaseError(f"{NOTES_BODY_NAME} contains an unclosed {{{{ or }}}} placeholder.")


def download_table(facts: dict) -> str:
    assets = facts["assets"]
    exe = assets["exe"]
    zipped = assets["zip"]
    sums = assets["sums"]
    kind = "application ZIP" if package_is_zip(facts) else "executable"
    lines = [
        "| File | Size | SHA-256 |",
        "| --- | --- | --- |",
        f"| `{exe['name']}` (download name: `{asset_download_name(exe['name'])}`) | {format_size(exe['size'])} bytes "
        f"({format_mib(exe['size'])}) | `{exe['sha256']}` |",
        f"| `{zipped['name']}` | {format_size(zipped['size'])} bytes ({format_mib(zipped['size'])}) | "
        f"`{zipped['sha256']}` |",
        f"| `{SUMS_NAME}` | {format_size(sums['size'])} bytes | Text file with the SHA-256 of the {kind} "
        "and the source ZIP |",
    ]
    return "\n".join(lines)


def source_section(facts: dict) -> str:
    kind = "pre-release tag" if facts["prerelease"] else "tag"
    return (
        f"The source archive matches the local {kind} `{facts['tag']}` (commit `{facts['commit'][:7]}`) "
        f"on branch `{facts['branch']}` and has the same {facts['source_files']:,} files as the tree at that tag."
    )


def placeholder_values(facts: dict) -> dict[str, str]:
    assets = facts["assets"]
    exe = assets["exe"]
    exe_download = asset_download_name(exe["name"])
    zipped = assets["zip"]
    sums = assets["sums"]
    date_iso = facts["date"]
    return {
        "tag": facts["tag"],
        "version": facts["version"],
        "tag_object": facts["tag_object"],
        "commit": facts["commit"],
        "short_commit": facts["commit"][:7],
        "branch": facts["branch"],
        "date": format_date(date_iso),
        "date_iso": date_iso,
        "release_url": release_url(facts["tag"]),
        "source_files": str(facts["source_files"]),
        "unit_tests": str(facts["unit_tests"]),
        "smoke_checks": str(facts["smoke_checks"]),
        "self_test_checks": str(facts["self_test_checks"]),
        "exe_name": exe["name"],
        "exe_download_name": exe_download,
        "exe_size": format_size(exe["size"]),
        "exe_mib": format_mib(exe["size"]),
        "exe_sha256": exe["sha256"],
        "zip_name": zipped["name"],
        "zip_size": format_size(zipped["size"]),
        "zip_mib": format_mib(zipped["size"]),
        "zip_sha256": zipped["sha256"],
        "sums_name": SUMS_NAME,
        "sums_size": format_size(sums["size"]),
        "sums_sha256": sums["sha256"],
        "download_table": download_table(facts),
        "source_section": source_section(facts),
    }


def fill_placeholders(template: str, facts: dict) -> str:
    values = placeholder_values(facts)

    def replace(match: re.Match) -> str:
        name = match.group(1).strip()
        if name in PUBLISHED_PLACEHOLDERS:
            raise ReleaseError(
                f"Placeholder {{{{{name}}}}} can only be used after publication; "
                "release notes are written before publication."
            )
        if name not in values:
            raise ReleaseError(f"Unknown placeholder {{{{{match.group(1)}}}}}.")
        return values[name]

    return _PLACEHOLDER_RE.sub(replace, template)


def render_notes(facts: dict, body: str) -> bytes:
    check_notes_body(body)
    filled = fill_placeholders(body, facts).strip()
    if not filled:
        raise ReleaseError(f"{NOTES_BODY_NAME} is empty after filling placeholders.")
    title = f"# Universal Download Link Resolver {facts['tag']}"
    return (title + "\n\n" + filled + "\n").encode("utf-8")


def notes_skeleton() -> str:
    return (
        "<!-- Replace this note with the release notes. Keep the download table placeholder below\n"
        "     and, if useful, the source section placeholder. The title is added from the tag.\n"
        "     Other placeholders: tag, version, date, date_iso, release_url, commit, short_commit,\n"
        "     tag_object, branch, source_files, unit_tests, smoke_checks, self_test_checks,\n"
        "     exe_name, exe_download_name, exe_size, exe_mib, exe_sha256, zip_name, zip_size,\n"
        "     zip_mib, zip_sha256, sums_name, sums_size, sums_sha256.\n"
        "     Write placeholders with double braces, for example {{tag}}. -->\n"
        "\n"
        "## Download\n"
        "\n"
        "{{download_table}}\n"
        "\n"
        "## What is in this release\n"
        "\n"
        "- Add the user-facing changes here.\n"
        "\n"
        "{{source_section}}\n"
    )


def render_sums(facts: dict) -> bytes:
    assets = facts["assets"]
    lines = [
        f"{assets['exe']['sha256']}  {assets['exe']['name']}",
        f"{assets['zip']['sha256']}  {assets['zip']['name']}",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Facts validation
# ---------------------------------------------------------------------------


def validate_facts(facts: object) -> dict:
    """Check a facts object loaded from release.json and return it."""
    if not isinstance(facts, dict):
        raise ReleaseError("release.json must hold a JSON object.")
    if facts.get("schema") != SCHEMA:
        raise ReleaseError(
            f"release.json has schema {facts.get('schema')!r}; this script reads schema {SCHEMA}."
        )
    tag = facts.get("tag")
    parsed = validate_tag(tag)
    if facts.get("version") != parsed.text:
        raise ReleaseError(f"release.json version {facts.get('version')!r} does not match tag {tag}.")
    if facts.get("prerelease") is not bool(parsed.prerelease):
        raise ReleaseError(f"release.json prerelease flag does not match tag {tag}.")
    for key in ("tag_object", "commit"):
        value = facts.get(key)
        if not isinstance(value, str) or not _HEX40_RE.match(value):
            raise ReleaseError(f"release.json {key} must be a full 40-character commit hash.")
    branch = facts.get("branch")
    if not isinstance(branch, str) or not branch or any(ch.isspace() for ch in branch):
        raise ReleaseError("release.json branch must be a branch name without spaces.")
    validate_date(facts.get("date"))
    for key in ("source_files", "unit_tests", "smoke_checks", "self_test_checks"):
        if not _positive_int(facts.get(key)):
            raise ReleaseError(f"release.json {key} must be a positive whole number.")
    assets = facts.get("assets")
    if not isinstance(assets, dict):
        raise ReleaseError("release.json assets must be an object.")
    expected = {
        "exe": (EXE_NAME, APP_ZIP_NAME),
        "zip": (source_zip_name(parsed.text),),
        "sums": (SUMS_NAME,),
        "notes": (NOTES_NAME,),
    }
    for key, names in expected.items():
        asset = assets.get(key)
        if not isinstance(asset, dict):
            raise ReleaseError(f"release.json assets.{key} must be an object.")
        if asset.get("name") not in names:
            if len(names) == 1:
                raise ReleaseError(f"release.json assets.{key}.name must be {names[0]!r}.")
            raise ReleaseError(
                f"release.json assets.{key}.name must be {names[0]!r} or {names[1]!r}."
            )
        if not _positive_int(asset.get("size")):
            raise ReleaseError(f"release.json assets.{key}.size must be a positive whole number.")
        digest = asset.get("sha256")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            raise ReleaseError(f"release.json assets.{key}.sha256 must be a 64-character SHA-256 value.")
    published = facts.get("published")
    if published is not None:
        if not isinstance(published, dict):
            raise ReleaseError("release.json published must be null or an object.")
        release_id = published.get("release_id")
        if isinstance(release_id, bool) or not isinstance(release_id, int) or release_id <= 0:
            raise ReleaseError("release.json published.release_id must be a positive whole number.")
        published_at = validate_timestamp(published.get("published_at"))
        if published.get("published_date") != published_at[:10]:
            raise ReleaseError("release.json published.published_date does not match published_at.")
        if published_at[:10] < facts["date"]:
            raise ReleaseError(
                f"release.json published.published_at {published_at} is earlier than the release date {facts['date']}."
            )
    return facts


def load_facts(root: Path, tag: str) -> dict:
    path = Path(root) / "release" / tag / FACTS_NAME
    if not path.is_file():
        raise ReleaseError(f"Missing release/{tag}/{FACTS_NAME}. Run prepare --tag {tag} first.")
    try:
        facts = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError(f"Could not read release/{tag}/{FACTS_NAME}: {exc}") from exc
    facts = validate_facts(facts)
    if facts["tag"] != tag:
        raise ReleaseError(f"release/{tag}/{FACTS_NAME} is for tag {facts['tag']}, not {tag}.")
    return facts


def save_facts(root: Path, facts: dict) -> None:
    folder = Path(root) / "release" / facts["tag"]
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(facts, indent=2, ensure_ascii=False) + "\n"
    (folder / FACTS_NAME).write_bytes(text.encode("utf-8"))


def earlier_release_folders(root: Path, tag: str) -> list[str]:
    release_root = Path(root) / "release"
    if not release_root.is_dir():
        return []
    names = []
    for entry in sorted(release_root.iterdir(), key=lambda path: path.name):
        if not entry.is_dir() or entry.name == tag:
            continue
        if (entry / PUBLISH_GUIDE_NAME).is_file() or (entry / FACTS_NAME).is_file():
            names.append(entry.name)
    return names


def latest_published_facts(root: Path, current: dict) -> dict | None:
    """Return the highest published facts: the current facts or another release.json."""
    candidates = []
    if current.get("published"):
        candidates.append(current)
    release_root = Path(root) / "release"
    if release_root.is_dir():
        for entry in sorted(release_root.glob(f"*/{FACTS_NAME}")):
            if entry.parent.name == current["tag"]:
                continue
            try:
                other = validate_facts(json.loads(entry.read_text(encoding="utf-8")))
            except (OSError, ValueError, ReleaseError, TypeError):
                continue
            if other.get("published"):
                candidates.append(other)
    best = None
    for facts in candidates:
        if best is None or parse_version(facts["tag"]) > parse_version(best["tag"]):
            best = facts
    return best


# ---------------------------------------------------------------------------
# README, checklist and publish guide
# ---------------------------------------------------------------------------


def replace_marked_block(
    text: str, start_marker: str, end_marker: str, body: str, label: str
) -> str | None:
    """Replace the lines between two marker lines. Return None when neither marker exists."""
    start_at = text.find(start_marker)
    end_at = text.find(end_marker)
    if start_at == -1 and end_at == -1:
        return None
    if start_at == -1 or end_at == -1 or end_at < start_at:
        raise ReleaseError(f"{label}: the markers {start_marker} and {end_marker} must appear once, in order.")
    if text.find(start_marker, start_at + 1) != -1 or text.find(end_marker, end_at + 1) != -1:
        raise ReleaseError(f"{label}: the markers {start_marker} and {end_marker} appear more than once.")
    start_line = text.rfind("\n", 0, start_at) + 1
    end_line_end = text.find("\n", end_at)
    if end_line_end == -1:
        end_line_end = len(text)
    if text[start_line:start_at].strip() or text[end_at + len(end_marker) : end_line_end].strip():
        raise ReleaseError(f"{label}: the markers {start_marker} and {end_marker} must be on their own lines.")
    return text[:start_line] + f"{start_marker}\n{body}\n{end_marker}" + text[end_line_end:]


def tag_record_heading(facts: dict) -> str:
    published = facts.get("published")
    if published:
        phrase = f"published {format_date(published['published_date'])}"
    else:
        phrase = f"prepared {format_date(facts['date'])}, not yet published"
    return f"Release record `{facts['tag']}` ({phrase}):"


def tag_record_body(facts: dict) -> str:
    tag = facts["tag"]
    assets = facts["assets"]
    exe = assets["exe"]
    exe_is_zip = package_is_zip(facts)
    zipped = assets["zip"]
    sums = assets["sums"]
    notes = assets["notes"]
    published = facts.get("published")
    lines = []
    if published:
        kind = "pre-release" if facts["prerelease"] else "release"
        lines.append(
            f"- **Release:** [Universal Download Link Resolver {tag}]({release_url(tag)}) was published as a "
            f"{kind} on {format_date(published['published_date'])} (release id `{published['release_id']}`, "
            f"`{published['published_at']}`)."
        )
    else:
        lines.append(
            f"- **Release:** prepared locally on {format_date(facts['date'])}; not yet published to GitHub."
        )
    lines.append(
        f"- **Tag and commit:** annotated tag `{tag}` (tag object `{facts['tag_object']}`) points to commit "
        f"`{facts['commit']}` (`{facts['commit'][:7]}`) on branch `{facts['branch']}`. "
        f"The source archive holds the same {facts['source_files']:,} files as the tree at that tag."
    )
    lines.append(
        f"- **Assets:** `{exe['name']}` (download name `{asset_download_name(exe['name'])}`), {format_size(exe['size'])} bytes "
        f"({format_mib(exe['size'])}), SHA-256 `{exe['sha256']}`; `{zipped['name']}`, {format_size(zipped['size'])} bytes "
        f"({format_mib(zipped['size'])}), SHA-256 `{zipped['sha256']}`; `{SUMS_NAME}`, {format_size(sums['size'])} bytes, "
        f"SHA-256 `{sums['sha256']}`; `{NOTES_NAME}`, {format_size(notes['size'])} bytes, SHA-256 `{notes['sha256']}`."
    )
    lines.append(
        f"- **Checks at preparation:** all **{facts['unit_tests']} unit tests** pass, `tools\\ui_smoke.py` passes all "
        f"**{facts['smoke_checks']} checks**, and the source `--self-test` passes all **{facts['self_test_checks']} checks**."
    )
    held = "the application ZIP" if exe_is_zip else "the executable"
    lines.append(
        f"- **Release folder:** `release/{tag}/` (ignored by git) holds {held}, source ZIP, notes "
        f"(`{NOTES_NAME}`), checksums (`{SUMS_NAME}`), `{FACTS_NAME}` facts and publish instructions (`{PUBLISH_GUIDE_NAME}`)."
    )
    return "\n".join(lines)


def render_readme_record(text: str, facts: dict) -> str:
    tag = facts["tag"]
    start = f"<!-- release-record:{tag}:start -->"
    end = f"<!-- release-record:{tag}:end -->"
    inner = f"{tag_record_heading(facts)}\n\n{tag_record_body(facts)}"
    replaced = replace_marked_block(text, start, end, inner, "README.md")
    if replaced is not None:
        return replaced
    block = f"{start}\n{inner}\n{end}"
    marker = "\n" + DISCLAIMER_PREFIX
    index = text.rfind(marker)
    if index == -1:
        return text.rstrip("\n") + "\n\n" + block + "\n"
    return text[:index] + "\n" + block + "\n\n" + text[index + 1 :]


def render_checklist_record(text: str, facts: dict) -> str:
    tag = facts["tag"]
    start = f"<!-- release-record:{tag}:start -->"
    end = f"<!-- release-record:{tag}:end -->"
    heading = "## " + tag_record_heading(facts)[:-1]
    inner = f"{heading}\n\n{tag_record_body(facts)}"
    replaced = replace_marked_block(text, start, end, inner, "docs/PRE_RELEASE_CHECKLIST.md")
    if replaced is not None:
        return replaced
    return text.rstrip("\n") + f"\n\n{start}\n{inner}\n{end}\n"


def current_release_block(facts: dict) -> str:
    tag = facts["tag"]
    prerelease = facts["prerelease"]
    published = facts["published"]
    assets = facts["assets"]
    exe = assets["exe"]
    exe_is_zip = package_is_zip(facts)
    zipped = assets["zip"]
    sums = assets["sums"]
    published_date = format_date(published["published_date"])
    download_name = asset_download_name(exe["name"])
    if exe_is_zip:
        download_note = (
            "GitHub replaces spaces in asset names with dots, so the application ZIP downloads as "
            f"`{download_name}`. `{SUMS_NAME}` lists the spaced name `{exe['name']}`. "
            f"Unpack the ZIP and run `{EXE_NAME}` from the folder. "
        )
    else:
        download_note = (
            "GitHub replaces spaces in asset names with dots, so the executable downloads as "
            f"`{download_name}`. `{SUMS_NAME}` lists the spaced name `{exe['name']}`. Rename the downloaded executable "
            f"before you run `sha256sum -c {SUMS_NAME}`, or compare the hashes directly. "
        )
    if prerelease:
        first = (
            f"The current GitHub pre-release is [Universal Download Link Resolver {tag}]({release_url(tag)}), "
            f"published as a pre-release on {published_date} (release id `{published['release_id']}`, "
            f"`{published['published_at']}`)."
        )
    else:
        first = (
            f"The current GitHub release is [Universal Download Link Resolver {tag}]({release_url(tag)}), "
            f"published on {published_date} (release id `{published['release_id']}`, "
            f"`{published['published_at']}`)."
        )
    lines = [
        first,
        "",
        f"- **Tag and commit:** annotated tag `{tag}` (tag object `{facts['tag_object']}`) points to commit "
        f"`{facts['commit']}` (`{facts['commit'][:7]}`) on branch `{facts['branch']}`.",
        "- **Release assets:**",
        "",
        "| Asset | Size | SHA-256 |",
        "| --- | --- | --- |",
        f"| `{download_name}` (label `{exe['name']}`) | {format_size(exe['size'])} bytes ({format_mib(exe['size'])}) | "
        f"`{exe['sha256']}` |",
        f"| `{zipped['name']}` | {format_size(zipped['size'])} bytes ({format_mib(zipped['size'])}) | `{zipped['sha256']}` |",
        f"| `{SUMS_NAME}` | {format_size(sums['size'])} bytes | `{sums['sha256']}` |",
        "",
        download_note
        + ("This is a pre-release, not a stable release. " if prerelease else "")
        + "The executable is unsigned.",
    ]
    return "\n".join(lines)


def render_readme_current(text: str, root: Path, facts: dict) -> str:
    current = latest_published_facts(root, facts)
    if current is None:
        return text
    block = current_release_block(current)
    replaced = replace_marked_block(text, CURRENT_START, CURRENT_END, block, "README.md")
    if replaced is not None:
        return replaced
    heading = "## Download"
    match = re.search(rf"^{re.escape(heading)}\n", text, re.M)
    if match is None:
        raise ReleaseError(f"README.md has no '{heading}' heading for the release-current markers.")
    return text[: match.end()] + f"\n{CURRENT_START}\n{block}\n{CURRENT_END}\n" + text[match.end() :]


def render_publish_guide(facts: dict, root: Path) -> str:
    tag = facts["tag"]
    version = facts["version"]
    prerelease = facts["prerelease"]
    kind = "pre-release" if prerelease else "release"
    title = f"Universal Download Link Resolver {tag}"
    published = facts.get("published")
    assets = facts["assets"]
    exe = assets["exe"]
    exe_is_zip = package_is_zip(facts)
    exe_download = asset_download_name(exe["name"])
    zipped = assets["zip"]
    sums = assets["sums"]
    notes = assets["notes"]
    zip_name = zipped["name"]
    date_human = format_date(facts["date"])
    earlier = earlier_release_folders(root, tag)

    lines: list[str] = [f"# Publish the {tag} {kind} to GitHub", ""]
    if published:
        lines.append(
            f"**Status: published on {format_date(published['published_date'])} ({published['published_at']}).** "
            f"Tag `{tag}` was pushed to `origin` (tag object `{facts['tag_object'][:8]}`, commit `{facts['commit'][:7]}`), "
            f"and the GitHub {kind} was published as release id `{published['release_id']}` with the assets listed below. "
            f"The release is on the repository's **Releases** page at {release_url(tag)}."
        )
    else:
        lines.append(
            f"**Status: not published yet.** This folder was prepared locally on {date_human}. "
            f"Tag `{tag}` has not been pushed, and GitHub has no release for it yet. Follow the steps below."
        )
    lines.append("")
    lines.append(
        f"This folder was prepared from commit `{facts['commit']}` (`{facts['commit'][:7]}`) on branch "
        f"`{facts['branch']}` with annotated local tag `{tag}` (tag object `{facts['tag_object']}`). "
        "The folder is named after the tag, so earlier release folders stay untouched."
    )
    if earlier:
        lines.append("")
        lines.append("Earlier release folders: " + ", ".join(f"`release/{name}/`" for name in earlier) + ".")
    lines.append("")
    lines.append("## 0. Facts in this folder")
    lines.append("")
    lines.append(f"- Tag: `{tag}` (version `{version}`, {kind})")
    lines.append(f"- Tag object: `{facts['tag_object']}`")
    lines.append(f"- Commit: `{facts['commit']}` (`{facts['commit'][:7]}`) on branch `{facts['branch']}`")
    lines.append(f"- Prepared: {date_human} ({facts['date']})")
    lines.append(f"- Files in the tagged tree: {facts['source_files']:,}")
    lines.append(
        f"- Checks at preparation: {facts['unit_tests']} unit tests, {facts['smoke_checks']} UI smoke checks, "
        f"{facts['self_test_checks']} self-test checks"
    )
    lines.append(
        f"- Facts file: `release/{tag}/{FACTS_NAME}`. Do not edit it by hand; use "
        f"`tools/release.py render --tag {tag}` or `published` so every record stays in step."
    )
    lines.append("")
    lines.append("## 1. Push the new tag only")
    lines.append("")
    lines.append("```bash")
    lines.append(f"git push origin {tag}")
    lines.append("```")
    lines.append("")
    lines.append(
        f"This adds tag `{tag}` on commit `{facts['commit'][:7]}` and leaves the remote branches and earlier tags where they are."
    )
    lines.append("")
    lines.append("## 2. Release files")
    lines.append("")
    lines.append(f"Files in `release/{tag}/`:")
    lines.append("")
    if exe_is_zip:
        lines.append(
            f"- `{exe['name']}`: packed from `dist/{APP_DIR_NAME}/` after PyInstaller; "
            f"{format_size(exe['size'])} bytes ({format_mib(exe['size'])}), SHA-256 `{exe['sha256']}`. "
            f"Unpack the ZIP and run `{EXE_NAME}` from the folder. GitHub replaces spaces in asset names with dots, "
            f"so it is uploaded as `{exe_download}` with label `{exe['name']}` and content type `application/zip`."
        )
    else:
        lines.append(
            f"- `{exe['name']}`: copied byte-for-byte from `dist/`; {format_size(exe['size'])} bytes "
            f"({format_mib(exe['size'])}), SHA-256 `{exe['sha256']}`. GitHub replaces spaces in asset names with "
            f"dots, so it is uploaded as `{exe_download}` with label `{exe['name']}` and content type "
            "`application/octet-stream`."
        )
    lines.append(
        f"- `{zip_name}`: made with `git archive --format=zip --prefix={ZIP_PREFIX}-{version}/` from tag `{tag}`; "
        f"{facts['source_files']:,} files; {format_size(zipped['size'])} bytes ({format_mib(zipped['size'])}), "
        f"SHA-256 `{zipped['sha256']}`; content type `application/zip`."
    )
    lines.append(
        f"- `{SUMS_NAME}`: {format_size(sums['size'])} bytes, SHA-256 `{sums['sha256']}`; lists the spaced name "
        f"`{exe['name']}` and the source ZIP name; content type `text/plain`."
    )
    lines.append(
        f"- `{NOTES_NAME}`: the release notes ({format_size(notes['size'])} bytes, SHA-256 `{notes['sha256']}`); "
        "content type `text/markdown`."
    )
    lines.append("")
    lines.append("## 3. Create the GitHub release")
    lines.append("")
    lines.append(
        "Published with the equivalent of this command:"
        if published
        else "Run this command from the repository root:"
    )
    lines.append("")
    lines.append("```bash")
    dotted_var = "APP_DOTTED" if exe_is_zip else "EXE_DOTTED"
    lines.append(f'{dotted_var}="$TEMP/{exe_download}"')
    lines.append(f'cp "release/{tag}/{exe["name"]}" "${dotted_var}"')
    lines.append(f"gh release create {tag} \\")
    lines.append(f'  "${dotted_var}" \\')
    lines.append(f'  "release/{tag}/{zip_name}" \\')
    lines.append(f'  "release/{tag}/{SUMS_NAME}" \\')
    lines.append(f"  --repo {RELEASES_REPO} \\")
    lines.append(f'  --title "{title}" \\')
    lines.append(f'  --notes-file "release/{tag}/{NOTES_NAME}" \\')
    if prerelease:
        lines.append("  --prerelease \\")
    lines.append("  --verify-tag")
    lines.append(f'rm -f "${dotted_var}"')
    lines.append("```")
    lines.append("")
    kind_note = (
        "Keep `--prerelease` so the release is not marked as latest or stable. "
        if prerelease
        else "Do not pass `--prerelease` for a stable release. "
    )
    asset_kind = "application ZIP" if exe_is_zip else "executable"
    lines.append(
        kind_note + f"GitHub replaces spaces in asset names with dots, so the {asset_kind} asset is "
        f"`{exe_download}`; its label shows `{exe['name']}`."
    )
    lines.append("")
    lines.append("## 4. Checks after upload")
    lines.append("")
    lines.append("```bash")
    lines.append(f'sha256sum "{exe_download}"')
    lines.append(f"# Expected: {exe['sha256']}")
    lines.append("")
    lines.append(f"sha256sum {zip_name}")
    lines.append(f"# Expected: {zipped['sha256']}")
    lines.append("")
    lines.append(f"sha256sum {SUMS_NAME}")
    lines.append(f"# Expected: {sums['sha256']}")
    lines.append("```")
    lines.append("")
    downloaded_kind = "ZIP" if exe_is_zip else "executable"
    lines.append(
        f"`{SUMS_NAME}` uses the spaced name `{exe['name']}`. To use `sha256sum -c {SUMS_NAME}`, rename the downloaded "
        f"{downloaded_kind} to `{exe['name']}` first; otherwise compare the hashes directly."
    )
    lines.append("")
    lines.append("## 5. Record the publication")
    lines.append("")
    lines.append("```bash")
    if published:
        lines.append(
            f".venv/Scripts/python tools/release.py published --tag {tag} --release-id {published['release_id']} "
            f"--published-at {published['published_at']}"
        )
    else:
        lines.append(
            f".venv/Scripts/python tools/release.py published --tag {tag} --release-id <release id> "
            "--published-at <YYYY-MM-DDTHH:MM:SSZ>"
        )
    lines.append("```")
    lines.append("")
    lines.append(
        f"Read the release id and the `published_at` value from `gh release view {tag} --repo {RELEASES_REPO} "
        "--json databaseId,publishedAt`, or from the release page."
    )
    if published:
        lines.append("")
        lines.append(f"Recorded: release id `{published['release_id']}`, published `{published['published_at']}`.")
    lines.append("")
    lines.append(
        f"This updates `release/{tag}/{FACTS_NAME}` and rewrites `{SUMS_NAME}`, `{NOTES_NAME}`, this guide, the README "
        f"records and the checklist record from one set of facts. If the release notes change after publication, run "
        f"`.venv/Scripts/python tools/release.py render --tag {tag}` and upload them again with "
        f"`gh release edit {tag} --repo {RELEASES_REPO} --notes-file \"release/{tag}/{NOTES_NAME}\"`."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Write every record from the facts
# ---------------------------------------------------------------------------


def write_records(root: Path, facts: dict) -> list[str]:
    """Render and write every release record from one facts object."""
    root = Path(root)
    folder = root / "release" / facts["tag"]
    assets = facts["assets"]

    sums_bytes = render_sums(facts)
    if len(sums_bytes) != assets["sums"]["size"] or sha256_bytes(sums_bytes) != assets["sums"]["sha256"]:
        raise ReleaseError(
            "SHA256SUMS.txt does not match the facts in release.json. The recorded sums size or SHA-256 is "
            "different; check the app and source ZIP hashes in release.json."
        )

    for key in ("exe", "zip"):
        asset = assets[key]
        path = folder / asset["name"]
        if not path.is_file():
            raise ReleaseError(
                f"Missing release asset {_relative(path, root)}. Restore the file, or delete release/{facts['tag']}/ "
                "and run prepare again."
            )
        size = path.stat().st_size
        digest = sha256_file(path)
        if size != asset["size"] or digest != asset["sha256"]:
            raise ReleaseError(
                f"{_relative(path, root)} does not match release.json ({format_size(size)} bytes, SHA-256 {digest}). "
                f"Restore the file, or delete release/{facts['tag']}/ and run prepare again."
            )

    body_file = folder / NOTES_BODY_NAME
    if not body_file.is_file():
        raise ReleaseError(f"Missing notes body {_relative(body_file, root)}. Restore the file before you render the records.")
    body = read_document(body_file)[0]
    notes_bytes = render_notes(facts, body)
    assets["notes"] = {"name": NOTES_NAME, "size": len(notes_bytes), "sha256": sha256_bytes(notes_bytes)}
    validate_facts(facts)

    guide_text = render_publish_guide(facts, root)
    readme_path = root / "README.md"
    checklist_path = root / "docs" / "PRE_RELEASE_CHECKLIST.md"
    readme_old, readme_newline = _read_required(readme_path, root)
    checklist_old, checklist_newline = _read_required(checklist_path, root)
    readme_new = render_readme_record(render_readme_current(readme_old, root, facts), facts)
    checklist_new = render_checklist_record(checklist_old, facts)

    folder.mkdir(parents=True, exist_ok=True)
    (folder / SUMS_NAME).write_bytes(sums_bytes)
    (folder / NOTES_NAME).write_bytes(notes_bytes)
    write_document(folder / PUBLISH_GUIDE_NAME, guide_text, "\n")
    if readme_new != readme_old:
        write_document(readme_path, readme_new, readme_newline)
    if checklist_new != checklist_old:
        write_document(checklist_path, checklist_new, checklist_newline)
    save_facts(root, facts)
    return [
        f"release/{facts['tag']}/{SUMS_NAME}",
        f"release/{facts['tag']}/{NOTES_NAME}",
        f"release/{facts['tag']}/{PUBLISH_GUIDE_NAME}",
        f"release/{facts['tag']}/{FACTS_NAME}",
        "README.md",
        "docs/PRE_RELEASE_CHECKLIST.md",
    ]


# ---------------------------------------------------------------------------
# prepare, render and published
# ---------------------------------------------------------------------------


def run_command(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Run one release command and return the finished process."""
    return subprocess.run(
        [str(part) for part in args],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=COMMAND_TIMEOUT_SECONDS,
        check=False,
    )


def _tail(text: str, limit: int = 12) -> str:
    lines = [line for line in (text or "").strip().splitlines() if line.strip()]
    return "\n".join(lines[-limit:])


def _checked(runner, args: list[str], cwd: Path, what: str) -> str:
    try:
        result = runner(args, cwd)
    except subprocess.TimeoutExpired as exc:
        raise ReleaseError(
            f"{what} took longer than {COMMAND_TIMEOUT_SECONDS} seconds and was stopped."
        ) from exc
    except OSError as exc:
        raise ReleaseError(f"{what} could not start: {exc}") from exc
    output = result.stdout if isinstance(result.stdout, str) else ""
    if result.returncode != 0:
        detail = _tail(output)
        message = f"{what} failed (exit code {result.returncode})."
        raise ReleaseError(message + ("\n" + detail if detail else ""))
    return output


def _git(runner, root: Path, *args: str) -> str:
    return _checked(runner, ["git", *args], root, "git " + " ".join(args))


def count_smoke_checks(output: str) -> int:
    lines = [line.strip() for line in output.splitlines()]
    if "UI_SMOKE_OK" not in lines:
        raise ReleaseError("The UI smoke check did not print UI_SMOKE_OK.")
    return sum(1 for line in lines if line.startswith("PASS "))


def count_zip_files(path: Path) -> int:
    """Count the file entries in a ZIP archive; folder entries do not count."""
    try:
        with zipfile.ZipFile(path) as archive:
            return sum(1 for info in archive.infolist() if not info.is_dir())
    except (OSError, zipfile.BadZipFile) as exc:
        raise ReleaseError(f"The source ZIP could not be read: {exc}") from exc


def pack_app_folder(source: Path, target: Path) -> None:
    """Pack a built one-folder app into a ZIP with the app folder at its root."""
    source = Path(source)
    files = sorted(path for path in source.rglob("*") if path.is_file())
    if not files:
        raise ReleaseError(f"The application folder {source} holds no files to pack.")
    stamp = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            arcname = f"{source.name}/{path.relative_to(source).as_posix()}"
            info = zipfile.ZipInfo(arcname, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with path.open("rb") as src, archive.open(info, "w") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    try:
        with zipfile.ZipFile(target) as archive:
            bad = archive.testzip()
    except zipfile.BadZipFile as exc:
        raise ReleaseError(f"The application ZIP could not be read: {exc}") from exc
    if bad is not None:
        raise ReleaseError(f"The application ZIP failed its integrity check at {bad}.")


def prepare(
    root: Path,
    tag: str,
    *,
    date_text: str | None = None,
    body_path: str | None = None,
    runner=None,
    out=None,
) -> PrepareOutcome:
    """Check, test, build, pack, hash and record one release."""
    root = Path(root)
    runner = runner or run_command
    notice = out or (lambda message: None)
    version = validate_tag(tag)
    core = version.text.split("-", 1)[0]
    if core != __version__:
        raise ReleaseError(
            f"Tag {tag} has core version {core}, but the app version is {__version__} "
            "(vikingfile_resolver/__init__.py). Bump the app version or use a tag that matches."
        )
    date_iso = validate_date(date_text) if date_text is not None else date.today().isoformat()
    folder = root / "release" / tag
    body_in_folder = folder / NOTES_BODY_NAME
    source_body = Path(body_path) if body_path else body_in_folder

    if folder.exists():
        if not folder.is_dir():
            raise ReleaseError(f"release/{tag} exists and is not a folder.")
        others = sorted(path.name for path in folder.iterdir() if path.name != NOTES_BODY_NAME)
        if others:
            raise ReleaseError(
                f"release/{tag}/ already exists and holds {', '.join(others)}. prepare does not overwrite a "
                "prepared release; use render or published to rewrite its records."
            )
    # Check the git state first, so the skeleton is never written for a dirty tree or a bad tag.
    status = _git(runner, root, "status", "--porcelain").strip()
    if status:
        raise ReleaseError(
            "The git working tree has uncommitted changes. Commit or stash them before you run prepare.\n" + status
        )
    tag_type = runner(["git", "cat-file", "-t", f"refs/tags/{tag}"], root)
    if tag_type.returncode != 0 or (tag_type.stdout or "").strip() != "tag":
        exists = runner(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], root)
        if exists.returncode != 0 or not (exists.stdout or "").strip():
            raise ReleaseError(
                f"Tag {tag} does not exist. Create the annotated tag on the release commit first: "
                f'git tag -a {tag} -m "Universal Download Link Resolver {tag}"'
            )
        raise ReleaseError(
            f"Tag {tag} is not an annotated tag. Release tags must be annotated: delete it and run "
            f'git tag -a {tag} -m "Universal Download Link Resolver {tag}"'
        )
    tag_object = _git(runner, root, "rev-parse", f"refs/tags/{tag}").strip()
    commit = _git(runner, root, "rev-parse", f"refs/tags/{tag}^{{commit}}").strip()
    if not _HEX40_RE.match(tag_object) or not _HEX40_RE.match(commit):
        raise ReleaseError(f"git did not return full tag object and commit hashes for {tag}.")
    head = _git(runner, root, "rev-parse", "HEAD").strip()
    if head != commit:
        raise ReleaseError(
            f"HEAD is {head[:7]}, but tag {tag} points to commit {commit[:7]}. Check out the tagged commit before you run prepare."
        )
    branch_result = runner(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], root)
    branch = (branch_result.stdout or "").strip() if isinstance(branch_result.stdout, str) else ""
    if branch_result.returncode != 0 or not branch:
        raise ReleaseError("HEAD is detached. Check out the release branch before you run prepare.")
    tree = _git(runner, root, "ls-tree", "-r", "--name-only", f"refs/tags/{tag}")
    source_files = len([line for line in tree.splitlines() if line.strip()])
    if source_files == 0:
        raise ReleaseError(f"git ls-tree returned no files for tag {tag}.")

    if not source_body.is_file():
        if body_path:
            raise ReleaseError(f"Notes body not found: {source_body}")
        folder.mkdir(parents=True, exist_ok=True)
        body_in_folder.write_bytes(notes_skeleton().encode("utf-8"))
        return PrepareOutcome(facts=None, notes_template=body_in_folder)
    check_notes_body(read_document(source_body)[0])
    launcher_source = root / INSTALLER_LAUNCHER_NAME
    if not launcher_source.is_file():
        raise ReleaseError(
            f"Missing installer launcher {INSTALLER_LAUNCHER_NAME}. Restore it before you prepare a release."
        )

    notice(f"Running the unit tests for tag {tag} ...")
    tests_out = _checked(
        runner, [sys.executable, "-m", "unittest", "discover", "-s", "tests"], root, "Unit tests"
    )
    match = re.search(r"Ran (\d+) tests? in [0-9.]+s", tests_out)
    if match is None:
        raise ReleaseError("The unit test run did not report a test count. Output tail:\n" + _tail(tests_out))
    unit_tests = int(match.group(1))
    if unit_tests <= 0:
        raise ReleaseError("The unit test run reported no tests.")

    notice("Running the UI smoke check ...")
    smoke_out = _checked(runner, [sys.executable, "tools/ui_smoke.py"], root, "UI smoke check")
    smoke_checks = count_smoke_checks(smoke_out)
    if smoke_checks <= 0:
        raise ReleaseError("The UI smoke check printed no PASS lines.")

    notice("Running the source self-test ...")
    with tempfile.TemporaryDirectory(prefix="vfr-release-") as temp_dir:
        report_path = Path(temp_dir) / "self-test.json"
        _checked(runner, [sys.executable, "app.py", "--self-test", str(report_path)], root, "Source self-test")
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ReleaseError(f"The source self-test did not write a valid JSON report: {exc}") from exc
        checks = report.get("checks") if isinstance(report, dict) else None
        if not isinstance(report, dict) or report.get("ok") is not True or not isinstance(checks, dict) or not checks:
            raise ReleaseError(
                "The source self-test did not pass. Run python app.py --self-test <path> to see the failing check."
            )
        if report.get("version") != __version__:
            raise ReleaseError(
                f"The source self-test reported version {report.get('version')!r}, expected {__version__!r}."
            )
        self_test_checks = len(checks)

    notice("Building the one-folder app with PyInstaller ...")
    _checked(
        runner,
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(root / SPEC_NAME)],
        root,
        "PyInstaller",
    )
    app_folder = root / "dist" / APP_DIR_NAME
    internal_folder = app_folder / "_internal"
    built_exe = app_folder / EXE_NAME
    if (
        not built_exe.is_file()
        or built_exe.stat().st_size == 0
        or not internal_folder.is_dir()
        or not any(internal_folder.iterdir())
    ):
        raise ReleaseError(f"PyInstaller finished without creating the app folder dist/{APP_DIR_NAME}/.")
    shutil.copyfile(launcher_source, app_folder / INSTALLER_LAUNCHER_NAME)

    created_dir = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    created_files: list[Path] = []
    try:
        exe_dest = folder / APP_ZIP_NAME
        created_files.append(exe_dest)
        notice(f"Packing the application ZIP from dist/{APP_DIR_NAME}/ ...")
        pack_app_folder(app_folder, exe_dest)
        zip_name = source_zip_name(version.text)
        zip_dest = folder / zip_name
        notice(f"Packing the source ZIP from tag {tag} ...")
        with tempfile.TemporaryDirectory(prefix="vfr-release-") as temp_dir:
            temp_zip = Path(temp_dir) / zip_name
            _checked(
                runner,
                [
                    "git",
                    "archive",
                    "--format=zip",
                    f"--prefix={ZIP_PREFIX}-{version.text}/",
                    "-o",
                    str(temp_zip),
                    f"refs/tags/{tag}",
                ],
                root,
                "git archive",
            )
            if not temp_zip.is_file():
                raise ReleaseError("git archive finished without writing the source ZIP.")
            zip_files = count_zip_files(temp_zip)
            if zip_files != source_files:
                raise ReleaseError(
                    f"The source ZIP holds {zip_files} files, but tag {tag} lists {source_files} files in git ls-tree. "
                    "Check for export-ignore rules in .gitattributes."
                )
            shutil.copyfile(temp_zip, zip_dest)
        created_files.append(zip_dest)
        if source_body.resolve() != body_in_folder.resolve():
            body_existed = body_in_folder.exists()
            shutil.copyfile(source_body, body_in_folder)
            if not body_existed:
                created_files.append(body_in_folder)

        facts: dict = {
            "schema": SCHEMA,
            "tag": tag,
            "version": version.text,
            "prerelease": bool(version.prerelease),
            "tag_object": tag_object,
            "commit": commit,
            "branch": branch,
            "date": date_iso,
            "source_files": source_files,
            "unit_tests": unit_tests,
            "smoke_checks": smoke_checks,
            "self_test_checks": self_test_checks,
            "assets": {
                "exe": {"name": APP_ZIP_NAME, "size": exe_dest.stat().st_size, "sha256": sha256_file(exe_dest)},
                "zip": {"name": zip_name, "size": zip_dest.stat().st_size, "sha256": sha256_file(zip_dest)},
                "sums": {"name": SUMS_NAME, "size": 0, "sha256": ""},
                "notes": {"name": NOTES_NAME, "size": 0, "sha256": ""},
            },
            "published": None,
        }
        sums_bytes = render_sums(facts)
        facts["assets"]["sums"] = {"name": SUMS_NAME, "size": len(sums_bytes), "sha256": sha256_bytes(sums_bytes)}
        notice("Writing the release records ...")
        write_records(root, facts)
    except BaseException:
        for path in created_files:
            try:
                path.unlink()
            except OSError:
                pass
        for name in (SUMS_NAME, NOTES_NAME, PUBLISH_GUIDE_NAME, FACTS_NAME):
            try:
                (folder / name).unlink()
            except OSError:
                pass
        if created_dir:
            try:
                folder.rmdir()
            except OSError:
                pass
        raise
    return PrepareOutcome(facts=facts, notes_template=None)


def render(root: Path, tag: str) -> dict:
    """Rewrite every record for a prepared release from its facts."""
    root = Path(root)
    validate_tag(tag)
    facts = load_facts(root, tag)
    write_records(root, facts)
    return facts


def record_publication(root: Path, tag: str, release_id: object, published_at: object) -> dict:
    """Record the GitHub release id and time, then rewrite every record."""
    root = Path(root)
    validate_tag(tag)
    checked_id = validate_release_id(release_id)
    checked_at = validate_timestamp(published_at)
    facts = load_facts(root, tag)
    if checked_at[:10] < facts["date"]:
        raise ReleaseError(
            f"Published time {checked_at} is earlier than the release date {facts['date']} in "
            f"release/{tag}/{FACTS_NAME}."
        )
    facts["published"] = {
        "release_id": checked_id,
        "published_at": checked_at,
        "published_date": checked_at[:10],
    }
    write_records(root, facts)
    return facts


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tools/release.py",
        description="Build, pack, hash and record a release from one set of facts.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    prepare_parser = commands.add_parser(
        "prepare", help="check, test, build, pack, hash and record a new release tag"
    )
    prepare_parser.add_argument("--tag", required=True, help="annotated release tag, for example v2.2.0-pre.4")
    prepare_parser.add_argument("--date", default=None, help="release date as YYYY-MM-DD (default: today)")
    prepare_parser.add_argument("--body", default=None, help="notes body to copy to release/<tag>/NOTES_BODY.md")

    render_parser = commands.add_parser("render", help="rewrite every record from release/<tag>/release.json")
    render_parser.add_argument("--tag", required=True)

    published_parser = commands.add_parser(
        "published", help="record the GitHub release id and time, then rewrite every record"
    )
    published_parser.add_argument("--tag", required=True)
    published_parser.add_argument("--release-id", required=True, help="GitHub release id (whole number)")
    published_parser.add_argument(
        "--published-at", required=True, help="GitHub published_at value, for example 2026-12-27T10:00:00Z"
    )
    return parser


def _print_record_line(facts: dict, label: str) -> None:
    assets = facts["assets"]
    print(f"  {label}: {format_size(assets['notes']['size'])} bytes, SHA-256 {assets['notes']['sha256']}")


def main(argv: list[str] | None = None, *, root: Path | None = None, runner=None) -> int:
    args = build_parser().parse_args(argv)
    project_root = Path(root) if root is not None else ROOT
    try:
        if args.command == "prepare":
            outcome = prepare(
                project_root, args.tag, date_text=args.date, body_path=args.body, runner=runner, out=print
            )
            if outcome.notes_template is not None:
                print(f"Wrote the release notes template release/{args.tag}/{NOTES_BODY_NAME}.")
                print("Edit it, keep {{download_table}}, then run prepare again:")
                again = f"  .venv/Scripts/python tools/release.py prepare --tag {args.tag}"
                if args.date:
                    again += f" --date {args.date}"
                print(again)
                return 0
            facts = outcome.facts
            assets = facts["assets"]
            print(f"Prepared release {facts['tag']} in release/{facts['tag']}/")
            print(f"  Tag object {facts['tag_object']}, commit {facts['commit']} on branch {facts['branch']}")
            print(f"  Tagged tree: {facts['source_files']:,} files")
            print(
                f"  Checks: {facts['unit_tests']} unit tests, {facts['smoke_checks']} UI smoke checks, "
                f"{facts['self_test_checks']} self-test checks"
            )
            print(f"  {assets['exe']['name']}: {format_size(assets['exe']['size'])} bytes, SHA-256 {assets['exe']['sha256']}")
            print(
                f"  {assets['zip']['name']}: {format_size(assets['zip']['size'])} bytes, "
                f"SHA-256 {assets['zip']['sha256']}"
            )
            print(f"  {SUMS_NAME}: {format_size(assets['sums']['size'])} bytes, SHA-256 {assets['sums']['sha256']}")
            print(f"  {NOTES_NAME}: {format_size(assets['notes']['size'])} bytes, SHA-256 {assets['notes']['sha256']}")
            print(
                f"  Records: {SUMS_NAME}, {NOTES_NAME}, {PUBLISH_GUIDE_NAME}, README.md, "
                f"docs/PRE_RELEASE_CHECKLIST.md, release/{facts['tag']}/{FACTS_NAME}"
            )
            print(f"Next: push tag {facts['tag']} only and publish the release (see release/{facts['tag']}/{PUBLISH_GUIDE_NAME}).")
        elif args.command == "render":
            facts = render(project_root, args.tag)
            print(f"Rendered release records for {facts['tag']}:")
            _print_record_line(facts, NOTES_NAME)
            print(f"  {SUMS_NAME}, {PUBLISH_GUIDE_NAME}, README.md, docs/PRE_RELEASE_CHECKLIST.md and release/{facts['tag']}/{FACTS_NAME}")
        elif args.command == "published":
            previous = load_facts(project_root, args.tag).get("published")
            facts = record_publication(project_root, args.tag, args.release_id, args.published_at)
            published = facts["published"]
            print(
                f"Recorded publication of {facts['tag']}: release id {published['release_id']}, "
                f"published {published['published_at']}."
            )
            if previous and previous != published:
                print(
                    f"  Replaced the recorded publication (release id {previous['release_id']}, "
                    f"{previous['published_at']})."
                )
            _print_record_line(facts, NOTES_NAME)
            print(
                f"  Updated {PUBLISH_GUIDE_NAME}, README.md records, docs/PRE_RELEASE_CHECKLIST.md and "
                f"release/{facts['tag']}/{FACTS_NAME}."
            )
            print(
                f"  If the release notes changed, upload them again: gh release edit {facts['tag']} "
                f"--repo {RELEASES_REPO} --notes-file \"release/{facts['tag']}/{NOTES_NAME}\""
            )
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
