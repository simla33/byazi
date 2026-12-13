"""Opt-in nested inheritance controls, color/count cues and deep bookmark editing."""
from __future__ import annotations

import json
import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


FOLDER_ICON = "\ue5ff"
PURPLE = (203, 166, 247)
WORK = (34, 102, 170)
DIRECT = (116, 206, 163)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native nested-inheritance tests are opt-in")
class NestedInheritanceUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Cascade"
    reversed_selection = False

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(dict(action=action, **fields), self.root, self.view)
        state = request("tag-add", name="Work", key="w", color="#2266AA")
        self.tag = state["tags"][0]["id"]
        state = request("tag-add", name="Direct", key="d", color="#74CEA3")
        self.direct_tag = next(tag["id"] for tag in state["tags"] if tag["key"] == "d")
        self.folder = request("create", title="Cascade/", tags=[self.tag])["focus"]
        self.middle = request("create", title="Middle/", parent=self.folder)["focus"]
        self.deep = request("create", title="Deep/", parent=self.middle)["focus"]
        self.existing = request("create", title="Existing leaf", parent=self.deep,
                                description="Existing leaf detail sentinel")["focus"]
        request("opened", id=self.identifier)
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {fg = "#dce4ee", bg = "#284263", reversed = '
            + str(self.reversed_selection).lower() + '}\n', encoding="utf-8")

    def records(self):
        return {record["id"]: record for record in json.loads((self.root / "library.json").read_bytes())["bookmarks"]}

    def row(self, search=False):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if search:
                if not text.strip().startswith("│") or "Search >" in text:
                    continue
            else:
                text = text.split("│", 1)[0]
            if "Cascade" in text and FOLDER_ICON in text:
                return row[:len(text)]
        return []

    def header(self):
        return screen_cells(self.remote("get-text", "--ansi"))[0]

    @staticmethod
    def colored_badge(row, key, color):
        return any(cell[0] == key and color in cell[1:] for cell in row)

    def selected_entry(self, title):
        foreground, background = (220, 228, 238), (40, 66, 99)
        expected = (background, foreground) if self.reversed_selection else (foreground, background)
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row).split("│", 1)[0]
            if title in text and row[text.index(title)][1:] == expected:
                return True
        return False

    def assert_supplier_segment(self, segment, title, key, tag_color):
        self.assertEqual(segment, title + " " + key, "inherited path tag has one-cell outer margins")
        self.assertNotIn("+", segment, "inheritance markers belong only in the manager list")
        self.assertTrue(self.colored_badge(self.header(), key, tag_color), (key, self.header()))

    def enable_nested(self):
        self.keys("gggT")
        self.until(lambda: self.records()[self.folder]["inherit_tags"] == "nested", "nested mode")
        self.until(lambda: "".join(cell[0] for cell in self.row()).rstrip().endswith("▐++▌w▌1"),
                   "theme-colored count adjoins the nested marker and tags")

    def test_independent_shortcuts_and_nested_indicators_in_manager_and_every_search(self):
        self.enable_nested()
        expected = ((40, 66, 99), (220, 228, 238)) if self.reversed_selection else ((220, 228, 238), (40, 66, 99))
        icon = next(cell for cell in self.row() if cell[0] == FOLDER_ICON)
        self.assertEqual(icon[1:], expected, "selected nested folder keeps normal selection colors")
        self.keys("j")
        self.wait_text("Original")
        self.until(lambda: any(cell[0] == FOLDER_ICON and cell[1] == PURPLE for cell in self.row()),
                   "inactive nested folder is purple")
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("Cascade")
                self.wait_text("1 result")
                self.until(lambda: self.row(search=True), "nested folder search result")
                row = self.row(search=True)
                text = "".join(cell[0] for cell in row)
                self.assertLess(text.index("w"), text.index(FOLDER_ICON))
                self.assertNotIn("+", text, "search omits nested inheritance markers")
                self.assertNotRegex(text, r"\d", "search omits nested folder counts")
                self.assertTrue(self.colored_badge(row, "w", WORK))
                self.assertEqual(next(cell[1:] for cell in row if cell[0] == FOLDER_ICON), expected)
                self.key("tab")
                self.until(lambda: "".join(cell[0] for cell in self.row(search=True)).rstrip(" │").endswith("/"),
                           "tags and containing-folder hint coexist")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker closed")
        self.keys("gggt")
        self.until(lambda: self.records()[self.folder]["inherit_tags"] == "direct"
                   and "".join(cell[0] for cell in self.row()).rstrip().endswith("▐+▌w▌1"),
                   "gt switches nested to direct visibly")
        self.keys("gt")
        self.until(lambda: self.records()[self.folder]["inherit_tags"] == "off"
                   and "".join(cell[0] for cell in self.row()).rstrip().endswith("▐w▌1"),
                   "gt toggles direct off visibly")
        self.keys("gT")
        self.until(lambda: self.records()[self.folder]["inherit_tags"] == "nested"
                   and "".join(cell[0] for cell in self.row()).rstrip().endswith("▐++▌w▌1"),
                   "gT enables nested directly")
        self.keys("g")
        self.wait_text("Actions")
        self.keys("T")
        self.until(lambda: self.records()[self.folder]["inherit_tags"] == "off", "gT toggles nested off")
        self.until(lambda: "++" not in "".join(cell[0] for cell in self.row()), "nested marker removed")
        self.assertEqual(self.records()[self.existing]["tags"], [], "mode switches never retag existing leaves")

    def test_existing_and_new_descendants_inherit_through_off_folders_and_tR_is_manual_only(self):
        self.enable_nested()
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("w Existing leaf")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen()
                   and "Existing leaf detail sentinel" in self.screen()
                   and self.screen().splitlines()[0].strip() == "Cascade w / Middle / Deep",
                   "existing untagged descendant is searchable and reveals its supplying ancestor")
        self.assertEqual(self.records()[self.existing]["tags"], [])
        self.keys("a")
        self.wait_text("Name")
        self.keys("d Inherited leaf")
        self.key("enter")
        self.until(lambda: any(record["title"] == "Inherited leaf" for record in self.records().values())
                   and "Name" not in self.screen() and self.selected_entry("Inherited leaf")
                   and "Direct" in self.screen() and "Work (inherited)" in self.screen(),
                   "new deep bookmark's manual and inherited tags rendered")
        child = next(record for record in self.records().values() if record["title"] == "Inherited leaf")
        self.assertEqual(child["tags"], [self.direct_tag])
        self.assertEqual(self.records()[self.middle]["inherit_tags"], "off")
        self.assertEqual(self.records()[self.deep]["inherit_tags"], "off")
        segments = self.screen().splitlines()[0].strip().split(" / ")
        self.assertEqual(len(segments), 3)
        self.assert_supplier_segment(segments[0], "Cascade", "w", WORK)
        self.assertEqual(segments[1:], ["Middle", "Deep"], "badge belongs beside its ancestor, not the path end")
        self.assertNotRegex(self.screen().splitlines()[0], r"\d", "folder counts never appear in the path")
        left = "\n".join(line.split("│", 1)[0] for line in self.screen().splitlines())
        self.assertNotIn("inherited", left)
        self.keys("tR")
        self.until(lambda: self.records()[child["id"]]["tags"] == []
                   and "Cleared manual tags." in self.screen(), "only manual tags cleared")
        self.until(lambda: any("Inherited leaf" in line and line.split("│", 1)[0].rstrip().endswith("▐w▌")
                               for line in self.screen().splitlines()), "inherited list tag survives clear")
        self.assertEqual(self.screen().splitlines()[0].strip(), "Cascade w / Middle / Deep")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("w Inherited leaf")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen() and self.selected_entry("Inherited leaf")
                   and self.screen().splitlines()[0].strip() == "Cascade w / Middle / Deep",
                   "manual clear preserves inherited search and path")
        self.keys("u")
        self.until(lambda: self.records()[child["id"]]["tags"] == [self.direct_tag]
                   and any("Inherited leaf" in line and "▐d▌w▌" in line for line in self.screen().splitlines()),
                   "undo restores only the manual tag")
        self.assertEqual(self.records()[self.existing]["tags"], [])

    def test_direct_and_nested_suppliers_keep_their_own_segments_after_manual_removal(self):
        self.enable_nested()
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Cascade w", "outer supplier entered")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Cascade w / Middle", "direct supplier selected")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: self.records()[self.deep]["tags"] == [self.direct_tag]
                   and "Assigned manual tag: Direct." in self.screen(), "deep manual source tag assigned")
        self.keys("gt")
        self.until(lambda: self.records()[self.deep]["inherit_tags"] == "direct"
                   and any("Deep" in line and "▐+▌d▌w▌1" in line for line in self.screen().splitlines()),
                   "deep direct mode enabled without relaying its inherited-only tag")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Cascade w / Middle / Deep d",
                   "existing descendant inherits from each source's own manual tags")
        created = {}
        for title in ("Paired sibling", "Paired target"):
            self.keys("a")
            self.wait_text("Name")
            self.keys("d w " + title)
            self.key("enter")
            self.until(lambda: any(record["title"] == title for record in self.records().values())
                       and "Name" not in self.screen() and self.selected_entry(title)
                       and any(title in line and "▐d▌w▌" in line for line in self.screen().splitlines()),
                       title + " manual assignments rendered")
            created[title] = next(record["id"] for record in self.records().values() if record["title"] == title)
            self.assertEqual(set(self.records()[created[title]]["tags"]), {self.tag, self.direct_tag})
        self.until(lambda: self.colored_badge(self.header(), "w", WORK)
                   and self.colored_badge(self.header(), "d", DIRECT), "both suppliers show colored badges")
        segments = self.screen().splitlines()[0].strip().split(" / ")
        self.assertEqual(len(segments), 3)
        self.assert_supplier_segment(segments[0], "Cascade", "w", WORK)
        self.assertEqual(segments[1], "Middle", "an ineligible middle ancestor has no badge")
        self.assert_supplier_segment(segments[2], "Deep", "d", DIRECT)
        self.assertNotRegex(self.screen().splitlines()[0], r"\d", "neither supplier contributes a header count")
        self.keys("tr")
        self.wait_text("Choose tag")
        self.keys("d")
        target = created["Paired target"]
        self.until(lambda: self.records()[target]["tags"] == [self.tag]
                   and "Removed manual tag: Direct." in self.screen(), "only direct manual assignment removed")
        self.assertEqual(self.screen().splitlines()[0].strip(), "Cascade w / Middle / Deep d")
        self.assertTrue(self.colored_badge(self.header(), "d", DIRECT), "direct inherited badge survives tr")
        self.assertTrue(self.colored_badge(self.header(), "w", WORK), "nested inherited badge survives tr")
        self.assertEqual(self.records()[self.deep]["tags"], [self.direct_tag])
        self.assertEqual(self.records()[self.folder]["tags"], [self.tag])
        self.assertEqual(set(self.records()[created["Paired sibling"]]["tags"]), {self.tag, self.direct_tag})
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("d w Paired target")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen() and self.selected_entry("Paired target")
                   and self.screen().splitlines()[0].strip() == "Cascade w / Middle / Deep d",
                   "shared manual removal preserves both effective tag filters and source-local path tags")
        self.keys("u")
        self.until(lambda: set(self.records()[target]["tags"]) == {self.tag, self.direct_tag}
                   and self.colored_badge(self.header(), "d", DIRECT), "undo restores only the target's removed tag")
        self.assertEqual(set(self.records()[created["Paired sibling"]]["tags"]), {self.tag, self.direct_tag})
        self.assertEqual(self.records()[self.existing]["tags"], [], "source modes never rewrite descendant assignments")

    def test_source_mode_edits_and_moving_out_refresh_existing_effective_tags(self):
        self.enable_nested()
        self.keys("gt")
        self.until(lambda: "".join(cell[0] for cell in self.row()).rstrip().endswith("▐+▌w▌1"),
                   "source switched to direct")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("w Existing leaf")
        self.wait_text("No matches")
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "direct-mode search closed")
        self.keys("gT")
        self.until(lambda: "".join(cell[0] for cell in self.row()).rstrip().endswith("▐++▌w▌1"),
                   "nested mode restored")
        self.keys("tr")
        self.until(lambda: self.records()[self.folder]["tags"] == []
                   and "Removed manual tag: Work." in self.screen(), "source manual tag removed")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("w Existing leaf")
        self.wait_text("No matches")
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "removed-source search closed")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: self.records()[self.folder]["tags"] == [self.direct_tag]
                   and "Assigned manual tag: Direct." in self.screen(), "replacement source tag rendered")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("d Existing leaf")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen()
                   and "Existing leaf detail sentinel" in self.screen()
                   and self.screen().splitlines()[0].strip() == "Cascade d / Middle / Deep",
                   "source edits immediately update existing descendant search and path")
        self.assertEqual(self.records()[self.existing]["tags"], [])
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("w")
        self.until(lambda: self.records()[self.existing]["tags"] == [self.tag]
                   and "Assigned manual tag: Work." in self.screen(), "independent descendant tag assigned")
        self.keys("x")
        self.wait_text("Cut 1 entry")
        for path in ("Cascade d / Middle", "Cascade d", "/"):
            self.keys("h")
            self.until(lambda: self.screen().splitlines()[0].strip().split("  ", 1)[0] == path,
                       "move-out navigation " + path)
        self.keys("pp")
        self.until(lambda: self.records()[self.existing]["parent"] is None
                   and "Existing leaf detail sentinel" in self.screen()
                   and "Direct (inherited)" not in self.screen(),
                   "moving out removes inherited tags from the visible detail")
        self.assertEqual(self.records()[self.existing]["tags"], [self.tag])
        self.assertEqual(self.screen().splitlines()[0].strip(), "/")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("d Existing leaf")
        self.wait_text("No matches")
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "move-out search closed")
        self.keys("u")
        self.until(lambda: self.records()[self.existing]["parent"] == self.deep
                   and self.screen().splitlines()[0].strip() == "Cascade d / Middle / Deep"
                   and "Direct (inherited)" in self.screen(),
                   "undo move reveals the restored bookmark and its derived tags")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("d Existing leaf")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen()
                   and "Existing leaf detail sentinel" in self.screen()
                   and "Direct (inherited)" in self.screen()
                   and self.screen().splitlines()[0].strip() == "Cascade d / Middle / Deep",
                   "undo move restores ancestry and effective path without retagging")
        self.assertEqual(self.records()[self.existing]["tags"], [self.tag])


class ReversedNestedInheritanceUITests(NestedInheritanceUITests):
    reversed_selection = True


if __name__ == "__main__":
    unittest.main()
