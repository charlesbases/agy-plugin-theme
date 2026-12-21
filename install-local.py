#!/usr/bin/env python
"""Prepare a local AGY plugin installation from its repository directory."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

OVERRIDE_KEY = "jetski.developer.customFlagOverrides"
IGNORED_DIRS = {"__pycache__", "node_modules"}
IGNORED_FILES = {".DS_Store", "Thumbs.db", Path(__file__).name}
PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def normalize_path(value: str) -> Path:
    if len(value) >= 3 and value[0] == "/" and value[2] == "/" and value[1].isalpha():
        return Path(f"{value[1].upper()}:{value[2:]}")
    return Path(value)


def default_config_root() -> Path:
    return Path.home() / ".gemini" / "config"


def default_app_storage() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "Antigravity" / "app_storage.json"


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas outside JSON strings."""
    result: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        ch = text[i]
        if in_string:
            result.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            result.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        result.append(ch)
        i += 1

    cleaned = "".join(result)
    out: list[str] = []
    i = 0
    n = len(cleaned)
    in_string = False
    escape = False
    while i < n:
        ch = cleaned[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and cleaned[j].isspace():
                j += 1
            if j < n and cleaned[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def load_manifest(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(strip_jsonc(raw))
    if not isinstance(data, dict):
        raise RuntimeError(f"Plugin manifest must be a JSON object: {path}")
    return data


def resolve_plugin_id(manifest: dict, repo_root: Path) -> str:
    manifest_name = manifest.get("name")
    candidate = manifest_name.strip() if isinstance(manifest_name, str) and manifest_name.strip() else repo_root.name.strip()
    if not candidate or candidate in {".", ".."} or not PLUGIN_ID_RE.fullmatch(candidate):
        raise RuntimeError(f"Invalid plugin ID '{candidate}' resolved from manifest/directory: {repo_root}")
    return candidate


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary_path, path)


def update_app_storage(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    raw_overrides = data.get(OVERRIDE_KEY, "{}")
    try:
        overrides = json.loads(raw_overrides) if isinstance(raw_overrides, str) else dict(raw_overrides)
    except json.JSONDecodeError:
        overrides = {}

    if data.get("enable-developer-mode") == "true" and overrides.get("enable-plugin-themes") is True:
        return

    data["enable-developer-mode"] = "true"
    overrides["enable-plugin-themes"] = True
    data[OVERRIDE_KEY] = json.dumps(overrides, separators=(",", ":"))
    write_json(path, data)


def iter_plugin_entries(source: Path) -> list[Path]:
    entries: list[Path] = []
    for entry in sorted(source.iterdir(), key=lambda item: item.name):
        name = entry.name
        if name.startswith("."):
            continue
        if entry.is_dir():
            if name in IGNORED_DIRS:
                continue
        elif entry.is_file():
            if name in IGNORED_FILES:
                continue
        else:
            continue
        entries.append(entry)
    return entries


def install_plugin_directory(source: Path, destination: Path, plugin_id: str) -> None:
    if os.name != "nt":
        destination.symlink_to(source, target_is_directory=True)
        return

    import _winapi

    # AGY 2.42 discovers the real plugin directory and follows directory junctions inside it.
    with TemporaryDirectory(prefix=f".{plugin_id}-", dir=destination.absolute().parent) as directory:
        staged_plugin = Path(directory) / destination.name
        staged_plugin.mkdir()
        created_junctions: list[Path] = []
        try:
            for entry in iter_plugin_entries(source):
                target = staged_plugin / entry.name
                if entry.is_dir():
                    _winapi.CreateJunction(str(entry), str(target))
                    created_junctions.append(target)
                elif entry.is_file():
                    copyfile(entry, target)
            staged_plugin.rename(destination)
        finally:
            for junction in created_junctions:
                if os.path.lexists(junction):
                    junction.rmdir()


def enable_plugin(config_path: Path, plugin_id: str) -> None:
    data = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    plugins = data.setdefault("plugins", {})
    plugin = plugins.setdefault(plugin_id, {})
    if not isinstance(plugin, dict):
        plugin = {}
        plugins[plugin_id] = plugin
    plugin["enabled"] = True
    write_json(config_path, data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gemini-config-root", type=Path)
    parser.add_argument("--app-storage", type=Path)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent
    manifest_path = repo_root / "plugin.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Plugin manifest not found: {manifest_path}")
    manifest = load_manifest(manifest_path)
    plugin_id = resolve_plugin_id(manifest, repo_root)

    config_root = args.gemini_config_root or normalize_path(
        os.environ.get("GEMINI_CONFIG_ROOT", str(default_config_root()))
    )
    app_storage = args.app_storage or normalize_path(
        os.environ.get("AGY_APP_STORAGE", str(default_app_storage()))
    )
    plugin_dir = config_root / "plugins" / plugin_id
    config_file = config_root / "config.json"

    has_themes = (repo_root / "themes").is_dir()
    if has_themes:
        update_app_storage(app_storage)

    installed_now = False
    if not os.path.lexists(plugin_dir):
        plugin_dir.parent.mkdir(parents=True, exist_ok=True)
        install_plugin_directory(repo_root, plugin_dir, plugin_id)
        installed_now = True

    enable_plugin(config_file, plugin_id)

    display_name = manifest.get("displayName") or manifest.get("name") or plugin_id
    print(f"Plugin ID: {plugin_id}")
    print(f"Plugin path: {plugin_dir} ({'installed' if installed_now else 'already exists'})")
    print(f"Plugin config: {config_file}")
    if has_themes:
        print(f"AGY app storage: {app_storage}")
    if (repo_root / "hooks.json").is_file() and shutil.which("node") is None:
        print("Warning: 'node' was not found on PATH; hooks in hooks.json require Node.js 18+.", file=sys.stderr)
    print(f"Restart AGY and manage {display_name} from Plugins > Installed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
