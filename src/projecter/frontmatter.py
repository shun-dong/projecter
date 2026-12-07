"""Edit only requested top-level YAML fields, keeping the rest verbatim."""

from __future__ import annotations

from typing import Any, Mapping, Iterable
import re

import yaml
from yaml.nodes import MappingNode, ScalarNode
from yaml.tokens import AliasToken, BlockEndToken, DocumentEndToken, StreamEndToken, ValueToken, FlowEntryToken, ScalarToken

from .errors import NoteResolutionError
from .notes import parse_note


def _dump(value: Any, *, style: str | None = None) -> str:
    rendered = yaml.safe_dump(value, allow_unicode=True, sort_keys=False,
                              default_flow_style=True, default_style=style, width=100_000)
    return rendered.removesuffix("...\n").rstrip("\n")


def _apply(text: str, edits: list[tuple[int, int, str]]) -> str:
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def edit_yaml(text: str, *, remove: Iterable[str] = (), values: Mapping[str, Any] | None = None,
              note_id: str = "<unknown>") -> str:
    """Use token locations, rather than reserializing the YAML mapping."""
    # Recompose after each operation so every edit uses live source positions.
    for field, value, deleting in [*((name, None, True) for name in dict.fromkeys(remove)),
                                   *((name, value, False) for name, value in (values or {}).items())]:
        root = yaml.compose(text)
        if root is not None and not isinstance(root, MappingNode):
            raise NoteResolutionError(f"YAML frontmatter in {note_id} must be a mapping")
        pairs = root.value if root else []
        matches = [i for i, (key, _) in enumerate(pairs) if isinstance(key, ScalarNode) and key.value == field]
        if len(matches) > 1:
            raise NoteResolutionError(f"duplicate top-level '{field}' keys in {note_id}")
        if not matches:
            if deleting:
                continue
            if root and root.flow_style:
                close = root.end_mark.index - 1
                text = text[:close] + (", " if pairs else "") + _dump(field) + ": " + _dump(value) + text[close:]
            else:
                newline = "\r\n" if "\r\n" in text else "\n"
                text += (newline if text and not text.endswith(("\r", "\n")) else "")
                text += _dump(field) + ": " + _dump(value).replace("\n", newline) + newline
            continue
        position = matches[0]
        key, node = pairs[position]
        current = yaml.safe_load(text).get(field)
        if not deleting and type(current) is type(value) and current == value:
            continue
        boundary = pairs[position + 1][0].start_mark.index if position + 1 < len(pairs) else len(text)
        tokens = list(yaml.scan(text))
        colon = next(token for token in tokens if isinstance(token, ValueToken)
                     and key.end_mark.index <= token.start_mark.index < boundary)
        value_tokens = [token for token in tokens if colon.end_mark.index <= token.start_mark.index < boundary
                        and not isinstance(token, (BlockEndToken, StreamEndToken, DocumentEndToken))]
        # Include the closing token of a flow value, but not that of its root.
        value_tokens = [token for token in value_tokens if token.start_mark.index < node.end_mark.index
                        or isinstance(token, AliasToken)]
        start = value_tokens[0].start_mark.index if value_tokens else colon.end_mark.index
        end = max((token.end_mark.index for token in value_tokens), default=start)
        if not deleting:
            # An explicit alias has marks belonging to its anchor, not this pair.
            # Token bounds above always refer to the requested lexical field.
            style = node.style if isinstance(node, ScalarNode) and node.style in {"'", '"'} and isinstance(value, str) else None
            replacement = _dump(value, style=style)
            if start == colon.end_mark.index:
                replacement = " " + replacement
            newline = "\r\n" if "\r\n" in text else "\n"
            replacement = replacement.replace("\n", newline)
            if isinstance(node, ScalarNode) and node.style in {"|", ">"}:
                header = text[start:end].splitlines()[0]
                comment = re.search(r"[ \t]+#.*", header)
                if comment:
                    replacement += comment[0]
            # Leave independent comment-only lines between collection items.
            if "\n" in text[start:end] and not (isinstance(node, ScalarNode) and node.style in {"|", ">"}):
                comments = [line for line in text[start:end].splitlines(keepends=True) if line.lstrip().startswith("#")]
                if comments:
                    replacement += newline + "".join(comments).rstrip("\r\n")
            if text[start:end].endswith("\n"):
                replacement += newline
            text = text[:start] + replacement + text[end:]
        elif root and root.flow_style:
            edits = [(key.start_mark.index, end, "")]
            commas = [token for token in tokens if isinstance(token, FlowEntryToken)]
            if position + 1 < len(pairs):
                comma = next(token for token in commas if end <= token.start_mark.index < boundary)
                edits.append((comma.start_mark.index, comma.end_mark.index, ""))
            elif position:
                previous = pairs[position - 1][0].end_mark.index
                comma = max((token for token in commas if previous <= token.start_mark.index < key.start_mark.index),
                            key=lambda token: token.start_mark.index)
                edits.append((comma.start_mark.index, comma.end_mark.index, ""))
            text = _apply(text, edits)
        else:
            start = text.rfind("\n", 0, key.start_mark.index) + 1
            if not text[:end].endswith("\n"):
                end_line = text.find("\n", end)
                end = len(text) if end_line < 0 else end_line + 1
            removed = text[start:end]
            # Preserve comments belonging to following/unrelated fields. Literal
            # block scalar lines are data, even when they start with '#'.
            scalar_spans = [(token.start_mark.index, token.end_mark.index) for token in tokens if isinstance(token, ScalarToken)]
            kept = []
            offset = start
            for line in removed.splitlines(keepends=True):
                hash_index = next((i for i, character in enumerate(line) if character == "#"
                                   and not any(a <= offset + i < b for a, b in scalar_spans)), -1)
                if hash_index >= 0:
                    if line.lstrip().startswith("#"):
                        kept.append(line)
                    else:
                        kept.append(line[:len(line) - len(line.lstrip())] + line[hash_index:])
                elif "#" in line and isinstance(node, ScalarNode) and node.style in {"|", ">"} and offset == start:
                    kept.append(line[:len(line) - len(line.lstrip())] + line[line.index("#"):])
                offset += len(line)
            text = text[:start] + "".join(kept) + text[end:]
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise NoteResolutionError(f"cannot project YAML fields in {note_id}: {exc}") from exc
    return text


def edit_note_metadata(content: str, *, remove: Iterable[str] = (), values: Mapping[str, Any] | None = None,
                       note_id: str = "<unknown>") -> str:
    note = parse_note(content, note_id=note_id)
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    if note.raw_frontmatter is None:
        if not values:
            return content
        newline = "\r\n" if "\r\n" in content else "\n"
        metadata = edit_yaml("", values=values, note_id=note_id).replace("\n", newline)
        return bom + "---" + newline + metadata + "---" + newline + content[len(bom):]
    lines = note.raw_frontmatter[len(bom):].splitlines(keepends=True)
    metadata = edit_yaml("".join(lines[1:-1]), remove=remove, values=values, note_id=note_id)
    if not metadata.strip() or (not yaml.safe_load(metadata) and "#" not in metadata):
        return bom + note.body
    return bom + lines[0] + metadata + lines[-1] + note.body
