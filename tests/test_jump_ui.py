"""Opt-in bookmark jumping in a private terminal, clipboard and zoxide directory."""
from __future__ import annotations

import os
import sys
import unittest
from urllib.parse import unquote

from byazi import backend
from test_open_ui import OpenMenuHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native bookmark-jump tests are opt-in")
class JumpUITests(OpenMenuHarness, unittest.TestCase):
    startup_text = "Target"

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        folder = request("create", title="Work/")["focus"]
        self.recent = request("create", title="Recent reference", parent=folder,
                              description="RECENT_MARKER")["focus"]
        self.linux = request("create", title="linux manual", parent=folder,
                             description="LINUX_MARKER")["focus"]
        self.cyrillic = request("create", title="Локальные заметки", parent=folder,
                                description="CYRILLIC_MARKER")["focus"]
        tag = request("tag-add", name="Live", key="l")["tags"][0]["id"]
        request("tag-assign", ids=[self.identifier], tag=tag)
        self.zoxide_data = self.base / "system-zoxide"
        self.zoxide_data.mkdir()
        self.zoxide_database = self.zoxide_data / "db.zo"
        self.zoxide_database.write_bytes(b"private system database sentinel\x00\xff")
        self.zoxide_invoked = self.base / "zoxide-was-invoked"
        executable = self.executables / "zoxide"
        executable.write_text(
            f"#!{sys.executable}\nfrom pathlib import Path\n"
            f"Path({str(self.zoxide_invoked)!r}).touch()\nraise SystemExit(78)\n", encoding="utf-8")
        executable.chmod(0o700)

    def spawn(self, command, **kwargs):
        self.env["_ZO_DATA_DIR"] = str(self.zoxide_data)
        return super().spawn(command, **kwargs)

    def setUp(self):
        super().setUp()
        self.keys("G")
        self.wait_text("Original")

    def assert_isolated(self):
        self.assertEqual(self.zoxide_database.read_bytes(), b"private system database sentinel\x00\xff")
        self.assertEqual(list(self.zoxide_data.iterdir()), [self.zoxide_database])
        self.assertFalse(self.zoxide_invoked.exists())

    def visit(self, title, marker):
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys(title)
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen() and marker in self.screen(),
                   f"selected {title}")

    def test_empty_cancelled_paste_and_attachment_copy_build_only_real_history(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("z")
        self.wait_text("No history yet. Open, edit, or copy a bookmark or folder first.")
        self.key("escape")
        self.clipboard(b"cancel this attachment")
        self.keys("pa")
        self.wait_text("Enter file name")
        self.key("escape")
        self.key("escape")
        self.until(self.committed, "cancelled attachment paste")
        self.keys("z")
        self.wait_text("No history yet. Open, edit, or copy a bookmark or folder first.")
        self.key("escape")
        self.keys("ya")
        report = self.attachments / "report.txt"
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip()) == unquote(report.as_uri()),
                   "attachment copied")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.wait_text("1 result")
        self.assertIn("Target", self.screen().split("Jump to bookmark", 1)[1])
        activity = (self.root / ".recent.json").read_bytes()
        self.keys("no-such-bookmark")
        self.wait_text("No matches")
        self.key("enter")
        self.assertIn("Jump to bookmark", self.screen())
        self.key("escape")
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assert_isolated()

    def test_frequency_global_fuzzy_jump_literal_tags_and_cyrillic(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for _ in range(3):
            self.clipboard(b"pending")
            self.keys("yt")
            self.until(lambda: self.read_clipboard() == b"Target", "copied target title")
        self.visit("Recent reference", "RECENT_MARKER")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.wait_text("2 results")
        picker = self.screen().split("Jump to bookmark", 1)[1]
        self.assertLess(picker.index("Target"), picker.index("Recent reference"))
        self.assertNotIn("Work", picker)
        self.assertNotIn("linux manual", picker)
        activity = (self.root / ".recent.json").read_bytes()
        self.key("escape")
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("rcntrf")
        self.key("enter")
        self.until(lambda: "Jump to bookmark" not in self.screen() and "RECENT_MARKER" in self.screen(),
                   "fast fuzzy jump to nested bookmark")
        self.assertEqual(self.screen().splitlines()[0].strip(), "Work")
        self.assertFalse(self.browser_marker.exists(), "jump reveals instead of launching a browser")

        self.visit("linux manual", "LINUX_MARKER")
        self.visit("Локальные заметки", "CYRILLIC_MARKER")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("l")
        self.until(lambda: "linux manual" in self.screen().split("Jump to bookmark", 1)[1],
                   "tag shortcut is literal fuzzy text in jump mode")
        self.key("escape")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("лклзм")
        self.wait_text("1 result")
        self.key("enter")
        self.until(lambda: "Jump to bookmark" not in self.screen() and "CYRILLIC_MARKER" in self.screen(),
                   "Cyrillic fuzzy jump")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assert_isolated()

    def test_compact_g_menu_root_actions_and_export_z_remain_distinct(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.clipboard(b"unchanged")
        for removed in ("p", "y", "e"):
            self.keys("g")
            self.wait_text("Actions")
            menu = self.screen().split("Actions", 1)[1]
            for label in ("Paste", "Copy", "Edit"):
                self.assertNotIn(label, menu)
            self.assertIn("Remove attachment", menu)
            self.assertIn("Attachments", menu)
            self.keys(removed)
            self.until(lambda: "Actions" not in self.screen(), "removed continuation cancels g menu")
            self.assertEqual(self.read_clipboard(), b"unchanged")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

        self.keys("yt")
        self.until(lambda: self.read_clipboard() == b"Target", "root copy menu")
        self.clipboard(b"Renamed target")
        self.keys("pt")
        self.until(lambda: self.record()["title"] == "Renamed target", "root paste menu")
        self.keys("ed")
        self.until(lambda: self.record()["description"] == "Opened from menu", "root edit menu")
        self.keys("gEz")
        self.wait_text("Export whole library + attachments as ZIP")
        self.assertNotIn("Jump to bookmark", self.screen())
        self.key("escape")
        self.key("escape")
        self.until(lambda: "Export whole library + attachments as ZIP" not in self.screen(),
                   "export prompt cancelled")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.wait_text("1 result")
        self.assertIn("Renamed target", self.screen())
        self.key("escape")
        self.assert_isolated()


if __name__ == "__main__":
    unittest.main()
