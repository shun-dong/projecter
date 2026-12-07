from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

import projecter.cli as cli_module
import projecter.config as config_module
from projecter.errors import (
    IndexStateError,
    NoteResolutionError,
    OperationError,
)
from projecter.models import NoteDocument
from projecter.distribution import BatchResult, OperationResult


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _document(tmp_path: Path, *, scope: str = "notes") -> NoteDocument:
    content = "---\nproject:\n  - readme:rain\n---\n# 雨\n\n知识\n"
    return NoteDocument(
        path=tmp_path / scope / "雨.md",
        note_id=f"{scope}/雨.md",
        scope=scope,
        metadata={"project": ["readme:rain"]},
        raw_frontmatter="---\nproject:\n  - readme:rain\n---\n",
        body="# 雨\n\n知识\n",
        content=content,
    )


def test_root_help_shows_only_current_commands(runner: CliRunner) -> None:
    result = runner.invoke(cli_module.cli, ["--help"])
    assert result.exit_code == 0
    assert set(cli_module.cli.commands) == {"config", "diff", "distribute", "link", "list", "read"}
    for name in cli_module.cli.commands:
        assert any(line.lstrip().startswith(name + " ") for line in result.output.splitlines())
        assert runner.invoke(cli_module.cli, [name, "--help"]).exit_code == 0


@pytest.mark.parametrize("command", ["diff", "distribute"])
@pytest.mark.parametrize(
    "target_args",
    [[], ["Public/note.md", "--all"]],
    ids=["neither", "both"],
)
def test_note_and_all_require_exactly_one_target(
    runner: CliRunner, command: str, target_args: list[str]
) -> None:
    result = runner.invoke(cli_module.cli, [command, *target_args])

    assert result.exit_code == 2
    assert "exactly one of NOTE or --all is required" in result.output


@pytest.mark.parametrize("command", ["diff", "distribute"])
def test_legacy_target_kind_flags_are_rejected(
    runner: CliRunner, command: str
) -> None:
    result = runner.invoke(
        cli_module.cli,
        [command, "Public/note.md", "--skill", "--readme"],
    )

    assert result.exit_code == 2
    assert "No such option" in result.output


def test_json_success_is_unicode_and_stdout_only(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    document = _document(tmp_path)
    monkeypatch.setattr(cli_module, "load_config", lambda: object())
    monkeypatch.setattr(cli_module, "resolve_note", lambda *_: document)

    result = runner.invoke(cli_module.cli, ["--json", "read", "雨"])

    assert result.exit_code == 0
    assert result.stderr == ""
    assert "雨" in result.stdout
    assert "\\u96e8" not in result.stdout
    payload = json.loads(result.stdout)
    assert payload["note"]["note_id"] == "notes/雨.md"
    assert payload["note"]["content"] == document.content


def test_json_read_serializes_yaml_native_metadata_types(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    base = _document(tmp_path)
    document = NoteDocument(
        path=base.path,
        note_id=base.note_id,
        scope=base.scope,
        metadata={"created": date(2026, 8, 5), "labels": {"雨", "rag"}},
        raw_frontmatter=base.raw_frontmatter,
        body=base.body,
        content=base.content,
    )
    monkeypatch.setattr(cli_module, "load_config", lambda: object())
    monkeypatch.setattr(cli_module, "resolve_note", lambda *_: document)

    result = runner.invoke(cli_module.cli, ["--json", "read", "雨"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["note"]["metadata"]["created"] == "2026-08-05"
    assert payload["note"]["metadata"]["labels"] == ["rag", "雨"]


def test_json_error_is_structured_and_stderr_only(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "load_config", lambda: object())
    monkeypatch.setattr(
        cli_module,
        "resolve_note",
        lambda *_: (_ for _ in ()).throw(
            NoteResolutionError("ambiguous note", details={"matches": 2})
        ),
    )

    result = runner.invoke(cli_module.cli, ["--json", "read", "note"])

    assert result.exit_code == 4
    assert result.stdout == ""
    assert json.loads(result.stderr) == {
        "error": {
            "code": "note_error",
            "details": {"matches": 2},
            "message": "ambiguous note",
        }
    }


@pytest.mark.parametrize(
    ("exception", "expected_code", "expected_label"),
    [
        (NoteResolutionError("missing"), 4, "note_error"),
        (OperationError("provider unavailable"), 6, "operation_error"),
    ],
)
def test_read_domain_failures_use_fixed_exit_codes(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    expected_code: int,
    expected_label: str,
) -> None:
    monkeypatch.setattr(cli_module, "load_config", lambda: object())
    monkeypatch.setattr(
        cli_module,
        "resolve_note",
        lambda *_: (_ for _ in ()).throw(exception),
    )

    result = runner.invoke(cli_module.cli, ["read", "note"])

    assert result.exit_code == expected_code
    assert f"Error [{expected_label}]" in result.stderr


def test_all_command_help_grammars_are_installed(runner: CliRunner) -> None:
    commands = (
        "diff",
        "list",
        "read",
        "distribute",
        "link",
        "config",
    )
    for command in commands:
        result = runner.invoke(cli_module.cli, [command, "--help"])
        assert result.exit_code == 0, (command, result.output)
        assert result.output.startswith(f"Usage: cli {command}")


def test_view_is_not_retained_as_an_alias(runner: CliRunner) -> None:
    result = runner.invoke(cli_module.cli, ["view", "--help"])

    assert result.exit_code == 2
    assert "No such command 'view'" in result.stderr


def test_sync_is_not_retained_as_an_alias(runner: CliRunner) -> None:
    result = runner.invoke(cli_module.cli, ["sync", "--help"])

    assert result.exit_code == 2
    assert "No such command 'sync'" in result.stderr
