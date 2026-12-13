"""Consumer-facing portable storage and local search edge cases."""
from __future__ import annotations

import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from byazi import backend as bookmarks


class BookmarkStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "library"
        self.view = self.base / "view"

    def request(self, action, **fields):
        return bookmarks.dispatch(dict(action=action, **fields), self.root, self.view)

    def create(self, title="Example", **fields):
        return self.request("create", title=title, **fields)["focus"]

    def record(self, identifier):
        return next(record for record in self.request("state")["bookmarks"] if record["id"] == identifier)

    def begin(self, identifier, session="test"):
        state = self.request("attachments-begin", id=identifier, session=session)
        return Path(next(record for record in state["bookmarks"] if record["id"] == identifier)["attachment_dir"])

    def end(self, identifier, session="test"):
        return self.request("attachments-end", id=identifier, session=session)

    def add_tag(self, name, **fields):
        previous = {tag["id"] for tag in self.request("state")["tags"]}
        return next(tag for tag in self.request("tag-add", name=name, **fields)["tags"]
                    if tag["id"] not in previous)

    def test_append_description_preserves_each_selection_and_undo(self):
        originals = ["First", "", "Already terminated\n"]
        ids = [self.create(f"Entry {index}", description=value) for index, value in enumerate(originals)]
        appended = "Clipboard text\nSecond line"
        expected = ["First\n" + appended, appended, "Already terminated\n" + appended]
        self.request("append-description", ids=ids, value=appended)
        self.assertEqual([self.record(identifier)["description"] for identifier in ids], expected)
        self.request("undo")
        self.assertEqual([self.record(identifier)["description"] for identifier in ids], originals)
        history = (self.root / ".history/state.json").read_bytes()
        self.request("append-description", ids=ids, value="")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("redo")
        self.assertEqual([self.record(identifier)["description"] for identifier in ids], expected)
        before = (self.root / "library.json").read_bytes()
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("append-description", ids=[ids[0], "missing"], value="Must not appear")
        self.assertEqual((self.root / "library.json").read_bytes(), before)

    def test_creation_tags_are_atomic_and_apply_only_to_the_requested_entry(self):
        programming = self.add_tag("Programming", key="p", color="#69BFFF")
        work = self.add_tag("Work", key="w", color="#FFB86C")
        tags = [work["id"], programming["id"], work["id"]]
        bookmark = self.create("Guide", tags=tags)
        self.assertEqual([tag["id"] for tag in self.record(bookmark)["tags"]],
                         [programming["id"], work["id"]])
        self.request("undo")
        self.assertEqual(self.request("state")["bookmarks"], [])
        self.request("redo")
        self.assertEqual(self.record(bookmark)["title"], "Guide")
        self.assertEqual(len(self.record(bookmark)["tags"]), 2)

        folder = self.create("Projects/Reference/", tags=tags)
        parent = self.record(folder)["parent"]
        self.assertEqual(self.record(parent)["tags"], [])
        self.assertEqual([tag["id"] for tag in self.record(folder)["tags"]],
                         [programming["id"], work["id"]])
        self.request("undo")
        self.assertEqual([record["id"] for record in self.request("state")["bookmarks"]], [bookmark])
        self.request("redo")
        self.assertEqual(len(self.record(folder)["tags"]), 2)

        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for invalid in ([programming["id"], "missing"], None, programming["id"], [None], [{}]):
            with self.subTest(tags=invalid):
                with self.assertRaises(bookmarks.BookmarkError):
                    self.create("Must not appear/Child/", tags=invalid)
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

    def test_bulk_rename_validates_all_names_and_undoes_as_one_transaction(self):
        first = self.create("First")
        second = self.create("Second")
        before = (self.root / "library.json").read_bytes()
        for invalid in ({"id": "missing", "title": "Bad"},
                        {"id": second, "title": None},
                        {"id": first, "title": "Duplicate"}):
            with self.assertRaises(bookmarks.BookmarkError):
                self.request("rename-many", names=[{"id": first, "title": "Changed"}, invalid])
            self.assertEqual((self.root / "library.json").read_bytes(), before)
        state = self.request("rename-many", names=[
            {"id": first, "title": "Renamed first"}, {"id": second, "title": ""},
        ])
        self.assertEqual(state["focus"], first)
        self.assertEqual(self.record(first)["title"], "Renamed first")
        self.assertEqual(self.record(second)["title"], "")
        self.request("undo")
        self.assertEqual(self.record(first)["title"], "First")
        self.assertEqual(self.record(second)["title"], "Second")
        self.request("redo")
        self.assertEqual(self.record(first)["title"], "Renamed first")
        self.assertEqual(self.record(second)["title"], "")

    def test_undo_restores_overwritten_deleted_and_nested_attachment_bytes(self):
        identifier = self.create()
        folder = self.begin(identifier)
        (folder / "keep.txt").write_bytes(b"original\x00bytes")
        (folder / "gone.bin").write_bytes(b"deleted bytes")
        (folder / "nested").mkdir()
        (folder / "nested/child").write_bytes(b"nested bytes")
        self.end(identifier)
        self.begin(identifier)
        (folder / "keep.txt").write_bytes(b"replacement")
        (folder / "gone.bin").unlink()
        shutil.rmtree(folder / "nested")
        self.end(identifier)
        self.request("undo")
        self.assertEqual((folder / "keep.txt").read_bytes(), b"original\x00bytes")
        self.assertEqual((folder / "gone.bin").read_bytes(), b"deleted bytes")
        self.assertEqual((folder / "nested/child").read_bytes(), b"nested bytes")
        self.request("redo")
        self.assertEqual((folder / "keep.txt").read_bytes(), b"replacement")
        self.assertFalse((folder / "gone.bin").exists())
        self.assertFalse((folder / "nested").exists())
        self.request("delete", ids=[identifier])
        self.assertFalse(folder.exists())
        self.request("undo")
        self.assertEqual((folder / "keep.txt").read_bytes(), b"replacement")

    def test_rename_swap_and_new_attachment_numbers_are_stable(self):
        identifier = self.create()
        folder = self.begin(identifier)
        (folder / "a").write_bytes(b"a")
        (folder / "b").write_bytes(b"b")
        self.end(identifier)
        original = {item["name"]: item["number"] for item in self.record(identifier)["attachments"]}
        self.begin(identifier)
        (folder / "a").rename(folder / "temporary")
        (folder / "b").rename(folder / "a")
        (folder / "temporary").rename(folder / "b")
        self.end(identifier)
        renamed = {item["name"]: item["number"] for item in self.record(identifier)["attachments"]}
        self.assertEqual(renamed, {"a": original["b"], "b": original["a"]})
        self.request("attachments-clear", ids=[identifier])
        self.begin(identifier)
        (folder / "new").write_bytes(b"new")
        self.end(identifier)
        self.assertGreater(self.record(identifier)["attachments"][0]["number"], max(original.values()))

    def test_noop_modal_preserves_redo_and_does_not_push_history(self):
        identifier = self.create()
        self.request("set", ids=[identifier], field="title", value="Changed")
        self.request("undo")
        self.begin(identifier)
        history_path = self.root / ".history/state.json"
        before = json.loads(history_path.read_text())
        self.end(identifier)
        after = json.loads(history_path.read_text())
        self.assertEqual(before["undo"], after["undo"])
        self.assertEqual(before["redo"], after["redo"])
        self.assertIsNone(after["pending"])
        self.assertTrue(self.request("state")["can_redo"])

    def test_edit_ownership_session_exit_and_stale_owner_recovery(self):
        identifier = self.create()
        owner = self.base / "owner"
        owner.mkdir()
        folder = self.begin(identifier, str(owner))
        (folder / "first").write_bytes(b"first")
        with self.assertRaises(bookmarks.BookmarkError):
            self.begin(identifier, "other")
        with self.assertRaises(bookmarks.BookmarkError):
            self.end(identifier, "other")
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("delete", ids=[identifier])
        self.request("session-end", session="other")
        self.assertEqual(self.record(identifier)["attachments"], [])
        owner.rmdir()
        self.begin(identifier, "replacement")
        self.assertEqual(self.record(identifier)["attachments"][0]["name"], "first")
        (folder / "second").write_bytes(b"second")
        self.request("session-end", session="replacement")
        self.assertEqual(len(self.record(identifier)["attachments"]), 2)
        self.request("session-end", session="replacement")
        self.request("undo")
        self.assertEqual([item["name"] for item in self.record(identifier)["attachments"]], ["first"])

    def test_dead_owner_recovers_even_when_its_runtime_directory_survives(self):
        identifier = self.create()
        owner = self.base / "orphaned-runtime"
        owner.mkdir()
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                              stdin=subprocess.PIPE) as child:
            created = bookmarks.psutil.Process(child.pid).create_time()
            (owner / "owner.json").write_text(json.dumps({"pid": child.pid, "created": created}))
            folder = self.begin(identifier, str(owner))
            (folder / "recovered.txt").write_text("survived terminal close")
            child.communicate(timeout=5)
        self.assertEqual(self.record(identifier)["attachments"][0]["name"], "recovered.txt")
        self.begin(identifier, "new-session")
        self.end(identifier, "new-session")
        self.assertTrue(owner.exists())
        self.assertEqual(self.record(identifier)["attachments"][0]["name"], "recovered.txt")
        self.assertEqual((folder / "recovered.txt").read_text(), "survived terminal close")

    def test_tag_collisions_edits_assignments_and_undo(self):
        identifier = self.create()
        first = self.add_tag("Alpha", key="", color="#AABBCC")
        second = self.add_tag("Alpha", key="a")
        third = self.add_tag("Alpha", key="a")
        self.assertEqual([first["key"], second["key"], third["key"]], ["a", "l", "p"])
        self.assertEqual(len({first["color"], second["color"], third["color"]}), 3)
        with self.assertRaises(bookmarks.BookmarkError):
            self.add_tag("Conflict", color="#aabbcc")
        self.request("tag-assign", ids=[identifier], tag=first["id"])
        self.request("tag-assign", ids=[identifier], tag=second["id"])
        self.request("tag-remove", ids=[identifier], tag=second["id"])
        self.assertEqual([tag["id"] for tag in self.record(identifier)["tags"]], [first["id"]])
        edited = next(tag for tag in self.request("tag-edit", id=first["id"], name="Renamed",
                                                 color="#112233")["tags"] if tag["id"] == first["id"])
        self.assertEqual(edited["key"], first["key"])
        self.request("tag-delete", id=first["id"])
        self.assertEqual(self.record(identifier)["tags"], [])
        self.request("undo")
        self.assertEqual(self.record(identifier)["tags"][0]["color"], "#112233")
        self.request("undo")
        self.assertEqual(self.record(identifier)["tags"][0]["name"], "Alpha")

    def test_multiletter_keys_match_whole_leading_tokens_and_edit_without_reassignment(self):
        short = self.add_tag("Short", key="a")
        long = self.add_tag("Long", key="ai")
        digit = self.add_tag("Number", key="12")
        self.assertEqual([short["key"], long["key"], digit["key"]], ["a", "ai", "12"])
        short_page = self.create("Short page", tags=[short["id"]])
        long_page = self.create("Long page", tags=[long["id"]])
        both = self.create("Shared page", tags=[short["id"], long["id"], digit["id"]])
        literal = self.create("air ai")
        for query, keys, expected in (
                ("a", ["a"], {short_page, both}),
                ("ai", ["ai"], {long_page, both}),
                (" \ta\tai  12 ai ", ["a", "ai", "12"], {both}),
                ("air ai", [], {literal}),
                ("ai shared", ["ai"], {both})):
            with self.subTest(query=query):
                result = self.request("search", query=query)
                self.assertEqual(result["tag_keys"], keys)
                self.assertEqual({item["id"] for item in result["results"]}, expected)
        self.assertEqual(self.request("search", query="air ai")["text"], "air ai")
        before = json.loads((self.root / "library.json").read_text())["bookmarks"]
        edited = next(tag for tag in self.request("tag-edit", id=long["id"], key="ai2")["tags"]
                      if tag["id"] == long["id"])
        self.assertEqual(edited, dict(long, key="ai2"))
        self.assertEqual(json.loads((self.root / "library.json").read_text())["bookmarks"], before)
        self.assertEqual(self.request("search", query="ai")["tag_keys"], [])
        self.assertEqual({item["id"] for item in self.request("search", query="ai2")["results"]},
                         {long_page, both})
        self.request("undo")
        self.assertEqual(self.request("search", query="ai")["tag_keys"], ["ai"])
        self.request("redo")
        self.assertEqual(self.request("search", query="ai2")["tag_keys"], ["ai2"])
        collision = self.add_tag("Long collision", key="ai2")
        self.assertEqual(collision["key"], "l")

    def test_multiletter_search_tracks_manual_and_dynamic_inherited_tags(self):
        short = self.add_tag("Short", key="a")
        long = self.add_tag("Long", key="ai")
        folder = self.create("Parent/", tags=[long["id"]])
        child = self.create("Child", parent=folder, tags=[short["id"]])
        self.request("folder-inherit-tags", id=folder, mode="nested")
        result = self.request("search", query="a ai")
        self.assertEqual([item["id"] for item in result["results"]], [child])
        tags = {tag["key"]: (tag["manual"], tag.get("inherited", False))
                for tag in result["results"][0]["tags"]}
        self.assertEqual(tags, {"a": (True, False), "ai": (False, True)})
        self.request("tag-assign", ids=[child], tag=long["id"])
        self.request("folder-inherit-tags", id=folder, mode="off")
        self.assertEqual([item["id"] for item in self.request("search", query="a ai")["results"]], [child])
        self.request("tag-remove", ids=[child], tag=long["id"])
        self.assertEqual(self.request("search", query="a ai")["results"], [])
        self.request("folder-inherit-tags", id=folder, mode="nested")
        self.request("tag-edit", id=long["id"], key="ai2")
        self.assertEqual([item["id"] for item in self.request("search", query="a ai2")["results"]], [child])
        canonical = json.loads((self.root / "library.json").read_text())
        self.assertEqual(next(item["tags"] for item in canonical["bookmarks"] if item["id"] == child),
                         [short["id"]])

    def test_invalid_multiletter_shortcut_mutations_are_atomic_and_preserve_redo(self):
        tag = self.add_tag("Valid", key="ai")
        page = self.create("Original", tags=[tag["id"]])
        self.request("set", ids=[page], field="title", value="Restored")
        self.request("undo")
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for key in ("Ai", "a i", "a-i", "a_i", "a.i", "a\n", "a\x00", "é", "１２", 12, [], {}):
            for action, fields in (("tag-add", {"name": "Invalid"}),
                                   ("tag-edit", {"id": tag["id"], "name": "Must not change"})):
                with self.subTest(key=key, action=action):
                    with self.assertRaises(bookmarks.BookmarkError):
                        self.request(action, key=key, **fields)
                    self.assertEqual((self.root / "library.json").read_bytes(), before)
                    self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("redo")
        self.assertEqual(self.record(page)["title"], "Restored")

    def test_tags_are_alphabetical_across_views_search_renames_and_undo(self):
        identifier = self.create()
        zulu = self.add_tag("Zulu", key="a")
        beta = self.add_tag("beta", key="z")
        alpha = self.add_tag("Alpha", key="m")
        for tag in (beta, zulu, alpha):
            self.request("tag-assign", ids=[identifier], tag=tag["id"])

        def check_order(expected):
            state = self.request("state")
            self.assertEqual([tag["id"] for tag in state["tags"]], expected)
            self.assertEqual([tag["id"] for tag in state["bookmarks"][0]["tags"]], expected)
            projection = json.loads(Path(state["bookmarks"][0]["view_path"]).read_text(encoding="utf-8"))
            self.assertEqual([tag["id"] for tag in projection["tags"]], expected)
            for expanded in (False, True):
                result = self.request("search", query="", include_attachments=expanded)
                self.assertEqual([tag["id"] for tag in result["tags"]], expected)
                self.assertEqual([tag["id"] for tag in result["results"][0]["tags"]], expected)
                rows = bookmarks.search_lines(result).splitlines()
                self.assertEqual([row.split("\t")[1] for row in rows[:-1]], expected)

        check_order([alpha["id"], beta["id"], zulu["id"]])
        self.request("tag-edit", id=zulu["id"], name="aardvark")
        check_order([zulu["id"], alpha["id"], beta["id"]])
        self.request("undo")
        check_order([alpha["id"], beta["id"], zulu["id"]])

    def test_multiple_tags_are_conjunctive_and_direct_matches_exclude_fuzzy(self):
        first = self.add_tag("Research", key="r")
        second = self.add_tag("Work", key="w")
        exact = self.create("Python", description="language documentation")
        fuzzy = self.create("Pythagorean notation", description="language documentation")
        other = self.create("Python unrelated")
        self.request("tag-assign", ids=[exact, fuzzy, other], tag=first["id"])
        self.request("tag-assign", ids=[exact, fuzzy], tag=second["id"])
        result = self.request("search", query="r w python")
        self.assertEqual(result["mode"], "direct")
        self.assertEqual([item["id"] for item in result["results"]], [exact])
        result = self.request("search", query="r w pytn")
        self.assertEqual(result["mode"], "fuzzy")
        self.assertEqual(result["results"][0]["id"], exact)
        self.assertNotIn(other, [item["id"] for item in result["results"]])
        result = self.request("search", query="r w language documentation")
        self.assertEqual({item["id"] for item in result["results"]}, {exact, fuzzy})
        self.assertEqual(self.request("search", query="r w impossible")["results"], [])
        self.assertEqual(self.request("search", query="")["mode"], "tags")

    def test_search_facets_follow_tag_intersections_and_text(self):
        live = self.add_tag("Live", key="l")
        work = self.add_tag("Work", key="w")
        ai = self.add_tag("AI", key="a")
        unused = self.add_tag("Unused", key="u")
        shared = self.create("Alpha shared", tags=[live["id"], work["id"]])
        alone = self.create("Bravo solo", tags=[live["id"]])
        self.create("Charlie unrelated", tags=[ai["id"]])
        self.assertEqual({tag["id"] for tag in self.request("search", query="")["tags"]},
                         {live["id"], work["id"], ai["id"], unused["id"]})
        result = self.request("search", query="l")
        self.assertEqual([record["id"] for record in result["results"]], [shared, alone])
        self.assertEqual([tag["id"] for tag in result["tags"]], [work["id"]])
        self.assertEqual([tag["id"] for tag in self.request("search", query="l l ")["tags"]], [work["id"]])
        self.assertEqual(self.request("search", query="l w")["tags"], [])
        self.assertEqual([record["id"] for record in self.request("search", query="l w")["results"]], [shared])
        self.assertEqual(self.request("search", query="l bravo")["tags"], [])
        self.assertEqual(self.request("search", query="l impossible")["tags"], [])
        self.assertEqual([tag["id"] for tag in self.request("search", query="l alpshrd")["tags"]], [work["id"]])

    def test_extended_search_keeps_tag_intersection_for_nested_names_and_full_descriptions(self):
        research = self.add_tag("Research", key="r")
        work = self.add_tag("Work", key="w")
        description = "\n".join(["intro"] * 12 + ["orbital calibration"])
        matching = self.create("Plan", description=description)
        excluded = self.create("Other", description=description)
        for identifier in (matching, excluded):
            folder = self.begin(identifier)
            (folder / "measurements").mkdir()
            (folder / "measurements/spectra.CSV").write_text("galactic", encoding="utf-8")
            self.end(identifier)
        self.request("tag-assign", ids=[matching, excluded], tag=research["id"])
        self.request("tag-assign", ids=[matching], tag=work["id"])
        for query in ("r w orbital spectra.csv", "r w measurements/spectra.csv", "r w calibration"):
            with self.subTest(query=query):
                result = self.request("search", query=query, include_attachments=True)
                self.assertEqual(result["mode"], "direct")
                self.assertEqual([record["id"] for record in result["results"]], [matching])
        fuzzy = self.request("search", query="r w spctra.csv", include_attachments=True)
        self.assertEqual(fuzzy["mode"], "fuzzy")
        self.assertEqual([record["id"] for record in fuzzy["results"]], [matching])
        self.assertEqual(self.request("search", query="r w spectra.csv")["results"], [])
        self.assertEqual(self.request("search", query="r w galactic", include_attachments=True)["results"], [])
        tags = self.request("search", query="", include_attachments=True)
        self.assertEqual([tag["id"] for tag in tags["tags"]], [research["id"], work["id"]])

    def test_relocation_preserves_history_attachment_bytes_and_relative_storage(self):
        identifier = self.create("Movable")
        folder = self.begin(identifier)
        (folder / "file").write_bytes(b"portable")
        self.end(identifier)
        self.request("attachments-clear", ids=[identifier])
        old_root = self.root
        self.root = self.base / "relocated"
        old_root.rename(self.root)
        self.view = self.base / "new-view"
        self.request("undo")
        record = self.record(identifier)
        self.assertEqual(Path(record["attachments"][0]["path"]).read_bytes(), b"portable")
        for path in self.root.rglob("*.json"):
            self.assertNotIn(str(old_root), path.read_text())
        self.assertTrue(record["attachment_dir"].startswith(str(self.root)))

    def test_malformed_library_is_not_reset(self):
        self.create()
        path = self.root / "library.json"
        broken = b'{"version": 1, broken'
        path.write_bytes(broken)
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("state")
        self.assertEqual(path.read_bytes(), broken)
        path.unlink()
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("state")
        self.assertFalse(path.exists())

    def test_symlink_attachment_rejected_without_losing_pending_snapshot(self):
        identifier = self.create()
        folder = self.begin(identifier)
        external = self.base / "external"
        external.write_bytes(b"outside")
        try:
            (folder / "unsafe").symlink_to(external)
        except OSError as error:
            if sys.platform == "win32" and error.winerror == 1314:
                self.skipTest("Creating Windows symlinks requires Developer Mode or privilege")
            raise
        with self.assertRaises(bookmarks.BookmarkError):
            self.end(identifier)
        self.assertEqual(external.read_bytes(), b"outside")
        (folder / "unsafe").unlink()
        (folder / "safe").write_bytes(b"inside")
        self.end(identifier)
        self.assertEqual(self.record(identifier)["attachments"][0]["name"], "safe")

    def test_projection_metadata_is_ready_before_new_paths_become_visible(self):
        folder = self.create("Research/")
        first = self.create("Before")
        self.create("Nested note", parent=folder)
        initial = self.request("state")
        index = Path(initial["render_index"])
        publish = bookmarks._replace
        observed = []

        def publish_and_read(source, destination):
            publish(source, destination)
            path = Path(destination)
            if path.is_relative_to(self.view):
                # Model a render scheduled immediately by the filesystem event,
                # before dispatch has returned its response to the Lua caller.
                records = json.loads(index.read_text())
                record = json.loads(path.read_text())
                observed.append(records[str(path)]["title"])
                self.assertEqual(records[str(path)]["id"], record["id"])
                if record["parent"] == folder:
                    self.assertEqual(records[str(path.parent)]["title"], "Projects")

        with mock.patch.object(bookmarks, "_replace", side_effect=publish_and_read):
            self.request("set", ids=[first], field="title", value="After")
            self.request("set", ids=[folder], field="title", value="Projects")
            self.request("delete", ids=[first])
            self.request("undo")
        self.assertEqual(observed, ["After", "Nested note", "After"])
        self.assertEqual(self.record(first)["title"], "After")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Requires Linux file watcher events")
    def test_projection_watchers_never_see_temporary_entries_during_edits(self):
        import ctypes
        import os
        import struct

        folder = self.create("Research/")
        first = self.create("Alpha", parent=folder)
        second = self.create(".Hidden", parent=folder)
        attachments = self.begin(first)
        (attachments / ".private.txt").write_bytes(b"hidden attachment")
        self.end(first)
        states = [self.request("state")]
        baseline = (self.root / "library.json").read_bytes()

        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        watcher = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if watcher < 0:
            raise OSError(ctypes.get_errno(), "Cannot initialize file watcher")
        self.addCleanup(os.close, watcher)
        create, moved_to, delete, moved_from, close_write = 0x100, 0x80, 0x200, 0x40, 0x8
        for directory in (self.view, Path(self.record(folder)["view_path"])):
            if libc.inotify_add_watch(watcher, os.fsencode(directory),
                                      create | moved_to | delete | moved_from | close_write) < 0:
                raise OSError(ctypes.get_errno(), "Cannot watch bookmark directory")

        states.append(self.request("set", ids=[first], field="title", value="Renamed"))
        renamed = next(record for record in states[-1]["bookmarks"] if record["id"] == first)
        self.assertEqual(json.loads(Path(renamed["view_path"]).read_text())["title"], "Renamed")
        states.append(self.request("delete", ids=[second]))
        self.assertNotIn(second, states[-1]["visible"])
        states.append(self.request("undo"))
        self.assertIn(second, states[-1]["visible"])
        states.append(self.request("redo"))
        self.assertNotIn(second, states[-1]["visible"])
        states.append(self.request("undo"))
        states.append(self.request("undo"))
        self.assertEqual((self.root / "library.json").read_bytes(), baseline)
        self.assertEqual((attachments / ".private.txt").read_bytes(), b"hidden attachment")

        events = []
        while True:
            try:
                data = os.read(watcher, 65536)
            except BlockingIOError:
                break
            offset = 0
            while offset < len(data):
                _, mask, _, length = struct.unpack_from("iIII", data, offset)
                self.assertFalse(mask & 0x4000, "File watcher overflow would hide transient entries")
                name = os.fsdecode(data[offset + 16:offset + 16 + length].split(b"\0", 1)[0])
                if name:
                    events.append((mask, name))
                offset += 16 + length
        visible_names = {Path(record["view_path"]).name
                         for state in states for record in state["bookmarks"]}
        self.assertEqual({name for _, name in events} - visible_names, set())
        self.assertTrue(any(mask & moved_to for mask, _ in events))
        self.assertTrue(any(mask & delete for mask, _ in events))

    def test_projection_filter_matches_titles_only_without_mutating_library(self):
        first = self.create("Alpha", description="Hidden metadata needle")
        second = self.create("ALPHA")
        tag = self.add_tag("Needle")
        self.request("tag-assign", ids=[first], tag=tag["id"])
        canonical = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        state = self.request("state", view_filter=first)
        self.assertEqual(state["visible"], [])
        self.assertEqual(state["view_filter"], first)
        self.assertEqual(len(state["bookmarks"]), 2)
        self.assertEqual(list(self.view.glob("*.bookmark")), [])
        state = self.request("state", view_filter="alpha")
        self.assertEqual(set(state["visible"]), {first, second})
        self.assertEqual(len(list(self.view.glob("*.bookmark"))), 2)
        state = self.request("state", view_filter="Alpha")
        self.assertEqual(state["visible"], [first])
        self.assertEqual(len(list(self.view.glob("*.bookmark"))), 1)
        state = self.request("state", view_filter="needle")
        self.assertEqual(state["visible"], [])
        self.assertEqual(state["tags"], [tag])
        self.assertEqual((self.root / "library.json").read_bytes(), canonical)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("create", title="Must not be created", view_filter=None)
        self.assertEqual((self.root / "library.json").read_bytes(), canonical)
        state = self.request("state")
        self.assertEqual(state["view_filter"], "")
        self.assertEqual(set(state["visible"]), {first, second})
        self.assertEqual(len(list(self.view.glob("*.bookmark"))), 2)

    def test_duplicate_clones_bytes_and_clear_field_and_projection_are_safe(self):
        identifier = self.create("../../名前\x1b\nUnsafe", link="https://example.org", description="text")
        folder = self.begin(identifier)
        (folder / "file").write_bytes(b"source")
        self.end(identifier)
        clone = self.request("duplicate", ids=[identifier])["focus"]
        self.request("attachments-clear", ids=[identifier])
        self.assertEqual(Path(self.record(clone)["attachments"][0]["path"]).read_bytes(), b"source")
        self.request("set", ids=[clone], field="description", value="")
        record = self.record(clone)
        self.assertEqual(record["description"], "")
        self.assertNotIn("\x1b", record["title"])
        self.assertNotIn("/", record["view"])
        self.assertIn("名前", record["view"])
        path = Path(record["view_path"])
        before = path.stat().st_mtime_ns
        self.request("state")
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.request("set", ids=[clone], field="title", value="New")
        self.assertFalse(path.exists())
        self.assertTrue(Path(self.record(clone)["view_path"]).exists())
        tag = self.add_tag("Control\n\tname", color="#112233")
        self.request("tag-assign", ids=[clone], tag=tag["id"])
        lines = bookmarks.search_lines(self.request("search", query=""))
        self.assertEqual(len(lines.splitlines()), 3)
        for line in lines.splitlines():
            self.assertEqual(len(line.split("\t")), 3)
        self.assertEqual(bookmarks.search_lines(self.request("search", query="nonexistent")), "")

    def test_search_tag_styles_preserve_identity_and_contrast(self):
        tags = [
            {"id": "dark", "name": "Dark", "key": "d", "color": "#000000"},
            {"id": "light", "name": "Light", "key": "li", "color": "#FFFFFF"},
        ]
        result = {"tags": tags, "results": [{"id": "b1", "title": "Docs", "tags": tags}]}
        plain = bookmarks.search_lines(result, "no_bg")
        filled = bookmarks.search_lines(result, "with_bg")
        for output in (plain, filled):
            self.assertEqual([line.split("\t")[:2] for line in output.splitlines()],
                             [["tag", "dark"], ["tag", "light"], ["bookmark", "b1"]])
        for output, filled_style in ((plain, False), (filled, True)):
            for row, tag in zip(output.splitlines(), tags):
                label = row.split("\t", 2)[2]
                prefix, text = label.split("m", 1)
                codes = iter(map(int, prefix.removeprefix("\x1b[").split(";")))
                colors, reverse = {}, False
                for code in codes:
                    if code in (38, 48):
                        self.assertEqual(next(codes), 2)
                        colors[code] = tuple(next(codes) for _ in range(3))
                    elif code == 7:
                        reverse = True
                fg, bg = colors.get(38), colors.get(48)
                if reverse:
                    fg, bg = bg, fg
                color = (0, 0, 0) if tag["id"] == "dark" else (255, 255, 255)
                contrast = tuple(255 - channel for channel in color)
                self.assertEqual((fg, bg), (contrast, color) if filled_style else (color, None))
                self.assertEqual(text.split("\x1b", 1)[0],
                                 f" {tag['key']} " if filled_style else tag["key"])
        with self.assertRaises(bookmarks.BookmarkError):
            bookmarks.search_lines(result, "unsupported")

    def test_nested_folder_creation_projects_real_directories_without_metadata(self):
        projects = self.create("Work/Projects/", description="Current projects")
        state = self.request("state")
        work = next(record for record in state["bookmarks"] if record["title"] == "Work")
        self.assertEqual(state["focus"], None)
        self.assertEqual(work["kind"], "folder")
        self.assertIsNone(work["parent"])
        self.assertEqual(work["child_count"], 1)
        nested = self.record(projects)
        self.assertEqual(nested["parent"], work["id"])
        self.assertEqual(nested["folder_path"], "Work/")
        self.assertEqual(nested["description"], "Current projects")
        self.assertEqual(nested["child_count"], 0)
        self.assertTrue(Path(nested["view_path"]).is_dir())
        self.assertEqual(list(Path(nested["view_path"]).iterdir()), [])
        leaf = self.create("Reference/Guide", parent=projects, link="https://example.org")
        record = self.record(leaf)
        self.assertEqual(record["kind"], "bookmark")
        self.assertEqual(record["title"], "Reference/Guide")
        self.assertEqual(record["folder_path"], "Work/Projects/")
        self.assertEqual(Path(record["view_path"]).parent, Path(nested["view_path"]))
        self.assertEqual(json.loads(Path(record["view_path"]).read_text())["parent"], projects)
        self.assertEqual(self.record(projects)["child_count"], 1)
        self.assertFalse(any(path.name.startswith(".") for path in self.view.rglob("*")))
        sibling = self.create("Work/Archive/")
        self.assertEqual(self.record(sibling)["parent"], work["id"])
        self.assertEqual(self.record(work["id"])["child_count"], 2)
        canonical = json.loads((self.root / "library.json").read_text())
        for record in canonical["bookmarks"]:
            self.assertNotIn("view_path", record)
            self.assertNotIn("folder_path", record)
        self.request("undo")
        self.assertNotIn(sibling, self.request("state")["visible"])

    def test_invalid_folder_requests_are_atomic_and_bookmark_slashes_are_literal(self):
        folder = self.create("Work/")
        leaf = self.create("A/B", parent=folder)
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        requests = [
            ("create", {"title": title}) for title in
            ("Work/", "/", "/absolute/", "New//Bad/", "New/../", "./", "Bad\\name/", "Bad\nname/")
        ]
        requests += [
            ("create", {"title": "No/", "link": "https://example.org"}),
            ("create", {"title": "No", "parent": "missing"}),
            ("create", {"title": "No/", "parent": leaf}),
            ("create", {"title": "No", "view_parent": []}),
            ("set", {"ids": [leaf, folder], "field": "link", "value": "https://example.org"}),
            ("set", {"ids": [folder], "field": "title", "value": ""}),
            ("set", {"ids": [folder], "field": "title", "value": "Other/"}),
            ("attachments-begin", {"id": folder, "session": "test"}),
            ("attachments-clear", {"ids": [leaf, folder]}),
        ]
        for action, fields in requests:
            with self.subTest(action=action, fields=fields):
                with self.assertRaises(bookmarks.BookmarkError):
                    self.request(action, **fields)
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        tag = self.add_tag("Folder", key="f")
        self.request("tag-assign", ids=[folder], tag=tag["id"])
        self.assertEqual(self.record(folder)["tags"], [dict(tag, manual=True)])
        self.request("set", ids=[folder], field="description", value="Useful folder")
        self.assertEqual(self.record(folder)["description"], "Useful folder")

    def test_moves_prune_selected_descendants_reject_cycles_and_preserve_redo(self):
        child = self.create("Source/Child/")
        source = self.record(child)["parent"]
        leaf = self.create("Document", parent=child)
        destination = self.create("Destination/")
        self.create("Source/", parent=destination)
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for ids, parent in (([source], source), ([source], child), ([source, leaf], child),
                            ([source], leaf), ([source], "missing"), ([source], destination),
                            ([source, "missing"], None)):
            with self.subTest(ids=ids, parent=parent):
                with self.assertRaises(bookmarks.BookmarkError):
                    self.request("move", ids=ids, parent=parent)
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        old_path = Path(self.record(child)["view_path"])
        moved = self.request("move", ids=[leaf, child, leaf], parent=destination)
        self.assertEqual(moved["focus"], child)
        self.assertEqual(self.record(child)["parent"], destination)
        self.assertEqual(self.record(leaf)["parent"], child)
        self.assertFalse(old_path.exists())
        self.request("undo")
        self.assertEqual(self.record(child)["parent"], source)
        history = (self.root / ".history/state.json").read_bytes()
        self.request("move", ids=[child, leaf], parent=source)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertTrue(self.request("state")["can_redo"])
        self.request("redo")
        self.assertEqual(self.record(child)["parent"], destination)
        self.request("move", ids=[child], parent=None)
        self.assertIsNone(self.record(child)["parent"])

    def test_folder_rename_swaps_keep_ids_subtrees_and_undo_paths(self):
        child = self.create("First/Child/")
        first = self.record(child)["parent"]
        second = self.create("Second/")
        leaf = self.create("Leaf", parent=child)
        old_path = Path(self.record(leaf)["view_path"])
        before = (self.root / "library.json").read_bytes()
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("set", ids=[first], field="title", value="Second")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.request("rename-many", names=[{"id": first, "title": "Second"}, {"id": second, "title": "First"}])
        self.assertEqual(self.record(first)["title"], "Second")
        self.assertEqual(self.record(second)["title"], "First")
        self.assertEqual(self.record(child)["parent"], first)
        self.assertEqual(self.record(leaf)["parent"], child)
        self.assertFalse(old_path.exists())
        self.assertEqual(self.record(leaf)["folder_path"], "Second/Child/")
        self.request("undo")
        self.assertTrue(old_path.is_file())
        self.request("redo")
        self.assertFalse(old_path.exists())
        self.request("set", ids=[child], field="title", value="Renamed")
        self.assertEqual(self.record(leaf)["folder_path"], "Second/Renamed/")

    def test_recursive_clone_delete_and_undo_preserve_attachment_bytes_and_numbers(self):
        child = self.create("Source/Child/")
        source = self.record(child)["parent"]
        leaf = self.create("Leaf", parent=child)
        tag = self.add_tag("Research", key="r")
        self.request("tag-assign", ids=[source, leaf], tag=tag["id"])
        attachment_dir = self.begin(leaf)
        (attachment_dir / "image.png").write_bytes(b"image bytes")
        (attachment_dir / "nested").mkdir()
        (attachment_dir / "nested/file").write_bytes(b"nested bytes")
        self.end(leaf)
        original = self.record(leaf)
        before_ids = set(self.request("state")["visible"])
        state = self.request("duplicate", ids=[leaf, source, child, source], parent=None)
        clone = next(record for record in state["bookmarks"] if record["id"] == state["focus"])
        new_records = [record for record in state["bookmarks"] if record["id"] not in before_ids]
        self.assertEqual(len(new_records), 3)
        self.assertEqual(clone["title"], "Source (copy)")
        self.assertEqual(clone["tags"], [dict(tag, manual=True)])
        cloned_child = next(record for record in new_records if record["parent"] == clone["id"])
        cloned_leaf = next(record for record in new_records if record["parent"] == cloned_child["id"])
        self.assertEqual(cloned_leaf["tags"], original["tags"])
        self.assertEqual(cloned_leaf["next_attachment"], original["next_attachment"])
        self.assertEqual([(item["number"], item["name"]) for item in cloned_leaf["attachments"]],
                         [(item["number"], item["name"]) for item in original["attachments"]])
        clone_dir = Path(cloned_leaf["attachment_dir"])
        self.assertEqual((clone_dir / "nested/file").read_bytes(), b"nested bytes")
        self.assertNotEqual((clone_dir / "image.png").stat().st_ino, (attachment_dir / "image.png").stat().st_ino)
        self.request("undo")
        self.assertFalse(clone_dir.exists())
        self.request("redo")
        self.assertEqual((clone_dir / "image.png").read_bytes(), b"image bytes")
        second_clone = self.request("duplicate", ids=[source])["focus"]
        self.assertEqual(self.record(second_clone)["title"], "Source (copy 2)")
        self.request("delete", ids=[leaf, source, child])
        self.assertFalse(attachment_dir.exists())
        self.assertEqual((clone_dir / "image.png").read_bytes(), b"image bytes")
        self.request("undo")
        self.assertEqual((attachment_dir / "nested/file").read_bytes(), b"nested bytes")
        self.assertEqual(self.record(leaf)["attachments"], original["attachments"])
        self.request("redo")
        self.assertFalse(attachment_dir.exists())

    def test_duplicate_destination_inside_source_is_finite_and_default_is_root(self):
        inner = self.create("Outer/Inner/")
        outer = self.record(inner)["parent"]
        leaf = self.create("Leaf", parent=inner)
        clone = self.request("duplicate", ids=[outer], parent=inner)["focus"]
        self.assertEqual(self.record(clone)["parent"], inner)
        self.assertEqual(len(self.request("state")["bookmarks"]), 6)
        copied_leaf = self.request("duplicate", ids=[leaf])["focus"]
        self.assertIsNone(self.record(copied_leaf)["parent"])
        before = (self.root / "library.json").read_bytes()
        with self.assertRaises(bookmarks.BookmarkError):
            self.request("duplicate", ids=[outer], parent=leaf)
        self.assertEqual((self.root / "library.json").read_bytes(), before)

    def test_scoped_filter_hides_whole_subtrees_but_keeps_other_branches(self):
        scoped = self.create("Scope/")
        upper = self.create("Alpha/", parent=scoped)
        hidden = self.create("ALPHA/", parent=scoped)
        upper_leaf = self.create("No match", parent=upper)
        hidden_leaf = self.create("Alpha child", parent=hidden)
        elsewhere = self.create("Elsewhere/")
        other_leaf = self.create("Other", parent=elsewhere)
        canonical = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        state = self.request("state", view_parent=scoped, view_filter="Alpha")
        self.assertEqual(state["view_parent"], scoped)
        self.assertEqual(set(state["visible"]), {scoped, upper, upper_leaf, elsewhere, other_leaf})
        records = {record["id"]: record for record in state["bookmarks"]}
        self.assertEqual(records[scoped]["child_count"], 2)
        for identifier, record in records.items():
            self.assertEqual(Path(record["view_path"]).exists(), identifier in state["visible"])
        self.assertEqual((self.root / "library.json").read_bytes(), canonical)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        insensitive = self.request("state", view_parent=scoped, view_filter="alpha")
        self.assertEqual(set(insensitive["visible"]), set(records))
        empty = self.request("state", view_parent=scoped, view_filter="unmatched")
        self.assertEqual(set(empty["visible"]), {scoped, elsewhere, other_leaf})
        for parent in ("missing", other_leaf):
            fallback = self.request("state", view_parent=parent, view_filter="Elsewhere")
            self.assertIsNone(fallback["view_parent"])
            self.assertEqual(set(fallback["visible"]), {elsewhere, other_leaf})
        restored = self.request("state", view_parent=scoped)
        self.assertEqual(set(restored["visible"]), set(records))
        deleted = self.request("delete", ids=[scoped], view_parent=scoped)
        self.assertIsNone(deleted["view_parent"])
        self.assertEqual(set(deleted["visible"]), {elsewhere, other_leaf})

    def test_nested_search_returns_folder_paths_and_keeps_tag_and_ranking_rules(self):
        folder = self.create("Research/")
        exact = self.create("Python", parent=folder)
        fuzzy = self.create("Pythagorean notation", parent=folder)
        untagged = self.create("Python other", parent=folder)
        research = self.add_tag("Research", key="r")
        work = self.add_tag("Work", key="w")
        self.request("tag-assign", ids=[folder, exact, fuzzy], tag=research["id"])
        self.request("tag-assign", ids=[folder, exact, fuzzy, untagged], tag=work["id"])
        result = self.request("search", query="r w python")
        self.assertEqual(result["mode"], "direct")
        self.assertEqual([record["id"] for record in result["results"]], [exact])
        self.assertEqual(result["results"][0]["folder_path"], "Research/")
        label = bookmarks.search_lines(result).splitlines()[-1].split("\t", 2)[2]
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", label).split(), ["r", "w", "Python"])
        self.assertTrue(Path(result["results"][0]["view_path"]).is_file())
        self.assertEqual(self.request("search", query="r w pytn")["mode"], "fuzzy")
        result = self.request("search", query="r research")
        self.assertEqual([record["id"] for record in result["results"]], [folder])
        self.assertTrue(Path(result["results"][0]["view_path"]).is_dir())

    def test_legacy_library_and_history_migrate_without_losing_bytes_or_redo(self):
        # A trailing slash in a pre-folder library remains an ordinary bookmark.
        identifier = self.create("Legacy bookmark")
        directory = self.begin(identifier)
        (directory / "file").write_bytes(b"portable old bytes")
        self.end(identifier)
        self.request("set", ids=[identifier], field="title", value="Changed")
        self.request("undo")
        for path in [self.root / "library.json", *self.root.glob(".history/snapshots/*/library.json")]:
            library = json.loads(path.read_text())
            for record in library["bookmarks"]:
                record.pop("kind")
                record.pop("parent")
                if record["id"] == identifier and record["title"] == "Legacy bookmark":
                    record["title"] = "Legacy/title/"
            path.write_text(json.dumps(library))
        old_snapshots = {path.relative_to(self.root): path.read_bytes()
                         for path in self.root.glob(".history/snapshots/*/library.json")}
        history = (self.root / ".history/state.json").read_bytes()
        old_root = self.root
        self.root = self.base / "relocated"
        old_root.rename(self.root)
        self.view = self.base / "relocated-view"
        record = self.record(identifier)
        self.assertEqual(record["kind"], "bookmark")
        self.assertIsNone(record["parent"])
        self.assertEqual(record["title"], "Legacy/title/")
        self.assertTrue(Path(record["view_path"]).is_file())
        self.assertEqual(Path(record["attachments"][0]["path"]).read_bytes(), b"portable old bytes")
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        for relative, content in old_snapshots.items():
            self.assertEqual((self.root / relative).read_bytes(), content)
        persisted = json.loads((self.root / "library.json").read_text())["bookmarks"][0]
        self.assertEqual((persisted["kind"], persisted["parent"]), ("bookmark", None))
        self.begin(identifier)
        self.end(identifier)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("redo")
        self.assertEqual(self.record(identifier)["title"], "Changed")
        self.request("undo")
        self.assertEqual(self.record(identifier)["title"], "Legacy/title/")
        self.request("undo")
        self.assertEqual(self.record(identifier)["attachments"], [])
        self.request("redo")
        self.assertEqual(Path(self.record(identifier)["attachments"][0]["path"]).read_bytes(), b"portable old bytes")
        for path in self.root.rglob("*.json"):
            self.assertNotIn(str(old_root), path.read_text())

    def test_corrupt_parent_structures_are_rejected_without_reset(self):
        child = self.create("Root/Child/")
        root = self.record(child)["parent"]
        leaf = self.create("Leaf", parent=child)
        path = self.root / "library.json"
        original = json.loads(path.read_text())
        mutations = [
            (root, "parent", child), (root, "parent", root), (child, "parent", "missing"),
            (child, "parent", leaf), (child, "parent", []), (leaf, "kind", "other"),
            (leaf, "kind", []), (root, "link", "https://example.org"),
        ]
        for identifier, field, value in mutations:
            with self.subTest(field=field, value=value):
                library = json.loads(json.dumps(original))
                next(record for record in library["bookmarks"] if record["id"] == identifier)[field] = value
                broken = json.dumps(library).encode()
                path.write_bytes(broken)
                with self.assertRaises(bookmarks.BookmarkError):
                    self.request("state")
                self.assertEqual(path.read_bytes(), broken)
        path.write_text(json.dumps(original))
        # Imported storage need not be parent-first.
        original["bookmarks"].reverse()
        path.write_text(json.dumps(original))
        self.assertTrue(Path(self.record(leaf)["view_path"]).is_file())
        clone = self.request("duplicate", ids=[root], parent=None)["focus"]
        self.assertEqual(self.record(clone)["child_count"], 1)

    def test_folder_mutations_respect_attachment_owner_and_recover_journal(self):
        folder = self.create("Folder/")
        leaf = self.create("Leaf", parent=folder)
        destination = self.create("Destination/")
        directory = self.begin(leaf)
        (directory / "file").write_bytes(b"journal bytes")
        for action, fields in (
                ("move", {"ids": [folder], "parent": destination}),
                ("duplicate", {"ids": [folder], "parent": destination}),
                ("delete", {"ids": [folder]}),
                ("set", {"ids": [folder], "field": "title", "value": "Changed"})):
            with self.assertRaises(bookmarks.BookmarkError):
                self.request(action, **fields)
        self.end(leaf)
        with mock.patch.object(bookmarks.Library, "_install", side_effect=OSError("interrupted install")):
            with self.assertRaises(OSError):
                self.request("move", ids=[folder], parent=destination)
        self.assertTrue((self.root / ".history/transaction.json").is_file())
        recovered = self.record(folder)
        self.assertEqual(recovered["parent"], destination)
        self.assertFalse((self.root / ".history/transaction.json").exists())
        self.assertEqual((directory / "file").read_bytes(), b"journal bytes")
        self.request("undo")
        self.assertIsNone(self.record(folder)["parent"])
        self.assertEqual((directory / "file").read_bytes(), b"journal bytes")

    def test_nested_creation_is_one_undo_step_and_accepts_relative_parent(self):
        parent = self.create("Container/")
        state = self.request("create", title="Nested/Empty/", parent=parent, view_parent=parent)
        empty = state["focus"]
        records = {record["id"]: record for record in state["bookmarks"]}
        nested = records[empty]["parent"]
        self.assertEqual(records[nested]["parent"], parent)
        self.assertEqual(records[empty]["folder_path"], "Container/Nested/")
        self.assertEqual(state["view_parent"], parent)
        self.request("undo")
        self.assertEqual(self.request("state")["visible"], [parent])
        self.assertEqual(list(Path(self.record(parent)["view_path"]).iterdir()), [])
        self.request("redo")
        self.assertEqual(set(self.request("state")["visible"]), {parent, nested, empty})

    def test_legacy_pending_session_snapshot_remains_noop_after_migration(self):
        identifier = self.create("Legacy")
        self.request("set", ids=[identifier], field="description", value="Changed")
        self.request("undo")
        self.begin(identifier)
        history_path = self.root / ".history/state.json"
        before = json.loads(history_path.read_text())
        for path in [self.root / "library.json", *self.root.glob(".history/snapshots/*/library.json")]:
            library = json.loads(path.read_text())
            for record in library["bookmarks"]:
                record.pop("kind")
                record.pop("parent")
            path.write_text(json.dumps(library))
        self.end(identifier)
        after = json.loads(history_path.read_text())
        self.assertEqual(after["undo"], before["undo"])
        self.assertEqual(after["redo"], before["redo"])
        self.assertIsNone(after["pending"])
        self.request("redo")
        self.assertEqual(self.record(identifier)["description"], "Changed")

    def test_metadata_only_edits_copy_no_attachment_bytes_and_keep_live_inode(self):
        identifier = self.create()
        folder = self.begin(identifier)
        live = folder / "large"
        live.write_bytes(b"saved payload" * 1024)
        self.end(identifier)
        inode = live.stat().st_ino
        with mock.patch.object(bookmarks.shutil, "copyfileobj", side_effect=AssertionError("byte copy")):
            self.request("set", ids=[identifier], field="description", value="Metadata only")
            self.request("tag-add", name="Tag")
            self.request("rename-many", names=[{"id": identifier, "title": "Renamed"}])
        self.assertEqual(live.stat().st_ino, inode)
        self.assertEqual(live.read_bytes(), b"saved payload" * 1024)

    def test_history_deduplicates_saved_bytes_but_never_live_workspace(self):
        identifier = self.create()
        folder = self.begin(identifier)
        live = folder / "file"
        live.write_bytes(b"immutable")
        self.end(identifier)
        self.request("set", ids=[identifier], field="title", value="Renamed")
        history = json.loads((self.root / ".history/state.json").read_text())
        entry = history["undo"][-1]
        paths = [self.root / ".history/snapshots" / entry[key] / "attachments" / identifier / "file"
                 for key in ("before", "after")]
        self.assertTrue(paths[0].samefile(paths[1]))
        self.assertFalse(live.samefile(paths[0]))
        objects = list((self.root / ".history/objects").iterdir())
        self.assertEqual(len(objects), 1)
        self.assertTrue(objects[0].samefile(paths[0]))
        self.begin(identifier)
        live.write_bytes(b"edited")
        self.end(identifier)
        self.assertEqual(paths[0].read_bytes(), b"immutable")
        self.request("undo")
        self.assertEqual(live.read_bytes(), b"immutable")
        self.assertFalse(live.samefile(paths[0]))
        self.request("redo")
        self.assertEqual(live.read_bytes(), b"edited")

    def test_legacy_independent_snapshots_restore_without_object_store(self):
        identifier = self.create()
        folder = self.begin(identifier)
        (folder / "file").write_bytes(b"legacy")
        self.end(identifier)
        self.request("attachments-clear", ids=[identifier])
        # Old snapshots were plain independent directory copies. Detach every
        # hardlink and remove the optional new object index to reproduce that.
        for path in (self.root / ".history/snapshots").rglob("*"):
            if path.is_file() and path.name != "library.json":
                data = path.read_bytes()
                path.unlink()
                path.write_bytes(data)
        shutil.rmtree(self.root / ".history/objects")
        self.request("undo")
        self.assertEqual((folder / "file").read_bytes(), b"legacy")
        self.request("redo")
        self.assertFalse(folder.exists())

    def test_metadata_journal_recovery_preserves_live_files_without_copying(self):
        identifier = self.create()
        folder = self.begin(identifier)
        live = folder / "file"
        live.write_bytes(b"preserved")
        self.end(identifier)
        inode = live.stat().st_ino
        with mock.patch.object(bookmarks.Library, "_install", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.request("set", ids=[identifier], field="title", value="Recovered")
        with mock.patch.object(bookmarks.shutil, "copyfileobj", side_effect=AssertionError("byte copy")):
            self.assertEqual(self.record(identifier)["title"], "Recovered")
        self.assertEqual(live.stat().st_ino, inode)
        self.request("undo")
        self.assertEqual(self.record(identifier)["title"], "Example")
        self.assertEqual(live.read_bytes(), b"preserved")

    def test_unchanged_state_does_not_republish_projection_or_label_index(self):
        self.create()
        with mock.patch.object(bookmarks, "_atomic", wraps=bookmarks._atomic) as atomic:
            self.request("state")
        self.assertEqual(atomic.call_count, 0)

    def test_owner_creation_time_protects_live_process_and_detects_pid_reuse(self):
        owner = self.base / "session"
        owner.mkdir()
        process = bookmarks.psutil.Process()
        marker = owner / "owner.json"
        marker.write_text(json.dumps({"pid": process.pid, "created": process.create_time()}))
        self.assertTrue(bookmarks._session_alive(str(owner)))
        marker.write_text(json.dumps({"pid": process.pid, "created": process.create_time() - 1}))
        self.assertFalse(bookmarks._session_alive(str(owner)))
        marker.write_text(json.dumps({"pid": process.pid}))
        self.assertTrue(bookmarks._session_alive(str(owner)))
        with mock.patch.object(bookmarks.psutil, "Process", side_effect=bookmarks.psutil.AccessDenied()):
            self.assertTrue(bookmarks._session_alive(str(owner)))

    def test_reparse_attributes_are_rejected_even_for_regular_file_mode(self):
        import stat
        info = mock.Mock(st_mode=stat.S_IFREG | 0o600, st_file_attributes=0x400)
        path = mock.Mock(name="junction", lstat=mock.Mock(return_value=info))
        with self.assertRaises(bookmarks.BookmarkError):
            bookmarks._reject_link(path)

    def test_failed_atomic_publication_preserves_original_and_cleans_temporary(self):
        path = self.base / "value.json"
        path.write_bytes(b"original")
        with mock.patch.object(bookmarks, "_replace", side_effect=OSError("publication failed")):
            with self.assertRaises(OSError):
                bookmarks._atomic(path, b"replacement")
        self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(list(self.base.glob(".write-*")), [])

    def test_native_lock_serializes_another_process(self):
        with bookmarks._StorageLock(self.base / "lock"):
            code = (
                "from byazi.backend import _StorageLock; from filelock import Timeout; import sys\n"
                "try:\n"
                " with _StorageLock(sys.argv[1], timeout=0.1): sys.exit(3)\n"
                "except Timeout: sys.exit(0)\n"
            )
            result = subprocess.run([sys.executable, "-c", code, str(self.base / "lock")],
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_corrupt_object_is_not_silently_reused_for_new_history(self):
        identifier = self.create()
        folder = self.begin(identifier)
        (folder / "file").write_bytes(b"correct")
        self.end(identifier)
        canonical = (self.root / "library.json").read_bytes()
        stored = next((self.root / ".history/objects").iterdir())
        stored.write_bytes(b"corrupt")
        with self.assertRaisesRegex(bookmarks.BookmarkError, "Damaged immutable"):
            self.request("set", ids=[identifier], field="title", value="Not published")
        self.assertEqual((self.root / "library.json").read_bytes(), canonical)
        self.assertEqual((folder / "file").read_bytes(), b"correct")

    def test_unsupported_hardlinks_fall_back_to_independent_saved_copies(self):
        import errno
        identifier = self.create()
        folder = self.begin(identifier)
        live = folder / "file"
        live.write_bytes(b"independent")
        with mock.patch.object(bookmarks.os, "link", side_effect=OSError(errno.ENOTSUP, "no hardlinks")):
            self.end(identifier)
            self.request("set", ids=[identifier], field="title", value="Renamed")
        history = json.loads((self.root / ".history/state.json").read_text())
        saved = self.root / ".history/snapshots" / history["undo"][-1]["after"] / "attachments" / identifier / "file"
        self.assertFalse(live.samefile(saved))
        self.assertEqual(saved.read_bytes(), b"independent")
        self.request("undo")
        self.assertEqual(live.read_bytes(), b"independent")

    def test_malformed_owner_never_steals_a_live_session(self):
        owner = self.base / "owner"
        owner.mkdir()
        marker = owner / "owner.json"
        for value in ([], {"pid": True}, {"pid": 1, "created": "bad"},
                      {"pid": 1, "created": float("nan")}):
            marker.write_text(json.dumps(value))
            with self.subTest(value=value), self.assertRaises(bookmarks.BookmarkError):
                bookmarks._session_alive(str(owner))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Legacy owner format uses Linux start ticks")
    def test_legacy_owner_start_ticks_still_detect_recycled_pids(self):
        owner = self.base / "owner"
        owner.mkdir()
        process = bookmarks.psutil.Process()
        start = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        marker = owner / "owner.json"
        marker.write_text(json.dumps({"pid": process.pid, "start": start}))
        self.assertTrue(bookmarks._session_alive(str(owner)))
        marker.write_text(json.dumps({"pid": process.pid, "start": str(int(start) - 1)}))
        self.assertFalse(bookmarks._session_alive(str(owner)))

    @unittest.skipUnless(sys.platform == "win32", "Native Windows junction behavior")
    def test_windows_junction_is_rejected_without_touching_target(self):
        identifier = self.create()
        folder = self.begin(identifier)
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "file").write_bytes(b"external")
        junction = folder / "junction"
        result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        try:
            with self.assertRaises(bookmarks.BookmarkError):
                self.end(identifier)
            self.assertEqual((outside / "file").read_bytes(), b"external")
        finally:
            junction.rmdir()
        self.end(identifier)

    def test_saved_attachment_file_permissions_and_mtime_survive_undo(self):
        import os
        import stat
        identifier = self.create()
        folder = self.begin(identifier)
        live = folder / "script"
        live.write_bytes(b"original")
        live.chmod(0o755)
        os.utime(live, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
        original = live.stat()
        self.end(identifier)
        self.assertEqual(live.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(stat.S_IMODE(live.stat().st_mode), stat.S_IMODE(original.st_mode))
        self.begin(identifier)
        live.write_bytes(b"replacement")
        self.end(identifier)
        self.request("undo")
        self.assertEqual(live.read_bytes(), b"original")
        self.assertEqual(live.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(stat.S_IMODE(live.stat().st_mode), stat.S_IMODE(original.st_mode))

    @unittest.skipUnless(sys.platform == "win32", "Native Windows readonly hardlink deletion")
    def test_readonly_snapshot_cleanup_does_not_change_remaining_saved_attributes(self):
        import stat
        source = self.base / "immutable"
        source.write_bytes(b"retained")
        source.chmod(stat.S_IREAD)
        self.addCleanup(source.chmod, stat.S_IREAD | stat.S_IWRITE)
        discarded = self.base / "discarded"
        discarded.mkdir()
        bookmarks.os.link(source, discarded / "copy")
        bookmarks._remove_tree(discarded)
        self.assertEqual(source.read_bytes(), b"retained")
        self.assertTrue(source.stat().st_file_attributes & 1)


if __name__ == "__main__":
    unittest.main()
