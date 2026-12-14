from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

import openai
from google import genai
from google.genai import types
from pydantic import BaseModel


class LLMError(Exception):
    """Base exception for LLM layer errors."""


class TransientLLMError(LLMError):
    """Raised for transient provider or network errors eligible for retry."""


class LLMConfigurationError(LLMError):
    """Raised when model configuration or environment credentials are invalid."""


class SchemaValidationError(LLMError):
    """Raised when model output fails schema validation."""


class SpendCapExceededError(LLMError):
    """Raised when a clinic's monthly LLM spend reaches or exceeds its cap."""


@dataclass(frozen=True)
class TaskModelConfig:
    task: str
    provider: str
    model: str
    max_tokens: int
    input_cost_per_1m: str
    output_cost_per_1m: str
    api_key_env: str | None = None


@dataclass(frozen=True)
class ProviderResponse:
    raw_json: str
    input_tokens: int
    output_tokens: int


class LLMProvider(Protocol):
    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse: ...


def _extract_system_and_contents(
    messages: Sequence[Mapping[str, Any]],
) -> tuple[str | None, list[str]]:
    system_parts: list[str] = []
    user_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user"))
        content = str(msg.get("content", ""))
        if role == "system":
            if content:
                system_parts.append(content)
        else:
            user_parts.append(f"{role}: {content}" if role != "user" else content)
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    contents = user_parts if user_parts else [""]
    return system_instruction, contents


class OpenAIProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        api_key_env: str | None = None,
    ) -> None:
        env_var = (api_key_env or "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
        resolved_key = api_key or os.environ.get(env_var)
        if not resolved_key:
            raise LLMConfigurationError(f"{env_var} is not set.")
        self._client = openai.OpenAI(api_key=resolved_key)

    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse:
        formatted_messages: list[dict[str, Any]] = [
            {"role": str(m.get("role", "user")), "content": str(m.get("content", ""))}
            for m in messages
        ]
        try:
            if isinstance(schema, type) and issubclass(schema, BaseModel):
                completion = self._client.chat.completions.parse(
                    model=config.model,
                    messages=cast(Any, formatted_messages),
                    max_completion_tokens=config.max_tokens,
                    response_format=schema,
                )
                message = completion.choices[0].message
                parsed = message.parsed
                if parsed is not None:
                    raw_json = parsed.model_dump_json()
                elif message.content:
                    raw_json = message.content
                else:
                    raise SchemaValidationError("OpenAI response contained no parsed output.")
                usage = completion.usage
            else:
                response = self._client.chat.completions.create(
                    model=config.model,
                    messages=cast(Any, formatted_messages),
                    max_completion_tokens=config.max_tokens,
                    response_format={"type": "json_object"},
                )
                content = response.choices[0].message.content
                if not content:
                    raise SchemaValidationError("OpenAI response contained empty content.")
                raw_json = content
                usage = response.usage
        except SchemaValidationError:
            raise
        except openai.RateLimitError as exc:
            raise TransientLLMError(f"OpenAI rate limit error: {exc}") from exc
        except openai.APIConnectionError as exc:
            raise TransientLLMError(f"OpenAI connection error: {exc}") from exc
        except openai.APITimeoutError as exc:
            raise TransientLLMError(f"OpenAI timeout error: {exc}") from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code == 429:
                raise TransientLLMError(
                    f"OpenAI transient status {exc.status_code}: {exc}"
                ) from exc
            raise LLMError(f"OpenAI API error {exc.status_code}: {exc}") from exc
        except Exception as exc:
            raise LLMError(f"Unexpected OpenAI error: {exc}") from exc

        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        return ProviderResponse(
            raw_json=raw_json,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


class GeminiProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        api_key_env: str | None = None,
    ) -> None:
        env_var = (api_key_env or "GEMINI_API_KEY").strip() or "GEMINI_API_KEY"
        resolved_key = api_key or os.environ.get(env_var)
        if not resolved_key:
            raise LLMConfigurationError(f"{env_var} is not set.")
        self._client = genai.Client(api_key=resolved_key)

    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse:
        system_instruction, contents = _extract_system_and_contents(messages)
        response_schema: Any = schema
        gen_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=config.max_tokens,
            response_mime_type="application/json",
            response_schema=response_schema,
        )
        try:
            response = self._client.models.generate_content(
                model=config.model,
                contents=contents,
                config=gen_config,
            )
        except Exception as exc:
            message = str(exc).lower()
            transient_markers = (
                "429",
                "500",
                "502",
                "503",
                "504",
                "timeout",
                "unavailable",
                "resource_exhausted",
            )
            if any(token in message for token in transient_markers):
                raise TransientLLMError(f"Gemini transient error: {exc}") from exc
            raise LLMError(f"Gemini error: {exc}") from exc

        raw_text = response.text
        if not raw_text:
            raise SchemaValidationError("Gemini response contained empty text.")

        usage_meta = getattr(response, "usage_metadata", None)
        input_tokens = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
        return ProviderResponse(
            raw_json=raw_text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


class FakeLLMProvider:
    def __init__(
        self,
        *,
        payload: Mapping[str, Any] | str | None = None,
        input_tokens: int = 100,
        output_tokens: int = 50,
        fail_transient_attempts: int = 0,
    ) -> None:
        if payload is None:
            self._raw_json = "{}"
        elif isinstance(payload, str):
            self._raw_json = payload
        else:
            self._raw_json = json.dumps(dict(payload))
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._remaining_transient_failures = fail_transient_attempts
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse:
        self.calls.append(
            {
                "task": config.task,
                "provider": config.provider,
                "model": config.model,
                "max_tokens": config.max_tokens,
                "api_key_env": config.api_key_env,
                "messages": [dict(m) for m in messages],
                "schema": schema,
            }
        )
        if self._remaining_transient_failures > 0:
            self._remaining_transient_failures -= 1
            raise TransientLLMError("Simulated transient provider error")
        return ProviderResponse(
            raw_json=self._raw_json,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
        )
