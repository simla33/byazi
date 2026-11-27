"""Opt-in native creation/capture proof with an isolated local HTTP fixture."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import threading
import unittest

from PIL import Image

from byazi import backend
from test_clipboard_ui import NativeUIHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native creation tests are opt-in")
class CreationUITests(NativeUIHarness, unittest.TestCase):
    def seed_library(self):
        super().seed_library()
        state = backend.dispatch({"action": "tag-add", "name": "Design", "key": "d", "color": "#2266AA"},
                                 self.root, self.view)
        self.tag_id = state["tags"][0]["id"]

    def test_title_only_creation_has_no_link_prompt_and_keeps_tag_and_folder_input(self):
        self.keys("a")
        self.wait_text("Name")
        self.keys("d Offline note")
        self.key("enter")

        def created():
            return next((item for item in json.loads((self.root / "library.json").read_bytes())["bookmarks"]
                         if item["title"] == "Offline note"), None)

        self.until(created, "title-only bookmark created immediately")
        record = created()
        self.assertEqual(record["link"], "")
        self.assertEqual(record["tags"], [self.tag_id])
        self.assertNotIn("Bookmark link", self.screen())
        self.keys("u")
        self.until(lambda: created() is None, "title-only creation undo")
        self.keys("a")
        self.wait_text("Name")
        self.keys("Research/")
        self.key("enter")
        self.until(lambda: any(item["title"] == "Research" and item["kind"] == "folder"
                               for item in json.loads((self.root / "library.json").read_bytes())["bookmarks"]),
                   "folder creation still works")


class CaptureHarness(NativeUIHarness):
    def seed_library(self):
        super().seed_library()
        self.hits = []
        image = io.BytesIO()
        Image.new("RGB", (1600, 900), "#2266AA").save(image, "PNG")
        image_bytes = image.getvalue()
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path == "/image.png":
                    content, kind = image_bytes, "image/png"
                else:
                    content = (b"<!doctype html><html><head><title>Fetched fixture page</title>"
                               b'<meta name="description" content="Captured description marker">'
                               b'<meta property="og:image" content="/image.png">'
                               b"</head><body>Fixture</body></html>")
                    kind = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def stop_server():
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)

        self.addCleanup(stop_server)
        self.url = f"http://127.0.0.1:{server.server_port}/page"

    def captured(self):
        return next((item for item in json.loads((self.root / "library.json").read_bytes())["bookmarks"]
                     if item["link"] == self.url), None)

    def capture_from_prompt(self):
        self.keys("gi")
        self.wait_text("Bookmark URL")
        self.keys(self.url)
        self.key("enter")
        self.until(self.captured, "URL-only captured bookmark")
        self.until(lambda: "Fetched fixture page" in self.screen() and "Bookmark URL" not in self.screen(),
                   "captured title shown in bookmark view")
        return self.captured()


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1" and importlib.util.find_spec("bs4"),
                     "native capture requires optional byazi[capture] and opt-in")
class CaptureUITests(CaptureHarness, unittest.TestCase):
    def test_url_capture_saves_title_description_and_thumbnail_in_one_undo(self):
        self.keys("gi")
        self.wait_text("Bookmark URL")
        self.key("escape")
        self.key("escape")
        self.assertEqual(self.hits, [])
        record = self.capture_from_prompt()
        self.assertEqual(record["description"], "Captured description marker")
        self.assertEqual([item["kind"] for item in record["attachments"]], ["image"])
        attachment = self.root / "attachments" / record["id"] / record["attachments"][0]["name"]
        with Image.open(attachment) as thumbnail:
            self.assertEqual(thumbnail.format, "PNG")
            self.assertLess(thumbnail.width, 1600)
            self.assertGreater(thumbnail.width, 0)
        self.assertIn("/image.png", self.hits)
        self.keys("u")
        self.until(lambda: self.captured() is None and not attachment.exists(), "capture metadata and image undo")
        self.keys("U")
        self.until(lambda: self.captured() is not None and attachment.exists(), "capture redo restores image")


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1" and importlib.util.find_spec("bs4"),
                     "native capture requires optional byazi[capture] and opt-in")
class CaptureDisabledUITests(CaptureHarness, unittest.TestCase):
    config_text = "[capture]\ndescription = false\nthumbnail = false\n"

    def test_config_disables_description_and_thumbnail_without_disabling_title(self):
        record = self.capture_from_prompt()
        self.assertEqual(record["title"], "Fetched fixture page")
        self.assertEqual(record["description"], "")
        self.assertEqual(record["attachments"], [])
        self.assertNotIn("/image.png", self.hits)


if __name__ == "__main__":
    unittest.main()
