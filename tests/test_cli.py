"""Portable configuration precedence and isolation at the application boundary."""
from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from byazi import cli, config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    def test_shared_preferences_never_replace_bookmark_storage_controls(self):
        user = self.base / "normal"
        user.mkdir()
        preferences = '''[mgr]
ratio = [1, 4, 3]
linemode = "size"
show_hidden = false
sort_by = "mtime"
scrolloff = 7
[preview]
wrap = "no"
[plugin]
prepend_previewers = [{url = "*", run = "foreign-plugin"}]
[opener]
bookmark = [{run = "wrong-bookmark-opener"}]
custom = [{run = "my-file-opener %s1"}]
[open]
prepend_rules = [{mime = "text/*", use = "custom"}]
'''
        (user / "yazi.toml").write_text(preferences, encoding="utf-8")
        (user / "theme.toml").write_text('[mgr]\ncwd = {fg = "blue"}\n[flavor]\ndark = "sample"\n', encoding="utf-8")
        (user / "flavors/sample.yazi").mkdir(parents=True)
        (user / "flavors/sample.yazi/flavor.toml").write_text('[mgr]\ncwd = {fg = "red"}\n', encoding="utf-8")
        (user / "flavors/unused.yazi").mkdir()
        (user / "init.lua").write_text('error("do not run normal init")', encoding="utf-8")
        (user / "keymap.toml").write_text('[mgr]\nkeymap = []\n', encoding="utf-8")
        destination = self.base / "session-config"
        config.prepare_profile(destination, user)
        result = tomllib.loads((destination / "yazi.toml").read_text(encoding="utf-8"))
        self.assertEqual(result["mgr"]["ratio"], [0, 4, 6])
        self.assertEqual(result["mgr"]["linemode"], "bookmark_tags")
        self.assertTrue(result["mgr"]["show_hidden"])
        self.assertEqual(result["mgr"]["sort_by"], "mtime")
        self.assertEqual(result["mgr"]["scrolloff"], 7)
        self.assertEqual(result["preview"]["wrap"], "no")
        self.assertEqual(result["open"]["prepend_rules"][0]["use"], "bookmark")
        self.assertEqual(result["open"]["prepend_rules"][1]["use"], "custom")
        self.assertEqual(result["opener"]["custom"][0]["run"], "my-file-opener %s1")
        self.assertNotEqual(result["opener"]["bookmark"][0]["run"], "wrong-bookmark-opener")
        self.assertEqual(result["plugin"]["prepend_previewers"][0]["run"], "bookmark-preview")
        self.assertEqual(tomllib.loads((destination / "theme.toml").read_text())["mgr"]["cwd"]["fg"], "blue")
        self.assertEqual(tomllib.loads((destination / "flavors/sample.yazi/flavor.toml").read_text())["mgr"]["cwd"]["fg"], "red")
        self.assertEqual((user / "yazi.toml").read_text(), preferences)
        self.assertFalse(any(path.is_symlink() for path in destination.rglob("*")))
        self.assertFalse((destination / "flavors/unused.yazi").exists())

    def test_explicit_environment_and_config_paths_have_unambiguous_precedence(self):
        path = self.base / "settings/config.toml"
        path.parent.mkdir()
        path.write_text('[library]\npath = "../portable library"\n', encoding="utf-8")
        values, loaded = config.settings(path)
        with patch.dict(os.environ, {"BYAZI_DATA_DIR": str(self.base / "environment")}, clear=True):
            self.assertEqual(config.library_path(self.base / "explicit", values, loaded), self.base / "explicit")
            self.assertEqual(config.library_path(None, values, loaded), self.base / "environment")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.library_path(None, values, loaded), self.base / "portable library")

    def test_invalid_configuration_is_rejected_before_creating_a_library(self):
        path, data = self.base / "config.toml", self.base / "must-not-exist"
        for text in ('[yazi]\ninherit = "false"\n', '[library]\npath = 5\n', '[unknown]\na = 1\n',
                     '[search]\nfinder = "missing"\n', '[search]\nfinder = ["fzf"]\n',
                     '[tags]\npreview = "pill"\n', '[tags]\nlist = false\n',
                     '[tags]\nsearch = ["with_bg"]\n', '[tags]\npreveiw = "with_bg"\n'):
            path.write_text(text, encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["--config", str(path), "--data-dir", str(data)]), 1)
            self.assertFalse(data.exists())

    def test_no_inheritance_uses_a_self_contained_profile(self):
        destination = self.base / "profile"
        config.prepare_profile(destination, None)
        with (destination / "yazi.toml").open("rb") as stream:
            values = tomllib.load(stream)
        self.assertEqual(values["mgr"]["ratio"], [0, 4, 6])
        self.assertFalse((destination / "theme.toml").exists())
        self.assertTrue((destination / "plugins/ucp.yazi/windows.lua").is_file())

    def test_session_environment_does_not_reuse_parent_yazi_identity_or_modify_it(self):
        with patch.dict(os.environ, {"YAZI_ID": "parent-id", "YAZI_LEVEL": "1", "YAZI_CONFIG_HOME": "parent-config"}):
            session = self.base / "session"
            environment = cli.session_environment(session, self.base / "library")
            self.assertNotIn("YAZI_ID", environment)
            self.assertNotIn("YAZI_LEVEL", environment)
            self.assertEqual(environment["YAZI_CONFIG_HOME"], str(session / "config"))
            self.assertEqual(os.environ["YAZI_CONFIG_HOME"], "parent-config")

    def test_finder_auto_selects_an_installed_alternative_without_switching_explicit_choices(self):
        for installed, expected in (({"fzf", "tv"}, "fzf"), ({"tv"}, "television"), ({"fzf"}, "fzf")):
            with self.subTest(installed=installed), patch.object(
                cli.shutil, "which", side_effect=lambda name: f"/tools/{name}" if name in installed else None
            ):
                self.assertEqual(cli.resolve_finder("auto"), expected)
                for choice, executable in (("fzf", "fzf"), ("television", "tv")):
                    if executable in installed:
                        self.assertEqual(cli.resolve_finder(choice), choice)
                    else:
                        with self.assertRaises(ValueError):
                            cli.resolve_finder(choice)

    def test_finder_missing_both_reports_an_error(self):
        with patch.object(cli.shutil, "which", return_value=None):
            with self.assertRaises(ValueError):
                cli.resolve_finder("auto")

    def test_doctor_checks_configured_finder_and_cli_override_without_opening_library(self):
        path = self.base / "config.toml"
        path.write_text('[library]\npath = "unused"\n[search]\nfinder = "fzf"\n', encoding="utf-8")
        with patch.dict(os.environ, {"VISUAL": "editor", "WAYLAND_DISPLAY": "test-session"}, clear=True), \
                patch.object(cli.shutil, "which", side_effect=lambda name: None if name == "fzf" else __file__), \
                patch.object(cli, "executable_version", return_value=(26, 9, 1)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["doctor", "--config", str(path)]), 1)
            self.assertEqual(cli.main(["doctor", "--config", str(path), "--finder", "television"]), 0)
            self.assertEqual(cli.main(["doctor", "--config", str(path), "--finder", "auto"]), 0)
        self.assertFalse((self.base / "unused").exists())


if __name__ == "__main__":
    unittest.main()
