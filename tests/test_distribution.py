import json
import os
from urllib.parse import unquote
from pathlib import Path

import pytest

import projecter.distribution as distribution
from projecter.categories import merge_settings
from projecter.distribution import diff_notes, distribute_notes, effective_registrations
from projecter.linking import render_target_content
from projecter.notes import discover_notes, parse_note


def category(config, tmp_path, name="blog", **settings):
    value = {"addresses": [str(tmp_path / name / "{value}.md")], "scopes": ["notes"]}
    config.link_maps[name] = merge_settings(value, settings)
    return tmp_path / name


def test_binding_explicit_override_multiple_addresses_and_local_settings(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, addresses=[str(tmp_path / "a" / "{value}.md"), str(tmp_path / "b" / "{value}.md")], content={"remove_sections": ["^log$"]})
    note = make_note("雨.md", body="# log\nkeep\n", metadata={"project": ["blog:rain"], "project_settings": {"blog": {"content": {"remove_sections": []}}}})
    before = note.path.read_bytes()
    registrations = effective_registrations(note, rain_config)
    assert [(item.declaration, item.origin) for item in registrations] == [("blog:rain", "explicit")]
    result = distribute_notes([note], rain_config)
    assert result.ok and result.changed_count == 2
    for root in ("a", "b"):
        assert (tmp_path / root / "rain.md").read_text(encoding="utf-8") == "# log\nkeep\n"
        assert not (tmp_path / root / "雨.md").exists()
    assert note.path.read_bytes() == before


def test_disabled_and_override_only_do_not_create_registrations(rain_config, make_note, tmp_path):
    category(rain_config, tmp_path)
    note = make_note(metadata={"project_settings": {"blog": {"enabled": False}}})
    assert distribute_notes([note], rain_config).results == []
    rain_config.link_maps["blog"]["scopes"] = []
    note = make_note(metadata={"project_settings": {"blog": {"write": {"overwrite": True}}}})
    assert effective_registrations(note, rain_config) == []


@pytest.mark.parametrize("override", [{"scopes": ["work"]}, {"write": {"unexpected": True}}, {"write": {"overwrite": "yes"}}])
def test_invalid_local_settings_are_rejected(rain_config, make_note, tmp_path, override):
    category(rain_config, tmp_path)
    note = make_note(metadata={"project_settings": {"blog": override}})
    result = distribute_notes([note], rain_config)
    assert result.ok and result.results[0].status == "skipped" and not result.results[0].allowed
    assert not (tmp_path / "blog").exists()


def test_overwrite_is_blocked_in_diff_and_distribute_but_identical_is_noop(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path)
    note = make_note(body="old\n")
    first = distribute_notes([note], rain_config)
    target = output / "note.md"
    stamp = target.stat().st_mtime_ns
    assert first.ok
    assert distribute_notes([note], rain_config).results[0].status == "unchanged"
    assert target.stat().st_mtime_ns == stamp
    note.path.write_text("new\n", encoding="utf-8")
    before = list(tmp_path.rglob("*"))
    inspected = diff_notes([note], rain_config)
    assert inspected.results[0].status == "blocked"
    assert not inspected.results[0].allowed and inspected.results[0].diff
    assert list(tmp_path.rglob("*")) == before
    assert distribute_notes([note], rain_config).failure_count == 1
    assert target.read_text() == "old\n"


def test_parent_creation_is_configurable(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, write={"create_parents": False})
    note = make_note()
    assert distribute_notes([note], rain_config).results[0].status == "blocked"
    assert not output.exists()
    output.mkdir()
    assert distribute_notes([note], rain_config).ok


def test_each_overwrite_keeps_a_separate_backup(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, write={"overwrite": True, "backup": {"enabled": True, "directory": str(tmp_path / "backups")}})
    note = make_note(body="one\n")
    assert distribute_notes([note], rain_config).ok
    assert not (tmp_path / "backups").exists()
    backups = []
    for body in ("two\n", "three\n"):
        note.path.write_text(body, encoding="utf-8")
        result = distribute_notes([note], rain_config)
        assert result.ok
        backups.append(Path(result.results[0].backup_path))
    assert backups[0] != backups[1]
    assert [path.read_text() for path in backups] == ["one\n", "two\n"]
    assert (output / "note.md").read_text() == "three\n"


def test_backup_failure_prevents_overwrite(rain_config, make_note, tmp_path, monkeypatch):
    output = category(rain_config, tmp_path, write={"overwrite": True, "backup": {"enabled": True, "directory": str(tmp_path / "backups")}})
    note = make_note(body="new\n")
    output.mkdir()
    target = output / "note.md"
    target.write_text("old\n")
    original = distribution._atomic_bytes
    def fail(path, data, **kwargs):
        if "backups" in path.parts:
            raise OSError("backup failure")
        original(path, data, **kwargs)
    monkeypatch.setattr(distribution, "_atomic_bytes", fail)
    assert distribute_notes([note], rain_config).failure_count == 1
    assert target.read_text() == "old\n"


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_links_require_overwrite_and_materialize_without_changing_source(rain_config, make_note, tmp_path, kind):
    output = category(rain_config, tmp_path)
    output.mkdir()
    note = make_note(body="same\n")
    target = output / "note.md"
    try:
        target.symlink_to(note.path) if kind == "symlink" else os.link(note.path, target)
    except OSError:
        pytest.skip(f"{kind} unavailable")
    assert distribute_notes([note], rain_config).results[0].status == "blocked"
    link_target = os.readlink(target) if kind == "symlink" else None
    before = note.path.read_bytes()
    rain_config.link_maps["blog"]["write"] = {"overwrite": True, "backup": {"enabled": True, "directory": str(tmp_path / "backups")}}
    result = distribute_notes([note], rain_config)
    assert result.ok
    assert not target.is_symlink() and target.stat().st_nlink == 1
    assert note.path.read_bytes() == before
    backup = Path(result.results[0].backup_path)
    if kind == "symlink":
        assert json.loads(backup.read_text())["link_target"] == link_target
    else:
        assert backup.read_bytes() == before and backup.stat().st_nlink == 1


def test_flat_collision_blocks_only_related_outputs(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path)
    notes = [make_note("a/rain.md"), make_note("b/rain.md"), make_note("good.md")]
    result = distribute_notes(notes, rain_config)
    assert result.failure_count == 2 and result.changed_count == 1
    assert not (output / "rain.md").exists()
    assert (output / "good.md").exists()


def test_relative_layout_and_filename_exclusions(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, filename={"layout": "relative", "replacements": [{"from": " ", "to": "_"}], "exclude": ["*+*"]})
    notes = [make_note("a/rain note.md"), make_note("b/rain note.md"), make_note("a/private+.md")]
    result = distribute_notes(notes, rain_config)
    assert result.ok and result.changed_count == 2
    assert (output / "a" / "rain_note.md").exists() and (output / "b" / "rain_note.md").exists()
    assert any(item.status == "skipped" for item in result.results)


def test_atomic_failure_preserves_target_and_other_outputs_continue(rain_config, make_note, tmp_path, monkeypatch):
    output = category(rain_config, tmp_path, write={"overwrite": True})
    output.mkdir()
    target = output / "bad.md"
    target.write_text("old")
    original = os.replace
    def fail(source, destination):
        if Path(destination) == target:
            raise OSError("simulated replacement failure")
        original(source, destination)
    monkeypatch.setattr(os, "replace", fail)
    result = distribute_notes([make_note("bad.md"), make_note("good.md")], rain_config)
    assert result.failure_count == 1 and result.changed_count == 1
    assert target.read_text() == "old"
    assert not list(output.glob("*.projecter-tmp"))


def test_input_index_and_local_backup_paths_are_protected(rain_config, make_note, tmp_path):
    category(rain_config, tmp_path, addresses=[str(rain_config.scopes["work"] / "{value}.md")])
    note = make_note()
    assert distribute_notes([note], rain_config).results[0].status == "invalid"
    rain_config.link_maps["blog"]["addresses"] = [str(rain_config.index_dir / "{value}.md")]
    assert distribute_notes([note], rain_config).results[0].status == "invalid"
    category(rain_config, tmp_path)
    note = make_note(metadata={"project_settings": {"blog": {"write": {"backup": {"enabled": True, "directory": str(rain_config.scopes["work"])}}}}})
    assert distribute_notes([note], rain_config).results[0].status == "invalid"


def test_blog_projection_filters_sections_and_copies_only_surviving_images(rain_config, make_note, tmp_path):
    media = tmp_path / "Media"
    media.mkdir()
    (media / "图 片.png").write_bytes(b"image-data")
    output = category(rain_config, tmp_path,
        filename={"replacements": [{"from": " ", "to": "_"}, {"from": "!", "to": ""}]},
        frontmatter={"remove": ["tags"], "set": {"title": "{output_stem}"}},
        content={"remove_sections": ["(?i)^log\\b"], "remove_lines": ["mdenc"]},
        links={"notes": "markdown", "attachments": "markdown"},
        attachments={"enabled": True, "directories": [str(media)], "replacements": [{"from": " ", "to": "_"}]},
        math={"escape_markdown": True, "escape_template_symbols": True})
    body = '# Main\n![[图 片.png]]\n$A_i + {{x}}$\nmdenc secret\n## log\nhidden\n### sub\n![[missing.png]]\n## Keep\nvisible\n```md\n# log\n$A_i$\n![[code.png]]\nmdenc code\n```\n`$B_i$ ![[inline.png]]`\n'
    note = make_note("Rain Note!.md", body=body, metadata={"tags": ["one"], "keep": True})
    before = note.path.read_bytes()
    inspected = diff_notes([note], rain_config)
    assert inspected.ok and not output.exists()
    result = distribute_notes([note], rain_config)
    assert result.ok, result.to_dict()
    target = output / "Rain_Note.md"
    generated = target.read_text(encoding="utf-8")
    parsed = parse_note(generated)
    assert parsed.metadata == {"keep": True, "title": "Rain_Note"}
    assert "images/图_片.png" in unquote(generated) and "$A&#95;i &#43; &#123;&#123;x&#125;&#125;$" in generated
    assert "hidden" not in generated and "mdenc secret" not in generated
    assert "## Keep\nvisible" in generated
    assert "mdenc code" in generated and "$A_i$" in generated and "`$B_i$ ![[inline.png]]`" in generated
    assert (output / "images" / "图_片.png").read_bytes() == b"image-data"
    assert note.path.read_bytes() == before


def test_attachment_missing_prevents_document_and_preserves_other_files(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    output.mkdir()
    unrelated = output / "unrelated.txt"
    unrelated.write_text("keep")
    result = distribute_notes([make_note(body="![[missing.png]]\n"), make_note("good.md")], rain_config)
    assert result.failure_count == 1 and result.changed_count == 1
    assert not (output / "note.md").exists() and unrelated.read_text() == "keep"


def test_attachment_lookup_ambiguity_and_direct_relative_priority(rain_config, make_note, tmp_path):
    directories = [tmp_path / name for name in ("media1", "media2")]
    for directory in directories:
        directory.mkdir()
        (directory / "a.png").write_bytes(directory.name.encode())
    output = category(rain_config, tmp_path, attachments={"enabled": True, "directories": list(map(str, directories))}, links={"notes": "markdown", "attachments": "markdown"})
    note = make_note(body="![label](a.png)\n")
    assert distribute_notes([note], rain_config).failure_count == 1
    (note.path.parent / "a.png").write_bytes(b"nearby")
    result = distribute_notes([note], rain_config)
    assert result.ok
    assert (output / "images" / "a.png").read_bytes() == b"nearby"


def test_shared_assets_deduplicate_and_different_assets_collide(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    (rain_config.scopes["notes"] / "a.png").write_bytes(b"image")
    notes = [make_note("one.md", body="![[a.png]]"), make_note("two.md", body="![[a.png]]")]
    result = distribute_notes(notes, rain_config)
    assert result.ok and result.changed_count == 3
    assert sum(item.artifact_kind == "attachment" for item in result.results) == 1
    third = make_note("sub/third.md", body="![[a.png]]")
    (third.path.parent / "a.png").write_bytes(b"different")
    rain_config.link_maps["blog"]["write"] = {"overwrite": True}
    result = distribute_notes([notes[0], third], rain_config)
    assert not result.ok
    assert (output / "images" / "a.png").read_bytes() == b"image"


def test_local_links_follow_publication_graph_and_unknown_links_stay(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, links={"notes": "markdown", "attachments": "markdown", "rewrite_local": True}, filename={"replacements": [{"from": " ", "to": "_"}]})
    one = make_note("one.md", body='[[other note|Alias]]\n[Second](other%20note.md#Part)\n[[missing]]\n`[[other note]]`\n[Web](https://example.com/a.md)\n')
    two = make_note("other note.md")
    result = distribute_notes([one, two], rain_config)
    assert result.ok
    content = (output / "one.md").read_text()
    assert "[Alias](other_note.md)" in content and "[Second](other_note.md#Part)" in content
    assert "[[missing]]" in content and "`[[other note]]`" in content
    assert "https://example.com/a.md" in content
    assert result.results[0].warnings


def test_bom_crlf_and_unrelated_yaml_survive_projection(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path)
    note = make_note()
    content = '\ufeff---\r\n# comment\r\ntitle: Rain # inline\r\nproject_settings:\r\n  blog:\r\n    write:\r\n      overwrite: true\r\nproject: [blog:rain]\r\n---\r\nbody\r\n'
    note.path.write_bytes(content.encode("utf-8"))
    assert distribute_notes([note], rain_config).ok
    expected = '\ufeff---\r\n# comment\r\ntitle: Rain # inline\r\n---\r\nbody\r\n'
    assert (output / "rain.md").read_bytes() == expected.encode("utf-8")
    assert note.path.read_bytes() == content.encode("utf-8")


def test_flow_yaml_strips_both_control_fields_without_rewriting_others():
    content = '---\n{title: Rain, project: [blog:rain], project_settings: {blog: {enabled: true}}, tags: [one, two]}\n---\nbody\n'
    cleaned = render_target_content(content)
    assert "project:" not in cleaned and "project_settings:" not in cleaned
    assert "title: Rain" in cleaned and "tags: [one, two]" in cleaned
    assert parse_note(cleaned).metadata == {"title": "Rain", "tags": ["one", "two"]}


def test_selected_scope_does_not_distribute_or_read_other_scope(rain_config, make_note, tmp_path):
    category(rain_config, tmp_path, scopes=["notes", "work"], attachments={"enabled": True})
    private = make_note("private.md", scope="work")
    assert distribute_notes([private], rain_config).results[0].status == "invalid"
    note = make_note(body=f"[private]({private.path})")
    # Markdown links remain unchanged when local rewriting is disabled.
    assert distribute_notes([note], rain_config).ok


def test_new_target_created_during_publication_is_never_overwritten(rain_config, make_note, tmp_path, monkeypatch):
    output = category(rain_config, tmp_path)
    target = output / "note.md"
    original = distribution._rename_new

    def competing_create(source, destination):
        destination.write_bytes(b"created by someone else")
        original(source, destination)

    monkeypatch.setattr(distribution, "_rename_new", competing_create)
    result = distribute_notes([make_note()], rain_config)
    assert result.failure_count == 1
    assert target.read_bytes() == b"created by someone else"
    assert not list(output.glob("*.projecter-tmp"))


def test_local_attachment_inputs_protect_other_documents_and_backup_ancestors(rain_config, make_note, tmp_path):
    media = tmp_path / "private-media"
    media.mkdir()
    original = media / "photo.png"
    original.write_bytes(b"keep")
    category(rain_config, tmp_path)
    consumer = make_note("consumer.md", body="![[photo.png]]", metadata={
        "project_settings": {"blog": {"attachments": {"enabled": True, "directories": [str(media)]}}}})
    intruder = make_note("intruder.md", metadata={
        "project_settings": {"blog": {"addresses": [str(media / "{value}.md")]}}})
    result = distribute_notes([consumer, intruder], rain_config)
    assert result.failure_count == 1
    assert not (media / "intruder.md").exists()
    assert original.read_bytes() == b"keep"
    intruder = make_note("intruder.md", metadata={"project_settings": {"blog": {
        "write": {"overwrite": True, "backup": {"enabled": True, "directory": str(tmp_path)}}}}})
    assert distribute_notes([intruder], rain_config).failure_count == 1


def test_distinct_attachment_sources_collide_even_with_identical_bytes(rain_config, make_note, tmp_path):
    category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    one = make_note("a/one.md", body="![[photo.png]]")
    two = make_note("b/two.md", body="![[photo.png]]")
    for note in (one, two):
        (note.path.parent / "photo.png").write_bytes(b"same bytes")
    result = distribute_notes([one, two], rain_config)
    assert sum(item.status == "collision" for item in result.results) == 2
    assert result.changed_count == 0


def test_invalid_address_does_not_prevent_other_addresses(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, addresses=[
        str(rain_config.scopes["work"] / "{value}.md"), str(tmp_path / "out" / "{value}.md")])
    result = distribute_notes([make_note()], rain_config)
    assert result.failure_count == 1 and result.changed_count == 1
    assert result.results[0].target_path == str(rain_config.scopes["work"] / "note.md")
    assert (tmp_path / "out" / "note.md").is_file()


def test_attachment_overwrite_backup_and_failure_block_document(rain_config, make_note, tmp_path, monkeypatch):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    source = rain_config.scopes["notes"] / "photo.png"
    source.write_bytes(b"first")
    note = make_note(body="![[photo.png]]")
    assert distribute_notes([note], rain_config).ok
    target = output / "images" / "photo.png"
    source.write_bytes(b"second")
    assert distribute_notes([note], rain_config).failure_count == 2
    assert target.read_bytes() == b"first"
    rain_config.link_maps["blog"]["write"] = {"overwrite": True,
        "backup": {"enabled": True, "directory": str(tmp_path / "backups")}}
    result = distribute_notes([note], rain_config)
    assert result.ok
    asset = next(item for item in result.results if item.artifact_kind == "attachment")
    assert Path(asset.backup_path).read_bytes() == b"first"
    assert target.read_bytes() == b"second"
    source.write_bytes(b"third")
    note.path.write_text("![[photo.png]]\nchanged", encoding="utf-8")
    original = distribution._atomic_bytes

    def fail(path, data, **kwargs):
        if path == target:
            raise OSError("attachment write failure")
        original(path, data, **kwargs)

    monkeypatch.setattr(distribution, "_atomic_bytes", fail)
    result = distribute_notes([note], rain_config)
    assert result.failure_count == 2
    assert target.read_bytes() == b"second"
    assert (output / "note.md").read_text(encoding="utf-8") == "![photo.png](images/photo.png)"


def test_metadata_filters_placeholders_and_independent_category_projection(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, frontmatter={"remove": ["secret"], "set": {
        "title": "{source_stem}/{output_stem}", "names": ["{source_name}", "{output_name}", "{scope}"]}})
    rain_config.link_maps["skill"] = {"addresses": [str(tmp_path / "skills" / "{value}.md")],
        "scopes": ["notes"], "frontmatter": {"keep": []}}
    note = make_note(metadata={"secret": "hide", "keep": True})
    assert distribute_notes([note], rain_config).ok
    assert parse_note((output / "note.md").read_text()).metadata == {
        "keep": True, "title": "note/note", "names": ["note.md", "note.md", "notes"]}
    assert (tmp_path / "skills" / "note.md").read_text() == note.body


def test_hexo_math_handles_nested_and_escaped_braces_and_preserves_code():
    from html import unescape
    from projecter.transforms import math_content

    text = '$A_i + {{{x}}} + {\\#x} + {%x%} + B_{\\{a\\}}$\n`$A_i$`\n'
    result = math_content(text, {"escape_markdown": True, "escape_template_symbols": True})
    assert "{{" not in result and "}}}" not in result and "{%" not in result
    assert unescape(result) == text
    assert "`$A_i$`" in result


def test_indented_and_inline_code_are_excluded_from_structural_processing():
    from projecter.transforms import filter_body, math_content, rewrite_references

    body = '## `log`\nkeep\n    $A_i$ ![[photo.png]] mdenc\n\t$B_i$ [[other]]\n'
    filtered = filter_body(body, {"remove_sections": ["log"], "remove_lines": ["mdenc"]})
    assert filtered == body
    rewritten = rewrite_references(filtered, lambda reference: "changed")
    assert rewritten == body
    assert math_content(rewritten, {"escape_markdown": True, "escape_template_symbols": True}) == body


def test_display_math_indentation_is_not_code_and_links_skip_math():
    from html import unescape
    from projecter.transforms import math_content, rewrite_references

    body = '$$\n\\begin{array}{l}\n    A_i + {{{x}}} \\\\\n\\end{array}\n$$\n$[\\alpha],[\\beta^{(i)}](1\\leq i\\leq l)$\n'
    assert rewrite_references(body, lambda ref: "WRONG") == body
    converted = math_content(body, {"escape_markdown": True, "escape_template_symbols": True})
    assert unescape(converted) == body and "{{" not in converted


def test_math_pairing_stays_aligned_after_a_formula_containing_code():
    from html import unescape
    from projecter.transforms import math_content

    body = '$$before `code` after$$\n$$A_i + {{b_n}}$$\n'
    result = math_content(body, {"escape_markdown": True, "escape_template_symbols": True})
    assert '$$before `code` after$$' in result
    assert unescape(result) == body
    body = '$A_i + `B_j` + {\\#x}$ and `$C_k$`'
    result = math_content(body, {"escape_markdown": True, "escape_template_symbols": True})
    assert unescape(result) == body and '`$C_k$`' in result
    body = '$A_i$$\\implies B_j + \\text{\\# elements}$'
    result = math_content(body, {"escape_markdown": True, "escape_template_symbols": True})
    assert unescape(result) == body
    body = '$A_i$$B_j$\n```\n$C_k$\n```\n    $D_l$\n'
    result = math_content(body, {"escape_markdown": True, "escape_template_symbols": True})
    assert unescape(result) == body


def test_reference_parser_does_not_swallow_unrelated_brackets():
    from projecter.transforms import rewrite_references

    body = '[ordinary brackets], [second](https://example.com) and [nested [label]](target.md)'
    found = []
    rewrite_references(body, lambda ref: (found.append((ref.label, ref.destination)) or ref.raw))
    assert found == [("second", "https://example.com"), ("nested [label]", "target.md")]


def test_extensionless_note_links_embeds_and_image_filters(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True, "include": ["*.png"]},
        links={"notes": "markdown", "attachments": "markdown", "rewrite_local": True})
    one = make_note("one.md", body='[Two](two)\n![[two]]\n[Code](missing.py)\n[[missing.pdf]]\n![[photo.PNG]]\n')
    two = make_note("two.md")
    (one.path.parent / "photo.PNG").write_bytes(b"image")
    result = distribute_notes([one, two], rain_config)
    assert result.ok, result.to_dict()
    content = (output / "one.md").read_text(encoding="utf-8")
    assert "[Two](two.md)" in content and "![[two]]" in content
    assert "[Code](missing.py)" in content and "[[missing.pdf]]" in content
    assert "![photo.PNG](images/photo.PNG)" in content
    assert (output / "images" / "photo.PNG").read_bytes() == b"image"


def test_wiki_file_attachment_is_copied_and_empty_include_disables_copy(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    note = make_note(body='[[paper.pdf|Paper]]')
    (note.path.parent / "paper.pdf").write_bytes(b"pdf")
    assert distribute_notes([note], rain_config).ok
    assert (output / "note.md").read_text() == '[Paper](images/paper.pdf)'
    note = make_note("other.md", body='![[missing.png]]', metadata={
        "project_settings": {"blog": {"attachments": {"include": []}}}})
    assert distribute_notes([note], rain_config).ok
    assert (output / "other.md").read_text() == '![[missing.png]]'


def test_attachment_range_uses_scope_parent_for_nested_notes(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    media = tmp_path / "Media"
    media.mkdir()
    (media / "图.png").write_bytes(b"image")
    (media / "source.py").write_bytes(b"print(1)")
    note = make_note("nested/deep/note.md", body='![[图.png]]\n[Code](../../../Media/source.py)\n')
    original = note.path.read_bytes()
    inspected = diff_notes([note], rain_config)
    assert inspected.ok and not output.exists()
    result = distribute_notes([note], rain_config)
    assert result.ok, result.to_dict()
    generated = unquote((output / "note.md").read_text(encoding="utf-8"))
    assert "images/图.png" in generated and "[Code](images/source.py)" in generated
    assert (output / "images" / "source.py").read_bytes() == b"print(1)"
    assert note.path.read_bytes() == original
    repeated = distribute_notes([note], rain_config)
    assert repeated.ok and repeated.changed_count == 0


def test_external_attachment_paths_and_directories_stay_unchanged(rain_config, make_note, tmp_path):
    rain_config.scopes["notes"] = tmp_path / "Vault" / "Flow"
    rain_config.scopes["notes"].mkdir(parents=True)
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    exterior = tmp_path / "outside.py"
    exterior.write_bytes(b"outside")
    body = f'[Code]({exterior})\n![Missing](../../outside.png)\n[Directory](../)\n'
    note = make_note(body=body)
    result = distribute_notes([note], rain_config)
    assert result.ok, result.to_dict()
    assert (output / "note.md").read_text() == body
    assert not (output / "images").exists()


def test_parent_lookup_keeps_unselected_scope_isolated(rain_config, make_note, tmp_path):
    output = category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    private = rain_config.scopes["work"] / "secret.pdf"
    private.write_bytes(b"secret")
    note = make_note(body=f'[Private]({private})\n')
    result = distribute_notes([note], rain_config)
    assert result.ok and (output / "note.md").read_text() == note.body
    assert not (output / "images").exists()
    note = make_note("missing.md", body='[[secret.pdf]]')
    assert distribute_notes([note], rain_config).failure_count == 1


def test_parent_attachment_sources_are_protected_across_outputs(rain_config, make_note, tmp_path):
    media = tmp_path / "Media"
    media.mkdir()
    source = media / "original.pdf"
    source.write_bytes(b"keep")
    category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    consumer = make_note("consumer.md", body='[[original.pdf]]')
    intruder = make_note("intruder.md", metadata={"project_settings": {"blog": {
        "addresses": [str(media / "{value}.pdf")], "write": {"overwrite": True}}},
        "project": ["blog:original"]})
    result = distribute_notes([consumer, intruder], rain_config)
    assert result.failure_count == 1, result.to_dict()
    assert source.read_bytes() == b"keep"


def test_parent_attachment_lookup_ambiguity(rain_config, make_note, tmp_path):
    category(rain_config, tmp_path, attachments={"enabled": True}, links={"notes": "markdown", "attachments": "markdown"})
    for name in ("Media", "OtherMedia"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "same.pdf").write_bytes(name.encode())
    result = distribute_notes([make_note(body='[[same.pdf]]')], rain_config)
    assert result.failure_count == 1 and "ambiguous" in result.results[0].message


def test_parent_catalog_is_shared_within_batch_only(rain_config, make_note, tmp_path, monkeypatch):
    category(rain_config, tmp_path, attachments={"enabled": True})
    media = tmp_path / "Media"
    media.mkdir()
    (media / "one.pdf").write_bytes(b"one")
    (media / "two.pdf").write_bytes(b"two")
    calls = []
    walk = distribution.os.walk

    def counted_walk(root, **kwargs):
        calls.append(root)
        return walk(root, **kwargs)

    monkeypatch.setattr(distribution.os, "walk", counted_walk)
    notes = [make_note("one.md", body='[[one.pdf]]'), make_note("two.md", body='[[two.pdf]]')]
    assert diff_notes(notes, rain_config).ok
    assert calls == [tmp_path]
    (media / "new.pdf").write_bytes(b"new")
    assert diff_notes([make_note("new.md", body='[[new.pdf]]')], rain_config).ok
    assert calls == [tmp_path, tmp_path]
