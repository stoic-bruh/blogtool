from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.repositories import SystemSourceRepository
from sources.embeddings import EmbeddingProvider, build_embedding_provider


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    chunk_index: int
    text: str
    title: str
    url: str
    publisher: str
    license_note: str
    distance: float


def retrieve(
    niche: str,
    query: str,
    k: int = 5,
    *,
    session: Session | None = None,
    clinic_id: uuid.UUID | None = None,
    embedder: EmbeddingProvider | None = None,
    config_path: Path | str | None = None,
) -> list[RetrievedChunk]:
    cleaned_niche = niche.strip()
    if not cleaned_niche:
        raise ValueError("niche must be non-empty")
    if not query.strip():
        raise ValueError("query must be non-empty")
    if k <= 0:
        return []

    active_embedder = (
        embedder if embedder is not None else build_embedding_provider(config_path=config_path)
    )
    query_embedding = active_embedder.embed_query(query)

    if session is not None:
        return _execute_retrieve(
            session=session,
            niche=cleaned_niche,
            query_embedding=query_embedding,
            k=k,
            clinic_id=clinic_id,
        )

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL environment variable is required when session is not provided"
        )
    engine = create_engine(database_url)
    try:
        with Session(engine) as managed_session:
            return _execute_retrieve(
                session=managed_session,
                niche=cleaned_niche,
                query_embedding=query_embedding,
                k=k,
                clinic_id=clinic_id,
            )
    finally:
        engine.dispose()


def _execute_retrieve(
    *,
    session: Session,
    niche: str,
    query_embedding: list[float],
    k: int,
    clinic_id: uuid.UUID | None,
) -> list[RetrievedChunk]:
    repo = SystemSourceRepository(session)
    rows = repo.retrieve_approved_chunks(
        niche,
        query_embedding,
        k,
        clinic_id=clinic_id,
    )
    return [
        RetrievedChunk(
            chunk_id=chunk.id,
            document_id=document.id,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            title=document.title,
            url=document.url,
            publisher=document.publisher,
            license_note=document.license_note,
            distance=distance,
        )
        for chunk, document, distance in rows
    ]
