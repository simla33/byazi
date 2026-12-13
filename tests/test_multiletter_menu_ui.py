"""Opt-in native tag chords, shared prefixes, and shortcut editing."""
from __future__ import annotations

import json
import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native multi-key menu tests are opt-in")
class MultiLetterMenuUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.tag_ids = {}
        for name, key, color in (("Art", "a", "#74CEA3"), ("AI", "ai", "#2266AA"),
                                 ("Extended AI", "ai2", "#B391E3"),
                                 ("Tools", "tools", "#FFB86C"), ("Solo", "v", "#B0429A")):
            state = backend.dispatch({"action": "tag-add", "name": name, "key": key, "color": color},
                                     self.root, self.view)
            self.tag_ids[key] = next(tag["id"] for tag in state["tags"] if tag["key"] == key)

    def definitions(self):
        return json.loads((self.root / "library.json").read_bytes())["tags"]

    def assign(self, shortcut, name, *, confirm=False):
        self.keys("tg")
        self.wait_text("Choose tag")
        self.keys(shortcut)
        if confirm:
            self.key("enter")
        self.until(lambda: self.tag_ids[shortcut] in self.record()["tags"]
                   and f"Assigned manual tag: {name}." in self.screen()
                   and "Choose tag" not in self.screen(), f"assigned {shortcut}")

    def remove_sole_tag(self, name):
        self.keys("tr")
        self.until(lambda: not self.record()["tags"]
                   and f"Removed manual tag: {name}." in self.screen(), f"removed {name}")

    def test_prefix_chords_confirm_shorter_keys_and_restore_root_controls(self):
        for shortcut, name, confirm in (("a", "Art", True), ("ai", "AI", True),
                                         ("ai2", "Extended AI", False), ("tools", "Tools", False),
                                         ("v", "Solo", False)):
            with self.subTest(shortcut=shortcut):
                self.assign(shortcut, name, confirm=confirm)
                self.assertEqual(self.record()["tags"], [self.tag_ids[shortcut]])
                self.remove_sole_tag(name)

        metadata = (self.root / "library.json").read_bytes()
        self.keys("tg")
        self.wait_text("Choose tag")
        rows = screen_cells(self.remote("get-text", "--ansi"))
        row = next(row for row in rows if "Extended AI" in "".join(cell[0] for cell in row))
        text = "".join(cell[0] for cell in row)
        start = text.index("ai2")
        self.assertTrue(all(cell[2] == (179, 145, 227) for cell in row[start:start + 3]))
        self.keys("a")
        self.key("escape")
        self.until(lambda: "Choose tag" not in self.screen(), "cancelled incomplete tag chord")
        self.keys("a")
        self.wait_text("Name —")
        self.key("escape")
        self.key("escape")
        self.until(lambda: "Name —" not in self.screen(), "root creation cancelled")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)

    def test_native_creation_and_edit_preserve_assignment_identity(self):
        self.keys("ta")
        self.wait_text("Tag shortcut")
        self.keys("sd")
        self.key("enter")
        self.wait_text("Tag name")
        self.keys("Stable diffusion")
        self.key("enter")
        self.wait_text("Created tag: Stable diffusion.")
        tag = next(tag for tag in self.definitions() if tag["key"] == "sd")
        self.tag_ids["sd"] = tag["id"]
        self.assign("sd", "Stable diffusion")

        self.keys("te")
        self.wait_text("Choose tag")
        self.keys("sd")
        self.wait_text("Tag color")
        self.key("enter")
        self.wait_text("Tag name")
        self.key("enter")
        self.wait_text("Tag shortcut")
        self.key("end")
        for _ in "sd":
            self.key("backspace")
        self.keys("stable")
        self.key("enter")
        self.until(lambda: any("stable" in row.split("│", 1)[0] and "Target" in row.split("│", 1)[0]
                               for row in self.screen().splitlines())
                   and "Tag shortcut" not in self.screen(), "edited full shortcut displayed in manager")
        edited = next(item for item in self.definitions() if item["id"] == tag["id"])
        self.assertEqual(edited["key"], "stable")
        self.assertEqual(edited["name"], tag["name"])
        self.assertEqual(edited["color"], tag["color"])
        self.assertEqual(self.record()["tags"], [tag["id"]])
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("stable")
        self.wait_text("1 result")
        self.assertIn("Target", self.screen().split("Search bookmarks", 1)[1])


if __name__ == "__main__":
    unittest.main()
