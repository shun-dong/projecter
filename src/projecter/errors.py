"""Stable public error categories for rain's agent-facing CLI."""

from __future__ import annotations

from typing import Any


class RainError(Exception):
    """Base exception carrying a stable machine-readable error contract."""

    exit_code = 6
    error_code = "operation_error"

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class ConfigError(RainError):
    exit_code = 3
    error_code = "config_error"


class NoteResolutionError(RainError):
    exit_code = 4
    error_code = "note_error"


class IndexStateError(RainError):
    exit_code = 5
    error_code = "index_error"


class OperationError(RainError):
    exit_code = 6
    error_code = "operation_error"


class PartialFailure(RainError):
    exit_code = 7
    error_code = "partial_failure"
