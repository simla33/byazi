"""Capture uses only an isolated local HTTP server, never public websites."""
from __future__ import annotations

import builtins
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from PIL import Image
from byazi import capture


_HAS_BS4 = importlib.util.find_spec("bs4") is not None


class CaptureDependencyTests(unittest.TestCase):
    def test_capture_import_does_not_import_optional_parser(self):
        script = """
import builtins
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'bs4' or name.startswith('bs4.'):
        raise AssertionError('optional parser imported during core import')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import byazi
import byazi.capture
"""
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, (
            str(Path(capture.__file__).resolve().parents[1]), environment.get("PYTHONPATH"),
        )))
        completed = subprocess.run([sys.executable, "-c", script], env=environment,
                                   capture_output=True, text=True, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_missing_extra_is_actionable_and_does_not_fetch(self):
        original = builtins.__import__

        def guarded(name, *args, **kwargs):
            if name == "bs4" or name.startswith("bs4."):
                raise ImportError("optional parser is unavailable")
            return original(name, *args, **kwargs)

        with mock.patch.object(builtins, "__import__", side_effect=guarded), \
                mock.patch.object(capture, "_download") as download:
            with self.assertRaises(capture.CaptureError) as raised:
                capture.fetch_page("https://example.invalid/private", Path("unused"))
            self.assertIn("[capture]", str(raised.exception))
            self.assertIn("uv tool install", str(raised.exception))
            self.assertIn("pipx install", str(raised.exception))
            self.assertNotIn("example.invalid", str(raised.exception))
            download.assert_not_called()

    def test_invalid_urls_are_rejected_before_optional_import_or_network(self):
        invalid = ("", "file:///etc/passwd", "ftp://example.invalid/a", "data:text/html,title",
                   "javascript:alert(1)", "//example.invalid", "https:///missing",
                   "https://user:secret@example.invalid", "https://@example.invalid",
                   "https://example.invalid:wrong", "https://example.invalid:0",
                   "https://example.invalid:65536", "https://[bad", " https://example.invalid",
                   "https://example.invalid/has space", "https://example.invalid/\nsecret",
                   "https://example.invalid/\x00secret", "https://example.invalid/\x7fsecret",
                   "https://example.invalid/\x85secret", "https://example.invalid\\evil/a", None)
        with mock.patch.object(capture, "_download") as download:
            for url in invalid:
                with self.subTest(url=url), self.assertRaises(capture.CaptureError):
                    capture.fetch_page(url, Path("unused"))
            download.assert_not_called()


@unittest.skipUnless(_HAS_BS4, "optional capture extra is not installed")
class CaptureHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests.append(self.path)
                status, headers, body = self.server.routes.get(
                    self.path, (404, {}, b"not found"))
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.server.routes = {}
        cls.server.requests = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        environment = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.server.routes.clear()
        self.server.requests.clear()
        image = BytesIO()
        with Image.new("RGBA", (1600, 800), (20, 40, 80, 128)) as source:
            source.save(image, format="PNG")
        self.png = image.getvalue()
        self.route("/image.png", self.png, content_type="image/png")

    def route(self, path, body, *, status=200, content_type="text/html; charset=utf-8", **headers):
        if isinstance(body, str):
            body = body.encode("utf-8")
        if content_type is not None:
            headers["Content-Type"] = content_type
        self.server.routes[path] = (status, headers, body)

    def fetch(self, path="/page", **options):
        return capture.fetch_page(self.base + path, self.directory, **options)

    def test_title_description_and_real_png_thumbnail(self):
        self.route("/page", '<title>  Café &amp; tea\n </title>'
                   '<meta property="og:title" content="Lower priority">'
                   '<meta name="description" content="A &quot;quoted&quot; description">'
                   '<meta property="og:description" content="Lower priority">'
                   '<meta property="og:image" content="/image.png">'
                   '<link rel="canonical" href="https://example.invalid/other">')
        result = self.fetch()
        self.assertEqual(result["title"], "Café & tea")
        self.assertEqual(result["description"], 'A "quoted" description')
        self.assertEqual(result["link"], self.base + "/page")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["thumbnail"].parent, self.directory)
        with Image.open(result["thumbnail"]) as image:
            image.load()
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (800, 400))
            self.assertEqual(image.mode, "RGBA")
        self.assertEqual(self.server.requests, ["/page", "/image.png"])

    def test_redirect_relative_image_and_original_link(self):
        self.route("/start", "", status=302, Location="/nested/page")
        self.route("/nested/page", '<title>Redirected</title><meta property="og:image" content="../image.png">')
        result = self.fetch("/start")
        self.assertEqual(result["title"], "Redirected")
        self.assertEqual(result["link"], self.base + "/start")
        self.assertIsNotNone(result["thumbnail"])
        self.assertEqual(self.server.requests, ["/start", "/nested/page", "/image.png"])

    def test_base_and_image_redirects_are_resolved(self):
        self.route("/nested/page", '<base href="../assets/"><title>Base</title>'
                   '<meta name="twitter:image" content="preview">')
        self.route("/assets/preview", "", status=307, Location="../image.png")
        result = self.fetch("/nested/page")
        self.assertIsNotNone(result["thumbnail"])
        self.assertEqual(self.server.requests, ["/nested/page", "/assets/preview", "/image.png"])

    def test_http_charset_and_entities_are_respected(self):
        self.route("/page", '<title>Crème &amp; café</title><meta name="description" content="déjà &lt;vu&gt;">'.encode("windows-1252"),
                   content_type="text/html; charset=windows-1252")
        result = self.fetch(thumbnail=False)
        self.assertEqual(result["title"], "Crème & café")
        self.assertEqual(result["description"], "déjà <vu>")

    def test_html_declared_charset_is_respected(self):
        self.route("/page", '<meta charset="windows-1252"><title>Crème brûlée</title>'.encode("windows-1252"),
                   content_type="text/html")
        self.assertEqual(self.fetch(thumbnail=False)["title"], "Crème brûlée")

    def test_metadata_fallbacks_and_empty_duplicates(self):
        cases = [
            ('<title> </title><meta property="OG:TITLE" content=""><meta property="og:title" content="OG &amp; title">'
             '<meta name="twitter:title" content="Twitter"><meta property="og:description" content="OG description">',
             "OG & title", "OG description"),
            ('<meta name="twitter:title" content="Twitter title"><meta name="twitter:description" content="Twitter description">',
             "Twitter title", "Twitter description"),
        ]
        for html, title, description in cases:
            with self.subTest(title=title):
                self.route("/page", html)
                result = self.fetch(thumbnail=False)
                self.assertEqual(result["title"], title)
                self.assertEqual(result["description"], description)

    def test_toggles_disable_description_and_image_download(self):
        self.route("/page", '<title>Title</title><meta name="description" content="Description">'
                   '<meta property="og:image" content="/image.png">')
        result = self.fetch(description=False, thumbnail=False)
        self.assertEqual(result["description"], "")
        self.assertIsNone(result["thumbnail"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(self.server.requests, ["/page"])
        self.assertEqual(list(self.directory.iterdir()), [])
        result = self.fetch(description=False)
        self.assertEqual(result["description"], "")
        self.assertIsNotNone(result["thumbnail"])
        self.assertEqual(self.server.requests[-2:], ["/page", "/image.png"])

    def test_no_image_is_a_warning_not_a_fabricated_attachment(self):
        self.route("/page", "<title>Text only</title>")
        result = self.fetch()
        self.assertEqual(result["title"], "Text only")
        self.assertEqual(result["description"], "")
        self.assertIsNone(result["thumbnail"])
        self.assertIn("no Open Graph or Twitter", result["warnings"][0])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_missing_title_aborts_before_image_download(self):
        self.route("/page", '<meta property="og:image" content="/image.png"><h1>Not a title</h1>')
        with self.assertRaisesRegex(capture.CaptureError, "no title"):
            self.fetch()
        self.assertEqual(self.server.requests, ["/page"])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_image_errors_keep_title_without_private_url_in_warnings(self):
        self.route("/broken?private=secret", b"not an image", content_type="image/png")
        for image in ("/missing?private=secret", "/broken?private=secret", "file:///private/secret",
                      "data:image/png,secret", "http://user:secret@127.0.0.1/image"):
            with self.subTest(image=image):
                self.route("/page", f'<title>Keep title</title><meta property="og:image" content="{image}">')
                result = self.fetch()
                self.assertEqual(result["title"], "Keep title")
                self.assertIsNone(result["thumbnail"])
                self.assertEqual(len(result["warnings"]), 1)
                self.assertNotIn("secret", result["warnings"][0])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_rejected_redirect_schemes_and_credentials(self):
        for target in ("file:///private/secret", "ftp://127.0.0.1/secret", "data:text/html,secret",
                       "http://user:secret@127.0.0.1/private"):
            with self.subTest(target=target):
                self.route("/page", "", status=302, Location=target)
                with self.assertRaises(capture.CaptureError) as raised:
                    self.fetch()
                self.assertNotIn("secret", str(raised.exception))
        self.assertEqual(self.server.requests, ["/page"] * 4)

    def test_image_redirect_rejection_is_only_a_warning(self):
        self.route("/page", '<title>Keep title</title><meta property="og:image" content="/redirect">')
        self.route("/redirect", "", status=302, Location="file:///private/secret")
        result = self.fetch()
        self.assertEqual(result["title"], "Keep title")
        self.assertIsNone(result["thumbnail"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertEqual(self.server.requests, ["/page", "/redirect"])

    def test_http_errors_and_non_html_responses_are_fatal(self):
        for status, content_type in ((404, "text/html"), (500, "text/html"), (200, "application/pdf")):
            with self.subTest(status=status, content_type=content_type):
                self.route("/page?private=secret", b"<title>Not usable</title>",
                           status=status, content_type=content_type)
                with self.assertRaises(capture.CaptureError) as raised:
                    self.fetch("/page?private=secret")
                self.assertNotIn("secret", str(raised.exception))

    def test_html_size_limit_with_and_without_content_length(self):
        for headers in ({}, {"Content-Length": "257"}, {"Content-Length": "100000000"}):
            with self.subTest(headers=headers), mock.patch.object(capture, "_HTML_LIMIT", 256):
                self.route("/page", b"<title>Large</title>" + b" " * 257, **headers)
                with self.assertRaisesRegex(capture.CaptureError, "size limit"):
                    self.fetch()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_image_byte_limit_keeps_title(self):
        self.route("/page", '<title>Large image</title><meta property="og:image" content="/image.png">')
        for headers in ({}, {"Content-Length": str(len(self.png))}):
            with self.subTest(headers=headers), mock.patch.object(capture, "_IMAGE_LIMIT", 32):
                self.route("/image.png", self.png, content_type="image/png", **headers)
                result = self.fetch()
                self.assertEqual(result["title"], "Large image")
                self.assertIsNone(result["thumbnail"])
                self.assertEqual(len(result["warnings"]), 1)

    def test_image_pixel_limit_keeps_title(self):
        self.route("/page", '<title>Large pixels</title><meta property="og:image" content="/image.png">')
        with mock.patch.object(capture, "_IMAGE_PIXELS", 100):
            result = self.fetch()
        self.assertEqual(result["title"], "Large pixels")
        self.assertIsNone(result["thumbnail"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_pillow_decompression_bomb_protection_keeps_title(self):
        self.route("/page", '<title>Bomb protection</title><meta property="og:image" content="/image.png">')
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 1_000_000):
            result = self.fetch()
        self.assertEqual(result["title"], "Bomb protection")
        self.assertIsNone(result["thumbnail"])
        self.assertEqual(len(result["warnings"]), 1)

    def test_compressed_response_and_invalid_length_are_explicit(self):
        for headers in ({"Content-Encoding": "gzip"}, {"Content-Length": "invalid"}):
            with self.subTest(headers=headers):
                self.route("/page", "<title>Not safe</title>", **headers)
                with self.assertRaises(capture.CaptureError):
                    self.fetch()

    def test_small_image_is_not_upscaled(self):
        image = BytesIO()
        with Image.new("RGB", (10, 20), "blue") as source:
            source.save(image, format="JPEG")
        self.route("/small.jpg", image.getvalue(), content_type="image/jpeg")
        self.route("/page", '<title>Small</title><meta name="twitter:image:src" content="/small.jpg">')
        result = self.fetch()
        with Image.open(result["thumbnail"]) as thumbnail:
            thumbnail.load()
            self.assertEqual(thumbnail.size, (10, 20))
            self.assertEqual(thumbnail.format, "PNG")


if __name__ == "__main__":
    unittest.main()
