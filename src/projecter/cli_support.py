"""Shared Click glue for stable scope, JSON, and error behavior."""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
import sys
from typing import Any, Callable, ParamSpec, TypeVar

import click

from .errors import OperationError, RainError
from .output import emit_json, error_payload


P = ParamSpec("P")
R = TypeVar("R")


@dataclass(frozen=True)
class CLIContext:
    """Global options passed to every command."""

    scopes: tuple[str, ...] | None
    json_output: bool


class ProjecterGroup(click.Group):
    """Root group which keeps Click's usage failures inside projecter's contract.

    Click normally renders parser failures before a command callback (and thus
    before :func:`guarded`) can run.  The root group is the one boundary which
    can reliably see all of those failures, including nested ``config``
    commands.  ``--json`` is intentionally detected from the original argv so
    even a malformed invocation receives a machine-readable error.
    """

    def collect_usage_pieces(self, ctx: click.Context) -> list[str]:
        pieces = super().collect_usage_pieces(ctx)
        pieces.insert(len(pieces) - 1, "[SCOPES]")
        return pieces

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        args = list(args)
        # All root options are flags. The first positional token is either a
        # command, or the comma-separated selection preceding a command.
        first = next((index for index, value in enumerate(args) if not value.startswith("-")), None)
        if (first is not None and args[first] not in self.commands
                and any(not value.startswith("-") for value in args[first + 1:])):
            raw = args.pop(first)
            if not raw or any(not name for name in raw.split(",")):
                raise click.UsageError("scope list must contain nonempty comma-separated names", ctx)
            ctx.meta["requested_scopes"] = tuple(dict.fromkeys(raw.split(",")))
        return super().parse_args(ctx, args)

    def main(  # type: ignore[override]
        self,
        args: list[str] | tuple[str, ...] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        raw_args = list(sys.argv[1:] if args is None else args)
        json_mode = argv_requests_json(raw_args)
        try:
            result = super().main(
                args=raw_args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                windows_expand_args=windows_expand_args,
                **extra,
            )
        except RainError as exc:
            if json_mode:
                emit_json(
                    error_payload(exc.error_code, exc.message, exc.details), err=True
                )
            else:
                click.echo(f"Error [{exc.error_code}]: {exc.message}", err=True)
                if exc.details is not None:
                    click.echo(str(exc.details), err=True)
            if standalone_mode:
                raise SystemExit(exc.exit_code) from exc
            raise
        except click.ClickException as exc:
            if json_mode:
                emit_json(
                    error_payload("usage_error", exc.format_message()), err=True
                )
            else:
                exc.show(file=sys.stderr)
            if standalone_mode:
                raise SystemExit(exc.exit_code) from exc
            raise

        # With standalone_mode disabled Click translates an explicit
        # ``click.Exit`` into its integer status.  Restore normal console-script
        # semantics while retaining the single error-rendering boundary above.
        if isinstance(result, int) and result != 0 and standalone_mode:
            raise SystemExit(result)
        return result


def argv_requests_json(args: list[str] | tuple[str, ...]) -> bool:
    """Return whether argv selected global JSON mode.

    Stop at ``--`` so a literal query or NOTE named ``--json`` is not mistaken
    for the global option.
    """

    for argument in args:
        if argument == "--":
            return False
        if argument == "--json":
            return True
    return False


def guarded(function: Callable[P, R]) -> Callable[P, R]:
    """Translate domain failures into projecter's stable CLI error contract."""

    @wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        context = click.get_current_context().find_root().obj
        json_mode = bool(getattr(context, "json_output", False))
        try:
            return function(*args, **kwargs)
        except RainError as exc:
            if json_mode:
                emit_json(error_payload(exc.error_code, exc.message, exc.details), err=True)
            else:
                click.echo(f"Error [{exc.error_code}]: {exc.message}", err=True)
                if exc.details is not None:
                    click.echo(str(exc.details), err=True)
            raise click.exceptions.Exit(exc.exit_code) from exc
        except (click.ClickException, click.exceptions.Exit):
            raise
        except Exception as exc:  # pragma: no cover - defensive public boundary
            wrapped = OperationError(str(exc) or exc.__class__.__name__)
            if json_mode:
                emit_json(error_payload(wrapped.error_code, wrapped.message), err=True)
            else:
                click.echo(f"Error [{wrapped.error_code}]: {wrapped.message}", err=True)
            raise click.exceptions.Exit(wrapped.exit_code) from exc

    return wrapper


def require_target(note: str | None, all_notes: bool) -> None:
    """Require exactly one of NOTE and --all using Click's usage exit code 2."""

    if bool(note) == bool(all_notes):
        raise click.UsageError("exactly one of NOTE or --all is required")


def as_jsonable(value: Any) -> Any:
    """Recursively turn dataclasses and pathlib values into JSON-safe data."""

    from dataclasses import asdict, is_dataclass
    from datetime import date, datetime, time
    from enum import Enum
    from pathlib import Path

    if is_dataclass(value):
        return as_jsonable(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): as_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [as_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [as_jsonable(item) for item in sorted(value, key=lambda item: str(item))]
    return value
