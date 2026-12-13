"""Nested inherited tags are derived without rewriting manual subtree metadata."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from byazi import backend, capture


class NestedInheritanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root, self.view = self.base / "library", self.base / "view"

    def request(self, action, **fields):
        return backend.dispatch(dict(action=action, **fields), self.root, self.view)

    def create(self, title, **fields):
        return self.request("create", title=title, **fields)["focus"]

    def canonical(self):
        return json.loads((self.root / "library.json").read_text(encoding="utf-8"))

    def record(self, identifier):
        return next(record for record in self.canonical()["bookmarks"] if record["id"] == identifier)

    def tag(self, name):
        state = self.request("tag-add", name=name)
        return next(tag["id"] for tag in state["tags"] if tag["name"] == name)

    def folder(self, title, tags=(), mode="off", **fields):
        identifier = self.create(title + "/", tags=list(tags), **fields)
        self.request("folder-inherit-tags", id=identifier, mode=mode)
        return identifier

    def child(self, parent):
        return next(record for record in self.canonical()["bookmarks"] if record["parent"] == parent)

    def assert_effective(self, identifier, expected, state=None):
        state = self.request("state") if state is None else state
        records = state["bookmarks"] if "bookmarks" in state else state["results"]
        record = next(record for record in records if record["id"] == identifier)
        self.assertEqual({tag["id"]: (tag["manual"], tag.get("inherited", False))
                          for tag in record["tags"]}, expected)
        return record

    def test_deep_create_capture_and_paths_union_nested_ancestors_through_other_modes(self):
        outer, shared, inner, direct, own = [self.tag(name) for name in
                                            ("Outer", "Shared", "Inner", "Direct", "Own")]
        top = self.folder("Top", [outer, shared], mode="nested")
        disabled = self.folder("Disabled", parent=top)
        middle = self.folder("Middle", [inner, shared], mode="nested", parent=disabled)
        immediate = self.folder("Immediate", [direct], mode="direct", parent=middle)
        created = self.create("Created", parent=immediate, tags=[own, shared, own])
        expected = {own: (True, False), shared: (True, True), direct: (False, True),
                    inner: (False, True), outer: (False, True)}
        self.assertEqual(self.record(created)["tags"], [own, shared])
        self.assert_effective(created, expected)
        captured = {"title": "Captured", "link": "https://example.test/", "description": "",
                    "thumbnail": None, "warnings": []}
        with mock.patch.object(capture, "fetch_page", return_value=captured):
            identifier = self.request("capture", link=captured["link"], parent=immediate,
                                      tags=[own, shared], fetch_thumbnail=False)["focus"]
        self.assertEqual(self.record(identifier)["tags"], [own, shared])
        self.assert_effective(identifier, expected)
        self.request("undo")
        self.assertNotIn(identifier, {record["id"] for record in self.canonical()["bookmarks"]})
        self.request("redo")
        self.assertEqual(self.record(identifier)["tags"], [own, shared])
        self.assert_effective(identifier, expected)
        leaf = self.create("New/Deep/Leaf/", parent=immediate, tags=[own])
        deep = self.record(leaf)["parent"]
        new = self.record(deep)["parent"]
        nested = {inner: (False, True), shared: (False, True), outer: (False, True)}
        self.assertEqual(self.record(new)["tags"], [])
        self.assertEqual(self.record(deep)["tags"], [])
        self.assertEqual(self.record(leaf)["tags"], [own])
        self.assert_effective(new, {direct: (False, True), **nested})
        self.assert_effective(deep, nested)
        self.assert_effective(leaf, {own: (True, False), **nested})
        for folder in (new, deep, leaf):
            self.assertEqual(self.record(folder)["inherit_tags"], "off")
        future = self.create("Future", parent=leaf)
        self.assertEqual(self.record(future)["tags"], [])
        self.assert_effective(future, nested)

    def test_modes_and_tag_changes_refresh_existing_descendants_without_rewriting_them(self):
        inherited, later = self.tag("Inherited"), self.tag("Later")
        top = self.folder("Top", [inherited])
        middle = self.folder("Middle", parent=top)
        leaf = self.create("Leaf", parent=middle)
        original = {identifier: self.record(identifier) for identifier in (middle, leaf)}
        for mode in ("direct", "nested", "off", "nested"):
            state = self.request("folder-inherit-tags", id=top, mode=mode)
            self.assertEqual({identifier: self.record(identifier) for identifier in original}, original)
            self.assert_effective(middle, {} if mode == "off" else {inherited: (False, True)}, state)
            self.assert_effective(leaf, {inherited: (False, True)} if mode == "nested" else {}, state)
        state = self.request("tag-assign", ids=[top], tag=later)
        self.assertEqual({identifier: self.record(identifier) for identifier in original}, original)
        expected = {inherited: (False, True), later: (False, True)}
        self.assert_effective(leaf, expected, state)
        arriving = self.create("Arriving", parent=middle)
        self.assertEqual(self.record(arriving)["tags"], [])
        self.assert_effective(arriving, expected)

    def test_move_and_copy_derive_internal_and_external_sources_without_rewriting_descendants(self):
        external, direct, internal, own = [self.tag(name) for name in
                                           ("External", "Direct", "Internal", "Own")]
        outer = self.folder("Outer", [external], mode="nested")
        destination = self.folder("Destination", [direct], mode="direct", parent=outer)
        source = self.folder("Source", [internal], mode="nested")
        middle = self.folder("Middle", mode="direct", parent=source)
        leaf = self.create("Leaf", parent=middle, tags=[own])
        originals = {identifier: self.record(identifier) for identifier in (source, middle, leaf)}
        before = (self.root / "library.json").read_bytes()
        clone = self.request("duplicate", ids=[middle, source, leaf], parent=destination)["focus"]
        clone_middle = self.child(clone)
        clone_leaf = self.child(clone_middle["id"])
        self.assertEqual(self.record(clone)["tags"], [internal])
        self.assertEqual(self.record(clone)["inherit_tags"], "nested")
        self.assertEqual(clone_middle["tags"], [])
        self.assertEqual(clone_middle["inherit_tags"], "direct")
        self.assertEqual(clone_leaf["tags"], [own])
        self.assertTrue({clone, clone_middle["id"], clone_leaf["id"]}.isdisjoint(originals))
        descendants = {internal: (False, True), external: (False, True)}
        self.assert_effective(clone, {internal: (True, False), direct: (False, True),
                                      external: (False, True)})
        self.assert_effective(clone_middle["id"], descendants)
        self.assert_effective(clone_leaf["id"], {own: (True, False), **descendants})
        self.assertEqual({identifier: self.record(identifier) for identifier in originals}, originals)
        after = (self.root / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.root / "library.json").read_bytes(), after)
        self.request("set", ids=[clone], field="title", value="Copy")
        before = (self.root / "library.json").read_bytes()
        self.request("move", ids=[leaf, source, middle], parent=destination)
        self.assertEqual(self.record(source)["tags"], [internal])
        self.assertEqual(self.record(middle), originals[middle])
        self.assertEqual(self.record(leaf), originals[leaf])
        self.assert_effective(source, {internal: (True, False), direct: (False, True),
                                       external: (False, True)})
        self.assert_effective(middle, descendants)
        self.assert_effective(leaf, {own: (True, False), **descendants})
        after = (self.root / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.root / "library.json").read_bytes(), after)
        self.request("move", ids=[source], parent=None)
        self.assertEqual(self.record(source)["tags"], [internal])
        self.assertEqual(self.record(leaf), originals[leaf])
        self.assert_effective(source, {internal: (True, False)})
        self.assert_effective(leaf, {own: (True, False), internal: (False, True)})

    def test_nested_destination_covers_every_incoming_depth_and_same_parent_copy(self):
        inherited, internal = self.tag("Destination"), self.tag("Internal")
        destination = self.folder("Destination", [inherited], mode="nested")
        source = self.folder("Source", [internal], mode="nested")
        leaf = self.create("A/B/C/", parent=source)
        item = self.create("Item", parent=leaf)
        subtree = [source, self.record(self.record(leaf)["parent"])["parent"],
                   self.record(leaf)["parent"], leaf, item]
        self.request("move", ids=[source], parent=destination)
        expected = {internal: (False, True), inherited: (False, True)}
        self.assertEqual(self.record(source)["tags"], [internal])
        for identifier in subtree[1:]:
            self.assertEqual(self.record(identifier)["tags"], [])
            self.assert_effective(identifier, expected)
        self.request("tag-remove", ids=subtree, tag=inherited)
        before = {identifier: self.record(identifier) for identifier in subtree}
        self.request("move", ids=[source], parent=destination)
        self.assertEqual({identifier: self.record(identifier) for identifier in subtree}, before)
        clone = self.request("duplicate", ids=[source], parent=destination)["focus"]
        self.assert_effective(clone, {internal: (True, False), inherited: (False, True)})
        current = clone
        for _ in range(4):
            current = self.child(current)["id"]
            self.assertEqual(self.record(current)["tags"], [])
            self.assert_effective(current, expected)
        self.assertEqual({identifier: self.record(identifier) for identifier in subtree}, before)

    def test_clear_remove_and_same_parent_move_preserve_redo_and_independent_tags(self):
        inherited = self.tag("Inherited")
        top = self.folder("Top", [inherited], mode="nested")
        middle = self.folder("Middle", parent=top)
        child = self.create("Child", parent=middle)
        self.request("tag-remove", ids=[child], tag=inherited)
        self.request("state")
        self.request("set", ids=[child], field="description", value="Independent")
        self.assertEqual(self.record(child)["tags"], [])
        self.assert_effective(child, {inherited: (False, True)})
        self.request("tag-assign", ids=[child], tag=inherited)
        before = (self.root / "library.json").read_bytes()
        self.request("tag-clear", ids=[child])
        cleared = (self.root / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.root / "library.json").read_bytes(), cleared)
        self.request("set", ids=[child], field="title", value="Pending redo")
        self.request("undo")
        history = (self.root / ".history/state.json").read_bytes()
        for action, fields in (("tag-clear", {"ids": [child]}),
                               ("move", {"ids": [child], "parent": middle}),
                               ("folder-inherit-tags", {"id": top, "mode": "nested"})):
            state = self.request(action, **fields)
            self.assertTrue(state["can_redo"])
            self.assert_effective(child, {inherited: (False, True)}, state)
            self.assertEqual((self.root / "library.json").read_bytes(), cleared)
            self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("redo")
        self.assertEqual(self.record(child)["tags"], [])
        self.assert_effective(child, {inherited: (False, True)})
        self.assertEqual(self.record(child)["title"], "Pending redo")

    def test_explicit_modes_reject_malformed_values_atomically(self):
        folder = self.folder("Folder")
        child = self.create("Child")
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for identifier, values in ((folder, (True, False, None, 0, 1, [], {}, "true", "Nested", "")),
                                   (child, ("off", "direct", "nested"))):
            for mode in values:
                with self.subTest(identifier=identifier, mode=mode):
                    with self.assertRaises(backend.BookmarkError):
                        self.request("folder-inherit-tags", id=identifier, mode=mode)
                    self.assertEqual((self.root / "library.json").read_bytes(), before)
                    self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        for mode in ("nested", "direct", "off"):
            state = self.request("folder-inherit-tags", id=folder, mode=mode)
            self.assertEqual(state["focus"], folder)
            self.assertEqual(self.record(folder)["inherit_tags"], mode)

    def test_legacy_library_and_immutable_snapshots_upgrade_without_retagging(self):
        inherited = self.tag("Inherited")
        folder = self.folder("Folder", [inherited])
        child = self.create("Child", parent=folder)
        self.request("set", ids=[child], field="description", value="After")
        history_path = self.root / ".history/state.json"
        history = json.loads(history_path.read_text())
        before_path = self.root / ".history/snapshots" / history["undo"][-1]["before"] / "library.json"
        after_path = self.root / ".history/snapshots" / history["undo"][-1]["after"] / "library.json"
        for path, legacy in ((before_path, True), (after_path, False),
                             (self.root / "library.json", False)):
            saved = json.loads(path.read_text())
            next(record for record in saved["bookmarks"] if record["id"] == folder)["inherit_tags"] = legacy
            path.write_text(json.dumps(saved), encoding="utf-8")
        snapshot_bytes = {path: path.read_bytes() for path in (before_path, after_path)}
        history_bytes = history_path.read_bytes()
        self.request("state")
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        self.assertEqual(history_path.read_bytes(), history_bytes)
        self.request("undo")
        self.assertEqual(self.record(folder)["inherit_tags"], "direct")
        self.assertEqual(self.record(child)["description"], "")
        self.assertEqual(self.record(child)["tags"], [])
        self.assert_effective(child, {inherited: (False, True)})
        self.request("redo")
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        self.assertEqual(self.record(child)["description"], "After")
        self.assert_effective(child, {})
        for path, content in snapshot_bytes.items():
            self.assertEqual(path.read_bytes(), content)
        valid = self.canonical()
        for legacy, expected in ((True, "direct"), (False, "off")):
            saved = copy.deepcopy(valid)
            next(record for record in saved["bookmarks"] if record["id"] == folder)["inherit_tags"] = legacy
            (self.root / "library.json").write_text(json.dumps(saved), encoding="utf-8")
            self.request("state")
            self.assertEqual(self.record(folder)["inherit_tags"], expected)
            self.assertEqual(self.record(child)["tags"], [])
            self.assert_effective(child, {inherited: (False, True)} if legacy else {})

    def test_import_reconstructs_internal_and_external_sources_without_materializing_defaults(self):
        internal, external, direct = [self.tag(name) for name in ("Internal", "External", "Direct")]
        source = self.folder("Saved", [internal], mode="nested")
        middle = self.folder("Middle", parent=source)
        child = self.create("Saved child", parent=middle, link="https://example.test/")
        self.request("tag-clear", ids=[middle, child])
        exports = []
        for format_, suffix in (("html", "html"), ("archive", "zip")):
            path = self.base / ("saved." + suffix)
            self.request("export", format=format_, path=str(path))
            exports.append(path)
        outer = self.folder("Outer", [external], mode="nested")
        destination = self.folder("Destination", [direct], mode="direct", parent=outer)
        for path in exports:
            with self.subTest(format=path.suffix):
                before = (self.root / "library.json").read_bytes()
                wrapper = self.request("import", path=str(path), parent=destination)["focus"]
                saved = self.child(wrapper)
                imported_middle = self.child(saved["id"])
                imported_child = self.child(imported_middle["id"])
                self.assertEqual(self.record(wrapper)["tags"], [])
                self.assertEqual(self.record(wrapper)["inherit_tags"], "off")
                self.assertEqual(saved["tags"], [internal])
                self.assertEqual(saved["inherit_tags"], "nested")
                self.assertEqual(imported_middle["tags"], [])
                self.assertEqual(imported_child["tags"], [])
                self.assert_effective(wrapper, {direct: (False, True), external: (False, True)})
                self.assert_effective(saved["id"], {internal: (True, False), external: (False, True)})
                expected = {internal: (False, True), external: (False, True)}
                self.assert_effective(imported_middle["id"], expected)
                self.assert_effective(imported_child["id"], expected)
                after = (self.root / "library.json").read_bytes()
                self.request("undo")
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.request("redo")
                self.assertEqual((self.root / "library.json").read_bytes(), after)

    def test_studworks_existing_descendant_keeps_manual_p_and_derives_removed_s(self):
        self.request("tag-add", name="studworks", key="s")
        self.request("tag-add", name="prompts", key="p")
        tags = {tag["key"]: tag["id"] for tag in self.request("state")["tags"]}
        s, p = tags["s"], tags["p"]
        source = self.folder("studworks", [s])
        prompts = self.folder("prompts", parent=source)
        child = self.create("3_ai_usage", parent=prompts, tags=[p, s])
        self.request("tag-remove", ids=[child], tag=s)
        original = self.canonical()
        original_child = self.record(child)
        expected = {p: (True, False), s: (False, True)}
        state = self.request("folder-inherit-tags", id=source, mode="nested")
        for identifier in (prompts, child):
            self.assertEqual(self.record(identifier),
                             next(record for record in original["bookmarks"] if record["id"] == identifier))
        self.assertEqual({record["id"] for record in state["bookmarks"]},
                         {record["id"] for record in original["bookmarks"]})
        record = self.assert_effective(child, expected, state)
        self.assertEqual(record["folder_path"], "studworks/prompts/")
        projected = json.loads(Path(record["view_path"]).read_text())
        index = json.loads(Path(state["render_index"]).read_text())
        self.assertEqual(projected["tags"], record["tags"])
        self.assertEqual(index[record["view_path"]]["tags"], record["tags"])
        self.assertEqual(index[next(item["view_path"] for item in state["bookmarks"]
                                   if item["id"] == source)]["inherit_tags"], "nested")
        self.assert_effective(child, expected, self.request("search", query="s"))
        self.assert_effective(child, expected, self.request("search", query="s p 3_ai_usage"))
        for action in ("tag-remove", "tag-clear"):
            self.request("tag-assign", ids=[child], tag=s)
            self.assert_effective(child, {p: (True, False), s: (True, True)})
            fields = {"tag": s} if action == "tag-remove" else {}
            state = self.request(action, ids=[child], **fields)
            self.assert_effective(child, expected if action == "tag-remove" else {s: (False, True)}, state)
            self.assert_effective(child, expected if action == "tag-remove" else {s: (False, True)},
                                  self.request("search", query="s"))
            if action == "tag-clear":
                self.request("tag-assign", ids=[child], tag=p)
            self.assertEqual(self.record(child)["tags"], [p])
        state = self.request("folder-inherit-tags", id=source, mode="off")
        self.assert_effective(child, {p: (True, False)}, state)
        self.assertNotIn(child, {record["id"] for record in self.request("search", query="s")["results"]})
        self.request("folder-inherit-tags", id=source, mode="nested")
        self.request("move", ids=[prompts], parent=None)
        self.assertEqual(self.record(child)["tags"], original_child["tags"])
        self.assert_effective(child, {p: (True, False)})
        self.assertNotIn(child, {record["id"] for record in self.request("search", query="s")["results"]})


if __name__ == "__main__":
    unittest.main()
