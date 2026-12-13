"""Folder inheritance survives interchange without retagging saved children."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from byazi import archive, backend
from byazi import html as transfer


class FolderInheritanceTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.data = self.base / "source-library"

    def request(self, action, data=None, **fields):
        root = data or self.data
        return backend.dispatch({"action": action, **fields}, root,
                                root.with_name(root.name + "-view"))

    def canonical(self, data=None):
        return json.loads(((data or self.data) / "library.json").read_text(encoding="utf-8"))

    def record(self, identifier, data=None):
        return next(record for record in self.canonical(data)["bookmarks"]
                    if record["id"] == identifier)

    def tag(self, name, key, color, data=None):
        state = self.request("tag-add", data=data, name=name, key=key, color=color)
        return next(tag["id"] for tag in state["tags"] if tag["name"] == name)

    def source_tree(self):
        inherited = self.tag("Inherited", "i", "#123456")
        independent = self.tag("Independent", "n", "#654321")
        enabled = self.request("create", title="Enabled/", tags=[inherited])["focus"]
        self.request("folder-inherit-tags", id=enabled, mode="direct")
        child = self.request("create", title="Independent child", parent=enabled,
                             link="https://example.org/child", tags=[independent])["focus"]
        self.assertEqual(self.record(child)["tags"], [independent])
        self.request("tag-remove", ids=[child], tag=inherited)
        disabled = self.request("create", title="Disabled/", parent=enabled)["focus"]
        self.request("folder-inherit-tags", id=disabled, mode="direct")
        self.request("folder-inherit-tags", id=disabled, mode="off")
        self.request("tag-remove", ids=[disabled], tag=inherited)
        self.request("create", title="Nested child", parent=disabled,
                     link="https://example.org/nested")
        return enabled, disabled, child

    def assert_effective(self, state, identifier, expected):
        record = next(record for record in state["bookmarks"] if record["id"] == identifier)
        self.assertEqual({tag["name"]: (tag["manual"], tag.get("inherited", False))
                          for tag in record["tags"]}, expected)
        return record

    def export(self, format_):
        path = self.base / ("saved.zip" if format_ == "archive" else "saved.html")
        self.request("export", path=str(path), format=format_)
        return path

    def rewrite_bundle(self, source, destination, change):
        with zipfile.ZipFile(source) as bundle:
            entries = [(info, bundle.read(info)) for info in bundle.infolist()]
        manifest = json.loads(next(data for info, data in entries
                                   if info.filename == "manifest.json"))
        change(manifest["library"])
        with zipfile.ZipFile(destination, "w") as bundle:
            for info, data in entries:
                bundle.writestr(info, json.dumps(manifest).encode("utf-8")
                                if info.filename == "manifest.json" else data)

    def assert_roundtrip(self, format_):
        _, _, source_child = self.source_tree()
        content = b"attachment bytes\x00\xff"
        if format_ == "archive":
            self.request("attachments-begin", id=source_child, session="inheritance-transfer")
            directory = self.data / "attachments" / source_child
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "notes.txt").write_bytes(content)
            self.request("attachments-end", id=source_child, session="inheritance-transfer")
        original = self.canonical()
        path = self.export(format_)
        if format_ == "archive":
            with zipfile.ZipFile(path) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest["version"], 1)
            self.assertEqual(manifest["library"], original)
        else:
            parsed = transfer.parse_html(path)["nodes"]
            folders = {node["title"]: node for node in parsed if node["kind"] == "folder"}
            self.assertEqual(folders["Enabled"]["inherit_tags"], "direct")
            self.assertEqual(folders["Disabled"]["inherit_tags"], "off")
            self.assertTrue(all("inherit_tags" not in node for node in parsed
                                if node["kind"] == "bookmark"))

        destination = self.base / "restored-library"
        outer_tag = self.tag("Destination", "d", "#ABCDEF", destination)
        outer = self.request("create", data=destination, title="Destination/",
                             tags=[outer_tag])["focus"]
        self.request("folder-inherit-tags", data=destination, id=outer, mode="direct")
        before = (destination / "library.json").read_bytes()
        response = self.request("import", data=destination, path=str(path), parent=outer)
        after = (destination / "library.json").read_bytes()
        restored = self.canonical(destination)
        records = {record["title"]: record for record in restored["bookmarks"]}
        tags = {tag["id"]: tag["name"] for tag in restored["tags"]}
        container = self.record(response["focus"], destination)
        self.assertEqual(container["parent"], outer)
        self.assertEqual(container["tags"], [])
        self.assertEqual(container["inherit_tags"], "off")
        self.assert_effective(response, container["id"], {"Destination": (False, True)})
        enabled, disabled = records["Enabled"], records["Disabled"]
        self.assertEqual(enabled["inherit_tags"], "direct")
        self.assertEqual(disabled["inherit_tags"], "off")
        self.assertEqual(enabled["parent"], container["id"])
        self.assertEqual(disabled["parent"], enabled["id"])
        self.assertEqual([tags[tag] for tag in enabled["tags"]], ["Inherited"])
        self.assertEqual(disabled["tags"], [])
        child = records["Independent child"]
        self.assertEqual(child["parent"], enabled["id"])
        self.assertEqual([tags[tag] for tag in child["tags"]], ["Independent"])
        self.assertNotIn("inherit_tags", child)
        self.assertEqual(records["Nested child"]["tags"], [])
        self.assertEqual(records["Nested child"]["parent"], disabled["id"])
        self.assert_effective(response, enabled["id"], {"Inherited": (True, False)})
        self.assert_effective(response, disabled["id"], {"Inherited": (False, True)})
        enriched_child = self.assert_effective(response, child["id"],
                                               {"Independent": (True, False), "Inherited": (False, True)})
        self.assert_effective(response, records["Nested child"]["id"], {})
        self.assertTrue({record["id"] for record in original["bookmarks"]}.isdisjoint(
            record["id"] for record in restored["bookmarks"]))
        if format_ == "archive":
            original_child = next(record for record in original["bookmarks"] if record["id"] == source_child)
            self.assertEqual(child["attachments"], original_child["attachments"])
            self.assertEqual(child["next_attachment"], original_child["next_attachment"])
            attachment = Path(enriched_child["attachments"][0]["path"])
            self.assertEqual(attachment.read_bytes(), content)
        self.request("undo", data=destination)
        self.assertEqual((destination / "library.json").read_bytes(), before)
        if format_ == "archive":
            self.assertFalse(attachment.exists())
        response = self.request("redo", data=destination)
        self.assertEqual((destination / "library.json").read_bytes(), after)
        self.assert_effective(response, child["id"],
                              {"Independent": (True, False), "Inherited": (False, True)})
        if format_ == "archive":
            self.assertEqual(attachment.read_bytes(), content)
        new_child = self.request("create", data=destination, title="Future child",
                                 parent=enabled["id"], link="https://example.org/future")["focus"]
        self.assertEqual(self.record(new_child, destination)["tags"], [])
        self.assert_effective(self.request("state", data=destination), new_child,
                              {"Inherited": (False, True)})
        new_disabled_child = self.request("create", data=destination, title="Future disabled child",
                                          parent=disabled["id"], link="https://example.org/off")["focus"]
        self.assertEqual(self.record(new_disabled_child, destination)["tags"], [])
        self.assert_effective(self.request("state", data=destination), new_disabled_child, {})
        self.assertEqual(self.canonical(), original)

    def test_move_and_copy_keep_subtree_attachment_identity_and_manual_tags(self):
        source, disabled, child = self.source_tree()
        inherited = self.tag("Destination", "d", "#ABCDEF")
        destination = self.request("create", title="Destination/", tags=[inherited])["focus"]
        self.request("folder-inherit-tags", id=destination, mode="nested")
        self.request("attachments-begin", id=child, session="inheritance-copy")
        attachment = self.data / "attachments" / child / "notes.txt"
        content = b"original attachment\x00\xff"
        attachment.parent.mkdir(parents=True, exist_ok=True)
        attachment.write_bytes(content)
        self.request("attachments-end", id=child, session="inheritance-copy")
        originals = {record["id"]: record for record in self.canonical()["bookmarks"]}
        before = (self.data / "library.json").read_bytes()
        state = self.request("duplicate", ids=[source, child, disabled], parent=destination)
        clone = state["focus"]
        clone_child = next(record for record in state["bookmarks"]
                           if record["parent"] == clone and record["title"] == "Independent child")
        clone_disabled = next(record for record in state["bookmarks"]
                              if record["parent"] == clone and record["title"] == "Disabled")
        cloned = [record for record in state["bookmarks"] if record["id"] not in originals]
        self.assertEqual(len(cloned), 4)
        self.assertNotEqual(clone_child["id"], child)
        self.assertEqual(self.record(clone)["tags"], originals[source]["tags"])
        self.assertEqual(self.record(clone_child["id"])["tags"], originals[child]["tags"])
        self.assertEqual(self.record(clone_disabled["id"])["tags"], [])
        self.assertEqual(self.record(clone_child["id"])["attachments"], originals[child]["attachments"])
        self.assertEqual(self.record(clone_child["id"])["next_attachment"], originals[child]["next_attachment"])
        copied_attachment = Path(clone_child["attachments"][0]["path"])
        self.assertNotEqual(copied_attachment, attachment)
        self.assertEqual(copied_attachment.read_bytes(), content)
        self.assert_effective(state, clone_child["id"],
                              {"Independent": (True, False), "Inherited": (False, True),
                               "Destination": (False, True)})
        after = (self.data / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.assertFalse(copied_attachment.exists())
        self.assertEqual(attachment.read_bytes(), content)
        self.request("redo")
        self.assertEqual((self.data / "library.json").read_bytes(), after)
        self.assertEqual(copied_attachment.read_bytes(), content)
        self.request("set", ids=[clone], field="title", value="Copy")
        state = self.request("move", ids=[source, child], parent=destination)
        self.assertEqual(self.record(source)["tags"], originals[source]["tags"])
        self.assertEqual(self.record(child), originals[child])
        self.assertEqual(self.record(disabled), originals[disabled])
        moved_child = self.assert_effective(state, child,
                                            {"Independent": (True, False), "Inherited": (False, True),
                                             "Destination": (False, True)})
        self.assertEqual(Path(moved_child["attachments"][0]["path"]), attachment)
        self.assertEqual(attachment.read_bytes(), content)
        state = self.request("move", ids=[source], parent=None)
        self.assert_effective(state, child, {"Independent": (True, False), "Inherited": (False, True)})
        self.assertEqual(self.record(child), originals[child])

    def test_archive_roundtrip_preserves_flags_and_independent_child_tags(self):
        self.assert_roundtrip("archive")

    def test_html_roundtrip_preserves_flags_and_independent_child_tags(self):
        self.assert_roundtrip("html")

    def test_old_archive_without_folder_flags_imports_disabled(self):
        self.source_tree()
        source = self.export("archive")
        old = self.base / "old.zip"

        def omit_flags(library):
            for record in library["bookmarks"]:
                record.pop("inherit_tags", None)

        self.rewrite_bundle(source, old, omit_flags)
        destination = self.base / "old-restored"
        response = self.request("import", data=destination, path=str(old))
        folders = [record for record in response["bookmarks"] if record["kind"] == "folder"]
        self.assertTrue(folders)
        self.assertTrue(all(record["inherit_tags"] == "off" for record in folders))
        self.assertTrue(all(record["inherit_tags"] == "off"
                            for record in self.canonical(destination)["bookmarks"]
                            if record["kind"] == "folder"))
        enabled = next(record for record in folders if record["title"] == "Enabled")
        child = self.request("create", data=destination, title="Old folder child",
                             parent=enabled["id"], link="https://example.org/old")["focus"]
        self.assertEqual(self.record(child, destination)["tags"], [])
        self.request("export", data=destination, path=str(self.base / "old-reexport.zip"),
                     format="archive")

    def test_html_only_exact_supported_values_enable_folder_inheritance(self):
        attributes = [("", "off"), (' BYAZI_INHERIT_TAGS="false"', "off"),
                      (' BYAZI_INHERIT_TAGS="1"', "off"), (' BYAZI_INHERIT_TAGS="yes"', "off"),
                      (' BYAZI_INHERIT_TAGS="TRUE"', "off"),
                      (' BYAZI_INHERIT_TAGS=" true "', "off"), (" BYAZI_INHERIT_TAGS", "off"),
                      (' BYAZI_INHERIT_TAGS="direct"', "off"),
                      (' BYAZI_INHERIT_TAGS="NESTED"', "off"),
                      (' BYAZI_INHERIT_TAGS=" nested "', "off"),
                      (' BYAZI_INHERIT_TAGS="true"', "direct"),
                      (' BYAZI_INHERIT_TAGS="nested"', "nested")]
        for index, (attribute, expected) in enumerate(attributes):
            with self.subTest(attribute=attribute):
                source = self.base / f"browser-{index}.html"
                source.write_text(
                    '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>'
                    f'<DT><H3{attribute} TAGS="Folder">Browser folder</H3><DL>'
                    '<DT><A HREF="https://example.org/" BYAZI_INHERIT_TAGS="true">Child</A>'
                    '</DL></DL>', encoding="utf-8")
                nodes = transfer.parse_html(source)["nodes"]
                self.assertEqual(nodes[0]["inherit_tags"], expected)
                self.assertNotIn("inherit_tags", nodes[1])
                destination = self.base / f"browser-library-{index}"
                response = self.request("import", data=destination, path=str(source))
                folder = next(record for record in response["bookmarks"]
                              if record["title"] == "Browser folder")
                self.assertEqual(folder["inherit_tags"], expected)
                child = next(record for record in self.canonical(destination)["bookmarks"]
                             if record["title"] == "Child")
                self.assertEqual(child["tags"], [])
                self.assertNotIn("inherit_tags", child)

    def test_html_duplicate_folder_merge_preserves_explicit_enable(self):
        source = self.base / "duplicates.html"
        for first, second in (("true", "false"), ("false", "true")):
            with self.subTest(first=first):
                source.write_text(
                    '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>'
                    f'<H3 BYAZI_INHERIT_TAGS="{first}">Same</H3><DL></DL>'
                    f'<H3 BYAZI_INHERIT_TAGS="{second}">Same</H3><DL></DL></DL>',
                    encoding="utf-8")
                nodes = transfer.parse_html(source)["nodes"]
                self.assertEqual(len(nodes), 1)
                self.assertEqual(nodes[0]["inherit_tags"], "direct")

    def test_archive_rejects_noncanonical_inheritance_metadata_without_mutation(self):
        enabled, _, child = self.source_tree()
        source = self.export("archive")
        destination = self.base / "protected-library"
        self.request("create", data=destination, title="Keep", link="https://example.org/keep")
        before = (destination / "library.json").read_bytes()
        history = (destination / ".history/state.json").read_bytes()
        cases = [(enabled, "inherit_tags", value)
                 for value in (None, 0, 1, 1.0, "true", "false", "Nested", "unknown", [], {})]
        cases += [(child, "inherit_tags", value)
                  for value in (False, True, "off", "direct", "nested")]
        cases += [(enabled, "unexpected", True), (child, "unexpected", True),
                  (enabled, "child_count", 3), (child, "attachment_dir", "/tmp/untrusted")]
        for index, (identifier, field, value) in enumerate(cases):
            with self.subTest(identifier=identifier, field=field, value=value):
                def corrupt(library):
                    record = next(record for record in library["bookmarks"]
                                  if record["id"] == identifier)
                    record[field] = value

                malformed = self.base / f"malformed-{index}.zip"
                self.rewrite_bundle(source, malformed, corrupt)
                with self.assertRaises(archive.ArchiveError):
                    self.request("import", data=destination, path=str(malformed))
                self.assertEqual((destination / "library.json").read_bytes(), before)
                self.assertEqual((destination / ".history/state.json").read_bytes(), history)
                invalid = copy.deepcopy(self.canonical())
                corrupt(invalid)
                output = self.base / f"invalid-export-{index}.zip"
                with self.assertRaises(archive.ArchiveError):
                    archive.write_archive(output, invalid, self.data / "attachments", b"")
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
