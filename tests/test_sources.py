from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy.orm import Session

from app.db.models import SourceChunk, SourceDocument
from app.db.repositories import ClinicRepository, SystemSourceRepository
from sources import retrieve
from sources.cli import main as cli_main
from sources.embeddings import FakeEmbeddingProvider, load_embedding_config
from sources.ingest import (
    approve_source,
    chunk_text,
    estimate_tokens,
    extract_main_text,
    ingest_source,
)

SAMPLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Evidence-Based Knee Osteoarthritis Physiotherapy</title>
  <style>body { font-family: sans-serif; }</style>
  <script>window.analytics = true;</script>
</head>
<body>
  <header>
    <nav><a href="/home">Home</a> <a href="/contact">Contact Us</a></nav>
  </header>
  <main>
    <article>
      <h1>Managing Knee Osteoarthritis with Structured Exercise</h1>
      <p>Quadriceps strengthening and low-impact aerobic conditioning reduce joint pain
      and improve functional mobility in adults with mild to moderate knee osteoarthritis.</p>
      <p>Clinical guidelines recommend progressive resistance training three times per week
      paired with neuromuscular balance drills to stabilize the patellofemoral joint.</p>
    </article>
  </main>
  <footer>Copyright Clinic Network. Navigation links excluded.</footer>
</body>
</html>
"""


def _static_fetcher(pages: dict[str, str]) -> Callable[[str], str]:
    def _fetch(url: str) -> str:
        if url not in pages:
            raise ValueError(f"Unexpected URL requested in test: {url}")
        return pages[url]

    return _fetch


def test_unapproved_chunks_are_never_returned_until_approved(
    db_session: Session,
) -> None:
    embedder = FakeEmbeddingProvider()
    url = "https://guidelines.example.org/knee-oa"
    fetcher = _static_fetcher({url: SAMPLE_HTML})

    ingested = ingest_source(
        session=db_session,
        niche="orthopedics",
        url=url,
        license_note="CC BY 4.0 International - attribution permitted",
        embedder=embedder,
        fetcher=fetcher,
    )

    assert ingested.approved is False
    assert ingested.chunk_count >= 1
    assert ingested.title == "Evidence-Based Knee Osteoarthritis Physiotherapy"
    assert ingested.publisher == "guidelines.example.org"

    # Even with an exact-match query and k=10, unapproved chunks MUST NOT be returned.
    before_approval = retrieve(
        "orthopedics",
        "quadriceps strengthening knee osteoarthritis exercise",
        k=10,
        session=db_session,
        embedder=embedder,
    )
    assert before_approval == []

    # Approve the document and verify chunks are now returned with document_id.
    approved_doc = approve_source(session=db_session, document_id=ingested.document_id)
    assert approved_doc.approved is True

    after_approval = retrieve(
        "orthopedics",
        "quadriceps strengthening knee osteoarthritis exercise",
        k=10,
        session=db_session,
        embedder=embedder,
    )
    assert len(after_approval) == ingested.chunk_count
    assert all(chunk.document_id == ingested.document_id for chunk in after_approval)
    assert any("Quadriceps strengthening" in chunk.text for chunk in after_approval)
    assert after_approval[0].url == url
    assert after_approval[0].license_note == "CC BY 4.0 International - attribution permitted"


def test_niche_and_clinic_isolation_on_retrieve(db_session: Session) -> None:
    embedder = FakeEmbeddingProvider()
    clinic_repo = ClinicRepository(db_session)
    clinic_a = clinic_repo.create(
        name="Clinic A",
        website="https://clinic-a.example.com",
        niche="dental",
        timezone="UTC",
        whatsapp_number="+15550100001",
        bridge_url="https://clinic-a.example.com/bridge",
        bridge_secret_encrypted="enc",
    ).id
    clinic_b = clinic_repo.create(
        name="Clinic B",
        website="https://clinic-b.example.com",
        niche="dental",
        timezone="UTC",
        whatsapp_number="+15550100002",
        bridge_url="https://clinic-b.example.com/bridge",
        bridge_secret_encrypted="enc",
    ).id

    shared_doc = SourceDocument(
        clinic_id=None,
        niche="dental",
        url="https://shared.example.org/implant-care",
        title="Shared Implant Care Guide",
        publisher="shared.example.org",
        license_note="CC BY 4.0",
        approved=True,
        added_by="cli",
    )
    clinic_a_doc = SourceDocument(
        clinic_id=clinic_a,
        niche="dental",
        url="https://clinic-a.example.org/post-op",
        title="Clinic A Post-Op Protocol",
        publisher="clinic-a.example.org",
        license_note="Clinic internal approved",
        approved=True,
        added_by="clinic_a",
    )
    clinic_b_doc = SourceDocument(
        clinic_id=clinic_b,
        niche="dental",
        url="https://clinic-b.example.org/secret-protocol",
        title="Clinic B Private Protocol",
        publisher="clinic-b.example.org",
        license_note="Clinic internal approved",
        approved=True,
        added_by="clinic_b",
    )
    wrong_niche_doc = SourceDocument(
        clinic_id=None,
        niche="dermatology",
        url="https://shared.example.org/rosacea",
        title="Rosacea Care",
        publisher="shared.example.org",
        license_note="CC BY 4.0",
        approved=True,
        added_by="cli",
    )
    db_session.add_all([shared_doc, clinic_a_doc, clinic_b_doc, wrong_niche_doc])
    db_session.flush()

    db_session.add_all(
        [
            SourceChunk(
                document_id=shared_doc.id,
                chunk_index=0,
                text="Shared dental implant hygiene and peri-implantitis prevention.",
                embedding=embedder.embed_query(
                    "Shared dental implant hygiene and peri-implantitis prevention."
                ),
            ),
            SourceChunk(
                document_id=clinic_a_doc.id,
                chunk_index=0,
                text="Clinic A dental implant saline rinse instructions.",
                embedding=embedder.embed_query(
                    "Clinic A dental implant saline rinse instructions."
                ),
            ),
            SourceChunk(
                document_id=clinic_b_doc.id,
                chunk_index=0,
                text="Clinic B proprietary dental implant follow-up schedule.",
                embedding=embedder.embed_query(
                    "Clinic B proprietary dental implant follow-up schedule."
                ),
            ),
            SourceChunk(
                document_id=wrong_niche_doc.id,
                chunk_index=0,
                text="Dental implant mention inside dermatology document.",
                embedding=embedder.embed_query(
                    "Dental implant mention inside dermatology document."
                ),
            ),
        ]
    )
    db_session.flush()

    # Global query (clinic_id=None) sees only shared dental docs.
    global_results = retrieve(
        "dental",
        "dental implant hygiene protocol",
        k=10,
        session=db_session,
        clinic_id=None,
        embedder=embedder,
    )
    global_doc_ids = {item.document_id for item in global_results}
    assert global_doc_ids == {shared_doc.id}

    # Clinic A sees shared + Clinic A docs, never Clinic B or dermatology docs.
    clinic_a_results = retrieve(
        "dental",
        "dental implant hygiene protocol",
        k=10,
        session=db_session,
        clinic_id=clinic_a,
        embedder=embedder,
    )
    clinic_a_doc_ids = {item.document_id for item in clinic_a_results}
    assert clinic_a_doc_ids == {shared_doc.id, clinic_a_doc.id}
    assert clinic_b_doc.id not in clinic_a_doc_ids
    assert wrong_niche_doc.id not in clinic_a_doc_ids


@pytest.mark.parametrize(
    "bad_license",
    [
        "",
        "   ",
        "All rights reserved by publisher",
        "Copyright 2026 - ALL RIGHTS RESERVED.",
        "No reproduction permitted without written consent",
    ],
)
def test_rejects_missing_or_restrictive_license_notes(
    db_session: Session,
    bad_license: str,
) -> None:
    embedder = FakeEmbeddingProvider()
    url = f"https://example.org/source-{uuid.uuid4()}"
    fetcher = _static_fetcher({url: SAMPLE_HTML})

    with pytest.raises(ValueError, match="licen"):
        ingest_source(
            session=db_session,
            niche="orthopedics",
            url=url,
            license_note=bad_license,
            embedder=embedder,
            fetcher=fetcher,
        )


def test_duplicate_niche_and_url_is_rejected(db_session: Session) -> None:
    embedder = FakeEmbeddingProvider()
    url = "https://guidelines.example.org/duplicate-check"
    fetcher = _static_fetcher({url: SAMPLE_HTML})

    ingest_source(
        session=db_session,
        niche="orthopedics",
        url=url,
        license_note="Public domain government guidance",
        embedder=embedder,
        fetcher=fetcher,
    )

    with pytest.raises(ValueError, match="already exists"):
        ingest_source(
            session=db_session,
            niche="orthopedics",
            url=url,
            license_note="Public domain government guidance",
            embedder=embedder,
            fetcher=fetcher,
        )


def test_extract_main_text_strips_boilerplate() -> None:
    title, text = extract_main_text(SAMPLE_HTML)
    assert title == "Evidence-Based Knee Osteoarthritis Physiotherapy"
    assert "Quadriceps strengthening" in text
    assert "Home" not in text
    assert "Contact Us" not in text
    assert "window.analytics" not in text
    assert "Navigation links excluded" not in text


def test_chunk_text_splits_long_text_into_approx_500_token_chunks() -> None:
    paragraphs = [
        (
            f"Paragraph {idx}: Clinical rehabilitation protocol emphasizes progressive "
            "loading, joint range of motion restoration, patient education, and "
            "measurable functional outcomes across eight weeks of supervised therapy."
        )
        for idx in range(60)
    ]
    full_text = "\n\n".join(paragraphs)
    total_tokens = estimate_tokens(full_text)
    assert total_tokens > 1500

    chunks = chunk_text(full_text, target_tokens=500, overlap_tokens=50)
    assert len(chunks) >= 3
    for chunk in chunks:
        tokens = estimate_tokens(chunk)
        assert 100 <= tokens <= 520


def test_cli_add_and_approve_end_to_end(
    db_session: Session,
    capsys: pytest.CaptureFixture[str],
) -> None:
    embedder = FakeEmbeddingProvider()
    url = "https://guidelines.example.org/cli-flow"
    fetcher = _static_fetcher({url: SAMPLE_HTML})

    # Missing --license-note must cause argparse SystemExit with non-zero code.
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            ["add", "orthopedics", url],
            session=db_session,
            embedder=embedder,
            fetcher=fetcher,
        )
    assert exc_info.value.code != 0

    # Restrictive licence via CLI exits non-zero.
    bad_code = cli_main(
        ["add", "orthopedics", url, "--license-note", "All rights reserved"],
        session=db_session,
        embedder=embedder,
        fetcher=fetcher,
    )
    assert bad_code == 1

    # Valid add succeeds and keeps document unapproved.
    add_code = cli_main(
        [
            "add",
            "orthopedics",
            url,
            "--license-note",
            "CC BY 4.0",
            "--publisher",
            "Orthopedic Society",
        ],
        session=db_session,
        embedder=embedder,
        fetcher=fetcher,
    )
    assert add_code == 0
    captured = capsys.readouterr()
    assert "approved=False" in captured.out

    # Extract document_id from CLI output line "document_id=<uuid>"
    doc_id_str = ""
    for token in captured.out.split():
        if token.startswith("document_id="):
            doc_id_str = token.split("=", 1)[1]
            break
    doc_id = uuid.UUID(doc_id_str)

    assert (
        retrieve(
            "orthopedics",
            "patellofemoral joint stability",
            k=5,
            session=db_session,
            embedder=embedder,
        )
        == []
    )

    # Approving invalid UUID or unknown UUID fails cleanly.
    assert cli_main(["approve", "not-a-uuid"], session=db_session) == 1
    assert cli_main(["approve", str(uuid.uuid4())], session=db_session) == 1

    # Approving the created document succeeds and unlocks retrieval.
    approve_code = cli_main(["approve", str(doc_id)], session=db_session)
    assert approve_code == 0

    results = retrieve(
        "orthopedics",
        "patellofemoral joint stability",
        k=5,
        session=db_session,
        embedder=embedder,
    )
    assert len(results) >= 1
    assert results[0].document_id == doc_id
    assert results[0].publisher == "Orthopedic Society"


def test_load_embedding_config_from_yaml() -> None:
    cfg = load_embedding_config("config/models.yaml")
    assert cfg.provider == "openai"
    assert cfg.model == "text-embedding-3-small"
    assert cfg.dimensions == 1536


def test_repository_rejects_wrong_embedding_dimension(db_session: Session) -> None:
    repo = SystemSourceRepository(db_session)
    doc = repo.create_shared_document(
        niche="cardiology",
        url="https://example.org/bad-dim",
        title="Bad Dim",
        publisher="example.org",
        license_note="CC0",
        added_by="test",
    )
    with pytest.raises(ValueError, match="1536"):
        repo.add_shared_chunk(
            doc.id,
            chunk_index=0,
            text="Some text",
            embedding=[0.1, 0.2, 0.3],
        )
