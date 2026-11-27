#!/usr/bin/env python3
"""Native attachment browser and terminal/editor bridge for the Yazi profile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from .config import prepare_attachment_profile


def split_windows_command(command: str) -> list[str]:
    """Parse the Windows argv quote/backslash rules, without invoking a shell."""
    result, index, length = [], 0, len(command)
    while index < length:
        while index < length and command[index] in " \t":
            index += 1
        if index == length:
            break
        argument, quoted = [], False
        while index < length and (quoted or command[index] not in " \t"):
            slashes = 0
            while index < length and command[index] == "\\":
                slashes += 1
                index += 1
            if index < length and command[index] == '"':
                argument.extend("\\" * (slashes // 2))
                if slashes % 2:
                    argument.append('"')
                elif quoted and index + 1 < length and command[index + 1] == '"':
                    argument.append('"')
                    index += 1
                else:
                    quoted = not quoted
                index += 1
            else:
                argument.extend("\\" * slashes)
                if index < length and (quoted or command[index] not in " \t"):
                    argument.append(command[index])
                    index += 1
        if quoted:
            raise ValueError("EDITOR contains an unmatched quote")
        result.append("".join(argument))
    return result


def browse(directory: str, title: str) -> int:
    """Run inherited Yazi inside one bookmark's attachment view."""
    native = json.loads(os.environ["BOOKMARKS_NATIVE_YAZI"])
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("BOOKMARKS_") and key not in ("YAZI_ID", "YAZI_LEVEL")}
    for key, value in native.items():
        if value is None:
            environment.pop(key, None)
        else:
            environment[key] = value
    source = Path(native["YAZI_CONFIG_HOME"])
    root = str(Path(directory).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="byazi-attachments-") as temporary:
        profile = Path(temporary) / "config"
        prepare_attachment_profile(profile, source)
        environment.update(
            YAZI_CONFIG_HOME=str(profile), BYAZI_ATTACHMENT_ROOT=root, BYAZI_ATTACHMENT_TITLE=title,
            BYAZI_ATTACHMENT_INIT=str(source / "init.lua") if (source / "init.lua").is_file() else "")
        child = subprocess.Popen(["yazi", root], env=environment)
        handlers = {}

        def forward(signum, _frame):
            if child.poll() is None:
                child.send_signal(signum if os.name != "nt" else signal.SIGTERM)

        try:
            # The child owns terminal interrupts, including inherited shell actions.
            handlers[signal.SIGINT] = signal.signal(signal.SIGINT, signal.SIG_IGN)
            for signum in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
                if signum is not None:
                    handlers[signum] = signal.signal(signum, forward)
            code = child.wait()
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            if child.poll() is None:
                child.terminate()
                child.wait()
    return code if code >= 0 else 128 - code


def open_bookmark(path: str) -> None:
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    link = record.get("link", "")
    parsed = urlsplit(link)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or any(ord(c) < 32 for c in link):
        raise ValueError("Bookmark link must be an http(s) URL with a hostname")
    if sys.platform == "win32":
        os.startfile(link)
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", link], check=True)
    if os.environ.get("BOOKMARKS_DATA_DIR"):
        from .backend import dispatch

        dispatch({"action": "opened", "id": record["id"]})


def edit(path: str) -> int:
    configured = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if configured is None:
        editor = ["notepad.exe" if sys.platform == "win32" else "nvim"]
    else:
        editor = split_windows_command(configured) if sys.platform == "win32" else shlex.split(configured)
    if not editor:
        raise ValueError("EDITOR is empty")
    return subprocess.run([*editor, path], check=False).returncode


def filesystem(payload: dict) -> str:
    """Native filesystem boundary for the vendored clipboard plugin on Unix."""
    operation = payload.get("operation")
    if operation == "canonical":
        return str(Path(payload["path"]).resolve(strict=True)) + "\n"
    if operation == "chmod":
        mode = payload["mode"]
        if not isinstance(mode, str) or len(mode) != 4 or any(c not in "01234567" for c in mode):
            raise ValueError("Invalid permission mode")
        os.chmod(payload["path"], int(mode, 8))
        return ""
    if operation == "copy-link":
        os.symlink(os.readlink(payload["source"]), payload["target"])
        return ""
    if operation == "temporary-directory":
        return tempfile.mkdtemp(prefix="ucp-clipboard-") + "\n"
    raise ValueError("Unknown filesystem operation")


def main() -> int:
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else ""
        if action == "browse":
            return browse(sys.argv[2], sys.argv[3])
        elif action == "open":
            open_bookmark(sys.argv[2])
        elif action == "edit":
            return edit(sys.argv[2])
        elif action == "filesystem":
            print(filesystem(json.loads(sys.argv[2])), end="")
        else:
            raise ValueError(f"Unknown action: {action}")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
