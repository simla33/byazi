"""Opt-in native proof that preview and action numbers follow displayed order."""
from __future__ import annotations

import os
import re
import tomllib
import unittest
from urllib.parse import unquote

from PIL import Image
import tomli_w

from byazi import backend
from test_open_ui import OpenMenuHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native attachment-number tests are opt-in")
class AttachmentNumberingUITests(OpenMenuHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        request = lambda action: backend.dispatch(
            {"action": action, "id": self.identifier, "session": "numbering-seed"}, self.root, self.view)
        request("attachments-begin")
        (self.attachments / "notes.txt").write_text("Second file", encoding="utf-8")
        request("attachments-end")
        config = self.yazi_config / "yazi.toml"
        settings = tomllib.loads(config.read_text(encoding="utf-8"))
        settings["open"]["prepend_rules"].insert(0, {"url": "*.png", "use": "attachment"})
        config.write_text(tomli_w.dumps(settings), encoding="utf-8")

    def assert_preview_numbers(self, expected):
        def matches():
            screen = self.screen()
            return all(re.search(rf"\b{number}\. [^\n]*{re.escape(name)}", screen)
                       for number, name in enumerate(expected, 1))
        self.until(matches, "consecutive attachment numbers in preview order")
        screen = self.screen()
        self.assertEqual([screen.index(name) for name in expected],
                         sorted(screen.index(name) for name in expected))
        self.assertNotIn("Invalid or duplicate display number", screen)

    def test_new_image_becomes_one_and_actions_follow_the_displayed_numbers(self):
        self.assert_preview_numbers(["report.txt", "notes.txt"])
        self.keys("ga")
        self.wait_text("Target's attachments")
        image = self.attachments / "photo.png"
        Image.new("RGB", (48, 32), "#6eaadd").save(image)
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible()
                   and any(item["name"] == "photo.png" for item in self.record()["attachments"]),
                   "new image committed")
        expected = ["photo.png", "report.txt", "notes.txt"]
        self.assert_preview_numbers(expected)
        self.assertEqual([(item["name"], item["number"]) for item in self.record()["attachments"]],
                         [("report.txt", 1), ("notes.txt", 2), ("photo.png", 3)])

        for shortcut, title in (("ya", "Copy attachment"), ("oa", "Open attachment")):
            self.keys(shortcut)
            self.wait_text(title)
            picker = self.screen().split(title, 1)[1]
            positions = []
            for number, name in enumerate(expected, 1):
                match = re.search(rf"\b{number}\b[^\n]*{re.escape(name)}", picker)
                self.assertIsNotNone(match, picker)
                positions.append(match.start())
            self.assertEqual(positions, sorted(positions))
            self.key("escape")

        history = (self.root / ".history/state.json").read_bytes()
        for number, name in enumerate(expected, 1):
            path = self.attachments / name
            self.assert_attachment_opened(f"oa{number}", path)
            self.keys(f"ya{number}")
            self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip())
                       == unquote(path.as_uri()), f"display number {number} copies {name}")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.keys("u")
        self.until(lambda: self.committed() and not image.exists(), "image insertion undone")
        self.assert_preview_numbers(["report.txt", "notes.txt"])
        self.assert_attachment_opened("oa1", self.attachments / "report.txt")


if __name__ == "__main__":
    unittest.main()
