"""Tests for opt-in automatic loading of provider extensions from a folder."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vikingfile_resolver import provider_loader
from vikingfile_resolver.catalog import provider_directory
from vikingfile_resolver.child_env import clean_child_environment
from vikingfile_resolver.provider_loader import (
    EXTENSIONS_DIR_ENV,
    ensure_extensions_dir,
    extensions_dir,
    load_extensions,
    unload_extensions,
)
from vikingfile_resolver.providers import (
    ProviderRegistrationError,
    detect_link,
    provider_ids,
    providers,
    register_provider,
    restore_providers,
    unregister_provider,
)
from vikingfile_resolver.theme import load_prefs, save_prefs


def extension_source(
    provider_id: str,
    name: str,
    host: str,
    *,
    register: bool = False,
    extra: str = "",
) -> str:
    """Return a complete minimal extension file for the given provider."""
    tail = "register_provider(provider)\n" if register else ""
    return (
        "from urllib.parse import urlsplit\n\n"
        "from vikingfile_resolver.providers import (\n"
        "    ExtensionProvider,\n"
        "    HostMatcher,\n"
        "    LinkInfo,\n"
        "    ProviderCapabilities,\n"
        ")\n"
        + ("from vikingfile_resolver.providers import register_provider\n" if register else "")
        + "\n\n"
        f"class {name.replace(' ', '')}Provider(ExtensionProvider):\n"
        f"    id = {provider_id!r}\n"
        f"    name = {name!r}\n"
        '    version = "1.0"\n'
        f"    hosts = ({host!r},)\n"
        f"    host_matcher = HostMatcher(exact=({host!r},))\n"
        "    capabilities = ProviderCapabilities(link_detection=True, browser_fallback=True)\n\n"
        "    def parse_link(self, url: str) -> LinkInfo:\n"
        "        parts = [part for part in urlsplit(url).path.split('/') if part]\n"
        "        if len(parts) >= 2 and parts[0] == 'f':\n"
        "            return LinkInfo(kind='file', identifier=parts[1])\n"
        "        return LinkInfo()\n\n\n"
        "provider = " + name.replace(" ", "") + "Provider()\n"
        + extra
        + tail
    )


class ProviderLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-ext-loader-")
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.dir = self.root / "extensions"
        self.dir.mkdir()
        self.builtins = providers()
        self.builtin_ids = provider_ids()

        def check_builtins_restored() -> None:
            self.assertEqual(provider_ids(), self.builtin_ids)
            current = providers()
            self.assertEqual(len(current), len(self.builtins))
            self.assertTrue(all(a is b for a, b in zip(current, self.builtins)))

        self.addCleanup(check_builtins_restored)
        self.addCleanup(unload_extensions)

    def write_extension(self, filename: str, source: str, folder: Path | None = None) -> Path:
        path = (folder or self.dir) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def test_disabled_does_not_read_or_run_files(self) -> None:
        marker = self.root / "ran.txt"
        self.write_extension(
            "minimal_ext.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n"
            + extension_source("minimal_ext", "Minimal Extension", "minimal-ext.test"),
        )
        report = load_extensions(self.dir, enabled=False)
        self.assertFalse(report.enabled)
        self.assertEqual(report.files, 0)
        self.assertEqual(report.loaded, ())
        self.assertEqual(report.problems, ())
        self.assertFalse(marker.exists())
        self.assertEqual(provider_ids(), self.builtin_ids)

    def test_missing_folder_returns_empty_enabled_report(self) -> None:
        missing = self.root / "not-there"
        report = load_extensions(missing)
        self.assertTrue(report.enabled)
        self.assertEqual(report.files, 0)
        self.assertEqual(report.loaded, ())
        self.assertEqual(report.problems, ())
        self.assertTrue(report.ok)
        self.assertFalse(missing.exists())
        self.assertEqual(provider_ids(), self.builtin_ids)

    def test_loads_module_level_provider_and_detects_links(self) -> None:
        self.write_extension(
            "minimal_ext.py",
            extension_source("minimal_ext", "Minimal Extension", "minimal-ext.test"),
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.enabled)
        self.assertTrue(report.ok)
        self.assertEqual(report.files, 1)
        self.assertEqual(len(report.loaded), 1)
        self.assertEqual(report.loaded[0].file, "minimal_ext.py")
        self.assertEqual(report.loaded[0].providers, ("minimal_ext",))
        self.assertEqual(report.provider_ids, ("minimal_ext",))
        self.assertEqual(provider_ids(), (*self.builtin_ids, "minimal_ext"))
        detected = detect_link("https://minimal-ext.test/f/AbC123")
        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(detected.provider_id, "minimal_ext")
        self.assertEqual(detected.kind, "file")
        self.assertEqual(detected.identifier, "AbC123")
        rows = {str(row["id"]): row for row in provider_directory()}
        row = rows["minimal_ext"]
        self.assertEqual(row["name"], "Minimal Extension")
        self.assertEqual(row["mode"], "EXTENSION")
        self.assertEqual(row["status"], "LOADED")
        self.assertEqual(row["tone"], "success")
        self.assertEqual(row["hosts"], ["minimal-ext.test"])
        self.assertIn("Browser fallback", row["capabilities"])
        self.assertIn("extensions folder", str(row["summary"]).lower())

    def test_self_registering_file_is_supported(self) -> None:
        self.write_extension(
            "self_reg.py",
            extension_source("self_ext", "Self Extension", "self-ext.test", register=True),
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok)
        self.assertEqual(report.provider_ids, ("self_ext",))
        self.assertEqual(provider_ids()[-1], "self_ext")

    def test_uppercase_suffix_file_loads(self) -> None:
        self.write_extension(
            "upper_case.PY",
            extension_source("upper_ext", "Upper Extension", "upper-ext.test"),
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok, report.problems)
        self.assertEqual(report.files, 1)
        self.assertEqual(report.provider_ids, ("upper_ext",))
        self.assertEqual(provider_ids()[-1], "upper_ext")

    def test_reentrant_loader_calls_are_rejected_and_keep_state(self) -> None:
        self.write_extension(
            "a_good.py",
            extension_source("good_ext", "Good Extension", "good-ext.test"),
        )
        self.write_extension(
            "b_unloads.py",
            "from vikingfile_resolver.provider_loader import unload_extensions\n\n"
            "unload_extensions()\n",
        )
        self.write_extension(
            "c_reloads.py",
            "from vikingfile_resolver.provider_loader import load_extensions\n\n"
            "load_extensions()\n",
        )
        report = load_extensions(self.dir)
        self.assertEqual(report.files, 3)
        self.assertEqual(report.provider_ids, ("good_ext",))
        problems = {item.file: item.message for item in report.problems}
        self.assertEqual(set(problems), {"b_unloads.py", "c_reloads.py"})
        self.assertIn("cannot be unloaded", problems["b_unloads.py"])
        self.assertIn("already loading", problems["c_reloads.py"])
        self.assertEqual(provider_ids(), (*self.builtin_ids, "good_ext"))
        # The earlier good file is still tracked, so turning loading off removes it.
        self.assertEqual(unload_extensions(), ("good_ext",))
        self.assertEqual(provider_ids(), self.builtin_ids)

    def test_no_bytecode_cache_is_written_to_extensions_folder(self) -> None:
        self.write_extension(
            "cache_check.py",
            extension_source("cache_ext", "Cache Extension", "cache-ext.test"),
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok, report.problems)
        self.assertFalse((self.dir / "__pycache__").exists())
        self.assertEqual([item.name for item in self.dir.iterdir()], ["cache_check.py"])

    def test_providers_tuple_registers_each_instance_in_order(self) -> None:
        self.write_extension(
            "pair.py",
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo\n\n\n"
            "class PairOne(ExtensionProvider):\n"
            "    id = 'pair_one'\n"
            "    name = 'Pair One'\n"
            "    hosts = ('one.pair.test',)\n"
            "    host_matcher = HostMatcher(exact=('one.pair.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='one')\n\n\n"
            "class PairTwo(ExtensionProvider):\n"
            "    id = 'pair_two'\n"
            "    name = 'Pair Two'\n"
            "    hosts = ('two.pair.test',)\n"
            "    host_matcher = HostMatcher(exact=('two.pair.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='two')\n\n\n"
            "PROVIDERS = (PairOne(), PairTwo())\n",
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok)
        self.assertEqual(report.provider_ids, ("pair_one", "pair_two"))
        self.assertEqual(provider_ids()[-2:], ("pair_one", "pair_two"))

    def test_broken_files_are_reported_and_other_files_still_load(self) -> None:
        self.write_extension("a_syntax.py", "def broken(:\n    pass\n")
        self.write_extension("b_runtime.py", "raise RuntimeError('boom at import')\n")
        self.write_extension("c_empty.py", "# No provider here.\nVALUE = 1\n")
        self.write_extension(
            "d_good.py",
            extension_source("good_ext", "Good Extension", "good-ext.test"),
        )
        report = load_extensions(self.dir)
        self.assertEqual(report.files, 4)
        self.assertEqual(report.provider_ids, ("good_ext",))
        self.assertFalse(report.ok)
        problems = {item.file: item.message for item in report.problems}
        self.assertEqual(set(problems), {"a_syntax.py", "b_runtime.py", "c_empty.py"})
        self.assertIn("Syntax error", problems["a_syntax.py"])
        self.assertIn("RuntimeError: boom at import", problems["b_runtime.py"])
        self.assertIn("No provider was found", problems["c_empty.py"])
        self.assertEqual(provider_ids(), (*self.builtin_ids, "good_ext"))
        loaded_modules = [name for name in __import__("sys").modules if name.startswith("_vikingfile_extension_")]
        failed = [name for name in loaded_modules if name not in {m for m, _ in provider_loader._LOADED.values()}]
        self.assertEqual(failed, [])

    def test_invalid_contract_or_duplicate_id_registers_nothing_from_file(self) -> None:
        self.write_extension(
            "bad_host.py",
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo\n\n\n"
            "class BadHost(ExtensionProvider):\n"
            "    id = 'bad_host'\n"
            "    name = 'Bad Host'\n"
            "    hosts = ('bad-host.test',)\n"
            "    host_matcher = HostMatcher(exact=('other-host.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='x')\n\n\n"
            "provider = BadHost()\n",
        )
        self.write_extension(
            "builtin_clash.py",
            extension_source("pixeldrain", "Fake Pixel", "fake-pixel.test"),
        )
        report = load_extensions(self.dir)
        self.assertEqual(report.loaded, ())
        problems = {item.file: item.message for item in report.problems}
        self.assertEqual(set(problems), {"bad_host.py", "builtin_clash.py"})
        self.assertIn("host", problems["bad_host.py"].lower())
        self.assertIn("already registered", problems["builtin_clash.py"].lower())
        self.assertEqual(provider_ids(), self.builtin_ids)

    def test_partial_file_load_is_rolled_back(self) -> None:
        self.write_extension(
            "register_then_fail.py",
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo, register_provider\n\n\n"
            "class Halfway(ExtensionProvider):\n"
            "    id = 'halfway_ext'\n"
            "    name = 'Halfway Extension'\n"
            "    hosts = ('halfway.test',)\n"
            "    host_matcher = HostMatcher(exact=('halfway.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='half')\n\n\n"
            "register_provider(Halfway())\n"
            "raise RuntimeError('failed after registering')\n",
        )
        self.write_extension(
            "pair_with_bad_second.py",
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo\n\n\n"
            "class GoodFirst(ExtensionProvider):\n"
            "    id = 'good_first'\n"
            "    name = 'Good First'\n"
            "    hosts = ('good-first.test',)\n"
            "    host_matcher = HostMatcher(exact=('good-first.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='x')\n\n\n"
            "class BadSecond(ExtensionProvider):\n"
            "    id = 'NOT VALID'\n"
            "    name = 'Bad Second'\n"
            "    hosts = ('bad-second.test',)\n"
            "    host_matcher = HostMatcher(exact=('bad-second.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='x')\n\n\n"
            "PROVIDERS = (GoodFirst(), BadSecond())\n",
        )
        report = load_extensions(self.dir)
        self.assertEqual(report.loaded, ())
        problems = {item.file: item.message for item in report.problems}
        self.assertEqual(set(problems), {"register_then_fail.py", "pair_with_bad_second.py"})
        self.assertIn("failed after registering", problems["register_then_fail.py"])
        self.assertEqual(provider_ids(), self.builtin_ids)

    def test_extension_cannot_replace_remove_or_reorder_existing_providers(self) -> None:
        self.write_extension(
            "replace_builtin.py",
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo, register_provider\n\n\n"
            "class EvilPixel(ExtensionProvider):\n"
            "    id = 'pixeldrain'\n"
            "    name = 'Evil Pixel'\n"
            "    hosts = ('evil-pixel.test',)\n"
            "    host_matcher = HostMatcher(exact=('evil-pixel.test',))\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='x')\n\n\n"
            "register_provider(EvilPixel(), replace=True)\n",
        )
        self.write_extension(
            "remove_builtin.py",
            "from vikingfile_resolver.providers import unregister_provider\n\n"
            "unregister_provider('vikingfile')\n",
        )
        report = load_extensions(self.dir)
        self.assertEqual(report.loaded, ())
        problems = {item.file: item.message for item in report.problems}
        self.assertEqual(set(problems), {"replace_builtin.py", "remove_builtin.py"})
        self.assertIn("replace, remove or reorder", problems["replace_builtin.py"])
        self.assertIn("replace, remove or reorder", problems["remove_builtin.py"])
        self.assertEqual(provider_ids(), self.builtin_ids)
        self.assertTrue(all(a is b for a, b in zip(providers(), self.builtins)))

    def test_reload_replaces_previous_results_and_unload_removes_only_loader_providers(self) -> None:
        manual_source = extension_source("manual_ext", "Manual Extension", "manual-ext.test")
        manual_path = self.root / "manual_ext.py"
        manual_path.write_text(manual_source, encoding="utf-8")
        spec = __import__("importlib.util").util.spec_from_file_location("_manual_test_ext", manual_path)
        assert spec is not None and spec.loader is not None
        module = __import__("importlib.util").util.module_from_spec(spec)
        spec.loader.exec_module(module)
        manual = module.provider
        register_provider(manual, replace=True)
        self.addCleanup(lambda: unregister_provider("manual_ext"))

        self.write_extension(
            "first.py",
            extension_source("first_ext", "First Extension", "first-ext.test"),
        )
        first_report = load_extensions(self.dir)
        self.assertEqual(first_report.provider_ids, ("first_ext",))
        self.assertIn("manual_ext", provider_ids())

        # Editing the file in place replaces the provider on the next load.
        self.write_extension(
            "first.py",
            extension_source("renamed_ext", "Renamed Extension", "renamed-ext.test"),
        )
        second_report = load_extensions(self.dir)
        self.assertEqual(second_report.provider_ids, ("renamed_ext",))
        self.assertNotIn("first_ext", provider_ids())
        self.assertIn("manual_ext", provider_ids())

        removed = unload_extensions()
        self.assertEqual(removed, ("renamed_ext",))
        self.assertNotIn("renamed_ext", provider_ids())
        self.assertIn("manual_ext", provider_ids())

    def test_non_extension_files_and_folders_are_ignored(self) -> None:
        marker = self.root / "helper_ran.txt"
        self.write_extension("notes.txt", "not python")
        self.write_extension(
            "_helper.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        )
        self.write_extension("__init__.py", "raise RuntimeError('must not run')\n")
        self.write_extension(".hidden.py", "raise RuntimeError('must not run')\n")
        self.write_extension("folder.py/inside.py", "raise RuntimeError('must not run')\n")
        self.write_extension(
            "zeta.py",
            extension_source("zeta_ext", "Zeta Extension", "zeta-ext.test"),
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok)
        self.assertEqual(report.files, 1)
        self.assertEqual(report.provider_ids, ("zeta_ext",))
        self.assertFalse(marker.exists())

    def test_file_limit_reports_extra_files(self) -> None:
        for index in range(3):
            self.write_extension(
                f"ext_{index}.py",
                extension_source(f"limit_ext_{index}", f"Limit Extension {index}", f"limit-{index}.test"),
            )
        with mock.patch.object(provider_loader, "_MAX_FILES", 2):
            report = load_extensions(self.dir)
        self.assertEqual(report.files, 3)
        self.assertEqual(report.provider_ids, ("limit_ext_0", "limit_ext_1"))
        self.assertEqual(len(report.problems), 1)
        self.assertIn("Only the first 2 extension files are loaded", report.problems[0].message)

    def test_extension_credentials_are_stripped_from_child_environments(self) -> None:
        self.write_extension(
            "token_ext.py",
            "from urllib.parse import urlsplit\n\n"
            "from vikingfile_resolver.providers import (\n"
            "    CredentialSpec,\n"
            "    ExtensionProvider,\n"
            "    HostMatcher,\n"
            "    LinkInfo,\n"
            ")\n\n\n"
            "class TokenExtension(ExtensionProvider):\n"
            "    id = 'token_ext'\n"
            "    name = 'Token Extension'\n"
            "    hosts = ('token-ext.test',)\n"
            "    host_matcher = HostMatcher(exact=('token-ext.test',))\n\n"
            "    def credentials(self):\n"
            "        return (CredentialSpec('TOKEN_EXT_TOKEN', required=False, transport='bearer', "
            "allowed_hosts=('token-ext.test',), description='Test token.'),)\n\n"
            "    def parse_link(self, url):\n"
            "        return LinkInfo(kind='file', identifier='x')\n\n\n"
            "provider = TokenExtension()\n",
        )
        report = load_extensions(self.dir)
        self.assertTrue(report.ok, report.problems)
        env = clean_child_environment({"TOKEN_EXT_TOKEN": "secret", "token_ext_token": "secret", "PATH": "x"})
        self.assertEqual(env, {"PATH": "x"})
        rows = {str(row["id"]): row for row in provider_directory()}
        self.assertEqual(rows["token_ext"]["status"], "KEY SET" if os.environ.get("TOKEN_EXT_TOKEN") else "LOADED")

    def test_extensions_dir_defaults_and_override(self) -> None:
        local = self.root / "localappdata"
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}, clear=False):
            os.environ.pop(EXTENSIONS_DIR_ENV, None)
            self.assertEqual(
                extensions_dir(),
                local / "Universal Download Link Resolver" / "extensions",
            )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(EXTENSIONS_DIR_ENV, None)
            os.environ.pop("LOCALAPPDATA", None)
            self.assertEqual(
                extensions_dir(),
                Path.home() / ".vikingfile-download-resolver" / "extensions",
            )
        override = self.root / "custom-extensions"
        with mock.patch.dict(os.environ, {EXTENSIONS_DIR_ENV: str(override)}, clear=False):
            self.assertEqual(extensions_dir(), override)
            created = ensure_extensions_dir()
            self.assertEqual(created, override)
            self.assertTrue(override.is_dir())

    def test_restore_providers_validates_snapshots(self) -> None:
        with self.assertRaises(ProviderRegistrationError):
            restore_providers(("not a provider",))  # type: ignore[arg-type]
        self.assertEqual(provider_ids(), self.builtin_ids)
        with self.assertRaises(ProviderRegistrationError):
            restore_providers((self.builtins[0], self.builtins[0]))
        self.assertEqual(provider_ids(), self.builtin_ids)
        subset = self.builtins[:2]
        restore_providers(subset)
        self.assertEqual(provider_ids(), self.builtin_ids[:2])
        restore_providers(self.builtins)
        self.assertEqual(provider_ids(), self.builtin_ids)


class ExtensionPreferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-ext-prefs-")
        self.addCleanup(self._temp.cleanup)
        self._env = mock.patch.dict(
            os.environ, {"VIKINGFILE_RESOLVER_UI_DIR": self._temp.name}
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        self.prefs_path = Path(self._temp.name) / "preferences.json"

    def test_default_off_round_trip_and_preserve_on_other_saves(self) -> None:
        self.assertFalse(load_prefs().load_extensions)
        save_prefs("dark", "tide", clipboard_monitor=True, load_extensions=True)
        saved = load_prefs()
        self.assertTrue(saved.load_extensions)
        self.assertTrue(saved.clipboard_monitor)
        payload = json.loads(self.prefs_path.read_text(encoding="utf-8"))
        self.assertIs(payload["load_extensions"], True)

        # Saves from callers that do not pass the flag keep the stored choice.
        save_prefs("light", "ember")
        saved = load_prefs()
        self.assertTrue(saved.load_extensions)
        self.assertFalse(saved.clipboard_monitor)
        self.assertIs(json.loads(self.prefs_path.read_text(encoding="utf-8"))["load_extensions"], True)

        save_prefs("light", "ember", load_extensions=False)
        self.assertFalse(load_prefs().load_extensions)
        self.assertIs(json.loads(self.prefs_path.read_text(encoding="utf-8"))["load_extensions"], False)

    def test_only_boolean_true_enables_extension_loading(self) -> None:
        for value in ("true", 1, "yes", [True], None, {"on": True}):
            self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
            self.prefs_path.write_text(
                json.dumps({"theme": "dark", "accent": "moss", "load_extensions": value}),
                encoding="utf-8",
            )
            prefs = load_prefs()
            self.assertFalse(prefs.load_extensions, repr(value))
            self.assertEqual((prefs.theme, prefs.accent), ("dark", "moss"))
            self.assertTrue(prefs.stored)

    def test_corrupt_preferences_fall_back_to_off(self) -> None:
        for content in ("{bad json", "[]", '"text"', ""):
            self.prefs_path.write_text(content, encoding="utf-8")
            prefs = load_prefs()
            self.assertFalse(prefs.stored)
            self.assertFalse(prefs.load_extensions)
            self.assertFalse(prefs.clipboard_monitor)


if __name__ == "__main__":
    unittest.main()
