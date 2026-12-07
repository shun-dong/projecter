from pathlib import Path
import pytest
import yaml
from projecter.errors import NoteResolutionError
from projecter.linking import project_declarations, register_note_links, render_target_content
from projecter.notes import parse_note


def _read_exact(path: Path) -> str:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()



def _write_note(
    path: Path,
    declarations: list[str],
    body: str = "# Note\n",
    *,
    metadata: dict[str, object] | None = None,
):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = dict(metadata or {})
    fields["project"] = declarations
    frontmatter = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False)
    content = f"---\n{frontmatter}---\n{body}"
    path.write_text(content, encoding="utf-8", newline="")
    return parse_note(content, path=path, note_id=f"Public/{path.name}")



def test_link_only_edits_yaml_and_never_touches_a_conflicting_target(
    tmp_path: Path,
) -> None:
    note_path = tmp_path / "vault" / "Public" / "note.md"
    note_path.parent.mkdir(parents=True)
    original = "title: body\n"
    note_path.write_text(original, encoding="utf-8", newline="")
    target = tmp_path / "project" / "README.md"
    target.parent.mkdir()
    target.write_text("different\n", encoding="utf-8")
    note = parse_note(original, path=note_path, note_id="Public/note.md")

    result = register_note_links(note, ["readme:demo", str(target)])

    assert result.changed
    assert target.read_text(encoding="utf-8") == "different\n"
    updated = parse_note(
        _read_exact(note_path),
        path=note_path,
        note_id="Public/note.md",
    )
    assert project_declarations(updated.metadata, note_id=updated.note_id) == (
        "readme:demo",
        str(target),
    )
    assert updated.body == original



def test_link_preserves_bom_crlf_unrelated_yaml_comments_and_body(
    tmp_path: Path,
) -> None:
    path = tmp_path / "note.md"
    content = (
        "\ufeff---\r\n"
        "# keep this comment\r\n"
        "title: Rain # and this one\r\n"
        "project: [skill:old]\r\n"
        "nested:\r\n"
        "  enabled: true\r\n"
        "---\r\n"
        "# Body\r\ntext\r\n"
    )
    path.write_text(content, encoding="utf-8", newline="")
    note = parse_note(content, path=path, note_id="Public/note.md")

    first = register_note_links(note, ["skill:old", "readme:new", "readme:new"])
    updated = _read_exact(path)
    second_note = parse_note(updated, path=path, note_id="Public/note.md")
    second = register_note_links(second_note, ["readme:new"])

    assert first.added == ("readme:new",)
    assert second.changed is False
    assert updated.startswith("\ufeff---\r\n# keep this comment\r\n")
    assert "title: Rain # and this one\r\n" in updated
    assert "nested:\r\n  enabled: true\r\n" in updated
    assert updated.endswith("---\r\n# Body\r\ntext\r\n")
    assert "\n" not in updated.replace("\r\n", "")



@pytest.mark.parametrize(
    "metadata",
    [
        {"project": "skill:name"},
        {"project": ["skill:name", 3]},
        {"project": [""]},
    ],
)
def test_project_metadata_is_strictly_a_nonempty_string_list(metadata: dict) -> None:
    with pytest.raises(NoteResolutionError):
        project_declarations(metadata, note_id="Public/note.md")



def test_only_project_frontmatter_is_removed_from_distributed_content() -> None:
    content = "---\nproject: [readme:rain]\n---\n# Real README\n"

    assert render_target_content(content) == "# Real README\n"
