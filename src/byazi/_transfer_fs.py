"""No-follow handles for transfer payloads on POSIX and Windows.

POSIX traversal stays relative to open directory descriptors. Windows opens
reparse points themselves and denies write/delete sharing while a handle is
held, so an inspected directory cannot be replaced underneath a child open.
This deliberately rejects all reparse tags, not only symbolic links.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import stat


if os.name == "nt":
    import msvcrt
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateFileW
    _create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _create.restype = wintypes.HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = (wintypes.HANDLE,)
    _close.restype = wintypes.BOOL
    _attributes = _kernel.GetFileInformationByHandleEx
    _attributes.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _attributes.restype = wintypes.BOOL
    _type = _kernel.GetFileType
    _type.argtypes = (wintypes.HANDLE,)
    _type.restype = wintypes.DWORD

    class _AttributeTag(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]


def _ordinary(info):
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
        raise ValueError("Attachment is a symlink, reparse point or special file")


class Entry:
    """An owned no-follow handle; keep the parent open until children close."""

    def __init__(self, path, *, parent=None, directory=None, create=False):
        self.path = Path(path) if parent is None else parent.path / path
        self.fd = None
        self.handle = None
        self._ancestors = []
        try:
            if os.name == "nt":
                # Lock every ancestor before using absolute Windows paths. Do not
                # resolve(): that would erase the evidence of a reparse escape.
                if parent is None:
                    self.path = Path(os.path.abspath(self.path))
                    if len(self.path.parts) > 1:
                        self._ancestors.append(Entry(self.path.anchor, directory=True))
                    for component in self.path.parts[1:-1]:
                        self._ancestors.append(Entry(component, parent=self._ancestors[-1],
                                                     directory=True))
                self._open_windows(create)
            else:
                before = None
                if not create:
                    before = os.stat(path, dir_fd=None if parent is None else parent.fd,
                                     follow_symlinks=False)
                    _ordinary(before)
                flags = os.O_NOFOLLOW | os.O_NONBLOCK
                flags |= os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
                if directory:
                    flags |= os.O_DIRECTORY
                self.fd = os.open(path, flags, 0o600,
                                  dir_fd=None if parent is None else parent.fd)
            info = self.stat()
            _ordinary(info)
            if os.name != "nt" and before is not None:
                if (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)) != (
                        before.st_dev, before.st_ino, stat.S_IFMT(before.st_mode)):
                    raise ValueError("Attachment changed while opening")
            self.directory = stat.S_ISDIR(info.st_mode)
            if directory is not None and self.directory != directory:
                raise ValueError("Attachment file/directory type does not match metadata")
        except BaseException:
            self.close()
            raise

    def _open_windows(self, create):
        # FILE_SHARE_READ only: neither writes nor renames can race this handle.
        handle = _create(str(self.path), 0x40000000 if create else 0x80000000, 1,
                         None, 1 if create else 3, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle
        attributes = _AttributeTag()
        if not _attributes(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes.attributes & 0x400 or _type(handle) != 1:
            raise ValueError("Attachment is a symlink, reparse point or special file")
        if not attributes.attributes & 0x10:
            self.fd = msvcrt.open_osfhandle(handle, (os.O_WRONLY if create else os.O_RDONLY) | os.O_BINARY)
            self.handle = None  # The CRT descriptor now owns the native handle.

    def stat(self):
        return os.fstat(self.fd) if self.fd is not None else self.path.lstat()

    def names(self):
        return os.listdir(self.path if os.name == "nt" else self.fd)

    def mkdir(self, name):
        if os.name == "nt":
            (self.path / name).mkdir(mode=0o700)
        else:
            os.mkdir(name, mode=0o700, dir_fd=self.fd)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.handle is not None:
            _close(self.handle)
            self.handle = None
        for ancestor in reversed(self._ancestors):
            ancestor.close()
        self._ancestors.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
