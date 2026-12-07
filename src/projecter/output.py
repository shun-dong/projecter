"""Output helpers shared by the human and agent-facing CLI modes."""

from __future__ import annotations

import json
from typing import Any

import click


def json_text(value: Any) -> str:
    """Serialize a value with deterministic, Unicode-preserving formatting."""

    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def emit_json(value: Any, *, err: bool = False) -> None:
    click.echo(json_text(value), err=err)


def error_payload(code: str, message: str, details: Any | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        payload["error"]["details"] = details
    return payload

