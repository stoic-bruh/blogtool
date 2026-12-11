from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.db.repositories import PostRepository
from sources.embeddings import EmbeddingProvider, build_embedding_provider

DEFAULT_MODELS_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "models.yaml"
DEFAULT_SIMILARITY_THRESHOLD = 0.60


class DuplicateMatch(BaseModel):
    model_config = ConfigDict(frozen=True)

    post_id: Any
    title: str
    similarity: float = Field(ge=-1.0, le=1.0)


class DuplicateTopicError(ValueError):
    def __init__(self, matches: list[DuplicateMatch], message: str | None = None) -> None:
        self.matches = matches
        if message is None:
            top = matches[0] if matches else None
            if top is not None:
                message = (
                    f"Duplicate topic detected matching post {top.post_id} "
                    f"('{top.title}') with similarity {top.similarity:.4f}."
                )
            else:
                message = "Duplicate topic detected."
        super().__init__(message)


def load_duplicate_threshold(config_path: Path | str | None = None) -> float:
    path = Path(config_path) if config_path is not None else DEFAULT_MODELS_CONFIG_PATH
    if not path.exists():
        msg = f"Models config file not found: {path}"
        raise FileNotFoundError(msg)

    raw_data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        msg = f"Invalid YAML structure in {path}: expected mapping at root"
        raise ValueError(msg)

    dup_section = raw_data.get("duplicate_detection")
    if not isinstance(dup_section, dict) or "similarity_threshold" not in dup_section:
        msg = f"Missing 'duplicate_detection.similarity_threshold' in {path}"
        raise KeyError(msg)

    threshold_raw = dup_section["similarity_threshold"]
    if isinstance(threshold_raw, bool) or not isinstance(threshold_raw, (int, float)):
        msg = f"Invalid 'similarity_threshold' in {path}: expected number"
        raise ValueError(msg)

    threshold = float(threshold_raw)
    if not (-1.0 <= threshold <= 1.0):
        msg = f"Invalid 'similarity_threshold' {threshold}: expected range [-1.0, 1.0]"
        raise ValueError(msg)
    return threshold


def build_duplicate_embedding_text(
    *,
    title: str,
    primary_keyword: str,
    summary: str = "",
) -> str:
    clean_title = title.strip()
    clean_keyword = primary_keyword.strip()
    clean_summary = summary.strip()
    return f"Title: {clean_title}\nKeyword: {clean_keyword}\nSummary: {clean_summary}"


def embed_post_text(
    *,
    title: str,
    primary_keyword: str,
    summary: str = "",
    embedder: EmbeddingProvider | None = None,
    config_path: Path | str | None = None,
) -> list[float]:
    active_embedder = (
        embedder if embedder is not None else build_embedding_provider(config_path=config_path)
    )
    text = build_duplicate_embedding_text(
        title=title,
        primary_keyword=primary_keyword,
        summary=summary,
    )
    vectors = active_embedder.embed_texts([text])
    if not vectors or not vectors[0]:
        msg = "Embedding provider returned an empty embedding vector."
        raise RuntimeError(msg)
    return list(vectors[0])


def find_duplicate_posts(
    session: Session,
    clinic_id: Any,
    *,
    title: str,
    primary_keyword: str,
    summary: str = "",
    embedder: EmbeddingProvider | None = None,
    threshold: float | None = None,
    config_path: Path | str | None = None,
    limit: int = 5,
) -> list[DuplicateMatch]:
    effective_threshold = (
        threshold if threshold is not None else load_duplicate_threshold(config_path=config_path)
    )
    query_embedding = embed_post_text(
        title=title,
        primary_keyword=primary_keyword,
        summary=summary,
        embedder=embedder,
        config_path=config_path,
    )
    repo = PostRepository(session)
    similar_rows = repo.find_similar_posts(
        clinic_id,
        query_embedding,
        min_similarity=effective_threshold,
        limit=limit,
    )
    matches: list[DuplicateMatch] = []
    for post, similarity in similar_rows:
        matches.append(
            DuplicateMatch(
                post_id=post.id,
                title=post.title,
                similarity=float(similarity),
            )
        )
    return matches


def assert_not_duplicate_before_drafting(
    session: Session,
    clinic_id: Any,
    *,
    title: str,
    primary_keyword: str,
    summary: str = "",
    embedder: EmbeddingProvider | None = None,
    threshold: float | None = None,
    config_path: Path | str | None = None,
) -> None:
    matches = find_duplicate_posts(
        session,
        clinic_id,
        title=title,
        primary_keyword=primary_keyword,
        summary=summary,
        embedder=embedder,
        threshold=threshold,
        config_path=config_path,
        limit=5,
    )
    if matches:
        raise DuplicateTopicError(matches=matches)
