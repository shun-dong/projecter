from pathlib import Path

import pytest
import yaml

from projecter.models import EmbeddingConfig, RainConfig
from projecter.notes import read_note


@pytest.fixture
def rain_config(tmp_path: Path) -> RainConfig:
    scopes = {name: tmp_path / name for name in ("notes", "work")}
    for path in scopes.values():
        path.mkdir()
    (tmp_path / "index").mkdir()
    return RainConfig(scopes=scopes, default_scopes=("notes",), index_dir=tmp_path / "index",
                      embedding=EmbeddingConfig("https://embedding.invalid/v1", "test-model", 3),
                      link_maps={})


@pytest.fixture
def make_note(rain_config):
    def create(name="note.md", body="# Note\n", *, scope="notes", metadata=None):
        path = rain_config.scopes[scope] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n" if metadata is not None else ""
        path.write_text(content + body, encoding="utf-8", newline="")
        return read_note(path, root_dir=rain_config.scopes[scope], scope=scope)
    return create
