"""Opt-in folder identity, icon and navigation proof in every native picker."""
from __future__ import annotations

import os
import unittest

from byazi import backend
from test_open_ui import OpenMenuHarness
from test_preview_ui import screen_cells


FOLDER_ICON = "\ue5ff"
SELECTED_BACKGROUND = (40, 66, 99)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native folder-search tests are opt-in")
class FolderSearchUITests(OpenMenuHarness, unittest.TestCase):
    startup_text = "Target"

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        self.folder = request("create", title="Archive/")["focus"]
        self.empty = request("create", title="Empty/")["focus"]
        self.bookmark = request("create", title="Archive", link="https://example.test/archive")["focus"]
        request("create", title="Inside only", parent=self.folder, description="FOLDER_CONTENT")
        for name, key, color in (("Docs", "d", "#74CEA3"), ("Work", "w", "#2266AA")):
            state = request("tag-add", name=name, key=key, color=color)
            tag = next(item for item in state["tags"] if item["key"] == key)
            request("tag-assign", ids=[self.folder, self.bookmark], tag=tag["id"])
        request("opened", id=self.folder)
        request("opened", id=self.bookmark)
        request("opened", id=self.bookmark)
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {fg = "#dce4ee", bg = "#284263", reversed = false}\n', encoding="utf-8")

    def result_rows(self, title):
        return [row for row in screen_cells(self.remote("get-text", "--ansi"))
                if (text := "".join(cell[0] for cell in row)).strip().startswith("│")
                and title in text and "Search >" not in text]

    def folder_row(self, title):
        return next((row for row in self.result_rows(title)
                     if FOLDER_ICON in "".join(cell[0] for cell in row)), [])

    def folder_selected(self, title):
        row = self.folder_row(title)
        text = "".join(cell[0] for cell in row)
        return title in text and row[text.index(title)][2] == SELECTED_BACKGROUND

    def assert_folder_layout(self, title):
        row = self.folder_row(title)
        text = "".join(cell[0] for cell in row)
        self.assertIn(FOLDER_ICON + " " + title, text)
        return row

    def test_folder_tags_precede_icons_and_remain_distinct_from_identical_bookmarks(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("Archive")
                self.wait_text("2 results")
                rows = self.result_rows("Archive")
                self.assertEqual(len(rows), 2)
                self.assertEqual(sum(FOLDER_ICON in "".join(cell[0] for cell in row) for row in rows), 1)
                row = self.assert_folder_layout("Archive")
                prefix = "".join(cell[0] for cell in row).split("Archive", 1)[0]
                self.assertLess(prefix.index("d"), prefix.index(FOLDER_ICON))
                self.assertLess(prefix.index("w"), prefix.index(FOLDER_ICON))
                initially_selected = self.folder_selected("Archive")
                if initially_selected:
                    self.key("down")
                    self.until(lambda: not self.folder_selected("Archive"), "folder becomes inactive")
                row = self.folder_row("Archive")
                icon = next(cell for cell in row if cell[0] == FOLDER_ICON)
                self.assertEqual(icon[1], (137, 180, 250), "inactive icon uses the manager's folder color")
                self.key("up" if initially_selected else "down")
                self.until(lambda: self.folder_selected("Archive"), "folder selected")
                row = self.assert_folder_layout("Archive")
                icon = next(cell for cell in row if cell[0] == FOLDER_ICON)
                self.assertEqual(icon[1:], ((220, 228, 238), SELECTED_BACKGROUND))
                self.key("enter")
                self.until(lambda: self.screen().splitlines()[0].strip() == "Archive"
                           and "Inside only" in self.screen(), "folder result enters its contents")
                self.assertFalse(self.browser_marker.exists())
                self.keys("h")
                self.until(self.bookmark_root_visible, "return to library root")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

    def test_untagged_folders_become_jump_targets_only_after_explicit_use(self):
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("Empty")
        self.wait_text("No matches")
        self.key("escape")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("Empty")
        self.wait_text("1 result")
        row = self.assert_folder_layout("Empty")
        text = "".join(cell[0] for cell in row).strip().strip("│").strip()
        self.assertEqual(text, FOLDER_ICON + " Empty")
        self.key("enter")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Empty", "empty folder entered")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("Empty")
        self.wait_text("1 result")
        self.assert_folder_layout("Empty")
        self.key("enter")
        self.until(lambda: "Jump to bookmark" not in self.screen()
                   and self.screen().splitlines()[0].strip() == "Empty", "jump enters the folder")
        self.assertFalse(self.browser_marker.exists())


if __name__ == "__main__":
    unittest.main()
