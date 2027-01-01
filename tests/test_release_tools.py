"""Tests for tools/release.py and the GitHub unit test workflow.

All release steps use a fake command runner and temporary folders. No real
build, git tag, GitHub request or release folder is touched.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import release  # noqa: E402
from vikingfile_resolver import __version__  # noqa: E402

TAG = "v2.2.0-pre.4"
TAG_OBJECT = "1" * 40
COMMIT = "2" * 40
OTHER_COMMIT = "3" * 40
PACKAGE_BYTES = b"MZ fake release executable " + b"x" * 128
LAUNCHER_BYTES = b"@echo off\r\nstart \"\" \"%~dp0Universal Download Link Resolver.exe\" --install\r\n"
ZIP_BYTES = b"PK\x03\x04 fake source archive " + b"y" * 96
PRE3_EXE_SHA = "fade91706142ff53a9998903141dad4333593136b38c9a79ea60bf0921da323d"
PRE3_ZIP_SHA = "00ee6edbd7eec519ee20212e10c21102177e6f3733b5a3f510aa5d9854134743"
PRE3_SUMS_SHA = "cc7747b2dffdc6307311de7bc06dff361365927df42b02eea5bf535b87639af4"

BODY = (
    "Intro for {{tag}} on {{date}} ({{date_iso}}) at {{release_url}}.\n\n"
    "## Download\n\n{{download_table}}\n\n"
    "Checks: {{unit_tests}} unit tests, {{smoke_checks}} smoke checks, "
    "{{self_test_checks}} self-test checks, {{source_files}} files, branch {{branch}}, "
    "commit {{short_commit}} ({{commit}}), tag object {{tag_object}}, version {{version}}.\n\n"
    "{{source_section}}\n"
)

README_LINES = (
    "# Universal Download Link Resolver\n"
    "\n"
    "## Download\n"
    "\n"
    "<!-- release-current:start -->\n"
    "Old current release text.\n"
    "<!-- release-current:end -->\n"
    "\n"
    "## Build\n"
    "\n"
    "Build text.\n"
    "\n"
    "This is an independent helper. It is not affiliated.\n"
)
README_FIXTURE = README_LINES.replace("\n", "\r\n")
CHECKLIST_FIXTURE = "# Pre-release checklist\n\n- Old entry.\n"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_facts(tag: str = TAG, **overrides) -> dict:
    version = tag[1:]
    facts = {
        "schema": 1,
        "tag": tag,
        "version": version,
        "prerelease": "-" in version,
        "tag_object": TAG_OBJECT,
        "commit": COMMIT,
        "branch": "pre-release/v2.2.0",
        "date": "2026-12-27",
        "source_files": 109,
        "unit_tests": 367,
        "smoke_checks": 37,
        "self_test_checks": 9,
        "assets": {
            "exe": {"name": release.APP_ZIP_NAME, "size": len(PACKAGE_BYTES), "sha256": sha256(PACKAGE_BYTES)},
            "zip": {
                "name": release.source_zip_name(version),
                "size": len(ZIP_BYTES),
                "sha256": sha256(ZIP_BYTES),
            },
            "sums": {"name": release.SUMS_NAME, "size": 0, "sha256": ""},
            "notes": {"name": release.NOTES_NAME, "size": 10, "sha256": "a" * 64},
        },
        "published": None,
    }
    facts.update(overrides)
    sums = release.render_sums(facts)
    facts["assets"]["sums"] = {
        "name": release.SUMS_NAME,
        "size": len(sums),
        "sha256": sha256(sums),
    }
    return facts


def pre3_facts() -> dict:
    facts = make_facts(
        tag="v2.2.0-pre.3",
        tag_object="128fa3ccca89f40cdce1e4aad93c5ba88eb37061",
        commit="bc9a58ed68188ccba5704aa0d5dd956966a2e240",
        source_files=106,
        unit_tests=347,
        smoke_checks=37,
    )
    facts["assets"]["exe"] = {
        "name": release.EXE_NAME,
        "size": 20708895,
        "sha256": PRE3_EXE_SHA,
    }
    facts["assets"]["zip"] = {
        "name": "universal-download-link-resolver-2.2.0-pre.3-source.zip",
        "size": 10575284,
        "sha256": PRE3_ZIP_SHA,
    }
    sums = release.render_sums(facts)
    facts["assets"]["sums"] = {
        "name": release.SUMS_NAME,
        "size": len(sums),
        "sha256": sha256(sums),
    }
    return facts


def make_root(base: Path, *, readme: str = README_FIXTURE, checklist: str = CHECKLIST_FIXTURE) -> Path:
    (base / "docs").mkdir(parents=True, exist_ok=True)
    (base / "README.md").write_bytes(readme.encode("utf-8"))
    (base / "docs" / "PRE_RELEASE_CHECKLIST.md").write_bytes(checklist.encode("utf-8"))
    (base / release.INSTALLER_LAUNCHER_NAME).write_bytes(LAUNCHER_BYTES)
    return base


def install_fake_assets(root: Path, facts: dict, body: str = BODY) -> Path:
    folder = root / "release" / facts["tag"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / facts["assets"]["exe"]["name"]).write_bytes(PACKAGE_BYTES)
    (folder / facts["assets"]["zip"]["name"]).write_bytes(ZIP_BYTES)
    (folder / release.NOTES_BODY_NAME).write_bytes(body.encode("utf-8"))
    return folder


class FakeRunner:
    """Fake git, unittest, UI smoke, self-test, PyInstaller and git archive commands."""

    def __init__(self, root: Path, **options):
        self.root = Path(root)
        self.status = options.get("status", "")
        self.head = options.get("head", COMMIT)
        self.tag_type = options.get("tag_type", "tag")
        self.tag_object = options.get("tag_object", TAG_OBJECT)
        self.commit = options.get("commit", COMMIT)
        self.branch = options.get("branch", "pre-release/v2.2.0")
        self.tree_files = options.get("tree_files", ["app.py", "README.md", "tools/release.py"])
        self.unit_tests = options.get("unit_tests", 12)
        self.smoke_checks = options.get("smoke_checks", 3)
        self.selftest_checks = options.get("selftest_checks", 4)
        self.selftest_ok = options.get("selftest_ok", True)
        self.selftest_version = options.get("selftest_version", __version__)
        self.smoke_ok = options.get("smoke_ok", True)
        self.pyinstaller_writes_exe = options.get("pyinstaller_writes_exe", True)
        self.pyinstaller_writes_internal = options.get("pyinstaller_writes_internal", True)
        self.fail_on = options.get("fail_on")
        self.archive_file_count = options.get("archive_file_count")
        self.archive_bytes = options.get("archive_bytes")
        self.zip_bytes = b""
        self.calls: list[list[str]] = []

    def __call__(self, args, cwd):
        args = [str(part) for part in args]
        self.calls.append(args)
        if self.fail_on and self.fail_on in " ".join(args):
            return subprocess.CompletedProcess(args, 1, stdout=f"{self.fail_on} exploded\n")
        if args[0] == "git":
            return self._git(args)
        if args[1:] == ["-m", "unittest", "discover", "-s", "tests"]:
            output = (
                "............................\n"
                "----------------------------------------------------------------------\n"
                f"Ran {self.unit_tests} tests in 0.123s\n\nOK\n"
            )
            return subprocess.CompletedProcess(args, 0, stdout=output)
        if args[1:] == ["tools/ui_smoke.py"]:
            lines = [f"PASS fake check {index}" for index in range(1, self.smoke_checks + 1)]
            if self.smoke_ok:
                lines.append("UI_SMOKE_OK")
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(lines) + "\n")
        if len(args) >= 4 and args[1] == "app.py" and args[2] == "--self-test":
            report = {
                "app": "Universal Download Link Resolver",
                "version": self.selftest_version,
                "python": "3.15.0",
                "frozen": False,
                "checks": {f"check_{index}": {"ok": True} for index in range(1, self.selftest_checks + 1)},
                "ok": self.selftest_ok,
            }
            Path(args[3]).write_text(json.dumps(report), encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, stdout="")
        if len(args) >= 3 and args[1:3] == ["-m", "PyInstaller"]:
            if self.pyinstaller_writes_exe:
                dist = self.root / "dist" / release.APP_DIR_NAME
                (dist / "_internal").mkdir(parents=True, exist_ok=True)
                (dist / release.EXE_NAME).write_bytes(PACKAGE_BYTES)
                if self.pyinstaller_writes_internal:
                    (dist / "_internal" / "base_library.zip").write_bytes(b"internal")
            return subprocess.CompletedProcess(args, 0, stdout="PyInstaller done\n")
        return subprocess.CompletedProcess(args, 1, stdout=f"unexpected command: {args}\n")

    def _git(self, args):
        command = args[1]
        if command == "status":
            return subprocess.CompletedProcess(args, 0, stdout=self.status)
        if command == "cat-file":
            if self.tag_type is None:
                return subprocess.CompletedProcess(args, 128, stdout="")
            return subprocess.CompletedProcess(args, 0, stdout=self.tag_type + "\n")
        if command == "rev-parse":
            if "--verify" in args:
                if self.tag_type is None:
                    return subprocess.CompletedProcess(args, 1, stdout="")
                return subprocess.CompletedProcess(args, 0, stdout=self.tag_object + "\n")
            target = args[2]
            if target == "HEAD":
                return subprocess.CompletedProcess(args, 0, stdout=self.head + "\n")
            if target.endswith("^{commit}"):
                return subprocess.CompletedProcess(args, 0, stdout=self.commit + "\n")
            return subprocess.CompletedProcess(args, 0, stdout=self.tag_object + "\n")
        if command == "symbolic-ref":
            if self.branch is None:
                return subprocess.CompletedProcess(args, 1, stdout="")
            return subprocess.CompletedProcess(args, 0, stdout=self.branch + "\n")
        if command == "ls-tree":
            return subprocess.CompletedProcess(args, 0, stdout="".join(f"{name}\n" for name in self.tree_files))
        if command == "archive":
            target = Path(args[args.index("-o") + 1])
            data = self.archive_bytes if self.archive_bytes is not None else self._make_zip(args)
            target.write_bytes(data)
            self.zip_bytes = data
            return subprocess.CompletedProcess(args, 0, stdout="")
        return subprocess.CompletedProcess(args, 1, stdout=f"unexpected git command: {args}\n")

    def _make_zip(self, args) -> bytes:
        prefix = next((part.split("=", 1)[1] for part in args if part.startswith("--prefix=")), "")
        count = len(self.tree_files) if self.archive_file_count is None else self.archive_file_count
        stamp = (2026, 12, 27, 0, 0, 0)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            folder = zipfile.ZipInfo(prefix, date_time=stamp)
            archive.writestr(folder, b"")
            for index in range(count):
                name = self.tree_files[index] if index < len(self.tree_files) else f"extra/file_{index}.txt"
                info = zipfile.ZipInfo(prefix + name, date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, f"content {index}\n")
        return buffer.getvalue()


class TagAndFormatTests(unittest.TestCase):
    def test_validate_tag_accepts_release_and_prerelease(self):
        self.assertEqual(release.validate_tag("v2.2.0").text, "2.2.0")
        self.assertEqual(release.validate_tag("v2.2.0-pre.4").text, "2.2.0-pre.4")
        self.assertEqual(release.validate_tag("v2.2.0-pre.4").prerelease, ("pre", "4"))
        self.assertEqual(release.validate_tag("v10.0.0-rc.1").text, "10.0.0-rc.1")

    def test_validate_tag_rejects_bad_tags(self):
        for bad in ("2.2.0", "v2.2", "v2.2.0.1", "v2.2.0+build", "release-1", "V2.2.0", "", " v2.2.0", None, 5):
            with self.subTest(bad=bad):
                with self.assertRaises(release.ReleaseError):
                    release.validate_tag(bad)

    def test_validate_date_timestamp_and_release_id(self):
        self.assertEqual(release.validate_date("2026-12-27"), "2026-12-27")
        for bad in ("2026-13-01", "2026-02-30", "27-12-2026", "2026-1-1", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(release.ReleaseError):
                    release.validate_date(bad)
        self.assertEqual(release.validate_timestamp("2026-12-27T10:11:12Z"), "2026-12-27T10:11:12Z")
        for bad in ("2026-12-27 10:11:12", "2026-12-27T10:11:12", "2026-12-27T25:11:12Z", "2026-12-27T10:11:12+00:00", None):
            with self.subTest(bad=bad):
                with self.assertRaises(release.ReleaseError):
                    release.validate_timestamp(bad)
        self.assertEqual(release.validate_release_id("498869669"), 498869669)
        self.assertEqual(release.validate_release_id(7), 7)
        for bad in (0, -1, "0", "abc", "", True, None, 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(release.ReleaseError):
                    release.validate_release_id(bad)

    def test_format_date_size_and_mib(self):
        self.assertEqual(release.format_date("2026-12-27"), "December 27, 2026")
        self.assertEqual(release.format_date("2026-12-03"), "December 3, 2026")
        self.assertEqual(release.format_size(20708895), "20,708,895")
        self.assertEqual(release.format_size(225), "225")
        self.assertEqual(release.format_mib(20708895), "19.7 MiB")
        self.assertEqual(release.format_mib(10575284), "10.1 MiB")
        self.assertEqual(release.format_mib(1048576), "1.0 MiB")


class SumsAndTemplateTests(unittest.TestCase):
    def test_sums_bytes_match_published_pre3_file(self):
        facts = pre3_facts()
        data = release.render_sums(facts)
        expected = (
            f"{PRE3_EXE_SHA}  Universal Download Link Resolver.exe\n"
            f"{PRE3_ZIP_SHA}  universal-download-link-resolver-2.2.0-pre.3-source.zip\n"
        ).encode("utf-8")
        self.assertEqual(data, expected)
        self.assertEqual(len(data), 225)
        self.assertEqual(sha256(data), PRE3_SUMS_SHA)
        self.assertEqual(facts["assets"]["sums"]["size"], 225)
        self.assertEqual(facts["assets"]["sums"]["sha256"], PRE3_SUMS_SHA)

    def test_download_table_and_source_section_match_pre3_wording(self):
        facts = pre3_facts()
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 15005, "sha256": "b" * 64}
        table = release.download_table(facts)
        lines = table.splitlines()
        self.assertEqual(lines[0], "| File | Size | SHA-256 |")
        self.assertEqual(lines[1], "| --- | --- | --- |")
        self.assertEqual(
            lines[2],
            f"| `Universal Download Link Resolver.exe` (download name: `Universal.Download.Link.Resolver.exe`) "
            f"| 20,708,895 bytes (19.7 MiB) | `{PRE3_EXE_SHA}` |",
        )
        self.assertEqual(
            lines[3],
            f"| `universal-download-link-resolver-2.2.0-pre.3-source.zip` | 10,575,284 bytes (10.1 MiB) | `{PRE3_ZIP_SHA}` |",
        )
        self.assertEqual(
            lines[4],
            "| `SHA256SUMS.txt` | 225 bytes | Text file with the SHA-256 of the executable and the source ZIP |",
        )
        self.assertEqual(
            release.source_section(facts),
            "The source archive matches the local pre-release tag `v2.2.0-pre.3` (commit `bc9a58e`) "
            "on branch `pre-release/v2.2.0` and has the same 106 files as the tree at that tag.",
        )
        stable = make_facts(tag="v2.2.0")
        self.assertIn("matches the local tag `v2.2.0`", release.source_section(stable))

    def test_placeholders_fill_all_inline_values(self):
        facts = pre3_facts()
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 15005, "sha256": "b" * 64}
        template = "|".join(f"{{{{{name}}}}}" for name in release.INLINE_PLACEHOLDERS)
        filled = release.fill_placeholders(template, facts)
        values = filled.split("|")
        mapping = dict(zip(release.INLINE_PLACEHOLDERS, values))
        self.assertEqual(mapping["tag"], "v2.2.0-pre.3")
        self.assertEqual(mapping["version"], "2.2.0-pre.3")
        self.assertEqual(mapping["tag_object"], "128fa3ccca89f40cdce1e4aad93c5ba88eb37061")
        self.assertEqual(mapping["commit"], "bc9a58ed68188ccba5704aa0d5dd956966a2e240")
        self.assertEqual(mapping["short_commit"], "bc9a58e")
        self.assertEqual(mapping["branch"], "pre-release/v2.2.0")
        self.assertEqual(mapping["date"], "December 27, 2026")
        self.assertEqual(mapping["date_iso"], "2026-12-27")
        self.assertEqual(
            mapping["release_url"],
            "https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.3",
        )
        self.assertEqual(mapping["source_files"], "106")
        self.assertEqual(mapping["unit_tests"], "347")
        self.assertEqual(mapping["smoke_checks"], "37")
        self.assertEqual(mapping["self_test_checks"], "9")
        self.assertEqual(mapping["exe_name"], "Universal Download Link Resolver.exe")
        self.assertEqual(mapping["exe_download_name"], "Universal.Download.Link.Resolver.exe")
        self.assertEqual(mapping["exe_size"], "20,708,895")
        self.assertEqual(mapping["exe_mib"], "19.7 MiB")
        self.assertEqual(mapping["exe_sha256"], PRE3_EXE_SHA)
        self.assertEqual(mapping["zip_name"], "universal-download-link-resolver-2.2.0-pre.3-source.zip")
        self.assertEqual(mapping["zip_size"], "10,575,284")
        self.assertEqual(mapping["zip_mib"], "10.1 MiB")
        self.assertEqual(mapping["zip_sha256"], PRE3_ZIP_SHA)
        self.assertEqual(mapping["sums_name"], "SHA256SUMS.txt")
        self.assertEqual(mapping["sums_size"], "225")
        self.assertEqual(mapping["sums_sha256"], PRE3_SUMS_SHA)
        self.assertNotIn("{{", filled)

    def test_unknown_and_published_placeholders_are_rejected(self):
        facts = make_facts()
        with self.assertRaises(release.ReleaseError) as caught:
            release.fill_placeholders("Hello {{nope}}", facts)
        self.assertIn("Unknown placeholder", str(caught.exception))
        for name in ("release_id", "published_at", "published_date"):
            with self.subTest(name=name):
                with self.assertRaises(release.ReleaseError) as caught:
                    release.fill_placeholders(f"Value {{{{ {name} }}}}", facts)
                self.assertIn("after publication", str(caught.exception))
                with self.assertRaises(release.ReleaseError) as caught:
                    release.render_notes(facts, "{{download_table}}\n\n{{" + name + "}}\n")
                self.assertIn("after publication", str(caught.exception))
                with self.assertRaises(release.ReleaseError):
                    release.check_notes_body("{{download_table}}\n\n{{" + name + "}}\n")

    def test_notes_body_must_have_download_table_and_closed_placeholders(self):
        facts = make_facts()
        with self.assertRaises(release.ReleaseError) as caught:
            release.check_notes_body("No table here for {{tag}}.\n")
        self.assertIn("download_table", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.check_notes_body("{{download_table}}\n\n{{tag\n")
        self.assertIn("unclosed", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.check_notes_body("{{download_table}}\n\n{{Bad Name}}\n")
        self.assertIn("Unknown placeholder", str(caught.exception))

    def test_render_notes_adds_title_and_optional_source_section(self):
        facts = make_facts()
        notes = release.render_notes(facts, "Hello {{tag}}.\n\n{{download_table}}\n").decode("utf-8")
        self.assertTrue(notes.startswith("# Universal Download Link Resolver v2.2.0-pre.4\n\nHello v2.2.0-pre.4.\n\n| File |"))
        self.assertTrue(notes.endswith("\n"))
        self.assertNotIn("source archive", notes)
        with_source = release.render_notes(facts, "{{download_table}}\n\n{{source_section}}\n").decode("utf-8")
        self.assertIn("The source archive matches the local pre-release tag `v2.2.0-pre.4`", with_source)

    def test_notes_skeleton_is_valid_and_mentions_placeholders(self):
        skeleton = release.notes_skeleton()
        release.check_notes_body(skeleton)
        self.assertIn("{{download_table}}", skeleton)
        self.assertIn("{{source_section}}", skeleton)
        self.assertNotIn("# Universal Download Link Resolver", skeleton)


class RecordTextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_publish_guide_unpublished_pre_release(self):
        make_root(self.root)
        (self.root / "release" / "v2.2.0-pre.3").mkdir(parents=True)
        (self.root / "release" / "v2.2.0-pre.3" / "GITHUB_PUBLISH.md").write_text("old", encoding="utf-8")
        facts = make_facts()
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 1234, "sha256": "b" * 64}
        guide = release.render_publish_guide(facts, self.root)
        self.assertTrue(guide.startswith("# Publish the v2.2.0-pre.4 pre-release to GitHub\n"))
        self.assertIn("**Status: not published yet.**", guide)
        self.assertIn("prepared locally on December 27, 2026", guide)
        self.assertIn("Earlier release folders: `release/v2.2.0-pre.3/`.", guide)
        self.assertIn(f"git push origin {TAG}", guide)
        self.assertIn(f"gh release create {TAG} \\", guide)
        self.assertIn('--repo Dabinthemansion/universal-download-link-resolver \\', guide)
        self.assertIn('--title "Universal Download Link Resolver v2.2.0-pre.4" \\', guide)
        self.assertIn(f'--notes-file "release/{TAG}/PRE_RELEASE_NOTES.md" \\', guide)
        self.assertIn("  --prerelease \\\n  --verify-tag", guide)
        self.assertIn("Universal Download Link Resolver.exe", guide)
        self.assertIn("Universal Download Link Resolver.zip", guide)
        self.assertIn('sha256sum "Universal.Download.Link.Resolver.zip"', guide)
        self.assertIn("1,234 bytes", guide)
        self.assertIn(f"# Expected: {sha256(PACKAGE_BYTES)}", guide)
        self.assertIn(f"# Expected: {sha256(ZIP_BYTES)}", guide)
        self.assertIn(f"# Expected: {facts['assets']['sums']['sha256']}", guide)
        self.assertIn(f"tools/release.py published --tag {TAG} --release-id <release id>", guide)
        self.assertIn("gh release edit v2.2.0-pre.4", guide)
        self.assertNotIn("Recorded: release id", guide)

    def test_publish_guide_stable_and_published(self):
        make_root(self.root)
        facts = make_facts(tag="v2.2.0")
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 900, "sha256": "c" * 64}
        facts["published"] = {
            "release_id": 777,
            "published_at": "2026-12-27T10:00:00Z",
            "published_date": "2026-12-27",
        }
        guide = release.render_publish_guide(facts, self.root)
        self.assertTrue(guide.startswith("# Publish the v2.2.0 release to GitHub\n"))
        self.assertIn("**Status: published on December 27, 2026 (2026-12-27T10:00:00Z).**", guide)
        self.assertIn("published as release id `777`", guide)
        self.assertIn("Do not pass `--prerelease` for a stable release.", guide)
        self.assertNotIn("  --prerelease \\", guide)
        self.assertIn(f"--release-id 777 --published-at 2026-12-27T10:00:00Z", guide)
        self.assertIn("Recorded: release id `777`, published `2026-12-27T10:00:00Z`.", guide)
        self.assertNotIn("Earlier release folders", guide)

    def test_readme_current_block_replace_and_insert(self):
        make_root(self.root)
        facts = make_facts(tag="v2.2.0")
        facts["published"] = {
            "release_id": 99,
            "published_at": "2026-12-27T10:00:00Z",
            "published_date": "2026-12-27",
        }
        replaced = release.render_readme_current(README_LINES, self.root, facts)
        self.assertNotIn("Old current release text.", replaced)
        self.assertIn("<!-- release-current:start -->\nThe current GitHub release is [Universal Download Link Resolver v2.2.0]", replaced)
        self.assertIn("(release id `99`, `2026-12-27T10:00:00Z`).", replaced)
        self.assertIn("This is a pre-release, not a stable release.", release.render_readme_current(
            README_LINES, self.root, make_facts(tag="v2.2.0-pre.4", published=facts["published"])
        ))
        self.assertNotIn("This is a pre-release", replaced)
        self.assertIn("\n## Build\n", replaced)
        without_markers = "# Title\n\n## Download\n\nOld paragraph stays.\n\n## Build\n"
        inserted = release.render_readme_current(without_markers, self.root, facts)
        self.assertIn("## Download\n\n<!-- release-current:start -->\n", inserted)
        self.assertIn("<!-- release-current:end -->\n\nOld paragraph stays.\n", inserted)
        with self.assertRaises(release.ReleaseError):
            release.render_readme_current("# Title\n\nNo heading here.\n", self.root, facts)

    def test_readme_current_block_is_unchanged_when_nothing_is_published(self):
        make_root(self.root)
        facts = make_facts()
        self.assertEqual(release.render_readme_current(README_LINES, self.root, facts), README_LINES)

    def test_readme_record_inserts_before_disclaimer_and_replaces_in_place(self):
        facts = make_facts()
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 2048, "sha256": "b" * 64}
        old_lines = (
            "# Universal Download Link Resolver\n\n"
            "Existing record:\n\n- old bullet\n\n"
            "This is an independent helper. It is not affiliated.\n"
        )
        once = release.render_readme_record(old_lines, facts)
        self.assertIn(f"<!-- release-record:{TAG}:start -->\n", once)
        self.assertTrue(once.endswith("<!-- release-record:v2.2.0-pre.4:end -->\n\nThis is an independent helper. It is not affiliated.\n"))
        self.assertIn(f"Release record `{TAG}` (prepared December 27, 2026, not yet published):", once)
        self.assertIn("not yet published to GitHub.", once)
        self.assertNotIn("was published", once)
        self.assertEqual(release.render_readme_record(once, facts), once)
        published = dict(facts)
        published["published"] = {
            "release_id": 321,
            "published_at": "2026-12-27T11:00:00Z",
            "published_date": "2026-12-27",
        }
        twice = release.render_readme_record(once, published)
        self.assertEqual(twice.count(f"<!-- release-record:{TAG}:start -->"), 1)
        self.assertIn(f"Release record `{TAG}` (published December 27, 2026):", twice)
        self.assertIn("was published as a pre-release on December 27, 2026 (release id `321`, `2026-12-27T11:00:00Z`).", twice)
        self.assertEqual(release.render_readme_record(twice, published), twice)
        without_disclaimer = release.render_readme_record("# Title\n\nText.\n", facts)
        self.assertTrue(without_disclaimer.endswith("<!-- release-record:v2.2.0-pre.4:end -->\n"))
        self.assertIn("Text.\n\n<!-- release-record:v2.2.0-pre.4:start -->", without_disclaimer)

    def test_checklist_record_appends_and_updates_in_place(self):
        facts = make_facts()
        facts["assets"]["notes"] = {"name": release.NOTES_NAME, "size": 2048, "sha256": "b" * 64}
        once = release.render_checklist_record(CHECKLIST_FIXTURE, facts)
        self.assertTrue(once.startswith(CHECKLIST_FIXTURE))
        self.assertIn(f"<!-- release-record:{TAG}:start -->\n## Release record `{TAG}` (prepared December 27, 2026, not yet published)\n\n", once)
        self.assertTrue(once.endswith(f"<!-- release-record:{TAG}:end -->\n"))
        self.assertEqual(release.render_checklist_record(once, facts), once)
        published = dict(facts)
        published["published"] = {
            "release_id": 321,
            "published_at": "2026-12-27T11:00:00Z",
            "published_date": "2026-12-27",
        }
        twice = release.render_checklist_record(once, published)
        self.assertEqual(twice.count(f"<!-- release-record:{TAG}:start -->"), 1)
        self.assertIn(f"## Release record `{TAG}` (published December 27, 2026)", twice)
        self.assertIn("release id `321`", twice)
        self.assertEqual(release.render_checklist_record(twice, published), twice)

    def test_replace_marked_block_rejects_broken_markers(self):
        with self.assertRaises(release.ReleaseError):
            release.replace_marked_block("a\n<!-- start -->\nb\n", "<!-- start -->", "<!-- end -->", "x", "doc")
        with self.assertRaises(release.ReleaseError):
            release.replace_marked_block("a <!-- start -->\nb\n<!-- end -->\n", "<!-- start -->", "<!-- end -->", "x", "doc")
        with self.assertRaises(release.ReleaseError):
            release.replace_marked_block(
                "<!-- start -->\n<!-- start -->\n<!-- end -->\n", "<!-- start -->", "<!-- end -->", "x", "doc"
            )

    def test_current_release_block_lists_assets_and_wording(self):
        facts = make_facts()
        facts["published"] = {
            "release_id": 555,
            "published_at": "2026-12-27T10:00:00Z",
            "published_date": "2026-12-27",
        }
        block = release.current_release_block(facts)
        self.assertTrue(block.startswith("The current GitHub pre-release is [Universal Download Link Resolver v2.2.0-pre.4]("))
        self.assertIn("| `Universal.Download.Link.Resolver.zip` (label `Universal Download Link Resolver.zip`) |", block)
        self.assertIn(f"| `universal-download-link-resolver-2.2.0-pre.4-source.zip` |", block)
        self.assertIn(f"| `SHA256SUMS.txt` | 225 bytes | `{facts['assets']['sums']['sha256']}` |", block)
        self.assertIn("Unpack the ZIP and run `Universal Download Link Resolver.exe` from the folder.", block)
        self.assertIn("This is a pre-release, not a stable release. The executable is unsigned.", block)

    def test_current_release_block_keeps_legacy_executable_wording(self):
        facts = pre3_facts()
        facts["published"] = {
            "release_id": 555,
            "published_at": "2026-12-27T10:00:00Z",
            "published_date": "2026-12-27",
        }
        block = release.current_release_block(facts)
        self.assertIn("| `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`) |", block)
        self.assertIn(
            "Rename the downloaded executable before you run `sha256sum -c SHA256SUMS.txt`", block
        )


class WriteRecordsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = make_root(Path(self.temp.name))

    def snapshot(self) -> dict[str, bytes]:
        paths = [
            self.root / "README.md",
            self.root / "docs" / "PRE_RELEASE_CHECKLIST.md",
            self.root / "release" / TAG / release.FACTS_NAME,
            self.root / "release" / TAG / release.SUMS_NAME,
            self.root / "release" / TAG / release.NOTES_NAME,
            self.root / "release" / TAG / release.PUBLISH_GUIDE_NAME,
        ]
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in paths}

    def test_write_records_writes_every_record_from_one_set_of_facts(self):
        facts = make_facts()
        folder = install_fake_assets(self.root, facts)
        release.write_records(self.root, facts)
        sums_bytes = (folder / release.SUMS_NAME).read_bytes()
        notes_bytes = (folder / release.NOTES_NAME).read_bytes()
        guide = (folder / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        saved = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        readme_raw = (self.root / "README.md").read_bytes()
        readme = readme_raw.decode("utf-8")
        checklist_raw = (self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").read_bytes()
        checklist = checklist_raw.decode("utf-8")

        self.assertEqual(len(sums_bytes), 225)
        self.assertEqual(
            sums_bytes.decode("utf-8"),
            f"{sha256(PACKAGE_BYTES)}  Universal Download Link Resolver.zip\n"
            f"{sha256(ZIP_BYTES)}  universal-download-link-resolver-2.2.0-pre.4-source.zip\n",
        )
        exe_sha = sha256(PACKAGE_BYTES)
        zip_sha = sha256(ZIP_BYTES)
        sums_sha = sha256(sums_bytes)
        notes_sha = sha256(notes_bytes)
        self.assertEqual(saved["assets"]["exe"]["sha256"], exe_sha)
        self.assertEqual(saved["assets"]["zip"]["sha256"], zip_sha)
        self.assertEqual(saved["assets"]["sums"], {"name": "SHA256SUMS.txt", "size": 225, "sha256": sums_sha})
        self.assertEqual(
            saved["assets"]["notes"],
            {"name": "PRE_RELEASE_NOTES.md", "size": len(notes_bytes), "sha256": notes_sha},
        )
        self.assertIsNone(saved["published"])
        for value in (exe_sha, zip_sha, sums_sha, notes_sha, TAG, COMMIT, "December 27, 2026", "109 files"):
            self.assertIn(value, guide)
        self.assertTrue(notes_bytes.startswith(b"# Universal Download Link Resolver v2.2.0-pre.4\n\nIntro for v2.2.0-pre.4 on December 27, 2026 (2026-12-27)"))
        self.assertIn("367 unit tests, 37 smoke checks, 9 self-test checks, 109 files", notes_bytes.decode("utf-8"))
        self.assertIn("The source archive matches the local pre-release tag `v2.2.0-pre.4` (commit `2222222`)", notes_bytes.decode("utf-8"))
        for value in (exe_sha, zip_sha, sums_sha, notes_sha, TAG, COMMIT, TAG_OBJECT, "367 unit tests"):
            self.assertIn(value, readme)
            self.assertIn(value, checklist)
        self.assertIn("Old current release text.", readme)
        self.assertNotIn(b"\n", readme_raw.replace(b"\r\n", b""), "README must keep CRLF line endings")
        self.assertEqual(readme_raw.count(b"\r\n"), readme_raw.count(b"\n"))
        self.assertNotIn(b"\r", checklist_raw)
        self.assertIn(f"<!-- release-record:{TAG}:start -->", checklist)
        self.assertTrue(checklist.endswith(f"<!-- release-record:{TAG}:end -->\n"))
        self.assertIn("This is an independent helper.", readme)

    def test_render_is_idempotent(self):
        facts = make_facts()
        install_fake_assets(self.root, facts)
        release.write_records(self.root, facts)
        first = self.snapshot()
        self.assertEqual(release.render(self.root, TAG), facts)
        self.assertEqual(self.snapshot(), first)
        self.assertEqual(json.loads(first[f"release/{TAG}/release.json"])["assets"]["notes"]["sha256"], sha256(first[f"release/{TAG}/PRE_RELEASE_NOTES.md"]))

    def test_record_publication_updates_all_records_and_stays_idempotent(self):
        facts = make_facts()
        install_fake_assets(self.root, facts)
        release.write_records(self.root, facts)
        published = release.record_publication(self.root, TAG, "555", "2026-12-27T10:00:00Z")
        self.assertEqual(
            published["published"],
            {"release_id": 555, "published_at": "2026-12-27T10:00:00Z", "published_date": "2026-12-27"},
        )
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        checklist = (self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        guide = (self.root / "release" / TAG / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        saved = json.loads((self.root / "release" / TAG / release.FACTS_NAME).read_text(encoding="utf-8"))
        self.assertNotIn("Old current release text.", readme)
        self.assertIn("The current GitHub pre-release is [Universal Download Link Resolver v2.2.0-pre.4]", readme)
        self.assertIn("release id `555`, `2026-12-27T10:00:00Z`", readme)
        self.assertIn("Release record `v2.2.0-pre.4` (published December 27, 2026):", readme)
        self.assertIn("was published as a pre-release on December 27, 2026 (release id `555`", readme)
        self.assertIn("## Release record `v2.2.0-pre.4` (published December 27, 2026)", checklist)
        self.assertIn("release id `555`", checklist)
        self.assertIn("**Status: published on December 27, 2026 (2026-12-27T10:00:00Z).**", guide)
        self.assertEqual(saved["published"]["release_id"], 555)
        first = self.snapshot()
        self.assertEqual(release.record_publication(self.root, TAG, 555, "2026-12-27T10:00:00Z"), published)
        self.assertEqual(self.snapshot(), first)
        self.assertEqual(release.render(self.root, TAG), published)
        self.assertEqual(self.snapshot(), first)

    def test_notes_body_change_updates_notes_asset_in_facts_and_guide(self):
        facts = make_facts()
        folder = install_fake_assets(self.root, facts)
        release.write_records(self.root, facts)
        first_notes = (folder / release.NOTES_NAME).read_bytes()
        changed_body = BODY + "\nOne more line for {{tag}}.\n"
        (folder / release.NOTES_BODY_NAME).write_bytes(changed_body.encode("utf-8"))
        release.write_records(self.root, facts)
        second_notes = (folder / release.NOTES_NAME).read_bytes()
        self.assertNotEqual(first_notes, second_notes)
        saved = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(saved["assets"]["notes"]["size"], len(second_notes))
        self.assertEqual(saved["assets"]["notes"]["sha256"], sha256(second_notes))
        guide = (folder / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        self.assertIn(f"{len(second_notes):,} bytes, SHA-256 `{sha256(second_notes)}`", guide)
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn(sha256(second_notes), readme)

    def test_highest_published_release_fills_the_current_block(self):
        pre = make_facts()
        install_fake_assets(self.root, pre)
        release.write_records(self.root, pre)
        release.record_publication(self.root, TAG, 555, "2026-12-27T10:00:00Z")
        stable = make_facts(tag="v2.2.0")
        install_fake_assets(self.root, stable)
        release.write_records(self.root, stable)
        self.assertIn("The current GitHub pre-release is [Universal Download Link Resolver v2.2.0-pre.4]", (self.root / "README.md").read_text(encoding="utf-8"))
        release.record_publication(self.root, "v2.2.0", 556, "2026-12-28T09:00:00Z")
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn("The current GitHub release is [Universal Download Link Resolver v2.2.0]", readme)
        self.assertNotIn("The current GitHub pre-release is", readme)
        self.assertNotIn("This is a pre-release, not a stable release.", readme)
        release.write_records(self.root, pre)
        self.assertIn("The current GitHub release is [Universal Download Link Resolver v2.2.0]", (self.root / "README.md").read_text(encoding="utf-8"))

    def test_sums_mismatch_and_asset_mismatch_are_rejected(self):
        facts = make_facts()
        folder = install_fake_assets(self.root, facts)
        bad = json.loads(json.dumps(facts))
        bad["assets"]["sums"]["sha256"] = "0" * 64
        with self.assertRaises(release.ReleaseError) as caught:
            release.write_records(self.root, bad)
        self.assertIn("SHA256SUMS.txt does not match", str(caught.exception))
        (folder / release.APP_ZIP_NAME).write_bytes(PACKAGE_BYTES + b"changed")
        with self.assertRaises(release.ReleaseError) as caught:
            release.write_records(self.root, facts)
        self.assertIn("does not match release.json", str(caught.exception))
        (folder / release.APP_ZIP_NAME).unlink()
        with self.assertRaises(release.ReleaseError) as caught:
            release.write_records(self.root, facts)
        self.assertIn("Missing release asset", str(caught.exception))
        self.assertFalse((folder / release.FACTS_NAME).exists())

    def test_missing_notes_body_and_missing_documents_are_rejected(self):
        facts = make_facts()
        folder = install_fake_assets(self.root, facts)
        (folder / release.NOTES_BODY_NAME).unlink()
        with self.assertRaises(release.ReleaseError) as caught:
            release.write_records(self.root, facts)
        self.assertIn("Missing notes body", str(caught.exception))
        install_fake_assets(self.root, facts)
        (self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").unlink()
        with self.assertRaises(release.ReleaseError) as caught:
            release.write_records(self.root, facts)
        self.assertIn("docs/PRE_RELEASE_CHECKLIST.md", str(caught.exception))

    def test_validate_facts_accepts_valid_and_rejects_corrupt_values(self):
        valid = make_facts()
        self.assertIs(release.validate_facts(valid), valid)
        legacy = pre3_facts()
        self.assertIs(release.validate_facts(legacy), legacy)

        def mutate(mutator):
            copy = json.loads(json.dumps(valid))
            mutator(copy)
            return copy

        cases = {
            "schema": lambda f: f.__setitem__("schema", 2),
            "tag": lambda f: f.__setitem__("tag", "2.2.0"),
            "version": lambda f: f.__setitem__("version", "2.2.1-pre.4"),
            "prerelease": lambda f: f.__setitem__("prerelease", False),
            "tag_object": lambda f: f.__setitem__("tag_object", "abc"),
            "commit": lambda f: f.__setitem__("commit", "ABC" * 13 + "!"),
            "branch": lambda f: f.__setitem__("branch", "two words"),
            "date": lambda f: f.__setitem__("date", "2026-02-30"),
            "unit_tests": lambda f: f.__setitem__("unit_tests", True),
            "source_files": lambda f: f.__setitem__("source_files", 0),
            "exe name": lambda f: f["assets"]["exe"].__setitem__("name", "other.exe"),
            "zip name": lambda f: f["assets"]["zip"].__setitem__("name", "other.zip"),
            "notes sha": lambda f: f["assets"]["notes"].__setitem__("sha256", "A" * 64),
            "sums size": lambda f: f["assets"]["sums"].__setitem__("size", "225"),
            "published id": lambda f: f.__setitem__("published", {"release_id": 0, "published_at": "2026-12-27T10:00:00Z", "published_date": "2026-12-27"}),
            "published time": lambda f: f.__setitem__("published", {"release_id": 5, "published_at": "2026-12-27T25:00:00Z", "published_date": "2026-12-27"}),
            "published date": lambda f: f.__setitem__("published", {"release_id": 5, "published_at": "2026-12-27T10:00:00Z", "published_date": "2026-12-28"}),
            "published before release": lambda f: f.__setitem__("published", {"release_id": 5, "published_at": "2026-12-26T10:00:00Z", "published_date": "2026-12-26"}),
        }
        for name, mutator in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(release.ReleaseError):
                    release.validate_facts(mutate(mutator))
        with self.assertRaises(release.ReleaseError):
            release.validate_facts([])


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = make_root(Path(self.temp.name))

    def write_body(self, body: str = BODY) -> None:
        folder = self.root / "release" / TAG
        folder.mkdir(parents=True, exist_ok=True)
        (folder / release.NOTES_BODY_NAME).write_bytes(body.encode("utf-8"))

    def assertNoPreparedRecords(self):
        folder = self.root / "release" / TAG
        if folder.exists():
            self.assertEqual([path.name for path in folder.iterdir()], [release.NOTES_BODY_NAME])
        self.assertFalse((folder / release.FACTS_NAME).exists())

    def assertNoBuildCalls(self, runner):
        for call in runner.calls:
            line = " ".join(call)
            for word in ("unittest", "ui_smoke", "PyInstaller", "app.py"):
                self.assertNotIn(word, line)

    def test_prepare_writes_skeleton_first_then_prepares(self):
        runner = FakeRunner(self.root)
        outcome = release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIsNone(outcome.facts)
        self.assertEqual(outcome.notes_template, self.root / "release" / TAG / release.NOTES_BODY_NAME)
        self.assertNoBuildCalls(runner)
        self.assertIn(["git", "ls-tree", "-r", "--name-only", f"refs/tags/{TAG}"], [call[:1] + call[1:] for call in runner.calls])
        folder = self.root / "release" / TAG
        self.assertEqual(sorted(path.name for path in folder.iterdir()), [release.NOTES_BODY_NAME])
        skeleton = (folder / release.NOTES_BODY_NAME).read_text(encoding="utf-8")
        self.assertIn("{{download_table}}", skeleton)
        self.assertFalse((folder / release.FACTS_NAME).exists())
        self.assertEqual((self.root / "README.md").read_bytes(), README_FIXTURE.encode("utf-8"))

        (folder / release.NOTES_BODY_NAME).write_bytes(BODY.encode("utf-8"))
        outcome = release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        facts = outcome.facts
        self.assertIsNone(outcome.notes_template)
        self.assertEqual(facts["tag"], TAG)
        self.assertEqual(facts["version"], "2.2.0-pre.4")
        self.assertTrue(facts["prerelease"])
        self.assertEqual(facts["tag_object"], TAG_OBJECT)
        self.assertEqual(facts["commit"], COMMIT)
        self.assertEqual(facts["branch"], "pre-release/v2.2.0")
        self.assertEqual(facts["date"], "2026-12-27")
        self.assertEqual(facts["source_files"], 3)
        self.assertEqual(facts["unit_tests"], 12)
        self.assertEqual(facts["smoke_checks"], 3)
        self.assertEqual(facts["self_test_checks"], 4)
        self.assertIsNone(facts["published"])
        package = folder / release.APP_ZIP_NAME
        self.assertEqual(facts["assets"]["exe"]["name"], release.APP_ZIP_NAME)
        self.assertEqual(facts["assets"]["exe"]["sha256"], sha256(package.read_bytes()))
        self.assertEqual(facts["assets"]["exe"]["size"], package.stat().st_size)
        with zipfile.ZipFile(package) as archive:
            names = archive.namelist()
            self.assertIn(f"{release.APP_DIR_NAME}/{release.EXE_NAME}", names)
            self.assertIn(f"{release.APP_DIR_NAME}/_internal/base_library.zip", names)
            self.assertIn(f"{release.APP_DIR_NAME}/{release.INSTALLER_LAUNCHER_NAME}", names)
            self.assertEqual(archive.read(f"{release.APP_DIR_NAME}/{release.EXE_NAME}"), PACKAGE_BYTES)
            self.assertEqual(
                archive.read(f"{release.APP_DIR_NAME}/{release.INSTALLER_LAUNCHER_NAME}"),
                LAUNCHER_BYTES,
            )
        self.assertEqual(facts["assets"]["zip"]["sha256"], sha256(runner.zip_bytes))
        self.assertEqual(facts["assets"]["zip"]["size"], len(runner.zip_bytes))
        self.assertEqual(facts["assets"]["zip"]["name"], "universal-download-link-resolver-2.2.0-pre.4-source.zip")
        self.assertEqual(facts["assets"]["sums"]["size"], 225)
        on_disk = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(on_disk, facts)
        self.assertEqual((folder / release.APP_ZIP_NAME).read_bytes(), package.read_bytes())
        self.assertEqual((folder / release.SUMS_NAME).read_bytes(), release.render_sums(facts))
        self.assertIn(b"# Universal Download Link Resolver v2.2.0-pre.4\n", (folder / release.NOTES_NAME).read_bytes())

    def test_main_prepare_then_published_then_render_share_one_set_of_facts(self):
        self.write_body()
        (self.root / "release" / "v2.2.0-pre.3").mkdir(parents=True)
        (self.root / "release" / "v2.2.0-pre.3" / "GITHUB_PUBLISH.md").write_text("old guide", encoding="utf-8")
        runner = FakeRunner(self.root)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release.main(["prepare", "--tag", TAG, "--date", "2026-12-27"], root=self.root, runner=runner)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(f"Prepared release {TAG} in release/{TAG}/", out.getvalue())
        self.assertIn("Checks: 12 unit tests, 3 UI smoke checks, 4 self-test checks", out.getvalue())
        self.assertIn(f"Running the unit tests for tag {TAG} ...", out.getvalue())
        self.assertIn("Building the one-folder app with PyInstaller ...", out.getvalue())
        self.assertIn("Writing the release records ...", out.getvalue())
        folder = self.root / "release" / TAG
        facts = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        guide = (folder / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        self.assertIn("Earlier release folders: `release/v2.2.0-pre.3/`.", guide)
        self.assertIn("not published yet", guide)
        readme_before = (self.root / "README.md").read_bytes()
        self.assertIn("Old current release text.", readme_before.decode("utf-8"))
        self.assertIn(f"<!-- release-record:{TAG}:start -->", readme_before.decode("utf-8"))

        commands = [" ".join(call) for call in runner.calls]
        self.assertTrue(any("git status --porcelain" in line for line in commands))
        self.assertTrue(any("git cat-file -t refs/tags/v2.2.0-pre.4" in line for line in commands))
        self.assertTrue(any("git archive --format=zip --prefix=universal-download-link-resolver-2.2.0-pre.4/" in line for line in commands))
        self.assertTrue(any("git archive" in line and "refs/tags/v2.2.0-pre.4" in line for line in commands))
        self.assertTrue(any("PyInstaller --noconfirm --clean" in line for line in commands))
        self.assertTrue(any("tools/ui_smoke.py" in line for line in commands))
        self.assertTrue(any("app.py --self-test" in line for line in commands))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release.main(
                ["published", "--tag", TAG, "--release-id", "555", "--published-at", "2026-12-27T10:00:00Z"],
                root=self.root,
                runner=runner,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(f"Recorded publication of {TAG}: release id 555, published 2026-12-27T10:00:00Z.", out.getvalue())
        self.assertIn("gh release edit v2.2.0-pre.4", out.getvalue())

        facts = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        checklist = (self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        guide = (folder / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        notes = (folder / release.NOTES_NAME).read_bytes()
        sums = (folder / release.SUMS_NAME).read_bytes()
        exe_sha = sha256((folder / release.APP_ZIP_NAME).read_bytes())
        zip_sha = sha256(runner.zip_bytes)
        self.assertEqual(facts["published"], {"release_id": 555, "published_at": "2026-12-27T10:00:00Z", "published_date": "2026-12-27"})
        self.assertEqual(facts["assets"]["notes"]["sha256"], sha256(notes))
        self.assertEqual(facts["assets"]["sums"]["sha256"], sha256(sums))
        self.assertNotIn("Old current release text.", readme)
        for value in (exe_sha, zip_sha, sha256(sums), sha256(notes), TAG, COMMIT, "555", "2026-12-27T10:00:00Z"):
            self.assertIn(value, readme)
            self.assertIn(value, checklist)
            self.assertIn(value, guide)
        self.assertIn("## Release record `v2.2.0-pre.4` (published December 27, 2026)", checklist)
        self.assertIn("The current GitHub pre-release is [Universal Download Link Resolver v2.2.0-pre.4]", readme)
        self.assertIn("**Status: published on December 27, 2026 (2026-12-27T10:00:00Z).**", guide)
        self.assertIn('sha256sum "Universal.Download.Link.Resolver.zip"', guide)
        self.assertEqual(
            sums.decode("utf-8"),
            f"{exe_sha}  Universal Download Link Resolver.zip\n{zip_sha}  universal-download-link-resolver-2.2.0-pre.4-source.zip\n",
        )
        self.assertIn("Intro for v2.2.0-pre.4 on December 27, 2026 (2026-12-27)", notes.decode("utf-8"))
        self.assertIn("12 unit tests, 3 smoke checks, 4 self-test checks, 3 files", notes.decode("utf-8"))
        readme_raw = (self.root / "README.md").read_bytes()
        self.assertEqual(readme_raw.count(b"\r\n"), readme_raw.count(b"\n"))

        names = [
            self.root / "README.md",
            self.root / "docs" / "PRE_RELEASE_CHECKLIST.md",
            folder / release.FACTS_NAME,
            folder / release.SUMS_NAME,
            folder / release.NOTES_NAME,
            folder / release.PUBLISH_GUIDE_NAME,
        ]
        snapshot = {path.name: path.read_bytes() for path in names}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release.main(["render", "--tag", TAG], root=self.root, runner=runner)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(f"Rendered release records for {TAG}:", out.getvalue())
        self.assertEqual({path.name: path.read_bytes() for path in names}, snapshot)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release.main(
                ["published", "--tag", TAG, "--release-id", "556", "--published-at", "2026-12-28T08:00:00Z"],
                root=self.root,
                runner=runner,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("Replaced the recorded publication (release id 555, 2026-12-27T10:00:00Z).", out.getvalue())
        facts = json.loads((folder / release.FACTS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(
            facts["published"],
            {"release_id": 556, "published_at": "2026-12-28T08:00:00Z", "published_date": "2026-12-28"},
        )
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn("release id `556`, `2026-12-28T08:00:00Z`", readme)
        self.assertNotIn("release id `555`", readme)
        self.assertNotIn("2026-12-27T10:00:00Z", readme)
        guide = (folder / release.PUBLISH_GUIDE_NAME).read_text(encoding="utf-8")
        self.assertIn("Recorded: release id `556`, published `2026-12-28T08:00:00Z`.", guide)
        self.assertIn("--release-id 556 --published-at 2026-12-28T08:00:00Z", guide)
        checklist = (self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        self.assertIn("release id `556`, `2026-12-28T08:00:00Z`", checklist)
        self.assertNotIn("release id `555`", checklist)

    def test_prepare_refuses_existing_release(self):
        self.write_body()
        runner = FakeRunner(self.root)
        release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        folder = self.root / "release" / TAG
        before = {path.name: path.read_bytes() for path in folder.iterdir()}
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("already exists", str(caught.exception))
        self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir()}, before)

    def test_prepare_refuses_dirty_tree(self):
        self.write_body()
        runner = FakeRunner(self.root, status=" M README.md\n")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-28", runner=runner)
        self.assertIn("uncommitted changes", str(caught.exception))
        self.assertIn("M README.md", str(caught.exception))
        self.assertFalse((self.root / "release" / TAG / release.FACTS_NAME).exists())

    def test_prepare_refuses_wrong_head_wrong_tag_and_detached_head(self):
        self.write_body()
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=FakeRunner(self.root, head=OTHER_COMMIT))
        self.assertIn("Check out the tagged commit", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=FakeRunner(self.root, tag_type=None))
        self.assertIn("does not exist", str(caught.exception))
        self.assertIn("git tag -a v2.2.0-pre.4", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=FakeRunner(self.root, tag_type="commit"))
        self.assertIn("not an annotated tag", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=FakeRunner(self.root, branch=None))
        self.assertIn("detached", str(caught.exception))
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=FakeRunner(self.root, tree_files=[]))
        self.assertIn("no files", str(caught.exception))
        self.assertFalse((self.root / "release" / TAG / release.FACTS_NAME).exists())

    def test_prepare_refuses_version_mismatch_bad_inputs_and_bad_body(self):
        runner = FakeRunner(self.root)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, "v2.3.0-pre.1", date_text="2026-12-27", runner=runner)
        self.assertIn(f"app version is {__version__}", str(caught.exception))
        with self.assertRaises(release.ReleaseError):
            release.prepare(self.root, "2.2.0", date_text="2026-12-27", runner=runner)
        self.write_body()
        with self.assertRaises(release.ReleaseError):
            release.prepare(self.root, TAG, date_text="27-12-2026", runner=runner)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", body_path=str(self.root / "missing.md"), runner=runner)
        self.assertIn("Notes body not found", str(caught.exception))
        self.write_body("No table placeholder here, only {{tag}}.\n")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("download_table", str(caught.exception))
        self.assertNoBuildCalls(runner)

    def test_prepare_refuses_unknown_or_publication_placeholder_before_building(self):
        runner = FakeRunner(self.root)
        self.write_body("{{download_table}}\n\n{{mystery}}\n")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("Unknown placeholder", str(caught.exception))
        self.write_body("{{download_table}}\n\n{{release_id}}\n")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("after publication", str(caught.exception))
        self.assertNoBuildCalls(runner)

    def test_prepare_checks_git_state_before_writing_the_skeleton(self):
        runner = FakeRunner(self.root, status=" M README.md\n")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("uncommitted changes", str(caught.exception))
        self.assertFalse((self.root / "release" / TAG).exists())
        runner = FakeRunner(self.root, tag_type=None)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("does not exist", str(caught.exception))
        self.assertFalse((self.root / "release" / TAG).exists())
        self.assertEqual((self.root / "README.md").read_bytes(), README_FIXTURE.encode("utf-8"))

    def test_prepare_requires_the_installer_launcher_before_building(self):
        self.write_body()
        (self.root / release.INSTALLER_LAUNCHER_NAME).unlink()
        runner = FakeRunner(self.root)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("Missing installer launcher", str(caught.exception))
        self.assertIn(release.INSTALLER_LAUNCHER_NAME, str(caught.exception))
        self.assertNoPreparedRecords()
        self.assertNoBuildCalls(runner)

    def test_prepare_checks_source_zip_files_and_bytes(self):
        self.write_body()
        runner = FakeRunner(self.root, archive_file_count=1)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn(f"The source ZIP holds 1 files, but tag {TAG} lists 3 files in git ls-tree.", str(caught.exception))
        self.assertIn("export-ignore", str(caught.exception))
        self.assertNoPreparedRecords()
        runner = FakeRunner(self.root, archive_bytes=b"this is not a zip archive")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("The source ZIP could not be read", str(caught.exception))
        self.assertNoPreparedRecords()
        self.assertEqual((self.root / "README.md").read_bytes(), README_FIXTURE.encode("utf-8"))

    def test_prepare_body_option_copies_body_into_release_folder(self):
        outside = self.root / "my-notes.md"
        outside.write_bytes((BODY + "\nFrom a separate file.\n").encode("utf-8"))
        runner = FakeRunner(self.root)
        outcome = release.prepare(self.root, TAG, date_text="2026-12-27", body_path=str(outside), runner=runner)
        folder = self.root / "release" / TAG
        self.assertEqual((folder / release.NOTES_BODY_NAME).read_bytes(), (BODY + "\nFrom a separate file.\n").encode("utf-8"))
        self.assertIn("From a separate file.", (folder / release.NOTES_NAME).read_text(encoding="utf-8"))
        self.assertEqual(outcome.facts["unit_tests"], 12)

    def test_prepare_fails_on_unit_test_failure(self):
        self.write_body()
        runner = FakeRunner(self.root, fail_on="unittest")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("Unit tests failed (exit code 1).", str(caught.exception))
        self.assertIn("unittest exploded", str(caught.exception))
        self.assertNoPreparedRecords()
        self.assertEqual((self.root / "README.md").read_bytes(), README_FIXTURE.encode("utf-8"))
        self.assertFalse(any("PyInstaller" in " ".join(call) for call in runner.calls))

    def test_prepare_fails_on_bad_test_counts_and_missing_smoke_ok(self):
        self.write_body()
        runner = FakeRunner(self.root)
        runner.unit_tests = 0
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("reported no tests", str(caught.exception))
        runner = FakeRunner(self.root, smoke_ok=False)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("UI_SMOKE_OK", str(caught.exception))
        runner = FakeRunner(self.root, smoke_checks=0)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("no PASS lines", str(caught.exception))
        self.assertNoPreparedRecords()

    def test_prepare_fails_on_self_test_failure_or_wrong_version(self):
        self.write_body()
        runner = FakeRunner(self.root, selftest_ok=False)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("source self-test did not pass", str(caught.exception))
        runner = FakeRunner(self.root, selftest_version="9.9.9")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("reported version '9.9.9'", str(caught.exception))
        self.assertNoPreparedRecords()

    def test_prepare_fails_when_pyinstaller_or_git_archive_fails_and_cleans_up(self):
        self.write_body()
        runner = FakeRunner(self.root, pyinstaller_writes_exe=False)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("without creating the app folder dist/", str(caught.exception))
        self.assertNoPreparedRecords()

        runner = FakeRunner(self.root, pyinstaller_writes_internal=False)
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("without creating the app folder dist/", str(caught.exception))
        self.assertNoPreparedRecords()

        runner = FakeRunner(self.root, fail_on="git archive")
        with self.assertRaises(release.ReleaseError) as caught:
            release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("git archive failed (exit code 1).", str(caught.exception))
        self.assertNoPreparedRecords()
        self.assertEqual((self.root / "README.md").read_bytes(), README_FIXTURE.encode("utf-8"))
        self.assertEqual((self.root / "docs" / "PRE_RELEASE_CHECKLIST.md").read_bytes(), CHECKLIST_FIXTURE.encode("utf-8"))

    def test_prepare_cleans_up_partial_app_zip_when_packing_fails(self):
        self.write_body()
        runner = FakeRunner(self.root)

        def broken_pack(source, target):
            target.write_bytes(b"partial")
            raise OSError("disk full")

        with mock.patch.object(release, "pack_app_folder", side_effect=broken_pack):
            with self.assertRaises(OSError) as caught:
                release.prepare(self.root, TAG, date_text="2026-12-27", runner=runner)
        self.assertIn("disk full", str(caught.exception))
        self.assertNoPreparedRecords()

    def test_pack_app_folder_rejects_an_empty_folder(self):
        empty = self.root / "dist" / "empty"
        empty.mkdir(parents=True)
        with self.assertRaises(release.ReleaseError) as caught:
            release.pack_app_folder(empty, self.root / "empty.zip")
        self.assertIn("holds no files", str(caught.exception))
        self.assertFalse((self.root / "empty.zip").exists())

    def test_main_reports_errors_and_validates_published_inputs(self):
        self.write_body()
        runner = FakeRunner(self.root, status=" M app.py\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = release.main(["prepare", "--tag", TAG], root=self.root, runner=runner)
        self.assertEqual(code, 1)
        self.assertIn("error: The git working tree has uncommitted changes.", err.getvalue())

        runner = FakeRunner(self.root)
        with contextlib.redirect_stdout(io.StringIO()):
            release.main(["prepare", "--tag", TAG, "--date", "2026-12-27"], root=self.root, runner=runner)
        facts_path = self.root / "release" / TAG / release.FACTS_NAME
        before = facts_path.read_bytes()
        for argv in (
            ["published", "--tag", TAG, "--release-id", "0", "--published-at", "2026-12-27T10:00:00Z"],
            ["published", "--tag", TAG, "--release-id", "555", "--published-at", "yesterday"],
            ["published", "--tag", TAG, "--release-id", "555", "--published-at", "2026-12-26T10:00:00Z"],
        ):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = release.main(argv, root=self.root, runner=runner)
                self.assertEqual(code, 1)
                self.assertIn("error:", err.getvalue())
                self.assertEqual(facts_path.read_bytes(), before)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = release.main(["render", "--tag", "v2.2.1-pre.1"], root=self.root, runner=runner)
        self.assertEqual(code, 1)
        self.assertIn("Missing release/v2.2.1-pre.1/release.json", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = release.main(["published", "--tag", TAG, "--release-id", "555", "--published-at", "2026-12-27T10:00:00Z"], root=self.root, runner=runner)
        self.assertEqual(code, 0, err.getvalue())

    def test_main_prepare_skeleton_message(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release.main(["prepare", "--tag", TAG, "--date", "2026-12-27"], root=self.root, runner=FakeRunner(self.root))
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(f"Wrote the release notes template release/{TAG}/NOTES_BODY.md.", out.getvalue())
        self.assertIn(f"tools/release.py prepare --tag {TAG} --date 2026-12-27", out.getvalue())
        self.assertTrue((self.root / "release" / TAG / release.NOTES_BODY_NAME).is_file())


RECORD_MARKER_PREFIX = "<!-- release-record:"
RECORD_MARKER_LINE_RE = re.compile(r"^<!-- release-record:([^:<>]+):(start|end) -->$")


def assert_well_formed_record_markers(test: unittest.TestCase, text: str, label: str) -> None:
    """Accept paired release-record markers from tools/release.py and reject broken ones."""
    found: list[tuple[str, str]] = []
    for line in text.split("\n"):
        if RECORD_MARKER_PREFIX not in line:
            continue
        match = RECORD_MARKER_LINE_RE.fullmatch(line)
        test.assertIsNotNone(match, f"{label}: malformed release-record marker line: {line!r}")
        assert match is not None
        found.append((match.group(1), match.group(2)))
    test.assertEqual(
        text.count(RECORD_MARKER_PREFIX),
        len(found),
        f"{label}: each release-record marker must be on its own line",
    )
    open_tags: list[str] = []
    seen: set[str] = set()
    for tag, kind in found:
        if kind == "start":
            try:
                release.validate_tag(tag)
            except release.ReleaseError as exc:
                test.fail(f"{label}: release-record tag {tag!r} is not valid: {exc}")
            test.assertNotIn(tag, seen, f"{label}: tag {tag} has more than one release record")
            test.assertEqual(
                open_tags, [], f"{label}: release record {tag} starts before {open_tags} ends"
            )
            open_tags.append(tag)
            seen.add(tag)
        else:
            test.assertEqual(
                open_tags,
                [tag],
                f"{label}: release-record end marker for {tag} does not match the open record",
            )
            open_tags.pop()
    test.assertEqual(open_tags, [], f"{label}: release-record start marker has no end marker")


class WorkflowTests(unittest.TestCase):
    def test_unit_test_workflow_runs_on_push_with_pinned_actions(self):
        path = ROOT / ".github" / "workflows" / "tests.yml"
        self.assertTrue(path.is_file())
        raw = path.read_bytes()
        self.assertNotIn(b"\r", raw)
        text = raw.decode("utf-8")
        for expected in (
            "name: Unit tests",
            "on:\n  push:\n  workflow_dispatch:\n",
            "permissions:\n  contents: read\n",
            "concurrency:\n  group: unit-tests-${{ github.ref }}\n  cancel-in-progress: true\n",
            "runs-on: windows-latest",
            "timeout-minutes: 20",
            "uses: actions/checkout@v7",
            "persist-credentials: false",
            "uses: actions/setup-python@v7",
            'python-version: "3.15"',
            "python -m pip install --disable-pip-version-check -r requirements.txt",
            "python -m unittest discover -s tests -v",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("pull_request", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("write", text)

        # The repository documents keep one release-current block and only
        # well-formed release-record blocks written by tools/release.py.
        readme_raw = (ROOT / "README.md").read_bytes()
        self.assertEqual(readme_raw.count(b"\r\n"), readme_raw.count(b"\n"), "README.md must keep CRLF line endings")
        readme_text = readme_raw.decode("utf-8").replace("\r\n", "\n")
        self.assertEqual(readme_text.count(release.CURRENT_START), 1)
        self.assertEqual(readme_text.count(release.CURRENT_END), 1)
        self.assertGreater(readme_text.find(release.CURRENT_START + "\n"), 0)
        self.assertGreater(readme_text.find(release.CURRENT_END + "\n"), readme_text.find(release.CURRENT_START + "\n"))
        assert_well_formed_record_markers(self, readme_text, "README.md")
        rendered = release.replace_marked_block(readme_text, release.CURRENT_START, release.CURRENT_END, "x", "README.md")
        self.assertIsNotNone(rendered)
        self.assertIn("<!-- release-current:start -->\nx\n<!-- release-current:end -->", rendered)
        checklist_raw = (ROOT / "docs" / "PRE_RELEASE_CHECKLIST.md").read_bytes()
        self.assertNotIn(b"\r", checklist_raw)
        checklist_text = checklist_raw.decode("utf-8")
        assert_well_formed_record_markers(self, checklist_text, "docs/PRE_RELEASE_CHECKLIST.md")

        # Records written by tools/release.py pass the same check, and broken
        # markers still fail it.
        facts = make_facts()
        readme_recorded = release.render_readme_record(readme_text, facts)
        self.assertIn(f"<!-- release-record:{TAG}:start -->\n", readme_recorded)
        assert_well_formed_record_markers(self, readme_recorded, "README.md with a rendered record")
        checklist_recorded = release.render_checklist_record(checklist_text, facts)
        self.assertIn(f"<!-- release-record:{TAG}:start -->\n", checklist_recorded)
        assert_well_formed_record_markers(self, checklist_recorded, "checklist with a rendered record")
        with self.assertRaises(AssertionError):
            assert_well_formed_record_markers(
                self, f"<!-- release-record:{TAG}:start -->\nRecord body.\n", "missing end marker"
            )
        with self.assertRaises(AssertionError):
            assert_well_formed_record_markers(
                self, f"Record body.\n<!-- release-record:{TAG}:end -->\n", "missing start marker"
            )
        with self.assertRaises(AssertionError):
            assert_well_formed_record_markers(
                self,
                readme_recorded + f"<!-- release-record:{TAG}:start -->\n<!-- release-record:{TAG}:end -->\n",
                "duplicate tag",
            )
        with self.assertRaises(AssertionError):
            assert_well_formed_record_markers(
                self, f"text <!-- release-record:{TAG}:start -->\n", "inline marker"
            )


if __name__ == "__main__":
    unittest.main()
