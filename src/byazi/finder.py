#!/usr/bin/env python3
"""Local-only bookmark finder and terminal-editor bridge for the Yazi profile."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def backend_command(*arguments: str) -> list[str]:
    return [os.environ.get("BOOKMARKS_PYTHON") or sys.executable, "-m",
            os.environ.get("BOOKMARKS_BACKEND") or "byazi.backend", *arguments]


def reload_command() -> tuple[str, str]:
    """Pin fzf's shell; inherited SHELL may otherwise disagree with quoting."""
    if sys.platform == "win32":
        # Expanding environment variables once avoids interpreting metacharacters
        # (including percent signs) embedded in an interpreter's pathname.
        return ('"%BOOKMARKS_PYTHON%" -m "%BOOKMARKS_BACKEND%" search-lines {q}',
                "cmd.exe /d /v:off /s /c")
    return shlex.join(backend_command("search-lines")) + " {q}", "sh -c"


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


def request(payload: dict) -> dict:
    result = subprocess.run(
        backend_command("request", json.dumps(payload)),
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    try:
        data = json.loads(result.stdout)
    except ValueError as error:
        raise RuntimeError(result.stderr.strip() or "Bookmark storage returned invalid JSON") from error
    if result.returncode:
        raise RuntimeError(data.get("error", result.stderr.strip() or "Bookmark storage failed"))
    return data


def selected_finder() -> str:
    name = os.environ.get("BOOKMARKS_SEARCH_FINDER", "fzf")
    if name not in {"fzf", "television"}:
        raise ValueError("BOOKMARKS_SEARCH_FINDER must be fzf or television")
    return name


@contextmanager
def television_session():
    """Keep user configuration, bindings, channels, and history out of pickers."""
    with tempfile.TemporaryDirectory(prefix="byazi-tv-") as directory:
        root = Path(directory)
        config = root / "config.toml"
        config.write_text("", encoding="utf-8")
        environment = dict(os.environ, TELEVISION_CONFIG=directory, TELEVISION_DATA=directory)
        yield [
            "tv", "--config-file", str(config), "--cable-dir", directory,
            "--no-remote", "--no-preview", "--no-help-panel",
        ], environment


def _terminal_output():
    # Yazi's Command.output() captures stderr even when the Lua caller requests
    # INHERIT. TV draws to stderr, unlike fzf's own controlling-terminal handling.
    return open("CONOUT$" if sys.platform == "win32" else "/dev/tty", "w", encoding="utf-8")


def television_run(command: list[str], environment: dict, rows: str) -> str | None:
    with _terminal_output() as terminal:
        try:
            result = subprocess.run(command, input=rows, text=True, encoding="utf-8",
                                    stdout=subprocess.PIPE, stderr=terminal, env=environment, check=False)
        except FileNotFoundError as error:
            raise RuntimeError("Television is unavailable. Install tv 0.15.9 or newer, or select fzf.") from error
    if result.returncode == 130:
        return None
    if result.returncode:
        raise RuntimeError(
            f"Television exited with status {result.returncode}. "
            "Use tv 0.15.9 or newer, or select fzf."
        )
    # Television also exits successfully on Escape; only a confirmed entry has output.
    return result.stdout.removesuffix("\n").removesuffix("\r") if result.stdout else None


def display_path(path: Path) -> str:
    return "".join(character if character.isprintable() else
                   f"\\x{ord(character):02x}" for character in str(path))


def attachment_paths(directory: str, boundary: str) -> list[Path]:
    root, current = Path(boundary), Path(directory)
    if not root.is_absolute() or not current.is_absolute():
        raise ValueError("Attachment search requires absolute local directory paths")
    root = root.resolve(strict=True)
    current = current.resolve(strict=True)
    if not current.is_relative_to(root) or not current.is_dir():
        raise ValueError("Attachment search must stay inside this bookmark's attachment folder")
    paths = []
    for parent, directories, files in os.walk(current, followlinks=False):
        directories[:] = sorted(name for name in directories if not (Path(parent) / name).is_symlink())
        for name in [*directories, *sorted(files)]:
            path = Path(parent) / name
            if not path.is_symlink() and path.resolve().is_relative_to(root):
                paths.append(path)
    return paths


def find_files(directory: str, boundary: str) -> dict | None:
    name = selected_finder()
    paths = attachment_paths(directory, boundary)
    if not paths:
        return None
    # Stable tokens avoid line/control-character ambiguity in native filenames.
    rows = {f"{index}\t{display_path(path.relative_to(Path(directory).resolve()))}": path
            for index, path in enumerate(paths)}
    source = "\n".join(rows) + "\n"
    if name == "television":
        with television_session() as (command, environment):
            row = television_run([
                *command, "--source-display", "{split:\\t:1..}",
                "--input-header", "Attachments · Enter reveals · Esc cancels",
                "--keybindings", 'enter="select_and_exit";tab="select_next_entry";backtab="select_prev_entry"',
            ], environment, source)
    else:
        environment = dict(os.environ, FZF_DEFAULT_OPTS="")
        environment.pop("FZF_DEFAULT_OPTS_FILE", None)
        result = subprocess.run([
            "fzf", "--layout=reverse", "--border", "--height=85%",
            "--delimiter=\t", "--with-nth=2..", "--prompt=Attachments > ",
        ], input=source, text=True, encoding="utf-8", stdout=subprocess.PIPE,
            env=environment, check=False)
        if result.returncode in (1, 130):
            return None
        if result.returncode:
            raise RuntimeError(f"fzf exited with status {result.returncode}")
        row = result.stdout.removesuffix("\n").removesuffix("\r")
    if row is None or row not in rows:
        return None
    selected = rows[row]
    if not selected.exists() or not selected.resolve().is_relative_to(Path(boundary).resolve(strict=True)):
        raise ValueError("Selected attachment is missing or outside this bookmark's attachment folder")
    return {"path": str(selected)}


def find_television(query: str = "") -> dict | None:
    """Apply tag queries in the backend; TV only refines those ordered results.

    Television 0.15.9 has neither query-driven source reload nor --print-query.
    Ctrl-Q returns to Yazi's query input instead of substituting TV's matcher for
    the backend's tag intersection and direct-before-fuzzy search.
    """
    with television_session() as (command, environment):
        while True:
            result = subprocess.run(
                backend_command("search-lines", query), capture_output=True,
                text=True, encoding="utf-8", check=False,
            )
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or "Bookmark search failed")
            # TV 0.15.9's display-template processor disables ANSI rendering.
            # Feed only labels and retain identities here, including duplicates.
            choices = {}
            for index, row in enumerate(result.stdout.splitlines(), 1):
                fields = row.split("\t", 2)
                if len(fields) != 3:
                    raise RuntimeError("Bookmark search returned an invalid row")
                kind, identifier, label = fields
                while label in choices:
                    label += f" [{index}]"
                choices[label] = (kind, identifier)
            selected = television_run([
                *command, "--ansi", "--no-sort",
                "--input-header", "Refine results · Ctrl-Q: edit tag query · Enter: choose · Esc: cancel",
                "--input-prompt", "Refine > ", "--expect", "ctrl-q",
                "--keybindings", 'enter="select_and_exit";tab="select_next_entry";backtab="select_prev_entry"',
            ], environment, "\n".join(choices) + ("\n" if choices else ""))
            if selected is None:
                return None
            if selected.startswith("ctrl-q\n") or selected not in choices:
                # TV emits the input (without an expect-key prefix) when there
                # are no matches. Both Enter and Ctrl-Q then edit the tag query.
                return {"edit_query": query}
            kind, identifier = choices[selected]
            if kind == "bookmark":
                return {"id": identifier, "query": query}
            if kind != "tag":
                raise RuntimeError("Television returned an unknown bookmark selection")
            tags = request({"action": "state"})["tags"]
            tag = next((tag for tag in tags if tag["id"] == identifier), None)
            if tag:
                query = (query.rstrip() + " " + tag["key"]).strip() + " "


def find(query: str = "") -> dict | None:
    if selected_finder() == "television":
        return find_television(query)
    # fzf quotes the {q} placeholder for the explicitly selected shell.
    reload, shell = reload_command()
    while True:
        rows = subprocess.run(
            backend_command("search-lines", query),
            capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout
        command = [
            "fzf", "--ansi", "--disabled", "--no-sort", "--layout=reverse",
            "--border", "--height=85%", "--delimiter=\t", "--with-nth=3..",
            "--print-query", "--query", query, "--prompt=byazi > ",
            "--header=Tags first · p w title = both tags · direct matches, then fuzzy · Esc cancels",
            "--with-shell", shell, "--bind", "change:reload:" + reload,
        ]
        environment = dict(os.environ, FZF_DEFAULT_OPTS="",
                           BOOKMARKS_PYTHON=backend_command()[0],
                           BOOKMARKS_BACKEND=backend_command()[2])
        environment.pop("FZF_DEFAULT_OPTS_FILE", None)
        result = subprocess.run(command, input=rows, text=True, encoding="utf-8", stdout=subprocess.PIPE,
                                env=environment, check=False)
        if result.returncode in (1, 130):
            return None
        if result.returncode:
            raise RuntimeError(f"fzf exited with status {result.returncode}")
        lines = result.stdout.splitlines()
        if len(lines) < 2:
            return None
        query, row = lines[0], lines[1].split("\t", 2)
        if len(row) < 2:
            return None
        if row[0] == "bookmark":
            return {"id": row[1], "query": query}
        if row[0] == "tag":
            tags = request({"action": "state"})["tags"]
            tag = next((tag for tag in tags if tag["id"] == row[1]), None)
            if tag:
                query = (query.rstrip() + " " + tag["key"]).strip() + " "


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
        action = sys.argv[1] if len(sys.argv) > 1 else "find"
        if action == "find":
            print(json.dumps(find(sys.argv[2] if len(sys.argv) > 2 else ""), ensure_ascii=False))
        elif action == "files":
            print(json.dumps(find_files(sys.argv[2], sys.argv[3]), ensure_ascii=False))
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
        if action in {"find", "files"}:
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
