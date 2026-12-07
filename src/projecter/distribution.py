"""Single-direction planning, inspection and atomic publication."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import difflib
import ctypes
import errno
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import sys
import tempfile
from typing import Any, Iterable, Mapping
from urllib.parse import quote, unquote
from uuid import uuid4

from .categories import DEFAULT_CATEGORY, merge_settings, validate_settings
from .errors import ConfigError, NoteResolutionError, OperationError, PartialFailure, RainError
from .linking import project_declarations, validate_link_declaration
from .models import NoteDocument, RainConfig
from .notes import read_note, select_scopes, _validate_candidate, _is_link_or_reparse
from .transforms import Reference, math_content, project, rewrite_references


FAILURE_STATUSES = frozenset({"blocked", "collision", "invalid", "error"})


@dataclass(frozen=True)
class OperationResult:
    note_id: str
    action: str
    kind: str | None
    target_path: str | None
    status: str
    changed: bool = False
    message: str | None = None
    error_code: str | None = None
    exit_code: int | None = None
    declaration: str | None = None
    source_path: str | None = None
    diff: tuple[str, ...] = ()
    artifact_kind: str = "markdown"
    origin: str | None = None
    allowed: bool = True
    warnings: tuple[str, ...] = ()
    backup_path: str | None = None


    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["diff"] = list(self.diff)
        data["warnings"] = list(self.warnings)
        return data


@dataclass
class BatchResult:
    action: str
    results: list[OperationResult] = field(default_factory=list)

    @property
    def failure_count(self) -> int:
        return sum(item.status in FAILURE_STATUSES for item in self.results)

    @property
    def changed_count(self) -> int:
        return sum(item.changed for item in self.results)

    @property
    def ok(self) -> bool:
        return self.failure_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "ok": self.ok, "changed_count": self.changed_count,
                "failure_count": self.failure_count, "results": [item.to_dict() for item in self.results]}

    def raise_for_failures(self) -> None:
        if not self.ok:
            raise PartialFailure(f"{self.action} completed with {self.failure_count} failure(s)", details=self.to_dict())


@dataclass(frozen=True)
class Registration:
    declaration: str
    category: str | None
    origin: str
    settings: Mapping[str, Any]


@dataclass(eq=False)
class _Artifact:
    note: NoteDocument
    registration: Registration
    path: Path
    source: Path
    data: bytes = b""
    kind: str = "markdown"
    ordinal: int = 0
    dependencies: list[_Artifact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    status: str = "ready"
    message: str | None = None
    current: bytes | None = None
    snapshot: tuple[int, ...] | None = None
    backup_path: str | None = None
    protected_inputs: tuple[Path, ...] = ()


class ExcludedNote(NoteResolutionError):
    """Malformed note-level policy: never fall back to a scope registration."""


def effective_registrations(note: NoteDocument, config: RainConfig) -> list[Registration]:
    try:
        explicit = tuple(dict.fromkeys(project_declarations(note.metadata, note_id=note.note_id)))
    except NoteResolutionError as exc:
        if "rain" in note.metadata or "rain_settings" in note.metadata:
            raise  # Legacy keys still require explicit migration.
        raise ExcludedNote(exc.message, details=exc.details) from exc
    overrides = note.metadata.get("project_settings", {})
    if not isinstance(overrides, Mapping):
        raise ExcludedNote(f"project_settings in {note.note_id} must be an object")
    try:
        for category, settings in overrides.items():
            if category not in config.link_maps:
                raise ConfigError(f"unknown project_settings category: {category}")
            validate_settings(settings, partial=True, local=True)
    except ConfigError as exc:
        raise ExcludedNote(f"invalid project_settings in {note.note_id}: {exc.message}") from exc
    explicit_categories = {value.partition(":")[0] for value in explicit if value.partition(":")[0] in config.link_maps}
    declarations = [(value, "explicit") for value in explicit]
    for category, settings in config.link_maps.items():
        if note.scope in settings.get("scopes", []) and category not in explicit_categories:
            effective = merge_settings(merge_settings(DEFAULT_CATEGORY, settings), overrides.get(category, {}))
            value = note.path.stem if effective["filename"]["layout"] == "flat" else PurePosixPath(note.note_id).relative_to(note.scope).with_suffix("").as_posix()
            declarations.append((f"{category}:{value}", "scope"))
    result: list[Registration] = []
    for declaration, origin in declarations:
        prefix, separator, _value = declaration.partition(":")
        category = prefix if separator and prefix in config.link_maps else None
        settings = merge_settings(DEFAULT_CATEGORY, config.link_maps[category]) if category else merge_settings(DEFAULT_CATEGORY, {})
        if category:
            settings = merge_settings(settings, overrides.get(category, {}))
            try:
                validate_settings(settings)
            except ConfigError as exc:
                raise NoteResolutionError(f"invalid effective settings for {note.note_id}/{category}: {exc.message}") from exc
        if settings["enabled"]:
            result.append(Registration(declaration, category, origin, settings))
    return result


def _value_paths(note: NoteDocument, registration: Registration) -> list[Path]:
    declaration = validate_link_declaration(registration.declaration)
    if registration.category is None:
        path = Path(declaration)
        if not path.is_absolute():
            raise NoteResolutionError(f"unknown category or non-absolute target: {declaration}")
        return [path]
    value = declaration.partition(":")[2]
    if not value or PureWindowsPath(value).drive or value.startswith(("/", "\\")) or any(part in {"", ".", ".."} for part in re.split(r"[/\\]", value)):
        raise NoteResolutionError(f"invalid relative declaration value: {declaration}")
    options = registration.settings["filename"]
    if any(fnmatch.fnmatchcase(note.path.name, pattern) or fnmatch.fnmatchcase(PurePosixPath(value).name, pattern) for pattern in options["exclude"]):
        return []
    parts = re.split(r"[/\\]", value)
    parts[-1] = _filename(parts[-1], options["replacements"])
    value = os.path.join(*parts)
    return list(dict.fromkeys(Path(os.path.normpath(template.replace("{value}", value))) for template in registration.settings["addresses"]))


def _filename(name: str, replacements: Iterable[Mapping[str, str]]) -> str:
    for replacement in replacements:
        name = name.replace(replacement["from"], replacement["to"])
    if not name or name in {".", ".."} or any(character in name for character in ("/", "\\", "\x00", "\r", "\n")):
        raise NoteResolutionError(f"filename processing produced an invalid name: {name!r}")
    return name


def _path_key(path: Path) -> str:
    # Resolve parents but not the final link: publication replaces that entry.
    return os.path.normcase(os.path.normpath(str(path.parent.resolve(strict=False) / path.name)))


def _protected_output(path: Path, config: RainConfig, extra_inputs: Iterable[Path] = ()) -> None:
    if not path.is_absolute() or not path.name:
        raise NoteResolutionError(f"output must name an absolute file: {path}")
    real = Path(_path_key(path))
    protected = [Path(root).resolve() for root in config.scopes.values()]
    protected.append(Path(config.index_dir).resolve(strict=False))
    for category in config.link_maps.values():
        protected.extend(Path(root).resolve() for root in category.get("attachments", {}).get("directories", []))
    protected.extend(root.resolve() for root in extra_inputs)
    if any(real == root or root in real.parents or real in root.parents for root in protected):
        raise NoteResolutionError(f"output or backup overlaps a protected input/index: {path}")


def _error(note: NoteDocument, action: str, exc: RainError, registration: Registration | None = None,
           target_path: Path | None = None) -> OperationResult:
    return OperationResult(note.note_id, action, registration.category if registration else None,
                           str(target_path) if target_path is not None else None,
                           "invalid" if isinstance(exc, (ConfigError, NoteResolutionError)) else "error",
                           message=exc.message, error_code=exc.error_code, exit_code=exc.exit_code,
                           declaration=registration.declaration if registration else None,
                           source_path=str(note.path), allowed=False)


def operate_notes(action: str, notes: Iterable[NoteDocument], config: RainConfig, *,
                  categories: Iterable[str] = (), visible_notes: Iterable[NoteDocument] | None = None,
                  selected_scopes: Iterable[str] | None = None) -> BatchResult:
    if action not in {"diff", "distribute"}:
        raise ValueError(f"unknown distribution action: {action}")
    selected = select_scopes(config, selected_scopes)
    wanted = set(categories)
    if wanted - set(config.link_maps):
        raise NoteResolutionError(f"unknown categories: {', '.join(sorted(wanted - set(config.link_maps)))}")
    supplied = list(notes)
    visible = list(visible_notes) if visible_notes is not None else supplied
    results: list[OperationResult] = []
    documents: list[_Artifact] = []
    local_inputs: set[Path] = set()
    for stale in supplied:
        try:
            if stale.scope not in selected:
                raise NoteResolutionError(f"note is outside selected scopes: {stale.note_id}")
            note = read_note(stale.path, root_dir=config.scopes[stale.scope], scope=stale.scope)
            registrations = effective_registrations(note, config)
        except ExcludedNote as exc:
            results.append(OperationResult(stale.note_id, action, None, None, "skipped",
                                           message=exc.message, allowed=False))
            continue
        except RainError as exc:
            results.append(_error(stale, action, exc))
            continue
        for registration in registrations:
            if wanted and registration.category not in wanted:
                continue
            local_inputs.update(Path(root) for root in registration.settings["attachments"]["directories"])
            try:
                paths = _value_paths(note, registration)
                if not paths:
                    results.append(OperationResult(note.note_id, action, registration.category, None, "skipped",
                                                   declaration=registration.declaration, origin=registration.origin))
            except (ConfigError, NoteResolutionError) as exc:
                results.append(_error(note, action, exc, registration))
                continue
            for ordinal, path in enumerate(paths):
                try:
                    extra = [Path(root) for root in registration.settings["attachments"]["directories"]]
                    _protected_output(path, config, extra)
                    backup = registration.settings["write"]["backup"]
                    if backup["enabled"]:
                        _protected_output(Path(backup["directory"]).resolve(strict=False), config, extra)
                    documents.append(_Artifact(note, registration, path, note.path, ordinal=ordinal))
                except RainError as exc:
                    results.append(_error(note, action, exc, registration, path))
                except OSError as exc:
                    results.append(_error(note, action, OperationError(str(exc)), registration, path))
    # Build the corresponding output graph before rewriting references.
    graph = {(str(item.note.path.resolve()), item.registration.category, item.ordinal): item for item in documents}
    assets: list[_Artifact] = []
    asset_catalogs: dict[tuple[Path, ...], dict[str, list[Path]]] = {}
    for document in documents:
        try:
            bom, frontmatter, body = project(document.note, document.path, document.registration.settings)
            body = rewrite_references(body, lambda ref: _rewrite(ref, document, graph, visible, config, selected,
                                                               assets, local_inputs, asset_catalogs))
            body = math_content(body, document.registration.settings["math"])
            document.data = (bom + frontmatter + body).encode("utf-8")
        except RainError as exc:
            document.status = "invalid" if isinstance(exc, NoteResolutionError) else "error"
            document.message = exc.message
        except (OSError, UnicodeError) as exc:
            document.status = "error"
            document.message = str(exc)
    artifacts = [*documents, *assets]
    # A local attachment directory is an input for the entire batch, including
    # outputs belonging to other notes or categories.
    extra_inputs = tuple(local_inputs)
    for artifact in artifacts:
        artifact.protected_inputs = extra_inputs
        try:
            _protected_output(artifact.path, config, extra_inputs)
            backup = artifact.registration.settings["write"]["backup"]
            if backup["enabled"]:
                _protected_output(Path(backup["directory"]).resolve(strict=False), config, extra_inputs)
        except (RainError, OSError) as exc:
            artifact.status, artifact.message = "invalid", str(exc)
    _collisions(artifacts)
    for artifact in artifacts:
        if artifact.status != "ready":
            continue
        try:
            _inspect(artifact)
        except (OSError, UnicodeError) as exc:
            artifact.status, artifact.message = "error", str(exc)
    for document in documents:
        if document.status not in FAILURE_STATUSES and any(asset.status in FAILURE_STATUSES for asset in document.dependencies):
            document.status, document.message = "blocked", "referenced attachment cannot be published"
    # Assets needed only by failed documents must not be published.
    required = {id(asset) for document in documents if document.status not in FAILURE_STATUSES for asset in document.dependencies}
    for artifact in [*assets, *documents]:
        if artifact.kind == "attachment" and id(artifact) not in required:
            if artifact.status in FAILURE_STATUSES:
                results.append(_result(artifact, action))
            continue
        if action == "distribute" and artifact.status not in FAILURE_STATUSES:
            if any(asset.status in FAILURE_STATUSES for asset in artifact.dependencies):
                artifact.status, artifact.message = "blocked", "attachment write failed; document kept"
            elif artifact.status != "identical":
                try:
                    _publish(artifact, config)
                    artifact.status = "changed"
                except RainError as exc:
                    artifact.status = "blocked" if isinstance(exc, NoteResolutionError) else "error"
                    artifact.message = exc.message
                except OSError as exc:
                    artifact.status, artifact.message = "error", str(exc)
            else:
                artifact.status = "unchanged"
        results.append(_result(artifact, action))
    return BatchResult(action, results)


def diff_notes(notes: Iterable[NoteDocument], config: RainConfig, **kwargs: Any) -> BatchResult:
    return operate_notes("diff", notes, config, **kwargs)


def distribute_notes(notes: Iterable[NoteDocument], config: RainConfig, **kwargs: Any) -> BatchResult:
    return operate_notes("distribute", notes, config, **kwargs)


def _rewrite(ref: Reference, document: _Artifact, graph: Mapping[tuple[str, str | None, int], _Artifact],
             visible: list[NoteDocument], config: RainConfig, selected: tuple[str, ...], assets: list[_Artifact],
             local_inputs: set[Path], asset_catalogs: dict[tuple[Path, ...], dict[str, list[Path]]]) -> str:
    destination = (ref.destination if ref.wiki else unquote(ref.destination)).replace("\\(", "(").replace("\\)", ")")
    if not destination or destination.startswith("#") or (re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", destination) and not Path(destination).is_absolute()) or destination.startswith("//"):
        return ref.raw
    path_text, hash_mark, fragment = destination.partition("#")
    suffix = "#" + fragment if hash_mark else ""
    options = document.registration.settings
    # Wiki embeds of extensionless names are embedded notes, not missing files.
    # Standard Markdown also allows extensionless local note destinations.
    suffix_type = Path(path_text).suffix.casefold()
    is_note = ((not ref.image or ref.wiki) and
               (suffix_type == ".md" or not suffix_type or
                (ref.wiki and bool(_note_candidates(path_text, document.note, visible)))))
    if is_note:
        if not options["links"]["rewrite_local"] and not (ref.wiki and options["links"]["notes"] == "markdown"):
            return ref.raw
        candidates = _note_candidates(path_text, document.note, visible)
        if len(candidates) == 1:
            key = (str(candidates[0].path.resolve()), document.registration.category, document.ordinal)
            counterpart = graph.get(key)
            if counterpart is not None:
                if ref.image:
                    document.warnings.append(f"embedded note kept without expansion: {ref.destination}")
                    return ref.raw
                href = os.path.relpath(counterpart.path, document.path.parent).replace(os.sep, "/")
                if ref.wiki and options["links"]["notes"] == "preserve" and not path_text.casefold().endswith(".md") and href.casefold().endswith(".md"):
                    href = href[:-3]
                return _reference_output(ref, href, suffix, options["links"]["notes"])
        document.warnings.append(f"no unique corresponding output for link: {ref.destination}")
        return ref.raw
    if not options["attachments"]["enabled"]:
        return ref.raw
    if not any(fnmatch.fnmatchcase(Path(path_text).name.casefold(), pattern.casefold())
               for pattern in options["attachments"]["include"]):
        return ref.raw
    excluded = {Path(config.index_dir)}
    for planned in graph.values():
        attachment_dir = Path(planned.registration.settings["attachments"]["target_dir"])
        excluded.add(attachment_dir if attachment_dir.is_absolute() else planned.path.parent / attachment_dir)
        backup = planned.registration.settings["write"]["backup"]
        if backup["enabled"]:
            excluded.add(Path(backup["directory"]))
    source = _find_asset(path_text, document.note, options["attachments"], config, selected, excluded, asset_catalogs)
    if source is None:
        return ref.raw
    # Parent-scope lookup can find sources outside the configured input roots.
    # Protect every discovered source across all outputs in this batch.
    local_inputs.add(source)
    name = _filename(source.name, options["attachments"]["replacements"])
    directory = Path(options["attachments"]["target_dir"])
    directory = directory if directory.is_absolute() else document.path.parent / directory
    target = Path(os.path.abspath(directory / name))
    extra = [source, *(Path(root) for root in options["attachments"]["directories"])]
    _protected_output(target, config, extra)
    data = source.read_bytes()
    # Share identical attachments only when publication policy also agrees.
    shared = next((asset for asset in assets if _path_key(asset.path) == _path_key(target)
                   and _path_key(asset.source) == _path_key(source) and asset.data == data
                   and asset.registration.settings["write"] == options["write"]), None)
    asset = shared or _Artifact(document.note, document.registration, target, source, data, "attachment")
    if shared is None:
        assets.append(asset)
    if asset not in document.dependencies:
        document.dependencies.append(asset)
    prefix = options["attachments"]["url_prefix"]
    href = (prefix.rstrip("/") + "/" + name) if prefix is not None else os.path.relpath(target, document.path.parent).replace(os.sep, "/")
    return _reference_output(ref, href, suffix, options["links"]["attachments"])


def _reference_output(ref: Reference, href: str, suffix: str, mode: str) -> str:
    marker = "!" if ref.image else ""
    if ref.wiki and mode == "preserve":
        destination = href + suffix
        if destination == ref.destination:
            return ref.raw
        # Wiki destinations are file names, not URL-encoded paths. Preserve the
        # original visible label by adding an alias when an unaliased link moves.
        return marker + "[[" + destination + "|" + ref.label + "]]"
    destination = quote(href, safe="/:") + ("#" + quote(suffix[1:], safe="-._~!$&'()*+,;=:@/") if suffix else "")
    return f"{marker}[{ref.label}]({destination}{ref.title})"


def _note_candidates(value: str, source: NoteDocument, visible: Iterable[NoteDocument]) -> list[NoteDocument]:
    notes = list(visible)
    wanted = Path(value)
    if wanted.suffix.casefold() != ".md":
        wanted = Path(str(wanted) + ".md")
    relative = wanted if wanted.is_absolute() else source.path.parent / wanted
    exact = [note for note in notes if note.path.resolve() == relative.resolve(strict=False)]
    if exact:
        return exact
    selector = value.removesuffix(".md").replace("\\", "/").casefold()
    return [note for note in notes if note.note_id[:-3].casefold() == selector
            or PurePosixPath(note.note_id).relative_to(note.scope).with_suffix("").as_posix().casefold() == selector
            or ("/" not in selector and note.path.stem.casefold() == selector)]


def _find_asset(value: str, note: NoteDocument, options: Mapping[str, Any], config: RainConfig,
                selected: tuple[str, ...], excluded: Iterable[Path] = (),
                catalogs: dict[tuple[Path, ...], dict[str, list[Path]]] | None = None) -> Path | None:
    if not value or "\x00" in value:
        raise NoteResolutionError("invalid attachment reference")
    parent = Path(config.scopes[note.scope]).resolve().parent
    directories = [Path(directory).resolve() for directory in options["directories"]]
    roots = list(dict.fromkeys([parent, *directories]))
    excluded_roots = sorted({Path(path).resolve(strict=False) for path in excluded})
    unselected = [Path(directory).resolve() for name, directory in config.scopes.items() if name not in selected]
    catalogs = {} if catalogs is None else catalogs

    def contains(root: Path, candidate: Path) -> bool:
        return candidate == root or root in candidate.parents

    def allowed(candidate: Path) -> bool:
        return (any(contains(root, candidate) for root in roots)
                and not any(contains(root, candidate) for root in [*unselected, *excluded_roots]))

    def validate(candidate: Path) -> Path | None:
        absolute = Path(os.path.abspath(candidate))
        if not allowed(absolute):
            return None
        if not candidate.exists() and not candidate.is_symlink():
            return None
        for root in roots:
            if not allowed(root):
                continue
            if contains(root, absolute):
                checked = _validate_candidate(absolute, root, must_exist=True)
                if not allowed(checked):
                    raise NoteResolutionError(f"attachment escapes its allowed range: {candidate}")
                if not checked.is_file():
                    return None
                return checked
        return None

    raw = Path(value)
    relative = Path(os.path.abspath(raw if raw.is_absolute() else note.path.parent / raw))
    if not allowed(relative):
        return None
    direct = validate(relative)
    if direct is not None:
        return direct
    if relative.is_dir():
        return None
    candidates: set[Path] = set()
    if not raw.is_absolute():
        if ".." in raw.parts:
            raise NoteResolutionError(f"attachment not found: {value}")
        for root in roots:
            if not allowed(root):
                continue
            checked = validate(root / raw)
            if checked:
                candidates.add(checked)
            if len(raw.parts) == 1:
                key = (root, *unselected, *excluded_roots)
                if key not in catalogs:
                    catalog: dict[str, list[Path]] = {}
                    for current, subdirs, filenames in os.walk(root, followlinks=False):
                        current_path = Path(current)
                        subdirs[:] = [name for name in subdirs if allowed(current_path / name)
                                      and not _is_link_or_reparse(current_path / name)]
                        for name in filenames:
                            catalog.setdefault(os.path.normcase(name), []).append(current_path / name)
                    catalogs[key] = catalog
                for candidate in catalogs[key].get(os.path.normcase(raw.name), []):
                    checked = validate(candidate)
                    if checked:
                        candidates.add(checked)
    if len(candidates) != 1:
        raise NoteResolutionError(f"attachment {'not found' if not candidates else 'is ambiguous'}: {value}")
    return candidates.pop()


def _collisions(artifacts: list[_Artifact]) -> None:
    keys = [_path_key(item.path) for item in artifacts]
    for index, left in enumerate(artifacts):
        for other_index in range(index + 1, len(artifacts)):
            right = artifacts[other_index]
            if keys[index] == keys[other_index] or Path(keys[index]) in Path(keys[other_index]).parents or Path(keys[other_index]) in Path(keys[index]).parents:
                left.status = right.status = "collision"
                left.message = right.message = f"output path collision: {left.path} / {right.path}"


def _snapshot(path: Path) -> tuple[int, ...] | None:
    try:
        value = path.lstat()
    except FileNotFoundError:
        return None
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_mode, value.st_nlink)


def _inspect(artifact: _Artifact) -> None:
    snapshot = artifact.snapshot = _snapshot(artifact.path)
    write = artifact.registration.settings["write"]
    if snapshot is None:
        artifact.status = "missing"
    elif stat.S_ISLNK(snapshot[4]):
        artifact.status = "symlink"
    elif not stat.S_ISREG(snapshot[4]):
        artifact.status, artifact.message = "invalid", "target is not a regular file"
        return
    else:
        artifact.current = artifact.path.read_bytes()
        artifact.status = "hardlink" if snapshot[5] > 1 else "identical" if artifact.current == artifact.data else "different"
    if artifact.status == "identical":
        return
    if snapshot is not None and not write["overwrite"]:
        artifact.status, artifact.message = "blocked", "overwrite is disabled; existing target kept"
        return
    if not artifact.path.parent.is_dir() and not write["create_parents"]:
        artifact.status, artifact.message = "blocked", "parent directory is missing and create_parents is disabled"


def _publish(artifact: _Artifact, config: RainConfig) -> None:
    options = artifact.registration.settings
    extra = artifact.protected_inputs
    _protected_output(artifact.path, config, extra)
    if _snapshot(artifact.path) != artifact.snapshot:
        raise NoteResolutionError("target changed after inspection; existing target kept")
    backup = options["write"]["backup"]
    if artifact.snapshot is not None and backup["enabled"]:
        digest = hashlib.sha256(_path_key(artifact.path).encode()).hexdigest()
        version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex
        destination = Path(backup["directory"]) / digest / version / artifact.path.name
        payload = artifact.current
        if stat.S_ISLNK(artifact.snapshot[4]):
            destination = destination.with_name(destination.name + ".symlink.json")
            payload = json.dumps({"kind": "symlink", "target_path": str(artifact.path), "link_target": os.readlink(artifact.path)}, ensure_ascii=False).encode("utf-8")
        _protected_output(destination, config, extra)
        destination.parent.mkdir(parents=True, exist_ok=True)
        _atomic_bytes(destination, payload or b"", overwrite=False)
        artifact.backup_path = str(destination)
    if options["write"]["create_parents"]:
        artifact.path.parent.mkdir(parents=True, exist_ok=True)
    if _snapshot(artifact.path) != artifact.snapshot:
        raise NoteResolutionError("target changed before replacement; existing target kept")
    _protected_output(artifact.path, config, extra)
    _atomic_bytes(artifact.path, artifact.data, overwrite=artifact.snapshot is not None)


def _rename_new(source: str, destination: Path) -> None:
    """Atomically install a new file, refusing a concurrently created target."""
    if os.name == "nt":
        os.rename(source, destination)
        return
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(library, "renameat2"):
        rename = library.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        # AT_FDCWD and RENAME_NOREPLACE; no link-based fallback.
        result = rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    elif sys.platform == "darwin" and hasattr(library, "renamex_np"):
        rename = library.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        result = rename(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "atomic creation without overwrite is unavailable")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _atomic_bytes(path: Path, data: bytes, *, overwrite: bool = True) -> None:
    temporary: str | None = None
    try:
        mode = 0o644
        if os.path.lexists(path) and not path.is_symlink():
            mode = stat.S_IMODE(path.stat().st_mode)
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".projecter-tmp", delete=False) as handle:
            temporary = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        if overwrite:
            os.replace(temporary, path)
        else:
            _rename_new(temporary, path)
        temporary = None
    except OSError as exc:
        raise OperationError(f"cannot atomically write {path}: {exc}") from exc
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass


def _result(artifact: _Artifact, action: str) -> OperationResult:
    failure = artifact.status in FAILURE_STATUSES
    differences: tuple[str, ...] = ()
    if action == "diff" and artifact.kind == "markdown" and artifact.status not in {"identical", "invalid", "collision", "error"}:
        current = artifact.current or b""
        differences = tuple(difflib.unified_diff(current.decode("utf-8", errors="replace").splitlines(keepends=True), artifact.data.decode("utf-8").splitlines(keepends=True), fromfile="target", tofile="note->target"))
    return OperationResult(artifact.note.note_id, action, artifact.registration.category, str(artifact.path), artifact.status,
                           changed=artifact.status == "changed", message=artifact.message,
                           error_code=(OperationError.error_code if artifact.status == "error" else NoteResolutionError.error_code) if failure else None,
                           exit_code=(OperationError.exit_code if artifact.status == "error" else NoteResolutionError.exit_code) if failure else None,
                           declaration=artifact.registration.declaration, source_path=str(artifact.source), diff=differences,
                           artifact_kind=artifact.kind, origin=artifact.registration.origin, allowed=not failure,
                           warnings=tuple(dict.fromkeys(artifact.warnings)), backup_path=artifact.backup_path)
