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
INHERITED_TAGS_DEFAULT = "both"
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
                          ("tags", set(TAG_STYLE_DEFAULTS) | {"inherited"}), ("capture", set(CAPTURE_DEFAULTS))):
        table = values.get(name, {})
        if not isinstance(table, dict) or table.keys() - allowed:
            raise ValueError(f"Invalid [{name}] configuration; allowed keys: {', '.join(sorted(allowed))}")
    if "inherit" in values.get("yazi", {}) and not isinstance(values["yazi"]["inherit"], bool):
        raise ValueError("yazi.inherit must be true or false")
    for table, key in (("library", "path"), ("yazi", "config_dir")):
        value = values.get(table, {}).get(key)
        if value is not None and (not isinstance(value, str) or not value or "\0" in value):
            raise ValueError(f"{table}.{key} must be a nonempty path string")
    tags = values.get("tags", {})
    for surface in TAG_STYLE_DEFAULTS:
        if surface in tags and tags[surface] not in ("with_bg", "no_bg"):
            raise ValueError(f"tags.{surface} must be with_bg or no_bg")
    inherited = tags.get("inherited", INHERITED_TAGS_DEFAULT)
    if not isinstance(inherited, str) or inherited not in ("path", "list", "both"):
        raise ValueError("tags.inherited must be path, list, or both")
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


def merge_theme(inherited: dict, local: dict) -> dict:
    """Local fields override recursively; arrays and scalar values replace."""
    merged = deepcopy(inherited)
    for key, value in local.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_theme(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def merge_keymap(bundled: dict, local: dict) -> dict:
    """Compose native scopes without importing the normal manager's commands."""
    merged = deepcopy(bundled)
    for scope, overlay in local.items():
        if not isinstance(overlay, dict):
            raise ValueError(f"Yazi keymap [{scope}] must be a table")
        defaults = bundled.get(scope, {})
        explicit = "keymap" in overlay
        result = {**deepcopy(defaults), **deepcopy(overlay)}
        if explicit:
            parts = [("prepend_keymap", overlay.get("prepend_keymap", [])),
                     ("keymap", overlay["keymap"]),
                     ("append_keymap", overlay.get("append_keymap", []))]
        else:
            parts = [("prepend_keymap", overlay.get("prepend_keymap", []) + defaults.get("prepend_keymap", [])),
                     ("keymap", defaults.get("keymap", [])),
                     ("append_keymap", defaults.get("append_keymap", []) + overlay.get("append_keymap", []))]
        seen = set()
        for name, rules in parts:
            if not isinstance(rules, list):
                raise ValueError(f"Yazi [{scope}].{name} must be an array")
            effective = []
            for rule in rules:
                chord = rule.get("on") if isinstance(rule, dict) else None
                chord = [chord] if isinstance(chord, str) else chord
                if not isinstance(chord, list) or not chord or not all(isinstance(key, str) for key in chord):
                    raise ValueError(f"Yazi [{scope}].{name} binding needs an on key or key sequence")
                identity = tuple(chord)
                if identity not in seen:
                    seen.add(identity)
                    effective.append(deepcopy(rule))
            if effective or name in overlay or name in defaults:
                result[name] = effective
            else:
                result.pop(name, None)
        merged[scope] = result
    return merged


def prepare_profile(destination: Path, source: Path | None, *, overrides: Path | None = None) -> None:
    """Build bookmark-only configuration, leaving both source directories untouched."""
    shutil.copytree(RESOURCES / "profile", destination)
    shutil.copytree(RESOURCES / "plugins", destination / "plugins")
    # Bookmark controls stay isolated. Attachments run a separate, normal Yazi.
    keys = merge_keymap(read_toml(destination / "keymap.toml", required=True),
                        read_toml(overrides / "keymap.toml") if overrides is not None else {})
    manager = keys.pop("mgr")
    rules = manager.get("prepend_keymap", []) + manager.get("keymap", []) + manager.get("append_keymap", [])
    (destination / "bookmark-keymap.json").write_text(
        json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    with (destination / "keymap.toml").open("wb") as stream:
        tomli_w.dump(keys, stream)
    base = read_toml(destination / "yazi.toml", required=True)
    if source is not None:
        inherited = read_toml(source / "yazi.toml")
        base = merge_yazi(inherited, base)
    appearance = read_toml(source / "theme.toml") if source is not None else {}
    if overrides is not None:
        appearance = merge_theme(appearance, read_toml(overrides / "theme.toml"))
    if appearance:
        with (destination / "theme.toml").open("wb") as stream:
            tomli_w.dump(appearance, stream)
        for name in set(appearance.get("flavor", {}).values()):
            if not isinstance(name, str) or not name:
                continue
            if "/" in name or "\\" in name or name in {".", ".."}:
                raise ValueError(f"Invalid Yazi flavor name: {name}")
            candidates = [directory / "flavors" / f"{name}.yazi"
                          for directory in (overrides, source) if directory is not None]
            flavor = next((path for path in candidates if path.is_dir()), None)
            if flavor is None:
                raise ValueError(f"Yazi flavor is missing: {name}.yazi")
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
