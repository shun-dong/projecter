from __future__ import annotations

import json

import click
from click.testing import CliRunner

from projecter.cli_support import CLIContext, guarded, require_target
from projecter.errors import ConfigError


def test_target_validation() -> None:
    require_target("Public/a.md", False)
    require_target(None, True)

    for note, all_notes in [(None, False), ("a", True)]:
        try:
            require_target(note, all_notes)
        except click.UsageError:
            pass
        else:  # pragma: no cover - assertion branch
            raise AssertionError("invalid target combination was accepted")


def test_guarded_json_error_contract() -> None:
    @click.command()
    @guarded
    def command() -> None:
        raise ConfigError("missing config", details={"key": "scopes"})

    result = CliRunner().invoke(
        command, obj=CLIContext(scopes=("public",), json_output=True)
    )
    assert result.exit_code == 3
    payload = json.loads(result.stderr)
    assert payload == {
        "error": {
            "code": "config_error",
            "details": {"key": "scopes"},
            "message": "missing config",
        }
    }
