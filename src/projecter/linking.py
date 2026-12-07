"""YAML registration and control-field projection for projecter targets.

``link`` deliberately stops at the note boundary: this module validates and
edits the top-level ``project`` list, but never resolves or inspects a target.
Content distribution also uses the helpers here to keep ``project`` private to
the vault while preserving unrelated frontmatter text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import stat
import tempfile
from typing import Any, Iterable, Mapping

import yaml
from yaml.nodes import MappingNode, ScalarNode

from .errors import NoteResolutionError, OperationError
from .frontmatter import edit_note_metadata
from .notes import parse_note


class _IndentedSafeDumper(yaml.SafeDumper):
    """Render sequence values with conventional two-space indentation."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


@dataclass(frozen=True)
class LinkResult:
    note_id: str
    path: str
    changed: bool
    added: tuple[str, ...]
    targets: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["added"] = list(self.added)
        data["targets"] = list(self.targets)
        return data


def validate_link_declaration(value: Any, *, index: int | None = None) -> str:
    """Return one normalized declaration without resolving its destination."""

    details: dict[str, Any] = {}
    if index is not None:
        details["index"] = index
    if not isinstance(value, str):
        details["value_type"] = type(value).__name__
        raise NoteResolutionError(
            "project declarations must be strings",
            details=details or None,
        )
    declaration = value.strip()
    if not declaration:
        raise NoteResolutionError(
            "project declarations may not be empty",
            details=details or None,
        )
    if "\x00" in declaration or "\n" in declaration or "\r" in declaration:
        details["declaration"] = declaration
        raise NoteResolutionError(
            "project declarations may not contain NUL or newline characters",
            details=details,
        )
    return declaration


def project_declarations(
    metadata: Mapping[str, Any], *, note_id: str = "<unknown>"
) -> tuple[str, ...]:
    """Read and strictly validate the canonical top-level ``project`` list."""

    for old, new in (("rain", "project"), ("rain_settings", "project_settings")):
        if old in metadata:
            raise NoteResolutionError(
                f"legacy field '{old}' in {note_id}: migrate it to '{new}' before distribution",
                details={"note_id": note_id, "field": old, "replacement": new},
            )
    if "project" not in metadata:
        return ()
    value = metadata["project"]
    if not isinstance(value, list):
        raise NoteResolutionError(
            f"metadata field 'project' in {note_id} must be a list of strings",
            details={"note_id": note_id, "field": "project"},
        )
    return tuple(
        validate_link_declaration(item, index=index)
        for index, item in enumerate(value)
    )


def register_note_links(note: object, declarations: Iterable[str]) -> LinkResult:
    """Add declarations to one note while preserving unrelated YAML and body.

    The live file is re-read immediately before editing so a stale discovery
    snapshot cannot overwrite a newer note revision.
    """

    path_value = getattr(note, "path", None)
    if path_value is None and isinstance(note, Mapping):
        path_value = note.get("path")
    if path_value is None:
        raise NoteResolutionError("note has no filesystem path")
    path = Path(path_value).expanduser()
    note_id_value = (
        note.get("note_id", path)
        if isinstance(note, Mapping)
        else getattr(note, "note_id", path)
    )
    note_id = str(note_id_value).replace("\\", "/")

    requested: list[str] = []
    requested_seen: set[str] = set()
    for index, value in enumerate(declarations):
        declaration = validate_link_declaration(value, index=index)
        if declaration not in requested_seen:
            requested.append(declaration)
            requested_seen.add(declaration)
    if not requested:
        raise NoteResolutionError("link requires at least one target declaration")

    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            content = handle.read()
    except (OSError, UnicodeError) as exc:
        raise OperationError(
            f"cannot read note {path}: {exc}", details={"path": str(path)}
        ) from exc
    note_scope = (
        note.get("scope", "unscoped")
        if isinstance(note, Mapping)
        else getattr(note, "scope", "unscoped")
    )
    current = parse_note(
        content,
        path=path,
        note_id=note_id,
        scope=note_scope,
    )
    existing = list(project_declarations(current.metadata, note_id=note_id))
    existing_seen = set(existing)
    added = [item for item in requested if item not in existing_seen]
    targets = [*existing, *added]
    if not added:
        return LinkResult(note_id, str(path), False, (), tuple(targets))

    updated = _render_updated_note(current.content, current.raw_frontmatter, targets, note_id)
    _atomic_write_text(path, updated)
    return LinkResult(note_id, str(path), True, tuple(added), tuple(targets))


def render_target_content(content: str, *, note_id: str = "<unknown>") -> str:
    """Remove vault control fields without rewriting unrelated YAML."""
    return edit_note_metadata(content, note_id=note_id, remove=("project", "project_settings"))


def _render_updated_note(
    content: str,
    raw_frontmatter: str | None,
    targets: list[str],
    note_id: str,
) -> str:
    newline = "\r\n" if "\r\n" in content else "\n"
    block = _dump_rain(targets, newline)
    bom = "\ufeff" if content.startswith("\ufeff") else ""

    if raw_frontmatter is None:
        body = content[len(bom) :]
        return bom + f"---{newline}" + block + f"---{newline}" + body

    bom, lines, yaml_lines, closing, root, matches = _frontmatter_layout(
        content,
        note_id,
    )
    if len(matches) > 1:
        raise NoteResolutionError(
            f"duplicate top-level 'project' keys in {note_id}",
            details={"note_id": note_id, "field": "project"},
        )

    if isinstance(root, MappingNode) and root.flow_style:
        yaml_text = "".join(yaml_lines)
        updated_yaml = _update_flow_rain(yaml_text, root, matches, targets)
        return bom + lines[0] + updated_yaml + "".join(lines[closing:])

    replacement = block.splitlines(keepends=True)
    if matches:
        key, value = matches[0]
        start = key.start_mark.line
        end = max(start + 1, value.end_mark.line)
        yaml_lines[start:end] = replacement
    else:
        if yaml_lines and not yaml_lines[-1].endswith(("\n", "\r")):
            yaml_lines[-1] += newline
        yaml_lines.extend(replacement)

    return bom + lines[0] + "".join(yaml_lines) + "".join(lines[closing:])


def _frontmatter_layout(
    content: str,
    note_id: str,
    field: str = "project",
) -> tuple[
    str,
    list[str],
    list[str],
    int,
    Any,
    list[tuple[Any, Any]],
]:
    """Return editable frontmatter lines and top-level ``project`` nodes."""

    bom = "\ufeff" if content.startswith("\ufeff") else ""
    source = content[len(bom) :]
    lines = source.splitlines(keepends=True)
    closing = next(
        (
            index
            for index, line in enumerate(lines[1:], start=1)
            if line.rstrip("\r\n") == "---"
        ),
        None,
    )
    if closing is None:  # parse_note normally catches this first.
        raise NoteResolutionError(
            f"unterminated YAML frontmatter in {note_id}",
            details={"note_id": note_id},
        )

    yaml_lines = lines[1:closing]
    yaml_text = "".join(yaml_lines)
    try:
        root = yaml.compose(yaml_text)
    except yaml.YAMLError as exc:  # parse_note normally catches this first.
        raise NoteResolutionError(
            f"invalid YAML frontmatter in {note_id}: {exc}",
            details={"note_id": note_id},
        ) from exc

    matches: list[tuple[Any, Any]] = []
    if isinstance(root, MappingNode):
        matches = [
            (key, value)
            for key, value in root.value
            if isinstance(key, ScalarNode) and key.value == field
        ]
    return bom, lines, yaml_lines, closing, root, matches


def _update_flow_rain(
    yaml_text: str,
    root: MappingNode,
    matches: list[tuple[Any, Any]],
    targets: list[str],
) -> str:
    """Replace or append ``project`` inside a flow-style top-level mapping."""

    pair = _dump_flow_rain(targets)
    if matches:
        key, value = matches[0]
        return (
            yaml_text[: key.start_mark.index]
            + pair
            + yaml_text[value.end_mark.index :]
        )

    closing = _flow_mapping_closing_index(yaml_text, root)
    separator = ", " if root.value else ""
    return yaml_text[:closing] + separator + pair + yaml_text[closing:]


def _remove_flow_rain(
    yaml_text: str,
    root: MappingNode,
    match: tuple[Any, Any],
) -> str:
    """Remove one pair and its adjacent comma from a flow-style mapping."""

    position = next(
        index for index, pair in enumerate(root.value) if pair == match
    )
    key, _value = match
    if position < len(root.value) - 1:
        next_key, _next_value = root.value[position + 1]
        start = key.start_mark.index
        end = next_key.start_mark.index
    else:
        _previous_key, previous_value = root.value[position - 1]
        start = previous_value.end_mark.index
        end = _flow_mapping_closing_index(yaml_text, root)
    return yaml_text[:start] + yaml_text[end:]


def _flow_mapping_closing_index(yaml_text: str, root: MappingNode) -> int:
    closing = yaml_text.rfind(
        "}",
        root.start_mark.index,
        root.end_mark.index,
    )
    if closing < 0:  # pragma: no cover - composed flow mappings always close
        raise NoteResolutionError("invalid flow-style YAML frontmatter")
    return closing


def _dump_rain(targets: list[str], newline: str) -> str:
    rendered = yaml.dump(
        {"project": targets},
        Dumper=_IndentedSafeDumper,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
        width=10_000,
    )
    return rendered.replace("\n", newline)


def _dump_flow_rain(targets: list[str]) -> str:
    rendered = yaml.dump(
        {"project": targets},
        Dumper=_IndentedSafeDumper,
        allow_unicode=True,
        default_flow_style=True,
        sort_keys=False,
        width=10_000,
    ).strip()
    return rendered[1:-1]


def _atomic_write_text(path: Path, content: str) -> None:
    temporary: str | None = None
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        temporary = None
    except (OSError, UnicodeError) as exc:
        raise OperationError(
            f"cannot atomically update note {path}: {exc}",
            details={"path": str(path)},
        ) from exc
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass


__all__ = [
    "LinkResult",
    "project_declarations",
    "register_note_links",
    "render_target_content",
    "validate_link_declaration",
]
