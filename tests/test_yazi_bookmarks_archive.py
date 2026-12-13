"""Behavior and hostile-input coverage for lossless bookmark archives."""
from __future__ import annotations

from contextlib import nullcontext

import copy
import errno
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from byazi import archive, backend


def record(identifier, *, parent=None, kind="bookmark", title="A bookmark", attachments=None):
    value = {"id": identifier, "kind": kind, "parent": parent, "title": title,
             "link": "" if kind == "folder" else "https://example.org/?x=1&y=2",
             "description": "Description < & >\nSecond line 日本語", "tags": ["tag-one"],
             "attachments": attachments or [], "next_attachment": 41,
             "created": 1234.125, "modified": 9876.875}
    if kind == "folder":
        value["inherit_tags"] = "off"
    return value


class ArchiveTransferTests(unittest.TestCase):
    def symlink(self, path, target, *, target_is_directory=False):
        try:
            path.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314 or exc.errno in (errno.ENOSYS, errno.ENOTSUP):
                self.skipTest(f"Symlink creation is unavailable: {exc}")
            raise

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.attachments = self.base / "source-attachments"
        self.attachments.mkdir()
        self.staging = self.base / "staging"
        self.staging.mkdir()
        self.destination = self.base / "bookmarks.zip"
        self.html = b'<!DOCTYPE NETSCAPE-Bookmark-file-1>\n<title>Bookmarks</title>\n'
        self.library = {"version": 1,
                        "tags": [{"id": "tag-one", "key": "a", "name": "Work, notes", "color": "#Ab12Ef"}],
                        "bookmarks": [record("folder", kind="folder", title="研究"),
                                      record("one", parent="folder", attachments=[
                                          {"number": 7, "name": "same.bin", "kind": "file"},
                                          {"number": 19, "name": "tree", "kind": "directory"},
                                          {"number": 22, "name": "empty", "kind": "directory"},
                                          {"number": 29, "name": "photo.png", "kind": "image"}]),
                                      record("two", attachments=[
                                          {"number": 4, "name": "same.bin", "kind": "file"}]),
                                      record("empty-link")]}
        self.library["bookmarks"][2]["link"] = "file:///not-a-browser-link"
        self.library["bookmarks"][3]["link"] = ""
        self.library["bookmarks"][3]["title"] = ""
        (self.attachments / "one/tree/nested/empty").mkdir(parents=True)
        (self.attachments / "one/empty").mkdir()
        (self.attachments / "two").mkdir()
        self.payload = bytes(range(256)) * 1025 + b"\x00\xff\r\n"
        (self.attachments / "one/same.bin").write_bytes(self.payload)
        (self.attachments / "one/photo.png").write_bytes(b"\x89PNG\r\n\x1a\nraw image bytes")
        (self.attachments / "one/tree/nested/日本語.txt").write_bytes("λ & notes\n".encode())
        (self.attachments / "two/same.bin").write_bytes(b"other record contents")

    def write(self, **kwargs):
        return archive.write_archive(self.destination, self.library, self.attachments, self.html, **kwargs)

    def read(self, **kwargs):
        return archive.read_archive(self.destination, self.staging,
                                    kwargs.get("validator", backend._validate_library))

    def entries(self):
        self.write()
        with zipfile.ZipFile(self.destination) as bundle:
            return [(info, bundle.read(info)) for info in bundle.infolist()]

    def replace_entries(self, entries):
        with zipfile.ZipFile(self.destination, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, data in entries:
                bundle.writestr(name, data)

    def reject(self):
        sentinel = self.staging / "sentinel"
        sentinel.write_bytes(b"keep")
        with self.assertRaises(archive.ArchiveError):
            self.read()
        self.assertEqual(sentinel.read_bytes(), b"keep")
        self.assertFalse((self.staging / "attachments").exists())

    def replace_manifest(self, entries, manifest):
        return [(name, json.dumps(manifest).encode() if name.filename == "manifest.json" else data)
                for name, data in entries]

    def manifest(self):
        return {"format": "yazi-bookmarks", "version": 1, "library": copy.deepcopy(self.library)}

    def test_complete_metadata_bytes_and_empty_directories_round_trip(self):
        original = copy.deepcopy(self.library)
        with mock.patch.object(archive, "CHUNK_SIZE", 73):
            report = self.write()
            result = self.read()
        self.assertEqual(result["library"], original)
        self.assertEqual(self.library, original)
        self.assertEqual(report["path"], str(self.destination))
        self.assertEqual(result["report"], {key: value for key, value in report.items() if key != "path"})
        self.assertEqual(report["bookmarks"], 3)
        self.assertEqual(report["folders"], 1)
        self.assertEqual(report["attachments"], 5)
        self.assertEqual(report["skipped"], [])
        self.assertEqual(report["warnings"], [])
        root = result["attachments"]
        self.assertIsInstance(root, Path)
        self.assertEqual(root, self.staging / "attachments")
        for source in self.attachments.rglob("*"):
            target = root / source.relative_to(self.attachments)
            self.assertEqual(source.is_dir(), target.is_dir())
            if source.is_file():
                self.assertEqual(source.read_bytes(), target.read_bytes())
        self.assertEqual((root / "one/same.bin").read_bytes(), self.payload)
        with zipfile.ZipFile(self.destination) as bundle:
            self.assertEqual(bundle.read("bookmarks.html"), self.html)
            self.assertTrue(all(info.compress_type == zipfile.ZIP_DEFLATED for info in bundle.infolist()))
            self.assertTrue(all(not info.filename.startswith("/") for info in bundle.infolist()))
        json.dumps(report)
        json.dumps(result["report"])

    def test_multiletter_and_prefix_shortcuts_round_trip_without_a_length_cap(self):
        for index, key in enumerate(("ai", "ai2", "1", "12", "z" * 256), 1):
            self.library["tags"].append({"id": f"tag-{index}", "key": key,
                                         "name": f"Tag {index}", "color": f"#{index:06X}"})
        self.library["bookmarks"][1]["tags"] = [tag["id"] for tag in self.library["tags"]]
        self.write()
        self.assertEqual(self.read()["library"], self.library)

    def test_invalid_or_duplicate_shortcuts_fail_standalone_import_and_export(self):
        entries = self.entries()
        for key in ("", "Ai", "a i", "a-i", "a_i", "a\n", "a\x00", "é", "１２", None, 12, [], {}, "a"):
            with self.subTest(key=key):
                manifest = self.manifest()
                manifest["library"]["tags"].append(
                    {"id": "tag-other", "name": "Other", "key": key, "color": "#123456"})
                self.replace_entries(self.replace_manifest(entries, manifest))
                with self.assertRaises(archive.ArchiveError):
                    self.read(validator=lambda library: library)
                self.assertFalse((self.staging / "attachments").exists())
                with self.assertRaises(backend.BookmarkError):
                    backend._validate_library(manifest["library"])
                self.destination.unlink()
                with self.assertRaises(archive.ArchiveError):
                    archive.write_archive(self.destination, manifest["library"], self.attachments, self.html)
                self.assertFalse(self.destination.exists())

    def test_empty_library_and_missing_unused_attachment_root(self):
        self.library = {"version": 1, "tags": [], "bookmarks": []}
        self.attachments = self.base / "not-created"
        self.write()
        result = self.read()
        self.assertEqual(result["library"], self.library)
        self.assertEqual(list(result["attachments"].iterdir()), [])
        self.assertEqual(result["report"]["attachments"], 0)

    def test_existing_empty_record_directory_is_preserved(self):
        (self.attachments / "empty-link").mkdir()
        self.write()
        result = self.read()
        self.assertTrue((result["attachments"] / "empty-link").is_dir())

    def test_export_requires_explicit_overwrite(self):
        self.destination.write_bytes(b"existing destination")
        with self.assertRaisesRegex(archive.ArchiveError, "already exists"):
            self.write()
        self.assertEqual(self.destination.read_bytes(), b"existing destination")
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])
        self.write(overwrite=True)
        self.assertEqual(self.read()["library"], self.library)

    def test_no_clobber_is_atomic_against_destination_race(self):
        publish = archive.publish_export

        def race(source, destination, *, overwrite=False):
            Path(destination).write_bytes(b"race winner")
            return publish(source, destination, overwrite=overwrite)

        with mock.patch.object(archive, "publish_export", side_effect=race):
            with self.assertRaises(archive.ArchiveError):
                self.write()
        self.assertEqual(self.destination.read_bytes(), b"race winner")
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_failed_export_never_publishes_or_overwrites(self):
        (self.attachments / "one/same.bin").unlink()
        for exists in (False, True):
            with self.subTest(existing=exists):
                if exists:
                    self.destination.write_bytes(b"original archive")
                with self.assertRaisesRegex(archive.ArchiveError, "names"):
                    self.write(overwrite=exists)
                if exists:
                    self.assertEqual(self.destination.read_bytes(), b"original archive")
                else:
                    self.assertFalse(self.destination.exists())
                self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_failed_stream_removes_temporary_archive(self):
        with mock.patch.object(archive, "_stream", side_effect=OSError("read failed")):
            with self.assertRaisesRegex(archive.ArchiveError, "read failed"):
                self.write()
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_failed_publication_keeps_existing_destination(self):
        self.destination.write_bytes(b"old archive")
        with mock.patch.object(archive.os, "replace", side_effect=OSError("rename failed")):
            with self.assertRaises(archive.ArchiveError):
                self.write(overwrite=True)
        self.assertEqual(self.destination.read_bytes(), b"old archive")
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_destination_symlink_never_overwrites_link_target(self):
        target = self.base / "untouched"
        target.write_bytes(b"private data")
        self.symlink(self.destination, target)
        with self.assertRaises(archive.ArchiveError):
            self.write()
        self.write(overwrite=True)
        self.assertFalse(self.destination.is_symlink())
        self.assertEqual(target.read_bytes(), b"private data")

    def test_existing_staging_payload_is_never_overwritten(self):
        self.write()
        root = self.staging / "attachments"
        root.mkdir()
        (root / "keep").write_bytes(b"existing")
        with self.assertRaises(archive.ArchiveError):
            self.read()
        self.assertEqual((root / "keep").read_bytes(), b"existing")
        self.assertEqual(list(root.iterdir()), [root / "keep"])

    def test_existing_staging_attachment_symlink_is_refused(self):
        self.write()
        outside = self.base / "outside"
        outside.mkdir()
        self.symlink(self.staging / "attachments", outside, target_is_directory=True)
        with self.assertRaises(archive.ArchiveError):
            self.read()
        self.assertTrue((self.staging / "attachments").is_symlink())
        self.assertEqual(list(outside.iterdir()), [])

    def test_staging_itself_must_not_be_a_symlink(self):
        self.write()
        linked = self.base / "linked-staging"
        self.symlink(linked, self.staging, target_is_directory=True)
        with self.assertRaises(archive.ArchiveError):
            archive.read_archive(self.destination, linked, backend._validate_library)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_validator_rejects_before_any_extraction(self):
        self.write()

        def reject(library):
            self.assertEqual(library, self.library)
            self.assertFalse((self.staging / "attachments").exists())
            raise ValueError("caller rejects metadata")

        with self.assertRaisesRegex(archive.ArchiveError, "caller rejects metadata"):
            self.read(validator=reject)
        self.assertFalse((self.staging / "attachments").exists())

    def test_validator_is_required_and_called_once(self):
        self.write()
        with self.assertRaisesRegex(archive.ArchiveError, "validator"):
            self.read(validator=None)
        validator = mock.Mock(wraps=backend._validate_library)
        self.read(validator=validator)
        validator.assert_called_once_with(self.library)

    def test_malformed_and_enriched_metadata_is_rejected(self):
        entries = self.entries()
        mutations = [
            lambda library: library.update(path="/private/library"),
            lambda library: library["bookmarks"][1].update(attachment_dir="/private/one"),
            lambda library: library["bookmarks"][1]["attachments"][0].update(path="/private/file"),
            lambda library: library["bookmarks"][1].update(id="../escape"),
            lambda library: library["bookmarks"][1].update(parent="missing"),
            lambda library: library["bookmarks"][0].update(parent="folder"),
            lambda library: library["bookmarks"][0].update(title="../folder"),
            lambda library: library["bookmarks"][1].update(created=float("nan")),
            lambda library: library["bookmarks"][1].update(next_attachment=7),
            lambda library: library["bookmarks"][1]["attachments"][0].update(number=True),
            lambda library: library["bookmarks"][1]["attachments"][0].update(name="/absolute"),
            lambda library: library["bookmarks"][1]["attachments"][0].update(name="a\\b"),
            lambda library: library["bookmarks"][1]["attachments"][0].update(kind="symlink"),
            lambda library: library["tags"][0].update(color="red"),
            lambda library: library["tags"].append(copy.deepcopy(library["tags"][0])),
            lambda library: library["bookmarks"][1].update(tags=["unknown"]),
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutations.index(mutation)):
                manifest = self.manifest()
                mutation(manifest["library"])
                self.replace_entries(self.replace_manifest(entries, manifest))
                self.reject()
                self.destination.unlink()
                with self.assertRaises(archive.ArchiveError):
                    archive.write_archive(self.destination, manifest["library"], self.attachments, self.html)
                self.assertFalse(self.destination.exists())

    def test_missing_unknown_and_duplicate_manifest_data(self):
        entries = self.entries()
        malformed = [b"not JSON", b"[]", b"{}", b"\xff", b'{"format":"yazi-bookmarks","format":"x"}',
                     json.dumps({**self.manifest(), "version": 2}).encode(),
                     json.dumps({**self.manifest(), "format": "other"}).encode()]
        for data in malformed:
            with self.subTest(data=data[:30]):
                self.replace_entries([(info, data if info.filename == "manifest.json" else payload)
                                      for info, payload in entries])
                self.reject()
        for missing in ("manifest.json", "bookmarks.html", "attachments/one/same.bin", "attachments/one/empty/"):
            with self.subTest(missing=missing):
                self.replace_entries([(info, data) for info, data in entries if info.filename != missing])
                self.reject()

    def test_traversal_absolute_backslash_and_undeclared_members(self):
        entries = self.entries()
        bad_names = ["../escaped", "/absolute", "C:/absolute", "attachments\\one\\evil",
                     "attachments/one/../escaped", "attachments//one/file", "attachments/./one/file",
                     "attachments/one/tree/../../escaped", "unrecognized", "manifest.json/extra",
                     "attachments/unknown/file", "attachments/one/unindexed",
                     "attachments/one/same.bin/child", "attachments/one/tree//child"]
        for name in bad_names:
            with self.subTest(name=name):
                self.replace_entries(entries + [(name, b"malicious")])
                self.reject()
        self.assertFalse((self.base / "escaped").exists())

    def test_duplicate_member_and_file_directory_alias_are_rejected(self):
        entries = self.entries()
        for extra in ("attachments/one/same.bin", "attachments/one/tree", "manifest.json"):
            with self.subTest(extra=extra):
                with self.assertWarns(UserWarning) if extra != "attachments/one/tree" else nullcontext():
                    self.replace_entries(entries + [(extra, b"duplicate")])
                self.reject()

    def test_symlinks_special_files_and_type_mismatch_members(self):
        entries = self.entries()
        for kind in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFBLK, stat.S_IFCHR, stat.S_IFDIR):
            with self.subTest(kind=kind):
                info = zipfile.ZipInfo("attachments/one/tree/unsafe")
                info.create_system = 3
                info.external_attr = (kind | 0o600) << 16
                self.replace_entries(entries + [(info, b"target")])
                self.reject()
        info = zipfile.ZipInfo("attachments/one/tree/fake-dir/")
        info.external_attr = (stat.S_IFREG | 0o600) << 16
        self.replace_entries(entries + [(info, b"")])
        self.reject()

    def test_archive_directory_with_payload_is_rejected(self):
        entries = self.entries()
        self.replace_entries(entries + [("attachments/one/tree/not-empty/", b"hidden payload")])
        self.reject()

    def test_declared_attachment_kind_mismatch(self):
        entries = self.entries()
        for name, replacement in (("attachments/one/same.bin", "attachments/one/same.bin/"),
                                  ("attachments/one/empty/", "attachments/one/empty")):
            with self.subTest(name=name):
                self.replace_entries([(replacement if info.filename == name else info,
                                       b"" if info.filename == name else data) for info, data in entries])
                self.reject()

    def test_encrypted_or_unsupported_compression_is_rejected(self):
        entries = self.entries()
        self.replace_entries(entries)
        original = self.destination.read_bytes()
        for flag in (1, 32, 64):
            with self.subTest(flag=flag):
                altered = bytearray(original)
                offset = altered.index(b"PK\x01\x02")
                previous = struct.unpack_from("<H", altered, offset + 8)[0]
                struct.pack_into("<H", altered, offset + 8, previous | flag)
                self.destination.write_bytes(altered)
                self.reject()
        altered = bytearray(original)
        offset = altered.index(b"PK\x01\x02")
        struct.pack_into("<H", altered, offset + 10, 99)
        self.destination.write_bytes(altered)
        self.reject()

    def test_crc_corruption_and_truncation_clean_extraction(self):
        entries = self.entries()
        self.replace_entries([(info.filename, data) for info, data in entries])
        with zipfile.ZipFile(self.destination) as bundle:
            target = bundle.getinfo("attachments/one/same.bin")
        original = self.destination.read_bytes()
        altered = bytearray(original)
        start = target.header_offset
        name_length, extra_length = struct.unpack_from("<HH", altered, start + 26)
        payload_start = start + 30 + name_length + extra_length
        altered[payload_start + target.compress_size // 2] ^= 0xFF
        self.destination.write_bytes(altered)
        self.reject()
        for removed in (1, 22, len(original) // 2):
            with self.subTest(truncated=removed):
                self.destination.write_bytes(original[:-removed])
                self.reject()

    def test_html_crc_is_verified_even_though_not_extracted(self):
        entries = self.entries()
        with zipfile.ZipFile(self.destination, "w", compression=zipfile.ZIP_STORED) as bundle:
            for info, data in entries:
                bundle.writestr(info.filename, data)
        with zipfile.ZipFile(self.destination) as bundle:
            info = bundle.getinfo("bookmarks.html")
        altered = bytearray(self.destination.read_bytes())
        name_length, extra_length = struct.unpack_from("<HH", altered, info.header_offset + 26)
        altered[info.header_offset + 30 + name_length + extra_length] ^= 1
        self.destination.write_bytes(altered)
        self.reject()

    def test_manifest_member_expanded_and_depth_limits(self):
        entries = self.entries()
        for constant, limit in (("MAX_MANIFEST_BYTES", 32), ("MAX_MEMBERS", 2),
                                ("MAX_UNCOMPRESSED_BYTES", 100), ("MAX_PATH_DEPTH", 3)):
            with self.subTest(limit=constant):
                self.replace_entries(entries)
                with mock.patch.object(archive, constant, limit):
                    self.reject()
                self.destination.unlink()
                with mock.patch.object(archive, constant, limit):
                    with self.assertRaises(archive.ArchiveError):
                        self.write()
                self.assertFalse(self.destination.exists())
                self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_actual_bytes_are_checked_independently(self):
        import io
        budget = archive._Budget()
        with mock.patch.object(archive, "MAX_UNCOMPRESSED_BYTES", 3):
            with self.assertRaisesRegex(archive.ArchiveError, "actual expanded"):
                archive._stream(io.BytesIO(b"1234"), io.BytesIO(), 4, budget)
        for expected in (2, 5):
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(archive.ArchiveError, "declared size|declaration"):
                    archive._stream(io.BytesIO(b"1234"), io.BytesIO(), expected, archive._Budget())

    def test_source_symlinks_are_refused(self):
        path = self.attachments / "one/tree/unsafe"
        self.symlink(path, self.base / "outside")
        with self.assertRaisesRegex(archive.ArchiveError, "symlink"):
            self.write()
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires POSIX FIFO creation")
    def test_source_special_files_are_refused(self):
        os.mkfifo(self.attachments / "one/tree/unsafe")
        with self.assertRaisesRegex(archive.ArchiveError, "special"):
            self.write()
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_attachment_root_and_record_symlinks_are_refused(self):
        linked = self.base / "root-link"
        self.symlink(linked, self.attachments, target_is_directory=True)
        with self.assertRaises(archive.ArchiveError):
            archive.write_archive(self.destination, self.library, linked, self.html)
        self.symlink(self.attachments / "empty-link", self.staging, target_is_directory=True)
        with self.assertRaises(archive.ArchiveError):
            self.write()

    def test_unindexed_missing_and_wrong_kind_live_payload_is_refused(self):
        path = self.attachments / "one/unindexed"
        path.write_bytes(b"not in metadata")
        with self.assertRaisesRegex(archive.ArchiveError, "names"):
            self.write()
        path.unlink()
        (self.attachments / "unknown").mkdir()
        with self.assertRaisesRegex(archive.ArchiveError, "unindexed record"):
            self.write()
        (self.attachments / "unknown").rmdir()
        self.library["bookmarks"][1]["attachments"][0]["kind"] = "directory"
        with self.assertRaisesRegex(archive.ArchiveError, "type"):
            self.write()
        self.assertFalse(self.destination.exists())

    def test_read_io_errors_are_public_archive_errors(self):
        with self.assertRaises(archive.ArchiveError):
            self.read()
        self.destination.write_bytes(b"not an archive")
        self.reject()

    def test_windows_reserved_aliases_are_rejected_on_every_platform(self):
        entries = self.entries()
        for name in ("CON", "con.txt", "NUL.log", "COM1", "LPT9.txt", "COM¹.txt",
                     "CONIN$", "CONOUT$", "AUX .txt", "file.", "file ", "a:b",
                     "bad?name", "bad*name", 'bad"name', "bad|name", "bad<name",
                     "bad>name", "bad\x01name"):
            with self.subTest(name=name):
                self.replace_entries(entries + [("attachments/one/tree/" + name, b"unsafe")])
                self.reject()
                library = copy.deepcopy(self.library)
                library["bookmarks"][1]["attachments"][0]["name"] = name
                with self.assertRaises(archive.ArchiveError):
                    archive.write_archive(self.base / "invalid.zip", library, self.attachments, self.html)
                self.assertFalse((self.base / "invalid.zip").exists())

    def test_case_and_unicode_aliases_include_implicit_parent_directories(self):
        entries = self.entries()
        pairs = [("First/a", "first/b"), ("café/a", "cafe\u0301/b"),
                 ("same", "SAME/child"), ("file", "FILE")]
        for first, second in pairs:
            with self.subTest(paths=(first, second)):
                self.replace_entries(entries + [("attachments/one/tree/" + first, b"a"),
                                                 ("attachments/one/tree/" + second, b"b")])
                self.reject()

    def test_export_rejects_metadata_path_aliases_before_publication(self):
        self.library["bookmarks"][1]["attachments"][1]["name"] = "SAME.BIN"
        with self.assertRaisesRegex(archive.ArchiveError, "collision"):
            self.write()
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.base.glob(".bookmark-export-*")), [])

    def test_windows_reparse_archive_attribute_is_rejected(self):
        entries = self.entries()
        info = zipfile.ZipInfo("attachments/one/tree/reparse")
        info.create_system = 0
        info.external_attr = 0x400
        self.replace_entries(entries + [(info, b"outside")])
        self.reject()

    @unittest.skipUnless(os.name == "nt", "Requires native Windows junctions")
    def test_windows_junctions_cannot_escape_export_or_staging(self):
        junction = self.attachments / "one/tree/junction"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(self.staging)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.addCleanup(lambda: junction.rmdir() if junction.exists() else None)
        with self.assertRaisesRegex(archive.ArchiveError, "reparse"):
            self.write()
        junction.rmdir()
        self.write()
        linked = self.base / "junction-staging"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(self.staging)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.addCleanup(linked.rmdir)
        with self.assertRaisesRegex(archive.ArchiveError, "reparse"):
            archive.read_archive(self.destination, linked, backend._validate_library)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_existing_symlink_in_new_staging_tree_is_not_followed(self):
        self.write()
        outside = self.base / "outside"
        outside.mkdir()
        probe = self.base / "symlink-probe"
        self.symlink(probe, outside, target_is_directory=True)
        probe.unlink()
        mkdir = archive.Entry.mkdir

        def injected(entry, name):
            mkdir(entry, name)
            if entry.path == self.staging and name == "attachments":
                (entry.path / name / "one").symlink_to(outside, target_is_directory=True)

        with mock.patch.object(archive.Entry, "mkdir", injected):
            with self.assertRaises(archive.ArchiveError):
                self.read()
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.staging / "attachments").exists())

    @unittest.skipUnless(os.name == "posix", "Requires POSIX descriptor-relative opens")
    def test_source_swap_to_symlink_between_stat_and_open_is_rejected(self):
        victim = self.attachments / "one/same.bin"
        outside = self.base / "outside.bin"
        outside.write_bytes(b"private data")
        probe = self.base / "probe"
        self.symlink(probe, outside)
        probe.unlink()
        original_open = os.open
        swapped = False

        def raced_open(path, flags, *args, **kwargs):
            nonlocal swapped
            if path == "same.bin" and not swapped:
                swapped = True
                victim.unlink()
                victim.symlink_to(outside)
            return original_open(path, flags, *args, **kwargs)

        with mock.patch.object(os, "open", side_effect=raced_open):
            with self.assertRaises(archive.ArchiveError):
                self.write()
        self.assertTrue(swapped)
        self.assertEqual(outside.read_bytes(), b"private data")
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(os.name == "nt", "Requires Windows handle sharing semantics")
    def test_windows_open_directory_cannot_be_replaced_under_child(self):
        root = self.attachments / "one"
        with archive.Entry(root, directory=True) as entry:
            with self.assertRaises(PermissionError):
                root.rename(self.attachments / "moved")
            with archive.Entry("same.bin", parent=entry, directory=False) as child:
                with os.fdopen(os.dup(child.fd), "rb") as stream:
                    self.assertEqual(stream.read(), self.payload)

    @unittest.skipUnless(os.name == "posix", "Requires POSIX hard-link fallback")
    def test_missing_exclusive_rename_uses_atomic_no_clobber_fallback(self):
        with mock.patch.object(archive.ctypes, "CDLL", return_value=object()):
            self.write()
            original = self.destination.read_bytes()
            temporary = self.base / "another-export"
            temporary.write_bytes(b"must not replace")
            with self.assertRaises(FileExistsError):
                archive.publish_export(temporary, self.destination)
        self.assertEqual(self.destination.read_bytes(), original)
        self.assertEqual(temporary.read_bytes(), b"must not replace")

    @unittest.skipUnless(os.name == "posix", "Requires POSIX directory fsync")
    def test_unsupported_directory_sync_does_not_report_failed_publication(self):
        original_fsync = os.fsync

        def fsync(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError(errno.EINVAL, "Directory fsync unsupported")
            return original_fsync(descriptor)

        with mock.patch.object(os, "fsync", side_effect=fsync):
            self.write()
        self.assertEqual(self.read()["library"], self.library)


if __name__ == "__main__":
    unittest.main()
