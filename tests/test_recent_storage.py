"""Explicit access ordering remains separate from bookmark transactions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from byazi import backend


class RecentStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "library"
        self.view = self.base / "view"

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def create(self, title, **fields):
        return self.request("create", title=title, **fields)["focus"]

    def results(self, query=""):
        return [item["id"] for item in self.request("search", query=query)["results"]]

    def test_open_order_persists_without_changing_metadata_history_or_projection(self):
        alpha = self.create("Alpha guide")
        beta = self.create("Beta guide")
        charlie = self.create("Charlie guide")
        delta = self.create("Delta guide")
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        projection = {path: path.read_bytes() for path in self.view.rglob("*.bookmark")}
        self.assertEqual(self.results(), [alpha, beta, charlie, delta])
        with mock.patch.object(backend.time, "time", return_value=1):
            self.assertEqual(self.request("opened", id=charlie), {"id": charlie})
            self.assertEqual(self.request("opened", id=beta), {"id": beta})
        self.assertEqual(self.results(), [beta, charlie, alpha, delta])
        self.assertEqual(self.results("guide"), [beta, charlie, alpha, delta])
        # A new Library object reloads persisted ordering, independent of clocks.
        with backend.Library(self.root, self.base / "second-view") as library:
            self.assertEqual([item["id"] for item in library.search("")["results"]],
                             [beta, charlie, alpha, delta])
        with mock.patch.object(backend.time, "time", return_value=-100):
            self.request("opened", id=charlie)
        self.assertEqual(self.results(), [charlie, beta, alpha, delta])
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual({path: path.read_bytes() for path in projection}, projection)
        self.assertEqual(json.loads((self.root / ".recent.json").read_text())["sequence"], 3)

    def test_tag_facets_stay_alphabetical_and_searching_does_not_record_opens(self):
        tags = self.request("tag-add", name="Zulu", key="z")["tags"]
        zulu = tags[0]["id"]
        tags = self.request("tag-add", name="Alpha", key="a")["tags"]
        alpha_tag = next(tag["id"] for tag in tags if tag["name"] == "Alpha")
        both = self.create("Alpha record", tags=[zulu, alpha_tag])
        z_only = self.create("Zulu record", tags=[zulu])
        other = self.create("Other record", tags=[alpha_tag])
        self.request("opened", id=z_only)
        activity = (self.root / ".recent.json").read_bytes()
        initial = self.request("search", query="")
        self.assertEqual([tag["name"] for tag in initial["tags"]], ["Alpha", "Zulu"])
        self.assertEqual([item["id"] for item in initial["results"]], [z_only, both, other])
        selected = self.request("search", query="z")
        self.assertEqual([item["id"] for item in selected["results"]], [z_only, both])
        self.assertEqual([tag["name"] for tag in selected["tags"]], ["Alpha"])
        self.assertEqual(self.results("z a"), [both])
        self.assertEqual(self.results("z record"), [z_only, both])
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)

    def test_fuzzy_score_precedes_recency_and_ties_use_recency(self):
        first = self.create("axb")
        tied = self.create("ayb")
        worse = self.create("axxxb")
        self.request("opened", id=tied)
        self.request("opened", id=worse)
        result = self.request("search", query="ab")
        self.assertEqual(result["mode"], "fuzzy")
        self.assertEqual([item["id"] for item in result["results"]], [tied, first, worse])
        self.request("opened", id=first)
        self.assertEqual(self.results("ab"), [first, tied, worse])

    def test_opening_preserves_redo_and_survives_undo_redo(self):
        alpha = self.create("Alpha")
        beta = self.create("Beta")
        self.request("set", ids=[beta], field="description", value="Changed")
        self.request("undo")
        history = (self.root / ".history/state.json").read_bytes()
        metadata = (self.root / "library.json").read_bytes()
        self.request("opened", id=beta)
        activity = (self.root / ".recent.json").read_bytes()
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertTrue(self.request("state")["can_redo"])
        self.request("redo")
        self.assertEqual(self.results(), [beta, alpha])
        self.request("undo")
        self.assertEqual(self.results(), [beta, alpha])
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)

    def test_deleted_ids_never_resurrect_and_duplicates_do_not_inherit_activity(self):
        alpha = self.create("Alpha")
        beta = self.create("Beta")
        self.request("opened", id=beta)
        duplicate = self.request("duplicate", ids=[beta])["focus"]
        self.assertEqual(self.results(), [beta, alpha, duplicate])
        self.request("delete", ids=[beta])
        self.assertEqual(self.results(), [alpha, duplicate])
        before = (self.root / ".recent.json").read_bytes()
        with self.assertRaises(backend.BookmarkError):
            self.request("opened", id=beta)
        self.assertEqual((self.root / ".recent.json").read_bytes(), before)
        self.request("undo")
        self.assertEqual(self.results(), [beta, alpha, duplicate])
        self.request("redo")
        self.assertEqual(self.results(), [alpha, duplicate])
        self.request("opened", id=alpha)
        self.assertEqual(self.results(), [alpha, duplicate])

    def test_folder_open_and_pending_attachment_edit_do_not_mutate_history(self):
        folder = self.create("Folder/")
        child = self.create("Child", parent=folder)
        self.request("attachments-begin", id=child, session="recent-test")
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        # Even stale editor recovery belongs to normal requests, not opened.
        with mock.patch.object(backend, "_session_alive", return_value=False):
            self.assertEqual(self.request("opened", id=folder), {"id": folder})
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("attachments-end", id=child, session="recent-test")
        self.assertEqual(self.results(), [folder, child])

    def test_recent_activity_is_not_in_archive_or_snapshot_metadata(self):
        identifier = self.create("Example", link="https://example.test/")
        self.request("opened", id=identifier)
        self.request("set", ids=[identifier], field="description", value="Changed")
        for path in (self.root / ".history/snapshots").glob("*/library.json"):
            self.assertEqual(set(json.loads(path.read_text())), {"version", "bookmarks", "tags"})
            self.assertNotIn("opened", path.read_text())
        destination = self.base / "export.zip"
        self.request("export", path=str(destination), format="archive")
        with zipfile.ZipFile(destination) as archive:
            self.assertFalse(any("recent" in name for name in archive.namelist()))
        self.assertNotIn("opened", (self.root / "library.json").read_text())

    def test_malformed_recent_schema_is_rejected(self):
        identifier = self.create("Example")
        valid = {"version": 1, "sequence": 1, "opened": {identifier: 1}}
        invalid = [None, [], {}, dict(valid, version=True), dict(valid, sequence=True),
                   dict(valid, sequence=-1), dict(valid, opened=[]),
                   dict(valid, opened={identifier: 2}), dict(valid, opened={identifier: True}),
                   dict(valid, opened={identifier: 0}), dict(valid, opened={"../unsafe": 1}),
                   dict(valid, opened={identifier: 1, "other": 1})]
        path = self.root / ".recent.json"
        metadata = (self.root / "library.json").read_bytes()
        for state in invalid:
            with self.subTest(state=state):
                path.write_text(json.dumps(state))
                with self.assertRaises(backend.BookmarkError):
                    self.request("opened", id=identifier)
                self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        path.write_text(json.dumps(valid))
        self.assertEqual(self.request("opened", id=identifier), {"id": identifier})

    def test_recent_symlink_never_reads_or_overwrites_external_file(self):
        identifier = self.create("Example")
        outside = self.base / "external.json"
        outside.write_text('{"private":"untouched"}')
        path = self.root / ".recent.json"
        try:
            path.symlink_to(outside)
        except OSError:
            self.skipTest("Symlink creation is unavailable")
        with self.assertRaises(backend.BookmarkError):
            self.request("opened", id=identifier)
        self.assertEqual(outside.read_text(), '{"private":"untouched"}')
        self.assertTrue(path.is_symlink())


if __name__ == "__main__":
    unittest.main()
