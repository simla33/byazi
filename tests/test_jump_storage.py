"""Per-library bookmark jump activity never becomes canonical bookmark data."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from byazi import backend


HALF_LIFE = 7 * 24 * 60 * 60


class JumpStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "library"
        self.view = self.base / "view"
        self.clock = mock.patch.object(backend.time, "time", return_value=1000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def create(self, title, **fields):
        return self.request("create", title=title, **fields)["focus"]

    def results(self, query=""):
        return [record["id"] for record in self.request("jump", query=query)["results"]]

    def activity(self):
        return json.loads((self.root / ".recent.json").read_text())

    def unchanged_files(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.base.rglob("*")
                if path.is_file() and path.name not in {".lock", ".recent.json"}}

    def test_frequency_beats_recency_without_changing_search_order(self):
        frequent = self.create("Zulu")
        recent = self.create("Alpha")
        unseen = self.create("Unseen")
        self.request("opened", id=frequent)
        for _ in range(3):
            self.request("interacted", ids=[frequent])
        self.now.return_value += 1
        self.request("opened", id=recent)
        self.assertEqual(self.results(), [frequent, recent])
        self.assertEqual([record["id"] for record in self.request("search")["results"]],
                         [recent, frequent, unseen])
        self.assertEqual(self.activity()["sequence"], 2)
        self.assertAlmostEqual(self.activity()["interactions"][frequent]["score"], 4)

    def test_decay_and_backwards_clock_share_the_same_score(self):
        old = self.create("Old")
        fresh = self.create("Fresh")
        for _ in range(4):
            self.request("interacted", ids=[old])
        self.now.return_value += 3 * HALF_LIFE
        self.request("interacted", ids=[fresh])
        self.assertEqual(self.results(), [fresh, old])
        self.request("interacted", ids=[old])
        self.assertEqual(self.activity()["interactions"][old]["score"], 1.5)
        self.assertEqual(self.results(), [old, fresh])
        self.now.return_value -= HALF_LIFE
        self.assertEqual(self.results(), [old, fresh])
        self.request("interacted", ids=[old])
        self.assertEqual(self.activity()["interactions"][old]["score"], 2.5)
        self.now.return_value = -100
        self.request("opened", id=fresh)
        self.assertEqual(self.activity()["interactions"][fresh], {"score": 2, "last": 0})

    def test_legacy_opened_candidates_migrate_only_on_activity_write(self):
        first = self.create("First")
        second = self.create("Second")
        folder = self.create("Folder/")
        self.create("Unvisited")
        path = self.root / ".recent.json"
        legacy = {"version": 1, "sequence": 4,
                  "opened": {first: 1, second: 2, folder: 3, "deleted": 4}}
        path.write_text(json.dumps(legacy))
        before = path.read_bytes()
        self.assertEqual(self.results(), [folder, second, first])
        self.assertEqual(path.read_bytes(), before)
        self.request("interacted", ids=[first])
        state = self.activity()
        self.assertEqual(state["version"], 2)
        self.assertEqual(state["sequence"], legacy["sequence"])
        self.assertEqual(state["opened"], legacy["opened"])
        self.assertEqual(state["interactions"], {first: {"score": 1, "last": 1000}})
        self.assertEqual(self.results(), [first, folder, second])

    def test_fuzzy_quality_precedes_frequency_and_ties_use_activity(self):
        compact = self.create("axb")
        tied = self.create("axb")
        worse = self.create("axxxb")
        direct = self.create("Long prefix ab")
        self.request("interacted", ids=[compact, tied, worse, direct])
        self.request("interacted", ids=[tied, worse])
        self.request("interacted", ids=[worse])
        self.assertEqual(self.results("ab"), [direct, tied, compact, worse])
        self.request("opened", id=compact)
        self.assertEqual(self.results("ab"), [direct, compact, tied, worse])

    def test_jump_uses_literal_tag_letters_cyrillic_links_and_folder_paths(self):
        tag = self.request("tag-add", name="Shortcut", key="a")["tags"][0]["id"]
        tagged = self.create("Other", tags=[tag], description="needle")
        literal = self.create("Alpha")
        cyrillic = self.create("Привет мир")
        folder = self.create("Reference/")
        nested = self.create("Nested", parent=folder)
        linked = self.create("Remote", link="https://example.test/needle")
        self.request("interacted", ids=[tagged, literal, cyrillic, nested, linked])
        result = self.request("jump", query="a")
        self.assertIn(literal, [record["id"] for record in result["results"]])
        self.assertNotIn(tagged, [record["id"] for record in result["results"]])
        self.assertEqual((result["mode"], result["tags"], result["tag_keys"], result["text"]),
                         ("jump", [], [], "a"))
        self.assertEqual(self.results("ПРВТ"), [cyrillic])
        self.assertEqual(self.results("reference"), [nested])
        self.assertEqual(self.results("needle"), [linked])
        self.assertEqual(self.results("nothing matches"), [])
        self.assertEqual(self.results("  "), self.results())

    def test_renames_moves_and_deletion_follow_identity_without_inheritance(self):
        identifier = self.create("Before")
        folder = self.create("Destination/")
        self.request("opened", id=identifier)
        self.request("set", ids=[identifier], field="title", value="After")
        self.request("move", ids=[identifier], parent=folder)
        duplicate = self.request("duplicate", ids=[identifier])["focus"]
        self.assertEqual(self.results("After Destination"), [identifier])
        self.assertNotIn(duplicate, self.results())
        self.request("delete", ids=[identifier])
        self.assertEqual(self.results(), [])
        self.request("undo")
        self.assertEqual(self.results(), [identifier])
        self.request("redo")
        self.assertEqual(self.results(), [])

    def test_interactions_validate_whole_batch_deduplicate_and_write_once(self):
        first = self.create("First")
        second = self.create("Second")
        folder = self.create("Folder/")
        with mock.patch.object(backend, "_atomic", wraps=backend._atomic) as atomic:
            self.assertEqual(self.request("interacted", ids=[first, folder, first, second]),
                             {"ids": [first, folder, second]})
        self.assertEqual(atomic.call_count, 1)
        self.assertEqual(atomic.call_args.args[0], self.root / ".recent.json")
        self.assertEqual(self.activity(), {"version": 2, "sequence": 0, "opened": {},
                         "interactions": {first: {"score": 1, "last": 1000},
                                          folder: {"score": 1, "last": 1000},
                                          second: {"score": 1, "last": 1000}}})
        before = (self.root / ".recent.json").read_bytes()
        for identifiers in (None, "bad", [], [first, "missing"], [first, "../bad"],
                            [first, None], [first, {}]):
            with self.subTest(ids=identifiers), self.assertRaises(backend.BookmarkError):
                self.request("interacted", ids=identifiers)
            self.assertEqual((self.root / ".recent.json").read_bytes(), before)
        self.request("opened", id=folder)
        self.assertEqual(self.activity()["interactions"][folder], {"score": 2, "last": 1000})
        self.assertEqual(self.results(), [folder, first, second])

    def test_used_folders_rank_and_restore_without_exposing_unvisited_folders(self):
        folder = self.create("Used folder/")
        unvisited = self.create("Unvisited folder/")
        bookmark = self.create("Bookmark")
        self.assertEqual(self.results(), [])
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        self.request("opened", id=folder)
        result = self.request("jump", query="")
        self.assertEqual([(record["id"], record["kind"]) for record in result["results"]],
                         [(folder, "folder")])
        for _ in range(2):
            self.request("interacted", ids=[bookmark])
        self.assertEqual(self.results(), [bookmark, folder])
        for _ in range(2):
            self.request("opened", id=folder)
        self.assertEqual(self.results(), [folder, bookmark])
        self.assertNotIn(unvisited, self.results())
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("set", ids=[folder], field="title", value="Renamed folder")
        self.assertEqual(self.results("renamed"), [folder])
        self.request("delete", ids=[folder])
        self.assertEqual(self.results(), [bookmark])
        self.request("undo")
        self.assertEqual(self.results(), [folder, bookmark])
        duplicate = self.request("duplicate", ids=[folder])["focus"]
        self.assertNotIn(duplicate, self.results())

    def test_malformed_v2_is_rejected_without_writing_any_files(self):
        identifier = self.create("Example")
        self.request("opened", id=identifier)
        valid = self.activity()
        invalid = [dict(valid, version=3), dict(valid, version=True),
                   {key: value for key, value in valid.items() if key != "interactions"},
                   dict(valid, interactions=[]), dict(valid, interactions={"../bad": {"score": 1, "last": 0}})]
        for event in (None, [], {}, {"score": True, "last": 0}, {"score": 0, "last": 0},
                      {"score": -1, "last": 0}, {"score": float("nan"), "last": 0},
                      {"score": float("inf"), "last": 0}, {"score": 10 ** 400, "last": 0},
                      {"score": 1, "last": True}, {"score": 1, "last": -1},
                      {"score": 1, "last": float("nan")}, {"score": 1, "last": float("inf")},
                      {"score": 1, "last": "today"}):
            invalid.append(dict(valid, interactions={identifier: event}))
        path = self.root / ".recent.json"
        unchanged = self.unchanged_files()
        for state in invalid:
            with self.subTest(state=state):
                path.write_text(json.dumps(state))
                before = path.read_bytes()
                for action, fields in (("jump", {}), ("opened", {"id": identifier}),
                                       ("interacted", {"ids": [identifier]})):
                    with self.assertRaises(backend.BookmarkError):
                        self.request(action, **fields)
                    self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.unchanged_files(), unchanged)
        path.write_text(json.dumps(valid))
        self.assertEqual(self.results(), [identifier])

    def test_failed_atomic_write_keeps_activity_and_memory_unchanged(self):
        identifier = self.create("Example")
        self.request("opened", id=identifier)
        before = (self.root / ".recent.json").read_bytes()
        with backend.Library(self.root, self.view) as library:
            state = copy.deepcopy(library.recent)
            with mock.patch.object(backend, "_atomic", side_effect=OSError("write failed")):
                with self.assertRaises(OSError):
                    library.interacted([identifier])
            self.assertEqual(library.recent, state)
        self.assertEqual((self.root / ".recent.json").read_bytes(), before)

    def test_activity_and_queries_do_not_recover_pending_edits_or_write_other_files(self):
        identifier = self.create("Example")
        self.request("attachments-begin", id=identifier, session="jump-test")
        before = self.unchanged_files()
        with mock.patch.object(backend, "_session_alive", return_value=False):
            self.request("opened", id=identifier)
            self.request("interacted", ids=[identifier])
            activity = (self.root / ".recent.json").read_bytes()
            self.assertEqual(self.results(), [identifier])
            self.assertEqual(self.results("missing"), [])
            for query in (None, 42, "bad\x00query"):
                with self.assertRaises(backend.BookmarkError):
                    self.request("jump", query=query)
            self.assertEqual((self.root / ".recent.json").read_bytes(), activity)
        self.assertEqual(self.unchanged_files(), before)

    def test_library_isolation_without_zoxide_or_external_files(self):
        identifier = self.create("Example")
        other_root = self.base / "other-library"
        other_view = self.base / "other-view"
        other_root.mkdir()
        (other_root / "library.json").write_bytes((self.root / "library.json").read_bytes())
        external = self.base / "zoxide-data"
        external.mkdir()
        sentinel = external / "db.zo"
        sentinel.write_bytes(b"unrelated system database")
        with mock.patch.dict("os.environ", {"_ZO_DATA_DIR": str(external)}):
            self.request("opened", id=identifier)
            self.assertEqual(self.results(), [identifier])
            self.assertEqual(backend.dispatch({"action": "jump"}, other_root, other_view)["results"], [])
            self.assertFalse((other_root / ".recent.json").exists())
        self.assertEqual(sentinel.read_bytes(), b"unrelated system database")
        self.assertEqual(list(external.iterdir()), [sentinel])

    def test_symlink_activity_is_never_read_or_replaced(self):
        identifier = self.create("Example")
        target = self.base / "external.json"
        target.write_text('{"private": true}')
        activity = self.root / ".recent.json"
        try:
            activity.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable")
        for action, fields in (("jump", {}), ("interacted", {"ids": [identifier]})):
            with self.assertRaises(backend.BookmarkError):
                self.request(action, **fields)
        self.assertTrue(activity.is_symlink())
        self.assertEqual(target.read_text(), '{"private": true}')

    def test_scores_stay_out_of_records_snapshots_and_archives(self):
        identifier = self.create("Example")
        self.request("opened", id=identifier)
        self.request("interacted", ids=[identifier])
        record = self.request("jump")["results"][0]
        self.assertNotIn("score", record)
        self.assertNotIn("interactions", record)
        self.assertIn("view_path", record)
        self.request("set", ids=[identifier], field="description", value="Changed")
        for path in [self.root / "library.json", *(self.root / ".history/snapshots").glob("*/library.json")]:
            content = path.read_text()
            self.assertNotIn('"interactions"', content)
            self.assertNotIn('"score"', content)
        destination = self.base / "export.zip"
        self.request("export", path=str(destination), format="archive")
        with zipfile.ZipFile(destination) as archive:
            self.assertFalse(any("recent" in name for name in archive.namelist()))
            for name in archive.namelist():
                if name.endswith(".json"):
                    self.assertNotIn(b'"interactions"', archive.read(name))
                    self.assertNotIn(b'"score"', archive.read(name))


if __name__ == "__main__":
    unittest.main()
