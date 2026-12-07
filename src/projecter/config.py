"""Strict, non-interactive configuration handling for projecter."""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .categories import DEFAULT_CATEGORY, merge_settings, valid_name, validate_settings
from .errors import ConfigError
from .models import EmbeddingConfig, RainConfig


def _user_dir(variable: str, fallback: Path) -> Path:
    location = Path(os.environ.get(variable) or fallback)
    return (location if location.is_absolute() else fallback) / "projecter"


if sys.platform == "win32":
    _data_dir = _config_dir = _user_dir("LOCALAPPDATA", Path.home() / "AppData" / "Local")
else:
    _config_dir = _user_dir("XDG_CONFIG_HOME", Path.home() / ".config")
    _data_dir = _user_dir("XDG_DATA_HOME", Path.home() / ".local" / "share")

CONFIG_PATH = _config_dir / "distribution.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "link_maps": {},
    "index_dir": str(_data_dir / "index"),
    "chunk_size": 1000,
    "chunk_overlap": 150,
    "embedding_batch_size": 32,
    "search_limit": 10,
}

_REQUIRED_LEAVES = {
    "scopes",
    "default_scopes",
}
_OPTIONAL_LEAVES = {
    "embedding.base_url",
    "embedding.model",
    "embedding.dimensions",
    "link_maps",
    "index_dir",
    "embedding.api_key_env",
    "embedding.query_instruction",
    "chunk_size",
    "chunk_overlap",
    "embedding_batch_size",
    "search_limit",
}
KNOWN_KEYS = frozenset(_REQUIRED_LEAVES | _OPTIONAL_LEAVES)
_TOP_LEVEL_KEYS = frozenset(
    {key.partition(".")[0] for key in KNOWN_KEYS}
)
_EMBEDDING_KEYS = frozenset(
    {key.partition(".")[2] for key in KNOWN_KEYS if key.startswith("embedding.")}
)
_PATH_KEYS = frozenset({"index_dir"})
_POSITIVE_INT_KEYS = frozenset(
    {"embedding.dimensions", "chunk_size", "embedding_batch_size", "search_limit"}
)
_OPTIONAL_STRING_KEYS = frozenset(
    {"embedding.api_key_env", "embedding.query_instruction"}
)
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_config(
    config_path: str | os.PathLike[str] | None = None,
) -> RainConfig:
    """Load a complete configuration, failing closed on every invalid state."""

    raw = _read_raw(config_path, missing_ok=False)
    effective = _effective_config(raw)
    _validate_mapping(effective, require_complete=True, explicit=raw)
    return _to_model(effective)


def load_config_data(
    config_path: str | os.PathLike[str] | None = None,
    *,
    require_complete: bool = False,
) -> dict[str, Any]:
    """Load JSON-compatible effective data for ``config get/show``.

    With ``require_complete=False`` a missing file is represented by the default
    values.  This is intentionally separate from :func:`load_config`, which all
    operational commands should use.
    """

    raw = _read_raw(config_path, missing_ok=not require_complete)
    effective = _effective_config(raw)
    _validate_mapping(effective, require_complete=require_complete, explicit=raw)
    return effective


def config_get(
    key: str,
    config_path: str | os.PathLike[str] | None = None,
) -> Any:
    _require_known_key(key)
    data = load_config_data(config_path)
    value = _lookup(data, key)
    if value is _MISSING:
        raise ConfigError(f"configuration key is not set: {key}", details={"key": key})
    return copy.deepcopy(value)


def config_show(
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    return copy.deepcopy(load_config_data(config_path))


def config_set(
    key: str,
    value: Any,
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Set one schema leaf and atomically save a possibly partial config.

    Values arriving from Click are strings; integer and nullable string leaves
    are therefore coerced here.  Directory values must already exist.
    """

    _require_known_key(key)
    coerced = _coerce_value(key, value)
    if key in _PATH_KEYS:
        # Explicit library/test files retain relative-input convenience.  The
        # user config stores absolute paths independent of the working directory.
        _validate_leaf(
            key,
            coerced,
            require_existing_path=True,
            allow_relative_path=config_path is not None,
        )
        coerced = _canonical_existing_directory(key, coerced)
    elif not key.startswith(("link_maps.", "scopes.")):
        _validate_leaf(key, coerced, require_existing_path=False)

    raw = _read_raw(config_path, missing_ok=True)
    _validate_mapping(_effective_config(raw), require_complete=False, explicit=raw)
    _assign(raw, key, coerced)
    _validate_mapping(_effective_config(raw), require_complete=False, explicit=raw)
    _write_raw(raw, config_path)
    return _effective_config(raw)


# Descriptive aliases used by callers that prefer noun-first names.
get_config_value = config_get
set_config_value = config_set
show_config = config_show


def save_config(
    config: RainConfig | Mapping[str, Any],
    config_path: str | os.PathLike[str] | None = None,
    *,
    require_complete: bool = True,
) -> None:
    """Validate and atomically persist a config object or mapping."""

    raw = config.to_dict() if isinstance(config, RainConfig) else copy.deepcopy(dict(config))
    effective = _effective_config(raw)
    _validate_mapping(effective, require_complete=require_complete, explicit=raw)
    _write_raw(raw, config_path)


def _config_path(config_path: str | os.PathLike[str] | None) -> Path:
    return Path(config_path).expanduser() if config_path is not None else CONFIG_PATH


def _read_raw(
    config_path: str | os.PathLike[str] | None,
    *,
    missing_ok: bool,
) -> dict[str, Any]:
    path = _config_path(config_path)
    _check_config_path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if missing_ok:
            return {}
        raise ConfigError(
            f"configuration file does not exist: {path}",
            details={"path": str(path)},
        ) from None
    except OSError as exc:
        raise ConfigError(
            f"cannot read configuration file: {path}: {exc}",
            details={"path": str(path)},
        ) from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"invalid JSON in configuration file {path}: {exc.msg}",
            details={"path": str(path), "line": exc.lineno, "column": exc.colno},
        ) from exc
    if not isinstance(data, dict):
        raise ConfigError("configuration root must be a JSON object")
    return data


def _effective_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    effective = copy.deepcopy(DEFAULT_CONFIG)
    effective.update(copy.deepcopy(dict(raw)))
    maps = effective.get("link_maps")
    if isinstance(maps, Mapping):
        effective["link_maps"] = {
            name: merge_settings(DEFAULT_CATEGORY, value) if isinstance(value, Mapping) else value
            for name, value in maps.items()
        }
    return effective


def _validate_mapping(
    data: Mapping[str, Any],
    *,
    require_complete: bool,
    explicit: Mapping[str, Any],
) -> None:
    unknown_top = set(data) - _TOP_LEVEL_KEYS
    if unknown_top:
        name = sorted(unknown_top)[0]
        raise ConfigError(f"unknown configuration key: {name}", details={"key": name})

    embedding = data.get("embedding", _MISSING)
    if embedding is not _MISSING:
        if not isinstance(embedding, Mapping):
            raise ConfigError("embedding must be a JSON object", details={"key": "embedding"})
        unknown_embedding = set(embedding) - _EMBEDDING_KEYS
        if unknown_embedding:
            leaf = sorted(unknown_embedding)[0]
            key = f"embedding.{leaf}"
            raise ConfigError(f"unknown configuration key: {key}", details={"key": key})

    link_maps = data.get("link_maps", _MISSING)
    if link_maps is not _MISSING:
        _validate_link_maps(link_maps, partial=not require_complete)

    if require_complete:
        missing = sorted(key for key in _REQUIRED_LEAVES if _lookup(data, key) is _MISSING)
        if missing:
            raise ConfigError(
                "configuration is incomplete; missing: " + ", ".join(missing),
                details={"missing": missing},
            )

    for key in KNOWN_KEYS:
        if key in {"link_maps", "scopes", "default_scopes"}:
            continue
        value = _lookup(data, key)
        if value is _MISSING:
            continue
        explicit_value = _lookup(explicit, key) is not _MISSING
        _validate_leaf(
            key,
            value,
            # Defaults may name output directories that indexing/distribution
            # will create. An explicitly configured directory must exist.
            require_existing_path=(
                key in _PATH_KEYS and explicit_value
            ),
        )

    chunk_size = data.get("chunk_size")
    overlap = data.get("chunk_overlap")
    if isinstance(chunk_size, int) and isinstance(overlap, int) and overlap >= chunk_size:
        raise ConfigError(
            "chunk_overlap must be smaller than chunk_size",
            details={"chunk_size": chunk_size, "chunk_overlap": overlap},
        )

    _validate_scope_configuration(data, require_complete=require_complete)


def _validate_leaf(
    key: str,
    value: Any,
    *,
    require_existing_path: bool,
    allow_relative_path: bool = False,
) -> None:
    if key in _PATH_KEYS:
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{key} must be a non-empty path string", details={"key": key})
        path = Path(value)
        if not allow_relative_path and not path.is_absolute():
            raise ConfigError(
                f"{key} must be an absolute path",
                details={"key": key, "path": str(path)},
            )
        if require_existing_path:
            try:
                if not path.exists():
                    raise ConfigError(
                        f"configured directory does not exist: {path}",
                        details={"key": key, "path": str(path)},
                    )
                if not path.is_dir():
                    raise ConfigError(
                        f"configured path is not a directory: {path}",
                        details={"key": key, "path": str(path)},
                    )
                if _is_link_or_reparse(path):
                    raise ConfigError(
                        f"configured directory may not be a symlink or reparse point: {path}",
                        details={"key": key, "path": str(path)},
                    )
            except OSError as exc:
                raise ConfigError(
                    f"cannot inspect configured directory {path}: {exc}",
                    details={"key": key, "path": str(path)},
                ) from exc
        return

    if key in {"link_maps", "scopes", "default_scopes"}:
        if key == "link_maps":
            _validate_link_maps(value, partial=True)
        elif key == "scopes":
            _validate_scope_configuration({"scopes": value}, require_complete=False)
        elif not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError("default_scopes must be a list of names")
        return

    if key in _POSITIVE_INT_KEYS:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"{key} must be a positive integer", details={"key": key})
        return
    if key == "chunk_overlap":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConfigError("chunk_overlap must be a non-negative integer", details={"key": key})
        return
    if key in _OPTIONAL_STRING_KEYS:
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ConfigError(f"{key} must be null or a non-empty string", details={"key": key})
        if key == "embedding.api_key_env" and value is not None and not _ENV_NAME.fullmatch(value):
            raise ConfigError(
                "embedding.api_key_env must be an environment-variable name",
                details={"key": key},
            )
        return
    if key in {"embedding.base_url", "embedding.model"}:
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{key} must be a non-empty string", details={"key": key})
        return
    raise ConfigError(f"unknown configuration key: {key}", details={"key": key})


def _canonical_existing_directory(key: str, value: Any) -> str:
    """Return an existing directory as an absolute, resolved path string."""

    try:
        resolved = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ConfigError(
            f"cannot canonicalize configured directory: {value}",
            details={"key": key, "path": str(value)},
        ) from exc
    return str(resolved)


def _validate_scope_configuration(data: Mapping[str, Any], *, require_complete: bool) -> None:
    scopes = data.get("scopes", {})
    if not isinstance(scopes, Mapping) or (require_complete and not scopes):
        raise ConfigError("scopes must be a nonempty object of named directories")
    roots: list[tuple[str, Path]] = []
    for name, value in scopes.items():
        if not valid_name(name, scope=True) or any(name.casefold() == old.casefold() for old, _ in roots):
            raise ConfigError(f"invalid or duplicate scope name: {name}")
        _validate_leaf("index_dir", value, require_existing_path=True)
        root = Path(value)
        for old, previous in roots:
            if _paths_overlap(root, previous):
                raise ConfigError(f"scope directories overlap: {old} and {name}")
        roots.append((name, root))
    defaults = data.get("default_scopes", [])
    if (not isinstance(defaults, list) or not all(isinstance(v, str) for v in defaults)
            or (require_complete and not defaults)):
        raise ConfigError("default_scopes must be a nonempty list of configured names")
    if scopes and any(name not in scopes for name in defaults):
        raise ConfigError("default_scopes contains an unknown scope")
    for name, category in data.get("link_maps", {}).items():
        if scopes and any(bound not in scopes for bound in category["scopes"]):
            raise ConfigError(f"category {name} binds an unknown scope")
    protected = [root for _, root in roots]
    for category in data.get("link_maps", {}).values():
        for directory in category["attachments"]["directories"]:
            _validate_leaf("index_dir", directory, require_existing_path=True)
            protected.append(Path(directory))
    outputs = []
    if "index_dir" in data:
        outputs.append(Path(data["index_dir"]))
    for category in data.get("link_maps", {}).values():
        backup = category["write"]["backup"]
        if backup["directory"]:
            outputs.append(Path(backup["directory"]))
    for output in outputs:
        if any(_paths_overlap(output, root) for root in protected):
            raise ConfigError(f"output/index/backup directory overlaps an input directory: {output}")


def _paths_overlap(left: Path, right: Path) -> bool:
    """Compare roots after resolving existing components, without requiring them."""

    try:
        left_resolved = left.resolve(strict=False)
        right_resolved = right.resolve(strict=False)
        return (
            left_resolved == right_resolved
            or left_resolved in right_resolved.parents
            or right_resolved in left_resolved.parents
        )
    except (OSError, RuntimeError) as exc:
        raise ConfigError(
            f"cannot verify configured path isolation: {left} and {right}",
            details={"left": str(left), "right": str(right)},
        ) from exc


def _coerce_value(key: str, value: Any) -> Any:
    if isinstance(value, str) and (key in {"link_maps", "scopes", "default_scopes"}
            or key.startswith("link_maps.")):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            # Scalar string settings (mode, path, etc.) need no JSON quoting.
            if key in {"link_maps", "scopes", "default_scopes"}:
                raise ConfigError(f"{key} requires JSON") from None
            return value
    if key.startswith("scopes."):
        return os.fspath(value)
    if key in _POSITIVE_INT_KEYS or key == "chunk_overlap":
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                pass
        raise ConfigError(f"{key} must be an integer", details={"key": key})
    if key in _OPTIONAL_STRING_KEYS and isinstance(value, str):
        if value.strip().lower() in {"null", "none"}:
            return None
        return value.strip()
    if key in _PATH_KEYS and isinstance(value, os.PathLike):
        return str(Path(value))
    if key in _PATH_KEYS and isinstance(value, str):
        return value.strip()
    if isinstance(value, str):
        return value.strip()
    return value


def _to_model(data: Mapping[str, Any]) -> RainConfig:
    embedding = data.get("embedding")
    return RainConfig(
        scopes={name: Path(path) for name, path in data["scopes"].items()},
        default_scopes=tuple(dict.fromkeys(data["default_scopes"])),
        index_dir=Path(data["index_dir"]).expanduser(),
        link_maps=dict(data["link_maps"]),
        embedding=EmbeddingConfig(
            base_url=embedding.get("base_url"),
            model=embedding.get("model"),
            dimensions=embedding.get("dimensions"),
            api_key_env=embedding.get("api_key_env"),
            query_instruction=embedding.get("query_instruction"),
        ) if embedding is not None else None,
        chunk_size=data["chunk_size"],
        chunk_overlap=data["chunk_overlap"],
        embedding_batch_size=data["embedding_batch_size"],
        search_limit=data["search_limit"],
    )


def _lookup(data: Mapping[str, Any], dotted_key: str) -> Any:
    current: Any = data
    for segment in dotted_key.split("."):
        if not isinstance(current, Mapping) or segment not in current:
            return _MISSING
        current = current[segment]
    return current


def _assign(data: dict[str, Any], dotted_key: str, value: Any) -> None:
    segments = dotted_key.split(".")
    current = data
    for segment in segments[:-1]:
        current = current.setdefault(segment, {})
        if not isinstance(current, dict):
            raise ConfigError(f"parent of {dotted_key} must be an object")
    current[segments[-1]] = value


def _require_known_key(key: str) -> None:
    if key in KNOWN_KEYS:
        return
    parts = key.split(".")
    if len(parts) == 2 and parts[0] == "scopes" and valid_name(parts[1], scope=True):
        return
    if len(parts) >= 2 and parts[0] == "link_maps" and valid_name(parts[1]):
        schema: Any = DEFAULT_CATEGORY
        for segment in parts[2:]:
            if not isinstance(schema, dict) or segment not in schema:
                # frontmatter.set contains arbitrary metadata keys.
                if parts[2:4] == ["frontmatter", "set"]:
                    return
                raise ConfigError(f"unknown configuration key: {key}")
            schema = schema[segment]
        return
    raise ConfigError(f"unknown configuration key: {key}", details={"key": key})


def _validate_link_maps(value: Any, *, partial: bool) -> None:
    if not isinstance(value, Mapping):
        raise ConfigError("link_maps must be an object of category objects")
    for name, category in value.items():
        if not valid_name(name):
            raise ConfigError(f"invalid category name: {name}")
        validate_settings(category, partial=partial)


def _write_raw(raw: Mapping[str, Any], config_path: str | os.PathLike[str] | None) -> None:
    path = _config_path(config_path)
    temp_name: str | None = None
    try:
        _check_config_path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp:
            temp_name = temp.name
            json.dump(raw, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_name, path)
    except (OSError, TypeError, ValueError) as exc:
        raise ConfigError(
            f"cannot write configuration file {path}: {exc}",
            details={"path": str(path)},
        ) from exc
    finally:
        if temp_name is not None:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass


def _check_config_path(path: Path) -> None:
    """Do not read or replace linked config files or non-regular files."""
    if _is_link_or_reparse(path.parent) or _is_link_or_reparse(path):
        raise ConfigError(f"configuration path may not be a link: {path}")
    if path.exists() and not path.is_file():
        raise ConfigError(f"configuration path is not a regular file: {path}")


def _is_link_or_reparse(path: Path) -> bool:
    """Reject traversable links, but allow cloud-provider placeholder flags.

    OneDrive/iCloud files commonly carry ``FILE_ATTRIBUTE_REPARSE_POINT`` even
    though they are neither symlinks nor junctions.  Treating that generic bit
    as a link would make an iCloud-hosted vault unusable; containment checks are
    still performed after resolution by the note layer.
    """

    if path.is_symlink():
        return True
    if hasattr(path, "is_junction") and path.is_junction():
        return True
    return False


_MISSING = object()
