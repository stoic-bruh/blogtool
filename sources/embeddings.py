from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import openai
import yaml

EMBEDDING_DIMENSIONS = 1536
DEFAULT_MODELS_CONFIG_PATH = Path("config/models.yaml")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class EmbeddingConfig:
    provider: str
    model: str
    dimensions: int = EMBEDDING_DIMENSIONS


class EmbeddingProvider(Protocol):
    @property
    def dimensions(self) -> int: ...

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, query: str) -> list[float]: ...


def load_embedding_config(
    config_path: Path | str | None = None,
) -> EmbeddingConfig:
    path = Path(config_path) if config_path is not None else DEFAULT_MODELS_CONFIG_PATH
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid YAML root in {path}")

    section = raw.get("embeddings")
    if not isinstance(section, dict):
        raise ValueError(f"Missing 'embeddings' configuration in {path}")

    provider = section.get("provider")
    model = section.get("model")
    dimensions = section.get("dimensions", EMBEDDING_DIMENSIONS)

    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("embeddings.provider must be a non-empty string")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("embeddings.model must be a non-empty string")
    if not isinstance(dimensions, int) or dimensions != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"embeddings.dimensions must equal {EMBEDDING_DIMENSIONS}, got {dimensions!r}"
        )

    return EmbeddingConfig(
        provider=provider.strip(),
        model=model.strip(),
        dimensions=dimensions,
    )


class OpenAIEmbeddingProvider:
    def __init__(
        self,
        *,
        model: str,
        dimensions: int = EMBEDDING_DIMENSIONS,
        api_key: str | None = None,
        client: openai.OpenAI | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("Embedding model name must be non-empty")
        if dimensions != EMBEDDING_DIMENSIONS:
            raise ValueError(f"Expected dimensions={EMBEDDING_DIMENSIONS}, got {dimensions}")
        self._model = model.strip()
        self._dimensions = dimensions

        if client is not None:
            self._client = client
        else:
            resolved_key = api_key or os.environ.get("OPENAI_API_KEY")
            if not resolved_key:
                raise RuntimeError(
                    "OPENAI_API_KEY environment variable is required for OpenAI embeddings"
                )
            self._client = openai.OpenAI(api_key=resolved_key)

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        if not items:
            return []

        response = self._client.embeddings.create(
            model=self._model,
            input=items,
            dimensions=self._dimensions,
        )
        ordered = sorted(response.data, key=lambda item: item.index)
        vectors: list[list[float]] = []
        for item in ordered:
            vec = [float(value) for value in item.embedding]
            if len(vec) != self._dimensions:
                raise RuntimeError(
                    f"Provider returned embedding of length {len(vec)}, expected {self._dimensions}"
                )
            vectors.append(vec)

        if len(vectors) != len(items):
            raise RuntimeError(
                f"Provider returned {len(vectors)} embeddings for {len(items)} inputs"
            )
        return vectors

    def embed_query(self, query: str) -> list[float]:
        if not query.strip():
            raise ValueError("Query text must be non-empty")
        return self.embed_texts([query])[0]


class FakeEmbeddingProvider:
    """Deterministic unit-normalized lexical projection for offline tests."""

    def __init__(self, *, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        if dimensions != EMBEDDING_DIMENSIONS:
            raise ValueError(f"Expected dimensions={EMBEDDING_DIMENSIONS}, got {dimensions}")
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def embed_query(self, query: str) -> list[float]:
        if not query.strip():
            raise ValueError("Query text must be non-empty")
        return self._embed_one(query)

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            tokens = ["__empty__"]

        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign

        norm = math.sqrt(sum(val * val for val in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [val / norm for val in vec]


def build_embedding_provider(
    config_path: Path | str | None = None,
) -> EmbeddingProvider:
    config = load_embedding_config(config_path=config_path)
    if config.provider == "openai":
        return OpenAIEmbeddingProvider(
            model=config.model,
            dimensions=config.dimensions,
        )
    if config.provider == "fake":
        return FakeEmbeddingProvider(dimensions=config.dimensions)
    raise ValueError(f"Unsupported embedding provider: {config.provider!r}")
