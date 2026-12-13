"""Import/export consumer contracts spanning storage, history and attachment bytes."""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import string
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from byazi import backend


BROWSER_HTML = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1><DL><p>
<DT><H3 ADD_DATE="1600000000">Development</H3>
<DD>Folder description
<DL><p>
<DT><A HREF="https://example.org/?a=1&amp;b=2" ADD_DATE="1600000001"
 LAST_MODIFIED="1700000001" TAGS="Programming,Work">Café &amp; &lt;code&gt;</A>
<DD>First line<BR>Second &amp; final line
<DT><A HREF="javascript:alert(1)">Unsafe bookmarklet</A>
</DL><p></DL><p>
"""


class BookmarkTransferTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.data = self.base / "library"
        self.source = self.base / "browser's bookmarks.html"
        self.source.write_text(BROWSER_HTML, encoding="utf-8")

    def request(self, action, data=None, **fields):
        root = data or self.data
        return backend.dispatch({"action": action, **fields}, root, root.with_name(root.name + "-view"))

    def canonical(self, data=None):
        return json.loads(((data or self.data) / "library.json").read_text(encoding="utf-8"))

    def record(self, identifier, data=None):
        return next(record for record in self.canonical(data)["bookmarks"] if record["id"] == identifier)

    def test_browser_import_preserves_hierarchy_metadata_and_is_one_undo(self):
        parent = self.request("create", title="Existing/")["focus"]
        kept = self.request("create", title="Keep", link="https://keep.example/", parent=parent)["focus"]
        original_tag = self.request("tag-add", name="Programming", key="p", color="#AABBCC")["tags"][0]
        before = (self.data / "library.json").read_bytes()
        response = self.request("import", path=str(self.source), parent=parent)
        container = self.record(response["focus"])
        records = self.canonical()["bookmarks"]
        folder = next(record for record in records if record["title"] == "Development")
        page = next(record for record in records if record["title"] == "Café & <code>")
        self.assertEqual(container["parent"], parent)
        self.assertEqual(folder["parent"], container["id"])
        self.assertEqual(folder["description"].strip(), "Folder description")
        self.assertEqual(page["parent"], folder["id"])
        self.assertEqual(page["link"], "https://example.org/?a=1&b=2")
        self.assertEqual(page["description"].strip(), "First line\nSecond & final line")
        self.assertEqual((page["created"], page["modified"]), (1600000001, 1700000001))
        tags = {tag["id"]: tag for tag in self.canonical()["tags"]}
        self.assertEqual({tags[tag]["name"] for tag in page["tags"]}, {"Programming", "Work"})
        self.assertEqual(tags[original_tag["id"]], original_tag)
        self.assertEqual(self.record(kept)["title"], "Keep")
        self.assertEqual(len(response["report"]["skipped"]), 1)
        after = (self.data / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.data / "library.json").read_bytes(), after)

    def test_description_attributes_survive_import_and_yield_to_dd(self):
        self.source.write_text(
            '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><H3>Folder</H3><DL>'
            '<A HREF="https://example.org/attribute" DESCRIPTION="Café &amp; &quot;notes&quot;&#10;日本語">Attribute</A>'
            '<A HREF="https://example.org/both" DESCRIPTION="Attribute fallback">Both</A>'
            '<DD>Preferred &amp; description<BR>Second line'
            '<A HREF="https://example.org/empty" DESCRIPTION="Keep fallback">Empty DD</A><DD>'
            '<A HREF="https://example.org/control" DESCRIPTION="Clean&#x200D; text">Control</A>'
            '</DL></DL>', encoding="utf-8")
        response = self.request("import", path=str(self.source))
        records = {record["title"]: record for record in self.canonical()["bookmarks"]}
        self.assertEqual(records["Attribute"]["description"], 'Café & "notes"\n日本語')
        self.assertEqual(records["Both"]["description"], "Preferred & description\nSecond line")
        self.assertEqual(records["Empty DD"]["description"], "Keep fallback")
        self.assertEqual(records["Control"]["description"], "Clean text")
        for title in ("Attribute", "Both", "Empty DD", "Control"):
            self.assertEqual(records[title]["parent"], records["Folder"]["id"])
        self.assertEqual(response["report"]["bookmarks"], 4)
        self.assertEqual(response["report"]["folders"], 1)
        self.assertEqual(response["report"]["warnings"],
                         ["Removed control/format characters from description"])

    def test_archive_round_trip_preserves_bytes_numbers_and_resolves_tag_conflicts(self):
        folder = self.request("create", title="Research/")["focus"]
        page = self.request("create", title="Paper", parent=folder, link="https://example.org/paper",
                            description="Description\nwith Unicode λ")["focus"]
        tag = self.request("tag-add", name="Programming", key="prog2", color="#AABBCC")["tags"][0]
        self.request("tag-assign", ids=[page], tag=tag["id"])
        state = self.request("attachments-begin", id=page, session="transfer-test")
        attachment_dir = Path(next(record for record in state["bookmarks"] if record["id"] == page)["attachment_dir"])
        (attachment_dir / "obsolete.txt").write_bytes(b"delete me")
        self.request("attachments-end", id=page, session="transfer-test")
        self.request("attachments-begin", id=page, session="transfer-test")
        # Keep distinct live inodes so this sparse-number archive fixture cannot
        # be mistaken for a rename after filesystem inode reuse.
        payload = bytes(range(256)) * 17
        (attachment_dir / "payload.bin").write_bytes(payload)
        (attachment_dir / "notes/empty").mkdir(parents=True)
        (attachment_dir / "notes/readme.txt").write_text("Nested attachment\nλ", encoding="utf-8")
        (attachment_dir / "obsolete.txt").unlink()
        self.request("attachments-end", id=page, session="transfer-test")
        original = self.record(page)
        archive = self.base / "portable library.zip"
        history = (self.data / ".history/state.json").read_bytes()
        self.request("export", path=str(archive), format="archive")
        self.assertEqual((self.data / ".history/state.json").read_bytes(), history)
        destination = self.base / "restored"
        response = self.request("import", data=destination, path=str(archive))
        restored = next(record for record in self.canonical(destination)["bookmarks"] if record["title"] == "Paper")
        for field in ("title", "link", "description", "created", "modified", "attachments", "next_attachment"):
            self.assertEqual(restored[field], original[field], field)
        self.assertGreater(min(item["number"] for item in restored["attachments"]), 1)
        restored_bytes = destination / "attachments" / restored["id"]
        self.assertEqual((restored_bytes / "payload.bin").read_bytes(), payload)
        self.assertEqual((restored_bytes / "notes/readme.txt").read_text(encoding="utf-8"), "Nested attachment\nλ")
        self.assertTrue((restored_bytes / "notes/empty").is_dir())
        restored_tag = self.canonical(destination)["tags"][0]
        self.assertEqual({key: restored_tag[key] for key in ("name", "key", "color")},
                         {key: tag[key] for key in ("name", "key", "color")})
        self.request("undo", data=destination)
        self.assertEqual(self.canonical(destination)["bookmarks"], [])
        self.assertFalse(restored_bytes.exists())
        self.request("redo", data=destination)
        self.assertEqual((restored_bytes / "payload.bin").read_bytes(), payload)
        colliding = self.base / "colliding"
        existing_tag = self.request("tag-add", data=colliding, name="Existing", key="prog2", color="#AABBCC")["tags"][0]
        merged = self.request("import", data=colliding, path=str(archive))
        merged_tags = {item["name"]: item for item in self.canonical(colliding)["tags"]}
        self.assertEqual(merged_tags["Existing"], existing_tag)
        self.assertEqual(merged_tags["Programming"]["key"], "p")
        self.assertNotEqual(merged_tags["Programming"]["color"], "#AABBCC")
        self.assertEqual(merged["report"]["tag_conflicts"], 1)
        merged_page = next(record for record in self.canonical(colliding)["bookmarks"] if record["title"] == "Paper")
        self.assertEqual(merged_page["tags"], [merged_tags["Programming"]["id"]])
        self.assertEqual([item["id"] for item in self.request("search", data=colliding, query="p")["results"]],
                         [merged_page["id"]])
        self.assertEqual(self.request("search", data=colliding, query="prog2")["results"], [])
        self.assertEqual(response["report"]["attachments"], 2)

    def test_auto_allocation_and_html_import_extend_beyond_single_character_keys(self):
        for index, key in enumerate(string.ascii_lowercase + string.digits):
            self.request("tag-add", name=f"Tag {index}", key=key, color=f"#{index + 1:06X}")
        preferred = next(tag for tag in self.request("tag-add", name="Preferred", key="aa")["tags"]
                         if tag["name"] == "Preferred")
        automatic = next(tag for tag in self.request("tag-add", name="Automatic")["tags"]
                         if tag["name"] == "Automatic")
        self.assertEqual(preferred["key"], "aa")
        self.assertEqual(automatic["key"], "ab")
        page = self.request("create", title="Original", tags=[automatic["id"]])["focus"]
        self.assertEqual([item["id"] for item in self.request("search", query="ab")["results"]], [page])
        self.source.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>'
                               '<DT><A HREF="https://example.org" TAGS="Fresh,Second">New</A></DL>', encoding="utf-8")
        before = (self.data / "library.json").read_bytes()
        response = self.request("import", path=str(self.source))
        tags = {tag["name"]: tag for tag in self.canonical()["tags"]}
        self.assertEqual(len(tags), 40)
        self.assertEqual([tags[name]["key"] for name in ("Fresh", "Second")], ["ac", "ad"])
        self.assertEqual(response["report"]["tags_added"], 2)
        imported = next(record for record in self.canonical()["bookmarks"] if record["title"] == "New")
        result = self.request("search", query="ac ad")
        self.assertEqual(result["tag_keys"], ["ac", "ad"])
        self.assertEqual([item["id"] for item in result["results"]], [imported["id"]])
        self.assertEqual(self.record(page)["title"], "Original")
        after = (self.data / "library.json").read_bytes()
        self.request("undo")
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.request("redo")
        self.assertEqual((self.data / "library.json").read_bytes(), after)

    def test_rejected_archive_and_empty_import_leave_existing_library_unchanged(self):
        page = self.request("create", title="Keep", link="https://example.org")["focus"]
        archive = self.base / "malicious.zip"
        self.request("export", path=str(archive), format="archive")
        with zipfile.ZipFile(archive, "a") as stream:
            stream.writestr("../escaped.txt", "must not escape")
        before = (self.data / "library.json").read_bytes()
        history = (self.data / ".history/state.json").read_bytes()
        with self.assertRaises(ValueError):
            self.request("import", path=str(archive))
        self.assertFalse((self.base / "escaped.txt").exists())
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.assertEqual((self.data / ".history/state.json").read_bytes(), history)
        self.request("set", ids=[page], field="title", value="Changed")
        self.request("undo")
        self.source.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>'
                               '<DT><A HREF="javascript:alert(1)">Bad</A></DL>', encoding="utf-8")
        response = self.request("import", path=str(self.source))
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.assertEqual(len(response["report"]["skipped"]), 1)
        self.assertTrue(response["can_redo"])
        self.request("redo")
        self.assertEqual(self.record(page)["title"], "Changed")

    def test_export_protects_existing_files_live_storage_and_active_attachment_edits(self):
        page = self.request("create", title="Keep", link="https://example.org")["focus"]
        destination = self.base / "existing.html"
        destination.write_bytes(b"original export")
        with self.assertRaises(backend.BookmarkError):
            self.request("export", path=str(destination))
        self.assertEqual(destination.read_bytes(), b"original export")
        before = (self.data / "library.json").read_bytes()
        for path in (self.data / "library.json", self.data / "inside.zip", self.data.with_name("library-view") / "inside.html"):
            with self.subTest(path=path), self.assertRaises(backend.BookmarkError):
                self.request("export", path=str(path), overwrite=True)
        self.assertEqual((self.data / "library.json").read_bytes(), before)
        self.request("export", path=str(destination), overwrite=True)
        imported = self.request("import", data=self.base / "html-restored", path=str(destination))
        self.assertEqual(imported["report"]["bookmarks"], 1)
        self.request("attachments-begin", id=page, session="transfer-test")
        blocked = self.base / "blocked.zip"
        for action, path in (("import", self.source), ("export", blocked)):
            with self.subTest(action=action), self.assertRaises(backend.BookmarkError):
                self.request(action, path=str(path), format="archive")
        self.assertFalse(blocked.exists())
        self.request("attachments-end", id=page, session="transfer-test")

    def test_export_refuses_destination_symlink(self):
        self.request("create", title="Keep", link="https://example.org")
        destination = self.base / "existing.html"
        destination.write_bytes(b"original export")
        symlink = self.base / "link.html"
        try:
            symlink.symlink_to(destination)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314 or exc.errno in (errno.ENOSYS, errno.ENOTSUP):
                self.skipTest(f"Symlink creation is unavailable: {exc}")
            raise
        with self.assertRaises(backend.BookmarkError):
            self.request("export", path=str(symlink), overwrite=True)
        self.assertEqual(destination.read_bytes(), b"original export")

    def test_relative_paths_and_launcher_cli_transfers_do_not_depend_on_yazi(self):
        with mock.patch.dict(os.environ, {"BOOKMARKS_CWD": str(self.base)}):
            self.request("import", path=self.source.name)
            self.request("export", path="relative.html")
        self.assertTrue((self.base / "relative.html").is_file())
        launcher = [sys.executable, "-m", "byazi"]
        target = self.base / "cli library"
        result = subprocess.run([*launcher, "--data-dir", str(target), "--import", str(self.source)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        imported = next(record for record in self.canonical(target)["bookmarks"] if record["kind"] == "bookmark")
        self.assertEqual(imported["link"], "https://example.org/?a=1&b=2")
        output = self.base / "cli archive.zip"
        result = subprocess.run([*launcher, "--data-dir", str(target), "--export", str(output), "--with-attachments"],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(zipfile.is_zipfile(output))
        before = output.read_bytes()
        result = subprocess.run([*launcher, "--data-dir", str(target), "--export", str(output), "--with-attachments"],
                                capture_output=True, text=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output.read_bytes(), before)
        result = subprocess.run([*launcher, "--data-dir", str(target), "--export", str(output),
                                 "--with-attachments", "--force"],
                                capture_output=True, text=True, timeout=20, cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(zipfile.is_zipfile(output))

    def test_tag_only_archive_preserves_definitions_without_empty_folder(self):
        original = self.request("tag-add", name="Reading", key="r", color="#AABBCC")["tags"][0]
        archive = self.base / "tag definitions.zip"
        self.request("export", path=str(archive), format="archive")
        destination = self.base / "tag-only"
        self.request("state", data=destination)
        before = (destination / "library.json").read_bytes()
        response = self.request("import", data=destination, path=str(archive))
        restored = self.canonical(destination)
        self.assertEqual(restored["bookmarks"], [])
        self.assertEqual([{key: tag[key] for key in ("name", "key", "color")} for tag in restored["tags"]],
                         [{key: original[key] for key in ("name", "key", "color")}])
        self.assertIsNone(response["focus"])
        after = (destination / "library.json").read_bytes()
        self.request("undo", data=destination)
        self.assertEqual((destination / "library.json").read_bytes(), before)
        self.request("redo", data=destination)
        self.assertEqual((destination / "library.json").read_bytes(), after)
        history = (destination / ".history/state.json").read_bytes()
        self.request("import", data=destination, path=str(archive))
        self.assertEqual((destination / "library.json").read_bytes(), after)
        self.assertEqual((destination / ".history/state.json").read_bytes(), history)


if __name__ == "__main__":
    unittest.main()
