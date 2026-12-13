"""Opt-in native proof of dynamic folder inheritance and independent manual tags."""
from __future__ import annotations

import json
import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


FOLDER_ICON = "\ue5ff"
ENABLED_COLOR = (166, 227, 161)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native folder-inheritance tests are opt-in")
class FolderInheritanceUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Inbox"
    reversed_selection = False

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(dict(action=action, **fields), self.root, self.view)
        self.folder = request("create", title="Inbox/")["focus"]
        self.existing = request("create", title="Existing", parent=self.folder)["focus"]
        self.nested = request("create", title="Nested/", parent=self.folder)["focus"]
        self.tags = {}
        for name, key, color in (("Docs", "d", "#2266AA"), ("Other", "o", "#74CEA3")):
            state = request("tag-add", name=name, key=key, color=color)
            self.tags[key] = next(tag["id"] for tag in state["tags"] if tag["key"] == key)
        request("tag-assign", ids=[self.folder], tag=self.tags["d"])
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {fg = "#dce4ee", bg = "#284263", reversed = '
            + str(self.reversed_selection).lower() + '}\n', encoding="utf-8")

    def records(self):
        return {record["id"]: record for record in json.loads((self.root / "library.json").read_bytes())["bookmarks"]}

    def header(self):
        return screen_cells(self.remote("get-text", "--ansi"))[0]

    def inherited_header(self):
        row = self.header()
        return any(cell[0] == "d" and (34, 102, 170) in cell[1:] for cell in row)

    def folder_icon(self, search=False):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if search:
                if not text.strip().startswith("│") or "Search >" in text:
                    continue
            else:
                text = text.split("│", 1)[0]
            if "Inbox" in text and FOLDER_ICON in text:
                return row[text.index(FOLDER_ICON)]
        return None

    def selected_icon_style(self):
        foreground, background = (220, 228, 238), (40, 66, 99)
        return (background, foreground) if self.reversed_selection else (foreground, background)

    def selected_entry(self, title):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row).split("│", 1)[0]
            if title in text and row[text.index(title)][1:] == self.selected_icon_style():
                return True
        return False

    def enable(self):
        self.keys("gg")
        self.keys("g")
        self.wait_text("Enable tag inheritance")
        self.keys("t")
        self.until(lambda: self.records()[self.folder].get("inherit_tags") == "direct", "direct inheritance enabled")
        self.until(lambda: any("Inbox" in line and line.split("│", 1)[0].rstrip().endswith("▐+▌d▌2")
                               for line in self.screen().splitlines()), "marker and tags adjoin the theme-colored count")
        self.until(lambda: (icon := self.folder_icon()) and icon[1:] == self.selected_icon_style(),
                   "enabled folder uses normal selection colors")
        row = next(line.split("│", 1)[0] for line in self.screen().splitlines() if "Inbox" in line)
        self.assertIn(FOLDER_ICON + " Inbox", row, "inheritance must not add text before the folder title")
        self.assertLess(row.index("+"), row.rindex("d"), "inheritance tile precedes tags")
        self.assertLess(row.rindex("d"), row.index("2"), "count follows tags")
        cells = next(cells for cells in screen_cells(self.remote("get-text", "--ansi"))
                     if "Inbox" in "".join(cell[0] for cell in cells))
        self.assertIn(ENABLED_COLOR, next(cell[1:] for cell in cells if cell[0] == "+"))

    def test_gt_creation_and_cut_paste_keep_child_tags_independent(self):
        self.enable()
        self.assertEqual(self.records()[self.existing]["tags"], [], "enabling must not retag existing children")
        self.keys("u")
        self.until(lambda: self.records()[self.folder].get("inherit_tags") == "off"
                   and not any("Inbox" in line and "▐+▌" in line for line in self.screen().splitlines()),
                   "mode change undo is rendered")
        self.keys("U")
        self.until(lambda: self.records()[self.folder].get("inherit_tags") == "direct"
                   and any("Inbox" in line and "▐+▌d▌2" in line for line in self.screen().splitlines()),
                   "mode change redo is rendered")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d", "existing child inherits immediately")
        self.keys("a")
        self.wait_text("Name")
        self.keys("o Added")
        self.key("enter")
        self.until(lambda: any(record["title"] == "Added" for record in self.records().values())
                   and "Name" not in self.screen()
                   and self.selected_entry("Added")
                   and any("Added" in line and "▐d▌o▌" in line for line in self.screen().splitlines()),
                   "added child and effective tags rendered")
        added = next(record for record in self.records().values() if record["title"] == "Added")
        self.assertEqual(added["tags"], [self.tags["o"]], "creation stores only explicitly selected tags")
        self.until(self.inherited_header, "header shows the inherited tag")
        self.assertNotRegex(self.screen().splitlines()[0], r"\d", "folder count must not enter the path")
        self.assertNotIn("+", self.screen().splitlines()[0], "paths show tags without inheritance markers")
        self.keys("tr")
        self.until(lambda: self.records()[added["id"]]["tags"] == []
                   and any("Added" in line and line.split("│", 1)[0].rstrip().endswith("▐d▌")
                           for line in self.screen().splitlines()),
                   "single manual tag removes without offering inherited tags")
        self.assertNotIn("Choose tag", self.screen())
        self.assertTrue(self.inherited_header(), "manual removal preserves the inherited path tag")
        self.assertEqual(self.records()[self.folder]["tags"], [self.tags["d"]])

        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("Target")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: self.screen().splitlines()[0].strip() == "/", "search reveals root bookmark")
        self.wait_text("Original")
        metadata = (self.root / "library.json").read_bytes()
        self.keys("g")
        self.wait_text("Actions")
        self.assertNotIn("Enable tag inheritance", self.screen(), "gt must not be offered for bookmarks")
        self.assertNotIn("Disable tag inheritance", self.screen(), "gt must not be offered for bookmarks")
        self.keys("t")
        self.until(lambda: "Actions" not in self.screen(), "unavailable action cancels")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("o")
        self.until(lambda: self.record()["tags"] == [self.tags["o"]]
                   and "Assigned manual tag: Other." in self.screen(), "root bookmark manual tag rendered")
        self.keys("x")
        self.wait_text("Cut 1 entry")
        self.keys("ggl")
        self.until(lambda: self.screen().splitlines()[0].startswith("Inbox"), "cut bookmark destination")
        self.keys("pp")
        self.until(lambda: self.record()["parent"] == self.folder and self.record()["tags"] == [self.tags["o"]],
                   "cut/paste preserves manual tags without copying the destination tag")
        self.wait_text("Original")
        self.until(self.inherited_header, "pasted bookmark is selected and its inherited tag is rendered")
        self.keys("x")
        self.wait_text("Cut 1 entry")
        self.keys("h")
        self.until(self.bookmark_root_visible, "move-out destination")
        self.keys("pp")
        self.until(lambda: self.record()["parent"] is None and self.record()["tags"] == [self.tags["o"]]
                   and "Original" in self.screen() and "Docs (inherited)" not in self.screen(),
                   "moving out drops only the dynamic tag")
        self.keys("ggg")
        self.wait_text("Disable tag inheritance")
        self.keys("t")
        self.until(lambda: self.records()[self.folder].get("inherit_tags") == "off"
                   and not any("Inbox" in line and "▐+▌" in line for line in self.screen().splitlines()),
                   "direct inheritance toggled off visibly")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox", "disabled folder entered")
        self.keys("a")
        self.wait_text("Name")
        self.keys("After disabling")
        self.key("enter")
        self.until(lambda: any(record["title"] == "After disabling" for record in self.records().values())
                   and "Name" not in self.screen()
                   and self.selected_entry("After disabling"),
                   "child created with inheritance disabled")
        child = next(record for record in self.records().values() if record["title"] == "After disabling")
        self.assertEqual(child["tags"], [])

    def test_search_omits_counts_and_keeps_selected_folder_icon_colors(self):
        self.enable()
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("Inbox")
                self.wait_text("1 result")
                self.until(lambda: (icon := self.folder_icon(search=True)) and icon[1:] == self.selected_icon_style(),
                           "selected search folder uses normal selection colors")
                row = next(row for row in screen_cells(self.remote("get-text", "--ansi"))
                           if "Inbox" in (text := "".join(cell[0] for cell in row))
                           and text.strip().startswith("│") and FOLDER_ICON in text)
                text = "".join(cell[0] for cell in row)
                self.assertLess(text.index("d"), text.index(FOLDER_ICON))
                self.assertLess(text.index(FOLDER_ICON), text.index("Inbox"))
                self.assertNotRegex(text, r"\d", "search omits folder counts")
                self.assertNotIn("+", text, "search omits direct inheritance markers")
                self.assertIn((34, 102, 170), next(cell[1:] for cell in row if cell[0] == "d"))
                self.key("tab")
                self.until(lambda: any("Inbox" in line and line.rstrip(" │").endswith("/")
                                       for line in self.screen().splitlines()),
                           "containing-folder hint remains visible beside tags")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker closed")

    def test_dynamic_folder_headers_omit_counts_and_root_keeps_its_slash(self):
        self.enable()
        self.keys("j")
        self.until(lambda: (icon := self.folder_icon()) and icon[1] == ENABLED_COLOR,
                   "inactive folder keeps enabled color")
        row = next(line.split("│", 1)[0] for line in self.screen().splitlines() if "Inbox" in line)
        self.assertLess(row.rindex("d"), row.index("2"), "inactive folder count follows tags")
        cells = next(cells for cells in screen_cells(self.remote("get-text", "--ansi"))
                     if FOLDER_ICON + " Inbox" in "".join(cell[0] for cell in cells))
        count_color = next(cell[1] for cell in cells if cell[0] == "2")
        path_color = next(cell[1] for cell in self.header() if cell[0] == "/")
        self.assertEqual(count_color, path_color, "count retains the original cwd-theme foreground")
        self.keys("ggl")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d",
                   "folder header displays a dynamic tag without its child count")
        self.keys("ggl")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d / Nested",
                   "existing empty child inherits without a stored assignment")
        self.keys("h")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d",
                   "folder header remains count-free")
        self.keys("h")
        self.until(lambda: self.screen().splitlines()[0].strip() == "/", "root has no marker")

    def test_inherited_only_folder_warns_and_later_manual_tags_supply_children(self):
        self.enable()
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d", "parent entered")
        self.keys("gggt")
        self.until(lambda: self.records()[self.nested].get("inherit_tags") == "direct", "empty child enabled")
        self.until(lambda: any("Nested" in line and "▐+▌d▌0" in line
                               for line in self.screen().splitlines()), "inherited tag adjoins the marker and count")
        self.wait_text("No manual folder tags assigned.")
        row = next(line.split("│", 1)[0] for line in self.screen().splitlines() if "Nested" in line)
        self.assertIn("▐+▌d▌0", row, "effective tags do not count as a folder's own supply")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d / Nested",
                   "empty inherited folder header has no entry count")
        self.keys("a")
        self.wait_text("Name")
        self.keys("Inherited after source edit")
        self.key("enter")
        self.until(lambda: any(record["title"] == "Inherited after source edit" and record["tags"] == []
                               for record in self.records().values())
                   and "Name" not in self.screen() and self.selected_entry("Inherited after source edit")
                   and self.screen().splitlines()[0].strip() == "Inbox / Nested",
                   "an enabled inherited-only folder never relays its parent's direct tag")
        self.wait_text("No tags")
        self.keys("h")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d", "return to parent")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: self.records()[self.nested]["tags"] == [self.tags["d"]]
                   and "Assigned manual tag: Docs." in self.screen(), "inherited-only tag explicitly assigned to folder")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox / Nested d"
                   and "Docs (inherited)" in self.screen(),
                   "source assignment immediately supplies its existing child without copying tags")
        child = next(record for record in self.records().values() if record["title"] == "Inherited after source edit")
        self.assertEqual(child["tags"], [])
        self.assertNotRegex(self.screen().splitlines()[0], r"\d", "header omits the supplier's child count")
        self.keys("h")
        self.until(lambda: self.inherited_header() and " / Nested" not in self.screen().splitlines()[0],
                   "hovered tagged folder shows the parent's contextual badge")
        self.keys("gt")
        self.until(lambda: self.records()[self.nested].get("inherit_tags") == "off"
                   and not any("Nested" in line and "▐+▌" in line for line in self.screen().splitlines()),
                   "child inheritance disabled visibly")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox / Nested",
                   "disabled child has no inheritance marker")

    def test_empty_folder_dynamic_badges_and_explicit_manual_tag_survive_move_out(self):
        self.enable()
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Inbox d", "parent entered")
        self.keys("a")
        self.wait_text("Name")
        self.keys("Fresh/")
        self.key("enter")
        self.until(lambda: any(record["title"] == "Fresh" and record["parent"] == self.folder
                               for record in self.records().values()) and self.selected_entry("Fresh"),
                   "new child folder saved and selected")
        child = next(record for record in self.records().values() if record["title"] == "Fresh")
        self.assertEqual(child["kind"], "folder")
        self.assertEqual(child["tags"], [], "folder inherits dynamically without a canonical assignment")
        self.assertEqual(self.records()[self.existing]["tags"], [], "existing manual assignments stay untouched")
        self.assertEqual(self.records()[self.nested]["tags"], [], "existing folder assignments stay untouched")
        self.until(self.inherited_header, "selected inherited folder supplies contextual header badges")
        self.assertNotRegex(self.screen().splitlines()[0], r"\d", "hovered folder header is count-free")
        self.keys("l")
        self.until(lambda: self.inherited_header() and self.screen().splitlines()[0].strip().endswith(" / Fresh"),
                   "empty current folder retains the supplier's badges before its own segment")
        header = self.screen().splitlines()[0]
        self.assertEqual(header.strip(), "Inbox d / Fresh", "inherited path tag has compact margins and no marker")
        self.assertNotRegex(header, r"\d", "empty current folder header is count-free")
        self.keys("h")
        self.until(lambda: self.inherited_header() and " / Fresh" not in self.screen().splitlines()[0],
                   "return selects the inherited folder again")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: self.records()[child["id"]]["tags"] == [self.tags["d"]]
                   and "Assigned manual tag: Docs." in self.screen(), "inherited-only folder tag becomes manual")
        self.keys("tr")
        self.until(lambda: self.records()[child["id"]]["tags"] == [] and self.inherited_header()
                   and "Removed manual tag: Docs." in self.screen(),
                   "manual removal leaves the folder's dynamic badge")
        self.assertEqual(self.records()[self.folder]["tags"], [self.tags["d"]])
        self.keys("u")
        self.until(lambda: self.records()[child["id"]]["tags"] == [self.tags["d"]] and self.inherited_header(),
                   "undo restores only the manual assignment while the contextual badge stays")
        self.keys("x")
        self.wait_text("Cut 1 entry")
        self.keys("h")
        self.until(self.bookmark_root_visible, "manual folder move-out destination")
        self.keys("pp")
        self.until(lambda: self.records()[child["id"]]["parent"] is None and self.selected_entry("Fresh"),
                   "explicitly assigned inherited tag survives moving its folder out")
        self.assertEqual(self.records()[child["id"]]["tags"], [self.tags["d"]])
        self.assertFalse(self.inherited_header(), "root has no inherited source for the manual tag")
        self.keys("l")
        self.until(lambda: self.screen().splitlines()[0].strip() == "Fresh",
                   "moved empty folder keeps its manual tag without inventing a source badge")


class ReversedFolderInheritanceUITests(FolderInheritanceUITests):
    reversed_selection = True


if __name__ == "__main__":
    unittest.main()
