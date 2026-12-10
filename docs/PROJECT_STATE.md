# PROJECT_STATE.md

**Current Milestone:** Task 4 (LLM Layer) Complete
**Verification Status:** All checks passing — `pytest` (18 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Completed Tasks

- **Task 1 — Project Skeleton:** FastAPI app factory, health endpoint, project tooling (`uv`, `ruff`, `mypy`, `pytest`), and migration script.
- **Task 2 — Database & Tenant Isolation:** 11 SQLAlchemy ORM tables, `0001_initial_schema` Alembic migration, pgvector embedding dimension config (`1536`), tenant-scoped and system-level repositories, and post status transition guards.
- **Task 3 — Job Runner:** `JobStatus`, idempotent `JobRepository.enqueue`, `SystemJobRepository`, `JobRegistry`, and `JobRunner` using PostgreSQL `FOR UPDATE SKIP LOCKED` with retry backoff.
- **Task 4 — LLM Layer:** YAML-configured multi-provider LLM abstraction (`OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`), per-clinic monthly spend cap enforcement, transient retry with backoff, `max_tokens` enforcement, Pydantic/JSON Schema validation, and `LLMUsage` recording.

---

## File Tree

```text
.
├── docs/PROJECT_STATE.md
├── pyproject.toml
├── uv.lock
├── alembic/
│   └── versions/
│       └── 0001_initial_schema.py
├── app/
│   ├── main.py
│   └── db/
│       ├── __init__.py
│       ├── models.py
│       ├── repositories.py
│       └── session.py
├── config/
│   └── models.yaml
├── llm/
│   ├── __init__.py
│   ├── client.py
│   └── providers.py
├── scripts/
│   └── migrate.ps1
├── tests/
│   ├── test_llm.py          # 4 tests (Task 4)
│   └── ...                  # 14 tests (Tasks 1–3; 18 tests total)
└── workers/
    ├── __init__.py
    ├── registry.py
    └── runner.py
```

---

## Dependencies Added (Task 4)

- Runtime (`pyproject.toml`, `uv.lock` updated): `pyyaml>=6.0.4`, `openai>=3.66.0`, `google-genai>=3.9.0`
- Dev: `types-pyyaml`

---

## Public Module Interfaces & Signatures

### `app/main.py`
- `HealthResponse`
- `health()`
- `create_app()`
- `app`

### `app/db/session.py`
- `get_database_url()`
- `create_db_engine()`
- `create_session_factory()`
- `get_session()`

### `app/db/models.py`
- `EMBEDDING_DIMENSIONS = 1536`
- Enums: `PostStatus`, `JobStatus`
- ORM Base & Models: `Base`, `Clinic`, `SourceDocument`, `SourceChunk`, `ContentPlan`, `PlanItem`, `Post`, `PostVersion`, `Job`, `Notification`, `PublishLog`, `LLMUsage`

### `app/db/repositories.py`
- Constants & Exceptions:
  - `ALLOWED_POST_TRANSITIONS`
  - `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`
  - `InvalidPostStatusTransitionError`
- Repositories:
  - `ClinicRepository`
  - `SystemSourceRepository`
  - `SourceRepository`
  - `ContentPlanRepository`
  - `PlanItemRepository`
  - `PostRepository`
  - `PostVersionRepository`
  - `JobRepository` (includes idempotent `enqueue`)
  - `SystemJobRepository`
  - `NotificationRepository`
  - `PublishLogRepository`
  - `LLMUsageRepository`

### `app/db/__init__.py`
- Re-exports session helpers, ORM models, enums, and repositories from `app.db.session`, `app.db.models`, and `app.db.repositories`.

### `workers/registry.py`
- `JobHandler`
- `JobHandlerRegistrationError`
- `JobHandlerNotFoundError`
- `JobRegistry`

### `workers/runner.py`
- `calculate_backoff_seconds`
- `WorkerConfig`
- `JobExecutionResult`
- `JobRunner`

### `workers/__init__.py`
- Re-exports all public symbols from `workers.registry` and `workers.runner`.

### `llm/providers.py`
- Exceptions:
  - `LLMError`
  - `TransientLLMError`
  - `LLMConfigurationError`
  - `SchemaValidationError`
  - `SpendCapExceededError`
- Data Models & Protocol:
  - `TaskModelConfig`
  - `ProviderResponse`
  - `LLMProvider` (`Protocol`)
- Provider Implementations:
  - `OpenAIProvider`
  - `GeminiProvider`
  - `FakeLLMProvider`

### `llm/client.py`
- `LoadedModelsConfig`
- `load_models_config(config_path: Path | None = None) -> LoadedModelsConfig`
- `call(task: str, messages: Sequence[Mapping[str, Any]], schema: type[TModel] | dict[str, Any], *, session: Session, clinic_id: uuid.UUID, provider_override: LLMProvider | None = None, config_path: Path | None = None) -> TModel | dict[str, Any]`
  - Enforces per-clinic monthly spend cap from `clinic.profile["monthly_spend_cap_usd"]` or `default_monthly_spend_cap_usd`.
  - Retries `TransientLLMError` with backoff.
  - Enforces configured `max_tokens`.
  - Validates structured output against Pydantic model or JSON Schema.
  - Persists an `LLMUsage` row for usage and cost tracking.

### `llm/__init__.py`
- Re-exports `call`, `load_models_config`, `LoadedModelsConfig`, `FakeLLMProvider`, `GeminiProvider`, `OpenAIProvider`, `LLMProvider`, `ProviderResponse`, `TaskModelConfig`, `LLMError`, `TransientLLMError`, `LLMConfigurationError`, `SchemaValidationError`, and `SpendCapExceededError`.

### `config/models.yaml`
- `default_monthly_spend_cap_usd: "50.00"`
- Configured tasks: `topic_planning`, `article_drafting`, `fact_checking`
- Per-task keys: `provider`, `model`, `max_tokens`, `input_cost_per_1m`, `output_cost_per_1m`

---

## Environment Variables

### Application & Database
- `APP_ENV`
- `APP_HOST`
- `APP_PORT`
- `LOG_LEVEL`
- `POSTGRES_USER`
- `POSTGRES_PASSWORD`
- `POSTGRES_DB`
- `POSTGRES_HOST`
- `POSTGRES_PORT`
- `DATABASE_URL`

### LLM Providers
- `OPENAI_API_KEY` (required when invoking `OpenAIProvider`)
- `GEMINI_API_KEY` (required when invoking `GeminiProvider`)

### Test-Only
- `TEST_DATABASE_URL`
- `CI`
- `ALLOW_DB_SKIP`

---

## Database Tables & Migrations

### Migrations
- `0001_initial_schema` — creates all 11 initial tables (no additional migrations needed for Task 4; LLM tracking uses existing `LLMUsage` and `Clinic` tables).

### Tables (11)
1. `Clinic` — tenant root (stores `profile`, including optional `monthly_spend_cap_usd`)
2. `SourceDocument` — clinic source materials
3. `SourceChunk` — chunked text with vector embeddings (`EMBEDDING_DIMENSIONS = 1536`)
4. `ContentPlan` — clinic content schedules/plans
5. `PlanItem` — individual planned content entries
6. `Post` — blog post entities governed by `PostStatus` transitions
7. `PostVersion` — versioned post drafts/revisions
8. `Job` — background job queue records governed by `JobStatus`
9. `Notification` — clinic/user notifications
10. `PublishLog` — publishing audit trail
11. `LLMUsage` — per-clinic LLM call token/cost records

---

## Decisions Made

- **Repository-Enforced Tenant Isolation:** All clinic-owned data is accessed through clinic-scoped repositories; cross-tenant worker/system operations are explicitly isolated in `SystemSourceRepository` and `SystemJobRepository`.
- **Explicit Post Lifecycle State Machine:** Status changes are validated against `ALLOWED_POST_TRANSITIONS` and `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`, raising `InvalidPostStatusTransitionError` on invalid transitions.
- **PostgreSQL-Backed Job Queue:** Uses `FOR UPDATE SKIP LOCKED` for safe concurrent worker claiming, idempotent `JobRepository.enqueue`, and backoff scheduling via `calculate_backoff_seconds`.
- **YAML-Driven Model Routing:** Task-to-provider/model mappings, token limits, and pricing live in `config/models.yaml`, allowing model swaps without code changes.
- **Provider Abstraction & Testability:** LLM calls target the `LLMProvider` protocol (`OpenAIProvider`, `GeminiProvider`), with `provider_override` and `FakeLLMProvider` enabling deterministic offline tests.
- **Cost & Output Guardrails in `llm.client.call`:** Monthly spend caps are checked against `LLMUsage` before provider invocation (per-clinic `clinic.profile["monthly_spend_cap_usd"]` falling back to `default_monthly_spend_cap_usd: "50.00"`), responses are validated against Pydantic or JSON Schema, transient failures are retried with backoff, and every call records an `LLMUsage` row.
- **Strict Quality Gates:** All changes must pass `pytest`, `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

### Known Issues
- `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. **Workaround:** run `uv run alembic upgrade head` directly.

### Unfinished / Upcoming Work
- Source ingestion, chunking, and embedding generation pipeline (`SourceDocument` / `SourceChunk`).
- Concrete job handlers registered in `JobRegistry` for content workflows (`topic_planning`, `article_drafting`, `fact_checking`, publishing, and notifications).
- Content planning, drafting, versioning, fact-checking, and publishing orchestration services.
- HTTP API endpoints beyond `/health` (clinic management, source upload, content plans, post preview/approval/publishing).
- Worker entrypoint / process runner wiring and end-to-end integration tests across ingestion, LLM generation, and publishing.
- Fixing `scripts/migrate.ps1` stderr handling for PowerShell.
