from __future__ import annotations

import math
import re
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from sqlalchemy.orm import Session

from app.db.models import SourceDocument
from app.db.repositories import SystemSourceRepository
from sources.embeddings import EmbeddingProvider, build_embedding_provider

_RESTRICTIVE_LICENSE_PHRASES: tuple[str, ...] = (
    "all rights reserved",
    "no reproduction",
    "not for reproduction",
    "do not reproduce",
    "unauthorized reproduction prohibited",
    "no commercial or derivative use",
)

_IGNORED_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "canvas",
        "iframe",
        "nav",
        "footer",
        "header",
        "aside",
        "form",
        "button",
    }
)

_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "div",
        "section",
        "article",
        "main",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "blockquote",
        "pre",
        "tr",
        "br",
    }
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class IngestedSource:
    document_id: uuid.UUID
    niche: str
    url: str
    title: str
    publisher: str
    license_note: str
    approved: bool
    chunk_count: int


def validate_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid HTTP/HTTPS source URL: {url!r}")
    return cleaned


def validate_license_note(license_note: str) -> str:
    cleaned = license_note.strip()
    if not cleaned:
        raise ValueError("A non-empty --license-note confirming reuse permission is required.")
    lowered = cleaned.lower()
    for phrase in _RESTRICTIVE_LICENSE_PHRASES:
        if phrase in lowered:
            raise ValueError(
                f"Source licence does not permit reuse (matched {phrase!r}): {cleaned!r}"
            )
    return cleaned


def fetch_url(url: str, *, timeout_seconds: float = 15.0) -> str:
    validated = validate_url(url)
    request = urllib.request.Request(
        validated,
        headers={"User-Agent": "ClinicBlogBot/1.0 (+source-ingest)"},
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        raw_bytes: bytes = response.read()
    return raw_bytes.decode(charset, errors="replace")


class _MainTextHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._in_title = False
        self._in_h1 = False
        self._main_depth = 0
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._main_parts: list[str] = []
        self._body_parts: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        lower = tag.lower()
        if lower in _IGNORED_TAGS:
            self._ignored_depth += 1
            return
        if self._ignored_depth > 0:
            return
        if lower == "title":
            self._in_title = True
        elif lower == "h1":
            self._in_h1 = True
        if lower in {"main", "article"}:
            self._main_depth += 1
        if lower in _BLOCK_TAGS:
            self._append_text("\n\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _IGNORED_TAGS:
            if self._ignored_depth > 0:
                self._ignored_depth -= 1
            return
        if self._ignored_depth > 0:
            return
        if lower == "title":
            self._in_title = False
        elif lower == "h1":
            self._in_h1 = False
        if lower in {"main", "article"} and self._main_depth > 0:
            self._main_depth -= 1
        if lower in _BLOCK_TAGS:
            self._append_text("\n\n")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._in_h1:
            self._h1_parts.append(data)
        self._append_text(data)

    def _append_text(self, chunk: str) -> None:
        if self._main_depth > 0:
            self._main_parts.append(chunk)
        self._body_parts.append(chunk)

    @property
    def title(self) -> str:
        raw = " ".join("".join(self._title_parts).split())
        if raw:
            return raw
        return " ".join("".join(self._h1_parts).split())

    @property
    def main_text(self) -> str:
        primary = _normalize_paragraphs("".join(self._main_parts))
        if primary:
            return primary
        return _normalize_paragraphs("".join(self._body_parts))


def _normalize_paragraphs(raw: str) -> str:
    paragraphs: list[str] = []
    for block in re.split(r"\n{2,}", raw):
        cleaned = " ".join(block.split())
        if cleaned:
            paragraphs.append(cleaned)
    return "\n\n".join(paragraphs)


def extract_main_text(
    html_content: str,
    *,
    fallback_title: str = "",
) -> tuple[str, str]:
    parser = _MainTextHTMLParser()
    parser.feed(html_content)
    parser.close()

    title = parser.title or fallback_title.strip()
    text = parser.main_text
    if not text:
        raise ValueError("No readable text content extracted from HTML")
    return title, text


def estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    word_count = len(stripped.split())
    char_estimate = math.ceil(len(stripped) / 4)
    return max(word_count, char_estimate)


def _split_oversized_unit(unit: str, target_tokens: int) -> list[str]:
    if estimate_tokens(unit) <= target_tokens:
        return [unit.strip()]

    sentences = [sent.strip() for sent in _SENTENCE_SPLIT_RE.split(unit.strip()) if sent.strip()]
    if len(sentences) > 1:
        pieces: list[str] = []
        for sent in sentences:
            pieces.extend(_split_oversized_unit(sent, target_tokens))
        return pieces

    words = unit.split()
    word_pieces: list[str] = []
    current_words: list[str] = []
    for word in words:
        candidate = " ".join([*current_words, word])
        if current_words and estimate_tokens(candidate) > target_tokens:
            word_pieces.append(" ".join(current_words))
            current_words = [word]
        else:
            current_words.append(word)
    if current_words:
        word_pieces.append(" ".join(current_words))
    return word_pieces


def chunk_text(
    text: str,
    *,
    target_tokens: int = 500,
    overlap_tokens: int = 50,
) -> list[str]:
    if target_tokens <= 0:
        raise ValueError("target_tokens must be positive")
    if overlap_tokens < 0 or overlap_tokens >= target_tokens:
        raise ValueError("overlap_tokens must satisfy 0 <= overlap_tokens < target_tokens")

    normalized = _normalize_paragraphs(text)
    if not normalized:
        return []

    atomic_units: list[str] = []
    for paragraph in normalized.split("\n\n"):
        atomic_units.extend(_split_oversized_unit(paragraph, target_tokens))

    chunks: list[str] = []
    current_units: list[str] = []

    for unit in atomic_units:
        candidate = "\n\n".join([*current_units, unit])
        if current_units and estimate_tokens(candidate) > target_tokens:
            chunks.append("\n\n".join(current_units))
            overlap_units: list[str] = []
            if overlap_tokens > 0:
                for prev in reversed(current_units):
                    trial = "\n\n".join([prev, *overlap_units])
                    if estimate_tokens(trial) <= overlap_tokens:
                        overlap_units.insert(0, prev)
                    else:
                        break
            current_units = [*overlap_units, unit]
        else:
            current_units.append(unit)

    if current_units:
        chunks.append("\n\n".join(current_units))

    return chunks


def ingest_source(
    *,
    session: Session,
    niche: str,
    url: str,
    license_note: str,
    title: str | None = None,
    publisher: str | None = None,
    added_by: str = "cli",
    embedder: EmbeddingProvider | None = None,
    fetcher: Callable[[str], str] | None = None,
    config_path: Path | str | None = None,
    target_tokens: int = 500,
) -> IngestedSource:
    cleaned_niche = niche.strip()
    if not cleaned_niche:
        raise ValueError("niche must be non-empty")

    validated_url = validate_url(url)
    validated_license = validate_license_note(license_note)
    hostname = urllib.parse.urlparse(validated_url).hostname or validated_url

    active_fetcher = fetcher if fetcher is not None else fetch_url
    html_content = active_fetcher(validated_url)
    extracted_title, main_text = extract_main_text(
        html_content,
        fallback_title=hostname,
    )

    final_title = (
        title.strip() if title is not None and title.strip() else extracted_title
    ) or hostname
    final_publisher = publisher.strip() if publisher is not None and publisher.strip() else hostname
    final_added_by = added_by.strip() or "cli"

    chunks = chunk_text(main_text, target_tokens=target_tokens)
    if not chunks:
        raise ValueError("No text chunks produced from source URL")

    active_embedder = (
        embedder if embedder is not None else build_embedding_provider(config_path=config_path)
    )
    vectors = active_embedder.embed_texts(chunks)

    repo = SystemSourceRepository(session)
    document = repo.create_shared_document(
        niche=cleaned_niche,
        url=validated_url,
        title=final_title,
        publisher=final_publisher,
        license_note=validated_license,
        added_by=final_added_by,
        approved=False,
    )
    for idx, (chunk_str, vector) in enumerate(zip(chunks, vectors, strict=True)):
        repo.add_shared_chunk(
            document.id,
            chunk_index=idx,
            text=chunk_str,
            embedding=vector,
        )

    return IngestedSource(
        document_id=document.id,
        niche=document.niche,
        url=document.url,
        title=document.title,
        publisher=document.publisher,
        license_note=document.license_note,
        approved=document.approved,
        chunk_count=len(chunks),
    )


def approve_source(
    *,
    session: Session,
    document_id: uuid.UUID,
) -> SourceDocument:
    repo = SystemSourceRepository(session)
    return repo.approve_document(document_id)
