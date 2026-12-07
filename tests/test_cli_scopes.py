import json

import pytest
from click.testing import CliRunner

import projecter.cli as cli
from projecter.distribution import BatchResult, OperationResult
from projecter.errors import ConfigError


@pytest.fixture
def runner(monkeypatch, rain_config):
    monkeypatch.setattr(cli, "load_config", lambda: rain_config)
    return CliRunner()


@pytest.mark.parametrize("selection,expected", [([], ["notes/a.md"]), (["work"], ["work/b.md"]), (["notes,work,notes"], ["notes/a.md", "work/b.md"])])
def test_positional_scopes_and_defaults(runner, make_note, selection, expected):
    make_note("a.md")
    make_note("b.md", scope="work")
    result = runner.invoke(cli.cli, ["--json", *selection, "list"])
    assert result.exit_code == 0, result.output
    assert [note["note_id"] for note in json.loads(result.stdout)["notes"]] == expected
    assert result.stderr == ""


def test_list_shows_effective_registration_origins(runner, rain_config, make_note, tmp_path):
    rain_config.link_maps["blog"] = {"addresses": [str(tmp_path / "out" / "{value}.md")], "scopes": ["notes"]}
    make_note("a.md")
    make_note("b.md", metadata={"project": ["blog:custom"]})
    result = runner.invoke(cli.cli, ["--json", "list"])
    assert result.exit_code == 0, result.output
    notes = json.loads(result.stdout)["notes"]
    assert notes[0]["registrations"] == [{"target": "blog:a", "origin": "scope"}]
    assert notes[1]["registrations"] == [{"target": "blog:custom", "origin": "explicit"}]
    human = runner.invoke(cli.cli, ["list"])
    assert "[scope]" in human.stdout and "[explicit]" in human.stdout


def test_invalid_metadata_excludes_only_its_note(runner, rain_config, make_note, tmp_path):
    output = tmp_path / "out"
    rain_config.link_maps["blog"] = {"addresses": [str(output / "{value}.md")], "scopes": ["notes"]}
    make_note("a.md")
    make_note("b.md", metadata={"project": "blog:b"})
    result = runner.invoke(cli.cli, ["--json", "list"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert [n["note_id"] for n in payload["notes"]] == ["notes/a.md"]
    assert [n["note_id"] for n in payload["skipped"]] == ["notes/b.md"]
    for command in ("diff", "distribute"):
        result = runner.invoke(cli.cli, ["--json", command, "--all"])
        assert result.exit_code == 0, result.output
        b, = [r for r in json.loads(result.output)["results"] if r["note_id"] == "notes/b.md"]
        assert b["status"] == "skipped" and not b["allowed"]
    assert (output / "a.md").is_file() and not (output / "b.md").exists()


@pytest.mark.parametrize("args", [["unknown", "list"], ["notes,,work", "list"], ["--flow", "list"], ["--public", "read", "x"]])
def test_bad_scope_and_removed_flags_use_json_error(runner, args):
    result = runner.invoke(cli.cli, ["--json", *args])
    assert result.exit_code in {2, 3}
    assert result.stdout == ""
    assert "error" in json.loads(result.stderr)


def test_collect_is_removed(runner):
    result = runner.invoke(cli.cli, ["collect", "--help"])
    assert result.exit_code == 2
    assert "No such command" in result.stderr


def test_category_filter_default_overwrite_policy_and_partial_exit(runner, make_note, rain_config, tmp_path):
    rain_config.link_maps.update({name: {"addresses": [str(tmp_path / name / "{value}.md")], "scopes": ["notes"]} for name in ("blog", "skill")})
    note = make_note("雨.md", body="first\n")
    result = runner.invoke(cli.cli, ["--json", "distribute", "--all", "--category", "blog"])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "skill").exists()
    note.path.write_text("changed\n", encoding="utf-8")
    result = runner.invoke(cli.cli, ["--json", "distribute", "--all", "--category", "blog"])
    assert result.exit_code == 4
    assert json.loads(result.stdout)["results"][0]["status"] == "blocked"
    assert (tmp_path / "blog" / "雨.md").read_text(encoding="utf-8") == "first\n"
    make_note("another.md")
    result = runner.invoke(cli.cli, ["--json", "distribute", "--all", "--category", "blog"])
    assert result.exit_code == 7


def test_unknown_category_is_error(runner, make_note):
    make_note()
    result = runner.invoke(cli.cli, ["distribute", "--all", "--category", "absent"])
    assert result.exit_code == 4


def test_diff_hides_identical_and_unresolved_link_noise_but_keeps_diagnostics(runner, rain_config, make_note, tmp_path):
    rain_config.link_maps['blog'] = {
        'addresses': [str(tmp_path / 'out/{value}.md')], 'scopes': ['notes'],
        'links': {'rewrite_local': True},
    }
    note = make_note('first.md', body='[[missing]]\n![[other]]\n')
    make_note('other.md', body='other\n')
    published = runner.invoke(cli.cli, ['distribute', '--all'])
    assert published.exit_code == 0, published.output
    assert 'no unique corresponding output for link:' in published.stderr
    compared = runner.invoke(cli.cli, ['diff', '--all'])
    assert compared.exit_code == 0, compared.output
    assert '[identical]' not in compared.output
    assert 'no unique corresponding output for link:' not in compared.output
    assert compared.stdout == 'diff: changed=0, failures=0\n'
    assert 'embedded note kept without expansion: other' in compared.stderr
    assert 'notes/first.md' in compared.stderr
    structured = runner.invoke(cli.cli, ['--json', 'diff', '--all'])
    results = json.loads(structured.stdout)['results']
    assert structured.exit_code == 0, structured.output
    assert all(item['status'] == 'identical' for item in results)
    assert 'no unique corresponding output for link: missing' in results[0]['warnings']
    note.path.write_text('changed\n[[missing]]\n![[other]]\n', encoding='utf-8')
    blocked = runner.invoke(cli.cli, ['diff', '--all'])
    assert blocked.exit_code == 7, blocked.output
    assert '[blocked]' in blocked.stderr and 'content diff:' in blocked.stderr
    assert '+changed' in blocked.stderr
    assert 'embedded note kept without expansion: other' in blocked.stderr
    assert '[identical]' not in blocked.output
    assert 'no unique corresponding output for link:' not in blocked.output


def test_batch_failure_codes_preserve_full_and_partial_failures():
    failed = OperationResult("notes/a.md", "distribute", "blog", "a", "blocked", exit_code=4)
    success = OperationResult("notes/b.md", "distribute", "blog", "b", "unchanged")
    assert cli._batch_failure_exit_code(BatchResult("distribute", [failed])) == 4
    assert cli._batch_failure_exit_code(BatchResult("distribute", [failed, success])) == 7


def test_missing_config_is_fail_closed(runner, monkeypatch):
    def fail():
        raise ConfigError("missing config")
    monkeypatch.setattr(cli, "load_config", fail)
    result = runner.invoke(cli.cli, ["--json", "list"])
    assert result.exit_code == 3
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "config_error"


@pytest.mark.parametrize("metadata", [
    {"rain": ["blog:old"]},
    {"rain_settings": {"blog": {"enabled": False}}},
    {"project": ["blog:new"], "rain": ["blog:old"]},
])
def test_legacy_fields_block_scope_publication_and_link(runner, rain_config, make_note, tmp_path, metadata):
    out = tmp_path / "output"
    rain_config.link_maps["blog"] = {"addresses": [str(out / "{value}.md")], "scopes": ["notes"]}
    note = make_note(metadata=metadata)
    original = note.path.read_bytes()
    for args in (["diff", "--all"], ["distribute", "--all"], ["link", "note", "blog:new"]):
        result = runner.invoke(cli.cli, args)
        assert result.exit_code == 4, result.output
        assert "legacy field" in result.output
    assert not out.exists()
    assert note.path.read_bytes() == original
