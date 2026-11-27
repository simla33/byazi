"""Portable helper boundaries; desktop and editor processes are never launched."""
from __future__ import annotations

import builtins
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image
from byazi import finder, render


class FinderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bookmark = self.root / "quoted ' café.bookmark"
        self.link = "https://example.com/a?x=1&y=%25"
        self.bookmark.write_text(json.dumps({"link": self.link}), encoding="utf-8")


    def test_native_browser_openers_receive_one_url_argument(self):
        for platform, opener in (("linux", "xdg-open"), ("darwin", "open")):
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform), \
                    mock.patch.object(finder.subprocess, "run") as run:
                finder.open_bookmark(str(self.bookmark))
                run.assert_called_once_with([opener, self.link], check=True)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(os, "startfile", create=True) as start:
            finder.open_bookmark(str(self.bookmark))
            start.assert_called_once_with(self.link)

    def test_browser_rejects_non_web_and_control_character_links(self):
        for link in ("file:///etc/passwd", "javascript:alert(1)", "https:///missing", "https://example.com/\ncommand"):
            self.bookmark.write_text(json.dumps({"link": link}), encoding="utf-8")
            with self.subTest(link=link), mock.patch.object(finder.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    finder.open_bookmark(str(self.bookmark))
                run.assert_not_called()

    def test_editor_arguments_never_go_through_shell(self):
        cases = [
            ("linux", "'/space dir/editor' --wait", ["/space dir/editor", "--wait"]),
            ("win32", r'"C:\Program Files\Editor\editor.exe" --wait "two words"',
             [r"C:\Program Files\Editor\editor.exe", "--wait", "two words"]),
        ]
        for platform, command, expected in cases:
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform), \
                    mock.patch.dict(os.environ, {"VISUAL": command, "EDITOR": "ignored"}), \
                    mock.patch.object(finder.subprocess, "run") as run:
                run.return_value.returncode = 7
                self.assertEqual(finder.edit(str(self.bookmark)), 7)
                run.assert_called_once_with([*expected, str(self.bookmark)], check=False)

    def test_windows_argument_parser_roundtrips_subprocess_quoting(self):
        vectors = [[r"C:\Program Files\Editor.exe", "--wait", ""],
                   ["C:\\path\\", "tail"], [r'embedded\"quote', "two words", "café"],
                   [r"\\server\share\edit.exe", "&|%!^"]]
        for arguments in vectors:
            with self.subTest(arguments=arguments):
                self.assertEqual(finder.split_windows_command(subprocess.list2cmdline(arguments)), arguments)
        with self.assertRaises(ValueError):
            finder.split_windows_command('"unterminated')

    def test_editor_default_and_empty_setting(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(finder.subprocess, "run") as run:
            finder.edit("file.txt")
            run.assert_called_once_with(["notepad.exe", "file.txt"], check=False)
        with mock.patch.dict(os.environ, {"VISUAL": "   "}):
            with self.assertRaises(ValueError):
                finder.edit("file.txt")

    def test_native_filesystem_boundary(self):
        path = self.root / ("source\nfile" if os.name == "posix" else "source file")
        path.write_text("private", encoding="utf-8")
        self.assertEqual(finder.filesystem({"operation": "canonical", "path": str(path)}), str(path.resolve()) + "\n")
        with self.assertRaises(FileNotFoundError):
            finder.filesystem({"operation": "canonical", "path": str(self.root / "missing")})
        with self.assertRaises(ValueError):
            finder.filesystem({"operation": "chmod", "path": str(path), "mode": "777;command"})
        if os.name == "posix":
            finder.filesystem({"operation": "chmod", "path": str(path), "mode": "0600"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            link = self.root / "link"
            link.symlink_to("missing-target")
            copied = self.root / "copied"
            finder.filesystem({"operation": "copy-link", "source": str(link), "target": str(copied)})
            self.assertEqual(os.readlink(copied), "missing-target")
            with self.assertRaises(FileExistsError):
                finder.filesystem({"operation": "copy-link", "source": str(link), "target": str(copied)})


class RendererTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / "source.png"
        Image.new("RGB", (16, 24), "red").save(self.image)
        patch = mock.patch.object(render, "user_cache_path", return_value=self.root / "cache")
        patch.start()
        self.addCleanup(patch.stop)
        environment = mock.patch.dict(os.environ, {"BOOKMARKS_DATA_DIR": str(self.root / "library"),
                                                   "BOOKMARKS_SESSION": str(self.root / "session")})
        environment.start()
        self.addCleanup(environment.stop)

    def request(self, **changes):
        result = dict(width=1, height=3, cell_width=8, cell_height=16, max_width=100, max_height=100,
                      images=[dict(number=1, path=str(self.image), top=0, rows=3)])
        result.update(changes)
        return result

    def test_import_does_not_require_unix_terminal_modules(self):
        original = builtins.__import__
        def guarded(name, *args, **kwargs):
            if name in ("fcntl", "termios"):
                raise ImportError("not available on Windows")
            return original(name, *args, **kwargs)
        with mock.patch.object(builtins, "__import__", side_effect=guarded):
            importlib.reload(render)
        with mock.patch.object(render.os, "name", "nt"):
            self.assertEqual(render.cell_size(), (8.0, 16.0))

    def test_measured_cells_preserve_single_column_strip(self):
        with mock.patch.object(render, "cell_size", side_effect=AssertionError("must use measured cells")):
            result = render.render(self.request())
        self.assertEqual(result["errors"], [])
        with Image.open(result["path"]) as image:
            self.assertEqual(image.size, (8, 48))
            self.assertIsNotNone(image.getbbox())
        self.assertEqual(render.render(self.request())["path"], result["path"])

    def test_negative_top_crops_visible_rows(self):
        result = render.render(self.request(width=2, images=[dict(number=9, path=str(self.image), top=-1, rows=3)]))
        self.assertEqual(result["errors"], [])
        with Image.open(result["path"]) as image:
            self.assertEqual(image.size, (16, 48))
            self.assertEqual(image.getbbox(), (0, 0, 16, 8))

    def test_limits_and_partial_dimensions_are_rejected(self):
        for fields in ({"cell_width": None}, {"cell_width": float("nan")}, {"cell_height": True},
                       {"width": 100, "max_width": 10}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                render.render(self.request(**fields))

    def test_links_are_not_previewed(self):
        linked = self.root / "link.png"
        try:
            linked.symlink_to(self.image)
        except OSError:
            self.skipTest("Symlink creation unavailable on this host")
        result = render.render(self.request(images=[dict(number=2, path=str(linked), top=0, rows=3)]))
        self.assertIsNone(result["path"])
        self.assertEqual(result["errors"][0]["number"], 2)

    def test_cache_stays_outside_library(self):
        with mock.patch.dict(os.environ, {"BOOKMARKS_DATA_DIR": str(self.root / "cache")}):
            self.assertEqual(render.cache_directory(), self.root / "session" / "preview-v1")
        with mock.patch.dict(os.environ, {"BOOKMARKS_DATA_DIR": str(self.root)}):
            with self.assertRaises(ValueError):
                render.cache_directory()

    def test_corrupt_image_is_an_attachment_error(self):
        self.image.write_bytes(b"not an image")
        result = render.render(self.request())
        self.assertIsNone(result["path"])
        self.assertEqual(result["errors"][0]["number"], 1)


if __name__ == "__main__":
    unittest.main()
