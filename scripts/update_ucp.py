#!/usr/bin/env python3
"""Review-only ucp vendoring: --check (offline), --latest/--revision SHA --update.

Only source data is downloaded; upstream scripts, tests and Lua are never run.
Metadata stores reversible line edits, not another copy of the plugin. Conflicts
require a maintainer to review/rebase the adaptations; there is no force mode.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

REPOSITORY = "https://github.com/simla33/ucp.yazi"
PLUGIN = Path("src/byazi/resources/plugins/ucp.yazi")
METADATA = Path("vendor/ucp/upstream.json")
MAX_DOWNLOAD = 32 * 1024 * 1024
MAX_SOURCE = 64 * 1024 * 1024


class UpdateError(Exception):
    """Unsafe, incompatible or incomplete update; no automatic resolution."""


def revision(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise UpdateError("revision must be a full lowercase 40-character commit SHA")
    return value


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def serialize(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def edits(before: bytes, after: bytes) -> list[dict]:
    a, b = before.decode("utf-8").splitlines(keepends=True), after.decode("utf-8").splitlines(keepends=True)
    return [{"start": i, "before": a[i:j], "after": b[k:l]}
            for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
            if tag != "equal"]


def make_metadata(base: dict[str, bytes], local: dict[str, bytes], sha: str) -> dict:
    """Build reviewed metadata from immutable upstream and the adapted tree.

    Used initially and by maintainers after a manual conflict resolution. Never
    invoked to bless unexplained local modifications by the update command.
    """
    if not {"main.lua", "LICENSE", "README.md"} <= base.keys() or not base.keys() <= local.keys():
        raise UpdateError("missing required upstream or adapted files")
    if base["LICENSE"] != local["LICENSE"]:
        raise UpdateError("upstream license must be preserved verbatim")
    return {"schema": 1, "repository": REPOSITORY, "revision": revision(sha),
            "files": {name: {"upstream_sha256": digest(base[name]) if name in base else None,
                             "adapted_sha256": digest(data),
                             "edits": edits(base[name], data) if name in base else []}
                      for name, data in sorted(local.items())}}


def safe_name(name: str) -> None:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".", ".."}:
        raise UpdateError(f"unsupported plugin filename: {name!r}")


def read_local(root: Path) -> dict[str, bytes]:
    folder = root / PLUGIN
    if folder.is_symlink() or not folder.is_dir():
        raise UpdateError("plugin must be a real directory")
    result = {}
    for path in sorted(folder.iterdir()):
        safe_name(path.name)
        if path.is_symlink() or not path.is_file():
            raise UpdateError(f"plugin contains a non-regular file: {path.name}")
        result[path.name] = path.read_bytes()
    return result


def restore_base(metadata: dict, local: dict[str, bytes]) -> dict[str, bytes]:
    if metadata.get("schema") != 1 or metadata.get("repository") != REPOSITORY:
        raise UpdateError("unsupported upstream metadata")
    revision(metadata["revision"])
    records = metadata["files"]
    if set(records) != set(local):
        raise UpdateError("plugin file set changed locally; review adaptations first")
    base = {}
    for name, record in records.items():
        safe_name(name)
        data = local[name]
        if digest(data) != record["adapted_sha256"]:
            raise UpdateError(f"local plugin changed: {name}; review adaptations first")
        if record["upstream_sha256"] is None:
            if record["edits"]:
                raise UpdateError("local-only files cannot have upstream edits")
            continue
        lines = data.decode("utf-8").splitlines(keepends=True)
        previous_end = 0
        for edit in record["edits"]:
            start, before, after = edit["start"], edit["before"], edit["after"]
            if (type(start) is not int or start < previous_end
                    or not isinstance(before, list) or not isinstance(after, list)
                    or not all(isinstance(line, str) for line in before + after)):
                raise UpdateError(f"invalid reversible edit in {name}")
            # Earlier edits are already reversed into base coordinates.
            at = start
            if at < 0 or at > len(lines) or lines[at:at + len(after)] != after:
                raise UpdateError(f"adaptation cannot be reversed: {name}")
            lines[at:at + len(after)] = before
            previous_end = start + len(before)
        restored = "".join(lines).encode("utf-8")
        if digest(restored) != record["upstream_sha256"]:
            raise UpdateError(f"upstream reconstruction hash mismatch: {name}")
        base[name] = restored
    if not {"main.lua", "LICENSE", "README.md"} <= base.keys() or local["LICENSE"] != base["LICENSE"]:
        raise UpdateError("required files or preserved license missing")
    return base


def merge_file(name: str, base: bytes, local: bytes, incoming: bytes) -> bytes:
    if incoming == base:
        return local
    if local == base or local == incoming:
        return incoming
    ours, theirs = edits(base, local), edits(base, incoming)
    for left in ours:
        for right in theirs:
            # Touching boundaries are intentionally conflicts, including two
            # insertions at the same point: do not guess ordering or semantics.
            if max(left["start"], right["start"]) <= min(
                    left["start"] + len(left["before"]), right["start"] + len(right["before"])):
                raise UpdateError(f"upstream conflicts with local adaptations: {name}")
    lines = base.decode("utf-8").splitlines(keepends=True)
    for edit in sorted(ours + theirs, key=lambda item: item["start"], reverse=True):
        at = edit["start"]
        lines[at:at + len(edit["before"])] = edit["after"]
    return "".join(lines).encode("utf-8")


def adapt(base: dict[str, bytes], local: dict[str, bytes], incoming: dict[str, bytes]) -> dict[str, bytes]:
    if set(incoming) != set(base):
        raise UpdateError("upstream plugin file set changed (addition/deletion); manual review required")
    if incoming["LICENSE"] != base["LICENSE"]:
        raise UpdateError("upstream license changed; manual legal/provenance review required")
    result = dict(local)
    for name in sorted(base):
        result[name] = merge_file(name, base[name], local[name], incoming[name])
    return result


def fetch(url: str) -> bytes:
    headers = {"User-Agent": "byazi-ucp-review-updater", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if url.startswith("https://api.github.com/") and token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise UpdateError("upstream download exceeds size limit")
    return data


def latest_revision() -> str:
    return revision(json.loads(fetch("https://api.github.com/repos/simla33/ucp.yazi/commits/HEAD"))["sha"])


def unpack_source(data: bytes, sha: str) -> dict[str, bytes]:
    prefix = f"ucp.yazi-{revision(sha)}"
    result, seen, total = {}, set(), 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for index, member in enumerate(archive):
            path = PurePosixPath(member.name)
            if (index >= 4096 or member.name.startswith("/") or "\\" in member.name
                    or ".." in path.parts or not path.parts or path.parts[0] != prefix
                    or path.as_posix() in seen or not (member.isfile() or member.isdir())):
                raise UpdateError(f"unsafe upstream archive member: {member.name}")
            seen.add(path.as_posix())
            total += member.size
            if member.size < 0 or total > MAX_SOURCE:
                raise UpdateError("expanded upstream archive exceeds size limit")
            if member.isfile() and len(path.parts) != 2 and path.suffix == ".lua":
                raise UpdateError("nested upstream Lua modules require manual review")
            if member.isfile() and len(path.parts) == 2:
                name = path.parts[1]
                if name in {"LICENSE", "README.md"} or name.endswith(".lua"):
                    safe_name(name)
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise UpdateError(f"unreadable upstream file: {name}")
                    result[name] = stream.read()
    if not {"main.lua", "LICENSE", "README.md"} <= result.keys():
        raise UpdateError("upstream archive lacks required files")
    return result


def require_descendant(before: str, after: str) -> None:
    comparison = json.loads(fetch(
        f"https://api.github.com/repos/simla33/ucp.yazi/compare/{revision(before)}...{revision(after)}"))
    if (comparison.get("status") != "ahead"
            or comparison.get("merge_base_commit", {}).get("sha") != before):
        raise UpdateError(f"upstream target is {comparison.get('status', 'unverified')}, not a descendant of the pin; refusing rollback/divergence")


def upstream_source(sha: str) -> dict[str, bytes]:
    return unpack_source(fetch(f"https://codeload.github.com/simla33/ucp.yazi/tar.gz/{revision(sha)}"), sha)


def check_paths(root: Path) -> None:
    for relative in (PLUGIN, METADATA):
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise UpdateError(f"refusing symlink in managed path: {current}")


def install(root: Path, original: dict[str, bytes], old_metadata: bytes,
            updated: dict[str, bytes], metadata: bytes) -> None:
    """Stage everything on the same filesystem; roll back any failed replace.

    Hard termination/power loss during replacement is not a portable filesystem
    transaction. Backups are retained if rollback itself cannot complete.
    """
    stage = Path(tempfile.mkdtemp(prefix=".ucp-update-", dir=root))
    payload, backup = stage / "plugin", stage / "original-plugin"
    moved = installed = metadata_installed = False
    keep = False
    try:
        payload.mkdir()
        for name, data in updated.items():
            (payload / name).write_bytes(data)
        (stage / "metadata").write_bytes(metadata)
        (stage / "original-metadata").write_bytes(old_metadata)
        check_paths(root)
        if read_local(root) != original or (root / METADATA).read_bytes() != old_metadata:
            raise UpdateError("managed files changed during update")
        os.replace(root / PLUGIN, backup)
        moved = True
        os.replace(payload, root / PLUGIN)
        installed = True
        os.replace(stage / "metadata", root / METADATA)
        metadata_installed = True
    except BaseException:
        try:
            if metadata_installed:
                os.replace(stage / "original-metadata", root / METADATA)
            if installed:
                os.replace(root / PLUGIN, payload)
            if moved:
                os.replace(backup, root / PLUGIN)
        except BaseException as rollback_error:
            keep = True
            raise UpdateError(f"rollback failed; originals retained in {stage}: {rollback_error}") from rollback_error
        raise
    finally:
        if not keep:
            shutil.rmtree(stage, ignore_errors=True)


def synchronize(root: Path, sha: str | None = None, *, update: bool = False,
                source: dict[str, bytes] | None = None) -> bool:
    """Return whether candidate differs; offline without a target revision."""
    root = root.resolve()
    lock = root / ".ucp-update.lock"
    try:
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise UpdateError("another updater is running; inspect .ucp-update.lock before retrying") from error
    try:
        os.close(descriptor)
        check_paths(root)
        old_metadata = (root / METADATA).read_bytes()
        metadata = json.loads(old_metadata)
        local = read_local(root)
        base = restore_base(metadata, local)
        if sha is None:
            return False
        revision(sha)
        if sha != metadata["revision"]:
            require_descendant(metadata["revision"], sha)
        incoming = source if source is not None else upstream_source(sha)
        if sha == metadata["revision"]:
            if incoming != base:
                raise UpdateError("pinned commit source differs from recorded hashes")
            return False
        updated = adapt(base, local, incoming)
        new_metadata = make_metadata(incoming, updated, sha)
        if update:
            install(root, local, old_metadata, updated, serialize(new_metadata))
        return True
    finally:
        lock.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--revision", help="immutable full upstream commit SHA")
    target.add_argument("--latest", action="store_true", help="resolve HEAD once, then fetch that full commit")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="validate only; exit 2 if compatible update is available")
    mode.add_argument("--update", action="store_true", help="stage and install compatible source for review")
    args = parser.parse_args(argv)
    try:
        sha = latest_revision() if args.latest else args.revision
        if args.update and sha is None:
            raise UpdateError("--update requires --revision SHA or --latest")
        changed = synchronize(args.root, sha, update=args.update)
        print(f"ucp: {'updated to' if args.update and changed else 'compatible update available at' if changed else 'verified/no changes'}{(' ' + sha) if sha else ''}")
        return 2 if changed and args.check else 0
    except (UpdateError, OSError, ValueError, KeyError, TypeError, tarfile.TarError) as error:
        print(f"ucp update stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
