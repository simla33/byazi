"""Contextual inherited labels and independent tag edits through public requests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from byazi import backend


class InheritedPreviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "library"
        self.view = Path(temporary.name) / "view"
        clock = mock.patch.object(backend.time, "time", return_value=1700000000.0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def create(self, title, **fields):
        return self.request("create", title=title, **fields)["focus"]

    def tag(self, name):
        state = self.request("tag-add", name=name)
        return next(tag["id"] for tag in state["tags"] if tag["name"] == name)

    def folder(self, title, tags, **fields):
        identifier = self.create(title + "/", tags=tags, **fields)
        self.request("folder-inherit-tags", id=identifier)
        return identifier

    def canonical(self):
        return json.loads((self.root / "library.json").read_text(encoding="utf-8"))

    def record(self, identifier):
        return next(record for record in self.canonical()["bookmarks"] if record["id"] == identifier)

    def assert_tags(self, state, identifier, expected):
        records = state["bookmarks"] if "bookmarks" in state else state["results"]
        record = next(record for record in records if record["id"] == identifier)
        self.assertEqual(len(record["tags"]), len(expected))
        manual = set(self.record(identifier)["tags"])
        self.assertEqual({tag["id"]: tag.get("inherited", False) for tag in record["tags"]}, expected)
        for tag in record["tags"]:
            self.assertIs(tag.get("inherited", False), expected[tag["id"]])
            self.assertIs(tag["manual"], tag["id"] in manual)
        return record

    def assert_projection(self, state, identifier, expected):
        record = self.assert_tags(state, identifier, expected)
        projected = json.loads(Path(record["view_path"]).read_text(encoding="utf-8"))
        self.assertEqual(projected["tags"], record["tags"])
        index = json.loads(Path(state["render_index"]).read_text(encoding="utf-8"))
        self.assertEqual(index[record["view_path"]]["tags"], record["tags"])
        return record

    def test_effective_union_is_projected_without_mutating_definitions_or_canonical(self):
        shared, own, absent = [self.tag(name) for name in ("Zulu shared", "Alpha own", "Absent")]
        parent = self.create("Parent/", tags=[shared, absent])
        child = self.create("Child", parent=parent, tags=[shared, own])
        self.request("folder-inherit-tags", id=parent)
        before = self.canonical()
        paths = [self.root / "library.json", self.root / ".history/state.json"]
        saved = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        for _ in range(2):
            state = self.request("state")
            record = self.assert_projection(state, child, {shared: True, own: False, absent: True})
            self.assertEqual([tag["id"] for tag in record["tags"]], [absent, own, shared])
            self.assert_tags(state, parent, {shared: False, absent: False})
            for query in ("", "Child"):
                search = self.request("search", query=query)
                self.assert_tags(search, child, {shared: True, own: False, absent: True})
                self.assertTrue(all("inherited" not in tag and "manual" not in tag for tag in search["tags"]))
            self.assertTrue(all("inherited" not in tag and "manual" not in tag for tag in state["tags"]))
            definitions = {tag["id"]: tag for tag in state["tags"]}
            for tag in record["tags"]:
                self.assertEqual({key: value for key, value in tag.items()
                                  if key not in ("inherited", "manual")}, definitions[tag["id"]])
        for path, (content, modified) in saved.items():
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mtime_ns, modified)
        self.assertEqual(self.canonical(), before)
        self.assertEqual(self.record(child)["tags"], [shared, own])
        self.assertTrue(all("inherited" not in tag and "manual" not in tag
                            for tag in self.canonical()["tags"]))

    def test_disabled_root_and_ancestor_only_tags_are_not_inherited(self):
        ancestor, immediate = self.tag("Ancestor"), self.tag("Immediate")
        root_child = self.create("Root child", tags=[ancestor])
        grandparent = self.folder("Grandparent", [ancestor])
        parent = self.create("Parent/", parent=grandparent, tags=[immediate])
        self.request("tag-remove", ids=[parent], tag=ancestor)
        child = self.create("Child", parent=parent, tags=[ancestor, immediate])
        state = self.request("state")
        self.assert_projection(state, root_child, {ancestor: False})
        self.assert_projection(state, child, {ancestor: False, immediate: False})
        state = self.request("folder-inherit-tags", id=parent)
        self.assert_projection(state, child, {ancestor: False, immediate: True})
        state = self.request("folder-inherit-tags", id=parent, mode="off")
        self.assert_projection(state, child, {ancestor: False, immediate: False})

    def test_child_removal_and_edits_preserve_dynamic_tags_and_explicit_assignment(self):
        shared, own = self.tag("Shared"), self.tag("Own")
        parent = self.folder("Parent", [shared])
        child = self.create("Child", parent=parent, tags=[own])
        state = self.request("tag-remove", ids=[child], tag=shared)
        self.assert_projection(state, child, {own: False, shared: True})
        self.request("set", ids=[child], field="title", value="Renamed")
        self.request("append-description", ids=[child], value="Notes")
        state = self.request("tag-edit", id=own, name="Edited own")
        record = self.assert_projection(state, child, {own: False, shared: True})
        self.assertEqual(record["tags"][0]["name"], "Edited own")
        self.assert_tags(self.request("search", query="Renamed"), child, {own: False, shared: True})
        self.assertEqual(self.record(child)["tags"], [own])
        self.assertEqual(self.record(parent)["tags"], [shared])
        state = self.request("tag-assign", ids=[child], tag=shared)
        self.assert_projection(state, child, {shared: True, own: False})
        self.assertEqual(self.record(child)["tags"], [own, shared])
        state = self.request("move", ids=[child], parent=None)
        self.assert_projection(state, child, {shared: False, own: False})
        self.assertEqual(self.record(child)["tags"], [own, shared])

    def test_parent_tag_changes_refresh_labels_without_changing_child(self):
        shared, own, later = [self.tag(name) for name in ("Shared", "Own", "Later")]
        parent = self.folder("Parent", [shared])
        child = self.create("Child", parent=parent, tags=[own])
        before = self.record(child)
        state = self.request("tag-remove", ids=[parent], tag=shared)
        self.assert_projection(state, child, {own: False})
        state = self.request("tag-assign", ids=[parent], tag=own)
        self.assert_projection(state, child, {own: True})
        state = self.request("tag-assign", ids=[parent], tag=later)
        self.assert_projection(state, child, {own: True, later: True})
        self.assertEqual(self.record(child), before)
        state = self.request("tag-edit", id=own, name="Renamed shared")
        record = self.assert_projection(state, child, {own: True, later: True})
        self.assertEqual(next(tag["name"] for tag in record["tags"] if tag["id"] == own), "Renamed shared")
        self.assertEqual(self.record(child), before)

    def test_moves_refresh_context_without_historical_provenance(self):
        first, second = self.tag("First"), self.tag("Second")
        source = self.folder("Source", [first])
        destination = self.folder("Destination", [second])
        child = self.create("Child", parent=source)
        self.assert_projection(self.request("state"), child, {first: True})
        state = self.request("move", ids=[child], parent=destination)
        self.assert_projection(state, child, {second: True})
        self.assertEqual(self.record(child)["tags"], [])
        state = self.request("move", ids=[child], parent=None)
        self.assert_projection(state, child, {})
        self.assertEqual(self.record(child)["tags"], [])
        state = self.request("move", ids=[child], parent=source)
        self.assert_projection(state, child, {first: True})

    def test_clear_manual_tags_is_undoable_with_dynamic_tags_and_noop_redo_preserved(self):
        shared, own = self.tag("Shared"), self.tag("Own")
        parent = self.folder("Parent", [shared])
        child = self.create("Child", parent=parent, tags=[own])
        parent_before = self.record(parent)
        before = (self.root / "library.json").read_bytes()
        self.clock.return_value += 10
        state = self.request("tag-clear", ids=[child])
        self.assert_projection(state, child, {shared: True})
        self.assertEqual(self.record(child)["tags"], [])
        self.assertEqual(self.record(child)["modified"], self.clock.return_value)
        self.assertEqual(self.record(parent), parent_before)
        cleared = (self.root / "library.json").read_bytes()
        state = self.request("undo")
        self.assert_projection(state, child, {shared: True, own: False})
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        state = self.request("redo")
        self.assert_projection(state, child, {shared: True})
        self.assertEqual((self.root / "library.json").read_bytes(), cleared)
        self.request("set", ids=[child], field="title", value="Temporary title")
        self.request("undo")
        history = (self.root / ".history/state.json").read_bytes()
        self.clock.return_value += 10
        state = self.request("tag-clear", ids=[child])
        self.assertTrue(state["can_redo"])
        self.assert_projection(state, child, {shared: True})
        self.assertEqual((self.root / "library.json").read_bytes(), cleared)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual(self.record(parent), parent_before)
        self.request("redo")
        self.assertEqual(self.record(child)["title"], "Temporary title")
        self.assertEqual(self.record(child)["tags"], [])

    def test_clear_multiselect_includes_folders_but_not_descendants(self):
        shared, own = self.tag("Shared"), self.tag("Own")
        parent = self.folder("Parent", [shared])
        first = self.create("First", parent=parent, tags=[own])
        second = self.create("Second", parent=parent)
        folder = self.folder("Nested", [own], parent=parent)
        descendant = self.create("Descendant", parent=folder)
        empty = self.create("Empty")
        unchanged = {identifier: self.record(identifier) for identifier in (parent, second, descendant, empty)}
        before = (self.root / "library.json").read_bytes()
        history_before = json.loads((self.root / ".history/state.json").read_text())
        self.clock.return_value += 10
        state = self.request("tag-clear", ids=[first, second, folder, empty])
        self.assert_projection(state, first, {shared: True})
        self.assert_projection(state, second, {shared: True})
        self.assert_tags(state, folder, {shared: True})
        self.assert_projection(state, descendant, {})
        for identifier in (first, folder):
            self.assertEqual(self.record(identifier)["tags"], [])
            self.assertEqual(self.record(identifier)["modified"], self.clock.return_value)
        for identifier, record in unchanged.items():
            self.assertEqual(self.record(identifier), record)
        history_after = json.loads((self.root / ".history/state.json").read_text())
        self.assertEqual(len(history_after["undo"]), len(history_before["undo"]) + 1)
        after = (self.root / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.root / "library.json").read_bytes(), after)

    def test_invalid_multiselect_clear_is_atomic(self):
        shared = self.tag("Shared")
        child = self.create("Child", tags=[shared])
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        with self.assertRaises(backend.BookmarkError):
            self.request("tag-clear", ids=[child, "missing"])
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

    def test_nested_context_crosses_off_and_direct_folders_and_derives_absent_tags(self):
        outer, direct, own, absent = [self.tag(name) for name in ("Outer", "Direct", "Own", "Absent")]
        ancestor = self.create("Ancestor/", tags=[outer, absent])
        middle = self.folder("Middle", [direct], parent=ancestor)
        disabled = self.create("Disabled/", parent=middle)
        child = self.create("Child", parent=disabled, tags=[outer, direct, own])
        before_child = self.record(child)
        state = self.request("folder-inherit-tags", id=ancestor, mode="nested")
        expected = {outer: True, direct: False, own: False, absent: True}
        self.assert_projection(state, child, expected)
        self.assertEqual(self.record(child), before_child)
        canonical = self.canonical()
        for action, fields in (("state", {}), ("search", {"query": "Child"})):
            state = self.request(action, **fields)
            self.assert_tags(state, child, expected)
            self.assertTrue(all("inherited" not in tag and "manual" not in tag for tag in state["tags"]))
        self.assertEqual(self.canonical(), canonical)
        state = self.request("tag-remove", ids=[child], tag=outer)
        self.assert_projection(state, child, expected)
        self.assertEqual(self.record(child)["tags"], [direct, own])
        state = self.request("undo")
        self.assert_projection(state, child, expected)
        state = self.request("folder-inherit-tags", id=ancestor, mode="direct")
        self.assert_projection(state, child, {outer: False, direct: False, own: False})
        self.assertEqual(self.record(child), before_child)

    def test_existing_stored_overlap_is_preserved_as_manual_after_source_disabled(self):
        shared = self.tag("Shared")
        parent = self.folder("Parent", [shared])
        child = self.create("Previously copied", parent=parent, tags=[shared])
        before = self.canonical()
        state = self.request("state")
        self.assert_projection(state, child, {shared: True})
        self.assertEqual(self.canonical(), before)
        state = self.request("folder-inherit-tags", id=parent, mode="off")
        self.assert_projection(state, child, {shared: False})
        self.assertEqual(self.record(child)["tags"], [shared])
        state = self.request("move", ids=[child], parent=None)
        self.assert_projection(state, child, {shared: False})
        self.assertEqual(self.record(child)["tags"], [shared])


if __name__ == "__main__":
    unittest.main()
