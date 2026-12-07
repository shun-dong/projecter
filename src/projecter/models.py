"""Core value objects shared by projecter's configuration and note layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class EmbeddingConfig:
    base_url: str | None = None
    model: str | None = None
    dimensions: int | None = None
    api_key_env: str | None = None
    query_instruction: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            key: value for key, value in (
                ("base_url", self.base_url),
                ("model", self.model),
                ("dimensions", self.dimensions),
            ) if value is not None
        }
        if self.api_key_env is not None:
            result["api_key_env"] = self.api_key_env
        if self.query_instruction is not None:
            result["query_instruction"] = self.query_instruction
        return result


@dataclass(frozen=True, slots=True)
class RainConfig:
    scopes: Mapping[str, Path]
    default_scopes: tuple[str, ...]
    index_dir: Path
    embedding: EmbeddingConfig | None = None
    link_maps: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    chunk_size: int = 1000
    chunk_overlap: int = 150
    embedding_batch_size: int = 32
    search_limit: int = 10

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "scopes": {name: str(path) for name, path in self.scopes.items()},
            "default_scopes": list(self.default_scopes),
            "index_dir": str(self.index_dir),
            "link_maps": dict(self.link_maps),
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "embedding_batch_size": self.embedding_batch_size,
            "search_limit": self.search_limit,
        }
        if self.embedding is not None:
            result["embedding"] = self.embedding.to_dict()
        return result


@dataclass(frozen=True, slots=True)
class NoteDocument:
    """A Markdown note with its source text preserved byte-for-byte after decode."""

    path: Path
    note_id: str
    scope: str
    metadata: Mapping[str, Any]
    raw_frontmatter: str | None
    body: str
    content: str

    @property
    def title(self) -> str:
        return self.path.stem

    @property
    def project(self) -> tuple[str, ...]:
        """Return syntactically valid target declarations without resolving them.

        Full validation lives in :mod:`projecter.linking`; this convenience property
        intentionally stays permissive so generic note readers do not fail on
        distribution-only metadata.
        """

        value = self.metadata.get("project")
        if not isinstance(value, list):
            return ()
        return tuple(
            item.strip()
            for item in value
            if isinstance(item, str) and item.strip()
        )
