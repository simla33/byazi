"""Installable launcher; Yazi is a runtime dependency, never a modified binary."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from platformdirs import user_cache_path, user_downloads_dir
import psutil

from . import __version__
from .config import (
    TAG_STYLE_DEFAULTS, configured_path, default_yazi_config, library_path, prepare_profile, settings,
)

MIN_YAZI = (26, 9, 1)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Bookmarks and attachments in a dedicated stock-Yazi interface")
    result.add_argument("command", nargs="?", choices=("doctor",), help="check dependencies without opening a library")
    result.add_argument("--version", action="version", version=f"byazi {__version__}")
    result.add_argument("--config", type=Path, help="byazi config.toml (default: platform user config directory)")
    result.add_argument("--data-dir", type=Path, help="portable library directory (overrides BYAZI_DATA_DIR and config)")
    result.add_argument("--yazi-config", type=Path, help="normal Yazi configuration to inherit appearance/preferences from")
    result.add_argument("--no-inherit", action="store_true", help="use stock appearance without reading normal Yazi config")
    result.add_argument("--finder", choices=("auto", "fzf", "television"),
                        help="search backend (default: config, otherwise auto prefers fzf then Television)")
    transfer = result.add_mutually_exclusive_group()
    transfer.add_argument("--import", dest="import_path", type=Path, metavar="FILE", help="import browser HTML or a byazi ZIP")
    transfer.add_argument("--export", dest="export_path", type=Path, metavar="FILE", help="export browser HTML (or ZIP with --with-attachments)")
    result.add_argument("--with-attachments", action="store_true", help="export a lossless ZIP with attachment bytes")
    result.add_argument("--force", action="store_true", help="replace an existing export atomically")
    return result


def executable_version(program: str) -> tuple[int, int, int] | None:
    try:
        result = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", result.stdout)
    return tuple(map(int, match.groups())) if match else None


def resolve_finder(preference: str) -> str:
    choices = ("fzf", "television") if preference == "auto" else (preference,)
    for choice in choices:
        if shutil.which("tv" if choice == "television" else choice):
            return choice
    if preference == "auto":
        raise ValueError("finder: install fzf or Television (tv)")
    executable = "tv" if preference == "television" else preference
    raise ValueError(f"finder: {preference} was selected but {executable} is not installed")


def dependencies(finder: str = "auto") -> list[tuple[bool, str]]:
    checks = []
    versions = {}
    for name in ("yazi", "ya"):
        binary = shutil.which(name)
        versions[name] = executable_version(binary) if binary else None
        version = versions[name]
        valid = version is not None and version >= MIN_YAZI
        checks.append((valid, f"{name}: {'.'.join(map(str, version)) if version else 'not found or version unreadable'}; requires >=26.9.1"))
    if all(versions.values()):
        checks.append((versions["yazi"] == versions["ya"], "yazi and ya must have matching versions"))
    try:
        selected = resolve_finder(finder)
        checks.append((True, f"finder: {selected}"))
    except ValueError as error:
        checks.append((False, str(error)))
    file_tool = os.environ.get("YAZI_FILE_ONE") or shutil.which("file")
    checks.append((bool(file_tool and Path(file_tool).is_file()), "file: required by Yazi (Windows: YAZI_FILE_ONE may point to Git's file.exe)"))
    return checks


def doctor(finder: str = "auto") -> int:
    import shlex
    from .finder import split_windows_command

    checks = dependencies(finder)
    configured_editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if configured_editor is None:
        editor = ["notepad.exe" if sys.platform == "win32" else "nvim"]
    else:
        editor = split_windows_command(configured_editor) if sys.platform == "win32" else shlex.split(configured_editor)
    checks.append((bool(editor and shutil.which(editor[0])), "editor: set VISUAL/EDITOR to an installed editor (default: nvim on Unix, notepad.exe on Windows)"))
    if sys.platform not in ("darwin", "win32"):
        checks.append((shutil.which("xdg-open") is not None, "xdg-open: required for opening bookmark links"))
    for valid, message in checks:
        print(f"{'OK' if valid else 'MISSING'}  {message}")
    if sys.platform == "win32":
        clipboard = bool(shutil.which("powershell"))
        note = "Windows PowerShell: required for native file/image clipboard support"
    elif sys.platform == "darwin":
        clipboard = all(shutil.which(name) for name in ("osascript", "pbpaste"))
        note = "macOS osascript/pbpaste: required for native clipboard support"
    else:
        clipboard = bool((os.environ.get("WAYLAND_DISPLAY") and all(shutil.which(n) for n in ("wl-copy", "wl-paste")))
                         or (os.environ.get("DISPLAY") and shutil.which("xclip")))
        note = "clipboard: needs a Wayland session with wl-clipboard, or X11 with xclip"
    print(f"{'OK' if clipboard else 'MISSING'}  {note}")
    print("Image display depends on your terminal's Yazi-supported image protocol.")
    print("Python runtime dependencies are managed by the byazi package installation.")
    return 0 if all(valid for valid, _ in checks) and clipboard else 1


def transfer(options: argparse.Namespace, data: Path) -> int:
    from .backend import dispatch

    with tempfile.TemporaryDirectory(prefix="byazi-transfer-") as temporary:
        path = options.import_path or options.export_path
        result = dispatch({
            "action": "import" if options.import_path else "export",
            "path": str(path.expanduser().absolute()),
            "format": "archive" if options.with_attachments else "html",
            "overwrite": options.force,
        }, data, Path(temporary) / "view")
    print(result["message"])
    for warning in result["report"].get("warnings", []):
        print("  " + str(warning))
    for skipped in result["report"].get("skipped", []):
        print(f"  Skipped {skipped.get('title', '')}: {skipped['reason']}")
    return 0


def session_environment(session: Path, data: Path, finder: str = "fzf",
                        tag_styles: dict[str, str] | None = None) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update({
        "BOOKMARKS_DATA_DIR": str(data),
        "BOOKMARKS_CWD": str(Path.cwd()),
        "BOOKMARKS_PYTHON": sys.executable,
        "BOOKMARKS_BACKEND": "byazi.backend",
        "BOOKMARKS_FINDER": "byazi.finder",
        "BOOKMARKS_SEARCH_FINDER": finder,
        "BOOKMARKS_RENDERER": "byazi.render",
        "BOOKMARKS_DOWNLOADS": user_downloads_dir(),
        "BOOKMARKS_SESSION": str(session),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "BOOKMARKS_VIEW_DIR": str(session / "view"),
        "BOOKMARKS_INITIAL_STATE": str(session / "initial.json"),
        "YAZI_CONFIG_HOME": str(session / "config"),
        "YAZI_STATE_HOME": str(session / "state"),
        "YAZI_CACHE_HOME": str(user_cache_path("byazi", appauthor=False) / "yazi"),
    })
    for surface, style in (TAG_STYLE_DEFAULTS | (tag_styles or {})).items():
        environment[f"BOOKMARKS_TAG_STYLE_{surface.upper()}"] = style
    # A nested application must not inherit Yazi's process identity or shell level.
    environment.pop("YAZI_ID", None)
    environment.pop("YAZI_LEVEL", None)
    return environment


def run_yazi(data: Path, source_config: Path | None, finder: str = "auto",
             tag_styles: dict[str, str] | None = None) -> int:
    from .backend import dispatch

    missing = [message for valid, message in dependencies(finder) if not valid]
    if missing:
        raise ValueError("\n".join(missing) + "\nRun `byazi doctor` for setup diagnostics.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("The UI needs an interactive terminal. Import/export work without one.")
    session = Path(tempfile.mkdtemp(prefix="byazi-"))
    keep_session = False
    started = False
    child = None
    handlers = {}
    exit_code = 1
    try:
        (session / "owner.json").write_text(json.dumps({
            "pid": os.getpid(), "created": psutil.Process().create_time(),
        }), encoding="utf-8")
        prepare_profile(session / "config", source_config)
        environment = session_environment(session, data, resolve_finder(finder), tag_styles)
        initial = dispatch({"action": "state"}, data, session / "view")
        (session / "initial.json").write_text(json.dumps(initial, ensure_ascii=False), encoding="utf-8")
        started = True
        child = subprocess.Popen([shutil.which("yazi"), str(session / "view")], env=environment)

        def forward(signum, _frame):
            if child.poll() is None:
                child.send_signal(signum if os.name != "nt" else signal.SIGTERM)

        for signum in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if signum is not None:
                handlers[signum] = signal.signal(signum, forward)
        try:
            exit_code = child.wait()
        except KeyboardInterrupt:
            child.terminate()
            child.wait()
            exit_code = 130
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait()
        if started:
            try:
                dispatch({"action": "session-end", "session": str(session)}, data, session / "view")
            except (OSError, ValueError, TypeError, KeyError) as error:
                keep_session = True
                exit_code = 1
                print(f"byazi: attachment reconciliation failed: {error}\nSession retained at {session}; restart byazi to recover.", file=sys.stderr)
        if not keep_session:
            shutil.rmtree(session)
    return exit_code if exit_code >= 0 else 128 - exit_code


def main(argv: list[str] | None = None) -> int:
    arguments = parser()
    options = arguments.parse_args(argv)
    if (options.with_attachments or options.force) and not options.export_path:
        arguments.error("--with-attachments and --force require --export")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if options.command and (options.import_path or options.export_path):
        arguments.error("doctor cannot be combined with import/export")
    try:
        values, config_file = settings(options.config)
        finder = options.finder or values.get("search", {}).get("finder", "auto")
        if options.command == "doctor":
            return doctor(finder)
        data = library_path(options.data_dir, values, config_file)
        if options.import_path or options.export_path:
            return transfer(options, data)
        yazi = values.get("yazi", {})
        source = options.yazi_config.expanduser().resolve() if options.yazi_config else (
            configured_path(yazi["config_dir"], config_file) if yazi.get("config_dir") else default_yazi_config())
        return run_yazi(data, None if options.no_inherit or not yazi.get("inherit", True) else source,
                        finder, values.get("tags"))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"byazi: {error}", file=sys.stderr)
        return 1
