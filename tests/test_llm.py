from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

import llm
from app.db.models import Clinic, LLMUsage
from app.db.repositories import ClinicRepository
from llm import (
    FakeLLMProvider,
    LLMConfigurationError,
    LLMError,
    SchemaValidationError,
    SpendCapExceededError,
)


class TopicPlanResult(BaseModel):
    title: str
    keywords: list[str]


def _write_models_yaml(tmp_path: Path, content: str) -> Path:
    cfg_path = tmp_path / "models.yaml"
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


def _create_clinic(session: Session, profile: dict[str, object] | None = None) -> Clinic:
    suffix = uuid.uuid4().hex[:8]
    repo = ClinicRepository(session)
    clinic = repo.create(
        name=f"Clinic {suffix}",
        website=f"https://clinic-{suffix}.example.com",
        niche="Primary Care",
        timezone="UTC",
        whatsapp_number="+15550100000",
        bridge_url=f"https://clinic-{suffix}.example.com/wp-json/bridge",
        bridge_secret_encrypted="encrypted-secret-token",
        profile=profile,
    )
    session.flush()
    return clinic


def test_changing_model_requires_only_yaml_edit(db_session: Session, tmp_path: Path) -> None:
    clinic = _create_clinic(db_session)
    cfg_v1 = _write_models_yaml(
        tmp_path,
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  topic_planning:
    provider: fake
    model: gpt-4o-mini
    max_tokens: 500
    input_cost_per_1m: "1.00"
    output_cost_per_1m: "2.00"
""",
    )
    fake_v1 = FakeLLMProvider(
        payload={"title": "Hypertension Basics", "keywords": ["blood pressure", "diet"]},
        input_tokens=200,
        output_tokens=100,
    )

    result_v1 = llm.call(
        "topic_planning",
        [{"role": "user", "content": "Plan topics for hypertension"}],
        TopicPlanResult,
        session=db_session,
        clinic_id=clinic.id,
        provider_override=fake_v1,
        config_path=cfg_v1,
    )

    assert isinstance(result_v1, TopicPlanResult)
    assert result_v1.title == "Hypertension Basics"
    assert fake_v1.calls[0]["model"] == "gpt-4o-mini"

    cfg_v2 = _write_models_yaml(
        tmp_path,
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  topic_planning:
    provider: fake
    model: gemini-2.5-flash
    max_tokens: 500
    input_cost_per_1m: "1.00"
    output_cost_per_1m: "2.00"
""",
    )
    fake_v2 = FakeLLMProvider(
        payload={"title": "Updated Hypertension Guide", "keywords": ["hypertension"]},
        input_tokens=150,
        output_tokens=75,
    )

    result_v2 = llm.call(
        "topic_planning",
        [{"role": "user", "content": "Plan topics for hypertension"}],
        TopicPlanResult,
        session=db_session,
        clinic_id=clinic.id,
        provider_override=fake_v2,
        config_path=cfg_v2,
    )

    assert isinstance(result_v2, TopicPlanResult)
    assert result_v2.title == "Updated Hypertension Guide"
    assert fake_v2.calls[0]["model"] == "gemini-2.5-flash"

    usage_rows = db_session.scalars(select(LLMUsage).where(LLMUsage.clinic_id == clinic.id)).all()
    assert len(usage_rows) == 2


def test_spend_cap_stops_calls_using_clinic_override_and_default_cap(
    db_session: Session, tmp_path: Path
) -> None:
    clinic = _create_clinic(db_session, profile={"monthly_spend_cap_usd": "0.001"})
    cfg_path = _write_models_yaml(
        tmp_path,
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  article_drafting:
    provider: fake
    model: gpt-4o
    max_tokens: 2000
    input_cost_per_1m: "5.00"
    output_cost_per_1m: "10.00"
""",
    )
    provider = FakeLLMProvider(
        payload={"title": "Draft", "keywords": ["care"]},
        input_tokens=100,
        output_tokens=100,
    )

    first = llm.call(
        "article_drafting",
        [{"role": "user", "content": "Write draft"}],
        TopicPlanResult,
        session=db_session,
        clinic_id=clinic.id,
        provider_override=provider,
        config_path=cfg_path,
    )
    assert first.title == "Draft"

    usage = LLMUsage(
        clinic_id=clinic.id,
        task="article_drafting",
        model="gpt-4o",
        input_tokens=100,
        output_tokens=100,
        cost=Decimal("0.001"),
    )
    db_session.add(usage)
    db_session.flush()

    with pytest.raises(SpendCapExceededError):
        llm.call(
            "article_drafting",
            [{"role": "user", "content": "Write another draft"}],
            TopicPlanResult,
            session=db_session,
            clinic_id=clinic.id,
            provider_override=provider,
            config_path=cfg_path,
        )


def test_retries_transient_errors_and_enforces_token_limit_and_schema(
    db_session: Session, tmp_path: Path
) -> None:
    clinic = _create_clinic(db_session)
    cfg_path = _write_models_yaml(
        tmp_path,
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  fact_checking:
    provider: fake
    model: gpt-4o-mini
    max_tokens: 100
    input_cost_per_1m: "0.50"
    output_cost_per_1m: "1.50"
""",
    )

    retrying_provider = FakeLLMProvider(
        payload={"verified": True},
        input_tokens=40,
        output_tokens=20,
        fail_transient_attempts=2,
    )
    json_schema = {
        "type": "object",
        "required": ["verified"],
    }
    dict_result = llm.call(
        "fact_checking",
        [{"role": "user", "content": "Check claim"}],
        json_schema,
        session=db_session,
        clinic_id=clinic.id,
        provider_override=retrying_provider,
        config_path=cfg_path,
    )
    assert dict_result == {"verified": True}
    assert len(retrying_provider.calls) == 3

    over_limit_provider = FakeLLMProvider(
        payload={"verified": True},
        input_tokens=10,
        output_tokens=150,
    )
    with pytest.raises(LLMError, match="exceeded configured max_tokens"):
        llm.call(
            "fact_checking",
            [{"role": "user", "content": "Check claim"}],
            json_schema,
            session=db_session,
            clinic_id=clinic.id,
            provider_override=over_limit_provider,
            config_path=cfg_path,
        )

    bad_schema_provider = FakeLLMProvider(
        payload={"wrong_field": "oops"},
        input_tokens=10,
        output_tokens=10,
    )
    with pytest.raises(SchemaValidationError):
        llm.call(
            "fact_checking",
            [{"role": "user", "content": "Check claim"}],
            TopicPlanResult,
            session=db_session,
            clinic_id=clinic.id,
            provider_override=bad_schema_provider,
            config_path=cfg_path,
        )


def test_unknown_task_raises_configuration_error(db_session: Session, tmp_path: Path) -> None:
    clinic = _create_clinic(db_session)
    cfg_path = _write_models_yaml(
        tmp_path,
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  topic_planning:
    provider: fake
    model: gpt-4o-mini
    max_tokens: 500
""",
    )
    with pytest.raises(LLMConfigurationError):
        llm.call(
            "nonexistent_task",
            [{"role": "user", "content": "Hello"}],
            {"type": "object"},
            session=db_session,
            clinic_id=clinic.id,
            provider_override=FakeLLMProvider(payload={}),
            config_path=cfg_path,
        )
