"""Portable helper boundaries; desktop and editor processes are never launched."""
from __future__ import annotations

import builtins
import importlib
import json
import os
from pathlib import Path
import shlex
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
        self.environment = mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": "fzf"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.terminal = self.root / "terminal-output"
        terminal_output = mock.patch.object(finder, "_terminal_output",
                                           side_effect=lambda: self.terminal.open("w", encoding="utf-8"))
        terminal_output.start()
        self.addCleanup(terminal_output.stop)

    def test_reload_shell_is_explicit_and_matches_quoting(self):
        with mock.patch.dict(os.environ, {"BOOKMARKS_PYTHON": "/a b/py'thon", "SHELL": "/bin/fish"}), \
                mock.patch.object(sys, "platform", "linux"):
            command, shell = finder.reload_command()
            self.assertEqual(shell, "sh -c")
            self.assertEqual(shlex.split(command[:-4])[:3], ["/a b/py'thon", "-m", "byazi.backend"])
            self.assertTrue(command.endswith(" {q}"))
        with mock.patch.object(sys, "platform", "win32"):
            command, shell = finder.reload_command()
            self.assertEqual(shell, "cmd.exe /d /v:off /s /c")
            self.assertEqual(command, '"%BOOKMARKS_PYTHON%" -m "%BOOKMARKS_BACKEND%" search-lines {q}')

    def test_finder_preserves_tag_first_selection_and_isolation(self):
        responses = [
            subprocess.CompletedProcess([], 0, "tag\tt1\tPersonal\n", ""),
            subprocess.CompletedProcess([], 0, "work\ntag\tt1\tPersonal\n", ""),
            subprocess.CompletedProcess([], 0, '{"tags":[{"id":"t1","key":"p"}]}', ""),
            subprocess.CompletedProcess([], 0, "bookmark\tb1\tTitle\n", ""),
            subprocess.CompletedProcess([], 0, "work p \nbookmark\tb1\tTitle\n", ""),
        ]
        with mock.patch.dict(os.environ, {"FZF_DEFAULT_OPTS": "--multi", "FZF_DEFAULT_OPTS_FILE": "unsafe"}), \
                mock.patch.object(finder.subprocess, "run", side_effect=responses) as run:
            self.assertEqual(finder.find("work"), {"id": "b1", "query": "work p "})
        calls = run.call_args_list
        self.assertEqual(calls[3].args[0][-1], "work p ")
        for call in (calls[1], calls[4]):
            self.assertIn("--with-shell", call.args[0])
            self.assertEqual(call.kwargs["env"]["FZF_DEFAULT_OPTS"], "")
            self.assertNotIn("FZF_DEFAULT_OPTS_FILE", call.kwargs["env"])

    def test_finder_cancel_and_failure(self):
        for status in (1, 130, 2):
            with self.subTest(status=status), mock.patch.object(finder.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, "", ""), subprocess.CompletedProcess([], status, "", "")
            ]):
                if status == 2:
                    with self.assertRaises(RuntimeError):
                        finder.find()
                else:
                    self.assertIsNone(finder.find())

    def test_television_draws_to_terminal_without_corrupting_selection_output(self):
        selected = finder.television_run([
            sys.executable, "-c",
            "import sys; sys.stderr.write('Visible picker'); print('bookmark\\tb1\\tTitle')",
        ], dict(os.environ), "")
        self.assertEqual(self.terminal.read_text(encoding="utf-8"), "Visible picker")
        self.assertEqual(selected, "bookmark\tb1\tTitle")

    def test_television_preserves_backend_query_tag_selection_and_order(self):
        query = """p w 'quoted' "$(touch nope)" & | %PATH% café"""
        tag = "\x1b[38;2;105;191;255mp\x1b[0m  Personal"
        duplicate = "Café title  \x1b[38;2;255;184;108mw\x1b[0m"
        rows = f"bookmark\tb0\tZulu\nbookmark\tb1\t{duplicate}\nbookmark\tb2\t{duplicate}\n"
        responses = [
            subprocess.CompletedProcess([], 0, f"tag\tt1\t{tag}\n", ""),
            subprocess.CompletedProcess([], 0, tag + "\n", ""),
            subprocess.CompletedProcess([], 0, '{"tags":[{"id":"t1","key":"p"}]}', ""),
            subprocess.CompletedProcess([], 0, rows, ""),
            subprocess.CompletedProcess([], 0, duplicate + " [3]\n", ""),
        ]
        with mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": "television",
                                         "TELEVISION_CONFIG": "/unsafe", "TELEVISION_DATA": "/unsafe"}), \
                mock.patch.object(finder.subprocess, "run", side_effect=responses) as run:
            self.assertEqual(finder.find(query), {"id": "b2", "query": query + " p "})
        calls = run.call_args_list
        self.assertEqual(calls[0].args[0], finder.backend_command("search-lines", query))
        self.assertEqual(calls[3].args[0][-1], query + " p ")
        self.assertEqual(calls[1].kwargs["input"], tag + "\n")
        self.assertEqual(calls[4].kwargs["input"], f"Zulu\n{duplicate}\n{duplicate} [3]\n")
        for call in (calls[1], calls[4]):
            self.assertEqual(call.args[0][0], "tv")
            self.assertIn("--no-sort", call.args[0])
            self.assertNotIn("--source-command", call.args[0])
            self.assertNotIn(query, call.args[0])
            self.assertNotEqual(call.kwargs["env"]["TELEVISION_CONFIG"], "/unsafe")
            self.assertNotEqual(call.kwargs["env"]["TELEVISION_DATA"], "/unsafe")
            self.assertFalse(call.kwargs.get("shell", False))

    def test_television_query_edit_retains_applied_query_including_empty_results(self):
        for output in ("ctrl-q\nbookmark\tb1\tTitle\n", "no refinement match\n", "\n"):
            with self.subTest(output=output), \
                    mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": "television"}), \
                    mock.patch.object(finder.subprocess, "run", side_effect=[
                        subprocess.CompletedProcess([], 0, "bookmark\tb1\tTitle\n", ""),
                        subprocess.CompletedProcess([], 0, output, ""),
                    ]):
                self.assertEqual(finder.find("p w title"), {"edit_query": "p w title"})

    def test_television_escape_interrupt_failure_and_missing_executable(self):
        for status, stdout in ((0, ""), (130, ""), (1, ""), (2, "")):
            with self.subTest(status=status), mock.patch.object(finder.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], status, stdout, "")
                if status in (0, 130):
                    self.assertIsNone(finder.television_run(["tv"], {}, ""))
                else:
                    with self.assertRaisesRegex(RuntimeError, "Television exited"):
                        finder.television_run(["tv"], {}, "")
        with mock.patch.object(finder.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "Install tv"):
                finder.television_run(["tv"], {}, "")

    def test_television_backend_failure_does_not_launch_picker(self):
        with mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": "television"}), \
                mock.patch.object(finder.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "Cannot read library")
            with self.assertRaisesRegex(RuntimeError, "Cannot read library"):
                finder.find()
            self.assertEqual(run.call_count, 1)

    def test_attachment_finders_roundtrip_native_special_paths(self):
        filename = "space ' café & %PATH%.txt"
        if os.name == "posix":
            filename = 'line\n\t" ' + filename
        attachment = self.root / filename
        attachment.write_text("attachment", encoding="utf-8")
        for name in ("fzf", "television"):
            def choose(command, **kwargs):
                self.assertEqual(command[0], "tv" if name == "television" else "fzf")
                self.assertNotIn("--source-command", command)
                self.assertFalse(kwargs.get("shell", False))
                rows = kwargs["input"].splitlines()
                row = next(row for row in rows if finder.display_path(Path(filename)) in row)
                return subprocess.CompletedProcess(command, 0, row + "\n", "")
            with self.subTest(name=name), \
                    mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": name}), \
                    mock.patch.object(finder.subprocess, "run", side_effect=choose):
                self.assertEqual(finder.find_files(str(self.root), str(self.root)),
                                 {"path": str(attachment)})

    def test_attachment_finders_reject_unlisted_output_and_cancel(self):
        for name in ("fzf", "television"):
            for output in ("", "../escape\n", "typed but unmatched query\n"):
                with self.subTest(name=name, output=output), \
                        mock.patch.dict(os.environ, {"BOOKMARKS_SEARCH_FINDER": name}), \
                        mock.patch.object(finder.subprocess, "run") as run:
                    run.return_value = subprocess.CompletedProcess([], 0, output, "")
                    self.assertIsNone(finder.find_files(str(self.root), str(self.root)))

    def test_attachment_boundary_and_symlink_escape(self):
        directory = self.root / "attachments"
        directory.mkdir()
        nested = directory / "nested"
        nested.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / "private"
        target.write_text("private", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "inside"):
            finder.attachment_paths(str(outside), str(directory))
        with self.assertRaisesRegex(ValueError, "absolute local"):
            finder.attachment_paths("../outside", str(directory))
        try:
            (directory / "escape").symlink_to(outside, target_is_directory=True)
            (directory / "linked-file").symlink_to(target)
        except OSError:
            self.skipTest("Symlink creation requires platform privileges")
        self.assertEqual(finder.attachment_paths(str(directory), str(directory)), [nested])
        with self.assertRaisesRegex(ValueError, "inside"):
            finder.attachment_paths(str(directory / "escape"), str(directory))

    def test_attachment_replacement_cannot_escape_after_selection(self):
        directory = self.root / "attachments"
        directory.mkdir()
        attachment = directory / "file"
        attachment.write_text("inside", encoding="utf-8")
        def replace(command, **kwargs):
            attachment.unlink()
            try:
                attachment.symlink_to(self.bookmark)
            except OSError:
                self.skipTest("Symlink creation requires platform privileges")
            return subprocess.CompletedProcess(command, 0, kwargs["input"], "")
        with mock.patch.object(finder.subprocess, "run", side_effect=replace):
            with self.assertRaisesRegex(ValueError, "outside"):
                finder.find_files(str(directory), str(directory))

    def test_finder_main_reports_actionable_json_error(self):
        with mock.patch.object(sys, "argv", ["finder", "find"]), \
                mock.patch.object(finder, "find", side_effect=RuntimeError("Install tv")), \
                mock.patch("builtins.print") as output:
            self.assertEqual(finder.main(), 1)
        self.assertEqual(json.loads(output.call_args_list[1].args[0]), {"error": "Install tv"})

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
