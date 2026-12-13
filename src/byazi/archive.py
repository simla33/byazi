"""Lossless, bounded bookmark ZIP interchange using only the Python stdlib.

The browser companion follows https://github.com/bopeng95/bm; this module
preserves canonical metadata and attachments independently of browser HTML.
Limits apply to the complete expanded bundle, including manifest and HTML:
100,000 members, 20 GiB expanded, 32 MiB manifest, and 256 path components.
The caller supplies a private staging directory and owns its lifetime.
"""
from __future__ import annotations

from contextlib import ExitStack
import ctypes
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import sys
import unicodedata
import zipfile
import zlib

from ._transfer_fs import Entry

MAX_MEMBERS = 100_000
MAX_UNCOMPRESSED_BYTES = 20 * 1024**3
MAX_MANIFEST_BYTES = 32 * 1024**2
MAX_PATH_DEPTH = 256
CHUNK_SIZE = 1024**2
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_SHORTCUT = re.compile(r"[a-z0-9]+\Z")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")
_LIBRARY_FIELDS = {"version", "tags", "bookmarks"}
_TAG_FIELDS = {"id", "key", "name", "color"}
_RECORD_FIELDS = {"id", "kind", "parent", "title", "link", "description", "tags",
                  "attachments", "next_attachment", "created", "modified"}
_ATTACHMENT_FIELDS = {"number", "name", "kind"}


class ArchiveError(ValueError):
    """Invalid, unsafe, incomplete, or unreadable bookmark bundle."""


def _fail(message):
    raise ArchiveError(message)


def _fields(value, expected, label):
    if not isinstance(value, dict) or set(value) != expected:
        _fail(f"Invalid {label} fields; only canonical metadata is allowed")


def _text(value):
    return isinstance(value, str) and "\x00" not in value


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _name(value):
    return (_text(value) and bool(value) and value not in {".", ".."}
            and "/" not in value and "\\" not in value)


def _portable_name(value):
    """One losslessly portable filesystem component, not a Win32 alias."""
    if (not _name(value) or value.endswith((" ", "."))
            or any(ord(char) < 32 or char in '<>:"|?*' or 0xD800 <= ord(char) <= 0xDFFF
                   for char in value)):
        return False
    stem = value.split(".", 1)[0].rstrip(" ").upper()
    return not (stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", stem))


def _path_key(value):
    return unicodedata.normalize("NFD", value).casefold()


def _portable_names(names):
    seen = set()
    for name in names:
        if not _portable_name(name):
            _fail("Unsafe or nonportable attachment path")
        key = _path_key(name)
        if key in seen:
            _fail("Case or Unicode collision in attachment paths")
        seen.add(key)


def _positive(value):
    return type(value) is int and value > 0


def _metadata(library):
    """Reject enriched projection objects and unsafe references even on export."""
    _fields(library, _LIBRARY_FIELDS, "library")
    if type(library["version"]) is not int or library["version"] != 1:
        _fail("Unsupported library version")
    if not isinstance(library["tags"], list) or not isinstance(library["bookmarks"], list):
        _fail("Invalid library collections")
    tag_ids, keys, colors = set(), set(), set()
    for tag in library["tags"]:
        _fields(tag, _TAG_FIELDS, "tag")
        identifier, key, color = tag["id"], tag["key"], tag["color"]
        if (not _identifier(identifier) or identifier in tag_ids
                or not _text(tag["name"]) or not tag["name"].strip()
                or not isinstance(key, str) or not _SHORTCUT.fullmatch(key) or key in keys
                or not isinstance(color, str) or not _COLOR.fullmatch(color)
                or color.lower() in colors):
            _fail("Invalid or duplicate tag metadata")
        tag_ids.add(identifier)
        keys.add(key)
        colors.add(color.lower())
    records, declared, siblings = {}, {}, set()
    for record in library["bookmarks"]:
        fields = _RECORD_FIELDS
        if isinstance(record, dict) and record.get("kind") == "folder" and "inherit_tags" in record:
            fields = fields | {"inherit_tags"}
        _fields(record, fields, "bookmark")
        identifier = record["id"]
        if not _identifier(identifier) or identifier in records:
            _fail("Invalid or duplicate bookmark id")
        if record["kind"] not in ("folder", "bookmark"):
            _fail("Invalid bookmark kind")
        if record["parent"] is not None and not _identifier(record["parent"]):
            _fail("Invalid bookmark parent")
        if any(not _text(record[field]) for field in ("title", "link", "description")):
            _fail("Invalid bookmark text")
        if record["kind"] == "folder":
            mode = record.get("inherit_tags", "off")
            # Legacy bundles used booleans; the caller normalizes before strict validation.
            if type(mode) is not bool and not (isinstance(mode, str)
                                               and mode in ("off", "direct", "nested")):
                _fail("Invalid folder tag inheritance mode")
            identity = (record["parent"], record["title"])
            if not _name(record["title"]) or identity in siblings or record["link"]:
                _fail("Invalid or duplicate folder")
            siblings.add(identity)
        tags = record["tags"]
        if (not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in tag_ids for tag in tags)
                or len(tags) != len(set(tags))):
            _fail("Invalid bookmark tags")
        for field in ("created", "modified"):
            value = record[field]
            if type(value) not in (int, float) or not math.isfinite(value):
                _fail("Invalid bookmark timestamp")
        if not isinstance(record["attachments"], list) or not _positive(record["next_attachment"]):
            _fail("Invalid attachment metadata")
        attachments, numbers = {}, set()
        for attachment in record["attachments"]:
            _fields(attachment, _ATTACHMENT_FIELDS, "attachment")
            name, number, kind = attachment["name"], attachment["number"], attachment["kind"]
            if (not _name(name) or name in attachments or not _positive(number)
                    or number in numbers or kind not in ("file", "image", "directory")):
                _fail("Invalid or duplicate attachment metadata")
            attachments[name] = kind
            numbers.add(number)
        _portable_names(attachments)
        if numbers and record["next_attachment"] <= max(numbers):
            _fail("Attachment counter would reuse a number")
        if record["kind"] == "folder" and attachments:
            _fail("Folders cannot contain attachments")
        records[identifier], declared[identifier] = record, attachments
    _portable_names(declared)
    visited = set()
    for identifier in records:
        trail = set()
        cursor = identifier
        while cursor is not None and cursor not in visited:
            if cursor in trail:
                _fail("Bookmark parent cycle")
            trail.add(cursor)
            parent = records[cursor]["parent"]
            if parent is not None and (parent not in records or records[parent]["kind"] != "folder"):
                _fail("Bookmark parent is not an existing folder")
            cursor = parent
        visited.update(trail)
    return declared


def _report(library):
    return {"bookmarks": sum(record["kind"] == "bookmark" for record in library["bookmarks"]),
            "folders": sum(record["kind"] == "folder" for record in library["bookmarks"]),
            "attachments": sum(len(record["attachments"]) for record in library["bookmarks"]),
            "skipped": [], "renamed": 0, "merged": 0, "warnings": []}


class _Budget:
    def __init__(self):
        self.members = 0
        self.declared = 0
        self.actual = 0

    def member(self, size):
        self.members += 1
        self.declared += size
        if self.members > MAX_MEMBERS:
            _fail("Archive member limit exceeded")
        if size < 0 or self.declared > MAX_UNCOMPRESSED_BYTES:
            _fail("Archive expanded byte limit exceeded")

    def consume(self, size):
        self.actual += size
        if self.actual > MAX_UNCOMPRESSED_BYTES:
            _fail("Archive actual expanded byte limit exceeded")


def _parts(name):
    if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
        _fail("Unsafe archive member path")
    parts = name.removesuffix("/").split("/")
    if len(parts) > MAX_PATH_DEPTH or any(not _portable_name(part) for part in parts):
        _fail("Unsafe archive member path or excessive nesting")
    return tuple(parts)


def _inventory(bundle, budget):
    inventory = {}
    aliases = {}
    for info in bundle.infolist():
        parts = _parts(info.orig_filename)
        for length in range(1, len(parts) + 1):
            prefix = parts[:length]
            key = tuple(_path_key(part) for part in prefix)
            if aliases.setdefault(key, prefix) != prefix:
                _fail("Case or Unicode collision in archive member paths")
        if info.filename != info.orig_filename or parts in inventory:
            _fail("Duplicate or ambiguous archive member")
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        directory = info.is_dir()
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            _fail("Archive contains a symlink or special file")
        if (kind == stat.S_IFDIR and not directory) or (kind == stat.S_IFREG and directory):
            _fail("Archive file/directory type mismatch")
        if info.external_attr & 0x10 and not directory:
            _fail("Archive directory attribute mismatch")
        if info.create_system == 0 and info.external_attr & 0x400:
            _fail("Archive contains a Windows reparse point")
        if info.flag_bits & (1 | 32 | 64):
            _fail("Encrypted or patched ZIP members are unsupported")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            _fail("Unsupported ZIP compression")
        if directory and info.file_size:
            _fail("Archive directory contains unexpected bytes")
        budget.member(info.file_size)
        if parts[0] not in ("manifest.json", "bookmarks.html", "attachments"):
            _fail("Unknown archive member namespace")
        inventory[parts] = info
    for parts, info in inventory.items():
        for length in range(1, len(parts)):
            parent = inventory.get(parts[:length])
            if parent is not None and not parent.is_dir():
                _fail("Archive file shadows a directory")
    for name in ("manifest.json", "bookmarks.html"):
        info = inventory.get((name,))
        if info is None or info.is_dir():
            _fail(f"Archive is missing {name}")
    return inventory


def _stream(source, target, expected, budget, *, capture=False):
    size = 0
    collected = bytearray() if capture else None
    while True:
        chunk = source.read(CHUNK_SIZE)
        if not chunk:
            break
        size += len(chunk)
        budget.consume(len(chunk))
        if size > expected:
            _fail("Archive payload exceeds its declared size")
        if target is not None:
            target.write(chunk)
        if capture:
            collected.extend(chunk)
    if size != expected:
        _fail("Archive payload size does not match its declaration")
    return bytes(collected) if capture else None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("Duplicate manifest JSON key")
        result[key] = value
    return result


def _payload_inventory(inventory, declared):
    found = set()
    for parts, info in inventory.items():
        if parts[0] != "attachments":
            if len(parts) != 1:
                _fail("Unexpected member below manifest or HTML")
            continue
        if len(parts) == 1:
            if not info.is_dir():
                _fail("Attachment root must be a directory")
            continue
        if parts[1] not in declared:
            _fail("Undeclared attachment record")
        if len(parts) == 2:
            if not info.is_dir():
                _fail("Attachment record must be a directory")
            continue
        kind = declared[parts[1]].get(parts[2])
        if kind is None:
            _fail("Undeclared attachment payload")
        if len(parts) > 3 and kind != "directory":
            _fail("Unexpected children below file attachment")
        if len(parts) == 3 and (kind == "directory") != info.is_dir():
            _fail("Attachment payload type does not match metadata")
        found.add((parts[1], parts[2]))
    expected = {(identifier, name) for identifier, names in declared.items() for name in names}
    if found != expected:
        _fail("Archive is missing declared attachment payload")


def read_archive(source: str | Path, staging: str | Path, validate_library):
    """Validate the whole inventory and metadata before creating any payload.

    Existing staging/attachments is refused, even when empty. On failure only
    this call's newly created attachment root is removed; caller files survive.
    """
    created = None
    try:
        if not callable(validate_library):
            _fail("A library validator is required")
        staging = Path(staging)
        with Entry(staging, directory=True) as staging_entry, zipfile.ZipFile(source, "r") as bundle:
            budget = _Budget()
            inventory = _inventory(bundle, budget)
            manifest_info = inventory[("manifest.json",)]
            if manifest_info.file_size > MAX_MANIFEST_BYTES:
                _fail("Archive manifest exceeds size limit")
            with bundle.open(manifest_info) as stream:
                data = _stream(stream, None, manifest_info.file_size, budget, capture=True)
            manifest = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                                  parse_constant=lambda value: _fail("Non-finite manifest number"))
            _fields(manifest, {"format", "version", "library"}, "manifest")
            if (manifest["format"] != "yazi-bookmarks" or type(manifest["version"]) is not int
                    or manifest["version"] != 1):
                _fail("Unsupported bookmark archive format/version")
            library = manifest["library"]
            declared = _metadata(library)
            try:
                validate_library(library)
            except Exception as exc:
                raise ArchiveError(f"Archive library validation failed: {exc}") from exc
            # A validator may normalize metadata in place; re-check all references.
            declared = _metadata(library)
            _payload_inventory(inventory, declared)
            root = staging / "attachments"
            staging_entry.mkdir("attachments")
            created = root
            with Entry("attachments", parent=staging_entry, directory=True) as root_entry:
                for parts, info in inventory.items():
                    if parts == ("manifest.json",):
                        continue
                    with ExitStack() as handles:
                        parent = root_entry
                        payload = parts[0] == "attachments"
                        if payload:
                            directories = parts[1:] if info.is_dir() else parts[1:-1]
                            for name in directories:
                                try:
                                    parent.mkdir(name)
                                except FileExistsError:
                                    pass
                                parent = handles.enter_context(Entry(name, parent=parent, directory=True))
                        with bundle.open(info) as stream:
                            if payload and not info.is_dir():
                                with Entry(parts[-1], parent=parent, directory=False, create=True) as target:
                                    with os.fdopen(os.dup(target.fd), "wb") as output:
                                        _stream(stream, output, info.file_size, budget)
                            else:
                                _stream(stream, None, info.file_size, budget)
            return {"library": library, "attachments": root, "report": _report(library)}
    except ArchiveError:
        if created is not None:
            shutil.rmtree(created)
        raise
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError, EOFError,
            zipfile.BadZipFile, zlib.error, NotImplementedError) as exc:
        if created is not None:
            shutil.rmtree(created)
        raise ArchiveError(f"Cannot read bookmark archive: {exc}") from exc


def _zip_info(name, directory=False, size=0):
    _parts(name)
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = ((stat.S_IFDIR | 0o700) if directory else (stat.S_IFREG | 0o600)) << 16
    if directory:
        info.external_attr |= 0x10
    info.file_size = size
    return info


def _write_bytes(bundle, name, data, budget):
    budget.member(len(data))
    info = _zip_info(name, size=len(data))
    with bundle.open(info, "w", force_zip64=True) as output:
        for offset in range(0, len(data), CHUNK_SIZE):
            chunk = memoryview(data)[offset:offset + CHUNK_SIZE]
            budget.consume(len(chunk))
            output.write(chunk)


def _write_directory(bundle, name, budget):
    budget.member(0)
    bundle.writestr(_zip_info(name + "/", directory=True), b"")


def _write_tree(bundle, entry, prefix, budget, depth=1):
    if depth > MAX_PATH_DEPTH - 3:
        _fail("Attachment directory nesting exceeds limit")
    names = sorted(entry.names())
    _portable_names(names)
    for name in names:
        _write_entry(bundle, entry, name, prefix + "/" + name, budget, depth)


def _write_entry(bundle, parent, name, member, budget, depth=0, expected_kind=None):
    with Entry(name, parent=parent) as entry:
        opened = entry.stat()
        if expected_kind is not None and entry.directory != (expected_kind == "directory"):
            _fail("Attachment file/directory type does not match metadata")
        if entry.directory:
            _write_directory(bundle, member, budget)
            _write_tree(bundle, entry, member, budget, depth + 1)
        else:
            budget.member(opened.st_size)
            with os.fdopen(os.dup(entry.fd), "rb") as source:
                with bundle.open(_zip_info(member, size=opened.st_size), "w", force_zip64=True) as output:
                    _stream(source, output, opened.st_size, budget)
            after = entry.stat()
            if (after.st_size, after.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns):
                _fail("Attachment changed while exporting")


def _write_attachments(bundle, root, declared, budget):
    if not os.path.lexists(root):
        if any(declared.values()):
            _fail("Attachment root is missing declared payload")
        _write_directory(bundle, "attachments", budget)
        return
    with Entry(root, directory=True) as entry:
        _write_directory(bundle, "attachments", budget)
        names = set(entry.names())
        _portable_names(names)
        if names - declared.keys():
            _fail("Attachment root contains an unindexed record")
        for identifier, attachments in declared.items():
            if identifier not in names:
                if attachments:
                    _fail("Declared attachment record directory is missing")
                continue
            with Entry(identifier, parent=entry, directory=True) as child:
                if set(child.names()) != set(attachments):
                    _fail("Live attachment names do not match canonical metadata")
                _portable_names(attachments)
                _write_directory(bundle, "attachments/" + identifier, budget)
                for name, kind in attachments.items():
                    _write_entry(bundle, child, name, f"attachments/{identifier}/{name}",
                                 budget, expected_kind=kind)


def publish_export(temporary, destination, *, overwrite=False):
    """Atomically publish a complete sibling file, never check-then-rename.

    Native exclusive rename supports FAT/exFAT on Linux, macOS and Windows.
    The hard-link fallback remains no-clobber on other POSIX filesystems.
    Windows has no directory fsync equivalent; callers fsync the file first.
    """
    if overwrite:
        os.replace(temporary, destination)
    elif os.name == "nt":
        # Windows rename fails if any destination exists; POSIX rename does not.
        os.rename(temporary, destination)
    else:
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renamex_np" if sys.platform == "darwin" else "renameat2", None)
        if rename is not None:
            rename.restype = ctypes.c_int
            if sys.platform == "darwin":
                rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
                result = rename(os.fsencode(temporary), os.fsencode(destination), 4)  # RENAME_EXCL
            else:
                rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
                result = rename(-100, os.fsencode(temporary), -100, os.fsencode(destination), 1)
            if result:
                error = ctypes.get_errno()
                if error not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
                    raise OSError(error, os.strerror(error), str(destination))
                rename = None
        if rename is None:
            os.link(temporary, destination)
            os.unlink(temporary)
    if os.name != "nt":
        descriptor = os.open(Path(destination).parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                os.fsync(descriptor)
            except OSError as exc:
                # Some removable filesystems provide atomic rename but do not
                # implement directory durability. The file itself is synced.
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
        finally:
            os.close(descriptor)


def write_archive(destination: str | Path, library: dict, attachment_root: str | Path,
                  html_bytes: bytes, *, overwrite: bool = False):
    """Stream a complete bundle to a sibling temp file, then publish atomically.

    No-clobber publication is atomic, including on Linux FAT/exFAT volumes.
    """
    temporary = None
    try:
        destination = Path(destination)
        if not isinstance(html_bytes, bytes):
            _fail("Browser HTML must be bytes")
        declared = _metadata(library)
        manifest = json.dumps({"format": "yazi-bookmarks", "version": 1, "library": library},
                              ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(manifest) > MAX_MANIFEST_BYTES:
            _fail("Archive manifest exceeds size limit")
        if not overwrite and os.path.lexists(destination):
            _fail("Export destination already exists; explicit overwrite is required")
        descriptor, name = tempfile.mkstemp(prefix=".bookmark-export-", suffix=".zip", dir=destination.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "w+b") as output:
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as bundle:
                budget = _Budget()
                _write_bytes(bundle, "manifest.json", manifest, budget)
                _write_bytes(bundle, "bookmarks.html", html_bytes, budget)
                _write_attachments(bundle, Path(attachment_root), declared, budget)
            output.flush()
            os.fsync(output.fileno())
        publish_export(temporary, destination, overwrite=overwrite)
        temporary = None
        report = _report(library)
        report["path"] = str(destination)
        return report
    except ArchiveError:
        raise
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError, EOFError,
            zipfile.BadZipFile, zlib.error, NotImplementedError) as exc:
        raise ArchiveError(f"Cannot write bookmark archive: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
