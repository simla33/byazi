"""Opt-in inherited detail labels and tag clearing on a private native surface."""
from __future__ import annotations

import json
import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native inherited-preview tests are opt-in")
class InheritedPreviewUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Inbox"
    long_name = "Long folder documentation for research notes and detailed reference material"
    colors = {"d": (34, 102, 170), "o": (116, 206, 163)}

    def seed_library(self):
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        self.tags = {}
        for name, key, color in (("Docs", "d", "#2266AA"), ("Other", "o", "#74CEA3"),
                                 (self.long_name, "l", "#FFB86C")):
            state = request("tag-add", name=name, key=key, color=color)
            self.tags[key] = next(tag["id"] for tag in state["tags"] if tag["key"] == key)
        self.folder = request("create", title="Inbox/", tags=[self.tags["d"]])["focus"]
        request("folder-inherit-tags", id=self.folder)
        self.identifier = request("create", title="Target", parent=self.folder,
                                  description="Target detail sentinel", tags=[self.tags["o"]])["focus"]
        request("tag-assign", ids=[self.folder], tag=self.tags["l"])
        self.wrapped = request("create", title="Wrapped", parent=self.folder,
                               description="Wrapped detail sentinel", tags=[self.tags["o"]])["focus"]

    def records(self):
        return {record["id"]: record for record in
                json.loads((self.root / "library.json").read_bytes())["bookmarks"]}

    def panes(self):
        pairs = [line.rsplit("│", 1) for line in self.screen().splitlines() if "│" in line]
        return "\n".join(pair[0] for pair in pairs), "\n".join(pair[1] for pair in pairs)

    def path_text(self):
        return self.screen().splitlines()[0].strip().split("  ", 1)[0].replace("▌", " ")

    def manager_row(self, title="Target"):
        return next((line for line in self.panes()[0].splitlines() if title in line), "")

    def enter_folder(self):
        self.keys("ggl")
        self.wait_text("Target detail sentinel")
        self.until(lambda: "Docs (inherited)" in self.panes()[1], "inherited detail label")

    def assert_target_badges(self):
        self.assertTrue(self.manager_row().rstrip().endswith("▐d▌l▌o▌"), self.manager_row())
        left, right = self.panes()
        self.assertNotIn("inherited", left)
        self.assertIn("Other", right)
        self.assertNotIn("Other (inherited)", right)
        self.assertEqual(right.count("Docs (inherited)"), 1)
        self.assertIn(self.long_name + " (inherited)", " ".join(right.split()),
                      "source tags assigned after creation immediately appear on existing children")
        colored = set()
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if "│" not in text:
                continue
            preview = row[text.rindex("│") + 1:]
            for key, color in self.colors.items():
                name = "Docs" if key == "d" else "Other"
                preview_text = "".join(cell[0] for cell in preview)
                if name in preview_text:
                    prefix = preview[:preview_text.index(name)]
                    if any(cell[0] == key and cell[2] == color for cell in prefix):
                        colored.add(key)
        self.assertEqual(colored, set(self.colors), "each detail tag retains its colored badge")

    def test_right_labels_and_independent_removal_leave_compact_manager_badges(self):
        self.enter_folder()
        metadata = (self.root / "library.json").read_bytes()
        parent_tags = self.records()[self.folder]["tags"]
        self.assert_target_badges()
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)

        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: set(self.records()[self.identifier]["tags"]) == {self.tags["d"], self.tags["o"]}
                   and "Assigned manual tag: Docs." in self.screen(), "inherited tag explicitly assigned")
        self.keys("tr")
        self.wait_text("Choose tag")
        self.keys("d")
        self.until(lambda: self.records()[self.identifier]["tags"] == [self.tags["o"]]
                   and "Removed manual tag: Docs." in self.screen(), "only the shared manual assignment removed")
        self.assert_target_badges()
        self.assertEqual(self.path_text(), "Inbox d l")
        self.assertEqual(self.records()[self.wrapped]["tags"], [self.tags["o"]], "sibling manual tags stay independent")
        self.assertEqual(self.records()[self.folder]["tags"], parent_tags)

    def test_disabling_parent_removes_dynamic_tags_without_changing_manual_assignments(self):
        self.enter_folder()
        before_tags = self.records()[self.identifier]["tags"]
        self.keys("h")
        self.until(self.bookmark_root_visible, "return to root")
        self.keys("g")
        self.wait_text("Disable tag inheritance")
        self.keys("t")
        self.until(lambda: self.records()[self.folder].get("inherit_tags") == "off"
                   and not any("Inbox" in line and "▐+▌" in line for line in self.screen().splitlines()),
                   "disabled parent rendered")
        self.keys("l")
        self.wait_text("Target detail sentinel")
        self.until(lambda: "Docs" not in self.panes()[1] and "inherited" not in self.panes()[1]
                   and self.manager_row().rstrip().endswith("▐o▌"),
                   "disabling the source removes dynamic tags from preview and manager")
        self.assertEqual(self.screen().splitlines()[0].strip(), "Inbox")
        self.assertEqual(self.records()[self.identifier]["tags"], before_tags)
        self.assertIn("Other", self.panes()[1])

    def test_long_inherited_name_wraps_in_narrow_private_terminal(self):
        self.enter_folder()
        self.remote("resize-os-window", "--width", "84", "--height", "38", "--unit", "cells")
        self.keys("G")
        self.wait_text("Wrapped detail sentinel")
        expected = self.long_name + " (inherited)"
        self.until(lambda: expected in " ".join(self.panes()[1].split()), "full wrapped inherited label")
        left, right = self.panes()
        self.assertNotIn(expected, right, "long label must span native rows at this width")
        self.assertNotIn("inherited", left)
        self.assertNotIn("reference material", left, "wrapped preview must stay out of manager")
        self.assertEqual(" ".join(right.split()).count(expected), 1)

    def test_tR_clears_manual_tags_without_picker_and_undo_restores_them(self):
        self.enter_folder()
        before = self.records()
        self.keys("t")
        self.wait_text("Tags")
        self.keys("R")
        self.until(lambda: self.records()[self.identifier]["tags"] == []
                   and "Cleared manual tags." in self.screen(), "manual child tags removed")
        self.until(lambda: "Docs (inherited)" in self.panes()[1] and "Other" not in self.panes()[1]
                   and self.manager_row().rstrip().endswith("▐d▌l▌"),
                   "inherited detail and manager tags survive manual clearing")
        self.assertNotIn("Choose tag", self.screen())
        self.assertEqual(self.path_text(), "Inbox d l")
        self.assertEqual(self.records()[self.folder]["tags"], before[self.folder]["tags"])
        self.assertEqual(self.records()[self.wrapped]["tags"], before[self.wrapped]["tags"])
        self.keys("h")
        self.until(self.bookmark_root_visible, "leave cleared child")
        self.keys("l")
        self.wait_text("Target detail sentinel")
        self.assertEqual(self.records()[self.identifier]["tags"], [], "navigation never materializes dynamic tags")
        self.until(lambda: "Docs (inherited)" in self.panes()[1] and "Other" not in self.panes()[1],
                   "navigation retains inheritance without restoring cleared manual tags")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("d Target")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen() and "Target detail sentinel" in self.screen()
                   and self.path_text() == "Inbox d l",
                   "cleared manual tags do not break inherited tag search or path reveal")
        self.keys("u")
        self.until(lambda: self.records()[self.identifier]["tags"] == before[self.identifier]["tags"],
                   "undo restores all child tags")
        self.until(lambda: "Docs (inherited)" in self.panes()[1]
                   and self.manager_row().rstrip().endswith("▐d▌l▌o▌"), "undo restores only the manual tag")
        self.assert_target_badges()

    def test_tR_clears_selected_entries_together_and_undo_restores_both(self):
        self.enter_folder()
        before = self.records()
        self.key("ctrl+a")
        self.keys("tR")
        self.until(lambda: all(self.records()[identifier]["tags"] == []
                               for identifier in (self.identifier, self.wrapped))
                   and "Cleared manual tags." in self.screen(), "clear selected manual entries")
        self.until(lambda: self.manager_row().rstrip().endswith("▐d▌l▌")
                   and self.manager_row("Wrapped").rstrip().endswith("▐d▌l▌"),
                   "selected entries retain their inherited manager badges")
        self.assertEqual(self.records()[self.folder]["tags"], before[self.folder]["tags"])
        self.keys("u")
        self.until(lambda: all(self.records()[identifier]["tags"] == before[identifier]["tags"]
                               for identifier in (self.identifier, self.wrapped))
                   and self.manager_row().rstrip().endswith("▐d▌l▌o▌")
                   and self.manager_row("Wrapped").rstrip().endswith("▐d▌l▌o▌"),
                   "undo selected clear restores both manual assignments visibly")


if __name__ == "__main__":
    unittest.main()
