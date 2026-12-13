"""Dynamic folder inheritance keeps canonical tag assignments manual."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from byazi import backend, capture


class FolderInheritanceTests(unittest.TestCase):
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

    def canonical(self):
        return json.loads((self.root / "library.json").read_text(encoding="utf-8"))

    def record(self, identifier):
        return next(record for record in self.canonical()["bookmarks"] if record["id"] == identifier)

    def tag(self, name):
        state = self.request("tag-add", name=name)
        return next(tag["id"] for tag in state["tags"] if tag["name"] == name)

    def enabled_folder(self, title, tags, **fields):
        identifier = self.create(title + "/", tags=tags, **fields)
        self.request("folder-inherit-tags", id=identifier)
        return identifier

    def assert_effective(self, identifier, expected, state=None):
        state = self.request("state") if state is None else state
        record = next(record for record in state["bookmarks"] if record["id"] == identifier)
        self.assertEqual({tag["id"]: (tag["manual"], tag.get("inherited", False))
                          for tag in record["tags"]}, expected)
        return record

    def test_mode_persists_projects_and_toggles_with_undo_redo(self):
        tag = self.tag("Parent")
        folder = self.create("Folder/", tags=[tag])
        child = self.create("Existing", parent=folder)
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        before = (self.root / "library.json").read_bytes()
        response = self.request("folder-inherit-tags", id=folder)
        self.assertEqual(response["focus"], folder)
        enriched = next(record for record in response["bookmarks"] if record["id"] == folder)
        self.assertEqual(enriched["inherit_tags"], "direct")
        index = json.loads((self.base / ".view.records.json").read_text())
        self.assertEqual(index[enriched["view_path"]]["inherit_tags"], "direct")
        self.assertEqual(self.record(folder)["inherit_tags"], "direct")
        self.assertEqual(self.record(child)["tags"], [])
        after = (self.root / "library.json").read_bytes()
        self.assert_effective(child, {tag: (False, True)}, response)
        self.request("undo")
        self.assertEqual((self.root / "library.json").read_bytes(), before)
        self.assert_effective(child, {})
        self.request("redo")
        self.assertEqual((self.root / "library.json").read_bytes(), after)
        self.assert_effective(child, {tag: (False, True)})
        self.request("folder-inherit-tags", id=folder)
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        self.assert_effective(child, {})
        self.request("folder-inherit-tags", id=folder, mode="nested")
        self.assertEqual(self.record(folder)["inherit_tags"], "nested")
        self.request("folder-inherit-tags", id=folder)
        self.assertEqual(self.record(folder)["inherit_tags"], "direct")
        self.request("folder-inherit-tags", id=folder)
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        self.assertEqual(self.record(child)["tags"], [])
        self.assertEqual(self.record(self.create("Disabled", parent=folder))["tags"], [])
        self.assertNotIn("inherit_tags", self.record(child))

    def test_old_folder_missing_mode_defaults_off_without_retagging(self):
        tag = self.tag("Legacy")
        folder = self.create("Old/", tags=[tag])
        saved = self.canonical()
        del saved["bookmarks"][0]["inherit_tags"]
        (self.root / "library.json").write_text(json.dumps(saved), encoding="utf-8")
        response = self.request("state")
        self.assertEqual(response["bookmarks"][0]["inherit_tags"], "off")
        child = self.create("Not inherited", parent=folder)
        self.assertEqual(self.record(child)["tags"], [])
        self.request("folder-inherit-tags", id=folder)
        self.assertEqual(self.record(folder)["inherit_tags"], "direct")
        self.request("undo")
        self.assertEqual(self.record(folder)["inherit_tags"], "off")
        self.assertEqual(self.request("state")["bookmarks"][0]["inherit_tags"], "off")
        self.request("redo")
        self.assertEqual(self.record(folder)["inherit_tags"], "direct")

    def test_create_and_capture_store_only_explicit_tags_in_stable_order(self):
        first, shared, own = [self.tag(name) for name in ("First", "Shared", "Own")]
        folder = self.enabled_folder("Destination", [first, shared])
        child = self.create("Created", parent=folder, tags=[own, shared, own])
        self.assertEqual(self.record(child)["tags"], [own, shared])
        self.assert_effective(child, {own: (True, False), shared: (True, True),
                                      first: (False, True)})
        self.assertNotIn("inherit_tags", self.record(child))
        captured = {"title": "Captured/", "link": "https://example.test/", "description": "Description",
                    "thumbnail": None, "warnings": []}
        with mock.patch.object(capture, "fetch_page", return_value=captured) as fetch:
            response = self.request("capture", link=captured["link"], parent=folder,
                                    tags=[shared, own, shared], fetch_thumbnail=False)
        fetch.assert_called_once()
        identifier = response["focus"]
        self.assertEqual(self.record(identifier)["tags"], [shared, own])
        self.assert_effective(identifier, {own: (True, False), shared: (True, True),
                                           first: (False, True)}, response)
        self.assertEqual(self.record(identifier)["kind"], "bookmark")
        self.assertEqual(self.record(identifier)["title"], "Captured/")
        self.assertNotIn("inherit_tags", self.record(identifier))
        self.request("undo")
        self.assertNotIn(identifier, {record["id"] for record in self.canonical()["bookmarks"]})
        self.request("redo")
        self.assertEqual(self.record(identifier)["tags"], [shared, own])
        self.assert_effective(identifier, {own: (True, False), shared: (True, True),
                                           first: (False, True)})

    def test_direct_creation_is_one_edge_and_inherited_only_folders_cannot_relay(self):
        inherited, own = self.tag("Inherited"), self.tag("Own")
        parent = self.enabled_folder("Parent", [inherited])
        nested = self.create("New/Leaf/", parent=parent, tags=[own])
        middle = self.record(nested)["parent"]
        self.assertEqual(self.record(middle)["tags"], [])
        self.assert_effective(middle, {inherited: (False, True)})
        self.assert_effective(nested, {own: (True, False)})
        self.assertEqual(self.record(middle)["inherit_tags"], "off")
        self.assertEqual(self.record(nested)["tags"], [own])
        self.assertEqual(self.record(nested)["inherit_tags"], "off")
        direct = self.create("Direct/", parent=parent, tags=[own, inherited])
        self.assertEqual(self.record(direct)["tags"], [own, inherited])
        self.assert_effective(direct, {own: (True, False), inherited: (True, True)})
        self.request("folder-inherit-tags", id=middle)
        existing_before = self.record(middle)
        next_leaf = self.create("New/Next/", parent=parent, tags=[own])
        self.assertEqual(self.record(next_leaf)["tags"], [own])
        self.assert_effective(next_leaf, {own: (True, False)})
        self.assertEqual(self.record(middle), existing_before)
        self.request("folder-inherit-tags", id=middle, mode="nested")
        self.assert_effective(nested, {own: (True, False)})
        self.request("tag-assign", ids=[middle], tag=own)
        self.assert_effective(next_leaf, {own: (True, True)})
        root_child = self.create("Root", tags=[own])
        self.assertEqual(self.record(root_child)["tags"], [own])

    def test_move_derives_tags_and_same_parent_move_preserves_redo(self):
        inherited, own = self.tag("Inherited"), self.tag("Own")
        parent = self.enabled_folder("Parent", [inherited])
        child = self.create("Move me", tags=[own])
        original = self.record(child)
        response = self.request("move", ids=[child], parent=parent)
        self.assertEqual(response["focus"], child)
        self.assertEqual(self.record(child)["tags"], [own])
        self.assert_effective(child, {own: (True, False), inherited: (False, True)}, response)
        self.assertEqual(self.record(child)["created"], original["created"])
        self.request("undo")
        self.assertEqual(self.record(child), original)
        self.request("redo")
        self.request("tag-remove", ids=[child], tag=inherited)
        self.request("set", ids=[child], field="description", value="Undo me")
        self.assert_effective(child, {own: (True, False), inherited: (False, True)})
        self.request("undo")
        history = (self.root / ".history/state.json").read_bytes()
        before = self.record(child)
        self.request("move", ids=[child], parent=parent)
        self.assertEqual(self.record(child), before)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.request("redo")
        self.assertEqual(self.record(child)["description"], "Undo me")
        self.assertEqual(self.record(child)["tags"], [own])

    def test_child_edits_parent_changes_and_moving_out_refresh_dynamic_tags(self):
        inherited, own, later = [self.tag(name) for name in ("Inherited", "Own", "Later")]
        parent = self.enabled_folder("Parent", [inherited])
        child = self.create("Child", parent=parent)
        self.request("tag-remove", ids=[child], tag=inherited)
        self.request("tag-assign", ids=[child], tag=own)
        self.assert_effective(child, {inherited: (False, True), own: (True, False)})
        self.request("state")
        self.request("set", ids=[child], field="title", value="Renamed")
        self.request("append-description", ids=[child], value="Notes")
        self.request("tag-assign", ids=[parent], tag=later)
        self.request("folder-inherit-tags", id=parent, mode="off")
        self.assert_effective(child, {own: (True, False)})
        self.request("folder-inherit-tags", id=parent, mode="direct")
        self.assertEqual(self.record(child)["tags"], [own])
        kept = self.create("Keeps inherited", parent=parent)
        self.assert_effective(child, {own: (True, False), inherited: (False, True),
                                      later: (False, True)})
        self.assertEqual(self.record(kept)["tags"], [])
        self.assert_effective(kept, {inherited: (False, True), later: (False, True)})
        self.request("tag-remove", ids=[parent], tag=inherited)
        self.assertEqual(self.record(kept)["tags"], [])
        self.assert_effective(kept, {later: (False, True)})
        self.request("move", ids=[child, kept], parent=None)
        self.assertEqual(self.record(child)["tags"], [own])
        self.assertEqual(self.record(kept)["tags"], [])
        self.assert_effective(child, {own: (True, False)})
        self.assert_effective(kept, {})
        self.request("move", ids=[child], parent=parent)
        self.assertEqual(self.record(child)["tags"], [own])
        self.assert_effective(child, {own: (True, False), later: (False, True)})

    def test_move_and_copy_subtree_preserve_manual_tags_and_internal_sources(self):
        destination_tag, source_tag, own = [self.tag(name) for name in ("Destination", "Source", "Own")]
        destination = self.enabled_folder("Destination", [destination_tag])
        source = self.enabled_folder("Source", [source_tag])
        nested = self.enabled_folder("Nested", [own], parent=source)
        child = self.create("Child", parent=nested, tags=[own])
        self.request("tag-remove", ids=[nested, child], tag=source_tag)
        self.request("tag-remove", ids=[child], tag=own)
        nested_before, child_before = self.record(nested), self.record(child)
        # Copy/paste and cut/paste dispatch duplicate and move, respectively.
        duplicate = self.request("duplicate", ids=[child, source, nested], parent=destination)["focus"]
        clone = self.record(duplicate)
        self.assertEqual(clone["inherit_tags"], "direct")
        self.assertEqual(clone["tags"], [source_tag])
        self.assert_effective(duplicate, {source_tag: (True, False), destination_tag: (False, True)})
        records = self.canonical()["bookmarks"]
        nested_clone = next(record for record in records if record["parent"] == duplicate)
        child_clone = next(record for record in records if record["parent"] == nested_clone["id"])
        self.assertEqual(nested_clone["inherit_tags"], "direct")
        self.assertEqual(nested_clone["tags"], [own])
        self.assertEqual(child_clone["tags"], [])
        self.assertNotEqual(child_clone["id"], child)
        self.assertEqual(self.record(source)["tags"], [source_tag])
        self.request("set", ids=[duplicate], field="title", value="Copied source")
        self.assert_effective(nested_clone["id"], {own: (True, False), source_tag: (False, True)})
        self.assert_effective(child_clone["id"], {own: (False, True)})
        self.request("move", ids=[nested, child, source], parent=destination)
        self.assertEqual(self.record(child), child_before)
        self.assertEqual(self.record(nested), nested_before)
        self.assertEqual(self.record(source)["tags"], [source_tag])
        self.assert_effective(source, {source_tag: (True, False), destination_tag: (False, True)})
        self.request("undo")
        self.assertIsNone(self.record(source)["parent"])
        self.assertEqual(self.record(source)["tags"], [source_tag])
        self.request("redo")
        self.assertEqual(self.record(child), child_before)
        # A same-parent duplicate also keeps inherited tags out of canonical storage.
        self.request("tag-remove", ids=[duplicate], tag=destination_tag)
        again = self.request("duplicate", ids=[duplicate], parent=destination)["focus"]
        self.assertEqual(self.record(again)["tags"], [source_tag])
        self.assert_effective(again, {source_tag: (True, False), destination_tag: (False, True)})

    def test_bookmark_duplicate_preserves_manual_overlap_without_materializing_defaults(self):
        inherited, own = self.tag("Inherited"), self.tag("Own")
        parent = self.enabled_folder("Parent", [inherited])
        source = self.create("Bookmark", tags=[own, inherited])
        duplicate = self.request("duplicate", ids=[source], parent=parent)["focus"]
        self.assertNotEqual(duplicate, source)
        self.assertEqual(self.record(duplicate)["tags"], [own, inherited])
        self.assert_effective(duplicate, {own: (True, False), inherited: (True, True)})
        self.request("tag-remove", ids=[duplicate], tag=inherited)
        again = self.request("duplicate", ids=[duplicate], parent=parent)["focus"]
        self.assertEqual(self.record(again)["tags"], [own])
        self.assert_effective(again, {own: (True, False), inherited: (False, True)})
        self.assert_effective(source, {own: (True, False), inherited: (True, False)})
        self.assertEqual(self.record(duplicate)["tags"], [own])
        self.assertIsNone(self.record(source)["parent"])

    def test_import_preserves_subtree_modes_and_manual_tags_without_materializing_defaults(self):
        source_tag = self.tag("Source")
        source = self.enabled_folder("Saved", [source_tag])
        child = self.create("Saved child", parent=source, link="https://example.test/")
        self.request("tag-remove", ids=[child], tag=source_tag)
        exports = []
        for format_, suffix in (("html", "html"), ("archive", "zip")):
            path = self.base / ("saved." + suffix)
            self.request("export", format=format_, path=str(path))
            exports.append(path)
        inherited = self.tag("Destination")
        parent = self.enabled_folder("Destination", [inherited])
        for path in exports:
            with self.subTest(format=path.suffix):
                before = (self.root / "library.json").read_bytes()
                wrapper = self.request("import", path=str(path), parent=parent)["focus"]
                self.assertEqual(self.record(wrapper)["tags"], [])
                self.assert_effective(wrapper, {inherited: (False, True)})
                self.assertEqual(self.record(wrapper)["inherit_tags"], "off")
                imported_folder = next(record for record in self.canonical()["bookmarks"]
                                       if record["parent"] == wrapper)
                imported_child = next(record for record in self.canonical()["bookmarks"]
                                      if record["parent"] == imported_folder["id"])
                self.assertEqual(imported_folder["inherit_tags"], "direct")
                self.assertEqual(imported_folder["tags"], [source_tag])
                self.assertEqual(imported_child["tags"], [])
                self.assert_effective(imported_folder["id"], {source_tag: (True, False)})
                self.assert_effective(imported_child["id"], {source_tag: (False, True)})
                after = (self.root / "library.json").read_bytes()
                self.request("undo")
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.request("redo")
                self.assertEqual((self.root / "library.json").read_bytes(), after)

    def test_plain_browser_folder_defaults_to_disabled(self):
        source = self.base / "plain.html"
        source.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p><DT><H3>Plain</H3>'
                          '<DL><p><DT><A HREF="https://example.test/">Child</A></DL></DL>',
                          encoding="utf-8")
        wrapper = self.request("import", path=str(source))["focus"]
        folder = next(record for record in self.canonical()["bookmarks"] if record["parent"] == wrapper)
        self.assertEqual(folder["inherit_tags"], "off")

    def test_toggle_rejects_bookmarks_and_unknown_ids_atomically(self):
        child = self.create("Bookmark")
        before = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for identifier in (child, "missing", None):
            with self.subTest(identifier=identifier):
                with self.assertRaises(backend.BookmarkError):
                    self.request("folder-inherit-tags", id=identifier)
                self.assertEqual((self.root / "library.json").read_bytes(), before)
                self.assertEqual((self.root / ".history/state.json").read_bytes(), history)

    def test_persisted_modes_require_folder_and_valid_enum(self):
        folder = self.create("Folder/")
        child = self.create("Bookmark")
        valid = self.canonical()
        for identifier, values in ((folder, (None, 0, 1, "true", [], {})),
                                   (child, (False, True, None, 0, "off", "direct", "nested"))):
            for value in values:
                with self.subTest(identifier=identifier, value=value):
                    invalid = copy.deepcopy(valid)
                    next(record for record in invalid["bookmarks"]
                         if record["id"] == identifier)["inherit_tags"] = value
                    (self.root / "library.json").write_text(json.dumps(invalid), encoding="utf-8")
                    with self.assertRaises(backend.BookmarkError):
                        self.request("state")
        (self.root / "library.json").write_text(json.dumps(valid), encoding="utf-8")
        self.assertEqual(self.request("state")["bookmarks"][0]["inherit_tags"], "off")


if __name__ == "__main__":
    unittest.main()
