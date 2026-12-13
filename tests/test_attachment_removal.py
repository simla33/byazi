"""Attachment removal changes only selected identities and is fully undoable."""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image

from byazi import backend


class AttachmentRemovalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root, self.view = self.base / "library", self.base / "view"
        self.identifier = self.request("create", title="Example")["focus"]
        self.directory = self.root / "attachments" / self.identifier
        self.attach({"a.txt": b"first\x00file", "b.txt": b"second\xfffile"})

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def attach(self, files):
        self.request("attachments-begin", id=self.identifier, session="removal-test")
        for name, content in files.items():
            path = self.directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return self.request("attachments-end", id=self.identifier, session="removal-test")

    def canonical(self):
        data = json.loads((self.root / "library.json").read_bytes())
        return next(item for item in data["bookmarks"] if item["id"] == self.identifier)

    def visible(self):
        return next(item for item in self.request("state")["bookmarks"] if item["id"] == self.identifier)

    def identities(self):
        return {item["name"]: item["number"] for item in self.canonical()["attachments"]}

    def files(self):
        return {str(path.relative_to(self.directory)): path.read_bytes()
                for path in self.directory.rglob("*") if path.is_file()}

    def test_remove_image_identity_not_display_number_and_restore_exactly(self):
        image = io.BytesIO()
        Image.new("RGB", (3, 2), "red").save(image, "PNG")
        self.attach({"photo.png": image.getvalue()})
        visible = self.visible()["attachments"]
        self.assertEqual([(item["name"], item["number"], item["display_number"]) for item in visible],
                         [("photo.png", 3, 1), ("a.txt", 1, 2), ("b.txt", 2, 3)])
        metadata = (self.root / "library.json").read_bytes()
        original = self.files()
        self.request("attachments-remove", id=self.identifier, numbers=[3])
        self.assertEqual(self.files(), {name: data for name, data in original.items() if name != "photo.png"})
        self.assertEqual(self.identities(), {"a.txt": 1, "b.txt": 2})
        self.assertEqual(self.canonical()["next_attachment"], 4)
        self.assertEqual([(item["name"], item["display_number"]) for item in self.visible()["attachments"]],
                         [("a.txt", 1), ("b.txt", 2)])
        self.request("undo")
        self.assertEqual(self.files(), original)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.request("redo")
        self.assertNotIn("photo.png", self.files())
        self.assertEqual(self.identities(), {"a.txt": 1, "b.txt": 2})

    def test_batch_removal_including_readonly_files_and_nested_directory_is_one_undo(self):
        self.attach({"nested/child.bin": b"nested\x00bytes", ".~lock.черновик.docx#": b"editor owner"})
        readonly = self.directory / "a.txt"
        readonly.chmod(0o444)
        self.request("attachments-begin", id=self.identifier, session="readonly")
        self.request("attachments-end", id=self.identifier, session="readonly")
        original = self.files()
        identities = self.identities()
        numbers = [item["number"] for item in self.visible()["attachments"]]
        history = json.loads((self.root / ".history/state.json").read_bytes())
        self.request("attachments-remove", id=self.identifier, numbers=numbers + numbers)
        self.assertEqual(self.visible()["attachments"], [])
        self.assertEqual(self.files(), {".~lock.черновик.docx#": b"editor owner"})
        after = json.loads((self.root / ".history/state.json").read_bytes())
        self.assertEqual(len(after["undo"]), len(history["undo"]) + 1)
        self.request("undo")
        self.assertEqual(self.files(), original)
        self.assertEqual(self.identities(), identities)
        self.request("redo")
        self.assertEqual(self.files(), {".~lock.черновик.docx#": b"editor owner"})

    def test_stale_or_invalid_identity_batches_never_remove_a_different_attachment(self):
        folder = self.request("create", title="Folder/")["focus"]
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        original = self.files()
        invalid = [None, [], 1, [True], [False], [0], [-1], [1.0], ["1"], [[]], [1, 999]]
        for numbers in invalid:
            with self.subTest(numbers=numbers):
                with self.assertRaises(backend.BookmarkError):
                    self.request("attachments-remove", id=self.identifier, numbers=numbers)
                self.assertEqual(self.files(), original)
                self.assertEqual((self.root / "library.json").read_bytes(), metadata)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        for identifier in (folder, "missing"):
            with self.subTest(identifier=identifier):
                with self.assertRaises(backend.BookmarkError):
                    self.request("attachments-remove", id=identifier, numbers=[1])
                self.assertEqual(self.files(), original)
        self.request("attachments-remove", id=self.identifier, numbers=[1])
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        with self.assertRaises(backend.BookmarkError):
            self.request("attachments-remove", id=self.identifier, numbers=[1])
        self.assertEqual(self.files(), {"b.txt": original["b.txt"]})
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

    def test_failure_after_partial_staging_does_not_change_live_files_or_history(self):
        original = self.files()
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        remove = backend._remove_tree
        removed = []

        def fail_second_file(path):
            if path.name in {"a.txt", "b.txt"}:
                removed.append(path.name)
                if len(removed) == 2:
                    raise OSError("test removal failure")
            return remove(path)

        with mock.patch.object(backend, "_remove_tree", side_effect=fail_second_file):
            with self.assertRaisesRegex(OSError, "test removal failure"):
                self.request("attachments-remove", id=self.identifier, numbers=[1, 2])
        self.assertEqual(self.files(), original)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)


if __name__ == "__main__":
    unittest.main()
