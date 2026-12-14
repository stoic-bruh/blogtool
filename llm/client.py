from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, overload

import yaml
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Clinic, LLMUsage
from llm.providers import (
    FakeLLMProvider,
    GeminiProvider,
    LLMConfigurationError,
    LLMError,
    LLMProvider,
    OpenAIProvider,
    ProviderResponse,
    SchemaValidationError,
    SpendCapExceededError,
    TaskModelConfig,
    TransientLLMError,
)

MODEL_CONFIG_PATH_ENV = "MODEL_CONFIG_PATH"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "models.yaml"
ONE_MILLION = Decimal("1000000")
MAX_RETRIES = 2
BASE_BACKOFF_SECONDS = 0.01


@dataclass(frozen=True)
class LoadedModelsConfig:
    default_monthly_spend_cap_usd: Decimal
    tasks: dict[str, TaskModelConfig]


def resolve_models_config_path(config_path: Path | None = None) -> Path:
    if config_path is not None:
        return config_path
    env_path = os.environ.get(MODEL_CONFIG_PATH_ENV, "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_CONFIG_PATH


def load_models_config(config_path: Path | None = None) -> LoadedModelsConfig:
    target_path = resolve_models_config_path(config_path)
    if not target_path.exists():
        raise LLMConfigurationError(f"Model configuration file not found: {target_path}")

    raw_data = yaml.safe_load(target_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, Mapping):
        raise LLMConfigurationError("Invalid models.yaml format: root must be a mapping.")

    default_cap_raw = raw_data.get("default_monthly_spend_cap_usd", "50.00")
    try:
        default_cap = Decimal(str(default_cap_raw))
    except Exception as exc:
        raise LLMConfigurationError(
            "Invalid default_monthly_spend_cap_usd in models.yaml."
        ) from exc

    tasks_raw = raw_data.get("tasks")
    if not isinstance(tasks_raw, Mapping) or not tasks_raw:
        raise LLMConfigurationError(
            "Invalid models.yaml format: 'tasks' must be a non-empty mapping."
        )

    tasks: dict[str, TaskModelConfig] = {}
    for task_name, entry in tasks_raw.items():
        if not isinstance(entry, Mapping):
            raise LLMConfigurationError(f"Task config for '{task_name}' must be a mapping.")
        provider = str(entry.get("provider", "")).strip()
        model = str(entry.get("model", "")).strip()
        if not provider or not model:
            raise LLMConfigurationError(
                f"Task '{task_name}' must specify both 'provider' and 'model'."
            )
        max_tokens = int(entry.get("max_tokens", 1024))
        if max_tokens <= 0:
            raise LLMConfigurationError(f"Task '{task_name}' max_tokens must be positive.")
        input_cost = str(entry.get("input_cost_per_1m", "0"))
        output_cost = str(entry.get("output_cost_per_1m", "0"))
        raw_api_key_env = entry.get("api_key_env")
        api_key_env = (
            str(raw_api_key_env).strip()
            if isinstance(raw_api_key_env, str) and raw_api_key_env.strip()
            else None
        )
        tasks[str(task_name)] = TaskModelConfig(
            task=str(task_name),
            provider=provider,
            model=model,
            max_tokens=max_tokens,
            input_cost_per_1m=input_cost,
            output_cost_per_1m=output_cost,
            api_key_env=api_key_env,
        )

    return LoadedModelsConfig(
        default_monthly_spend_cap_usd=default_cap,
        tasks=tasks,
    )


def _resolve_clinic_spend_cap(
    session: Session,
    clinic_id: uuid.UUID,
    default_cap: Decimal,
) -> Decimal:
    clinic = session.scalars(select(Clinic).where(Clinic.id == clinic_id)).first()
    if clinic is None:
        raise LLMConfigurationError(f"Clinic not found: {clinic_id}")

    profile = getattr(clinic, "profile", None)
    if isinstance(profile, Mapping) and profile.get("monthly_spend_cap_usd") is not None:
        try:
            return Decimal(str(profile["monthly_spend_cap_usd"]))
        except Exception as exc:
            raise LLMConfigurationError("Invalid monthly_spend_cap_usd on clinic profile.") from exc
    return default_cap


def _current_month_spend_usd(session: Session, clinic_id: uuid.UUID) -> Decimal:
    now_utc = datetime.now(UTC)
    month_start = datetime(now_utc.year, now_utc.month, 1, tzinfo=UTC)

    stmt = select(LLMUsage).where(LLMUsage.clinic_id == clinic_id)
    if hasattr(LLMUsage, "created_at"):
        stmt = stmt.where(LLMUsage.created_at >= month_start)

    rows = session.scalars(stmt).all()
    total = Decimal("0")
    for row in rows:
        raw_cost = getattr(row, "cost", Decimal("0"))
        total += Decimal(str(raw_cost))
    return total


def _enforce_spend_cap(
    session: Session,
    clinic_id: uuid.UUID,
    default_cap: Decimal,
) -> None:
    cap = _resolve_clinic_spend_cap(session, clinic_id, default_cap)
    current_spend = _current_month_spend_usd(session, clinic_id)
    if current_spend >= cap:
        raise SpendCapExceededError(
            f"Clinic {clinic_id} monthly LLM spend ({current_spend}) "
            f"reached or exceeded cap ({cap})."
        )


def _build_provider(
    provider_name: str,
    *,
    api_key_env: str | None = None,
) -> LLMProvider:
    if provider_name == "openai":
        return OpenAIProvider(api_key_env=api_key_env)
    if provider_name == "gemini":
        return GeminiProvider(api_key_env=api_key_env)
    if provider_name == "fake":
        return FakeLLMProvider()
    raise LLMConfigurationError(f"Unsupported LLM provider: {provider_name}")


def _call_with_retries(
    provider: LLMProvider,
    config: TaskModelConfig,
    messages: Sequence[Mapping[str, Any]],
    schema: type[BaseModel] | dict[str, Any],
) -> ProviderResponse:
    for attempt in range(MAX_RETRIES + 1):
        try:
            return provider.generate(
                config=config,
                messages=messages,
                schema=schema,
            )
        except TransientLLMError:
            if attempt >= MAX_RETRIES:
                raise
            time.sleep(BASE_BACKOFF_SECONDS * (2**attempt))
    raise LLMError("Unreachable retry loop termination.")


def _validate_output_tokens(response: ProviderResponse, max_tokens: int) -> None:
    if response.output_tokens > max_tokens:
        raise LLMError(
            f"Output token count ({response.output_tokens}) exceeded "
            f"configured max_tokens ({max_tokens})."
        )


def _validate_schema_output[TModel: BaseModel](
    raw_json: str,
    schema: type[TModel] | dict[str, Any],
) -> TModel | dict[str, Any]:
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        try:
            return schema.model_validate_json(raw_json)
        except ValidationError as exc:
            raise SchemaValidationError(
                f"Response failed Pydantic schema validation: {exc}"
            ) from exc

    try:
        parsed_obj = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise SchemaValidationError(f"Response is not valid JSON: {exc}") from exc

    if not isinstance(parsed_obj, dict):
        raise SchemaValidationError("Response JSON root must be an object.")

    required_fields = schema.get("required")
    if isinstance(required_fields, list):
        missing = [field for field in required_fields if field not in parsed_obj]
        if missing:
            raise SchemaValidationError(f"Response JSON missing required fields: {missing}")

    return parsed_obj


def _calculate_cost_usd(
    config: TaskModelConfig,
    input_tokens: int,
    output_tokens: int,
) -> Decimal:
    in_rate = Decimal(config.input_cost_per_1m)
    out_rate = Decimal(config.output_cost_per_1m)
    input_cost = (Decimal(input_tokens) * in_rate) / ONE_MILLION
    output_cost = (Decimal(output_tokens) * out_rate) / ONE_MILLION
    return (input_cost + output_cost).quantize(Decimal("0.000001"))


def _record_usage(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    config: TaskModelConfig,
    response: ProviderResponse,
    cost_usd: Decimal,
) -> None:
    kwargs: dict[str, Any] = {
        "clinic_id": clinic_id,
        "task": config.task,
        "model": config.model,
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "cost": cost_usd,
    }
    optional_fields: dict[str, Any] = {
        "provider": config.provider,
        "total_tokens": response.input_tokens + response.output_tokens,
    }
    for attr_name, value in optional_fields.items():
        if hasattr(LLMUsage, attr_name):
            kwargs[attr_name] = value

    usage_row = LLMUsage(**kwargs)
    session.add(usage_row)
    session.flush()


@overload
def call[TModel: BaseModel](
    task: str,
    messages: Sequence[Mapping[str, Any]],
    schema: type[TModel],
    *,
    session: Session,
    clinic_id: uuid.UUID,
    provider_override: LLMProvider | None = None,
    config_path: Path | None = None,
) -> TModel: ...


@overload
def call(
    task: str,
    messages: Sequence[Mapping[str, Any]],
    schema: dict[str, Any],
    *,
    session: Session,
    clinic_id: uuid.UUID,
    provider_override: LLMProvider | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]: ...


def call[TModel: BaseModel](
    task: str,
    messages: Sequence[Mapping[str, Any]],
    schema: type[TModel] | dict[str, Any],
    *,
    session: Session,
    clinic_id: uuid.UUID,
    provider_override: LLMProvider | None = None,
    config_path: Path | None = None,
) -> TModel | dict[str, Any]:
    loaded_config = load_models_config(config_path)
    task_config = loaded_config.tasks.get(task)
    if task_config is None:
        raise LLMConfigurationError(f"Unknown LLM task '{task}' in configuration.")

    _enforce_spend_cap(session, clinic_id, loaded_config.default_monthly_spend_cap_usd)

    provider = provider_override or _build_provider(
        task_config.provider,
        api_key_env=task_config.api_key_env,
    )
    response = _call_with_retries(provider, task_config, messages, schema)
    _validate_output_tokens(response, task_config.max_tokens)

    validated = _validate_schema_output(response.raw_json, schema)
    cost_usd = _calculate_cost_usd(task_config, response.input_tokens, response.output_tokens)
    _record_usage(
        session,
        clinic_id=clinic_id,
        config=task_config,
        response=response,
        cost_usd=cost_usd,
    )
    return validated
