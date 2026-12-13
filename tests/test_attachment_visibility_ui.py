"""Opt-in native proof that lock files stay on disk but not in attachment lists."""
from __future__ import annotations

import json
import os
import re
import shutil
import unittest
from urllib.parse import unquote

from byazi import backend
from test_open_ui import OpenMenuHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native lock-visibility tests are opt-in")
class AttachmentVisibilityUITests(OpenMenuHarness, unittest.TestCase):
    lock_names = (".lock", "session.lock", "SESSION.LCK", ".document.lock",
                  ".~lock.notes.odt#", ".#notes.txt")

    def seed_library(self):
        super().seed_library()
        preferences = self.yazi_config / "yazi.toml"
        preferences.write_text(preferences.read_text(encoding="utf-8") + "\n[mgr]\nshow_hidden = true\n",
                               encoding="utf-8")
        request = lambda action: backend.dispatch(
            {"action": action, "id": self.identifier, "session": "lock-seed"}, self.root, self.view)
        request("attachments-begin")
        for name in self.lock_names:
            (self.attachments / name).write_bytes(b"lock sentinel remains untouched")
        request("attachments-end")

    def locks_hidden(self, names=None):
        screen = self.screen()
        return all(re.search(r"(?<![\w.-])" + re.escape(name) + r"(?=\s|$)", screen) is None
                   for name in (self.lock_names if names is None else names))

    def wait_locks_hidden(self, names=None):
        self.until(lambda: "Target's attachments" in self.screen().splitlines()[0] and self.locks_hidden(names),
                   "native lock rows and cursor labels excluded")

    def assert_lock_bytes(self):
        for name in self.lock_names:
            self.assertEqual((self.attachments / name).read_bytes(), b"lock sentinel remains untouched")
        canonical = json.loads((self.root / "library.json").read_bytes())
        record = next(item for item in canonical["bookmarks"] if item["id"] == self.identifier)
        self.assertTrue(set(self.lock_names).issubset({item["name"] for item in record["attachments"]}))

    def test_lists_and_numbered_actions_hide_locks_without_deleting_them(self):
        self.wait_text("report.txt")
        self.assertTrue(self.locks_hidden())
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.assert_attachment_opened("oa", self.attachments / "report.txt")
        self.clipboard(b"before copy")
        self.keys("ya")
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip())
                   == unquote((self.attachments / "report.txt").as_uri()), "sole visible attachment copies directly")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

        self.keys("ga")
        self.wait_text("Target's attachments")
        self.wait_text("report.txt")
        self.wait_locks_hidden()
        self.assert_lock_bytes()
        self.attachment_marker.unlink()
        self.keys("gg")
        self.key("enter")
        self.until(self.attachment_marker.exists, "visible native attachment is selectable")
        self.assertEqual(json.loads(self.attachment_marker.read_text())["path"], str(self.attachments / "report.txt"))
        self.wait_locks_hidden()

        (self.attachments / ".ordinary-hidden.txt").write_text("ordinary hidden file", encoding="utf-8")
        (self.attachments / "late-created.lock").write_bytes(b"late lock")
        (self.attachments / "after.txt").write_text("normal watcher update", encoding="utf-8")
        notes = self.attachments / "notes"
        notes.mkdir()
        (notes / "nested-visible.txt").write_text("nested normal file", encoding="utf-8")
        (notes / "nested-hidden.lock").write_bytes(b"nested lock")
        (notes / "project.lock").mkdir()
        self.wait_text("after.txt")
        self.wait_text(".ordinary-hidden.txt")
        self.until(lambda: self.locks_hidden((*self.lock_names, "late-created.lock")), "new lock hidden after watcher update")

        self.keys(".")
        self.until(lambda: ".ordinary-hidden.txt" not in self.screen() and "after.txt" in self.screen(),
                   "native hidden toggle hides ordinary dotfiles")
        self.keys(".")
        self.wait_text(".ordinary-hidden.txt")
        self.wait_locks_hidden((*self.lock_names, "late-created.lock"))

        self.keys("f")
        self.wait_text("Filter")
        self.keys("report")
        self.key("enter")
        self.until(lambda: "report.txt" in self.screen() and "after.txt" not in self.screen(), "native filter retained")
        self.assertTrue(self.locks_hidden((*self.lock_names, "late-created.lock")))
        self.key("escape")
        self.wait_text("after.txt")
        self.wait_text(".ordinary-hidden.txt")

        self.keys("gg")
        self.wait_text("nested-visible.txt")
        self.until(lambda: self.locks_hidden(("nested-hidden.lock",)), "folder preview hides nested lock")
        self.keys("l")
        self.wait_text("project.lock")
        self.wait_text("nested-visible.txt")
        self.wait_locks_hidden(("nested-hidden.lock",))
        self.keys("h")
        self.wait_text("after.txt")
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "attachment listing return")
        self.assertTrue(self.locks_hidden((*self.lock_names, "late-created.lock", "nested-hidden.lock")))
        self.assert_lock_bytes()
        self.assertEqual((self.attachments / "late-created.lock").read_bytes(), b"late lock")
        self.assertEqual((notes / "nested-hidden.lock").read_bytes(), b"nested lock")

    @unittest.skipUnless(shutil.which("fd"), "native attachment search requires fd")
    def test_native_search_preserves_ordinary_hidden_results(self):
        self.keys("ga")
        self.wait_text("Target's attachments")
        notes = self.attachments / "notes"
        notes.mkdir()
        (notes / "nested-visible.txt").write_text("normal nested result", encoding="utf-8")
        (notes / ".nested-ordinary.txt").write_text("ordinary hidden result", encoding="utf-8")
        (notes / "nested-secret.lock").write_bytes(b"hidden lock result")
        self.wait_text("notes")
        self.keys("s")
        self.wait_text("Search")
        self.keys("nested")
        self.key("enter")
        self.until(lambda: "(search:" in self.screen().splitlines()[0] and "nested-visible.txt" in self.screen(),
                   "native recursive search results")
        # Native search remains untouched rather than dropping hidden query results.
        self.wait_text(".nested-ordinary.txt")
        self.wait_text("nested-secret.lock")
        self.keys(".")
        self.until(lambda: ".nested-ordinary.txt" not in self.screen() and "nested-visible.txt" in self.screen(),
                   "native search hidden result toggle")
        self.assertIn("nested-secret.lock", self.screen())
        self.keys(".")
        self.wait_text(".nested-ordinary.txt")
        self.wait_text("nested-secret.lock")
        self.key("escape")
        self.until(lambda: "(search:" not in self.screen().splitlines()[0], "native search exit")
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "attachment search return")
        self.assert_lock_bytes()
        self.assertEqual((notes / "nested-secret.lock").read_bytes(), b"hidden lock result")


if __name__ == "__main__":
    unittest.main()
