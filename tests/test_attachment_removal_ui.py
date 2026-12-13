"""Opt-in native numbered removal, immediate single removal and undo/redo."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import unittest

from PIL import Image

from byazi import backend
from test_open_ui import OpenMenuHarness


class RemovalHarness(OpenMenuHarness):
    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def files(self):
        return {str(path.relative_to(self.attachments)): path.read_bytes()
                for path in self.attachments.rglob("*") if path.is_file()}

    def assert_displayed(self, names):
        self.until(lambda: all(re.search(rf"\b{number}\. [^\n]*{re.escape(name)}", self.screen())
                               for number, name in enumerate(names, 1)), "renumbered attachment preview")

    def wait_removed(self, names):
        self.until(lambda: self.committed() and all(not (self.attachments / name).exists() for name in names)
                   and all(item["name"] not in names for item in self.record()["attachments"]),
                   "attachment removal committed")


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native removal tests are opt-in")
class AttachmentRemovalUITests(RemovalHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.request("attachments-begin", id=self.identifier, session="remove-seed-files")
        (self.attachments / "notes.txt").write_bytes(b"second file")
        self.request("attachments-end", id=self.identifier, session="remove-seed-files")
        self.request("attachments-begin", id=self.identifier, session="remove-seed-image")
        Image.new("RGB", (48, 32), "#6eaadd").save(self.attachments / "photo.png")
        (self.attachments / "project").mkdir()
        (self.attachments / "project/child.txt").write_bytes(b"nested bytes")
        self.lock = ".~lock.черновик.docx#"
        (self.attachments / self.lock).write_bytes(b"editor owner")
        self.request("attachments-end", id=self.identifier, session="remove-seed-image")
        self.other = self.request("create", title="Zulu untouched")["focus"]
        state = self.request("attachments-begin", id=self.other, session="remove-other")
        self.other_directory = Path(next(item for item in state["bookmarks"] if item["id"] == self.other)["attachment_dir"])
        (self.other_directory / "untouched.txt").write_bytes(b"other bookmark")
        self.request("attachments-end", id=self.other, session="remove-other")

    def test_numbered_removal_all_visible_attachments_selection_scope_and_undo(self):
        names = ["photo.png", "report.txt", "notes.txt", "project"]
        self.assert_displayed(names)
        original = self.files()
        identities = {item["name"]: item["number"] for item in self.record()["attachments"]}
        history = (self.root / ".history/state.json").read_bytes()
        self.clipboard(b"do not change clipboard")
        self.keys("gd")
        self.wait_text("Remove attachment")
        picker = self.screen().split("Remove attachment", 1)[1]
        for number, name in enumerate(names, 1):
            self.assertRegex(picker, rf"\b{number}\b[^\n]*{re.escape(name)}")
        self.assertIn("All attachments", picker)
        self.assertNotIn(self.lock, picker)
        self.key("escape")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual(self.files(), original)

        self.keys("gd1")
        self.wait_removed(["photo.png"])
        self.assert_displayed(["report.txt", "notes.txt", "project"])
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "image removal undone")
        self.assert_displayed(names)
        self.keys("gd2")
        self.wait_removed(["report.txt"])
        self.assertIn("photo.png", self.files())
        self.assertIn("notes.txt", self.files())
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "file removal undone")
        self.assert_displayed(names)

        self.key("ctrl+a")
        self.keys("gdA")
        self.wait_removed(names)
        self.wait_text("No files")
        self.assertEqual(self.files(), {self.lock: b"editor owner"})
        self.assertEqual((self.other_directory / "untouched.txt").read_bytes(), b"other bookmark")
        self.assertEqual(self.read_clipboard(), b"do not change clipboard")
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "all attachments restored by one undo")
        self.assertEqual({item["name"]: item["number"] for item in self.record()["attachments"]}, identities)
        self.assert_displayed(names)
        self.keys("U")
        self.wait_removed(names)
        self.assertEqual(self.files(), {self.lock: b"editor owner"})


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native single-removal tests are opt-in")
class SingleAttachmentRemovalUITests(RemovalHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.request("attachments-begin", id=self.identifier, session="remove-single")
        self.remaining = self.attachments / "only — заметки.txt"
        self.remaining.write_bytes(b"sole attachment")
        (self.attachments / ".lock").write_bytes(b"editor owner")
        (self.attachments / "report.txt").unlink()
        self.request("attachments-end", id=self.identifier, session="remove-single")
        self.other = self.request("create", title="Zulu untouched")["focus"]

    def test_single_and_empty_gdA_do_not_fall_through_to_root_selection(self):
        original = self.files()
        self.assertNotEqual(next(item["number"] for item in self.record()["attachments"]
                                 if item["name"] == self.remaining.name), 1)
        for shortcut in ("gd", "gdA"):
            history = json.loads((self.root / ".history/state.json").read_bytes())
            self.keys(shortcut)
            self.wait_removed([self.remaining.name])
            self.wait_text("No files")
            self.assertNotIn("Remove attachment", self.screen())
            after = json.loads((self.root / ".history/state.json").read_bytes())
            self.assertEqual(len(after["undo"]), len(history["undo"]) + 1)
            self.assertEqual(self.files(), {".lock": b"editor owner"})
            self.keys("u")
            self.until(lambda: self.files() == original and self.committed(), "single removal undone")
            self.keys("U")
            self.wait_removed([self.remaining.name])
            empty_history = (self.root / ".history/state.json").read_bytes()
            self.keys("gdA")
            self.wait_text("This bookmark has no attachments.")
            self.assertEqual((self.root / ".history/state.json").read_bytes(), empty_history)
            self.keys("d")
            self.wait_text("Delete selected entries?")
            self.assertIn("Delete 1 entry/entries", self.screen())
            self.key("escape")
            self.until(lambda: "Delete selected entries?" not in self.screen(), "bookmark deletion cancelled")
            self.keys("A")
            self.keys("d")
            self.wait_text("Delete selected entries?")
            self.assertIn("Delete 2 entry/entries", self.screen(), "root A still selects bookmarks normally")
            self.key("escape")
            self.until(lambda: "Delete selected entries?" not in self.screen(), "selection deletion cancelled")
            self.key("escape")
            self.keys("u")
            self.until(lambda: self.files() == original and self.committed(), "single removal restored again")


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native multi-digit removal tests are opt-in")
class NumberedAttachmentRemovalUITests(RemovalHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.request("attachments-begin", id=self.identifier, session="remove-twelve")
        for number in range(2, 13):
            (self.attachments / f"attachment-{number:02d}.txt").write_bytes(str(number).encode())
        self.request("attachments-end", id=self.identifier, session="remove-twelve")

    def test_ambiguous_prefix_cancellation_multi_digit_and_all(self):
        original = self.files()
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("gd1")
        self.wait_text("Enter to remove")
        self.assertEqual(self.files(), original)
        self.key("backspace")
        self.wait_text("All attachments")
        self.key("escape")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.keys("gd10")
        self.wait_removed(["attachment-10.txt"])
        self.assertIn("report.txt", self.files())
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "multi-digit removal undone")
        self.keys("gd1")
        self.wait_text("Enter to remove")
        self.key("enter")
        self.wait_removed(["report.txt"])
        self.assertIn("attachment-10.txt", self.files())
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "shorter number removal undone")
        self.keys("gdA")
        self.wait_removed(list(original))
        self.keys("u")
        self.until(lambda: self.files() == original and self.committed(), "all twelve restored by one undo")


if __name__ == "__main__":
    unittest.main()
