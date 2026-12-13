"""Opt-in native Tab peeking: immediate parent only, stable selection, no writes."""
from __future__ import annotations

import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native folder-peek tests are opt-in")
class FolderPeekUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Root guide"
    reversed_selection = False
    parent_name = "Непосредственный"
    labels = {"Root guide": "/", "Nested guide": "/Непосредственный",
              "Folder guide": "/Непосредственный", "Oversized guide": "/Непосредственный"}

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        ancestor = request("create", title="SECRET_ANCESTOR/")["focus"]
        parent = request("create", title=self.parent_name + "/", parent=ancestor)["focus"]
        identifiers = [request("create", title="Root guide")["focus"],
                       request("create", title="Nested guide", parent=parent)["focus"],
                       request("create", title="Folder guide/", parent=parent)["focus"],
                       request("create", title="Oversized guide " + "x" * 220, parent=parent)["focus"]]
        tag = request("tag-add", name="Work", key="w", color="#74CEA3")["tags"][0]["id"]
        request("tag-assign", ids=identifiers, tag=tag)
        for identifier in identifiers:
            request("opened", id=identifier)
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {fg = "#dce4ee", bg = "#284263", reversed = '
            + str(self.reversed_selection).lower() + '}\n', encoding="utf-8")

    def result_rows(self):
        result = {}
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if not text.strip().startswith("│") or "Search >" in text:
                continue
            for name in self.labels:
                if name in text:
                    result[name] = row
        return result

    def selected_title(self):
        background = (220, 228, 238) if self.reversed_selection else (40, 66, 99)
        for name, row in self.result_rows().items():
            text = "".join(cell[0] for cell in row)
            if row[text.index(name)][2] == background:
                return name
        return None

    def labels_match(self, visible):
        rows = self.result_rows()
        if set(rows) != set(self.labels):
            return False
        return all("".join(cell[0] for cell in rows[name]).strip().strip("│").strip()
                   .endswith("  " + label) == visible for name, label in self.labels.items())

    def test_tab_toggles_parent_basenames_without_moving_selection_and_resets_on_close(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        activity = (self.root / ".recent.json").read_bytes()
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("guide")
                self.wait_text("4 results")
                self.until(lambda: self.labels_match(False) and self.selected_title() is not None,
                           "folder labels initially hidden")
                before = self.selected_title()
                order = list(self.result_rows())
                self.key("tab")
                self.until(lambda: self.labels_match(True), "Tab shows only each immediate parent")
                self.wait_text("Tab hide folders")
                self.assertEqual(self.selected_title(), before)
                self.assertEqual(list(self.result_rows()), order)
                self.assertIn("Search > guide", self.screen())
                rendered = "\n".join("".join(cell[0] for cell in row) for row in self.result_rows().values())
                self.assertNotIn("SECRET_ANCESTOR", rendered)
                row = self.result_rows()[before]
                text = "".join(cell[0] for cell in row)
                self.assertEqual(row[text.index(before)][1:], row[text.rindex(self.labels[before])][1:],
                                 "selected folder hint inherits readable selection colors")

                self.keys("~")
                self.wait_text("No matches")
                self.key("backspace")
                self.wait_text("4 results")
                self.until(lambda: self.labels_match(True), "folder labels survive query updates")
                before_move = self.selected_title()
                order = list(self.result_rows())
                self.key("up" if before_move == order[-1] else "down")
                self.until(lambda: self.selected_title() not in (None, before_move), "arrows still navigate")
                after_move = self.selected_title()
                self.key("tab")
                self.until(lambda: self.labels_match(False), "second Tab hides folder labels")
                self.wait_text("Tab show folders")
                self.assertEqual(self.selected_title(), after_move)

                self.key("tab")
                self.until(lambda: self.labels_match(True), "folder labels visible before cancellation")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker closed")
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("guide")
                self.wait_text("4 results")
                self.until(lambda: self.labels_match(False), "reopened picker resets folder visibility")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "reopened picker closed")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)


class ReversedFolderPeekUITests(FolderPeekUITests):
    reversed_selection = True


if __name__ == "__main__":
    unittest.main()
