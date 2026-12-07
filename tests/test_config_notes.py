from __future__ import annotations
import json
import os
import sys
from pathlib import Path
import pytest
import projecter.config as config_module
from projecter.config import DEFAULT_CONFIG, config_set, config_get, config_show, load_config, load_config_data, save_config
from projecter.errors import ConfigError, NoteResolutionError, OperationError
from projecter.notes import parse_note, discover_notes, resolve_note, read_note, select_scopes, validate_note_selector


def test_scopes_are_explicit_independent_and_ambiguous_short_names_fail(rain_config, make_note):
    a = make_note("sub/雨.md")
    b = make_note("雨.md", scope="work")
    assert select_scopes(rain_config) == ("notes",)
    assert select_scopes(rain_config, "work,notes,work") == ("work", "notes")
    assert discover_notes(rain_config) == [a]
    assert resolve_note(rain_config, ("notes",), "雨").note_id == a.note_id
    assert resolve_note(rain_config, ("work",), "雨").note_id == b.note_id
    assert resolve_note(rain_config, ("notes", "work"), "notes/sub/雨") == a
    with pytest.raises(NoteResolutionError, match="ambiguous") as error:
        resolve_note(rain_config, ("notes", "work"), "雨")
    assert error.value.details["candidates"] == ["notes/sub/雨.md", "work/雨.md"]
    with pytest.raises(ConfigError):
        select_scopes(rain_config, "absent")
    with pytest.raises(NoteResolutionError):
        resolve_note(rain_config, ("notes",), "work/雨.md")


def test_new_config_roundtrip_and_nested_settings(rain_config, tmp_path):
    path = tmp_path / "config.json"
    save_config(rain_config, path)
    config_set("link_maps.blog.addresses", json.dumps([str(tmp_path / "output" / "{value}.md")]), path)
    config_set("link_maps.blog.scopes", '["notes"]', path)
    config_set("link_maps.blog.write.overwrite", "true", path)
    config_set("link_maps.blog.content.remove_sections", '["^log$"]', path)
    loaded = load_config(path)
    assert loaded.scopes == rain_config.scopes
    assert loaded.default_scopes == ("notes",)
    assert config_get("link_maps.blog.write.overwrite", path) is True
    assert config_get("link_maps.blog.write.create_parents", path) is True
    assert config_get("link_maps.blog.write.backup.enabled", path) is False
    assert config_get("link_maps.blog.content.remove_sections", path) == ["^log$"]


def test_chinese_scope_name_roundtrips_and_resolves(rain_config, make_note, tmp_path):
    note = make_note("雨.md")
    data = rain_config.to_dict()
    data["scopes"] = {"笔记": str(note.path.parent)}
    data["default_scopes"] = ["笔记"]
    path = tmp_path / "config.json"
    save_config(data, path)
    config = load_config(path)
    assert config_get("scopes.笔记", path) == str(note.path.parent)
    assert resolve_note(config, None, "笔记/雨.md").note_id == "笔记/雨.md"


def test_missing_config_and_partial_setup(tmp_path):
    path = tmp_path / "config.json"
    with pytest.raises(ConfigError, match="does not exist"):
        load_config(path)
    assert config_show(path) == DEFAULT_CONFIG
    config_set("search_limit", "12", path)
    with pytest.raises(ConfigError, match="incomplete"):
        load_config(path)


@pytest.mark.parametrize("key,value", [
    ("vault_dir", "/old"), ("workspace_dir", "/old"),
    ("link_maps.blog", "/old/{value}.md"),
    ("link_maps.blog.write.overwrite", "yes"),
    ("link_maps.blog.surprise", True),
    ("link_maps.blog.content.remove_lines", ["["]),
    ("link_maps.blog.addresses", ["relative/{value}.md"]),
    ("link_maps.blog.addresses", ["/absolute/{unknown}.md"]),
    ("link_maps.blog.frontmatter.set", {"project_settings": {}}),
])
def test_invalid_new_or_legacy_configuration_does_not_write(tmp_path, key, value):
    path = tmp_path / "config.json"
    with pytest.raises(ConfigError):
        config_set(key, value, path)
    assert not path.exists()


@pytest.mark.parametrize("name", ["search", "a,b", "../x", "a/b", ""])
def test_invalid_scope_names(rain_config, tmp_path, name):
    data = rain_config.to_dict()
    data["scopes"] = {name: str(rain_config.scopes["notes"])}
    data["default_scopes"] = [name]
    with pytest.raises(ConfigError):
        save_config(data, tmp_path / "config.json")


def test_scope_overlap_index_overlap_and_unknown_bindings(rain_config, tmp_path):
    data = rain_config.to_dict()
    child = rain_config.scopes["notes"] / "child"
    child.mkdir()
    data["scopes"]["work"] = str(child)
    with pytest.raises(ConfigError, match="overlap"):
        save_config(data, tmp_path / "config.json")
    data = rain_config.to_dict()
    data["index_dir"] = str(rain_config.scopes["notes"])
    with pytest.raises(ConfigError, match="overlap"):
        save_config(data, tmp_path / "config.json")
    data = rain_config.to_dict()
    data["link_maps"] = {"blog": {"addresses": [str(tmp_path / "out" / "{value}.md")], "scopes": ["absent"]}}
    with pytest.raises(ConfigError, match="unknown scope"):
        save_config(data, tmp_path / "config.json")


def test_backup_requires_directory_and_input_isolation(rain_config, tmp_path):
    data = rain_config.to_dict()
    category = {"addresses": [str(tmp_path / "out" / "{value}.md")], "write": {"backup": {"enabled": True}}}
    data["link_maps"] = {"blog": category}
    with pytest.raises(ConfigError, match="requires"):
        save_config(data, tmp_path / "config.json")
    category["write"]["backup"]["directory"] = str(rain_config.scopes["notes"])
    with pytest.raises(ConfigError, match="overlap"):
        save_config(data, tmp_path / "config.json")


def test_discovery_rejects_links_and_bad_utf8(rain_config, make_note):
    note = make_note()
    link = note.path.with_name("link.md")
    try:
        link.symlink_to(note.path)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(NoteResolutionError, match="symlink"):
        discover_notes(rain_config)
    link.unlink()
    note.path.write_bytes(b"\xff")
    with pytest.raises(OperationError):
        discover_notes(rain_config)


def test_read_rejects_escape(rain_config, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    with pytest.raises(NoteResolutionError, match="escapes"):
        read_note(outside, root_dir=rain_config.scopes["notes"], scope="notes")


def test_config_uses_user_directory():
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    assert config_module.CONFIG_PATH == root / "projecter" / "distribution.json"


def test_config_set_rejects_unknown_types_and_missing_directories(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    with pytest.raises(ConfigError, match="unknown configuration key"):
        config_set("embedding.secret", "do-not-store", path)
    with pytest.raises(ConfigError, match="positive integer"):
        config_set("search_limit", "0", path)
    with pytest.raises(ConfigError, match="does not exist"):
        config_set("index_dir", tmp_path / "missing", path)



def test_cross_field_config_validation_does_not_write_invalid_update(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config_set("chunk_size", "200", path)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ConfigError, match="smaller"):
        config_set("chunk_overlap", "200", path)
    assert path.read_text(encoding="utf-8") == before



def test_default_config_is_user_writable(tmp_path, monkeypatch):
    path = tmp_path / "projecter" / "distribution.json"
    monkeypatch.setattr(config_module, "CONFIG_PATH", path)
    config_set("search_limit", "20")
    assert config_get("search_limit") == 20
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_cloud_placeholder_reparse_flag_is_not_treated_as_a_link() -> None:
    class CloudPlaceholder:
        def is_symlink(self) -> bool:
            return False

        def is_junction(self) -> bool:
            return False

        def lstat(self) -> object:
            raise AssertionError("generic reparse attributes must not be inspected")

    from projecter import config as config_module
    from projecter import notes as notes_module

    placeholder = CloudPlaceholder()
    assert not config_module._is_link_or_reparse(placeholder)  # type: ignore[arg-type]
    assert not notes_module._is_link_or_reparse(placeholder)  # type: ignore[arg-type]



def test_frontmatter_is_safely_parsed_and_exact_text_is_preserved() -> None:
    content = (
        "---\r\n"
        "project: rain\r\n"
        "skill: iterator\r\n"
        "aliases: [雨, rain]\r\n"
        "nested:\r\n  enabled: true\r\n"
        "---\r\n"
        "# 标题\r\n正文\r\n"
    )
    note = parse_note(content, note_id="Public/雨.md", scope="public")

    assert note.content == content
    assert note.raw_frontmatter == content[: content.index("# 标题")]
    assert note.body == "# 标题\r\n正文\r\n"
    assert note.metadata["aliases"] == ["雨", "rain"]
    assert note.metadata["nested"] == {"enabled": True}



def test_absent_or_invalid_frontmatter_has_explicit_behavior() -> None:
    plain = "# no metadata\n"
    parsed = parse_note(plain, note_id="Public/plain.md")
    assert parsed.raw_frontmatter is None
    assert parsed.metadata == {}
    assert parsed.body == plain

    with pytest.raises(NoteResolutionError, match="unterminated"):
        parse_note("---\nproject: rain\n", note_id="Public/bad.md")
    with pytest.raises(NoteResolutionError, match="must be a mapping"):
        parse_note("---\n- one\n- two\n---\n", note_id="Public/list.md")
    with pytest.raises(NoteResolutionError, match="invalid YAML"):
        parse_note("---\na: [\n---\n", note_id="Public/yaml.md")



@pytest.mark.parametrize(
    "selector",
    ["", "../secret", "Public/../Private/secret", "/absolute.md", r"C:\secret.md", "a//b"],
)
def test_unsafe_note_selectors_are_rejected(selector: str) -> None:
    with pytest.raises(NoteResolutionError):
        validate_note_selector(selector)
