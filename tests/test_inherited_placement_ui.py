"""Opt-in inherited-tag placement proof on private native Byazi surfaces."""
from __future__ import annotations

import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


DOCS = (34, 102, 170)
OWN = (116, 206, 163)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native inherited-placement tests are opt-in")
class BothInheritedPlacementUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Inbox"
    placement = "both"
    # Omission deliberately exercises the default, not an explicit both override.
    config_text = '[tags]\nlist = "with_bg"\nsearch = "no_bg"\n'

    def seed_library(self):
        request = lambda action, **fields: backend.dispatch(dict(action=action, **fields), self.root, self.view)
        definitions = {}
        for name, key, color in (("Docs", "d", "#2266AA"), ("Own", "o", "#74CEA3")):
            state = request("tag-add", name=name, key=key, color=color)
            definitions[key] = next(tag["id"] for tag in state["tags"] if tag["key"] == key)
        self.folder = request("create", title="Inbox/", tags=[definitions["d"]])["focus"]
        child = request("create", title="Child/", parent=self.folder)["focus"]
        self.identifier = request("create", title="Target", parent=self.folder, tags=[definitions["o"]],
                                  description="Placement detail sentinel")["focus"]
        self.unrelated = request("create", title="Unrelated", parent=self.folder,
                                 description="Inherited sibling sentinel")["focus"]
        long_folder = request("create", title=("Длинная папка " * 12).strip() + "/", parent=self.folder)["focus"]
        self.long_record = request("create", title="Long path record", parent=long_folder,
                                  tags=[definitions["o"]], description="Narrow placement sentinel")["focus"]
        request("folder-inherit-tags", id=self.folder, mode="nested")
        request("opened", id=child)
        request("opened", id=self.identifier)
        self.initial_metadata = (self.root / "library.json").read_bytes()

    def header(self):
        return screen_cells(self.remote("get-text", "--ansi"))[0]

    def manager_row(self, title):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row).split("│", 1)[0]
            if title in text:
                return row[:len(text)]
        return []

    def search_row(self, title):
        return next((row for row in screen_cells(self.remote("get-text", "--ansi"))
                     if (text := "".join(cell[0] for cell in row)).strip().startswith("│")
                     and title in text and "Search >" not in text), [])

    @staticmethod
    def badge(row, key, color):
        return any(cell[0] == key and color in cell[1:] for cell in row)

    def selected_target(self, title="Target", sentinel="Placement detail sentinel"):
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys(title)
        self.wait_text("1 result")
        self.key("enter")
        self.wait_text(sentinel)

    def assert_placement(self, title="Target"):
        in_path, in_list = self.placement != "list", self.placement != "path"
        self.until(lambda: self.badge(self.header(), "d", DOCS) == in_path
                   and self.badge(self.manager_row(title), "d", DOCS) == in_list
                   and self.badge(self.manager_row(title), "o", OWN), "configured inherited badge placement")
        self.assertFalse(self.badge(self.header(), "o", OWN), "non-inherited tags do not move into the path")
        header = "".join(cell[0] for cell in self.header()).strip()
        self.assertNotIn("+", header, "path badges contain only inherited tags")
        self.assertNotRegex(header, r"\d", "counts are never part of a breadcrumb")
        supplier = header.split(" / ", 1)[0]
        self.assertTrue(supplier.startswith("Inbox"), header)
        if in_path:
            self.assertEqual(supplier, "Inbox d", "inherited tag has compact margins beside its source")
        else:
            self.assertEqual(supplier, "Inbox")
        self.wait_text("Docs (inherited)")
        self.assertEqual((self.root / "library.json").read_bytes(), self.initial_metadata)

    def test_default_and_overrides_apply_to_header_manager_and_all_searches(self):
        self.assertEqual(self.screen().splitlines()[0].strip(), "/")
        self.assertFalse(self.badge(self.header(), "d", DOCS), "root never invents a source segment")
        self.selected_target()
        self.assert_placement()
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("Target")
                self.wait_text("1 result")
                expected = self.placement != "path"
                self.until(lambda: self.badge(self.search_row("Target"), "d", DOCS) == expected
                           and self.badge(self.search_row("Target"), "o", OWN), "search respects list placement")
                row = "".join(cell[0] for cell in self.search_row("Target"))
                self.assertIn("▐d▌o▌" if expected else "▐o▌", row,
                              "selected search keeps visible tags in a contiguous filled strip")
                if shortcut != "z":
                    self.assertIn("Docs", self.screen(), "hidden list badges must not hide tag suggestions")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker closed")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.assertIn("Docs", self.screen(), "inherited-only tags remain available for manual assignment")
        self.key("escape")
        self.until(lambda: "Choose tag" not in self.screen(), "tag picker closed")
        self.keys("j")
        self.wait_text("Inherited sibling sentinel")
        self.until(lambda: self.badge(self.header(), "d", DOCS) == (self.placement != "list")
                   and self.badge(self.manager_row("Unrelated"), "d", DOCS) == (self.placement != "path"),
                   "untagged existing sibling inherits in the configured surfaces")
        self.wait_text("Docs (inherited)")
        self.keys("gg")
        self.until(lambda: "Child" in "".join(cell[0] for cell in self.manager_row("Child")), "folder selected")
        expected = self.placement != "list"
        self.until(lambda: self.badge(self.header(), "d", DOCS) == expected, "header follows hovered inherited folder")
        self.keys("l")
        self.until(lambda: "".join(cell[0] for cell in self.header()).strip().endswith(" / Child"),
                   "empty inherited folder entered")
        self.until(lambda: self.badge(self.header(), "d", DOCS) == expected,
                   "empty current folder retains inherited tags in configured path modes")
        header = "".join(cell[0] for cell in self.header()).strip()
        self.assertNotRegex(header, r"\d", "an empty folder never adds a header count")
        if expected:
            supplier, child = header.split(" / ")
            self.assertEqual(child, "Child")
            self.assertEqual(supplier, "Inbox d")
        else:
            self.assertEqual(header, "Inbox / Child")
        self.assertEqual((self.root / "library.json").read_bytes(), self.initial_metadata)

    def test_long_path_keeps_selected_inherited_tags_visible_in_narrow_terminal(self):
        self.selected_target("Long path record", "Narrow placement sentinel")
        self.remote("resize-os-window", "--width", "84", "--height", "38", "--unit", "cells")
        self.until(lambda: len(self.screen().splitlines()[0]) <= 84, "narrow terminal rendered")
        self.assert_placement("Long path record")
        self.assertIn("Docs (inherited)", self.screen())
        header = "".join(cell[0] for cell in self.header()).strip()
        self.assertRegex(header, "[А-Яа-я]", "truncation retains the Cyrillic folder segment")
        self.assertEqual(len(header.split(" / ")), 2, "relative breadcrumb retains both path segments")
        self.assertNotRegex(header, r"\d", "narrow rendering cannot leak the supplier's child count")
        if self.placement != "list":
            self.assertLess(header.index(" d"), header.index(" / "), "tag remains beside Inbox, before the long path")
            self.assertTrue(self.badge(self.header(), "d", DOCS), "narrow clipping keeps the colored inherited tag")

    def test_disabled_folder_search_keeps_tags_before_icon_without_a_count(self):
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("Child")
                self.wait_text("1 result")
                expected = self.placement != "path"
                self.until(lambda: bool(self.search_row("Child"))
                           and self.badge(self.search_row("Child"), "d", DOCS) == expected,
                           "disabled folder search respects inherited list placement")
                row = "".join(cell[0] for cell in self.search_row("Child"))
                self.assertNotRegex(row, r"\d", "disabled folders have no search count")
                self.assertNotIn("+", row, "an inherited tag alone does not enable a folder")
                if expected:
                    self.assertLess(row.index("▐d▌"), row.index("\ue5ff"), "folder tags stay before its icon")
                self.key("tab")
                self.until(lambda: "".join(cell[0] for cell in self.search_row("Child")).rstrip(" │").endswith("Inbox"),
                           "Tab preserves the immediate containing-folder hint")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker closed")


class PathInheritedPlacementUITests(BothInheritedPlacementUITests):
    placement = "path"
    config_text = '[tags]\nlist = "with_bg"\nsearch = "no_bg"\ninherited = "path"\n'


class ListInheritedPlacementUITests(BothInheritedPlacementUITests):
    placement = "list"
    config_text = '[tags]\nlist = "with_bg"\nsearch = "no_bg"\ninherited = "list"\n'


if __name__ == "__main__":
    unittest.main()
