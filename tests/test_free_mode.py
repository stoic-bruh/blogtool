from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from llm.client import _build_provider, load_models_config
from llm.providers import LLMConfigurationError
from planning.dataforseo import (
    ClinicSeedDataForSEOClient,
    HttpDataForSEOClient,
    build_dataforseo_client,
)
from sources.embeddings import (
    EMBEDDING_DIMENSIONS,
    GeminiEmbeddingProvider,
    build_embedding_provider,
)
from verify.verifier import CrossFamilyModelError, assert_cross_family_models


def test_gemini_embedding_provider_embed_texts_and_query() -> None:
    captured: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    expected_vec = [0.001 * (i % 10) for i in range(EMBEDDING_DIMENSIONS)]

    def fake_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        captured.append((url, headers, json.loads(body.decode("utf-8"))))
        return 200, json.dumps({"embedding": {"values": expected_vec}}).encode("utf-8")

    provider = GeminiEmbeddingProvider(
        model="gemini-embedding-001",
        dimensions=EMBEDDING_DIMENSIONS,
        api_key="test-gemini-key",
        transport=fake_transport,
    )

    doc_vecs = provider.embed_texts(["Physiotherapy exercises for knee recovery."])
    assert len(doc_vecs) == 1
    assert len(doc_vecs[0]) == EMBEDDING_DIMENSIONS
    assert doc_vecs[0] == expected_vec

    url, headers, payload = captured[0]
    assert url.endswith("/models/gemini-embedding-001:embedContent")
    assert headers["x-goog-api-key"] == "test-gemini-key"
    assert payload["model"] == "models/gemini-embedding-001"
    assert payload["outputDimensionality"] == EMBEDDING_DIMENSIONS
    assert payload["taskType"] == "RETRIEVAL_DOCUMENT"

    query_vec = provider.embed_query("knee recovery")
    assert len(query_vec) == EMBEDDING_DIMENSIONS
    assert captured[1][2]["taskType"] == "RETRIEVAL_QUERY"


def test_gemini_embedding_provider_rejects_bad_status_and_wrong_dimension() -> None:
    def error_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        return 429, b'{"error":{"message":"Quota exceeded"}}'

    provider_err = GeminiEmbeddingProvider(api_key="test-key", transport=error_transport)
    with pytest.raises(RuntimeError, match="429"):
        provider_err.embed_query("back pain")

    def short_vec_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        return 200, json.dumps({"embedding": {"values": [0.1, 0.2, 0.3]}}).encode("utf-8")

    provider_short = GeminiEmbeddingProvider(api_key="test-key", transport=short_vec_transport)
    with pytest.raises(RuntimeError, match="expected 1536"):
        provider_short.embed_query("back pain")


def test_build_embedding_provider_from_free_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODEL_CONFIG_PATH", "config/models.free.yaml")
    monkeypatch.setenv("GEMINI_API_KEY", "free-tier-key")

    provider = build_embedding_provider()
    assert isinstance(provider, GeminiEmbeddingProvider)
    assert provider.dimensions == EMBEDDING_DIMENSIONS


def test_models_config_api_key_env_and_model_config_path_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_cfg = tmp_path / "models.custom.yaml"
    custom_cfg.write_text(
        """
default_monthly_spend_cap_usd: "25.00"
tasks:
  topic_planning:
    provider: gemini
    model: gemini-2.5-flash-lite
    max_tokens: 1000
    input_cost_per_1m: "0.00"
    output_cost_per_1m: "0.00"
    api_key_env: GEMINI_PLANNING_KEY
  article_drafting:
    provider: gemini
    model: gemini-2.5-flash
    max_tokens: 2000
    input_cost_per_1m: "0.00"
    output_cost_per_1m: "0.00"
    api_key_env: GEMINI_DRAFT_KEY
  fact_checking:
    provider: gemini
    model: gemini-2.5-flash-lite
    max_tokens: 1500
    input_cost_per_1m: "0.00"
    output_cost_per_1m: "0.00"
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("MODEL_CONFIG_PATH", str(custom_cfg))
    monkeypatch.delenv("GEMINI_PLANNING_KEY", raising=False)

    loaded = load_models_config()
    assert loaded.tasks["topic_planning"].api_key_env == "GEMINI_PLANNING_KEY"
    assert loaded.tasks["article_drafting"].api_key_env == "GEMINI_DRAFT_KEY"
    assert loaded.tasks["fact_checking"].api_key_env is None

    with pytest.raises(LLMConfigurationError, match="GEMINI_PLANNING_KEY"):
        _build_provider("gemini", api_key_env="GEMINI_PLANNING_KEY")


def test_cross_family_verifier_opt_out_via_config_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALLOW_SAME_FAMILY_VERIFIER", raising=False)

    # Free config explicitly sets require_cross_family: false -> allowed
    assert_cross_family_models(config_path=Path("config/models.free.yaml"))

    class _GeminiStub:
        provider_name = "gemini"
        model_name = "gemini-2.5-flash"

    # Default config requires cross-family -> raises when both are Gemini
    with pytest.raises(CrossFamilyModelError):
        assert_cross_family_models(
            config_path=Path("config/models.yaml"),
            draft_provider=_GeminiStub(),  # type: ignore[arg-type]
            fact_provider=_GeminiStub(),  # type: ignore[arg-type]
        )

    # Explicit env override allows same-family verification even with default config
    monkeypatch.setenv("ALLOW_SAME_FAMILY_VERIFIER", "1")
    assert_cross_family_models(
        config_path=Path("config/models.yaml"),
        draft_provider=_GeminiStub(),  # type: ignore[arg-type]
        fact_provider=_GeminiStub(),  # type: ignore[arg-type]
    )


def test_clinic_seed_dataforseo_client_and_fallback_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATAFORSEO_LOGIN", raising=False)
    monkeypatch.delenv("DATAFORSEO_PASSWORD", raising=False)

    client = build_dataforseo_client(
        niche="physiotherapy",
        city="Bengaluru",
        services=["Sports Injury Rehab", "Back Pain Therapy"],
        common_patient_questions=["How long does ACL recovery take?"],
    )
    assert isinstance(client, ClinicSeedDataForSEOClient)

    ideas = client.fetch_keyword_ideas(
        ["Sports Injury Rehab"],
        location_name="Bengaluru",
        limit=10,
    )
    keywords = [idea.keyword for idea in ideas]
    assert "How long does ACL recovery take" in keywords
    assert "Sports Injury Rehab in Bengaluru" in keywords
    assert "physiotherapy clinic in Bengaluru" in keywords
    assert len(keywords) == len({k.lower() for k in keywords})

    serp = client.fetch_serp_results("Sports Injury Rehab", location_name="Bengaluru")
    assert serp == []

    # Paid credentials present -> returns HttpDataForSEOClient
    monkeypatch.setenv("DATAFORSEO_LOGIN", "user@example.com")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "secret-pass")
    paid_client = build_dataforseo_client(niche="physiotherapy", city="Bengaluru")
    assert isinstance(paid_client, HttpDataForSEOClient)
