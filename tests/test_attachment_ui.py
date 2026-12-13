"""Opt-in real Yazi proof of attachment configuration inheritance."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import unittest

from test_clipboard_ui import NativeUIHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native attachment tests are opt-in")
class AttachmentUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        self.yazi_config = self.base / "normal-yazi"
        plugin = self.yazi_config / "plugins/inherited.yazi"
        plugin.mkdir(parents=True)
        helper = self.base / "native-action.py"
        helper.write_text(
            "import sys\nfrom pathlib import Path\n"
            "action, directory, value = sys.argv[1:]\n"
            "if action == 'open':\n"
            "    Path(directory).write_text(value, encoding='utf-8')\n"
            "else:\n"
            "    Path(directory, f'custom-{action}.txt').write_text(value, encoding='utf-8')\n",
            encoding="utf-8")
        self.opened = self.base / "opened.txt"
        self.outside = self.attachments.with_name(self.attachments.name + "-outside")
        self.outside.mkdir()
        (self.outside / "OUTSIDE_ONLY.txt").write_text("outside", encoding="utf-8")
        opener = shlex.join([sys.executable, str(helper), "open", str(self.opened)]) + " %s1"
        (self.yazi_config / "yazi.toml").write_text(
            '[mgr]\nratio = [1, 4, 3]\n[opener]\ninherited = [{ run = ' + json.dumps(opener) +
            ', block = true, desc = "Inherited opener" }]\n'
            '[open]\nprepend_rules = [{ url = "*.txt", use = "inherited" }]\n', encoding="utf-8")
        (self.yazi_config / "keymap.toml").write_text(
            '[[mgr.prepend_keymap]]\non = "u"\nrun = "plugin inherited u"\n'
            '[[mgr.prepend_keymap]]\non = "q"\nrun = "plugin inherited q"\n'
            '[[mgr.prepend_keymap]]\non = "Q"\nrun = "quit"\n'
            '[[mgr.prepend_keymap]]\non = "/"\nrun = "cd --interactive"\n'
            '[[mgr.prepend_keymap]]\non = "<C-t>"\nrun = "tab_create --current"\n'
            '[[mgr.prepend_keymap]]\non = "b"\nrun = "plugin inherited outside"\n', encoding="utf-8")
        (self.yazi_config / "init.lua").write_text(
            'require("inherited"):setup({ value = "configured" })\n', encoding="utf-8")
        (plugin / "main.lua").write_text(
            'local M = {}\n'
            'function M:setup(options) self.value = options.value end\n'
            'local context = ya.sync(function(state)\n'
            '    return { cwd = tostring(cx.active.current.cwd), value = state.value }\n'
            'end)\n'
            'function M:entry(job)\n'
            '    if job.args[1] == "outside" then\n'
            '        ya.emit("cd", { ' + json.dumps(str(self.outside)) + ' }); return\n'
            '    end\n'
            '    local state = context()\n'
            '    local status, err = Command(' + json.dumps(sys.executable) + ')\n'
            '        :arg { ' + json.dumps(str(helper)) + ', job.args[1], state.cwd, state.value }:status()\n'
            '    if not status or not status.success then error(err or "Native action failed") end\n'
            'end\nreturn M\n', encoding="utf-8")
        self.original_config = {path: path.read_bytes() for path in self.yazi_config.rglob("*") if path.is_file()}

    def test_native_hotkeys_plugins_init_and_opener_then_bookmark_undo(self):
        self.keys("ga")
        self.until(lambda: not self.committed() and "Target's attachments" in self.screen().splitlines()[0],
                   "normal Yazi")
        self.wait_text("report.txt")
        self.key("enter")
        self.until(self.opened.exists, "inherited opener")
        self.assertEqual(self.opened.read_text(encoding="utf-8"), str(self.attachments / "report.txt"))

        # These keys must remain native even though Byazi binds u and q itself.
        self.keys("u")
        self.wait_bytes("custom-u.txt", b"configured", committed=False)
        self.keys("q")
        self.wait_bytes("custom-q.txt", b"configured", committed=False)
        self.assertFalse(self.committed())
        self.assertIn("Target's attachments", self.screen().splitlines()[0])
        self.keys("Q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "native session committed")
        self.until(lambda: {item["name"] for item in self.record()["attachments"]}
                   == {"report.txt", "custom-u.txt", "custom-q.txt"}, "reconciled attachment list")

        self.keys("u")
        self.until(lambda: self.committed() and not (self.attachments / "custom-u.txt").exists()
                   and not (self.attachments / "custom-q.txt").exists(), "attachment session undo")
        self.wait_bytes("report.txt", b"old report")
        self.keys("U")
        self.wait_bytes("custom-u.txt", b"configured")
        self.wait_bytes("custom-q.txt", b"configured")
        for path, content in self.original_config.items():
            self.assertEqual(path.read_bytes(), content)

    def test_native_shell_interrupt_keeps_attachment_session_alive(self):
        self.keys("ga")
        self.until(lambda: not self.committed() and "Target's attachments" in self.screen().splitlines()[0],
                   "normal Yazi")
        self.wait_text("report.txt")
        header = self.screen().splitlines()[0]
        self.keys(":")
        self.wait_text("Shell")
        self.keys(shlex.join([sys.executable, "-c",
                              'import time; print("INTERRUPT_READY", flush=True); time.sleep(30)']))
        self.key("enter")
        self.wait_text("INTERRUPT_READY")
        self.key("ctrl+c")
        self.key("ctrl+d")
        self.until(lambda: self.screen().startswith(header), "native shell cancellation")
        self.keys("u")
        self.wait_bytes("custom-u.txt", b"configured", committed=False)
        self.keys("Q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "return after shell interrupt")

    def test_attachment_scope_keeps_parent_jumps_and_tabs_inside(self):
        self.keys("ga")
        self.wait_text("Target's attachments")
        header = self.screen().splitlines()[0].rstrip()
        self.assertNotIn(str(self.attachments), self.screen())
        self.assertNotIn(self.attachments.name, self.screen())
        self.keys("h")
        self.keys("u")
        self.wait_bytes("custom-u.txt", b"configured", committed=False)

        nested = self.attachments / "nested"
        nested.mkdir()
        (nested / "child.txt").write_text("nested", encoding="utf-8")
        self.wait_text("nested")
        self.keys("ggl")
        self.until(lambda: " / nested" in self.screen().splitlines()[0], "nested attachment navigation")
        self.keys("h")
        self.until(lambda: self.screen().splitlines()[0].rstrip() == header, "nested parent navigation")

        self.keys("b")
        self.wait_text("Stay inside this bookmark's attachments.")
        self.until(lambda: "report.txt" in self.screen(), "blocked plugin jump")
        self.assertNotIn("OUTSIDE_ONLY.txt", self.screen())
        self.keys("q")
        self.wait_bytes("custom-q.txt", b"configured", committed=False)
        self.assertFalse((self.outside / "custom-q.txt").exists())

        self.key("ctrl+t")
        self.until(lambda: " 2 Attachments " in self.screen(), "native tab inside attachment root")
        self.assertNotIn(self.attachments.name, self.screen())
        self.keys("Q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "return after bounded navigation")

    def test_inherited_file_search_stays_inside_attachments(self):
        if not shutil.which("fd"):
            self.skipTest("native Yazi file search requires fd")
        self.keys("ga")
        self.wait_text("Target's attachments")
        self.wait_text("report.txt")
        self.keys("s")
        self.wait_text("Search")
        self.keys("report")
        self.key("enter")
        self.until(lambda: "(search:" in self.screen().splitlines()[0] and "report.txt" in self.screen(),
                   "native attachment file search")
        self.assertNotIn(str(self.attachments), self.screen())
        self.key("escape")
        self.until(lambda: "(search:" not in self.screen().splitlines()[0], "native file search exit")
        self.keys("Q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(), "return after file search")


if __name__ == "__main__":
    unittest.main()
