from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import openai
import yaml

EMBEDDING_DIMENSIONS = 1536
MODEL_CONFIG_PATH_ENV = "MODEL_CONFIG_PATH"
DEFAULT_MODELS_CONFIG_PATH = Path("config/models.yaml")
GEMINI_EMBED_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_TOKEN_RE = re.compile(r"[a-z0-9]+")

EmbeddingHttpTransport = Callable[[str, dict[str, str], bytes], tuple[int, bytes]]


@dataclass(frozen=True)
class EmbeddingConfig:
    provider: str
    model: str
    dimensions: int = EMBEDDING_DIMENSIONS
    api_key_env: str | None = None


class EmbeddingProvider(Protocol):
    @property
    def dimensions(self) -> int: ...

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, query: str) -> list[float]: ...


def _resolve_embedding_config_path(config_path: Path | str | None = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    env_path = os.environ.get(MODEL_CONFIG_PATH_ENV, "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_MODELS_CONFIG_PATH


def load_embedding_config(
    config_path: Path | str | None = None,
) -> EmbeddingConfig:
    path = _resolve_embedding_config_path(config_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid YAML root in {path}")

    section = raw.get("embeddings")
    if not isinstance(section, dict):
        raise ValueError(f"Missing 'embeddings' configuration in {path}")

    provider = section.get("provider")
    model = section.get("model")
    dimensions = section.get("dimensions", EMBEDDING_DIMENSIONS)
    raw_api_key_env = section.get("api_key_env")

    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("embeddings.provider must be a non-empty string")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("embeddings.model must be a non-empty string")
    if not isinstance(dimensions, int) or dimensions != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"embeddings.dimensions must equal {EMBEDDING_DIMENSIONS}, got {dimensions!r}"
        )

    api_key_env = (
        raw_api_key_env.strip()
        if isinstance(raw_api_key_env, str) and raw_api_key_env.strip()
        else None
    )

    return EmbeddingConfig(
        provider=provider.strip(),
        model=model.strip(),
        dimensions=dimensions,
        api_key_env=api_key_env,
    )


def _default_embedding_transport(
    url: str,
    headers: dict[str, str],
    body: bytes,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini embedding network error: {exc.reason}") from exc


class OpenAIEmbeddingProvider:
    def __init__(
        self,
        *,
        model: str,
        dimensions: int = EMBEDDING_DIMENSIONS,
        api_key: str | None = None,
        api_key_env: str | None = None,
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
            env_var = (api_key_env or "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
            resolved_key = api_key or os.environ.get(env_var)
            if not resolved_key:
                raise RuntimeError(
                    f"{env_var} environment variable is required for OpenAI embeddings"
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


class GeminiEmbeddingProvider:
    """Gemini REST embeddings client using models/<model>:embedContent with 1536-dim output."""

    def __init__(
        self,
        *,
        model: str = "gemini-embedding-001",
        dimensions: int = EMBEDDING_DIMENSIONS,
        api_key: str | None = None,
        api_key_env: str | None = None,
        transport: EmbeddingHttpTransport | None = None,
    ) -> None:
        cleaned_model = model.strip()
        if not cleaned_model:
            raise ValueError("Embedding model name must be non-empty")
        if dimensions != EMBEDDING_DIMENSIONS:
            raise ValueError(f"Expected dimensions={EMBEDDING_DIMENSIONS}, got {dimensions}")

        env_var = (api_key_env or "GEMINI_API_KEY").strip() or "GEMINI_API_KEY"
        resolved_key = api_key or os.environ.get(env_var)
        if not resolved_key:
            raise RuntimeError(f"{env_var} environment variable is required for Gemini embeddings")

        self._model_id = (
            cleaned_model[len("models/") :]
            if cleaned_model.startswith("models/")
            else cleaned_model
        )
        self._dimensions = dimensions
        self._api_key = resolved_key
        self._transport = transport or _default_embedding_transport

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def _endpoint_url(self) -> str:
        return f"{GEMINI_EMBED_API_BASE}/models/{self._model_id}:embedContent"

    def _embed_single(self, text: str, *, task_type: str) -> list[float]:
        payload: dict[str, Any] = {
            "model": f"models/{self._model_id}",
            "content": {"parts": [{"text": text}]},
            "taskType": task_type,
            "outputDimensionality": self._dimensions,
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }
        body = json.dumps(payload).encode("utf-8")
        status_code, resp_bytes = self._transport(self._endpoint_url, headers, body)

        if status_code >= 400:
            snippet = resp_bytes.decode("utf-8", errors="replace").strip()[:200]
            raise RuntimeError(f"Gemini embedding API error {status_code}: {snippet}")

        try:
            parsed = json.loads(resp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Invalid JSON from Gemini embedding API: {exc}") from exc

        embedding_obj = parsed.get("embedding") if isinstance(parsed, dict) else None
        raw_values = embedding_obj.get("values") if isinstance(embedding_obj, dict) else None
        if not isinstance(raw_values, list):
            raise RuntimeError("Gemini embedding API response missing embedding.values")

        vec = [float(v) for v in raw_values]
        if len(vec) != self._dimensions:
            raise RuntimeError(
                f"Provider returned embedding of length {len(vec)}, expected {self._dimensions}"
            )
        return vec

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        if not items:
            return []
        return [self._embed_single(text, task_type="RETRIEVAL_DOCUMENT") for text in items]

    def embed_query(self, query: str) -> list[float]:
        if not query.strip():
            raise ValueError("Query text must be non-empty")
        return self._embed_single(query, task_type="RETRIEVAL_QUERY")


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
            api_key_env=config.api_key_env,
        )
    if config.provider == "gemini":
        return GeminiEmbeddingProvider(
            model=config.model,
            dimensions=config.dimensions,
            api_key_env=config.api_key_env,
        )
    if config.provider == "fake":
        return FakeEmbeddingProvider(dimensions=config.dimensions)
    raise ValueError(f"Unsupported embedding provider: {config.provider!r}")
