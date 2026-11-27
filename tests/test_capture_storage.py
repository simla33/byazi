"""Capture's storage boundary: fetching is isolated from atomic publication."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest import mock

from PIL import Image

from byazi import backend, capture


class CaptureStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "library"
        self.view = self.base / "view"
        self.staging = []
        self.fetch_options = []

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def fetch(self, url, directory, *, description=True, thumbnail=True):
        # Only the network/parser boundary is replaced; real PNG bytes exercise
        # attachment copying, immutable snapshots, publication, and restoration.
        self.staging.append(directory)
        self.fetch_options.append((description, thumbnail))
        image = directory / "site-preview.png" if thumbnail else None
        if image is not None:
            Image.new("RGB", (48, 24), "#4288aa").save(image, "PNG")
        return {"title": "Site title/", "link": url,
                "description": "Site description" if description else "",
                "thumbnail": image, "warnings": []}

    def record(self, result):
        return next(item for item in result["bookmarks"] if item["id"] == result["focus"])

    def history(self):
        return json.loads((self.root / ".history/state.json").read_text())

    def test_capture_thumbnail_parent_tags_and_single_undo_redo(self):
        folder = self.request("create", title="Research/")["focus"]
        tag = self.request("tag-add", name="Reference")["tags"][0]["id"]
        before = self.history()
        events = []
        enter = backend.Library.__enter__

        def entered(library):
            events.append("lock")
            return enter(library)

        def fetched(*args, **kwargs):
            events.append("fetch")
            return self.fetch(*args, **kwargs)

        with mock.patch.object(capture, "fetch_page", side_effect=fetched), \
                mock.patch.object(backend.Library, "__enter__", entered):
            result = self.request("capture", link="https://example.test/page", parent=folder,
                                  tags=[tag, tag], view_parent=folder)
        self.assertEqual(events, ["fetch", "lock"])
        record = self.record(result)
        self.assertEqual(record["kind"], "bookmark")
        self.assertEqual(record["title"], "Site title/")
        self.assertEqual(record["link"], "https://example.test/page")
        self.assertEqual(record["description"], "Site description")
        self.assertEqual(record["parent"], folder)
        self.assertEqual(result["view_parent"], folder)
        self.assertEqual([item["id"] for item in record["tags"]], [tag])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(len(self.history()["undo"]), len(before["undo"]) + 1)
        attachment, = record["attachments"]
        self.assertEqual((attachment["number"], attachment["kind"]), (1, "image"))
        self.assertEqual(record["next_attachment"], 2)
        path = Path(attachment["path"])
        saved = path.read_bytes()
        with Image.open(path) as image:
            self.assertEqual((image.format, image.size), ("PNG", (48, 24)))
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertTrue(all(not directory.exists() for directory in self.staging))
        undone = self.request("undo")
        self.assertEqual([item["id"] for item in undone["bookmarks"]], [folder])
        self.assertFalse(path.exists())
        restored = self.request("redo")
        self.assertIn(record["id"], [item["id"] for item in restored["bookmarks"]])
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(self.history()["undo"][:-1], before["undo"])

    def test_capture_option_combinations(self):
        with mock.patch.object(capture, "fetch_page", side_effect=self.fetch):
            for description in (False, True):
                for thumbnail in (False, True):
                    with self.subTest(description=description, thumbnail=thumbnail):
                        result = self.request("capture", link="https://example.test/",
                                              fetch_description=description, fetch_thumbnail=thumbnail)
                        record = self.record(result)
                        self.assertEqual(bool(record["description"]), description)
                        self.assertEqual(bool(record["attachments"]), thumbnail)
                        self.assertEqual(self.fetch_options[-1], (description, thumbnail))
        self.assertTrue(all(not directory.exists() for directory in self.staging))

    def test_optional_image_warning_preserves_title(self):
        def no_image(url, directory, **options):
            result = self.fetch(url, directory, thumbnail=False)
            result["warnings"] = ["No site preview image was available."]
            return result

        with mock.patch.object(capture, "fetch_page", side_effect=no_image):
            result = self.request("capture", link="https://example.test/")
        self.assertEqual(self.record(result)["title"], "Site title/")
        self.assertEqual(self.record(result)["attachments"], [])
        self.assertEqual(result["warnings"], ["No site preview image was available."])

    def test_fetch_failure_never_creates_library(self):
        with mock.patch.object(capture, "fetch_page", side_effect=capture.CaptureError("Missing page title")):
            with self.assertRaisesRegex(backend.BookmarkError, "Missing page title"):
                self.request("capture", link="https://example.test/")
        self.assertFalse(self.root.exists())
        self.assertFalse(self.view.exists())

    def test_capture_failure_preserves_metadata_history_and_redo(self):
        identifier = self.request("create", title="Existing")["focus"]
        self.request("set", ids=[identifier], field="title", value="Changed")
        self.request("undo")
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        snapshots = set((self.root / ".history/snapshots").iterdir())
        failures = [mock.patch.object(capture, "fetch_page", side_effect=capture.CaptureError("Fetch failed")),
                    mock.patch.object(backend.shutil, "copyfileobj", side_effect=OSError("Copy failed"))]
        for failure in failures:
            with self.subTest(failure=failure):
                with mock.patch.object(capture, "fetch_page", side_effect=self.fetch), failure:
                    with self.assertRaises((backend.BookmarkError, OSError)):
                        self.request("capture", link="https://example.test/")
                self.assertEqual((self.root / "library.json").read_bytes(), metadata)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
                self.assertEqual(set((self.root / ".history/snapshots").iterdir()), snapshots)
                self.assertEqual(list((self.root / "attachments").iterdir()), [])
        self.assertTrue(all(not directory.exists() for directory in self.staging))
        self.assertEqual(self.request("redo")["bookmarks"][0]["title"], "Changed")

    def test_invalid_destination_tags_and_options_leave_no_capture(self):
        self.request("state")
        metadata = (self.root / "library.json").read_bytes()
        with mock.patch.object(capture, "fetch_page", side_effect=self.fetch) as fetch:
            for fields in ({"parent": "missing"}, {"tags": ["missing"]}, {"tags": None}):
                with self.subTest(fields=fields), self.assertRaises(backend.BookmarkError):
                    self.request("capture", link="https://example.test/", **fields)
                self.assertEqual((self.root / "library.json").read_bytes(), metadata)
                self.assertEqual(list((self.root / "attachments").iterdir()), [])
            fetch.reset_mock()
            for fields in ({"fetch_description": "false"}, {"fetch_thumbnail": 0}):
                with self.subTest(fields=fields), self.assertRaises(backend.BookmarkError):
                    self.request("capture", link="https://example.test/", **fields)
            fetch.assert_not_called()
        self.assertTrue(all(not directory.exists() for directory in self.staging))


if __name__ == "__main__":
    unittest.main()
