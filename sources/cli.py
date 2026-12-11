from __future__ import annotations

import argparse
import os
import sys
import urllib.error
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from sources.embeddings import EmbeddingProvider
from sources.ingest import approve_source, ingest_source


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sources",
        description="Ingest and approve licensed source documents for clinic articles.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser(
        "add",
        help="Fetch, chunk, embed, and store a source document as unapproved.",
    )
    add_parser.add_argument("niche", help="Clinical niche identifier (e.g. dental).")
    add_parser.add_argument("url", help="Public HTTP/HTTPS URL of the source page.")
    add_parser.add_argument(
        "--license-note",
        required=True,
        help="Required licence note confirming permission to reuse this source.",
    )
    add_parser.add_argument(
        "--title",
        default=None,
        help="Optional override for the extracted page title.",
    )
    add_parser.add_argument(
        "--publisher",
        default=None,
        help="Optional publisher name (defaults to URL hostname).",
    )
    add_parser.add_argument(
        "--added-by",
        default="cli",
        help="Operator identifier recorded on the document (default: cli).",
    )

    approve_parser = subparsers.add_parser(
        "approve",
        help="Approve an ingested source document by UUID so its chunks can be retrieved.",
    )
    approve_parser.add_argument("id", help="UUID of the source document to approve.")

    return parser


@contextmanager
def _session_scope(provided_session: Session | None) -> Iterator[tuple[Session, bool]]:
    if provided_session is not None:
        yield provided_session, False
        return

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is required")

    engine = create_engine(database_url)
    try:
        with Session(engine) as session:
            yield session, True
    finally:
        engine.dispose()


def main(
    argv: Sequence[str] | None = None,
    *,
    session: Session | None = None,
    embedder: EmbeddingProvider | None = None,
    fetcher: Callable[[str], str] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        with _session_scope(session) as (active_session, owns_session):
            if args.command == "add":
                result = ingest_source(
                    session=active_session,
                    niche=args.niche,
                    url=args.url,
                    license_note=args.license_note,
                    title=args.title,
                    publisher=args.publisher,
                    added_by=args.added_by,
                    embedder=embedder,
                    fetcher=fetcher,
                )
                if owns_session:
                    active_session.commit()
                print(
                    f"Added document_id={result.document_id} "
                    f"niche={result.niche} "
                    f"chunks={result.chunk_count} "
                    f"approved={result.approved}"
                )
                return 0

            if args.command == "approve":
                try:
                    document_id = uuid.UUID(args.id)
                except ValueError:
                    print(f"Error: Invalid document UUID: {args.id!r}", file=sys.stderr)
                    return 1

                document = approve_source(
                    session=active_session,
                    document_id=document_id,
                )
                if owns_session:
                    active_session.commit()
                print(
                    f"Approved document_id={document.id} "
                    f"niche={document.niche} "
                    f"title={document.title!r}"
                )
                return 0

            print(f"Error: Unknown command {args.command!r}", file=sys.stderr)
            return 1
    except (ValueError, RuntimeError, urllib.error.URLError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
