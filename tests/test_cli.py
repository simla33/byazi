"""Portable configuration precedence and isolation at the application boundary."""
from __future__ import annotations

import contextlib
import io
import json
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
        self.base = Path(temporary.name).resolve()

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

    def test_local_theme_merges_fields_and_resolves_flavors_without_mutating_sources(self):
        normal, local = self.base / "normal", self.base / "byazi"
        for directory in (normal, local):
            directory.mkdir()
        (normal / "theme.toml").write_text(
            '[mgr]\ncwd = {fg = "blue", bg = "black", bold = true}\n'
            '[filetype]\nrules = [{url = "*.txt", fg = "red"}, {url = "*", fg = "white"}]\n'
            '[flavor]\ndark = "shared"\nlight = "inherited"\n', encoding="utf-8")
        (local / "theme.toml").write_text(
            '[mgr]\ncwd = {fg = "green"}\n[filetype]\nrules = [{url = "*", fg = "yellow"}]\n',
            encoding="utf-8")
        for directory, name, color in ((normal, "shared", "red"), (local, "shared", "green"),
                                       (normal, "inherited", "blue"), (local, "unused", "yellow")):
            flavor = directory / "flavors" / f"{name}.yazi"
            flavor.mkdir(parents=True)
            (flavor / "flavor.toml").write_text(f'[mgr]\ncwd = {{fg = "{color}"}}\n', encoding="utf-8")
        before = {path: path.read_bytes() for directory in (normal, local)
                  for path in directory.rglob("*") if path.is_file()}
        destination = self.base / "profile"
        config.prepare_profile(destination, normal, overrides=local)
        theme = config.read_toml(destination / "theme.toml")
        self.assertEqual(theme["mgr"]["cwd"], {"fg": "green", "bg": "black", "bold": True})
        self.assertEqual(theme["filetype"]["rules"], [{"url": "*", "fg": "yellow"}])
        self.assertEqual(config.read_toml(destination / "flavors/shared.yazi/flavor.toml")["mgr"]["cwd"]["fg"], "green")
        self.assertEqual(config.read_toml(destination / "flavors/inherited.yazi/flavor.toml")["mgr"]["cwd"]["fg"], "blue")
        self.assertFalse((destination / "flavors/unused.yazi").exists())
        self.assertEqual(before, {path: path.read_bytes() for directory in (normal, local)
                                  for path in directory.rglob("*") if path.is_file()})

    def test_native_local_keymap_precedence_and_explicit_scope_replacement(self):
        local = self.base / "byazi"
        local.mkdir()
        (local / "keymap.toml").write_text('''
[mgr]
prepend_keymap = [
    {on = "a", run = "plugin bookmarks search"},
    {on = ["a"], run = "quit"},
    {on = ["b", "n"], run = ["plugin bookmarks new"]},
]
append_keymap = [
    {on = "a", run = "quit"},
    {on = ["b", "n"], run = "quit"},
    {on = "B", run = "plugin bookmarks new"},
]
[input]
prepend_keymap = [{on = "<Esc>", run = "close"}]
append_keymap = [{on = "<Esc>", run = "quit"}, {on = "<F2>", run = "close"}]
[help]
keymap = [{on = "x", run = "close"}]
''', encoding="utf-8")
        destination = self.base / "profile"
        config.prepare_profile(destination, None, overrides=local)
        rules = json.loads((destination / "bookmark-keymap.json").read_text())
        chord = lambda rule: tuple(rule["on"]) if isinstance(rule["on"], list) else (rule["on"],)
        by_chord = {chord(rule): rule["run"] for rule in rules}
        self.assertEqual(len(rules), len(by_chord))
        self.assertEqual(by_chord[("a",)], "plugin bookmarks search")
        self.assertEqual(by_chord[("b", "n")], ["plugin bookmarks new"])
        self.assertEqual(by_chord[("B",)], "plugin bookmarks new")
        self.assertIn("bookmark-menu", by_chord[("g",)])
        self.assertNotIn("quit", by_chord.values())
        scopes = config.read_toml(destination / "keymap.toml")
        self.assertNotIn("mgr", scopes)
        self.assertNotIn("keymap", scopes["input"])  # Native input editing still fills the middle.
        self.assertEqual(scopes["input"]["prepend_keymap"][0], {"on": "<Esc>", "run": "close"})
        self.assertTrue(any(rule["on"] == "<Tab>" for rule in scopes["input"]["prepend_keymap"]))
        self.assertEqual(scopes["input"]["append_keymap"], [{"on": "<F2>", "run": "close"}])
        self.assertEqual(scopes["help"]["keymap"], [{"on": "x", "run": "close"}])

        (local / "keymap.toml").write_text('''
[mgr]
prepend_keymap = [{on = "a", run = "plugin bookmarks new"}]
keymap = [{on = ["a"], run = "quit"}, {on = "q", run = "quit"}]
append_keymap = [{on = "q", run = "close"}, {on = "b", run = "plugin bookmarks new"}]
[input]
keymap = []
''', encoding="utf-8")
        replacement = self.base / "replacement"
        config.prepare_profile(replacement, None, overrides=local)
        self.assertEqual(json.loads((replacement / "bookmark-keymap.json").read_text()), [
            {"on": "a", "run": "plugin bookmarks new"}, {"on": "q", "run": "quit"},
            {"on": "b", "run": "plugin bookmarks new"},
        ])
        self.assertEqual(config.read_toml(replacement / "keymap.toml")["input"],
                         {"keymap": [], "prepend_keymap": []})

    def test_local_sidecars_work_without_normal_inheritance_and_validate_flavors(self):
        local = self.base / "byazi"
        local.mkdir()
        (local / "theme.toml").write_text('[flavor]\ndark = "local"\n', encoding="utf-8")
        flavor = local / "flavors/local.yazi"
        flavor.mkdir(parents=True)
        (flavor / "flavor.toml").write_text('[mgr]\ncwd = {fg = "green"}\n', encoding="utf-8")
        (local / "keymap.toml").write_text(
            '[mgr]\nkeymap = [{on = "b", run = "plugin bookmarks new"}]\n', encoding="utf-8")
        destination = self.base / "profile"
        config.prepare_profile(destination, None, overrides=local)
        self.assertEqual(config.read_toml(destination / "theme.toml")["flavor"]["dark"], "local")
        self.assertEqual((destination / "flavors/local.yazi/flavor.toml").read_bytes(),
                         (flavor / "flavor.toml").read_bytes())
        self.assertEqual(json.loads((destination / "bookmark-keymap.json").read_text()),
                         [{"on": "b", "run": "plugin bookmarks new"}])
        for index, name in enumerate(("../outside", "absent")):
            (local / "theme.toml").write_text(f'[flavor]\ndark = "{name}"\n', encoding="utf-8")
            with self.subTest(flavor=name), self.assertRaisesRegex(ValueError, "flavor"):
                config.prepare_profile(self.base / f"invalid-{index}", None, overrides=local)

    def test_launcher_discovers_sibling_overrides_independently_of_normal_config(self):
        local = self.base / "settings"
        local.mkdir()
        path = local / "custom.toml"
        path.write_text('[yazi]\nconfig_dir = "../normal"\n', encoding="utf-8")
        for options, source in (([], self.base / "normal"), (["--no-inherit"], None),
                                (["--yazi-config", str(self.base / "explicit")], self.base / "explicit")):
            with self.subTest(options=options), patch.object(cli, "run_yazi", return_value=0) as run:
                self.assertEqual(cli.main(["--config", str(path), "--data-dir", str(self.base / "data"), *options]), 0)
                self.assertEqual(run.call_args.args[1], source)
                self.assertEqual(run.call_args.kwargs["bookmark_config"], local)
        path.write_text('[yazi]\ninherit = false\n', encoding="utf-8")
        with patch.object(cli, "run_yazi", return_value=0) as run:
            self.assertEqual(cli.main(["--config", str(path)]), 0)
            self.assertIsNone(run.call_args.args[1])
            self.assertEqual(run.call_args.kwargs["bookmark_config"], local)
        with patch.object(config, "user_config_path", return_value=local), \
                patch.object(cli, "run_yazi", return_value=0) as run:
            self.assertEqual(cli.main(["--no-inherit"]), 0)
            self.assertEqual(run.call_args.kwargs["bookmark_config"], local)

    def test_invalid_sidecars_fail_before_data_creation(self):
        from byazi import backend
        local = self.base / "settings"
        local.mkdir()
        path, data = local / "custom.toml", self.base / "must-not-exist"
        path.write_text("", encoding="utf-8")
        for name in ("theme.toml", "keymap.toml"):
            sidecar = local / name
            sidecar.write_text("[invalid", encoding="utf-8")
            with self.subTest(sidecar=name), patch.object(cli, "dependencies", return_value=[]), \
                    patch.object(cli.sys.stdin, "isatty", return_value=True), \
                    patch.object(cli.sys.stdout, "isatty", return_value=True), \
                    patch.object(backend, "dispatch") as dispatch, contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(cli.main(["--config", str(path), "--data-dir", str(data), "--no-inherit"]), 1)
                self.assertIn(str(sidecar), errors.getvalue())
                dispatch.assert_not_called()
                self.assertFalse(data.exists())
            sidecar.unlink()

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

    def test_inherited_tag_placement_rejects_invalid_values_before_launch(self):
        path, data = self.base / "config.toml", self.base / "must-not-exist"
        invalid = ('"none"', '"with_bg"', '"no_bg"', '"PATH"', '""', "true", "false", "0", "1.5",
                   '["path"]', '{ placement = "path" }')
        for value in invalid:
            path.write_text(f"[tags]\ninherited = {value}\n", encoding="utf-8")
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, r"tags\.inherited must be path, list, or both"):
                    config.settings(path)
                with patch.object(cli, "run_yazi") as run, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(cli.main(["--config", str(path), "--data-dir", str(data)]), 1)
                    run.assert_not_called()
                self.assertFalse(data.exists())
        path.write_text('[tags]\ninherited = "both"\ninheritted = "path"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"Invalid \[tags\] configuration"):
            config.settings(path)

    def test_inherited_tag_placement_reaches_runtime_without_changing_styles_or_native_profile(self):
        from byazi import backend
        path, data = self.base / "config.toml", self.base / "library"
        source = self.base / "normal"
        source.mkdir()
        native_settings = {"mgr": {"ratio": [1, 4, 3], "sort_by": "mtime"}, "preview": {"wrap": "yes"}}
        native_text = '[mgr]\nratio = [1, 4, 3]\nsort_by = "mtime"\n[preview]\nwrap = "yes"\n'
        (source / "yazi.toml").write_text(native_text, encoding="utf-8")
        defaults = {"preview": "with_bg", "list": "with_bg", "search": "no_bg"}
        cases = [
            ("", "both", defaults),
            ("[tags]\n", "both", defaults),
            ('[tags]\npreview = "no_bg"\n', "both", defaults | {"preview": "no_bg"}),
        ]
        for placement in ("path", "list", "both"):
            cases.append((f'[tags]\ninherited = "{placement}"\n', placement, defaults))
            cases.append((f'[tags]\ninherited = "{placement}"\npreview = "no_bg"\n'
                          'list = "no_bg"\nsearch = "with_bg"\n',
                          placement, {"preview": "no_bg", "list": "no_bg", "search": "with_bg"}))
        for index, (text, placement, styles) in enumerate(cases):
            path.write_text(text, encoding="utf-8")
            with self.subTest(config=text), \
                    patch.dict(os.environ, {"BOOKMARKS_INHERITED_TAGS": "ambient",
                                            "YAZI_CONFIG_HOME": "parent-config",
                                            "YAZI_STATE_HOME": "parent-state",
                                            "YAZI_CACHE_HOME": "parent-cache"}, clear=True), \
                    patch.object(cli, "dependencies", return_value=[]), \
                    patch.object(cli.sys.stdin, "isatty", return_value=True), \
                    patch.object(cli.sys.stdout, "isatty", return_value=True), \
                    patch.object(backend, "dispatch", return_value={}), \
                    patch.object(cli.signal, "signal"), \
                    patch.object(cli.subprocess, "Popen") as launch:
                launch.return_value.wait.return_value = 0
                launch.return_value.poll.return_value = 0
                self.assertEqual(cli.main(["--config", str(path), "--data-dir", str(data),
                                           "--yazi-config", str(source)]), 0)
                launch.assert_called_once()
                environment = launch.call_args.kwargs["env"]
                self.assertEqual(environment["BOOKMARKS_INHERITED_TAGS"], placement)
                self.assertEqual({key: value for key, value in environment.items()
                                  if key.startswith("BOOKMARKS_TAG_STYLE_")},
                                 {f"BOOKMARKS_TAG_STYLE_{surface.upper()}": style
                                  for surface, style in styles.items()})
                self.assertNotIn("BOOKMARKS_TAG_STYLE_INHERITED", environment)
                native = json.loads(environment["BOOKMARKS_NATIVE_YAZI"])
                self.assertEqual(native, {"YAZI_CONFIG_HOME": str(source),
                                          "YAZI_STATE_HOME": "parent-state",
                                          "YAZI_CACHE_HOME": "parent-cache"})
                attachment = self.base / f"attachment-{index}"
                config.prepare_attachment_profile(attachment, Path(native["YAZI_CONFIG_HOME"]))
                actual = tomllib.loads((attachment / "yazi.toml").read_text(encoding="utf-8"))
                expected = native_settings | {"mgr": native_settings["mgr"] | {"ratio": [0, 4, 3]}}
                self.assertEqual(actual, expected)
                self.assertEqual((source / "yazi.toml").read_text(encoding="utf-8"), native_text)
                self.assertEqual(os.environ["BOOKMARKS_INHERITED_TAGS"], "ambient")

    def test_capture_settings_keep_description_and_thumbnail_independent(self):
        path = self.base / "config.toml"
        for description, thumbnail in ((False, True), (True, False), (False, False)):
            path.write_text(f"[capture]\ndescription = {str(description).lower()}\n"
                            f"thumbnail = {str(thumbnail).lower()}\n", encoding="utf-8")
            values, _ = config.settings(path)
            environment = cli.session_environment(self.base / "session", self.base / "library",
                                                  capture_options=values["capture"])
            self.assertEqual(environment["BOOKMARKS_CAPTURE_DESCRIPTION"], str(description).lower())
            self.assertEqual(environment["BOOKMARKS_CAPTURE_THUMBNAIL"], str(thumbnail).lower())
        for value in ('description = "false"', "thumbnail = 0", "descripton = true"):
            path.write_text("[capture]\n" + value + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                config.settings(path)

    def test_no_inheritance_uses_a_self_contained_profile(self):
        destination = self.base / "profile"
        config.prepare_profile(destination, None)
        with (destination / "yazi.toml").open("rb") as stream:
            values = tomllib.load(stream)
        self.assertEqual(values["mgr"]["ratio"], [0, 4, 6])
        self.assertFalse((destination / "theme.toml").exists())
        self.assertTrue((destination / "plugins/ucp.yazi/windows.lua").is_file())

    def test_session_environment_keeps_native_configuration_without_reusing_parent_identity(self):
        with patch.dict(os.environ, {"YAZI_ID": "parent-id", "YAZI_LEVEL": "1",
                                     "YAZI_CONFIG_HOME": "parent-config", "YAZI_STATE_HOME": "parent-state"}):
            session, source = self.base / "session", self.base / "normal"
            environment = cli.session_environment(session, self.base / "library", source_config=source)
            self.assertNotIn("YAZI_ID", environment)
            self.assertNotIn("YAZI_LEVEL", environment)
            self.assertEqual(environment["YAZI_CONFIG_HOME"], str(session / "config"))
            native = json.loads(environment["BOOKMARKS_NATIVE_YAZI"])
            self.assertEqual(native["YAZI_CONFIG_HOME"], str(source))
            self.assertEqual(native["YAZI_STATE_HOME"], "parent-state")
            stock = cli.session_environment(session, self.base / "library")
            self.assertEqual(json.loads(stock["BOOKMARKS_NATIVE_YAZI"])["YAZI_CONFIG_HOME"],
                             str(session / "native-config"))
            self.assertEqual(os.environ["YAZI_CONFIG_HOME"], "parent-config")

    def test_doctor_needs_no_external_finder_and_does_not_open_library(self):
        path = self.base / "config.toml"
        path.write_text('[library]\npath = "unused"\n', encoding="utf-8")
        with patch.dict(os.environ, {"VISUAL": "editor", "WAYLAND_DISPLAY": "test-session"}, clear=True), \
                patch.object(cli.shutil, "which", side_effect=lambda name: None if name in ("fzf", "tv") else __file__), \
                patch.object(cli, "executable_version", return_value=(26, 9, 1)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["doctor", "--config", str(path)]), 0)
        self.assertFalse((self.base / "unused").exists())


if __name__ == "__main__":
    unittest.main()
