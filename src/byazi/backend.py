#!/usr/bin/env python3
"""Portable Yazi bookmark storage, transactions, projections and local search.

Public API: dispatch(request, data_dir=None, view_dir=None) -> dict.
BookmarkError reports invalid requests or damaged data without resetting it.
Requires filelock, psutil and platformdirs. All library and snapshot attachment
references are relative; generated .bookmark files are disposable projections.
"""
from __future__ import annotations

import argparse
import colorsys
import copy
from contextlib import contextmanager
import errno
import hashlib
from itertools import product
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import string
import sys
import tempfile
import time
import unicodedata
import uuid
import zipfile

from filelock import BaseFileLock
import psutil
from platformdirs import user_data_path

from .archive import publish_export, read_archive, write_archive
from .html import parse_html, render_html
from ._transfer_fs import Entry


class BookmarkError(ValueError):
    """A request cannot safely be performed."""


SHORTCUTS = string.ascii_lowercase + string.digits
SHORTCUT_RE = re.compile(r"[a-z0-9]+\Z")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\Z")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif", ".heic"}


def _fail(message):
    raise BookmarkError(message)


def _is_link(info):
    """Windows junctions and other reparse points are not ordinary directories."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _reject_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if _is_link(info):
        _fail(f"Refusing symlink or reparse point: {path.name}")


@contextmanager
def _entry(path, **options):
    try:
        with Entry(path, **options) as entry:
            yield entry
    except ValueError as error:
        raise BookmarkError(str(error)) from error
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise BookmarkError(f"Unsafe attachment: {path}") from error
        raise


def _open_regular(path, flags=os.O_RDONLY):
    """Open the final component without following links, including on Windows."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create.restype = wintypes.HANDLE
        query = kernel.GetFileInformationByHandleEx
        query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        query.restype = wintypes.BOOL
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        access = 0x80000000 | (0x40000000 if flags & (os.O_WRONLY | os.O_RDWR) else 0)
        # OPEN_REPARSE_POINT prevents final-component traversal; refusing delete
        # sharing also prevents replacement while this handle is in use.
        handle = create(str(path), access, 3, None, 4 if flags & os.O_CREAT else 3,
                        0x00200000 | 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = (wintypes.DWORD * 2)()
            if not query(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
                raise ctypes.WinError(ctypes.get_last_error())
            if attributes[0] & (0x400 | 0x10):
                _fail(f"Refusing nonregular file: {path.name}")
            descriptor = msvcrt.open_osfhandle(handle, flags & (os.O_WRONLY | os.O_RDWR) | os.O_BINARY)
            handle = None
        finally:
            if handle is not None:
                close(handle)
    else:
        descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            _fail(f"Refusing nonregular file: {path.name}")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


class _StorageLock(BaseFileLock):
    """filelock retry/lifetime handling with a no-follow native file open."""

    def _acquire(self):
        descriptor = _open_regular(Path(self.lock_file), os.O_CREAT | os.O_RDWR)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(descriptor)
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
        else:
            self._context.lock_file_fd = descriptor

    def _release(self):
        descriptor = self._context.lock_file_fd
        self._context.lock_file_fd = None
        os.close(descriptor)


def _replace(source, destination):
    if os.name != "nt":
        os.replace(source, destination)
        return
    import ctypes
    from ctypes import wintypes
    move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
    move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    move.restype = wintypes.BOOL
    # Windows has no supported directory fsync. Write-through rename is its
    # native publication barrier; errors are surfaced, never downgraded.
    if not move(str(source), str(destination), 0x1 | 0x8):
        raise ctypes.WinError(ctypes.get_last_error())


def _remove_tree(path):
    def readonly_error(function, name, exception):
        error = exception[1]
        if os.name != "nt" or not isinstance(error, PermissionError):
            raise error
        info = Path(name).lstat()
        if _is_link(info) or not getattr(info, "st_file_attributes", 0) & 1:
            raise error
        # Do not chmod a hardlinked snapshot: that would mutate every saved
        # copy. Windows 10's disposition API can unlink a readonly file while
        # preserving the attributes of its remaining immutable hardlinks.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create.restype = wintypes.HANDLE
        dispose = kernel.SetFileInformationByHandle
        dispose.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        dispose.restype = wintypes.BOOL
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        handle = create(str(name), 0x10000, 7, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            flags = wintypes.DWORD(0x1 | 0x10)
            if not dispose(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            close(handle)

    if path.is_dir():
        shutil.rmtree(path, onerror=readonly_error)
    else:
        try:
            path.unlink()
        except OSError:
            readonly_error(os.unlink, path, sys.exc_info())


def _text(value, label):
    if not isinstance(value, str) or "\x00" in value:
        _fail(f"{label} must be a string without NUL characters")
    return value


def _display(value):
    return "".join(" " if unicodedata.category(char).startswith("C") else char for char in value)


def _display_tags(tags):
    return sorted((dict(tag, name=_display(tag["name"])) for tag in tags),
                  key=lambda tag: (tag["name"].casefold(), tag["key"], tag["id"]))


def _name(value):
    _text(value, "attachment name")
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        _fail("Unsafe attachment name")
    if os.name == "nt" and (value.endswith((" ", ".")) or any(char in '<>:"|?*' or ord(char) < 32 for char in value)
                            or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", value)):
        _fail("Attachment name cannot be represented safely on Windows")
    return value


def _identifier(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        _fail("Invalid object id")
    return value


def _number(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _read_json(path):
    try:
        with os.fdopen(_open_regular(path), "r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError, UnicodeError) as error:
        raise BookmarkError(f"Cannot read {path.name}: {error}") from error


def _atomic(path, content, *, overwrite=True, staging=None):
    _reject_link(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".write-", dir=staging or path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            _replace(temporary, path)
            _sync_dir(path.parent)
        else:
            publish_export(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _sync_dir(path):
    if os.name == "nt":
        # File contents are flushed before _replace's MOVEFILE_WRITE_THROUGH.
        # FlushFileBuffers on directory handles is not supported by Windows.
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directories(path):
    # _copy_entry already fsyncs each newly copied file before closing it.
    for child in path.iterdir():
        if child.is_dir():
            _sync_directories(child)
    _sync_dir(path)


def _check_entry(entry):
    if entry.directory:
        for name in entry.names():
            with _entry(name, parent=entry) as child:
                _check_entry(child)


def _safe_tree(path):
    """Reject links/reparse points and special files using retained handles."""
    _reject_link(path)
    if path.exists():
        with _entry(path) as entry:
            _check_entry(entry)


def _attachment_visible(name, directory):
    """Exclude editor locks from display, never from canonical storage."""
    name = name.lower()
    return directory or not (
        name.endswith((".lock", ".lck"))
        or (name.startswith(".~lock.") and name.endswith("#"))
        or name.startswith(".#")
    )


def _search_attachment_paths(entry, prefix):
    for name in sorted(entry.names()):
        relative = f"{prefix}/{name}"
        with _entry(name, parent=entry) as child:
            if _attachment_visible(name, child.directory):
                yield relative
            if child.directory:
                yield from _search_attachment_paths(child, relative)


def _copy_entry(source, destination):
    for name in source.names():
        with _entry(name, parent=source) as child:
            if child.directory:
                destination.mkdir(name)
                with _entry(name, parent=destination, directory=True) as target:
                    _copy_entry(child, target)
            else:
                with _entry(name, parent=destination, directory=False, create=True) as target:
                    with os.fdopen(os.dup(child.fd), "rb") as incoming, os.fdopen(os.dup(target.fd), "wb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
                        outgoing.flush()
                        os.fsync(outgoing.fileno())
            shutil.copystat(child.path, destination.path / name, follow_symlinks=False)


def _copy_tree(source, destination):
    _reject_link(source)
    destination.mkdir(parents=True)
    if source.exists():
        with _entry(source, directory=True) as incoming, _entry(destination, directory=True) as outgoing:
            _copy_entry(incoming, outgoing)
        shutil.copystat(source, destination, follow_symlinks=False)


def _link_file(source, destination):
    """Link only immutable history content; never call for a live destination."""
    _reject_link(source)
    try:
        os.link(source, destination, follow_symlinks=False)
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
        # FAT/exFAT and some network mounts cannot hardlink. Independent copies
        # retain correctness; deduplication requires a hardlink-capable volume.
        with os.fdopen(_open_regular(source), "rb") as incoming, destination.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        shutil.copystat(source, destination, follow_symlinks=False)


def _link_tree(source, destination):
    _safe_tree(source)
    destination.mkdir()
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            _link_tree(child, target)
        else:
            _link_file(child, target)
    shutil.copystat(source, destination, follow_symlinks=False)
    _sync_dir(destination)


def _digest_entry(entry):
    digest = hashlib.sha256()
    if entry.directory:
        digest.update(b"directory\0")
        for name in sorted(entry.names()):
            with _entry(name, parent=entry) as child:
                digest.update(name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(_digest_entry(child).encode("ascii"))
    else:
        digest.update(b"file\0")
        os.lseek(entry.fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(entry.fd), "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def _digest(path):
    """Content identity, independent of location, inode and timestamps."""
    with _entry(path) as entry:
        return _digest_entry(entry)


def _folder_title(value):
    _text(value, "folder title")
    if (not value.strip() or value in {".", ".."} or "/" in value or "\\" in value
            or any(unicodedata.category(char).startswith("C") for char in value)):
        _fail("Folder titles must be nonempty directory names without slashes or control characters")
    return value


def _normalize_library(library):
    """Upgrade v1 records and legacy folder modes, including undo snapshots."""
    changed = False
    if isinstance(library, dict) and library.get("version") == 1 and isinstance(library.get("bookmarks"), list):
        for record in library["bookmarks"]:
            if isinstance(record, dict):
                for field, default in (("kind", "bookmark"), ("parent", None)):
                    if field not in record:
                        record[field] = default
                        changed = True
                if record["kind"] == "folder":
                    if "inherit_tags" not in record:
                        record["inherit_tags"] = "off"
                        changed = True
                    elif isinstance(record["inherit_tags"], bool):
                        record["inherit_tags"] = "direct" if record["inherit_tags"] else "off"
                        changed = True
    return changed


def _validate_library(library):
    if not isinstance(library, dict) or library.get("version") != 1:
        _fail("Unsupported or malformed library.json")
    if not isinstance(library.get("tags"), list) or not isinstance(library.get("bookmarks"), list):
        _fail("Malformed library collections")
    tag_ids, keys, colors = set(), set(), set()
    for tag in library["tags"]:
        if not isinstance(tag, dict):
            _fail("Malformed tag")
        identifier = _identifier(tag.get("id"))
        key, color = tag.get("key"), tag.get("color")
        _text(tag.get("name"), "tag name")
        if not tag["name"].strip() or not isinstance(key, str) or not SHORTCUT_RE.fullmatch(key):
            _fail("Invalid tag name or shortcut")
        if not isinstance(color, str) or not COLOR_RE.fullmatch(color):
            _fail("Invalid tag color")
        if identifier in tag_ids or key in keys or color.lower() in colors:
            _fail("Duplicate tag id, shortcut or color")
        tag_ids.add(identifier)
        keys.add(key)
        colors.add(color.lower())
    bookmark_ids = set()
    for bookmark in library["bookmarks"]:
        if not isinstance(bookmark, dict):
            _fail("Malformed bookmark")
        identifier = _identifier(bookmark.get("id"))
        if identifier in bookmark_ids:
            _fail("Duplicate bookmark id")
        bookmark_ids.add(identifier)
        if not isinstance(bookmark.get("kind"), str) or bookmark["kind"] not in {"bookmark", "folder"}:
            _fail("Invalid bookmark kind")
        if bookmark.get("parent") is not None:
            _identifier(bookmark["parent"])
        if "parent" not in bookmark:
            _fail("Missing bookmark parent")
        if "inherit_tags" in bookmark and bookmark["kind"] != "folder":
            _fail("Only folders can inherit tags")
        if bookmark["kind"] == "folder":
            mode = bookmark.get("inherit_tags")
            if not isinstance(mode, str) or mode not in {"off", "direct", "nested"}:
                _fail("inherit_tags must be off, direct or nested")
            _folder_title(bookmark.get("title"))
        for field in ("title", "link", "description"):
            _text(bookmark.get(field), field)
        assigned = bookmark.get("tags")
        if not isinstance(assigned, list) or any(not isinstance(tag, str) or tag not in tag_ids for tag in assigned):
            _fail("Unknown bookmark tag")
        if len(set(assigned)) != len(assigned):
            _fail("Duplicate bookmark tag")
        for field in ("created", "modified"):
            value = bookmark.get(field)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                _fail("Invalid bookmark timestamp")
        attachments = bookmark.get("attachments")
        if not isinstance(attachments, list) or not _number(bookmark.get("next_attachment")):
            _fail("Malformed attachment metadata")
        numbers, names = set(), set()
        for attachment in attachments:
            if not isinstance(attachment, dict):
                _fail("Malformed attachment")
            name, number = _name(attachment.get("name")), attachment.get("number")
            if not _number(number) or number in numbers or name in names:
                _fail("Duplicate or invalid attachment number/name")
            if attachment.get("kind") not in {"image", "file", "directory"}:
                _fail("Invalid attachment kind")
            numbers.add(number)
            names.add(name)
        if numbers and bookmark["next_attachment"] <= max(numbers):
            _fail("Attachment counter would reuse a number")
        if bookmark["kind"] == "folder" and (bookmark["link"] or attachments):
            _fail("Folders cannot have links or attachments")
    lookup = {bookmark["id"]: bookmark for bookmark in library["bookmarks"]}
    folder_names = set()
    for bookmark in library["bookmarks"]:
        parent = bookmark["parent"]
        if parent is not None and (parent not in lookup or lookup[parent]["kind"] != "folder"):
            _fail("Bookmark parent must be an existing folder")
        if bookmark["kind"] == "folder":
            identity = (parent, bookmark["title"])
            if identity in folder_names:
                _fail("A folder with this name already exists in the destination")
            folder_names.add(identity)
    # Follow each edge once; invalid persisted cycles must not reach projection.
    visited = set()
    for bookmark in library["bookmarks"]:
        trail = set()
        identifier = bookmark["id"]
        while identifier is not None and identifier not in visited:
            if identifier in trail:
                _fail("Folder parent cycle")
            trail.add(identifier)
            identifier = lookup[identifier]["parent"]
        visited.update(trail)
    return library


def _kind(path):
    if path.is_dir():
        return "directory"
    return "image" if path.suffix.lower() in IMAGE_SUFFIXES else "file"


def _view_name(bookmark):
    title = _display(bookmark["title"])
    title = "".join("_" if char in '/\\:*?\"<>|' else char for char in title).strip(" .")
    # Bound bytes, not codepoints, including imported ids up to 128 characters.
    suffix = "" if bookmark["kind"] == "folder" else ".bookmark"
    budget = min(160, 255 - len(bookmark["id"]) - len(suffix) - 2)
    title = title.encode("utf-8")[:budget].decode("utf-8", errors="ignore") or "Untitled"
    return f"{title}--{bookmark['id']}{suffix}"


def _session_alive(session):
    if not os.path.isabs(session):
        return True
    directory = Path(session)
    _reject_link(directory)
    if not directory.exists():
        return False
    marker = directory / "owner.json"
    _reject_link(marker)
    if not marker.exists():
        return True
    owner = _read_json(marker)
    if not isinstance(owner, dict):
        _fail("Invalid attachment session owner")
    pid = owner.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        _fail("Invalid attachment session owner")
    created = owner.get("created")
    if created is not None and (not isinstance(created, (int, float)) or isinstance(created, bool)
                                or not math.isfinite(created) or created <= 0):
        _fail("Invalid attachment session creation time")
    try:
        process = psutil.Process(pid)
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
            return False
        if created is not None:
            return process.create_time() == created
        # Legacy launchers used Linux start ticks. Keep that discriminator where
        # available; on other systems a live PID is conservatively still owned.
        if owner.get("start") and sys.platform.startswith("linux"):
            try:
                current = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            except FileNotFoundError:
                return False
            return current == owner["start"]
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True
    return True


def _transfer_path(value):
    value = _text(value, "file path")
    if not value.strip():
        _fail("Choose a file path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(os.environ.get("BOOKMARKS_CWD", os.getcwd())) / path
    # Resolve the parent, not the final component: never follow an export symlink.
    return path.parent.resolve() / path.name


def _transfer_message(verb, report, destination):
    counts = [f"{report[field]} {noun}{'' if report[field] == 1 else 's'}"
              for field, noun in (("bookmarks", "bookmark"), ("folders", "folder"))]
    message = f"{verb} {' and '.join(counts)} — {_display(str(destination))}"
    if report.get("tags_added"):
        message += f"; {report['tags_added']} tags added"
    if report.get("attachments") and report.get("format") != "html":
        message += f"; {report['attachments']} attachments"
    if report.get("skipped"):
        message += f"; {len(report['skipped'])} browser entries skipped"
    if report.get("renamed"):
        message += f"; {report['renamed']} names normalized"
    if report.get("tag_conflicts"):
        message += f"; {report['tag_conflicts']} tag shortcuts/colors reassigned"
    return message


class Library:
    """One locked request. Use dispatch rather than retaining this object."""

    def __init__(self, data_dir, view_dir):
        self.root = Path(data_dir).expanduser().resolve()
        _reject_link(Path(data_dir).expanduser())
        _reject_link(Path(view_dir).expanduser())
        self.view = Path(view_dir).expanduser().resolve()
        self.render_index = self.view.with_name(f".{self.view.name}.records.json")
        self.attachments = self.root / "attachments"
        self.history = self.root / ".history"
        self.snapshots = self.history / "snapshots"
        self.objects = self.history / "objects"
        self.library_path = self.root / "library.json"
        self.recent_path = self.root / ".recent.json"
        self.history_path = self.history / "state.json"
        self.journal_path = self.history / "transaction.json"
        if self.view == self.root or self.view.is_relative_to(self.attachments) or self.view.is_relative_to(self.history):
            _fail("View directory must be separate from canonical storage")
        self.lock = None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        _reject_link(self.root / ".lock")
        self.lock = _StorageLock(self.root / ".lock")
        self.lock.acquire()
        try:
            for directory in (self.attachments, self.history, self.snapshots, self.objects):
                _reject_link(directory)
                directory.mkdir(exist_ok=True)
            self._recover()
            _reject_link(self.library_path)
            if not self.library_path.exists():
                if self.history_path.exists() or any(self.attachments.iterdir()) or any(self.snapshots.iterdir()) or any(self.objects.iterdir()):
                    _fail("library.json is missing from an existing library; refusing to reset")
                _atomic(self.library_path, _json_bytes({"version": 1, "tags": [], "bookmarks": []}))
            self.library = _read_json(self.library_path)
            migrated = _normalize_library(self.library)
            _validate_library(self.library)
            self.state = self._history_state()
            self.recent = self._recent_state()
            _safe_tree(self.attachments)
            if migrated:
                # Schema-only migration is atomic and does not consume undo/redo.
                _atomic(self.library_path, _json_bytes(self.library))
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        if self.lock is not None:
            self.lock.release()
            self.lock = None

    def _recent_state(self):
        _reject_link(self.recent_path)
        if not self.recent_path.exists():
            return {"version": 2, "sequence": 0, "opened": {}, "interactions": {}}
        state = _read_json(self.recent_path)
        if (not isinstance(state, dict) or type(state.get("version")) is not int
                or state["version"] not in {1, 2} or type(state.get("sequence")) is not int
                or state["sequence"] < 0 or not isinstance(state.get("opened"), dict)):
            _fail("Malformed recent-open activity")
        sequences = set()
        for identifier, sequence in state["opened"].items():
            _identifier(identifier)
            if not _number(sequence) or sequence > state["sequence"] or sequence in sequences:
                _fail("Malformed recent-open activity")
            sequences.add(sequence)
        if state["version"] == 1:
            state = dict(state, version=2, interactions={})
        interactions = state.get("interactions")
        if not isinstance(interactions, dict):
            _fail("Malformed bookmark interactions")
        for identifier, event in interactions.items():
            _identifier(identifier)
            if (not isinstance(event, dict)
                    or type(event.get("score")) not in {int, float}
                    or not 0 < event["score"] <= sys.float_info.max
                    or type(event.get("last")) not in {int, float}
                    or not 0 <= event["last"] <= sys.float_info.max):
                _fail("Malformed bookmark interactions")
        return state

    def opened(self, identifier):
        bookmark = self._bookmark(identifier)
        identifier = bookmark["id"]
        state = copy.deepcopy(self.recent)
        state["sequence"] += 1
        state["opened"][identifier] = state["sequence"]
        self._record_interactions(state, [bookmark])
        _atomic(self.recent_path, _json_bytes(state))
        self.recent = state
        return {"id": identifier}

    @staticmethod
    def _interaction_score(event, now):
        if event is None:
            return 0
        age = max(0, now - event["last"])
        return event["score"] * 2 ** (-age / (7 * 24 * 60 * 60))

    def _record_interactions(self, state, bookmarks):
        now = max(0, time.time())
        for bookmark in bookmarks:
            identifier = bookmark["id"]
            score = self._interaction_score(state["interactions"].get(identifier), now)
            state["interactions"][identifier] = {"score": score + 1, "last": now}

    def interacted(self, identifiers):
        bookmarks = self._bookmarks({"ids": identifiers})
        state = copy.deepcopy(self.recent)
        self._record_interactions(state, bookmarks)
        _atomic(self.recent_path, _json_bytes(state))
        self.recent = state
        return {"ids": [bookmark["id"] for bookmark in bookmarks]}

    def _recent_key(self, record):
        # Stale activity never creates records; undo/redo may restore the same ID.
        return (-self.recent["opened"].get(record["id"], 0),
                record["title"].casefold(), record["id"])

    def _history_state(self):
        _reject_link(self.history_path)
        if not self.history_path.exists():
            return {"version": 1, "undo": [], "redo": [], "pending": None}
        return self._validate_history(_read_json(self.history_path))

    def _validate_history(self, state):
        if not isinstance(state, dict) or state.get("version") != 1:
            _fail("Malformed undo history")
        for field in ("undo", "redo"):
            if not isinstance(state.get(field), list):
                _fail("Malformed undo history")
            for entry in state[field]:
                if not isinstance(entry, dict):
                    _fail("Malformed undo entry")
                for key in ("before", "after"):
                    self._snapshot_path(entry.get(key))
        pending = state.get("pending")
        if pending is not None:
            if not isinstance(pending, dict) or not isinstance(pending.get("session"), str):
                _fail("Malformed attachment edit session")
            _identifier(pending.get("id"))
            self._snapshot_path(pending.get("before"))
            if not isinstance(pending.get("identities"), dict):
                _fail("Malformed attachment identities")
        return state

    def _snapshot_path(self, identifier):
        return self.snapshots / _identifier(identifier)

    def _save_history(self):
        _atomic(self.history_path, _json_bytes(self.state))

    def _freeze_entry(self, source, destination):
        for name in source.names():
            with _entry(name, parent=source) as child:
                target = destination / name
                if child.directory:
                    target.mkdir()
                    self._freeze_entry(child, target)
                    shutil.copystat(child.path, target, follow_symlinks=False)
                    continue
                digest = _digest_entry(child)
                info = child.stat()
                # Hardlinked files share metadata as well as bytes. Include
                # permissions/mtime in identity rather than silently changing
                # an older snapshot when equal bytes have different metadata.
                stored = self.objects / f"{digest}-{stat.S_IMODE(info.st_mode):o}-{info.st_mtime_ns:x}"
                _reject_link(stored)
                if not stored.exists():
                    descriptor, temporary = tempfile.mkstemp(prefix=".object-", dir=self.objects)
                    try:
                        os.lseek(child.fd, 0, os.SEEK_SET)
                        with os.fdopen(descriptor, "wb") as outgoing, os.fdopen(os.dup(child.fd), "rb") as incoming:
                            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
                            outgoing.flush()
                            os.fsync(outgoing.fileno())
                        if _digest(Path(temporary)) != digest:
                            _fail("Attachment changed while saving history; retry after closing its editor")
                        shutil.copystat(child.path, temporary, follow_symlinks=False)
                        _replace(temporary, stored)
                        _sync_dir(self.objects)
                    finally:
                        if os.path.exists(temporary):
                            os.unlink(temporary)
                elif _digest(stored) != digest:
                    _fail("Damaged immutable attachment object")
            _link_file(stored, target)
        _sync_dir(destination)

    def _freeze_tree(self, source, destination):
        """Store each unique byte sequence once, separate from all mutable files."""
        _reject_link(source)
        destination.mkdir()
        if source.exists():
            with _entry(source, directory=True) as incoming:
                self._freeze_entry(incoming, destination)
                shutil.copystat(source, destination, follow_symlinks=False)
        _sync_dir(destination)

    def _snapshot(self, library=None, source=None, *, immutable=False):
        identifier = uuid.uuid4().hex
        target = self._snapshot_path(identifier)
        target.mkdir()
        try:
            source = self.attachments if source is None else source
            if immutable:
                _link_tree(source, target / "attachments")
            else:
                self._freeze_tree(source, target / "attachments")
            _atomic(target / "library.json", _json_bytes(self.library if library is None else library))
            _sync_dir(self.snapshots)
        except BaseException:
            _remove_tree(target)
            raise
        return identifier

    def _load_snapshot(self, identifier):
        path = self._snapshot_path(identifier)
        _reject_link(path)
        if not path.is_dir():
            _fail("Missing or unsafe undo snapshot")
        library = _read_json(path / "library.json")
        _normalize_library(library)
        _validate_library(library)
        if not (path / "attachments").is_dir():
            _fail("Missing snapshot attachment directory")
        _safe_tree(path / "attachments")
        return library, path / "attachments"

    def _recover(self):
        _reject_link(self.journal_path)
        if not self.journal_path.exists():
            return
        journal = _read_json(self.journal_path)
        if not isinstance(journal, dict):
            _fail("Malformed transaction journal")
        state = self._validate_history(journal.get("history"))
        metadata_only = journal.get("metadata_only", False)
        if not isinstance(metadata_only, bool):
            _fail("Malformed transaction attachment mode")
        self._install(journal.get("snapshot"), metadata_only=metadata_only)
        _atomic(self.history_path, _json_bytes(state))
        self.journal_path.unlink()
        _sync_dir(self.history)

    def _install(self, identifier, *, metadata_only=False):
        library, source = self._load_snapshot(identifier)
        if metadata_only:
            _atomic(self.library_path, _json_bytes(library))
            self.library = library
            return
        # The journal makes each rename sequence restartable after interruption.
        staging = self.root / ".attachments-install"
        previous = self.root / ".attachments-previous"
        for path in (staging, previous):
            _reject_link(path)
            if path.exists():
                _remove_tree(path)
        _copy_tree(source, staging)
        _sync_directories(staging)
        if self.attachments.exists():
            _replace(self.attachments, previous)
        _replace(staging, self.attachments)
        _sync_dir(self.root)
        _atomic(self.library_path, _json_bytes(library))
        if previous.exists():
            _remove_tree(previous)
        self.library = library

    def _publish(self, snapshot, state, *, metadata_only=False):
        self._load_snapshot(snapshot)
        _atomic(self.journal_path, _json_bytes({"snapshot": snapshot, "history": state,
                                               "metadata_only": metadata_only}))
        self._install(snapshot, metadata_only=metadata_only)
        _atomic(self.history_path, _json_bytes(state))
        self.journal_path.unlink()
        _sync_dir(self.history)
        self.state = state

    def _equal_snapshot(self, identifier, library, attachments):
        old, source = self._load_snapshot(identifier)
        return old == library and _digest(source) == _digest(attachments)

    def _bookmarks(self, request):
        identifiers = request.get("ids")
        if not isinstance(identifiers, list) or not identifiers:
            _fail("ids must be a nonempty array")
        lookup = {bookmark["id"]: bookmark for bookmark in self.library["bookmarks"]}
        result, seen = [], set()
        for identifier in identifiers:
            _identifier(identifier)
            if identifier not in lookup:
                _fail(f"Unknown bookmark: {identifier}")
            if identifier not in seen:
                result.append(lookup[identifier])
                seen.add(identifier)
        return result

    def _bookmark(self, identifier):
        _identifier(identifier)
        for bookmark in self.library["bookmarks"]:
            if bookmark["id"] == identifier:
                return bookmark
        _fail(f"Unknown bookmark: {identifier}")

    def _parent(self, identifier):
        if identifier is not None and self._bookmark(identifier)["kind"] != "folder":
            _fail("Destination must be a folder")
        return identifier

    def _roots(self, records):
        """Keep selected ancestors once, regardless of selection order."""
        selected = {record["id"] for record in records}
        lookup = {record["id"]: record for record in self.library["bookmarks"]}
        roots = []
        for record in records:
            parent = record["parent"]
            while parent is not None and parent not in selected:
                parent = lookup[parent]["parent"]
            if parent is None:
                roots.append(record)
        return roots

    def _subtree_ids(self, roots):
        children = {}
        for record in self.library["bookmarks"]:
            children.setdefault(record["parent"], []).append(record["id"])
        identifiers = set()
        pending = [record["id"] for record in roots]
        while pending:
            identifier = pending.pop()
            if identifier not in identifiers:
                identifiers.add(identifier)
                pending.extend(children.get(identifier, ()))
        return identifiers

    def _parent_tags(self, parent, *, lookup):
        """Current ancestor defaults; direct modes apply only one edge."""
        tags, immediate = set(), True
        while parent is not None:
            folder = lookup[parent]
            mode = folder["inherit_tags"]
            if mode == "nested" or (immediate and mode == "direct"):
                tags.update(folder["tags"])
            parent, immediate = folder["parent"], False
        return tags

    def _new_record(self, title, kind, parent, now, link="", description="", *, tags=()):
        record = {"id": uuid.uuid4().hex, "title": title, "kind": kind, "parent": parent,
                  "link": link, "description": description, "tags": list(tags), "attachments": [],
                  "next_attachment": 1, "created": now, "modified": now}
        if kind == "folder":
            record["inherit_tags"] = "off"
        self.library["bookmarks"].append(record)
        return record

    def _tag(self, identifier):
        _identifier(identifier)
        for tag in self.library["tags"]:
            if tag["id"] == identifier:
                return tag
        _fail(f"Unknown tag: {identifier}")

    def _shortcut(self, name, preferred=None, exclude=None):
        if preferred == "":
            preferred = None
        used = {tag["key"] for tag in self.library["tags"] if tag["id"] != exclude}
        if preferred is not None:
            if not isinstance(preferred, str) or not SHORTCUT_RE.fullmatch(preferred):
                _fail("Tag shortcut must contain only lower-case ASCII letters or digits")
            if preferred not in used:
                return preferred
        for key in name.lower() + SHORTCUTS:
            if key in SHORTCUTS and key not in used:
                return key
        length = 2
        while True:
            for letters in product(SHORTCUTS, repeat=length):
                key = "".join(letters)
                if key not in used:
                    return key
            length += 1

    def _color(self, name, requested=None, exclude=None):
        used = {tag["color"].lower() for tag in self.library["tags"]
                if tag["id"] != exclude or requested == "random"}
        if requested not in (None, "random"):
            if not isinstance(requested, str) or not COLOR_RE.fullmatch(requested):
                _fail("Tag color must be #RRGGBB or random")
            color = requested.upper()
            if color.lower() in used:
                _fail("This tag color is already in use")
            return color
        # A reproducible, well-separated palette; the golden angle avoids similar
        # adjacent colors and makes generated colors independent of Python hashes.
        seed = int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16) / 0x100000000
        for index in range(4096):
            hue = (seed + index * 0.3819660112501051) % 1
            rgb = colorsys.hsv_to_rgb(hue, 0.58 + (index % 3) * 0.09, 0.90)
            color = "#" + "".join(f"{round(channel * 255):02X}" for channel in rgb)
            if color.lower() not in used:
                return color
        _fail("Cannot generate an unused tag color")

    def export_target(self, request):
        if self.state["pending"] is not None:
            _fail("Close the attachment edit session before importing or exporting")
        destination = _transfer_path(request.get("path"))
        resolved = destination.resolve()
        if resolved.is_relative_to(self.root) or resolved.is_relative_to(self.view):
            _fail("Export outside the library and its temporary view")
        _reject_link(destination)
        if destination.exists() and not destination.is_file():
            _fail("Export destination must be a regular file, not a directory or symlink")
        if not destination.parent.is_dir():
            _fail("Export destination directory does not exist")
        return destination

    def export_file(self, request):
        destination = self.export_target(request)
        overwrite = request.get("overwrite", False)
        if not isinstance(overwrite, bool):
            _fail("overwrite must be true or false")
        if destination.exists() and not overwrite:
            _fail("Export already exists; choose another name or confirm replacement")
        format_ = request.get("format", "html")
        if format_ not in {"html", "archive"}:
            _fail("Export format must be html or archive")
        rendered = render_html(self.library)
        if format_ == "archive":
            report = write_archive(destination, self.library, self.attachments,
                                   rendered["data"], overwrite=overwrite)
            if rendered["report"]["skipped"]:
                report["warnings"].append(
                    f"Browser HTML omits {len(rendered['report']['skipped'])} unsafe/empty links; "
                    "the archive manifest preserves every record.")
        else:
            _atomic(destination, rendered["data"], overwrite=overwrite)
            report = rendered["report"]
        report["path"] = str(destination)
        report["format"] = format_
        return report

    def import_file(self, request):
        if self.state["pending"] is not None:
            _fail("Close the attachment edit session before importing or exporting")
        source = _transfer_path(request.get("path"))
        if not source.is_file():
            _fail("Import source must be an existing regular file")
        self._parent(request.get("parent"))
        with tempfile.TemporaryDirectory(prefix=".import-", dir=self.history) as staging:
            if zipfile.is_zipfile(source):
                def validate_import(library):
                    _normalize_library(library)
                    return _validate_library(library)

                imported = read_archive(source, Path(staging), validate_import)
            else:
                imported = parse_html(source)
            self.import_payload = imported
            try:
                report = imported["report"]
                if not report["bookmarks"] and not report["folders"] and not imported.get("library", {}).get("tags"):
                    return None, report
                focus = self.mutate(dict(request, action="import"))
                if focus is not None:
                    report["folder"] = self._bookmark(focus)["title"]
                return focus, report
            finally:
                del self.import_payload

    def _merge_import(self, request, now):
        payload = self.import_payload
        report = payload["report"]
        canonical = payload.get("library")
        nodes = canonical["bookmarks"] if canonical is not None else payload["nodes"]
        if canonical is not None:
            definitions = canonical["tags"]
        else:
            names = dict.fromkeys(name for node in nodes for name in node["tag_names"])
            definitions = [{"id": name, "name": name} for name in names]
        initial_tags = len(self.library["tags"])
        existing = {}
        for tag in self.library["tags"]:
            existing.setdefault(tag["name"], tag)
        tags, conflicts = {}, 0
        for definition in definitions:
            name = definition["name"]
            if name in existing:
                tags[definition["id"]] = existing[name]["id"]
                continue
            key = self._shortcut(name, definition.get("key"))
            color = definition.get("color")
            if color is not None and any(tag["color"].lower() == color.lower()
                                         for tag in self.library["tags"]):
                color = None
            color = self._color(name, color)
            if (definition.get("key", key) != key or definition.get("color", color) != color):
                conflicts += 1
            tag = {"id": uuid.uuid4().hex, "key": key, "name": name, "color": color}
            self.library["tags"].append(tag)
            tags[definition["id"]] = tag["id"]
        report["tags_added"] = len(self.library["tags"]) - initial_tags
        report["tag_conflicts"] = conflicts
        if not nodes:
            return None
        parent = self._parent(request.get("parent"))
        stem = _display(_transfer_path(request["path"]).stem).replace("/", "_").replace("\\", "_")
        base = "Imported " + (stem.strip() or "bookmarks")
        title, counter = base, 2
        names = {node["title"] for node in self.library["bookmarks"]
                 if node["kind"] == "folder" and node["parent"] == parent}
        while title in names:
            title, counter = f"{base} ({counter})", counter + 1
        container = self._new_record(title, "folder", parent, now)
        identifiers = {node["id"]: uuid.uuid4().hex for node in nodes}
        for node in nodes:
            if canonical is not None:
                clone = copy.deepcopy(node)
                assigned = node["tags"]
            else:
                clone = {"kind": node["kind"], "title": node["title"], "link": node["link"],
                         "description": node["description"], "attachments": [], "next_attachment": 1,
                         "created": node["created"] if node["created"] is not None else now,
                         "modified": node["modified"] if node["modified"] is not None else now}
                if node["kind"] == "folder":
                    clone["inherit_tags"] = node["inherit_tags"]
                assigned = node["tag_names"]
            clone.update(id=identifiers[node["id"]],
                         parent=identifiers[node["parent"]] if node["parent"] is not None else container["id"],
                         tags=list(dict.fromkeys(tags[tag] for tag in assigned)))
            self.library["bookmarks"].append(clone)
            if canonical is not None and clone["kind"] == "bookmark":
                source = payload["attachments"] / node["id"]
                if source.exists():
                    _copy_tree(source, self.working / clone["id"])
        return container["id"]

    def _mutate(self, request):
        action = request["action"]
        focus = None
        now = time.time()
        if action == "import":
            return self._merge_import(request, now)
        elif action == "folder-inherit-tags":
            folder = self._bookmark(request.get("id"))
            if folder["kind"] != "folder":
                _fail("Only folders can inherit tags")
            modes = ("off", "direct", "nested")
            mode = request.get("mode") if "mode" in request else ("off" if folder["inherit_tags"] == "direct" else "direct")
            if not isinstance(mode, str) or mode not in modes:
                _fail("mode must be off, direct or nested")
            if folder["inherit_tags"] != mode:
                folder["inherit_tags"], folder["modified"] = mode, now
            focus = folder["id"]
        elif action == "rename-many":
            names = request.get("names")
            if not isinstance(names, list) or not names:
                _fail("names must be a nonempty array of id/title objects")
            updates, seen = [], set()
            for item in names:
                if not isinstance(item, dict):
                    _fail("Each rename must contain an id and title")
                bookmark = self._bookmark(item.get("id"))
                title = _text(item.get("title"), "title")
                if bookmark["id"] in seen:
                    _fail("A bookmark may only appear once in names")
                seen.add(bookmark["id"])
                updates.append((bookmark, title))
            for bookmark, title in updates:
                if bookmark["title"] != title:
                    bookmark["title"], bookmark["modified"] = title, now
            focus = updates[0][0]["id"]
        elif action in {"create", "capture"}:
            title = _text(request.get("title"), "title")
            link = _text(request.get("link", ""), "link")
            description = _text(request.get("description", ""), "description")
            parent = self._parent(request.get("parent"))
            tags = request.get("tags", [])
            if not isinstance(tags, list):
                _fail("tags must be an array of tag IDs")
            assigned = list(dict.fromkeys(self._tag(tag)["id"] for tag in tags))
            if action == "create" and title.endswith("/"):
                if link:
                    _fail("Folders cannot have links")
                parts = title[:-1].split("/")
                for part in parts:
                    _folder_title(part)
                for index, part in enumerate(parts):
                    existing = next((record for record in self.library["bookmarks"]
                                     if record["kind"] == "folder" and record["parent"] == parent
                                     and record["title"] == part), None)
                    if existing is not None:
                        if index == len(parts) - 1:
                            _fail("A folder with this name already exists")
                        parent = existing["id"]
                    else:
                        record = self._new_record(
                            part, "folder", parent, now,
                            description=description if index == len(parts) - 1 else "",
                            tags=assigned if index == len(parts) - 1 else ())
                        parent = record["id"]
                focus = parent
            else:
                focus = self._new_record(title, "bookmark", parent, now, link, description,
                                         tags=assigned)["id"]
            if action == "capture" and self.capture_thumbnail is not None:
                bookmark = self._bookmark(focus)
                destination = self.working / focus
                destination.mkdir()
                name = "thumbnail.png"
                with os.fdopen(_open_regular(self.capture_thumbnail), "rb") as incoming:
                    with (destination / name).open("xb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
                bookmark["attachments"] = [{"number": 1, "name": name, "kind": "image"}]
                bookmark["next_attachment"] = 2
        elif action == "attachments-remove":
            bookmark = self._bookmark(request.get("id"))
            if bookmark["kind"] == "folder":
                _fail("Folders cannot have attachments")
            numbers = request.get("numbers")
            if not isinstance(numbers, list) or not numbers or not all(_number(number) for number in numbers):
                _fail("numbers must be a nonempty array of positive attachment identities")
            numbers = set(numbers)
            attachments = {attachment["number"]: attachment for attachment in bookmark["attachments"]}
            unknown = numbers - attachments.keys()
            if unknown:
                _fail(f"Unknown attachment number: {min(unknown)}")
            for number in numbers:
                path = self.working / bookmark["id"] / attachments[number]["name"]
                if path.exists():
                    _remove_tree(path)
            bookmark["attachments"] = [attachment for attachment in bookmark["attachments"]
                                       if attachment["number"] not in numbers]
            bookmark["modified"] = now
            focus = bookmark["id"]
        elif action in {"set", "append-description", "move", "delete", "duplicate", "attachments-clear", "tag-assign", "tag-remove", "tag-clear"}:
            bookmarks = self._bookmarks(request)
            focus = bookmarks[0]["id"]
            if action == "set":
                field = request.get("field")
                if field not in {"title", "link", "description"}:
                    _fail("Only title, link and description may be set")
                value = _text(request.get("value"), field)
                if field == "link" and any(bookmark["kind"] == "folder" for bookmark in bookmarks):
                    _fail("Folders cannot have links")
                for bookmark in bookmarks:
                    if bookmark[field] != value:
                        bookmark[field], bookmark["modified"] = value, now
            elif action == "append-description":
                value = _text(request.get("value"), "description")
                if value:
                    for bookmark in bookmarks:
                        previous = bookmark["description"]
                        separator = "\n" if previous and not previous.endswith("\n") else ""
                        bookmark["description"] = previous + separator + value
                        bookmark["modified"] = now
            elif action == "move":
                parent = self._parent(request.get("parent"))
                roots = self._roots(bookmarks)
                if parent in self._subtree_ids(roots):
                    _fail("Cannot move a folder into itself or its descendants")
                for bookmark in roots:
                    if bookmark["parent"] != parent:
                        bookmark["parent"], bookmark["modified"] = parent, now
                focus = roots[0]["id"]
            elif action == "delete":
                ids = self._subtree_ids(self._roots(bookmarks))
                self.library["bookmarks"] = [bookmark for bookmark in self.library["bookmarks"] if bookmark["id"] not in ids]
                for identifier in ids:
                    path = self.working / identifier
                    if path.exists():
                        _remove_tree(path)
                focus = None
            elif action == "duplicate":
                parent = self._parent(request.get("parent"))
                roots = self._roots(bookmarks)
                root_ids = {record["id"] for record in roots}
                selected = self._subtree_ids(roots)
                originals = [record for record in self.library["bookmarks"] if record["id"] in selected]
                remapped = {record["id"]: uuid.uuid4().hex for record in originals}
                names = {record["title"] for record in self.library["bookmarks"]
                         if record["kind"] == "folder" and record["parent"] == parent}
                for bookmark in originals:
                    clone = copy.deepcopy(bookmark)
                    clone.update(id=remapped[bookmark["id"]], created=now, modified=now,
                                 parent=parent if bookmark["id"] in root_ids else remapped[bookmark["parent"]])
                    if bookmark["id"] in root_ids and bookmark["kind"] == "folder":
                        title, counter = bookmark["title"], 1
                        while clone["title"] in names:
                            suffix = " (copy)" if counter == 1 else f" (copy {counter})"
                            clone["title"] = title + suffix
                            counter += 1
                        names.add(clone["title"])
                    if bookmark["kind"] == "bookmark":
                        _copy_tree(self.working / bookmark["id"], self.working / clone["id"])
                    self.library["bookmarks"].append(clone)
                focus = remapped[roots[0]["id"]]
            elif action == "attachments-clear":
                if any(bookmark["kind"] == "folder" for bookmark in bookmarks):
                    _fail("Folders cannot have attachments")
                for bookmark in bookmarks:
                    path = self.working / bookmark["id"]
                    if path.exists():
                        _remove_tree(path)
                    if bookmark["attachments"]:
                        bookmark["attachments"], bookmark["modified"] = [], now
            elif action == "tag-clear":
                for bookmark in bookmarks:
                    if bookmark["tags"]:
                        bookmark["tags"], bookmark["modified"] = [], now
            else:
                tag = self._tag(request.get("tag"))["id"]
                for bookmark in bookmarks:
                    if action == "tag-assign" and tag not in bookmark["tags"]:
                        bookmark["tags"].append(tag)
                        bookmark["modified"] = now
                    elif action == "tag-remove" and tag in bookmark["tags"]:
                        bookmark["tags"].remove(tag)
                        bookmark["modified"] = now
        elif action == "tag-add":
            name = _text(request.get("name"), "tag name").strip()
            if not name:
                _fail("Tag name must not be empty")
            self.library["tags"].append({"id": uuid.uuid4().hex, "name": name,
                                        "key": self._shortcut(name, request.get("key")),
                                        "color": self._color(name, request.get("color"))})
        elif action == "tag-edit":
            tag = self._tag(request.get("id"))
            name = _text(request.get("name", tag["name"]), "tag name").strip()
            if not name:
                _fail("Tag name must not be empty")
            tag.update(name=name, key=self._shortcut(name, request.get("key", tag["key"]), tag["id"]),
                       color=self._color(name, request.get("color", tag["color"]), tag["id"]))
        elif action == "tag-delete":
            tag = self._tag(request.get("id"))
            self.library["tags"].remove(tag)
            for bookmark in self.library["bookmarks"]:
                if tag["id"] in bookmark["tags"]:
                    bookmark["tags"].remove(tag["id"])
                    bookmark["modified"] = now
        else:
            _fail(f"Unknown action: {action}")
        return focus

    def mutate(self, request):
        if self.state["pending"] is not None:
            _fail("Finish the active attachment edit session before changing the library")
        before = self._snapshot()
        working_id = None
        original = copy.deepcopy(self.library)
        metadata_only = request["action"] not in {"capture", "import", "delete", "duplicate", "attachments-clear", "attachments-remove"}
        try:
            working_id = self._snapshot(source=self._snapshot_path(before) / "attachments", immutable=True)
            self.working = self._snapshot_path(working_id) / "attachments"
            focus = self._mutate(request)
            _validate_library(self.library)
            if self.library == original and (metadata_only or self._equal_snapshot(before, self.library, self.working)):
                return focus
            if not metadata_only:
                # Mutators only add/remove entire files, never modify saved bytes.
                # Freeze newly imported/duplicated content before publication.
                frozen = self._snapshot(source=self.working)
                _remove_tree(self._snapshot_path(working_id))
                working_id = frozen
            else:
                _atomic(self._snapshot_path(working_id) / "library.json", _json_bytes(self.library))
            state = copy.deepcopy(self.state)
            state["undo"].append({"before": before, "after": working_id})
            state["redo"] = []
            self._publish(working_id, state, metadata_only=metadata_only)
            before = working_id = None
            return focus
        except BaseException:
            self.library = original
            raise
        finally:
            # A journal owns its snapshots until recovery has completed.
            if not self.journal_path.exists():
                for identifier in (before, working_id):
                    if identifier is not None:
                        _remove_tree(self._snapshot_path(identifier))

    def _session(self, request):
        session = request.get("session", os.environ.get("BOOKMARKS_SESSION"))
        if not isinstance(session, str) or not session or "\x00" in session:
            _fail("An attachment edit requires a nonempty session token")
        return session

    def begin(self, request):
        session = self._session(request)
        identifier = _identifier(request.get("id"))
        if self._bookmark(identifier)["kind"] == "folder":
            _fail("Folders cannot have attachments")
        pending = self.state["pending"]
        if pending is not None:
            if pending["session"] == session and pending["id"] == identifier:
                return identifier
            owner = pending["session"]
            if not _session_alive(owner):
                self.end({"id": pending["id"], "session": owner})
            else:
                _fail("Attachments are already being edited by another session")
        path = self.attachments / identifier
        path.mkdir(exist_ok=True)
        identities = {}
        for child in path.iterdir():
            _name(child.name)
            info = child.stat()
            identities[child.name] = {"device": info.st_dev, "inode": info.st_ino, "digest": _digest(child)}
        before = self._snapshot()
        self.state["pending"] = {"id": identifier, "session": session, "before": before, "identities": identities}
        self._save_history()
        return identifier

    def _reconcile(self, bookmark, pending):
        path = self.attachments / bookmark["id"]
        _reject_link(path)
        path.mkdir(exist_ok=True)
        _safe_tree(path)
        children = sorted(path.iterdir(), key=lambda child: child.name)
        old = {attachment["name"]: attachment for attachment in bookmark["attachments"]}
        identities = pending["identities"]
        facts = {}
        for child in children:
            _name(child.name)
            info = child.stat()
            facts[child.name] = {"device": info.st_dev, "inode": info.st_ino, "digest": _digest(child)}
        matched, used = {}, set()
        # Match all identities before falling back to names. This preserves numbers
        # across swaps as well as rename + replacement of the old filename.
        for criterion in ("inode", "digest", "name"):
            for child in children:
                if child.name in matched:
                    continue
                for name, attachment in old.items():
                    if name in used:
                        continue
                    previous = identities.get(name)
                    fact = facts[child.name]
                    same = criterion == "name" and name == child.name
                    if previous and criterion == "inode":
                        same = (previous.get("device"), previous.get("inode")) == (fact["device"], fact["inode"])
                    elif previous and criterion == "digest":
                        same = previous.get("digest") == fact["digest"]
                    if same:
                        matched[child.name] = attachment["number"]
                        used.add(name)
                        break
        result = []
        for child in children:
            number = matched.get(child.name)
            if number is None:
                number = bookmark["next_attachment"]
                bookmark["next_attachment"] += 1
            result.append({"number": number, "name": child.name, "kind": _kind(child)})
        bookmark["attachments"] = sorted(result, key=lambda item: item["number"])

    def end(self, request):
        session = self._session(request)
        pending = self.state["pending"]
        if pending is None:
            # Idempotent close allows both modal close and the launcher's EXIT trap.
            if request.get("id") is not None:
                self._bookmark(request["id"])
            return request.get("id")
        if pending["session"] != session or request.get("id", pending["id"]) != pending["id"]:
            _fail("Attachment edit session is owned by another session")
        bookmark = self._bookmark(pending["id"])
        original = copy.deepcopy(self.library)
        self._reconcile(bookmark, pending)
        before = pending["before"]
        state = copy.deepcopy(self.state)
        state["pending"] = None
        if self._equal_snapshot(before, self.library, self.attachments):
            self.state = state
            self._save_history()
            _remove_tree(self._snapshot_path(before))
            return bookmark["id"]
        bookmark["modified"] = time.time()
        _validate_library(self.library)
        after = self._snapshot()
        state["undo"].append({"before": before, "after": after})
        state["redo"] = []
        try:
            self._publish(after, state)
        except BaseException:
            self.library = original
            raise
        return bookmark["id"]

    def travel(self, action):
        if self.state["pending"] is not None:
            _fail("Finish the active attachment edit session before undo/redo")
        source, destination = ("undo", "redo") if action == "undo" else ("redo", "undo")
        if not self.state[source]:
            return None
        state = copy.deepcopy(self.state)
        entry = state[source].pop()
        state[destination].append(entry)
        self._publish(entry["before" if action == "undo" else "after"], state)
        return None

    def enriched(self):
        tags = {tag["id"]: tag for tag in self.library["tags"]}
        lookup = {record["id"]: record for record in self.library["bookmarks"]}
        paths, breadcrumbs, counts = {None: self.view}, {None: ""}, {}
        for bookmark in self.library["bookmarks"]:
            counts[bookmark["parent"]] = counts.get(bookmark["parent"], 0) + 1
            trail, identifier = [], bookmark["id"]
            while identifier not in paths:
                trail.append(lookup[identifier])
                identifier = lookup[identifier]["parent"]
            for item in reversed(trail):
                parent = item["parent"]
                paths[item["id"]] = paths[parent] / _view_name(item)
                breadcrumbs[item["id"]] = breadcrumbs[parent] + _display(item["title"]) + "/"
        records = []
        for bookmark in self.library["bookmarks"]:
            record = copy.deepcopy(bookmark)
            record["title"] = _display(record["title"])
            manual = set(bookmark["tags"])
            inherited = self._parent_tags(bookmark["parent"], lookup=lookup)
            record["tags"] = _display_tags(tags[identifier] for identifier in manual | inherited)
            for tag in record["tags"]:
                tag["manual"] = tag["id"] in manual
                if tag["id"] in inherited:
                    tag["inherited"] = True
            record["view"] = _view_name(bookmark)
            record["view_path"] = str(paths[bookmark["id"]])
            # Human-readable containing folder path; empty for root entries.
            record["folder_path"] = breadcrumbs[bookmark["parent"]]
            if bookmark["kind"] == "folder":
                record["inherit_tags"] = bookmark["inherit_tags"]
                record["child_count"] = counts.get(bookmark["id"], 0)
            record["attachment_dir"] = str(self.attachments / bookmark["id"])
            record["attachments"] = [
                attachment for attachment in record["attachments"]
                if _attachment_visible(attachment["name"], attachment["kind"] == "directory")
            ]
            record["attachments"].sort(key=lambda attachment: (attachment["kind"] != "image", attachment["number"]))
            for display_number, attachment in enumerate(record["attachments"], 1):
                attachment["display_number"] = display_number
                attachment["path"] = str(self.attachments / bookmark["id"] / attachment["name"])
            records.append(record)
        return records

    def project(self, records):
        _reject_link(self.view)
        self.view.mkdir(parents=True, exist_ok=True)
        _safe_tree(self.view)
        # A watcher can expose a new pathname before the request's stdout reaches
        # Lua. Publish its display metadata first, including folder descriptors.
        fields = ("id", "kind", "title", "link", "tags", "child_count", "inherit_tags")
        display = {record["view_path"]: {key: record[key] for key in fields if key in record}
                   for record in records}
        index_content = _json_bytes(display)
        _reject_link(self.render_index)
        if not self.render_index.exists() or self.render_index.read_bytes() != index_content:
            _atomic(self.render_index, index_content)
        desired = {Path(record["view_path"]) for record in records}
        # The sibling staging directory shares the runtime filesystem without
        # exposing incomplete writes to Yazi's watcher (even with hidden files).
        with tempfile.TemporaryDirectory(prefix=".byazi-project-", dir=self.view.parent) as staging:
            # Keep existing directory inodes so native navigation stays stable.
            for record in sorted(records, key=lambda item: len(Path(item["view_path"]).parts)):
                path = Path(record["view_path"])
                if record["kind"] == "folder":
                    path.mkdir(exist_ok=True)
                else:
                    content = _json_bytes(record)
                    if path.exists() and path.read_bytes() == content:
                        continue
                    _atomic(path, content, staging=staging)
                    os.utime(path, (record["modified"], record["modified"]))
        for directory, folders, files in os.walk(self.view, topdown=False):
            for name in files:
                path = Path(directory) / name
                if name.endswith(".bookmark") and path not in desired:
                    path.unlink()
            for name in folders:
                path = Path(directory) / name
                if path not in desired and re.search(r"--[A-Za-z0-9_-]{1,128}\Z", name):
                    _remove_tree(path)

    def response(self, focus=None, view_filter="", view_parent=None):
        records = self.enriched()
        if view_parent is not None and not any(
                record["id"] == view_parent and record["kind"] == "folder" for record in records):
            view_parent = None
        sensitive = any(char.isupper() for char in view_filter)
        query = view_filter if sensitive else view_filter.casefold()
        hidden = [record for record in records if record["parent"] == view_parent
                  and query not in (record["title"] if sensitive else record["title"].casefold())]
        hidden_ids = self._subtree_ids(hidden)
        visible = [record for record in records if record["id"] not in hidden_ids]
        self.project(visible)
        return {"tags": _display_tags(self.library["tags"]),
                "bookmarks": records, "focus": focus,
                "visible": [record["id"] for record in visible], "view_filter": view_filter,
                "view_dir": str(self.view), "render_index": str(self.render_index),
                "view_parent": view_parent, "data_dir": str(self.root),
                "can_undo": bool(self.state["undo"]), "can_redo": bool(self.state["redo"])}

    def jump(self, query):
        query = _text(query, "query")
        terms = query.casefold().split()
        now = max(0, time.time())
        candidates = self.recent["opened"].keys() | self.recent["interactions"].keys()
        ranked = []
        for record in self.enriched():
            if record["id"] not in candidates:
                continue
            haystack = "\n".join(record[field] for field in ("title", "link", "folder_path")).casefold()
            scores = [_fuzzy(term, haystack) for term in terms]
            if any(score is None for score in scores):
                continue
            direct = all(term in haystack for term in terms)
            frequency = self._interaction_score(self.recent["interactions"].get(record["id"]), now)
            key = (not direct, sum(scores), -frequency, self._recent_key(record))
            ranked.append((key, record))
        ranked.sort(key=lambda item: item[0])
        return {"mode": "jump", "tags": [], "results": [item[1] for item in ranked],
                "tag_keys": [], "text": query}

    def search(self, query, include_attachments=False):
        query = _text(query, "query")
        if not isinstance(include_attachments, bool):
            _fail("include_attachments must be a boolean")
        tokens = query.split()
        by_key = {tag["key"]: tag for tag in self.library["tags"]}
        selected = []
        while tokens and tokens[0] in by_key:
            key = tokens.pop(0)
            if key not in selected:
                selected.append(key)
        text = " ".join(tokens)
        required = {by_key[key]["id"] for key in selected}
        records = [record for record in self.enriched() if required.issubset({tag["id"] for tag in record["tags"]})]
        records.sort(key=self._recent_key)
        definitions = _display_tags(self.library["tags"])

        def response(mode, matches):
            available = {tag["id"] for record in matches for tag in record["tags"]} - required
            tags = definitions if not query.strip() else [tag for tag in definitions if tag["id"] in available]
            return {"mode": mode, "tags": tags, "results": matches, "tag_keys": selected, "text": text,
                    "definitions": definitions}

        if not text:
            return response("tags" if not query.strip() else "direct", records)
        terms = text.casefold().split()
        haystacks = {}
        for record in records:
            fields = [record[field] for field in ("title", "link", "description")]
            if include_attachments:
                for attachment in record["attachments"]:
                    fields.append(attachment["name"])
                    if attachment["kind"] == "directory":
                        with _entry(attachment["path"], directory=True) as entry:
                            fields.extend(_search_attachment_paths(entry, attachment["name"]))
            haystacks[record["id"]] = "\n".join(fields).casefold()
        direct = [record for record in records if all(term in haystacks[record["id"]] for term in terms)]
        if direct:
            return response("direct", direct)
        ranked = []
        for record in records:
            scores = [_fuzzy(term, haystacks[record["id"]]) for term in terms]
            if all(score is not None for score in scores):
                ranked.append((sum(scores), self._recent_key(record), record))
        ranked.sort(key=lambda item: item[:2])
        return response("fuzzy", [item[2] for item in ranked])


def _fuzzy(needle, haystack):
    """Deterministic subsequence cost: prefer compact, early matches."""
    position, first, previous, gaps = 0, None, -1, 0
    for char in needle:
        found = haystack.find(char, position)
        if found < 0:
            return None
        if first is None:
            first = found
        elif found > previous + 1:
            gaps += found - previous - 1
        previous, position = found, found + 1
    return gaps * 4 + (first or 0)


@contextmanager
def _capture_request(request):
    if request["action"] != "capture":
        yield None
        return
    link = _text(request.get("link"), "link")
    description = request.get("fetch_description", True)
    thumbnail = request.get("fetch_thumbnail", True)
    if not isinstance(description, bool) or not isinstance(thumbnail, bool):
        _fail("fetch_description and fetch_thumbnail must be booleans")
    from .capture import CaptureError, fetch_page

    # Network and decoding happen before acquiring the library lock. Temporary
    # image bytes live outside canonical storage until the transaction commits.
    with tempfile.TemporaryDirectory(prefix="byazi-capture-") as staging:
        try:
            captured = fetch_page(link, Path(staging), description=description, thumbnail=thumbnail)
        except CaptureError as error:
            raise BookmarkError(str(error)) from error
        yield captured


def dispatch(request, data_dir=None, view_dir=None):
    """Execute a request; fetch capture metadata before locking canonical storage.

    Explicit paths override BOOKMARKS_DATA_DIR / BOOKMARKS_VIEW_DIR. Search,
    jump, opened, interacted and export-check return compact results; other actions return state.
    """
    if not isinstance(request, dict) or not isinstance(request.get("action"), str):
        _fail("Request must be an object with an action string")
    root = (data_dir or os.environ.get("BOOKMARKS_DATA_DIR") or os.environ.get("BYAZI_DATA_DIR")
            or user_data_path("byazi", appauthor=False))
    view = view_dir or os.environ.get("BOOKMARKS_VIEW_DIR") or (Path(root) / ".view")
    with _capture_request(request) as captured, Library(root, view) as library:
        action, focus = request["action"], None
        if action == "opened":
            return library.opened(request.get("id"))
        if action == "interacted":
            return library.interacted(request.get("ids"))
        if action == "jump":
            return library.jump(request.get("query", ""))
        pending = library.state["pending"]
        if pending is not None and not _session_alive(pending["session"]):
            library.end({"id": pending["id"], "session": pending["session"]})
        if captured is not None:
            library.capture_thumbnail = captured["thumbnail"]
            request = dict(request, title=captured["title"], link=captured["link"],
                           description=captured["description"])
        if action == "search":
            return library.search(request.get("query", ""), request.get("include_attachments", False))
        if action == "export-check":
            destination = library.export_target(request)
            return {"path": str(destination), "exists": destination.exists()}
        report = None
        view_filter = _text(request.get("view_filter", ""), "view_filter")
        view_parent = request.get("view_parent")
        if view_parent is not None:
            _identifier(view_parent)
        if action == "state":
            pass
        elif action == "import":
            focus, report = library.import_file(request)
        elif action == "export":
            report = library.export_file(request)
        elif action == "attachments-begin":
            focus = library.begin(request)
        elif action == "attachments-end":
            focus = library.end(request)
        elif action == "session-end":
            session = library._session(request)
            pending = library.state["pending"]
            if pending is not None and pending["session"] == session:
                focus = library.end({"id": pending["id"], "session": session})
        elif action in {"undo", "redo"}:
            focus = library.travel(action)
        else:
            focus = library.mutate(request)
        result = library.response(focus, view_filter, view_parent)
        if captured is not None:
            result["warnings"] = captured["warnings"]
        if report is not None:
            result["report"] = report
            verb = "Imported" if action == "import" else "Exported"
            destination = (report.get("folder", "tag definitions" if report.get("tags_added") else "no new entries")
                           if action == "import" else report["path"])
            result["message"] = _transfer_message(verb, report, destination)
        return result


def _colored_key(tag, style):
    color = tag["color"]
    if not isinstance(color, str) or not COLOR_RE.fullmatch(color):
        _fail("Invalid display color")
    red, green, blue = (int(color[offset:offset + 2], 16) for offset in (1, 3, 5))
    if style == "with_bg":
        channels = [value / 255 for value in (red, green, blue)]
        luminance = sum(weight * (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
                        for weight, value in zip((0.2126, 0.7152, 0.0722), channels))
        foreground = 0 if (luminance + 0.05) / 0.05 >= 1.05 / (luminance + 0.05) else 255
        # Reverse video keeps the fill when Television overrides the selected row's background.
        return (f"\x1b[1;7;38;2;{red};{green};{blue};48;2;{foreground};{foreground};{foreground}m"
                f" {tag['key']} \x1b[0m")
    return f"\x1b[38;2;{red};{green};{blue}m{tag['key']}\x1b[0m"


def search_lines(result, style="no_bg"):
    """Return CLI search rows with stable ids and validated ANSI tag styles."""
    if style not in ("with_bg", "no_bg"):
        _fail("Search tag style must be with_bg or no_bg")
    rows = [f"tag\t{tag['id']}\t{_colored_key(tag, style)}  {_display(tag['name'])}" for tag in result["tags"]]
    rows.extend(f"bookmark\t{record['id']}\t"
                + (" ".join(_colored_key(tag, style) for tag in record["tags"]) + "  " if record["tags"] else "")
                + _display(record["title"]) for record in result["results"])
    return "\n".join(rows)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) == 2 and argv[0] == "request":
            result = dispatch(json.loads(argv[1]))
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        elif argv and argv[0] in {"import", "export"}:
            parser = argparse.ArgumentParser(prog="byazi", description="Transfer a portable bookmark library")
            parser.add_argument("action", choices=("import", "export"))
            parser.add_argument("path")
            parser.add_argument("--with-attachments", action="store_true")
            parser.add_argument("--force", action="store_true")
            options = parser.parse_args(argv)
            if options.action == "import" and (options.with_attachments or options.force):
                parser.error("--with-attachments and --force are export options")
            result = dispatch({"action": options.action, "path": options.path,
                               "format": "archive" if options.with_attachments else "html",
                               "overwrite": options.force})
            print(result["message"])
            report = result["report"]
            for warning in report.get("warnings", []):
                print("  " + _display(warning))
            for skipped in report.get("skipped", []):
                print(f"  Skipped {_display(skipped.get('title', ''))}: {_display(skipped['reason'])}")
        elif argv and argv[0] in {"search-lines", "search-all-lines"}:
            result = dispatch({"action": "search", "query": " ".join(argv[1:]),
                               "include_attachments": argv[0] == "search-all-lines"})
            lines = search_lines(result, os.environ.get("BOOKMARKS_TAG_STYLE_SEARCH", "no_bg"))
            if lines:
                print(lines)
        else:
            _fail("Usage: python -m byazi.backend request JSON | search-lines|search-all-lines QUERY | import FILE | export FILE [--with-attachments] [--force]")
        return 0
    except (BookmarkError, OSError, ValueError, TypeError, KeyError) as error:
        if argv and argv[0] in {"import", "export"}:
            print("byazi: " + _display(str(error)), file=sys.stderr)
        else:
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
