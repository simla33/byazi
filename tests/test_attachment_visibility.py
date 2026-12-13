"""Display-only editor-lock filtering through the backend's public dispatch API."""
from __future__ import annotations

import base64
import errno
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from byazi import backend


class AttachmentVisibilityTests(unittest.TestCase):
    LOCK_FILES = (
        ".lock", ".lck", "editor.LOCK", "editor.LcK", ".~lock.report.odt#",
        ".~LOCK.report.ods#", ".#report.txt",
    )
    NORMAL_FILES = (
        "report.txt", ".notes", ".env", "document.lock.txt", "clock",
        ".~lock.unfinished", "report#",
    )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "library"
        self.view = self.base / "view"
        self.identifier = self.request(
            "create", title="Report", link="https://example.org", description="Notes"
        )["focus"]

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def record(self, state):
        return next(item for item in state["bookmarks"] if item["id"] == self.identifier)

    def canonical(self, root=None):
        return json.loads(((root or self.root) / "library.json").read_bytes())

    def attach(self, files, directories=()):
        state = self.request("attachments-begin", id=self.identifier, session="visibility-test")
        directory = Path(self.record(state)["attachment_dir"])
        for name in directories:
            (directory / name).mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return self.request("attachments-end", id=self.identifier, session="visibility-test")

    def tree(self, root):
        return {str(path.relative_to(root)): None if path.is_dir() else path.read_bytes()
                for path in root.rglob("*")}

    def test_state_and_projection_hide_only_lock_files_without_mutating_storage(self):
        directories = tuple("folders/" + name for name in self.LOCK_FILES)
        # Top-level lock-shaped directories must be retained too; keep them separate
        # from same-named files in this bookmark.
        directories += ("directory.lock", "directory.LCK", ".#directory", ".~lock.directory#")
        files = {name: (name + "\n").encode() for name in self.LOCK_FILES + self.NORMAL_FILES}
        self.attach(files, directories)
        canonical_bytes = (self.root / "library.json").read_bytes()
        history_bytes = (self.root / ".history/state.json").read_bytes()
        stored_tree = self.tree(self.root / "attachments")
        canonical = self.canonical()["bookmarks"][0]
        expected = [item for item in canonical["attachments"] if item["name"] not in self.LOCK_FILES]

        record = self.record(self.request("state"))
        projection = json.loads(Path(record["view_path"]).read_bytes())
        for displayed in (record, projection):
            self.assertEqual(
                [{key: item[key] for key in ("number", "name", "kind")}
                 for item in displayed["attachments"]], expected
            )
            self.assertEqual([item["display_number"] for item in displayed["attachments"]],
                             list(range(1, len(expected) + 1)))
            self.assertEqual(displayed["next_attachment"], canonical["next_attachment"])
            self.assertTrue(all(Path(item["path"]).exists() for item in displayed["attachments"]))
        self.assertEqual({item["name"] for item in canonical["attachments"]},
                         set(files) | {name.split("/")[0] for name in directories})
        self.assertEqual((self.root / "library.json").read_bytes(), canonical_bytes)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history_bytes)
        self.assertEqual(self.tree(self.root / "attachments"), stored_tree)

    def test_single_visible_attachment_displays_one_but_keeps_identity_two_in_history(self):
        state = self.attach({".lock": b"editor owner\x00", "report.txt": b"report\xff"})
        record = self.record(state)
        self.assertEqual([(item["number"], item["name"]) for item in record["attachments"]],
                         [(2, "report.txt")])
        self.assertEqual(record["attachments"][0]["display_number"], 1)
        self.assertEqual(record["next_attachment"], 3)
        original = self.canonical()
        original_tree = self.tree(self.root / "attachments")
        self.assertEqual([(item["number"], item["name"])
                          for item in original["bookmarks"][0]["attachments"]],
                         [(1, ".lock"), (2, "report.txt")])
        self.request("undo")
        self.assertEqual(self.record(self.request("state"))["attachments"], [])
        restored = self.record(self.request("redo"))
        self.assertEqual(restored["attachments"], record["attachments"])
        self.assertEqual(self.canonical(), original)
        self.assertEqual(self.tree(self.root / "attachments"), original_tree)

    def test_new_images_display_first_with_dense_numbers_without_changing_identities(self):
        def check(state, expected):
            record = self.record(state)
            projection = json.loads(Path(record["view_path"]).read_bytes())
            search_record = self.request("search", query="Report")["results"][0]
            for displayed in (record, projection, search_record):
                self.assertEqual(
                    [(item["name"], item["number"], item["display_number"])
                     for item in displayed["attachments"]], expected
                )
            canonical = self.canonical()["bookmarks"][0]
            self.assertTrue(all("display_number" not in item for item in canonical["attachments"]))
            return canonical

        files = [("a.txt", 1, 1), ("b.txt", 2, 2)]
        first = check(self.attach({"a.txt": b"first file", "b.txt": b"second file"}), files)
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
            "AScY42YAAAAASUVORK5CYII="
        )
        image_first = [("photo.png", 3, 1), ("a.txt", 1, 2), ("b.txt", 2, 3)]
        with_image = check(self.attach({"photo.png": png}), image_first)
        self.assertEqual(with_image["attachments"][:2], first["attachments"])
        self.assertEqual(with_image["attachments"][2]["kind"], "image")
        locked = check(self.attach({".~lock.Отчёт.docx#": b"editor lock"}), image_first)
        self.assertEqual(locked["attachments"][:3], with_image["attachments"])
        self.assertEqual(locked["attachments"][3]["number"], 4)
        state = self.request("attachments-begin", id=self.identifier, session="visibility-test")
        (Path(self.record(state)["attachment_dir"]) / ".~lock.Отчёт.docx#").unlink()
        unlocked = check(self.request("attachments-end", id=self.identifier, session="visibility-test"),
                         image_first)
        self.assertEqual(unlocked["attachments"], with_image["attachments"])
        self.assertEqual(unlocked["next_attachment"], 5)
        self.assertEqual(check(self.request("undo"), image_first), locked)
        self.assertEqual(check(self.request("undo"), image_first), with_image)
        self.assertEqual(check(self.request("undo"), files), first)
        self.assertEqual(check(self.request("redo"), image_first), with_image)
        self.assertEqual((self.root / "attachments" / self.identifier / "photo.png").read_bytes(), png)

    def test_only_locks_produce_empty_display_not_empty_canonical_attachments(self):
        state = self.attach({name: name.encode() for name in self.LOCK_FILES})
        record = self.record(state)
        self.assertEqual(record["attachments"], [])
        self.assertEqual(json.loads(Path(record["view_path"]).read_bytes())["attachments"], [])
        self.assertEqual(len(self.canonical()["bookmarks"][0]["attachments"]), len(self.LOCK_FILES))
        self.assertEqual(len(list(Path(record["attachment_dir"]).iterdir())), len(self.LOCK_FILES))

    def test_expanded_search_excludes_nested_locks_but_keeps_dotfiles_and_directories(self):
        hidden = ("zqvx-top.LOCK", "tree/deeper/zqvx-child.lck",
                  "tree/.~LOCK.zqvx-editor#", "tree/.#zqvx-buffer")
        visible = (".ordinary-dotfile", "tree/.nested-dotfile", "tree/document.lock.txt",
                   "tree/folder.LOCK/inside-report.txt", "tree/.#directory/inside-notes.txt",
                   "tree/.~lock.directory#/inside-paper.txt", "tree/.lck/inside-book.txt")
        self.attach({name: name.encode() for name in hidden + visible},
                    directories=(".lock", "empty.LCK"))
        for query in hidden:
            with self.subTest(hidden=query):
                self.assertEqual(self.request("search", query=query, include_attachments=True)["results"], [])
        for query in visible + ("folder.LOCK", ".#directory", ".~lock.directory#", "empty.LCK"):
            with self.subTest(visible=query):
                result = self.request("search", query=query, include_attachments=True)
                self.assertEqual(result["mode"], "direct")
                self.assertEqual([item["id"] for item in result["results"]], [self.identifier])
                self.assertNotIn("zqvx-top.LOCK", [item["name"] for item in result["results"][0]["attachments"]])
        self.assertEqual(self.request("search", query="inside-report.txt")["results"], [])

    def test_archive_roundtrip_retains_lock_bytes_attachment_identities_and_metadata(self):
        self.attach({".lock": b"\x00owner\xff", "report.txt": b"report",
                     "tree/.#buffer": b"unsaved buffer", "tree/nested.LCK": b"nested owner",
                     "tree/.notes": b"notes", "folder.lock/document": b"inside directory"})
        canonical = self.canonical()
        original = canonical["bookmarks"][0]
        source_tree = self.tree(self.root / "attachments" / self.identifier)
        destination = self.base / "backup.zip"
        exported = self.request("export", path=str(destination), format="archive")
        self.assertEqual(exported["report"]["attachments"], len(original["attachments"]))
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["library"], canonical)
            self.assertTrue(all("display_number" not in item
                                for item in canonical["bookmarks"][0]["attachments"]))
            for relative, content in source_tree.items():
                if content is not None:
                    self.assertEqual(archive.read(f"attachments/{self.identifier}/{relative}"), content)
        target_root, target_view = self.base / "restored", self.base / "restored-view"
        imported = backend.dispatch({"action": "import", "path": str(destination)}, target_root, target_view)
        restored = next(item for item in self.canonical(target_root)["bookmarks"] if item["kind"] == "bookmark")
        # Import deliberately remaps bookmark IDs/parents into a new container;
        # attachment identities and all remaining bookmark metadata are lossless.
        for key in original.keys() - {"id", "parent"}:
            self.assertEqual(restored[key], original[key], key)
        self.assertEqual(self.tree(target_root / "attachments" / restored["id"]), source_tree)
        displayed = next(item for item in imported["bookmarks"] if item["id"] == restored["id"])
        self.assertEqual([item["number"] for item in displayed["attachments"]],
                         [item["number"] for item in original["attachments"] if item["name"] != ".lock"])
        self.assertNotIn(".lock", [item["name"] for item in displayed["attachments"]])
        self.assertEqual([item["display_number"] for item in displayed["attachments"]],
                         list(range(1, len(displayed["attachments"]) + 1)))
        self.assertEqual(json.loads(Path(displayed["view_path"]).read_bytes())["attachments"],
                         displayed["attachments"])
        self.assertEqual(self.canonical(), canonical)
        self.assertEqual(self.tree(self.root / "attachments" / self.identifier), source_tree)

    def test_hidden_lock_names_do_not_bypass_symlink_validation(self):
        self.attach({"tree/report.txt": b"report"})
        target = self.base / "outside.txt"
        target.write_bytes(b"private")
        for name in ("secret.lock", "tree/.#secret"):
            with self.subTest(name=name):
                link = self.root / "attachments" / self.identifier / name
                try:
                    link.symlink_to(target)
                except OSError as error:
                    if getattr(error, "winerror", None) == 1314 or error.errno in (errno.ENOSYS, errno.ENOTSUP):
                        self.skipTest(f"Symlink creation is unavailable: {error}")
                    raise
                try:
                    for request in ({"action": "state"},
                                    {"action": "search", "query": "secret", "include_attachments": True}):
                        with self.assertRaises(backend.BookmarkError):
                            backend.dispatch(request, self.root, self.view)
                    self.assertEqual(target.read_bytes(), b"private")
                finally:
                    link.unlink()


if __name__ == "__main__":
    unittest.main()
