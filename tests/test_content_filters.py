import pytest

from projecter.categories import DEFAULT_CATEGORY, merge_settings, validate_settings
from projecter.config import config_get, config_set, save_config
from projecter.distribution import diff_notes, distribute_notes
from projecter.errors import ConfigError
from projecter.transforms import filter_body


def content(**overrides):
    return merge_settings(DEFAULT_CATEGORY['content'], overrides)


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_comments_are_removed_by_default_without_changing_other_text(newline):
    source = ('before %%行内注释%% after\n%%多行\n注释%%\n'
              '%%first%%middle%%second%%\n未闭合 %%keep\n').replace('\n', newline)
    expected = ('before  after\n\nmiddle\n未闭合 %%keep\n').replace('\n', newline)
    assert filter_body(source, content()) == expected
    assert filter_body(source, content(remove_comments=False)) == source


def test_comment_delimiters_inside_code_are_literal():
    source = ('`%%inline%%` and %%remove `code` too%%\n'
              '```md\n%%fenced%%\n```\n'
              '    %%indented%%\n'
              '> ```md\n> %%quoted fence%%\n> ```\n'
              '- item\n    %%nested prose%%\n'
              '      %%nested code%%\n')
    expected = source.replace('%%remove `code` too%%', '').replace('%%nested prose%%', '')
    assert filter_body(source, content()) == expected


def test_comment_delimiters_inside_code_do_not_close_a_prose_comment():
    source = 'before %%hidden\n```md\n%%\n```\nstill hidden%% after\n'
    assert filter_body(source, content()) == 'before  after\n'


def test_multiline_inline_code_keeps_comment_examples():
    source = '`code\n%%literal%%\ncode`\n%%hidden\ncomment%%\n'
    assert filter_body(source, content()) == '`code\n%%literal%%\ncode`\n\n'


def test_hidden_headings_do_not_end_section_removal():
    source = '## log\n%%\n## hidden heading\n%%\nsecret\n## visible\nkeep\n'
    assert filter_body(source, content(remove_sections=['^log$'])) == '## visible\nkeep\n'


@pytest.mark.parametrize('marker', [' ', 'x', 'X', '/', '-', '?', '中'])
def test_todos_accept_any_single_character_and_are_kept_by_default(marker):
    source = f'- [{marker}] task `with code`\n  - ordinary child\n    continuation\n- next\n'
    assert filter_body(source, content()) == source
    assert filter_body(source, content(remove_todos=True)) == '- next\n'


def test_nested_and_quoted_todos_remove_their_descendants():
    source = ('- parent\n    - [ ] nested task\n      - child\n        continued child\n'
              '    - sibling\n> - [x] quoted task\n>   child paragraph\n'
              '>   - child\n>     ```md\n>     code child\n>     ```\n'
              '> - sibling\n> > - [?] deeper quote task\n> >   - child\n'
              '> > normal paragraph\noutside\n')
    expected = '- parent\n    - sibling\n> - sibling\n> > normal paragraph\noutside\n'
    assert filter_body(source, content(remove_todos=True)) == expected


def test_todos_preserve_code_and_non_task_links_or_markers():
    source = ('```md\n- [ ] fenced example\n```\n'
              '    - [x] indented example\n'
              '> ```md\n> - [ ] quoted fenced example\n> ```\n'
              '`- [ ] inline example`\n- [xx] multiple characters\n- [] empty marker\n'
              '- [x](destination)\n+ [ ] other marker\nplain - [ ] text\n')
    assert filter_body(source, content(remove_todos=True)) == source


def test_multiline_inline_code_keeps_todo_examples():
    source = '`example\n- [ ] literal\nend`\n- [x] real task\nkeep\n'
    assert filter_body(source, content(remove_todos=True)) == '`example\n- [ ] literal\nend`\nkeep\n'


def test_todo_children_include_quotes_and_lists_under_ordered_parents():
    source = ('- [ ] task\n  > child\n  > - quoted child\n- sibling\n'
              '1. parent\n    - [?] nested task\n      - child\n    - sibling\n')
    assert filter_body(source, content(remove_todos=True)) == '- sibling\n1. parent\n    - sibling\n'


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_todo_removal_keeps_sibling_newlines_and_blank_lines(newline):
    source = '- [ ] task\n\n  - child\n\n- sibling\n'.replace('\n', newline)
    assert filter_body(source, content(remove_todos=True)) == '\n\n- sibling\n'.replace('\n', newline)


def test_config_keys_are_strict_booleans_and_can_be_set_independently(rain_config, tmp_path):
    path = tmp_path / 'config.json'
    save_config(rain_config, path)
    config_set('link_maps.blog.addresses', [str(tmp_path / 'out/{value}.md')], path)
    assert config_get('link_maps.blog.content.remove_comments', path) is True
    assert config_get('link_maps.blog.content.remove_todos', path) is False
    config_set('link_maps.blog.content.remove_comments', 'false', path)
    config_set('link_maps.blog.content.remove_todos', 'true', path)
    assert config_get('link_maps.blog.content.remove_comments', path) is False
    assert config_get('link_maps.blog.content.remove_todos', path) is True
    for key in ('remove_comments', 'remove_todos'):
        with pytest.raises(ConfigError):
            validate_settings({'content': {key: 1}}, partial=True)
        with pytest.raises(ConfigError):
            validate_settings({'content': {key: 'true'}}, partial=True, local=True)


def test_local_settings_override_each_category_without_modifying_source(rain_config, make_note, tmp_path):
    for name in ('default', 'local'):
        rain_config.link_maps[name] = {'scopes': ['notes'], 'addresses': [str(tmp_path / name / '{value}.md')]}
    note = make_note(body='%%hidden%%\n- [ ] todo\n  - child\nkeep\n', metadata={
        'title': '%%YAML remains%%', 'empty': None,
        'project_settings': {'local': {'content': {'remove_comments': False, 'remove_todos': True}}}})
    original = note.path.read_bytes()
    result = distribute_notes([note], rain_config)
    assert result.ok, result.to_dict()
    default = (tmp_path / 'default/note.md').read_text(encoding='utf-8')
    local = (tmp_path / 'local/note.md').read_text(encoding='utf-8')
    assert default.endswith('\n- [ ] todo\n  - child\nkeep\n')
    assert local.endswith('%%hidden%%\nkeep\n')
    assert '%%YAML remains%%' in default and '%%YAML remains%%' in local
    assert note.path.read_bytes() == original
    assert distribute_notes([note], rain_config).changed_count == 0


def test_diff_and_distribution_ignore_assets_only_in_comments_or_removed_todos(rain_config, make_note, tmp_path):
    output = tmp_path / 'out/note.md'
    rain_config.link_maps['blog'] = {'scopes': ['notes'], 'addresses': [str(tmp_path / 'out/{value}.md')],
        'content': {'remove_todos': True}, 'attachments': {'enabled': True}}
    note = make_note(body='keep\n%%![[missing-comment.png]]%%\n'
                     '- [ ] ![[missing-todo.png]]\n  - ![[missing-child.png]]\nnext\n')
    original = note.path.read_bytes()
    preview = diff_notes([note], rain_config)
    assert preview.ok and len(preview.results) == 1
    assert ''.join(preview.results[0].diff) == '--- target\n+++ note->target\n@@ -0,0 +1,3 @@\n+keep\n+\n+next\n'
    result = distribute_notes([note], rain_config)
    assert result.ok and len(result.results) == 1, result.to_dict()
    assert output.read_bytes() == b'keep\n\nnext\n'
    assert note.path.read_bytes() == original
