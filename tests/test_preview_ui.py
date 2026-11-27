"""Opt-in native UI regressions: BYAZI_UI_TESTS=1, Kitty remote control, and Yazi."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from PIL import Image
import psutil

from byazi import backend


def screen_cells(text):
    """Decode colors from Kitty's rendered screen, including reverse video."""
    rows, row = [], []
    fg, bg, reverse = "default-fg", "default-bg", False
    for token in re.findall(r"\x1b\[[0-?]*[ -/]*[@-~]|[^\x1b]+", text):
        if not token.startswith("\x1b["):
            for character in token:
                if character == "\n":
                    rows.append(row)
                    row = []
                elif character != "\r":
                    row.append((character, bg if reverse else fg, fg if reverse else bg))
            continue
        if not token.endswith("m"):
            continue
        parts = iter(token[2:-1].split(";"))
        for part in parts:
            if ":" in part:
                values = part.split(":")
                code = int(values[0])
                color = tuple(map(int, values[-3:])) if values[1] == "2" else ("indexed", int(values[-1]))
            else:
                code = int(part or 0)
                if code in (38, 48):
                    mode = next(parts)
                    color = tuple(int(next(parts)) for _ in range(3)) if mode == "2" else ("indexed", int(next(parts)))
            if code == 0:
                fg, bg, reverse = "default-fg", "default-bg", False
            elif code == 7:
                reverse = True
            elif code == 27:
                reverse = False
            elif code == 39:
                fg = "default-fg"
            elif code == 49:
                bg = "default-bg"
            elif code == 38:
                fg = color
            elif code == 48:
                bg = color
            elif 30 <= code <= 37 or 90 <= code <= 97:
                fg = ("ansi", code)
            elif 40 <= code <= 47 or 100 <= code <= 107:
                bg = ("ansi", code - 10)
    if row:
        rows.append(row)
    return rows


@unittest.skipUnless(os.environ.get("BYAZI_UI_TESTS") == "1", "native UI smoke tests are opt-in")
class PreviewUITests(unittest.TestCase):
    def test_description_limit_and_hover_tag_badges(self):
        socket = os.environ["KITTY_LISTEN_ON"]
        colors = {"p": (105, 191, 255), "w": (255, 184, 108)}
        descriptions = [
            "\n".join(f"Line {number:02d}" for number in range(1, 31)),
            "Wrapping text " * 150,
            "\n".join(f"Exact {number:02d}" for number in range(1, 11)),
        ]
        titles = ["01 Multi-line", "02 Wrapped", "03 Exact boundary"]
        tag_keys = {title: tuple(colors) for title in titles}
        tag_keys[titles[-1]] = ("p",)  # A single tag must have both centered outer edges.
        with tempfile.TemporaryDirectory(prefix="byazi-ui-test-") as directory:
            root = Path(directory)

            def request(action, **fields):
                return backend.dispatch(dict(action=action, **fields), root / "library", root / "seed-view")

            for name, key, color in (("Work", "w", "#FFB86C"), ("Programming", "p", "#69BFFF")):
                request("tag-add", name=name, key=key, color=color)
            tag_ids = {tag["key"]: tag["id"] for tag in request("state")["tags"]}
            for title, description in zip(titles, descriptions):
                identifier = request("create", title=title, description=description)["focus"]
                for key in reversed(tag_keys[title]):
                    request("tag-assign", ids=[identifier], tag=tag_ids[key])
                state = request("attachments-begin", id=identifier, session="ui-test")
                record = next(record for record in state["bookmarks"] if record["id"] == identifier)
                attachments = Path(record["attachment_dir"])
                (attachments / "attachment.txt").write_text("Attached text", encoding="utf-8")
                Image.new("RGB", (64, 32), "#69BFFF").save(attachments / "image.png")
                request("attachments-end", id=identifier, session="ui-test")

            config = root / "config.toml"
            normal = root / "yazi"
            normal.mkdir()

            def kitty(*arguments):
                return subprocess.check_output(["kitty", "@", "--to", socket, *arguments], text=True)

            for list_style, indicator in (
                (style, indicator) for style in ("no_bg", "with_bg")
                for indicator in ('{ reversed=true }', '{ fg="#abcdef", bg="#123456" }')
            ):
                with self.subTest(list_style=list_style, indicator=indicator):
                    config.write_text('[library]\npath="library"\n[yazi]\nconfig_dir="yazi"\n'
                                      f'[tags]\nlist="{list_style}"\npreview="with_bg"\n', encoding="utf-8")
                    (normal / "theme.toml").write_text(
                        '[mgr]\nborder_symbol="│"\n[indicator]\ncurrent=' + indicator + '\n[filetype]\n'
                        'rules=[{url="*",fg="#e2e2e2"}]\n', encoding="utf-8")
                    window = kitty("launch", "--type", "tab", "--dont-take-focus", "--tab-title", "byazi UI test",
                                   "--env", "NO_COLOR", "--env", "PYTHONPATH=" + str(Path(backend.__file__).parent.parent),
                                   sys.executable, "-c", "from byazi.cli import main; raise SystemExit(main())",
                                   "--config", str(config), "--data-dir", str(root / "library")).strip()
                    process = psutil.Process(next(item["pid"] for host in json.loads(kitty("ls"))
                                                  for tab in host["tabs"] for item in tab["windows"]
                                                  if item["id"] == int(window)))
                    try:
                        for index, title in enumerate(titles):
                            if index:
                                kitty("send-key", "--match", "id:" + window, "j")
                            deadline = time.monotonic() + 8
                            marker = ("Line 01", "Wrapping", "Exact 01")[index]
                            while True:
                                rows = screen_cells(kitty("get-text", "--match", "id:" + window, "--ansi"))
                                lines = ["".join(cell[0] for cell in row) for row in rows]
                                screen = "\n".join(lines)
                                if marker in screen and "attachment.txt" in screen:
                                    break
                                self.assertLess(time.monotonic(), deadline, screen)
                                time.sleep(.1)
                            start = next(i for i, line in enumerate(lines) if "Description" in line)
                            column = lines[start].index("Description")
                            list_rows = [(row[:boundary], text[:boundary]) for row, text in zip(rows, lines)
                                         if (boundary := text.find("│")) >= 0]
                            for listed_title in titles:
                                prefix = listed_title[:3]  # Identify the bookmark even when its title ellipsizes.
                                matches = [(row, text) for row, text in list_rows if prefix in text]
                                self.assertEqual(len(matches), 1, screen)
                                row, row_text = matches[0]
                                title_bg = row[row_text.index(prefix)][2]
                                filled = listed_title == title or list_style == "with_bg"
                                keys = tag_keys[listed_title]
                                strip = "▐" + "▌".join(keys) + "▌" if filled else " " + " ".join(keys) + " "
                                self.assertTrue(row_text.endswith(strip), (listed_title, row_text))
                                cells = row[-len(strip):]
                                for tag_index, key in enumerate(keys):
                                    character, fg, bg = cells[1 + tag_index * 2]
                                    self.assertEqual(character, key)
                                    self.assertEqual(fg, (0, 0, 0) if filled else colors[key])
                                    self.assertEqual(bg, colors[key] if filled else title_bg)
                                if filled:
                                    halves = []
                                    for character, fg, bg in cells:
                                        halves.extend((bg, fg) if character == "▐" else
                                                      (fg, bg) if character == "▌" else (bg, bg))
                                    expected = [title_bg]
                                    for key in keys:
                                        expected.extend([colors[key]] * 4)
                                    expected.append(title_bg)
                                    self.assertEqual(halves, expected,
                                                     "Each two-cell fill must be centered, touching its neighbors")
                                else:
                                    self.assertTrue(all(bg == title_bg for _, _, bg in cells), cells)
                            end = next(i for i in range(start + 1, len(lines)) if "Images" in lines[i][column:])
                            body = [line[column:].rstrip() for line in lines[start + 1:end]]
                            while body and not body[-1]:
                                body.pop()
                            self.assertEqual(len(body), 10, body)
                            self.assertEqual(body[-1].endswith("…"), index < 2, body)
                            self.assertIn("attachment.txt", "\n".join(lines))
                            self.assertIn("image.png", "\n".join(lines))
                        self.assertEqual({record["title"]: record["description"] for record in request("state")["bookmarks"]},
                                         dict(zip(titles, descriptions)))
                    finally:
                        kitty("close-window", "--match", "id:" + window)
                        _, alive = psutil.wait_procs([process], timeout=5)
                        self.assertFalse(alive, "Test app must exit before deleting its library")

    @unittest.skipUnless(shutil.which("nvim"), "native editing requires Neovim")
    def test_empty_description_can_be_edited_and_cleared(self):
        socket = os.environ["KITTY_LISTEN_ON"]

        def kitty(*arguments):
            return subprocess.check_output(["kitty", "@", "--to", socket, *arguments], text=True)

        with tempfile.TemporaryDirectory(prefix="byazi-editor-test-") as directory:
            root = Path(directory)
            library = root / "library"
            backend.dispatch({"action": "create", "title": "Empty description"}, library, root / "view")
            config = root / "config.toml"
            config.write_text('[yazi]\ninherit=false\n', encoding="utf-8")
            window = kitty("launch", "--type", "tab", "--dont-take-focus", "--tab-title", "byazi editor test",
                           "--env", "NO_COLOR", "--env", "VISUAL=nvim --clean -n",
                           "--env", "EDITOR=nvim --clean -n",
                           "--env", "PYTHONPATH=" + str(Path(backend.__file__).parent.parent),
                           sys.executable, "-c", "from byazi.cli import main; raise SystemExit(main())",
                           "--config", str(config), "--data-dir", str(library)).strip()
            process = psutil.Process(next(item["pid"] for host in json.loads(kitty("ls"))
                                          for tab in host["tabs"] for item in tab["windows"]
                                          if item["id"] == int(window)))

            def screen():
                return kitty("get-text", "--match", "id:" + window)

            def wait(check, message):
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    value = check()
                    if value:
                        return value
                    time.sleep(.05)
                self.fail(message + "\n" + screen())

            def description():
                return json.loads((library / "library.json").read_text(encoding="utf-8"))["bookmarks"][0]["description"]

            def open_editor(chord):
                kitty("send-text", "--match", "id:" + window, chord)
                editor = wait(lambda: next((child for child in process.children(recursive=True)
                                            if child.name() == "nvim"), None), "Neovim did not open")
                wait(lambda: "description-edit.txt" in screen(), "Neovim buffer did not appear")
                return editor

            def save_and_wait(expected):
                kitty("send-key", "--match", "id:" + window, "Escape")
                kitty("send-text", "--match", "id:" + window, ":wq")
                kitty("send-key", "--match", "id:" + window, "Enter")
                wait(lambda: description() == expected and "s Search" in screen(),
                     "Edited description did not return to the bookmark")

            try:
                wait(lambda: "s Search" in screen(), "Bookmark UI did not open")
                for chord in ("od", "ed", "ged"):
                    with self.subTest(chord=chord):
                        editor = open_editor(chord)
                        self.assertEqual(Path(editor.cmdline()[-1]).read_bytes(), b"")
                        text = "Saved from " + chord
                        kitty("send-text", "--match", "id:" + window, "i" + text)
                        wait(lambda: text in screen(), "Neovim did not receive description text")
                        save_and_wait(text)
                        self.assertIn(text, screen())
                        open_editor(chord)
                        kitty("send-key", "--match", "id:" + window, "Escape")
                        kitty("send-text", "--match", "id:" + window, "ggdG")
                        save_and_wait("")
            finally:
                kitty("close-window", "--match", "id:" + window)
                _, alive = psutil.wait_procs([process], timeout=5)
                self.assertFalse(alive, "Editor test app must exit before deleting its library")


if __name__ == "__main__":
    unittest.main()
