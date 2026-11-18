#!/usr/bin/env python3
"""Compose only the visible bookmark image column, never text or terminal escapes.

Internal CLI: python -m byazi.render render '<JSON>'
Request: {width: columns, height: rows, max_width: pixels, max_height: pixels,
          cell_width: optional pixels, cell_height: optional pixels,
          images: [{number: stable_number, path: absolute_path,
                    top: signed_viewport_row, rows: full_block_height}]}
`top` may be negative: crop that many rows from the original image block.
All image blocks share one column; labels are separate native Yazi widgets.
Success: {path: absolute_cached_png_or_null, errors: [{number, error}],
          cell_width: pixels, cell_height: pixels}. A bad individual attachment
is an errors entry, not a failed strip. Failure: {error: message}, exit 1.
The cache is private, bounded, atomic, and outside BOOKMARKS_DATA_DIR.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import warnings

from PIL import Image, ImageOps
from platformdirs import user_cache_path

VERSION = 1
MAX_CACHE_BYTES = 128 * 1024 * 1024
MAX_CACHE_FILES = 256
Image.MAX_IMAGE_PIXELS = 40_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


def integer(value: object, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def cell_size() -> tuple[float, float]:
    """Use the same terminal pixel/cell proportions as Yazi's image adapter."""
    if os.name != "posix":
        return 8.0, 16.0
    import fcntl
    import termios

    try:
        with open("/dev/tty", "rb", buffering=0) as tty:
            rows, cols, width, height = struct.unpack(
                "HHHH", fcntl.ioctl(tty.fileno(), termios.TIOCGWINSZ, b"\0" * 8)
            )
        if rows and cols and width and height:
            return width / cols, height / rows
    except OSError:
        pass
    # Terminals that do not report pixels use a conventional 1:2 cell ratio.
    return 8.0, 16.0


def private_windows_directory(path: Path) -> None:
    """Protect cached pixels with an owner/SYSTEM-only, inheritable DACL."""
    import ctypes
    from ctypes import wintypes

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD,
                        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.DWORD))
    convert.restype = wintypes.BOOL
    apply = security.SetFileSecurityW
    apply.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID)
    apply.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = (wintypes.LPVOID,)
    free.restype = wintypes.LPVOID
    descriptor = wintypes.LPVOID()
    # OW is the object's owner, not the broader authenticated-users group.
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not apply(str(path), 0x80000004, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        free(descriptor)


def cache_directory() -> Path:
    root = user_cache_path("byazi", appauthor=False)
    if not root.is_absolute():
        raise ValueError("Image cache root must be absolute")
    library = os.environ.get("BOOKMARKS_DATA_DIR")
    target = root / "preview-v1"
    if library and target.resolve().is_relative_to(Path(library).resolve()):
        session = os.environ.get("BOOKMARKS_SESSION")
        if not session:
            raise ValueError("No image cache location outside the bookmark library")
        target = Path(session) / "preview-v1"
    if library and target.resolve().is_relative_to(Path(library).resolve()):
        raise ValueError("No image cache location outside the bookmark library")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = target.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
        raise ValueError("Image cache must be a real directory, not a link or reparse point")
    if os.name == "nt":
        private_windows_directory(target)
    else:
        if metadata.st_uid != os.getuid():
            raise ValueError("Image cache must be owned by the current user")
        target.chmod(0o700)
    return target


def prune_cache(directory: Path, keep: Path) -> None:
    entries = []
    for path in directory.glob("*.png"):
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                entries.append((info.st_mtime_ns, info.st_size, path))
        except FileNotFoundError:
            continue
    total = sum(size for _, size, _ in entries)
    count = len(entries)
    for _, size, path in sorted(entries):
        if total <= MAX_CACHE_BYTES and count <= MAX_CACHE_FILES:
            break
        if path == keep:
            continue
        try:
            path.unlink()
            total -= size
            count -= 1
        except FileNotFoundError:
            pass


def source_signature(path: str) -> list[object]:
    try:
        info = os.stat(path, follow_symlinks=False)
        return [path, info.st_mode, info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns]
    except OSError as error:
        return [path, str(error)]


def thumbnail(path: str, width: int, height: int) -> Image.Image:
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("Not a regular image file (links and reparse points are not previewed)")
    # Share storage's native no-follow open; NONBLOCK prevents FIFO races on Unix.
    from .backend import _open_regular
    fd = _open_regular(Path(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Not a regular image file")
        with Image.open(stream) as source:
            source.seek(0)
            # JPEG draft decoding avoids allocating the full-resolution image.
            source.draft("RGB", (width, height))
            image = ImageOps.exif_transpose(source)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            return image.convert("RGBA")


def render(request: object) -> dict[str, object]:
    if not isinstance(request, dict):
        raise ValueError("Renderer request must be an object")
    columns = integer(request.get("width"), "width", 1, 65535)
    rows = integer(request.get("height"), "height", 1, 65535)
    cw, ch = request.get("cell_width"), request.get("cell_height")
    if cw is None and ch is None:
        cw, ch = cell_size()
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or not 0 < value <= 1024 for value in (cw, ch)):
        raise ValueError("Cell dimensions must be finite positive pixel sizes")
    max_width = integer(request.get("max_width", 4096), "max_width", 1, 65535)
    max_height = integer(request.get("max_height", 4096), "max_height", 1, 65535)
    images = request.get("images")
    if not isinstance(images, list):
        raise ValueError("images must be an array")
    width, height = max(1, math.floor(columns * cw)), max(1, math.floor(rows * ch))
    if width > max_width or height > max_height:
        raise ValueError("Preview exceeds Yazi image limits; increase preview.max_width/max_height")
    if width * height > 20_000_000:
        raise ValueError("Visible image strip exceeds the 20-megapixel memory limit")

    blocks, signatures = [], []
    for item in images:
        if not isinstance(item, dict):
            raise ValueError("Each image block must be an object")
        number = integer(item.get("number"), "image number", 1, 2**53 - 1)
        top = integer(item.get("top"), "image top", -2**31, 2**31 - 1)
        block_rows = integer(item.get("rows"), "image rows", 1, 65535)
        path = item.get("path")
        if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
            raise ValueError(f"Image {number} has no valid absolute path")
        if top >= rows or top + block_rows <= 0:
            continue
        blocks.append((number, path, top, block_rows))
        signatures.append(source_signature(path))
    if not blocks:
        return {"path": None, "errors": [], "cell_width": cw, "cell_height": ch}

    directory = cache_directory()
    key = hashlib.sha256(json.dumps(
        [VERSION, width, height, cw, ch, blocks, signatures],
        ensure_ascii=True, separators=(",", ":"),
    ).encode()).hexdigest()
    target = directory / f"{key}.png"
    # Cache successful strips only: failures must be retried if a decoder or
    # temporarily unavailable attachment recovers without a metadata change.
    if target.is_file() and not target.is_symlink() and not getattr(target.lstat(), "st_file_attributes", 0) & 0x400:
        os.utime(target, None)
        return {"path": str(target), "errors": [], "cell_width": cw, "cell_height": ch}

    strip = Image.new("RGBA", (width, height))
    errors = []
    rendered = False
    for number, path, top, block_rows in blocks:
        y0 = math.floor(top * ch)
        y1 = math.floor((top + block_rows) * ch)
        try:
            image = thumbnail(path, width, max(1, y1 - y0))
            x = (width - image.width) // 2
            # Align with the native attachment label even in a one-row pane.
            y = y0
            start, end = max(0, -y), min(image.height, height - y)
            if end > start:
                visible = image.crop((0, start, image.width, end))
                strip.alpha_composite(visible, (x, max(0, y)))
                rendered = True
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError,
                Image.DecompressionBombWarning) as error:
            errors.append({"number": number, "error": str(error) or type(error).__name__})

    result = {"path": None, "errors": errors, "cell_width": cw, "cell_height": ch}
    if rendered:
        # Error strips are ephemeral but use a content-addressed filename too.
        # Include errors so they cannot be mistaken for successful cached strips.
        if errors:
            error_key = hashlib.sha256(json.dumps(errors, sort_keys=True).encode()).hexdigest()[:16]
            target = directory / f"{key}-error-{error_key}.png"
        fd, temporary = tempfile.mkstemp(prefix=".strip-", suffix=".png", dir=directory)
        try:
            with os.fdopen(fd, "wb") as output:
                strip.save(output, "PNG", compress_level=3)
            os.replace(temporary, target)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        result["path"] = str(target)
        prune_cache(directory, target)
    return result


def main() -> int:
    try:
        if len(sys.argv) != 3 or sys.argv[1] != "render":
            raise ValueError("Usage: python -m byazi.render render '<JSON>'")
        result = render(json.loads(sys.argv[2]))
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
        return 0
    except Exception as error:
        print(json.dumps({"error": str(error) or type(error).__name__}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
