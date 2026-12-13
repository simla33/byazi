"""Opt-in native proof of tag tooltip colors and assignment behavior."""
from __future__ import annotations

import json
import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native tag tests are opt-in")
class TagUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.tags = {}
        for name, key, color in (("Blue", "b", "#2266AA"), ("Magenta", "m", "#B0429A"),
                                 ("Assigned", "a", "#55BB22")):
            state = backend.dispatch({"action": "tag-add", "name": name, "key": key, "color": color},
                                     self.root, self.view)
            self.tags[name] = next(tag for tag in state["tags"] if tag["name"] == name)
        backend.dispatch({"action": "tag-assign", "ids": [self.identifier], "tag": self.tags["Assigned"]["id"]},
                         self.root, self.view)

    def test_colored_tag_tooltip_selects_and_cancels_without_hex_labels(self):
        original = set(self.record()["tags"])
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("tg")
        self.wait_text("Choose tag")
        tooltip = self.screen().split("Choose tag", 1)[1]
        self.assertIn("Blue", tooltip)
        self.assertIn("Magenta", tooltip)
        self.assertNotIn("Assigned", tooltip)
        self.assertNotIn("#", tooltip)

        rows = screen_cells(self.remote("get-text", "--ansi"))
        for name in ("Blue", "Magenta"):
            tag = self.tags[name]
            row = next(row for row in rows if name in "".join(cell[0] for cell in row))
            text = "".join(cell[0] for cell in row)
            index = text.rfind(tag["key"], 0, text.index(name))
            self.assertGreaterEqual(index, 0)
            color = tuple(int(tag["color"][offset:offset + 2], 16) for offset in (1, 3, 5))
            self.assertEqual(row[index][2], color, f"{name} shortcut must show its actual tag background")

        self.key("escape")
        self.until(lambda: "Choose tag" not in self.screen(), "cancelled tag tooltip")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("b")
        assigned = original | {self.tags["Blue"]["id"]}
        self.until(lambda: set(self.record()["tags"]) == assigned and "Choose tag" not in self.screen(),
                   "assignment from colored tag tooltip")
        self.keys("u")
        self.until(lambda: set(self.record()["tags"]) == original, "tag assignment undo")
        self.keys("U")
        self.until(lambda: set(self.record()["tags"]) == assigned, "tag assignment redo")

        self.keys("tr")
        self.wait_text("Choose tag")
        tooltip = self.screen().split("Choose tag", 1)[1]
        self.assertIn("Assigned", tooltip)
        self.assertIn("Blue", tooltip)
        self.assertNotIn("Magenta", tooltip)
        self.assertNotIn("#", tooltip)
        self.key("escape")
        self.until(lambda: "Choose tag" not in self.screen(), "cancelled remove-tag tooltip")
        self.assertEqual(set(self.record()["tags"]), assigned)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native duplicate-bookmark tests are opt-in")
class DuplicateTagUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Duplicate bookmarks"

    def seed_library(self):
        self.folder = backend.dispatch({"action": "create", "title": "Duplicate bookmarks/"},
                                       self.root, self.view)["focus"]
        self.descriptions = {}
        for description in ("First duplicate entry", "Second duplicate entry"):
            identifier = backend.dispatch(
                {"action": "create", "title": "Same title", "description": description, "parent": self.folder},
                self.root, self.view)["focus"]
            self.descriptions[identifier] = description
        self.identifiers = set(self.descriptions)
        self.tags = {}
        for name, key, color in (("Common", "c", "#55BB22"), ("Blue", "b", "#2266AA"),
                                 ("Magenta", "m", "#B0429A")):
            state = backend.dispatch({"action": "tag-add", "name": name, "key": key, "color": color},
                                     self.root, self.view)
            self.tags[name] = next(tag["id"] for tag in state["tags"] if tag["name"] == name)
        backend.dispatch({"action": "tag-assign", "ids": list(self.identifiers), "tag": self.tags["Common"]},
                         self.root, self.view)

    def records(self):
        return {record["id"]: record for record in json.loads((self.root / "library.json").read_bytes())["bookmarks"]
                if record["kind"] == "bookmark"}

    def tag_sets(self):
        return {identifier: set(record["tags"]) for identifier, record in self.records().items()}

    def test_identical_bookmarks_keep_controls_after_tag_assignment_and_cancel(self):
        common, blue, magenta = (self.tags[name] for name in ("Common", "Blue", "Magenta"))
        self.keys("l")
        self.until(lambda: "Duplicate bookmarks" in self.screen().splitlines()[0], "duplicate folder entered")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("b")
        self.until(lambda: sum(blue in tags for tags in self.tag_sets().values()) == 1
                   and "Choose tag" not in self.screen(), "tag assigned to one duplicate")
        tagged = next(identifier for identifier, tags in self.tag_sets().items() if blue in tags)
        other = next(identifier for identifier in self.identifiers if identifier != tagged)
        self.assertEqual(self.tag_sets(), {tagged: {common, blue}, other: {common}})

        self.keys("j")
        self.wait_text(self.descriptions[other])
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("b")
        matching = {identifier: {common, blue} for identifier in self.identifiers}
        self.until(lambda: self.tag_sets() == matching and "Choose tag" not in self.screen(),
                   "both duplicate titles now have identical tags")

        self.key("ctrl+a")
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys("m")
        bulk = {identifier: {common, blue, magenta} for identifier in self.identifiers}
        self.until(lambda: self.tag_sets() == bulk and "Choose tag" not in self.screen(),
                   "both identical bookmarks tagged together")
        self.keys("u")
        self.until(lambda: self.tag_sets() == matching, "bulk tag assignment undo remains available")
        self.keys("U")
        self.until(lambda: self.tag_sets() == bulk, "bulk tag assignment redo remains available")

        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("tr")
        self.wait_text("Choose tag")
        self.key("escape")
        self.until(lambda: "Choose tag" not in self.screen(), "duplicate tag picker cancelled")
        self.keys("a")
        self.wait_text("Name")
        self.key("escape")
        self.key("escape")
        self.until(lambda: "Name" not in self.screen(), "normal creation shortcut remains available")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        records = self.records()
        self.assertEqual(set(records), self.identifiers)
        self.assertTrue(all(record["title"] == "Same title" and record["parent"] == self.folder
                            and record["description"] == self.descriptions[identifier]
                            for identifier, record in records.items()))


if __name__ == "__main__":
    unittest.main()
