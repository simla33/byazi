"""Portable nested modes reconstruct effective tags without copying assignments."""
from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from byazi import backend
from byazi import html as transfer


class NestedInheritanceTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.source = self.base / "source"

    def request(self, action, data=None, **fields):
        root = data or self.source
        return backend.dispatch({"action": action, **fields}, root,
                                root.with_name(root.name + "-view"))

    def library(self, data=None):
        return json.loads(((data or self.source) / "library.json").read_text(encoding="utf-8"))

    def tag(self, name, key, color, data=None):
        state = self.request("tag-add", data=data, name=name, key=key, color=color)
        return next(tag["id"] for tag in state["tags"] if tag["name"] == name)

    def tree(self):
        internal = self.tag("Internal", "i", "#123456")
        branch = self.tag("Branch", "b", "#654321")
        independent = self.tag("Independent", "n", "#ABCDEF")
        nested = self.request("create", title="Nested/", tags=[internal])["focus"]
        self.request("folder-inherit-tags", id=nested, mode="nested")
        direct = self.request("create", title="Direct/", parent=nested, tags=[branch])["focus"]
        self.request("folder-inherit-tags", id=direct, mode="direct")
        off = self.request("create", title="Off/", parent=direct)["focus"]
        leaf = self.request("create", title="Saved leaf", parent=off,
                            link="https://example.org/saved", tags=[independent])["focus"]
        direct_leaf = self.request("create", title="Direct leaf", parent=direct,
                                   link="https://example.org/direct", tags=[independent])["focus"]
        self.request("tag-remove", ids=[direct, off, leaf, direct_leaf], tag=internal)
        self.request("tag-remove", ids=[off, direct_leaf], tag=branch)
        return nested, direct, off, leaf

    def export(self, format_):
        path = self.base / ("saved.zip" if format_ == "archive" else "saved.html")
        self.request("export", path=str(path), format=format_)
        return path

    def named_records(self, data=None):
        library = self.library(data)
        tags = {tag["id"]: tag["name"] for tag in library["tags"]}
        return {record["title"]: {**record, "tags": [tags[tag] for tag in record["tags"]]}
                for record in library["bookmarks"]}

    def assert_canonical_modes(self, data):
        for record in self.library(data)["bookmarks"]:
            if record["kind"] == "folder":
                self.assertIsInstance(record["inherit_tags"], str)
                self.assertIn(record["inherit_tags"], ("off", "direct", "nested"))
            else:
                self.assertNotIn("inherit_tags", record)

    def assert_effective(self, state, identifier, expected):
        records = state["bookmarks"] if "bookmarks" in state else state["results"]
        record = next(record for record in records if record["id"] == identifier)
        self.assertEqual(len(record["tags"]), len(expected))
        self.assertEqual({tag["name"]: (tag["manual"], tag.get("inherited", False))
                          for tag in record["tags"]}, expected)
        return record

    def tree_effective(self):
        return {
            "Nested": {"Internal": (True, False)},
            "Direct": {"Branch": (True, False), "Internal": (False, True)},
            "Off": {"Branch": (False, True), "Internal": (False, True)},
            "Saved leaf": {"Independent": (True, False), "Internal": (False, True)},
            "Direct leaf": {"Independent": (True, False), "Branch": (False, True),
                            "Internal": (False, True)},
        }

    def test_all_modes_roundtrip_preserves_manual_assignments_and_reconstructs_effective_tags(self):
        self.tree()
        expected = self.named_records()
        original = self.library()
        for format_ in ("archive", "html"):
            with self.subTest(format=format_):
                path = self.export(format_)
                if format_ == "archive":
                    with zipfile.ZipFile(path) as bundle:
                        manifest = json.loads(bundle.read("manifest.json"))
                        browser_html = bundle.read("bookmarks.html").decode("utf-8")
                    self.assertEqual(manifest["library"], original)
                else:
                    browser_html = path.read_text(encoding="utf-8")
                    parsed = transfer.parse_html(path)["nodes"]
                    self.assertEqual({node["title"]: node["inherit_tags"] for node in parsed
                                      if node["kind"] == "folder"},
                                     {"Nested": "nested", "Direct": "direct", "Off": "off"})
                self.assertEqual(browser_html.count('BYAZI_INHERIT_TAGS="nested"'), 1)
                self.assertEqual(browser_html.count('BYAZI_INHERIT_TAGS="true"'), 1)
                self.assertEqual(browser_html.count("BYAZI_INHERIT_TAGS="), 2)
                destination = self.base / f"roundtrip-{format_}"
                state = self.request("import", data=destination, path=str(path))
                self.assert_canonical_modes(destination)
                restored = self.named_records(destination)
                for title, record in expected.items():
                    self.assertEqual(restored[title]["tags"], record["tags"])
                    self.assertNotEqual(restored[title]["id"], record["id"])
                    if record["kind"] == "folder":
                        self.assertEqual(restored[title]["inherit_tags"], record["inherit_tags"])
                    self.assert_effective(state, restored[title]["id"], self.tree_effective()[title])
                self.assertEqual(restored["Direct"]["parent"], restored["Nested"]["id"])
                self.assertEqual(restored["Off"]["parent"], restored["Direct"]["id"])
                self.assertEqual(restored["Saved leaf"]["parent"], restored["Off"]["id"])
                self.assertEqual(restored["Direct leaf"]["parent"], restored["Direct"]["id"])
                self.assert_effective(self.request("search", data=destination, query="i n"),
                                      restored["Saved leaf"]["id"], self.tree_effective()["Saved leaf"])
                # Off and direct intervening folders do not block the nested ancestor.
                for parent, tags in (("Off", ["Internal"]),
                                     ("Direct", ["Branch", "Internal"]),
                                     ("Nested", ["Internal"])):
                    state = self.request("create", data=destination, title=f"Future {parent}",
                                         parent=restored[parent]["id"], link="https://example.org/new")
                    self.assertEqual(self.named_records(destination)[f"Future {parent}"]["tags"], [])
                    self.assert_effective(state, state["focus"], {tag: (False, True) for tag in tags})
                child = self.request("create", data=destination, title="Future folder/",
                                     parent=restored["Off"]["id"])["focus"]
                state = self.request("create", data=destination, title="Future deep leaf", parent=child,
                                     link="https://example.org/deep")
                final = self.named_records(destination)
                self.assertEqual(final["Future folder"]["inherit_tags"], "off")
                self.assertEqual(final["Future folder"]["tags"], [])
                self.assertEqual(final["Future deep leaf"]["tags"], [])
                self.assert_effective(state, child, {"Internal": (False, True)})
                self.assert_effective(state, state["focus"], {"Internal": (False, True)})
                self.assertEqual(final["Saved leaf"]["tags"], ["Independent"])
                self.assertEqual(final["Direct leaf"]["tags"], ["Independent"])
                self.assertEqual(self.library(), original)

    def test_legacy_boolean_archives_upgrade_both_values_without_canonical_booleans(self):
        self.tree()
        source = self.export("archive")
        with zipfile.ZipFile(source) as bundle:
            entries = [(info, bundle.read(info)) for info in bundle.infolist()]
        manifest = json.loads(next(data for info, data in entries if info.filename == "manifest.json"))
        for record in manifest["library"]["bookmarks"]:
            if record["kind"] == "folder":
                record["inherit_tags"] = record["inherit_tags"] != "off"
        old = self.base / "legacy.zip"
        with zipfile.ZipFile(old, "w") as bundle:
            for info, data in entries:
                bundle.writestr(info, json.dumps(manifest).encode("utf-8")
                                if info.filename == "manifest.json" else data)
        destination = self.base / "legacy-restored"
        state = self.request("import", data=destination, path=str(old))
        self.assert_canonical_modes(destination)
        restored = self.named_records(destination)
        self.assertEqual(restored["Nested"]["inherit_tags"], "direct")
        self.assertEqual(restored["Direct"]["inherit_tags"], "direct")
        self.assertEqual(restored["Off"]["inherit_tags"], "off")
        self.assertEqual(restored["Saved leaf"]["tags"], ["Independent"])
        self.assert_effective(state, restored["Direct"]["id"],
                              {"Branch": (True, False), "Internal": (False, True)})
        self.assert_effective(state, restored["Off"]["id"], {"Branch": (False, True)})
        self.assert_effective(state, restored["Saved leaf"]["id"], {"Independent": (True, False)})
        self.assert_effective(state, restored["Direct leaf"]["id"],
                              {"Independent": (True, False), "Branch": (False, True)})
        for parent, expected in (("Nested", ["Internal"]), ("Direct", ["Branch"]), ("Off", [])):
            state = self.request("create", data=destination, title=f"Legacy {parent}",
                                 parent=restored[parent]["id"], link="https://example.org/legacy")
            self.assertEqual(self.named_records(destination)[f"Legacy {parent}"]["tags"], [])
            self.assert_effective(state, state["focus"], {tag: (False, True) for tag in expected})
        reexport = self.base / "legacy-reexport.zip"
        self.request("export", data=destination, path=str(reexport), format="archive")
        with zipfile.ZipFile(reexport) as bundle:
            self.assertEqual(json.loads(bundle.read("manifest.json"))["library"], self.library(destination))

    def test_import_derives_external_nested_tags_without_materializing_defaults_atomically(self):
        self.tree()
        saved = self.named_records()
        for format_ in ("archive", "html"):
            path = self.export(format_)
            for mode in ("off", "direct", "nested"):
                with self.subTest(format=format_, mode=mode):
                    destination = self.base / f"external-{format_}-{mode}"
                    outer_tag = self.tag("Outer", "o", "#112233", destination)
                    target_tag = self.tag("Target", "t", "#445566", destination)
                    outer = self.request("create", data=destination, title="Outer/",
                                         tags=[outer_tag])["focus"]
                    self.request("folder-inherit-tags", data=destination, id=outer, mode="nested")
                    target = self.request("create", data=destination, title="Target/", parent=outer,
                                          tags=[target_tag])["focus"]
                    self.request("folder-inherit-tags", data=destination, id=target, mode=mode)
                    before = self.library(destination)
                    response = self.request("import", data=destination, path=str(path), parent=target)
                    after = self.library(destination)
                    restored = self.named_records(destination)
                    wrapper = next(record for record in restored.values() if record["id"] == response["focus"])
                    external = {"Outer": (False, True)}
                    if mode == "nested":
                        external["Target"] = (False, True)
                    wrapper_tags = {"Outer": (False, True)}
                    if mode != "off":
                        wrapper_tags["Target"] = (False, True)
                    self.assertEqual(wrapper["tags"], [])
                    self.assertEqual(wrapper["inherit_tags"], "off")
                    self.assertEqual(wrapper["parent"], target)
                    self.assert_effective(response, wrapper["id"], wrapper_tags)
                    self.assertEqual(restored["Target"]["tags"], ["Target"])
                    for title, record in saved.items():
                        self.assertEqual(restored[title]["tags"], record["tags"])
                        if record["kind"] == "folder":
                            self.assertEqual(restored[title]["inherit_tags"], record["inherit_tags"])
                        self.assert_effective(response, restored[title]["id"],
                                              {**self.tree_effective()[title], **external})
                    self.assert_canonical_modes(destination)
                    self.assert_effective(self.request("search", data=destination, query="o i n"),
                                          restored["Saved leaf"]["id"],
                                          {**self.tree_effective()["Saved leaf"], **external})
                    self.request("undo", data=destination)
                    self.assertEqual(self.library(destination), before)
                    response = self.request("redo", data=destination)
                    self.assertEqual(self.library(destination), after)
                    self.assert_effective(response, restored["Saved leaf"]["id"],
                                          {**self.tree_effective()["Saved leaf"], **external})
                    state = self.request("move", data=destination, ids=[wrapper["id"]], parent=None)
                    for title, record in saved.items():
                        self.assertEqual(self.named_records(destination)[title]["tags"], record["tags"])
                        self.assert_effective(state, restored[title]["id"], self.tree_effective()[title])

    def test_duplicate_html_folders_use_mode_precedence_in_every_order(self):
        source = self.base / "duplicates.html"
        for modes in itertools.product(("false", "true", "nested"), repeat=2):
            with self.subTest(modes=modes):
                source.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>' + "".join(
                    f'<H3 BYAZI_INHERIT_TAGS="{mode}">Same</H3><DL>'
                    f'<A HREF="https://example.org/{index}">Child {index}</A></DL>'
                    for index, mode in enumerate(modes)) + '</DL>', encoding="utf-8")
                parsed = transfer.parse_html(source)
                folders = [node for node in parsed["nodes"] if node["kind"] == "folder"]
                self.assertEqual(len(folders), 1)
                expected = "nested" if "nested" in modes else "direct" if "true" in modes else "off"
                self.assertEqual(folders[0]["inherit_tags"], expected)
                self.assertEqual(parsed["report"]["merged"], 1)
                children = [node for node in parsed["nodes"] if node["kind"] == "bookmark"]
                self.assertEqual(len(children), 2)
                self.assertTrue(all(node["parent"] == folders[0]["id"] for node in children))

    def test_html_export_rejects_noncanonical_modes_and_bookmark_flags(self):
        nested, _, _, leaf = self.tree()
        cases = [(nested, mode) for mode in (False, True, None, 0, [], {}, "true", "Nested")]
        cases += [(leaf, mode) for mode in (False, True, "off", "direct", "nested")]
        for identifier, mode in cases:
            with self.subTest(identifier=identifier, mode=mode):
                library = copy.deepcopy(self.library())
                next(record for record in library["bookmarks"]
                     if record["id"] == identifier)["inherit_tags"] = mode
                with self.assertRaises(transfer.TransferError):
                    transfer.render_html(library)


if __name__ == "__main__":
    unittest.main()
