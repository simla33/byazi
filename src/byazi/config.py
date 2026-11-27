"""Read user preferences without importing normal Yazi's executable setup."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
import tomllib

from platformdirs import user_config_path, user_data_path
import tomli_w

RESOURCES = Path(__file__).parent / "resources"
TAG_STYLE_DEFAULTS = {"preview": "with_bg", "list": "with_bg", "search": "no_bg"}
CAPTURE_DEFAULTS = {"description": True, "thumbnail": True}
MGR_PREFERENCES = {
    "sort_by", "sort_sensitive", "sort_reverse", "sort_dir_first", "sort_translit",
    "scrolloff", "mouse_events",
}
SAFE_SECTIONS = ("preview", "tasks", "input", "confirm", "pick", "which")


def default_yazi_config() -> Path:
    if os.environ.get("YAZI_CONFIG_HOME"):
        return Path(os.environ["YAZI_CONFIG_HOME"]).expanduser().resolve()
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "yazi/config"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "yazi"


def read_toml(path: Path, *, required: bool = False) -> dict:
    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except FileNotFoundError:
        if required:
            raise
        return {}
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"Invalid TOML in {path}: {error}") from error


def settings(config_path: Path | None = None) -> tuple[dict, Path]:
    path = (config_path or user_config_path("byazi", appauthor=False) / "config.toml").expanduser().resolve()
    values = read_toml(path, required=config_path is not None)
    unknown = values.keys() - {"library", "yazi", "tags", "capture"}
    if unknown:
        raise ValueError("Unknown byazi configuration section: " + ", ".join(sorted(unknown)))
    for name, allowed in (("library", {"path"}), ("yazi", {"config_dir", "inherit"}),
                          ("tags", set(TAG_STYLE_DEFAULTS)), ("capture", set(CAPTURE_DEFAULTS))):
        table = values.get(name, {})
        if not isinstance(table, dict) or table.keys() - allowed:
            raise ValueError(f"Invalid [{name}] configuration; allowed keys: {', '.join(sorted(allowed))}")
    if "inherit" in values.get("yazi", {}) and not isinstance(values["yazi"]["inherit"], bool):
        raise ValueError("yazi.inherit must be true or false")
    for table, key in (("library", "path"), ("yazi", "config_dir")):
        value = values.get(table, {}).get(key)
        if value is not None and (not isinstance(value, str) or not value or "\0" in value):
            raise ValueError(f"{table}.{key} must be a nonempty path string")
    for surface, style in values.get("tags", {}).items():
        if style not in ("with_bg", "no_bg"):
            raise ValueError(f"tags.{surface} must be with_bg or no_bg")
    for field, value in values.get("capture", {}).items():
        if not isinstance(value, bool):
            raise ValueError(f"capture.{field} must be true or false")
    return values, path


def configured_path(value: str, config_file: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else config_file.parent / path).resolve()


def library_path(explicit: Path | None, values: dict, config_file: Path) -> Path:
    if explicit is not None:
        return explicit.expanduser().resolve()
    if os.environ.get("BYAZI_DATA_DIR"):
        return Path(os.environ["BYAZI_DATA_DIR"]).expanduser().resolve()
    if values.get("library", {}).get("path"):
        return configured_path(values["library"]["path"], config_file)
    return user_data_path("byazi", appauthor=False).resolve()


def merge_yazi(user: dict, profile: dict) -> dict:
    """Whitelist ordinary preferences; keep storage-sensitive overrides authoritative."""
    merged = deepcopy(profile)
    for key in MGR_PREFERENCES:
        if key in user.get("mgr", {}):
            merged.setdefault("mgr", {})[key] = deepcopy(user["mgr"][key])
    for section in SAFE_SECTIONS:
        if section in user:
            if not isinstance(user[section], dict):
                raise ValueError(f"Yazi [{section}] must be a table")
            merged[section] = {**merged.get(section, {}), **deepcopy(user[section])}
    merged["opener"] = {**deepcopy(user.get("opener", {})), **merged.get("opener", {})}
    opening = deepcopy(user.get("open", {}))
    for key, value in profile.get("open", {}).items():
        opening[key] = deepcopy(value) + opening.get(key, []) if isinstance(value, list) else deepcopy(value)
    merged["open"] = opening
    return merged


def prepare_profile(destination: Path, source: Path | None) -> None:
    """Copy a private session profile; never alter user config or require symlinks."""
    shutil.copytree(RESOURCES / "profile", destination)
    shutil.copytree(RESOURCES / "plugins", destination / "plugins")
    # Bookmark controls stay isolated. Attachments run a separate, normal Yazi.
    keys = read_toml(destination / "keymap.toml", required=True)
    (destination / "bookmark-keymap.json").write_text(
        json.dumps(keys.pop("mgr")["keymap"], ensure_ascii=False), encoding="utf-8")
    with (destination / "keymap.toml").open("wb") as stream:
        tomli_w.dump(keys, stream)
    base = read_toml(destination / "yazi.toml", required=True)
    if source is not None:
        inherited = read_toml(source / "yazi.toml")
        base = merge_yazi(inherited, base)
        theme = source / "theme.toml"
        if theme.is_file():
            # Parse before copying, so invalid user configuration is actionable.
            appearance = read_toml(theme, required=True)
            shutil.copyfile(theme, destination / "theme.toml")
            for name in set(appearance.get("flavor", {}).values()):
                if not isinstance(name, str) or not name:
                    continue
                if "/" in name or "\\" in name or name in {".", ".."}:
                    raise ValueError(f"Invalid Yazi flavor name: {name}")
                flavor = source / "flavors" / f"{name}.yazi"
                if not flavor.is_dir():
                    raise ValueError(f"Yazi flavor is missing: {flavor}")
                shutil.copytree(flavor, destination / "flavors" / flavor.name)
    with (destination / "yazi.toml").open("wb") as stream:
        tomli_w.dump(base, stream)


def prepare_attachment_profile(destination: Path, source: Path) -> None:
    """Keep the normal setup, adding only the attachment view and navigation boundary."""
    if source.is_dir():
        shutil.copytree(source, destination)
    else:
        destination.mkdir(parents=True)
    settings = read_toml(destination / "yazi.toml")
    manager = settings.setdefault("mgr", {})
    ratio = manager.get("ratio", [1, 4, 3])
    manager["ratio"] = [0, ratio[1], ratio[2]]
    with (destination / "yazi.toml").open("wb") as stream:
        tomli_w.dump(settings, stream)
    shutil.copytree(RESOURCES / "plugins/byazi-attachments.yazi",
                    destination / "plugins/byazi-attachments.yazi", dirs_exist_ok=True)
    (destination / "init.lua").write_text(
        'local original = os.getenv("BYAZI_ATTACHMENT_INIT")\n'
        'if original and original ~= "" then dofile(original) end\n'
        'require("byazi-attachments"):setup()\n', encoding="utf-8")
