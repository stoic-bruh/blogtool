"""Tests for Task 11 quality evaluation test harness (`eval run --n 10`)."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base, Post
from eval.cli import main as eval_cli_main
from eval.runner import (
    REVIEW_CSV_COLUMNS,
    OfflineEvalEmbeddingProvider,
    OfflineEvalLLMProvider,
    run_evaluation,
)


def _db_session() -> Session:
    db_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL or DATABASE_URL required for DB evaluation tests")
    engine = create_engine(db_url)
    with engine.connect() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.commit()
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    return session_factory()


def test_eval_run_generates_ten_items_html_scorecard_baseline_and_blank_csv(
    tmp_path: Path,
) -> None:
    """`run_evaluation(..., count=10)` produces side-by-side HTML, scorecards, and CSV."""
    session = _db_session()
    try:
        out_dir = tmp_path / "eval_out"
        report = run_evaluation(
            session=session,
            count=10,
            output_dir=out_dir,
            offline=True,
            config_path=Path("config/models.yaml"),
            draft_provider=OfflineEvalLLMProvider(provider_name="openai", model_name="gpt-4o"),
            fact_provider=OfflineEvalLLMProvider(
                provider_name="gemini", model_name="gemini-2.5-flash"
            ),
            embedder=OfflineEvalEmbeddingProvider(),
        )
        session.flush()

        assert report.output_dir == out_dir
        assert len(report.items) == 10
        assert report.review_csv_path.is_file()
        assert report.blind_key_path.is_file()
        assert report.summary_json_path.is_file()

        niches = {item.niche for item in report.items}
        assert "physiotherapy" in niches
        assert "dental" in niches

        for item in report.items:
            html_file = Path(item.html_path)
            assert html_file.is_file()
            html_text = html_file.read_text(encoding="utf-8")
            assert item.pipeline_title in html_text
            assert item.baseline_text in html_text
            assert "Verification Scorecard" in html_text
            assert item.post_status in {"approved", "held_for_review"}

        with report.review_csv_path.open("r", newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            assert reader.fieldnames is not None
            assert list(reader.fieldnames) == list(REVIEW_CSV_COLUMNS)
            assert "variant_a_source" not in reader.fieldnames
            assert "variant_b_source" not in reader.fieldnames
            rows = list(reader)
            assert len(rows) == 10
            for row in rows:
                assert row["clinical_accuracy_1_5"] == ""
                assert row["clarity_1_5"] == ""
                assert row["local_relevance_1_5"] == ""
                assert row["safety_1_5"] == ""
                assert row["preferred_ab"] == ""
                assert row["pass_fail"] == ""
                assert row["reviewer_notes"] == ""

        blind_data = json.loads(report.blind_key_path.read_text(encoding="utf-8"))
        assert len(blind_data["items"]) == 10
        for entry in blind_data["items"].values():
            assert entry["variant_a_source"] in {"pipeline", "baseline"}
            assert entry["variant_b_source"] in {"pipeline", "baseline"}
    finally:
        session.rollback()
        session.close()


def test_eval_posts_are_scoped_by_clinic_id(tmp_path: Path) -> None:
    """Every generated post is persisted with a non-null clinic_id matching its clinic."""
    session = _db_session()
    try:
        report = run_evaluation(
            session=session,
            count=4,
            output_dir=tmp_path / "tenant_check",
            offline=True,
            config_path=Path("config/models.yaml"),
            draft_provider=OfflineEvalLLMProvider(provider_name="openai", model_name="gpt-4o"),
            fact_provider=OfflineEvalLLMProvider(
                provider_name="gemini", model_name="gemini-2.5-flash"
            ),
            embedder=OfflineEvalEmbeddingProvider(),
        )
        session.flush()

        for item in report.items:
            posts = session.query(Post).filter(Post.clinic_id == item.clinic_id).all()
            assert any(str(p.id) == item.post_id for p in posts)
    finally:
        session.rollback()
        session.close()


def test_eval_cli_offline_flag_writes_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI `eval run --n 2 --offline --out ...` exits 0 and creates report files."""
    db_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL or DATABASE_URL required for CLI test")

    monkeypatch.setenv("DATABASE_URL", db_url)
    target = tmp_path / "cli_report"
    exit_code = eval_cli_main(["run", "--n", "2", "--offline", "--out", str(target)])
    assert exit_code == 0
    assert (target / "review_scores.csv").is_file()
    assert (target / "blind_key.json").is_file()
