"""Opt-in native proof of tag tooltip colors and assignment behavior."""
from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
