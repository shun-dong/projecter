"""Declarative category settings shared by configuration and distribution."""

from __future__ import annotations

import copy
from pathlib import Path
import re
from typing import Any, Mapping

from .errors import ConfigError


COMMAND_NAMES = frozenset({"read", "list", "grep", "diff", "distribute", "link", "index", "search", "config"})
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
SCOPE_NAME = re.compile(r"^[^\W\d_][\w-]*$", re.UNICODE)
DEFAULT_CATEGORY: dict[str, Any] = {
    "enabled": True,
    "addresses": [],
    "scopes": [],
    "write": {"overwrite": False, "create_parents": True,
              "backup": {"enabled": False, "directory": None}},
    "filename": {"layout": "flat", "replacements": [], "exclude": []},
    "frontmatter": {"keep": ["*"], "remove": ["project", "project_settings"], "set": {}},
    "content": {"remove_sections": [], "remove_lines": [],
                "remove_comments": True, "remove_todos": False},
    "links": {"notes": "preserve", "attachments": "preserve", "rewrite_local": False},
    "attachments": {"enabled": False, "include": ["*"], "directories": [], "target_dir": "images",
                    "url_prefix": None, "replacements": []},
    "math": {"escape_markdown": False, "escape_template_symbols": False},
}


def merge_settings(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = merge_settings(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def valid_name(value: Any, *, scope: bool = False) -> bool:
    pattern = SCOPE_NAME if scope else NAME
    return (isinstance(value, str) and bool(pattern.fullmatch(value))
            and (not scope or value.casefold() not in COMMAND_NAMES))


def validate_settings(value: Any, *, partial: bool = False, local: bool = False) -> None:
    if not isinstance(value, Mapping):
        raise ConfigError("category settings must be an object")
    _validate_object(value, DEFAULT_CATEGORY, "category")
    if local and "scopes" in value:
        raise ConfigError("project_settings may not change scope bindings")
    if not partial:
        effective = merge_settings(DEFAULT_CATEGORY, value)
        if not effective["addresses"]:
            raise ConfigError("category addresses must be a non-empty list")
        backup = effective["write"]["backup"]
        if backup["enabled"] and not backup["directory"]:
            raise ConfigError("enabled backup requires an absolute directory")


def _validate_object(value: Mapping[str, Any], schema: Mapping[str, Any], location: str) -> None:
    for key, item in value.items():
        if key not in schema:
            raise ConfigError(f"unknown configuration key: {location}.{key}")
        path = f"{location}.{key}"
        default = schema[key]
        if key == "set" and location == "category.frontmatter":
            if not isinstance(item, Mapping) or not all(isinstance(k, str) for k in item):
                raise ConfigError(f"{path} must be an object with string keys")
            if {"project", "project_settings"} & set(item):
                raise ConfigError("control fields cannot be included in output metadata")
        elif isinstance(default, dict):
            if not isinstance(item, Mapping):
                raise ConfigError(f"{path} must be an object")
            _validate_object(item, default, path)
        elif isinstance(default, bool):
            if not isinstance(item, bool):
                raise ConfigError(f"{path} must be a boolean")
        elif isinstance(default, list):
            if not isinstance(item, list):
                raise ConfigError(f"{path} must be a list")
            if key == "replacements":
                for replacement in item:
                    if (not isinstance(replacement, Mapping) or set(replacement) != {"from", "to"}
                            or not isinstance(replacement["from"], str) or not replacement["from"]
                            or not isinstance(replacement["to"], str)):
                        raise ConfigError(f"{path} items require nonempty 'from' and string 'to'")
            else:
                if not all(isinstance(v, str) and v.strip() and "\x00" not in v for v in item):
                    raise ConfigError(f"{path} must contain nonempty strings")
                if key == "addresses":
                    for template in item:
                        rest = template.replace("{value}", "")
                        if template.count("{value}") != 1 or "{" in rest or "}" in rest:
                            raise ConfigError(f"{path} templates require exactly one {{value}}")
                        _absolute(template.replace("{value}", "rain-value"), path)
                elif key == "directories":
                    for directory in item:
                        _absolute(directory, path)
                elif key in {"remove_sections", "remove_lines"}:
                    for pattern in item:
                        try:
                            re.compile(pattern)
                        except re.error as exc:
                            raise ConfigError(f"invalid pattern in {path}: {exc}") from exc
        elif default is None:
            if item is not None and (not isinstance(item, str) or not item.strip()):
                raise ConfigError(f"{path} must be null or a nonempty string")
            if key == "directory" and item is not None:
                _absolute(item, path)
        elif not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise ConfigError(f"{path} must be a nonempty string")
        elif key == "layout" and item not in {"flat", "relative"}:
            raise ConfigError(f"{path} must be flat or relative")
        elif location == "category.links" and key in {"notes", "attachments"} and item not in {"preserve", "markdown"}:
            raise ConfigError(f"{path} must be preserve or markdown")


def _absolute(value: str, location: str) -> None:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or "\x00" in value:
        raise ConfigError(f"{location} must be a literal absolute native path without '..'")
