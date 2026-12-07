from html import unescape

import pytest

from projecter.categories import DEFAULT_CATEGORY, validate_settings
from projecter.distribution import distribute_notes
from projecter.errors import ConfigError, NoteResolutionError
from projecter.frontmatter import edit_note_metadata
from projecter.notes import parse_note
from projecter.transforms import filter_body, math_content


def test_frontmatter_filter_defaults():
    assert DEFAULT_CATEGORY['frontmatter']['keep'] == ['*']
    assert DEFAULT_CATEGORY['frontmatter']['remove'] == ['project', 'project_settings']
    assert 'mode' not in DEFAULT_CATEGORY['frontmatter']


@pytest.mark.parametrize('local', [False, True])
def test_empty_remove_preserves_control_fields(rain_config, make_note, tmp_path, local):
    settings = {'remove': []}
    rain_config.link_maps['skill'] = {'addresses': [str(tmp_path / 'skills/{value}/SKILL.md')]}
    metadata = {'name': 'test', 'project': ['skill:test']}
    if local:
        metadata['project_settings'] = {'skill': {'frontmatter': settings}}
    else:
        rain_config.link_maps['skill']['frontmatter'] = settings
    note = make_note(metadata=metadata)
    original = note.path.read_bytes()
    assert distribute_notes([note], rain_config).ok
    assert (tmp_path / 'skills/test/SKILL.md').read_bytes() == original
    assert note.path.read_bytes() == original


@pytest.mark.parametrize('local', [False, True])
def test_removed_metadata_mode_is_rejected(local):
    with pytest.raises(ConfigError, match='unknown configuration key'):
        validate_settings({'frontmatter': {'mode': 'remove'}}, partial=True, local=local)


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_empty_keep_removes_yaml_comments_but_preserves_bom_and_body(rain_config, make_note, tmp_path, newline):
    rain_config.link_maps['readme'] = {'scopes': ['notes'], 'addresses': [str(tmp_path / '{value}/README.md')],
                                      'frontmatter': {'keep': []}}
    note = make_note()
    source = ('\ufeff---\n# YAML comment\nname: test # inline\n---\n正文\n').replace('\n', newline)
    note.path.write_bytes(source.encode('utf-8'))
    assert distribute_notes([note], rain_config).ok
    assert (tmp_path / 'note/README.md').read_bytes() == ('\ufeff正文' + newline).encode('utf-8')
    assert note.path.read_bytes() == source.encode('utf-8')


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_frontmatter_allowlist_preserves_selected_fields_and_source(rain_config, make_note, tmp_path, newline):
    rain_config.link_maps['skill'] = {
        'addresses': [str(tmp_path / 'skills/{value}/SKILL.md')],
        'frontmatter': {'keep': ['name', 'description']},
    }
    note = make_note('技能.md')
    source = ('\ufeff---\nname: "技能" # unchanged\ndescription: |\n  第一行\n  第二行\n'
              'tags: [private]\nnew_field: secret\nproject: [skill:example]\n---\n正文\n').replace('\n', newline)
    note.path.write_bytes(source.encode('utf-8'))
    report = distribute_notes([note], rain_config)
    assert report.ok, report.to_dict()
    output = (tmp_path / 'skills/example/SKILL.md').read_bytes().decode('utf-8')
    assert output == source.replace('tags: [private]' + newline, '').replace('new_field: secret' + newline, '').replace('project: [skill:example]' + newline, '')
    assert note.path.read_bytes() == source.encode('utf-8')
    assert parse_note(output).metadata == {'name': '技能', 'description': '第一行\n第二行\n'}


@pytest.mark.parametrize('keep,expected', [(['*'], {'name': 'test', 'extra': 'keep'}), ([], {}), (['name'], {'name': 'test'})])
def test_frontmatter_keep_local_override_and_list_replacement(rain_config, make_note, tmp_path, keep, expected):
    rain_config.link_maps['skill'] = {'scopes': ['notes'], 'addresses': [str(tmp_path / 'out/{value}.md')],
        'frontmatter': {'keep': ['description']}}
    note = make_note(metadata={'name': 'test', 'extra': 'keep', 'project_settings': {'skill': {'frontmatter': {'keep': keep}}}})
    assert distribute_notes([note], rain_config).ok
    assert parse_note((tmp_path / 'out/note.md').read_text()).metadata == expected


@pytest.mark.parametrize('keep', [None, 'name', {}, [None], [''], [3]])
def test_frontmatter_keep_rejects_invalid_values(keep):
    with pytest.raises(ConfigError, match='keep'):
        validate_settings({'frontmatter': {'keep': keep}}, partial=True)


def test_frontmatter_keep_supports_nested_config_commands(rain_config, tmp_path):
    from projecter.config import config_get, config_set, save_config
    path = tmp_path / 'config.json'
    save_config(rain_config, path)
    config_set('link_maps.skill.addresses', [str(tmp_path / 'skills/{value}/SKILL.md')], path)
    config_set('link_maps.skill.frontmatter.keep', '["name","description"]', path)
    assert config_get('link_maps.skill.frontmatter.keep', path) == ['name', 'description']


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_only_requested_yaml_values_change(newline):
    text = ('---\n# header\ntitle: "旧标题"  # inline title comment\nempty:  # stays empty\n'
            'nil: null\ntilde: ~\ntags:\n    - 数学 # tag comment\n    - test\n'
            'nested:\n  x: [one, two]\n  y: true # nested comment\n'
            '# before removal\nsecret: hide # keep comment\n# before control\n'
            'project:\n  - blog:test\n# before settings\nproject_settings:\n  blog:\n    enabled: true\n'
            '# footer\n---\nbody\n').replace('\n', newline)
    text = '\ufeff' + text
    result = edit_note_metadata(text, remove=['secret', 'project', 'project_settings'], values={'title': '新标题'})
    expected = text.replace('"旧标题"', '"新标题"').replace('secret: hide # keep comment', '# keep comment')
    expected = expected.replace('project:' + newline + '  - blog:test' + newline, '')
    expected = expected.replace('project_settings:' + newline + '  blog:' + newline + '    enabled: true' + newline, '')
    assert result == expected
    assert parse_note(result).metadata['empty'] is None


@pytest.mark.parametrize('value', ['[old, items]', '{a: one, b: two}', '|\n  old\n  text\n', '>\n  old\n  text\n'])
def test_yaml_collection_or_block_scalar_replacement_keeps_next_field(value):
    text = '---\ntitle: ' + value + ('\n' if not value.endswith('\n') else '') + '# next\nkeep: null\n---\nbody'
    changed = edit_note_metadata(text, values={'title': 'new'})
    assert parse_note(changed).metadata == {'title': 'new', 'keep': None}
    assert '# next\nkeep: null\n' in changed
    removed = edit_note_metadata(text, remove=['title'])
    assert removed == '---\n# next\nkeep: null\n---\nbody'


def test_yaml_nested_collection_comments_and_aliases_are_untouched():
    text = '---\ntags: &tags\n  - one # one\n  # middle\n  - two\ncopy: *tags\nempty:\ntitle: old\n---\n'
    assert edit_note_metadata(text, values={'title': 'new'}) == text.replace('title: old', 'title: new')
    assert edit_note_metadata(text, values={'copy': ['new']}) == text.replace('copy: *tags', 'copy: [new]')


def test_remove_flow_field_after_alias_keeps_separator_for_unrelated_fields():
    text = '---\n{tags: &tags [one, two], copy: *tags, project: [blog:test]}\n---\n'
    changed = edit_note_metadata(text, remove=['project'])
    assert parse_note(changed).metadata == {'tags': ['one', 'two'], 'copy': ['one', 'two']}
    assert 'tags: &tags [one, two], copy: *tags' in changed


def test_hash_in_scalar_does_not_hide_inline_comment_on_removed_field():
    text = '---\nsecret: "a#b"  # keep this comment\nnext: null\n---\n'
    assert edit_note_metadata(text, remove=['secret']) == '---\n# keep this comment\nnext: null\n---\n'


@pytest.mark.parametrize('key', ['first', 'middle', 'last'])
def test_flow_yaml_set_remove_and_append_preserve_unrelated_tokens(key):
    text = '---\n{first: old, middle: [one, two], last: ~} # outer\n---\nbody'
    updated = edit_note_metadata(text, values={key: 'new'})
    metadata = parse_note(updated).metadata
    assert metadata[key] == 'new' and '# outer' in updated
    removed = edit_note_metadata(text, remove=[key], values={'added': ['三', 'four']})
    metadata = parse_note(removed).metadata
    assert key not in metadata and metadata['added'] == ['三', 'four']
    if key != 'last':
        assert 'last: ~' in removed
    if key != 'middle':
        assert 'middle: [one, two]' in removed


def test_empty_yaml_values_and_same_value_do_not_reformat():
    text = '---\ntitle:  # note\nkeep: ~\n---\n'
    assert edit_note_metadata(text, values={'title': 'new'}) == text.replace('title:', 'title: new')
    text = '---\ntitle: "Rain" # note\nkeep:\n---\n'
    assert edit_note_metadata(text, values={'title': 'Rain'}) == text


def test_duplicate_target_yaml_field_is_rejected():
    with pytest.raises(NoteResolutionError, match='duplicate'):
        edit_note_metadata('---\ntitle: one\ntitle: two\n---\n', values={'title': 'new'})


def test_empty_keep_does_not_project_yaml_anchors(rain_config, make_note, tmp_path):
    rain_config.link_maps['blog'] = {'scopes': ['notes'], 'addresses': [str(tmp_path / 'out/{value}.md')],
                                   'frontmatter': {'keep': []}}
    note = make_note()
    note.path.write_text('---\nproject: &links [blog:note]\nkeep: *links\n---\nbody\n', encoding='utf-8')
    assert distribute_notes([note], rain_config).ok
    assert (tmp_path / 'out/note.md').read_text() == 'body\n'


def test_nested_config_commands_accept_independent_formats_and_math(rain_config, tmp_path):
    from projecter.config import config_get, config_set, save_config
    config_path = tmp_path / 'config.json'
    save_config(rain_config, config_path)
    config_set('link_maps.blog.addresses', [str(tmp_path / 'out/{value}.md')], config_path)
    config_set('link_maps.blog.links.notes', 'preserve', config_path)
    config_set('link_maps.blog.links.attachments', 'markdown', config_path)
    config_set('link_maps.blog.math.escape_markdown', 'true', config_path)
    assert config_get('link_maps.blog.links', config_path) == {'notes': 'preserve', 'attachments': 'markdown', 'rewrite_local': False}
    assert config_get('link_maps.blog.math.escape_markdown', config_path) is True
    with pytest.raises(ConfigError):
        config_get('link_maps.blog.links.obsidian', config_path)


@pytest.mark.parametrize('math', [r'$x_1+x_2$', r'$x_{{i}}$', r'$$\sum_{i=1}^n x_i$$',
    r'$$\begin{pmatrix}1&2\\3&4\end{pmatrix}$$', r'$$\begin{aligned}x_1&=1\\x_2&=2\end{aligned}$$',
    r'$a\_b$', r'$\{x\mid \#S>0\}$', r'$A_1$$B_2$', r'$\left\{x\mid x>0\right\}$',
    r'$[\_,\_]^a{_{[bc]}}$', r'$x*y + [a](b) + a<b$'])
def test_hexo_entities_preserve_tex_without_inventing_escapes(math):
    encoded = math_content(math, {'escape_markdown': True, 'escape_template_symbols': True})
    assert unescape(encoded) == math
    assert '{{' not in encoded and '{%' not in encoded and '{#' not in encoded


def test_math_controls_are_independent_and_code_remains_verbatim():
    source = '$x_i + {{j}}$\n`$x_i$`\n```tex\n$$x_i$$\n```\n'
    assert math_content(source, {'escape_markdown': False, 'escape_template_symbols': False}) == source
    encoded = math_content(source, {'escape_markdown': False, 'escape_template_symbols': True})
    assert 'x_i' in encoded and '{{j}}' not in encoded and '`$x_i$`' in encoded
    encoded = math_content(source, {'escape_markdown': True, 'escape_template_symbols': False})
    assert '{{j}}' in encoded and 'x&#95;i' in encoded and '```tex\n$$x_i$$\n```' in encoded


def test_multiline_math_preserves_tex_line_breaks_and_strips_markdown_quote_prefixes():
    source = '> $$\n> \\begin{aligned}\n>   x_1 &= 1 \\\\\n> \n>   x_2 &= 2\n> \\end{aligned}\n> $$\n'
    expected = '$$\n\\begin{aligned}\n  x_1 &= 1 \\\\\n\n  x_2 &= 2\n\\end{aligned}\n$$\n'
    encoded = math_content(source, {'escape_markdown': True, 'escape_template_symbols': True})
    assert unescape(encoded.removeprefix('> ')) == expected
    assert encoded.count('\n') == 1


@pytest.mark.parametrize('notes_mode,assets_mode', [('preserve', 'markdown'), ('markdown', 'preserve'), ('preserve', 'preserve'), ('markdown', 'markdown')])
def test_note_and_asset_formats_are_independent_and_labels_unchanged(rain_config, make_note, tmp_path, notes_mode, assets_mode):
    output = tmp_path / 'out'
    rain_config.link_maps['blog'] = {'scopes': ['notes'], 'addresses': [str(output / '{value}.md')],
        'filename': {'replacements': [{'from': ' ', 'to': '_'}, {'from': '!', 'to': ''}]},
        'links': {'notes': notes_mode, 'attachments': assets_mode, 'rewrite_local': True},
        'attachments': {'enabled': True, 'replacements': [{'from': ' ', 'to': '_'}]}}
    first = make_note('first.md', body='[[另一 篇!|显示 名称!]]\n[[另一 篇!]]\n[原 文本!](另一%20篇!.md#小节)\n![[图 片.png|图片 名称]]\n')
    other = make_note('另一 篇!.md', metadata={'project_settings': {'blog': {'filename': {'replacements': [{'from': ' ', 'to': '-'}, {'from': '!', 'to': ''}]}}}})
    (first.path.parent / '图 片.png').write_bytes(b'image')
    originals = [x.path.read_bytes() for x in (first, other)]
    result = distribute_notes([first, other], rain_config)
    assert result.ok, result.to_dict()
    text = (output / 'first.md').read_text(encoding='utf-8')
    from urllib.parse import unquote
    decoded = unquote(text)
    assert (output / '另一-篇.md').exists()
    if notes_mode == 'preserve':
        assert '[[另一-篇|显示 名称!]]' in text and '[[另一-篇|另一 篇!]]' in text
    else:
        assert '[显示 名称!](另一-篇.md)' in decoded and '[另一 篇!](另一-篇.md)' in decoded
    assert '[原 文本!](另一-篇.md#小节)' in decoded
    if assets_mode == 'preserve':
        assert '![[images/图_片.png|图片 名称]]' in text
    else:
        assert '![图片 名称](images/图_片.png)' in decoded
    assert [x.path.read_bytes() for x in (first, other)] == originals
    assert distribute_notes([first, other], rain_config).changed_count == 0


@pytest.mark.parametrize('settings', [{'links': {'obsidian': True}}, {'math': {'escape_underscores': True}},
    {'links': {'notes': 'wiki'}}, {'links': {'attachments': 'convert'}}])
def test_old_keys_and_invalid_link_formats_are_rejected(settings):
    with pytest.raises(ConfigError):
        validate_settings(settings, partial=True)


def test_section_removal_keeps_descendant_rule_and_protects_code():
    text = '# main\n## log\nhide\n### child\nhide child\n#### grandchild\nhide grandchild\n## next\nkeep\n```md\n## log\n### child\n```\n'
    assert filter_body(text, {'remove_sections': ['^log$'], 'remove_lines': []}) == '# main\n## next\nkeep\n```md\n## log\n### child\n```\n'
