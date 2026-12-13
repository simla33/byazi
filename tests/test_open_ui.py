"""Opt-in native proof that the open menu reaches each real action."""
from __future__ import annotations

import os
import json
import shlex
import sys
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness


class OpenMenuHarness(NativeUIHarness):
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
        self.attachment_marker = self.base / "attachment-open.json"
        attachment_opener = self.base / "attachment-opener.py"
        attachment_opener.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "marker = Path(sys.argv[1])\n"
            "temporary = marker.with_suffix('.tmp')\n"
            "temporary.write_text(json.dumps({'path': sys.argv[2], 'cwd': os.getcwd()}), encoding='utf-8')\n"
            "temporary.replace(marker)\n", encoding="utf-8")
        self.yazi_config = self.base / "normal-yazi"
        self.yazi_config.mkdir()
        opener = shlex.join([sys.executable, str(attachment_opener), str(self.attachment_marker)]) + " %s1"
        (self.yazi_config / "yazi.toml").write_text(
            '[opener]\nattachment = [{run = ' + json.dumps(opener) + ', block = true}]\n'
            '[open]\nprepend_rules = [{url = "*.txt", use = "attachment"}]\n', encoding="utf-8")

    def spawn(self, command, **kwargs):
        self.env.update(PATH=str(self.executables) + os.pathsep + os.environ["PATH"],
                        VISUAL=shlex.join([sys.executable, str(self.editor)]))
        return super().spawn(command, **kwargs)

    def assert_attachment_opened(self, shortcut, path):
        history = (self.root / ".history/state.json").read_bytes()
        metadata = (self.root / "library.json").read_bytes()
        self.attachment_marker.unlink(missing_ok=True)
        self.keys(shortcut)
        self.until(self.attachment_marker.exists, f"{shortcut} uses inherited attachment opener")
        opened = json.loads(self.attachment_marker.read_text(encoding="utf-8"))
        self.assertEqual(opened["path"], str(path))
        self.assertEqual(opened["cwd"], str(self.attachments))
        self.until(lambda: self.bookmark_root_visible() and "Open attachment" not in self.screen(),
                   "bookmark view retained after direct opening")
        self.assertNotIn("Target's attachments", self.screen())
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native open-menu tests are opt-in")
class OpenMenuUITests(OpenMenuHarness, unittest.TestCase):

    def test_open_menu_cancel_attachments_description_and_link(self):
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("o")
        self.until(lambda: all(label in self.screen() for label in ("Attachment", "Description", "Link")),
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

        self.assert_attachment_opened("oa", self.attachments / "report.txt")

        self.keys("ga")
        self.wait_text("Target's attachments")
        self.wait_text("report.txt")
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "attachment menu return")

        self.keys("od")
        self.until(lambda: self.record()["description"] == "Opened from menu", "description editor from menu")
        self.assertTrue(self.editor_marker.read_text(encoding="utf-8").endswith("description-edit.txt"))
        self.keys("u")
        self.until(lambda: self.record()["description"] == "Original", "description undo")
        self.keys("ol")
        self.until(self.browser_marker.exists, "link opener from menu")
        self.assertEqual(self.browser_marker.read_text(encoding="utf-8"), self.link)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native numbered-open tests are opt-in")
class NumberedAttachmentOpenUITests(OpenMenuHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        request = lambda action: backend.dispatch(
            {"action": action, "id": self.identifier, "session": "open-seed"}, self.root, self.view)
        request("attachments-begin")
        for number in range(2, 13):
            (self.attachments / f"attachment-{number:02d} — 'черновик'.txt").write_text(str(number))
        request("attachments-end")

    def test_numbered_hints_sparse_ids_cancellation_and_single_attachment(self):
        self.assertEqual([item["number"] for item in self.record()["attachments"]], list(range(1, 13)))
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("oa")
        self.wait_text("Open attachment")
        screen = self.screen().splitlines()
        hint = next(index for index, line in enumerate(screen) if "Open attachment" in line)
        last_hint = next(index for index, line in enumerate(screen[hint:], hint) if "attachment-12" in line)
        self.assertLessEqual(len(screen) - last_hint, 5, "number picker is anchored above the footer")
        for name in ("report.txt", "attachment-10", "attachment-12"):
            self.assertIn(name, "\n".join(screen[hint:]))
        self.key("escape")
        self.assertFalse(self.attachment_marker.exists())
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

        self.keys("oa1")
        self.wait_text("Enter to open")
        self.assertFalse(self.attachment_marker.exists())
        self.key("backspace")
        self.wait_text("attachment-12")
        self.key("escape")

        tenth = self.attachments / "attachment-10 — 'черновик'.txt"
        twelfth = self.attachments / "attachment-12 — 'черновик'.txt"
        self.assert_attachment_opened("oa10", tenth)
        self.assert_attachment_opened("oa12", twelfth)
        self.keys("oa1")
        self.wait_text("Enter to open")
        self.attachment_marker.unlink()
        self.key("enter")
        self.until(self.attachment_marker.exists, "explicit shorter attachment number opens")
        self.assertEqual(json.loads(self.attachment_marker.read_text())["path"], str(self.attachments / "report.txt"))
        self.until(lambda: self.bookmark_root_visible() and "Open attachment" not in self.screen(),
                   "bookmark view restored after shorter-number opening")

        self.keys("ga")
        self.wait_text("Target's attachments")
        for path in self.attachments.iterdir():
            if path not in (self.attachments / "report.txt", tenth, twelfth):
                path.unlink()
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "sparse stored identities ready")
        self.assertEqual([item["number"] for item in self.record()["attachments"]], [1, 10, 12])
        self.assert_attachment_opened("oa2", tenth)
        self.assert_attachment_opened("oa3", twelfth)

        self.keys("ga")
        self.wait_text("Target's attachments")
        (self.attachments / "report.txt").unlink()
        tenth.unlink()
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "sparse attachment edit return")
        self.assertEqual([item["number"] for item in self.record()["attachments"]], [12])
        self.assert_attachment_opened("oa", twelfth)

        self.keys("ga")
        self.wait_text("Target's attachments")
        twelfth.unlink()
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "empty attachment edit return")
        self.attachment_marker.unlink()
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("oa")
        self.wait_text("This bookmark has no attachments.")
        self.assertFalse(self.attachment_marker.exists())
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)


if __name__ == "__main__":
    unittest.main()
