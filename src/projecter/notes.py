"""Safe discovery, parsing and resolution of scoped Obsidian notes."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping, Sequence

import yaml

from .errors import ConfigError, NoteResolutionError, OperationError
from .models import NoteDocument, RainConfig


def select_scopes(config: RainConfig, selection: str | Iterable[str] | None = None) -> tuple[str, ...]:
    values = config.default_scopes if selection is None else (selection.split(",") if isinstance(selection, str) else selection)
    result = tuple(dict.fromkeys(values))
    if not result or any(not name or name not in config.scopes for name in result):
        raise ConfigError("select one or more configured scopes", details={"scopes": list(result)})
    return result


def discover_notes(config: RainConfig, scopes: str | Iterable[str] | None = None) -> list[NoteDocument]:
    documents: list[NoteDocument] = []
    seen: set[str] = set()
    for scope in select_scopes(config, scopes):
        root = _validate_root(Path(config.scopes[scope]), label=f"scope {scope}")
        for path in _walk_markdown(root):
            document = read_note(path, root_dir=root, scope=scope)
            key = document.note_id.casefold()
            if key in seen:
                raise NoteResolutionError(f"duplicate note ID: {document.note_id}")
            seen.add(key)
            documents.append(document)
    return documents


scan_notes = discover_notes


def resolve_note(config: RainConfig, scopes: str | Iterable[str] | None, selector: str) -> NoteDocument:
    selected = select_scopes(config, scopes)
    return resolve_discovered_note(discover_notes(config, selected), selected, selector)


def resolve_discovered_note(documents: Sequence[NoteDocument], scopes: Iterable[str], selector: str) -> NoteDocument:
    normalized = validate_note_selector(selector)
    selected = set([scopes] if isinstance(scopes, str) else scopes)
    documents = [note for note in documents if note.scope in selected]
    without_suffix = normalized[:-3] if normalized.casefold().endswith(".md") else normalized
    matches = [note for note in documents if note.note_id[:-3].casefold() == without_suffix.casefold()]
    if not matches:
        matches = [note for note in documents if (note.path.stem if "/" not in without_suffix else _relative_selector(note)).casefold() == without_suffix.casefold()]
    if not matches:
        raise NoteResolutionError(f"note not found in selected scopes: {selector}", details={"selector": selector, "scopes": sorted(selected)})
    if len(matches) > 1:
        raise NoteResolutionError(f"ambiguous note selector: {selector}", details={"candidates": sorted(note.note_id for note in matches)})
    return matches[0]


def resolve_notes(config: RainConfig, scopes: str | Iterable[str] | None, selector: str | None = None, *, all_notes: bool = False) -> list[NoteDocument]:
    if (selector is None) == (not all_notes):
        raise NoteResolutionError("choose exactly one of NOTE or --all")
    return discover_notes(config, scopes) if all_notes else [resolve_note(config, scopes, selector or "")]


def parse_note(content: str, *, path: str | os.PathLike[str] | None = None, note_id: str | None = None, scope: str = "unscoped") -> NoteDocument:
    source = Path(path) if path is not None else Path(note_id or "note.md")
    identifier = note_id or source.as_posix()
    metadata, raw_frontmatter, body = _parse_frontmatter(content, identifier)
    return NoteDocument(source, identifier, scope, metadata, raw_frontmatter, body, content)


def read_note(path: str | os.PathLike[str], *, root_dir: str | os.PathLike[str], scope: str) -> NoteDocument:
    root = _validate_root(Path(root_dir), label=f"scope {scope}")
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = _validate_candidate(candidate, root, must_exist=True)
    if candidate.suffix.casefold() != ".md" or not candidate.is_file():
        raise NoteResolutionError(f"note is not a Markdown file: {candidate}")
    try:
        with candidate.open("r", encoding="utf-8", newline="") as handle:
            content = handle.read()
    except (OSError, UnicodeError) as exc:
        raise OperationError(f"cannot read note {candidate}: {exc}") from exc
    return parse_note(content, path=candidate, note_id=f"{scope}/{candidate.relative_to(root).as_posix()}", scope=scope)


def validate_note_selector(selector: str) -> str:
    """Validate lexical NOTE input before it is compared to discovered IDs."""

    if not isinstance(selector, str) or not selector.strip():
        raise NoteResolutionError("NOTE may not be empty")
    normalized = selector.strip().replace("\\", "/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(selector.strip())
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        raise NoteResolutionError(
            f"absolute NOTE paths are not allowed: {selector}", details={"selector": selector}
        )
    if any(part in {"", ".", ".."} for part in normalized.split("/")):
        raise NoteResolutionError(
            f"invalid NOTE path: {selector}", details={"selector": selector}
        )
    return posix.as_posix()


def _parse_frontmatter(content: str, identifier: str) -> tuple[dict[str, Any], str | None, str]:
    prefix = "\ufeff" if content.startswith("\ufeff") else ""
    offset = len(prefix)
    lines = content[offset:].splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}, None, content

    closing = next(
        (index for index, line in enumerate(lines[1:], start=1) if line.rstrip("\r\n") == "---"),
        None,
    )
    if closing is None:
        raise NoteResolutionError(
            f"unterminated YAML frontmatter in {identifier}", details={"note_id": identifier}
        )
    yaml_text = "".join(lines[1:closing])
    try:
        loaded = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise NoteResolutionError(
            f"invalid YAML frontmatter in {identifier}: {exc}", details={"note_id": identifier}
        ) from exc
    if loaded is None:
        metadata: dict[str, Any] = {}
    elif isinstance(loaded, dict):
        metadata = loaded
    else:
        raise NoteResolutionError(
            f"YAML frontmatter in {identifier} must be a mapping",
            details={"note_id": identifier},
        )
    raw_frontmatter = prefix + "".join(lines[: closing + 1])
    body = "".join(lines[closing + 1 :])
    return metadata, raw_frontmatter, body


def _validate_root(root: Path, *, label: str) -> Path:
    expanded = root.expanduser()
    try:
        if not expanded.exists():
            raise OperationError(
                f"{label} directory does not exist: {expanded}", details={"path": str(expanded)}
            )
        if not expanded.is_dir():
            raise OperationError(
                f"{label} path is not a directory: {expanded}", details={"path": str(expanded)}
            )
        if _is_link_or_reparse(expanded):
            raise NoteResolutionError(
                f"{label} root may not be a symlink or reparse point: {expanded}",
                details={"path": str(expanded)},
            )
        return expanded.resolve(strict=True)
    except (NoteResolutionError, OperationError):
        raise
    except OSError as exc:
        raise OperationError(
            f"cannot inspect {label} directory {expanded}: {exc}", details={"path": str(expanded)}
        ) from exc


def _walk_markdown(root: Path) -> Iterable[Path]:
    try:
        entries = sorted(os.scandir(root), key=lambda item: (item.name.casefold(), item.name))
    except OSError as exc:
        raise OperationError(
            f"cannot scan notes directory {root}: {exc}", details={"path": str(root)}
        ) from exc
    try:
        for entry in entries:
            path = Path(entry.path)
            try:
                if entry.is_symlink() or _is_link_or_reparse(path):
                    raise NoteResolutionError(
                        f"symlink or reparse point is not allowed in the vault: {path}",
                        details={"path": str(path)},
                    )
                if entry.is_dir(follow_symlinks=False):
                    yield from _walk_markdown(path)
                elif entry.is_file(follow_symlinks=False) and path.suffix.casefold() == ".md":
                    yield path.resolve(strict=True)
            except (NoteResolutionError, OperationError):
                raise
            except OSError as exc:
                raise OperationError(
                    f"cannot inspect vault entry {path}: {exc}", details={"path": str(path)}
                ) from exc
    finally:
        for entry in entries:
            # os.scandir returns DirEntry objects backed by a closed iterator on
            # CPython; no per-entry resource needs closing. This loop keeps the
            # finally block explicit for alternative runtimes.
            del entry


def _validate_candidate(candidate: Path, root: Path, *, must_exist: bool) -> Path:
    root_resolved = root.resolve(strict=True)
    lexical = candidate if candidate.is_absolute() else root_resolved / candidate
    try:
        relative = lexical.relative_to(root_resolved)
    except ValueError:
        raise NoteResolutionError(
            f"path escapes configured root: {candidate}", details={"path": str(candidate)}
        ) from None
    if any(part in {".", ".."} for part in relative.parts):
        raise NoteResolutionError(
            f"path escapes configured root: {candidate}", details={"path": str(candidate)}
        )

    current = root_resolved
    try:
        for part in relative.parts:
            current = current / part
            if current.exists() or current.is_symlink():
                if _is_link_or_reparse(current):
                    raise NoteResolutionError(
                        f"symlink or reparse point is not allowed: {current}",
                        details={"path": str(current)},
                    )
            elif must_exist:
                raise NoteResolutionError(
                    f"path does not exist: {candidate}", details={"path": str(candidate)}
                )
        resolved = lexical.resolve(strict=must_exist)
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            raise NoteResolutionError(
                f"path escapes configured root: {candidate}", details={"path": str(candidate)}
            ) from None
        return resolved
    except NoteResolutionError:
        raise
    except OSError as exc:
        raise OperationError(
            f"cannot inspect path {candidate}: {exc}", details={"path": str(candidate)}
        ) from exc


def _relative_selector(note: NoteDocument) -> str:
    relative = PurePosixPath(note.note_id)
    without_layer = PurePosixPath(*relative.parts[1:])
    text = without_layer.as_posix()
    return text[:-3] if text.casefold().endswith(".md") else text


def _is_link_or_reparse(path: Path) -> bool:
    """Identify actual links while allowing cloud-provider reparse metadata."""

    if path.is_symlink():
        return True
    if hasattr(path, "is_junction") and path.is_junction():
        return True
    return False
