"""Opt-in native proof of bookmark-local appearance and keymap overlays."""
from __future__ import annotations

import json
import os
import unittest

from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native configuration tests are opt-in")
class LocalConfigUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.yazi_config = self.base / "normal-yazi"
        self.yazi_config.mkdir()
        (self.yazi_config / "theme.toml").write_text(
            '[mgr]\nborder_symbol = "│"\n[indicator]\n'
            'current = {fg = "#abcdef", bg = "#112233"}\n', encoding="utf-8")
        # The harness places its explicit config.toml next to these sidecars.
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {bg = "#543210"}\n', encoding="utf-8")
        (self.base / "keymap.toml").write_text('''
[mgr]
prepend_keymap = [
    {on = "b", run = "plugin bookmark-menu 'b plugin bookmarks new'", desc = "Add a bookmark"},
    {on = "a", run = "plugin bookmarks search", desc = "Search instead of add"},
    {on = ["B", "n"], run = "plugin bookmarks new", desc = "Add via native chord"},
]
''', encoding="utf-8")
        self.source_files = {path: path.read_bytes() for path in (
            self.yazi_config / "theme.toml", self.base / "theme.toml", self.base / "keymap.toml")}

    def bookmarks(self):
        return json.loads((self.root / "library.json").read_bytes())["bookmarks"]

    def test_local_theme_and_native_bindings_preserve_bookmark_prefix_routes(self):
        rows = screen_cells(self.remote("get-text", "--ansi"))
        row = next(row for row in rows
                   if "Target" in "".join(cell[0] for cell in row).split("│", 1)[0])
        text = "".join(cell[0] for cell in row)
        cells = row[text.index("Target"):text.index("Target") + len("Target")]
        self.assertTrue(all(fg == (171, 205, 239) and bg == (84, 50, 16) for _, fg, bg in cells), cells)

        original = (self.root / "library.json").read_bytes()
        self.keys("a")
        self.wait_text("Search bookmarks")
        self.assertNotIn("Name", self.screen())
        self.assertEqual((self.root / "library.json").read_bytes(), original)
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "overridden original action closes")

        for shortcut, title in (("b", "Local alias bookmark"), ("Bn", "Native chord bookmark")):
            self.keys(shortcut)
            self.wait_text("Name")
            self.keys(title)
            self.key("enter")
            self.until(lambda: any(item["title"] == title for item in self.bookmarks()), "local key creates bookmark")
            self.keys("u")
            self.until(lambda: not any(item["title"] == title for item in self.bookmarks()), "untouched undo binding")
            # Canonical undo can finish before Yazi's native row/hover update.
            self.until(lambda: title not in self.screen() and "Target" in self.screen().splitlines()[1],
                       "undo restores the visible bookmark before the next shortcut")

        # A queued prefix must retain its own a continuation, not invoke root a's search override.
        self.keys("ga")
        self.until(lambda: not self.committed() and "Target's attachments" in self.screen().splitlines()[0],
                   "attachment prefix route")
        self.wait_text("report.txt")
        self.assertNotIn("Search bookmarks", self.screen())
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "bookmark controls restored")
        self.keys("a")
        self.wait_text("Search bookmarks")
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "local override restored after prefix")
        self.assertEqual(len(self.bookmarks()), 1)
        for path, content in self.source_files.items():
            self.assertEqual(path.read_bytes(), content)


if __name__ == "__main__":
    unittest.main()
