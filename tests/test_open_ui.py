"""Opt-in native proof that the open menu reaches each real action."""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import sys
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native open-menu tests are opt-in")
class OpenMenuUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.link = "https://example.test/open-from-menu"
        backend.dispatch({"action": "set", "ids": [self.identifier], "field": "link", "value": self.link},
                         self.root, self.view)
        self.browser_marker = self.base / "browser-url.txt"
        self.editor_marker = self.base / "editor-target.txt"
        self.executables = self.base / "bin"
        self.executables.mkdir()
        browser = self.executables / "xdg-open"
        browser.write_text(
            f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
            f"Path({str(self.browser_marker)!r}).write_text(sys.argv[1], encoding='utf-8')\n", encoding="utf-8")
        browser.chmod(0o700)
        self.editor = self.base / "editor.py"
        self.editor.write_text(
            "import sys\nfrom pathlib import Path\n"
            f"Path({str(self.editor_marker)!r}).write_text(sys.argv[1], encoding='utf-8')\n"
            "Path(sys.argv[1]).write_text('Opened from menu', encoding='utf-8')\n", encoding="utf-8")

    def spawn(self, command, **kwargs):
        self.env.update(PATH=str(self.executables) + os.pathsep + os.environ["PATH"],
                        VISUAL=shlex.join([sys.executable, str(self.editor)]))
        return super().spawn(command, **kwargs)

    def test_open_menu_cancel_attachments_description_and_link(self):
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("o")
        self.until(lambda: all(label in self.screen() for label in ("Attachments", "Description", "Link")),
                   "open menu choices")
        self.key("escape")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertFalse(self.browser_marker.exists())
        self.assertFalse(self.editor_marker.exists())

        self.keys("O")
        self.until(self.browser_marker.exists, "direct uppercase O link opener")
        self.assertEqual(self.browser_marker.read_text(encoding="utf-8"), self.link)
        self.assertFalse(self.editor_marker.exists())
        self.assertEqual(self.record()["description"], "Original")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.browser_marker.unlink()

        self.keys("oa")
        self.wait_text("Target's attachments")
        self.wait_text("report.txt")
        self.keys("q")
        self.until(lambda: self.committed() and self.screen().startswith("byazi"), "attachment menu return")

        self.keys("od")
        self.until(lambda: self.record()["description"] == "Opened from menu", "description editor from menu")
        self.assertTrue(self.editor_marker.read_text(encoding="utf-8").endswith("description-edit.txt"))
        self.keys("u")
        self.until(lambda: self.record()["description"] == "Original", "description undo")
        self.keys("ol")
        self.until(self.browser_marker.exists, "link opener from menu")
        self.assertEqual(self.browser_marker.read_text(encoding="utf-8"), self.link)


if __name__ == "__main__":
    unittest.main()
