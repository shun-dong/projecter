"""Command-line interface for projecter."""

from __future__ import annotations

from typing import Any

import click

from . import __version__
from .cli_support import (
    CLIContext,
    ProjecterGroup,
    as_jsonable,
    guarded,
    require_target,
)
from .config import config_get, config_set, config_show, load_config
from .errors import NoteResolutionError
from .models import NoteDocument
from .notes import (
    discover_notes,
    resolve_discovered_note,
    resolve_note,
    select_scopes,
)
from .output import emit_json, json_text
from .linking import register_note_links
from .distribution import (
    ExcludedNote,
    BatchResult,
    OperationResult,
    operate_notes,
    effective_registrations,
    FAILURE_STATUSES,
)


@click.group(
    cls=ProjecterGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=(
        "Distribute local Markdown notes to configured targets.\n\n"
        "Select comma-separated SCOPE names before COMMAND, or use configured defaults."
    ),
)
@click.option("--json", "json_output", is_flag=True, help="Emit stable JSON results.")
@click.version_option(version=__version__, prog_name="projecter")
@click.pass_context
def cli(ctx: click.Context, json_output: bool) -> None:
    """projecter [OPTIONS] [SCOPES] COMMAND ..."""
    ctx.obj = CLIContext(scopes=ctx.meta.get("requested_scopes"), json_output=json_output)


@cli.command("read", short_help="[read] Display the current full Markdown note.")
@click.argument("note")
@click.pass_obj
@guarded
def read_command(context: CLIContext, note: str) -> None:
    """Display NOTE from the live vault rather than the vector-index snapshot."""

    config = load_config()
    document = resolve_note(config, context.scopes, note)
    if context.json_output:
        emit_json({"note": _note_payload(document, include_content=True)})
    else:
        click.echo(document.content, nl=False)


@cli.command("list", short_help="[read] List visible notes and registrations.")
@click.pass_obj
@guarded
def list_command(context: CLIContext) -> None:
    """List every Markdown NOTE in the explicitly selected scopes."""

    config = load_config()
    selected_scope = select_scopes(config, context.scopes)
    scope_order = {
        physical_scope: position
        for position, physical_scope in enumerate(selected_scope)
    }
    documents = sorted(
        discover_notes(config, selected_scope),
        key=lambda note: (
            scope_order[note.scope],
            note.note_id.casefold(),
            note.note_id,
        ),
    )
    notes = []
    skipped = []
    for document in documents:
        try:
            notes.append(_list_note_payload(document, config))
        except ExcludedNote as exc:
            skipped.append({"note_id": document.note_id, "reason": exc.message})

    if context.json_output:
        emit_json({"scopes": list(selected_scope), "notes": notes, **({"skipped": skipped} if skipped else {})})
        return

    for item in skipped:
        click.echo(f"[skipped] {item['note_id']}: {item['reason']}", err=True)
    for note in notes:
        registrations = ",".join(note["project"]) or "-"
        origins = ",".join(item["origin"] for item in note["registrations"]) or "-"
        click.echo(f"{note['scope']}  {registrations}  {note['note_id']}  [{origins}]")


def _note_selection_options(function: Any) -> Any:
    function = click.option("--all", "all_notes", is_flag=True, help="Select all visible notes.")(
        function
    )
    function = click.argument("note", required=False)(function)
    return function


def _run_content_operation(action: str, context: CLIContext, note: str | None, all_notes: bool, categories: tuple[str, ...]) -> None:
    require_target(note, all_notes)
    config = load_config()
    scopes = select_scopes(config, context.scopes)
    visible = discover_notes(config, scopes)
    documents = visible if all_notes else [resolve_discovered_note(visible, scopes, note or "")]
    result = operate_notes(action, documents, config, categories=categories, visible_notes=visible, selected_scopes=scopes)
    _emit_batch(context, result)
    exit_code = _batch_failure_exit_code(result)
    if exit_code is not None:
        raise click.exceptions.Exit(exit_code)


@cli.command("diff", short_help="[read] Compare final outputs and publication policy.")
@_note_selection_options
@click.option("--category", "categories", multiple=True, help="Only inspect these categories.")
@click.pass_obj
@guarded
def diff_command(context: CLIContext, note: str | None, all_notes: bool, categories: tuple[str, ...]) -> None:
    _run_content_operation("diff", context, note, all_notes, categories)


@cli.command("distribute", short_help="Publish projected content as ordinary files.")
@_note_selection_options
@click.option("--category", "categories", multiple=True, help="Only publish these categories.")
@click.pass_obj
@guarded
def distribute_command(context: CLIContext, note: str | None, all_notes: bool, categories: tuple[str, ...]) -> None:
    _run_content_operation("distribute", context, note, all_notes, categories)


@cli.command(
    "link",
    short_help="Register targets in note YAML.",
)
@click.argument("note")
@click.argument("targets", nargs=-1, required=True)
@click.pass_obj
@guarded
def link_command(
    context: CLIContext,
    note: str,
    targets: tuple[str, ...],
) -> None:
    """Add TARGET declarations without inspecting their destinations."""

    config = load_config()
    document = resolve_note(config, context.scopes, note)
    result = register_note_links(document, targets)
    if context.json_output:
        emit_json({"action": "link", "result": result.to_dict()})
        return
    state = "changed" if result.changed else "unchanged"
    click.echo(
        f"link: {state}; added={len(result.added)}; targets={len(result.targets)}"
    )
    for declaration in result.added:
        click.echo(f"[added] {declaration}")


@cli.group(
    "config",
    short_help="Inspect or update projecter configuration.",
)
def config_group() -> None:
    """Inspect or atomically update the current user's projecter configuration."""


@config_group.command("get")
@click.argument("key")
@click.pass_obj
@guarded
def config_get_command(context: CLIContext, key: str) -> None:
    """Get one effective dotted configuration KEY."""

    value = config_get(key)
    if context.json_output:
        emit_json({"key": key, "value": as_jsonable(value)})
    elif isinstance(value, (dict, list)):
        click.echo(json_text(as_jsonable(value)))
    else:
        click.echo(str(value))


@config_group.command("set")
@click.argument("key")
@click.argument("value")
@click.pass_obj
@guarded
def config_set_command(context: CLIContext, key: str, value: str) -> None:
    """Validate, set and atomically save one dotted configuration KEY VALUE."""

    effective = config_set(key, value)
    current = config_get(key)
    if context.json_output:
        emit_json(
            {
                "key": key,
                "value": as_jsonable(current),
                "config": as_jsonable(effective),
            }
        )
    else:
        click.echo(f"{key} = {current}")


@config_group.command("show")
@click.pass_obj
@guarded
def config_show_command(context: CLIContext) -> None:
    """Show the effective configuration, including defaults."""

    value = as_jsonable(config_show())
    if context.json_output:
        emit_json({"config": value})
    else:
        click.echo(json_text(value))


def _note_payload(document: NoteDocument, *, include_content: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "note_id": document.note_id,
        "scope": document.scope,
        "path": str(document.path),
        "metadata": as_jsonable(document.metadata),
    }
    if include_content:
        payload["content"] = document.content
    return payload


def _list_note_payload(document: NoteDocument, config: Any) -> dict[str, Any]:
    """Return the canonical declarations without resolving target paths."""

    try:
        registrations = effective_registrations(document, config)
        targets = tuple(item.declaration for item in registrations)
    except ExcludedNote:
        raise
    except NoteResolutionError as exc:
        details = {"note_id": document.note_id}
        if isinstance(exc.details, dict):
            details.update(exc.details)
        raise NoteResolutionError(
            f"invalid target metadata in {document.note_id}: {exc.message}",
            details=details,
        ) from exc

    return {
        "note_id": document.note_id,
        "scope": document.scope,
        "project": list(targets),
        "registrations": [{"target": item.declaration, "origin": item.origin} for item in registrations],
    }


def _emit_batch(context: CLIContext, result: BatchResult) -> None:
    if context.json_output:
        emit_json(result.to_dict())
        return
    click.echo(
        f"{result.action}: changed={result.changed_count}, failures={result.failure_count}"
    )
    for item in result.results:
        warnings = tuple(
            warning for warning in item.warnings
            if result.action != "diff"
            or not warning.startswith("no unique corresponding output for link:")
        )
        if result.action == "diff" and item.status == "identical":
            for warning in warnings:
                click.echo(f"warning: {item.note_id}: {warning}", err=True)
            continue
        is_failure = item.status in FAILURE_STATUSES
        kind = f"/{item.kind}" if item.kind else ""
        item_declaration = getattr(item, "declaration", None)
        declaration = f" [{item_declaration}]" if item_declaration else ""
        if item.target_path:
            target = " -> " + item.target_path
        else:
            target = ""
        click.echo(
            f"[{item.status}] {item.note_id}{kind}{declaration}{target}",
            err=is_failure,
        )
        if item.message:
            click.echo(f"  {item.message}", err=is_failure)
        for warning in warnings:
            click.echo(f"  warning: {warning}", err=True)
        if item.backup_path:
            click.echo(f"  backup: {item.backup_path}")
        item_diff = getattr(item, "diff", ())
        if item_diff:
            click.echo("  content diff:", err=is_failure)
            for line in item_diff:
                click.echo(
                    f"    {line}",
                    nl=not line.endswith("\n"),
                    err=is_failure,
                )


def _batch_failure_exit_code(result: BatchResult) -> int | None:
    """Choose exit status without flattening all failures into ``7``.

    Exit 7 means a genuinely partial or heterogeneous batch.  If every emitted
    result failed for the same domain reason, preserve that underlying public
    exit code so a harness can distinguish NOTE/target (4) from provider/I/O
    (6).  Distribution result types may expose either ``exit_code``
    or ``error_code``; the fallback remains compatible with the current v1
    result dataclasses.
    """

    failures = [
        item
        for item in result.results
        if item.status in FAILURE_STATUSES
    ]
    if not failures:
        return None
    successes = [
        item
        for item in result.results
        if item.status not in FAILURE_STATUSES
    ]
    if successes:
        return 7
    codes = {_operation_failure_exit_code(item) for item in failures}
    if len(codes) == 1:
        return codes.pop()
    return 7


def _operation_failure_exit_code(item: OperationResult) -> int:
    explicit = getattr(item, "exit_code", None)
    if isinstance(explicit, int) and explicit in {4, 5, 6}:
        return explicit

    error_code = getattr(item, "error_code", None)
    mapped = {
        "note_error": 4,
        "target_error": 4,
        "index_error": 5,
        "operation_error": 6,
        "provider_error": 6,
        "io_error": 6,
    }.get(error_code)
    if mapped is not None:
        return mapped

    # A multi-source conflict is a target-selection failure. Metadata, mapping,
    # and collision failures share NOTE/target exit code 4; runtime I/O is 6.
    if item.status in {"blocked", "collision", "invalid"}:
        return 4
    return 6


def main() -> None:
    """Console-script entry point."""

    cli(prog_name="projecter")


__all__ = ["cli", "main"]
