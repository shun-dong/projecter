import json

import pytest
from click.testing import CliRunner

import projecter.cli as cli
from projecter.config import config_get, config_set, config_show, load_config, save_config
from projecter.errors import ConfigError


@pytest.fixture
def config_file(rain_config, tmp_path, monkeypatch):
    data = rain_config.to_dict()
    data.pop("embedding")
    data["link_maps"] = {
        "blog": {"addresses": [str(tmp_path / "out" / "{value}.md")], "scopes": ["notes"]}
    }
    path = tmp_path / "config.json"
    save_config(data, path)
    monkeypatch.setattr(cli, "load_config", lambda: load_config(path))
    return path


def test_nonvector_commands_use_real_files_without_embedding(config_file, make_note, tmp_path):
    note = make_note("雨.md", body="# 雨\n真实内容\n")
    source = note.path.read_bytes()
    runner = CliRunner()
    for args in (
        ["read", "雨"], ["list"],
        ["diff", "--all"], ["distribute", "--all"], ["distribute", "--all"],
    ):
        result = runner.invoke(cli.cli, ["--json", *args])
        assert result.exit_code == 0, result.output
    assert (tmp_path / "out" / "雨.md").read_bytes() == source
    assert note.path.read_bytes() == source
    result = runner.invoke(cli.cli, ["link", "雨", "blog:custom"])
    assert result.exit_code == 0, result.output
    assert "blog:custom" in note.path.read_text(encoding="utf-8")
    config = load_config(config_file)
    assert config.embedding is None
    assert "embedding" not in config.to_dict()
    assert "embedding" not in config_show(config_file)
    save_config(config, config_file)
    assert "embedding" not in json.loads(config_file.read_text(encoding="utf-8"))
