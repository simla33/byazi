"""Opt-in Linux native clipboard tests; an authenticated private X server owns all data."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import unquote

import psutil
from PIL import Image

from byazi import backend


class NativeUIHarness:
    startup_text = "Original"
    yazi_config = None
    config_text = ""

    def setUp(self):
        for executable in ("Xvfb", "kitty", "xclip", "yazi"):
            if not shutil.which(executable):
                self.skipTest(f"requires {executable}")
        temporary = tempfile.TemporaryDirectory(prefix="byazi-clipboard-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.processes = []
        self.log = (self.base / "terminal.log").open("wb")
        self.addCleanup(self.log.close)
        self.addCleanup(self.stop_processes)
        self.root, self.view = self.base / "library", self.base / "seed-view"
        self.seed_library()
        for _ in range(100):
            number = secrets.randbelow(18000) + 10000
            socket = Path(f"/tmp/.X11-unix/X{number}")
            if not socket.exists() and not Path(f"/tmp/.X{number}-lock").exists():
                break
        else:
            self.fail("No unused private X display")
        field = lambda data: struct.pack("!H", len(data)) + data
        authority = self.base / "authority"
        authority.write_bytes(struct.pack("!H", 65535) + field(b"") + field(str(number).encode())
                              + field(b"MIT-MAGIC-COOKIE-1") + field(os.urandom(16)))
        authority.chmod(0o600)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("BOOKMARKS_", "BYAZI_", "YAZI_", "XDG_"))
                    and key not in ("WAYLAND_DISPLAY", "NO_COLOR", "VISUAL", "EDITOR", "KITTY_LISTEN_ON")}
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = self.base / key.lower()
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)
        self.env.update(DISPLAY=f":{number}", XAUTHORITY=str(authority),
                        DBUS_SESSION_BUS_ADDRESS=f"unix:path={self.base}/no-dbus",
                        LIBGL_ALWAYS_SOFTWARE="1", GALLIUM_DRIVER="llvmpipe",
                        MESA_GL_VERSION_OVERRIDE="3.3", MESA_GLSL_VERSION_OVERRIDE="330",
                        LP_NUM_THREADS="1", GALLIUM_THREAD="0", YAZI_LOG="debug",
                        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        self.spawn(["Xvfb", f":{number}", "-screen", "0", "1200x760x24", "-nolisten", "tcp", "-auth", str(authority)])
        self.until(socket.exists, "private X server")
        self.socket = f"unix:{self.base}/kitty.sock"
        config = self.base / "config.toml"
        config.write_text(self.config_text, encoding="utf-8")
        inheritance = ["--no-inherit"] if self.yazi_config is None else ["--yazi-config", str(self.yazi_config)]
        self.spawn(["kitty", "--hold", "--config", "NONE", "--listen-on", self.socket,
                    "--override", "allow_remote_control=yes", "--override", "linux_display_server=x11",
                    "--override", "shell=/bin/sh",
                    "--override", "font_family=JetBrainsMono Nerd Font", "--override", "font_size=14",
                    "--override", "initial_window_width=1200", "--override", "initial_window_height=760",
                    "--override", "background=#111820", "--override", "foreground=#dce4ee",
                    sys.executable, "-c", "from byazi.cli import main; raise SystemExit(main())",
                    "--config", str(config), "--data-dir", str(self.root), *inheritance])
        self.until(lambda: (self.base / "kitty.sock").exists(), "Kitty remote socket")
        self.wait_text(self.startup_text)

    def spawn(self, command, **kwargs):
        process = subprocess.Popen(command, env=self.env, stdout=self.log, stderr=self.log, **kwargs)
        self.processes.append(process)
        return process

    def stop_processes(self):
        children = []
        for process in self.processes:
            try:
                children.extend(psutil.Process(process.pid).children(recursive=True))
            except psutil.NoSuchProcess:
                pass
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
        for process in children:
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(children, timeout=3)
        for process in alive:
            process.kill()
        for process in self.processes:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def remote(self, *arguments):
        result = subprocess.run(["kitty", "@", "--to", self.socket, *arguments], env=self.env,
                                capture_output=True, timeout=5)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace"))
        return result.stdout.decode()

    def screen(self):
        return self.remote("get-text")

    def bookmark_root_visible(self):
        return self.screen().partition("\n")[0].split(maxsplit=1)[:1] == ["/"]

    def until(self, predicate, label):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        logs = "\n".join(path.read_text(errors="replace")[-5000:] for path in self.base.rglob("*.log"))
        screen = self.remote("get-text", "--extent", "all") if hasattr(self, "socket") and (self.base / "kitty.sock").exists() else ""
        self.fail(f"Timed out waiting for {label}\n{screen}\n{logs}")

    def wait_text(self, text):
        self.until(lambda: text in self.screen(), text)

    def keys(self, text):
        self.remote("send-text", text)

    def key(self, key):
        self.remote("send-key", key)

    def clipboard(self, data, mime="UTF8_STRING"):
        owner = self.spawn(["xclip", "-selection", "clipboard", "-t", mime, "-i", "-quiet"],
                           stdin=subprocess.PIPE)
        owner.stdin.write(data)
        owner.stdin.close()
        self.until(lambda: self.read_clipboard(mime) == data, "private clipboard")

    def read_clipboard(self, mime="UTF8_STRING"):
        return subprocess.run(["xclip", "-selection", "clipboard", "-o", "-t", mime],
                              env=self.env, capture_output=True, timeout=3).stdout

    def record(self):
        data = json.loads((self.root / "library.json").read_bytes())
        return next(item for item in data["bookmarks"] if item["id"] == self.identifier)

    def committed(self):
        return json.loads((self.root / ".history/state.json").read_bytes()).get("pending") is None

    def wait_bytes(self, name, data, committed=True):
        path = self.attachments / name
        self.until(lambda: path.exists() and path.read_bytes() == data and (not committed or self.committed()), name)

    def assert_bookmarks(self):
        self.assertTrue(self.bookmark_root_visible(), self.screen())
        self.assertEqual(self.record()["title"], "Target")

    def seed_library(self):
        state = backend.dispatch({"action": "create", "title": "Target", "description": "Original"},
                                 self.root, self.view)
        self.identifier = state["focus"]
        state = backend.dispatch({"action": "attachments-begin", "id": self.identifier, "session": "seed"},
                                 self.root, self.view)
        self.attachments = Path(state["bookmarks"][0]["attachment_dir"])
        (self.attachments / "report.txt").write_bytes(b"old report")
        backend.dispatch({"action": "attachments-end", "id": self.identifier, "session": "seed"},
                         self.root, self.view)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native clipboard tests are opt-in")
class ClipboardUITests(NativeUIHarness, unittest.TestCase):
    def test_direct_paste_preserves_bookmark_controls(self):
        source = self.base / "source"
        source.mkdir()
        (source / "report.txt").write_bytes(b"replacement")
        (source / ".hidden note.txt").write_bytes(b"hidden")
        (source / "nested").mkdir()
        (source / "nested/child.txt").write_bytes(b"child")
        self.clipboard("\r\n".join(path.as_uri() for path in sorted(source.iterdir())).encode(), "text/uri-list")
        original_number = self.record()["attachments"][0]["number"]
        self.keys("x")
        self.wait_text("Cut 1")
        self.keys("pa")
        self.wait_text("Overwrite")
        self.assert_bookmarks()
        self.keys("o")
        self.wait_bytes("report.txt", b"replacement")
        self.wait_bytes("nested/child.txt", b"child")
        self.wait_bytes(".hidden note.txt", b"hidden")
        self.assert_bookmarks()
        report = next(item for item in self.record()["attachments"] if item["name"] == "report.txt")
        self.assertEqual(report["number"], original_number)
        self.keys("u")
        self.wait_bytes("report.txt", b"old report")
        self.assertFalse((self.attachments / "nested").exists())
        self.keys("U")
        self.wait_bytes("report.txt", b"replacement")

        # Cancelling a text filename prompt must finish a no-op transaction.
        self.clipboard(b"clipboard text")
        history = (self.root / ".history/state.json").read_bytes()
        self.keys("pa")
        self.wait_text("Enter file name")
        self.assert_bookmarks()
        self.key("escape")
        self.key("escape")
        self.until(self.committed, "cancelled paste transaction")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.keys("pa")
        self.wait_text("Enter file name")
        self.keys("note.txt")
        self.key("enter")
        self.wait_bytes("note.txt", b"clipboard text")
        self.assert_bookmarks()

        image = io.BytesIO()
        Image.new("RGB", (3, 3), "red").save(image, "PNG")
        self.clipboard(image.getvalue(), "image/png")
        self.keys("pa")
        self.until(lambda: any(path.suffix == ".png" for path in self.attachments.iterdir()) and self.committed(),
                   "raw image attachment")
        self.assert_bookmarks()
        self.keys("u")
        self.until(lambda: not any(path.suffix == ".png" for path in self.attachments.iterdir()), "image undo")

        self.clipboard(b"back in bookmarks")
        self.keys("pD")
        self.until(lambda: self.record()["description"] == "Original\nback in bookmarks", "restored bookmark keymap")

    def test_single_attachment_yanks_without_number(self):
        report = self.attachments / "report.txt"
        history = (self.root / ".history/state.json").read_bytes()
        metadata = (self.root / "library.json").read_bytes()
        self.clipboard(b"unchanged")
        self.keys("ya")
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip()) == unquote(report.as_uri())
                   and self.committed(), "immediate single-attachment copy")
        self.assertNotIn("Copy attachment", self.screen())
        self.assert_bookmarks()
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)


    def test_attachment_yanks_leave_bookmark_view_in_place(self):
        events = self.base / "navigation-events"
        output = events.open("wb")
        self.addCleanup(output.close)
        subscriber = subprocess.Popen(["ya", "sub", "cd"], env=self.env, stdout=output, stderr=self.log)
        self.processes.append(subscriber)

        def locations():
            return [json.loads(line.split(",", 3)[3])["url"]
                    for line in events.read_text().splitlines() if line.startswith("cd,")]

        def copied_paths():
            return {unquote(uri) for uri in self.read_clipboard("text/uri-list").decode().splitlines()}

        # A nested round-trip proves the observer is live without leaving attachments.
        self.keys("ga")
        self.until(lambda: not self.committed() and "Target's attachments" in self.screen().splitlines()[0],
                   "native attachments")
        hidden = self.attachments / ".hidden — черновик.txt"
        hidden.write_text("hidden")
        directory = self.attachments / "nested"
        directory.mkdir()
        (directory / "child.txt").write_text("child")
        self.wait_text("nested")
        self.keys("ggl")
        self.until(lambda: str(directory) in locations(), "nested attachment navigation event")
        self.keys("h")
        self.until(lambda: locations()[-1] == str(self.attachments), "attachment root navigation event")
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible(),
                   "return to bookmark view")
        navigation = events.read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        report = self.attachments / "report.txt"
        self.clipboard(b"before numbered copy")
        self.keys("ya1")
        self.until(lambda: copied_paths() == {unquote(report.as_uri())}, "direct numbered attachment copy")
        self.assertEqual(events.read_bytes(), navigation)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assert_bookmarks()

        self.keys("yA")
        wanted = {unquote(path.as_uri()) for path in (report, hidden, directory)}
        self.until(lambda: copied_paths() == wanted, "direct all-attachment copy")
        self.assertEqual(events.read_bytes(), navigation)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assert_bookmarks()

    def test_append_shortcuts_and_replace_remain_distinct(self):
        self.clipboard(b"First\nSecond")
        self.keys("pD")
        self.until(lambda: self.record()["description"] == "Original\nFirst\nSecond", "pD append")
        self.clipboard(b"Third")
        self.keys("pD")
        self.until(lambda: self.record()["description"] == "Original\nFirst\nSecond\nThird", "second pD append")
        self.keys("u")
        self.until(lambda: self.record()["description"] == "Original\nFirst\nSecond", "append undo")
        self.keys("pd")
        self.until(lambda: self.record()["description"] == "Third", "pd replacement")


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native clipboard tests are opt-in")
class SingleSparseClipboardUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        request = lambda action: backend.dispatch(
            {"action": action, "id": self.identifier, "session": "single-seed"}, self.root, self.view)
        request("attachments-begin")
        self.remaining = self.attachments / "remaining — черновик.txt"
        self.remaining.write_text("remaining attachment")
        (self.attachments / "report.txt").unlink()
        request("attachments-end")

    def test_single_attachment_does_not_require_number_one(self):
        self.assertEqual([item["number"] for item in self.record()["attachments"]], [2])
        history = (self.root / ".history/state.json").read_bytes()
        self.clipboard(b"unchanged")
        self.keys("ya")
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip()) == unquote(self.remaining.as_uri())
                   and self.committed(), "single sparse attachment copy")
        self.assertNotIn("Copy attachment", self.screen())
        self.assert_bookmarks()
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native clipboard tests are opt-in")
class SparseClipboardUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        request = lambda action: backend.dispatch(
            {"action": action, "id": self.identifier, "session": "sparse-seed"}, self.root, self.view)
        request("attachments-begin")
        for number in range(2, 13):
            (self.attachments / f"attachment-{number:02d} — черновик.txt").write_text(str(number))
        request("attachments-end")
        request("attachments-begin")
        for number in (*range(2, 10), 11):
            (self.attachments / f"attachment-{number:02d} — черновик.txt").unlink()
        request("attachments-end")

    def test_sparse_identities_use_consecutive_display_numbers(self):
        def copied(path):
            return unquote(self.read_clipboard("text/uri-list").decode().strip()) == unquote(path.as_uri())

        report = self.attachments / "report.txt"
        self.assertEqual([item["number"] for item in self.record()["attachments"]], [1, 10, 12])
        self.clipboard(b"ambiguous prefix")
        self.keys("ya")
        self.wait_text("Copy attachment")
        screen = self.screen().splitlines()
        hint = next(index for index, line in enumerate(screen) if "Copy attachment" in line)
        self.assertGreater(hint, len(screen) // 2)
        for name in ("report.txt", "attachment-10", "attachment-12"):
            self.assertIn(name, "\n".join(screen[hint:]))
        self.key("escape")
        self.assertEqual(self.read_clipboard(), b"ambiguous prefix")
        self.keys("ya2")
        tenth = self.attachments / "attachment-10 — черновик.txt"
        self.until(lambda: copied(tenth) and self.committed()
                   and self.bookmark_root_visible(), "display number 2 copies stored attachment 10")
        self.keys("ya3")
        twelfth = self.attachments / "attachment-12 — черновик.txt"
        self.until(lambda: copied(twelfth) and self.committed()
                   and self.bookmark_root_visible(), "display number 3 copies stored attachment 12")
        self.keys("ya1")
        self.until(lambda: copied(report) and self.committed()
                   and self.bookmark_root_visible(), "display number 1 copies first attachment")

    def test_multi_digit_display_numbers_with_sparse_stored_identities(self):
        self.keys("ga")
        self.wait_text("Target's attachments")
        extras = [self.attachments / f"extra-{number:02d}.txt" for number in range(1, 10)]
        for path in extras:
            path.write_text(path.name)
        self.keys("q")
        self.until(lambda: self.committed() and self.bookmark_root_visible()
                   and {path.name for path in extras}.issubset({item["name"] for item in self.record()["attachments"]}),
                   "twelve visible attachments ready")
        self.clipboard(b"ambiguous display prefix")
        self.keys("ya1")
        self.wait_text("Enter to copy")
        self.assertEqual(self.read_clipboard(), b"ambiguous display prefix")
        self.key("backspace")
        self.wait_text("extra-09")
        self.key("escape")
        self.assertEqual(self.read_clipboard(), b"ambiguous display prefix")
        self.keys("ya10")
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip()) == unquote(extras[6].as_uri()),
                   "display number ten copies the seventh newly added attachment")
        self.keys("ya1")
        self.wait_text("Enter to copy")
        self.key("enter")
        self.until(lambda: unquote(self.read_clipboard("text/uri-list").decode().strip())
                   == unquote((self.attachments / "report.txt").as_uri()), "shorter display number confirmed")


if __name__ == "__main__":
    unittest.main()
