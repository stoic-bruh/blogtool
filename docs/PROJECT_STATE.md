# PROJECT_STATE.md

**Current Milestone:** Task 5 (Clinic Profile) Complete
**Verification Status:** All checks passing — `pytest` (25 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Completed Tasks

- **Task 1 — Project Skeleton:** FastAPI app factory, health endpoint, project tooling (`uv`, `ruff`, `mypy`, `pytest`), and migration script.
- **Task 2 — Database & Tenant Isolation:** 11 SQLAlchemy ORM tables, `0001_initial_schema` Alembic migration, pgvector embedding dimension config (`1536`), tenant-scoped and system-level repositories, and post status transition guards.
- **Task 3 — Job Runner:** `JobStatus`, idempotent `JobRepository.enqueue`, `SystemJobRepository`, `JobRegistry`, and `JobRunner` using PostgreSQL `FOR UPDATE SKIP LOCKED` with retry backoff.
- **Task 4 — LLM Layer:** YAML-configured multi-provider LLM abstraction (`OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`), per-clinic monthly spend cap enforcement, transient retry with backoff, `max_tokens` enforcement, Pydantic/JSON Schema validation, and `LLMUsage` recording.
- **Task 5 — Clinic Profile:** Pydantic clinic profile models (`PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`), `ZoneInfo`/E.164/`HH:MM`/length/consent validation, Fernet encryption (`BRIDGE_ENCRYPTION_KEY`) for bridge secrets, and `ClinicRepository` profile CRUD methods.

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
│   ├── clinic_profile.py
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
│   ├── test_clinic_profile.py  # 7 tests (Task 5)
│   ├── test_llm.py             # 4 tests (Task 4)
│   └── ...                     # 14 tests (Tasks 1–3; 25 tests total)
└── workers/
    ├── __init__.py
    ├── registry.py
    └── runner.py
```

---

## Dependencies

- Runtime (`pyproject.toml`, `uv.lock`): `alembic`, `fastapi`, `pgvector`, `psycopg[binary]`, `pydantic`, `sqlalchemy`, `uvicorn`, `pyyaml>=6.0.4`, `openai>=3.66.0`, `google-genai>=3.9.0` (with `cryptography>=51.0.1` installed in `.venv` for Fernet encryption).
- Dev: `httpx`, `mypy`, `pytest`, `ruff`, `types-pyyaml`.

---

## Public Module Interfaces & Signatures

### `app/main.py`
- `HealthResponse`, `health()`, `create_app()`, `app`

### `app/clinic_profile.py`
- Constants & Exceptions: `BRIDGE_ENCRYPTION_ENV_VAR = "BRIDGE_ENCRYPTION_KEY"`, `BridgeEncryptionError(RuntimeError)`
- Encryption Helpers:
  - `get_fernet(key: str | None = None) -> Fernet`
  - `encrypt_bridge_secret(plaintext: str, key: str | None = None) -> str`
  - `decrypt_bridge_secret(ciphertext: str, key: str | None = None) -> str`
- Models:
  - `PostingSchedule` (`posting_frequency`, `posting_days`, `posting_time`)
  - `ClinicProfileBase` (identity, `specialty`, `services`, `locations`, `doctors`, `tone`, `topics_to_include`, `topics_and_claims_to_avoid`, `common_patient_questions` [exactly 5], schedule, `whatsapp_number` [E.164], `whatsapp_consent` [default `False`], `whatsapp_consent_at` [tz-aware], `notifications_enabled` [default `False`, requires consent + timestamp + number], `bridge_url`, `timezone` [`ZoneInfo`], `max_length` bounds)
  - `ClinicProfileCreate(ClinicProfileBase)` (`bridge_secret: SecretStr | None`, `encrypt_secret(key: str | None = None) -> str | None`)
  - `ClinicProfileUpdate` (partial update schema with matching validation)
  - `ClinicProfile(ClinicProfileBase)` (`id: UUID`, `has_bridge_secret: bool`, `from_clinic_orm(clinic) -> ClinicProfile`)

### `app/db/session.py`
- `get_database_url()`, `create_db_engine()`, `create_session_factory()`, `get_session()`

### `app/db/models.py`
- `EMBEDDING_DIMENSIONS = 1536`
- Enums: `PostStatus`, `JobStatus`
- ORM Base & Models: `Base`, `Clinic`, `SourceDocument`, `SourceChunk`, `ContentPlan`, `PlanItem`, `Post`, `PostVersion`, `Job`, `Notification`, `PublishLog`, `LLMUsage`

### `app/db/repositories.py`
- Constants & Exceptions: `ALLOWED_POST_TRANSITIONS`, `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`, `InvalidPostStatusTransitionError`, `ClinicNotFoundError(LookupError)`
- Repositories:
  - `ClinicRepository` (`create`, `get_by_id`, `set_paused`, `create_with_profile`, `get_profile`, `update_profile`, `get_decrypted_bridge_secret`)
  - `SystemSourceRepository`, `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository`, `PostVersionRepository`, `JobRepository` (idempotent `enqueue`), `SystemJobRepository`, `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`

### `app/db/__init__.py`
- Re-exports session helpers, ORM models, enums, and repositories.

### `workers/registry.py`, `workers/runner.py`, `workers/__init__.py`
- `JobHandler`, `JobHandlerRegistrationError`, `JobHandlerNotFoundError`, `JobRegistry`, `calculate_backoff_seconds`, `WorkerConfig`, `JobExecutionResult`, `JobRunner`

### `llm/providers.py`, `llm/client.py`, `llm/__init__.py`, `config/models.yaml`
- `call(task, messages, schema, *, session, clinic_id, provider_override=None, config_path=None)`
- `load_models_config`, `LoadedModelsConfig`, `OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`, `LLMProvider`, `ProviderResponse`, `TaskModelConfig`, `LLMError`, `TransientLLMError`, `LLMConfigurationError`, `SchemaValidationError`, `SpendCapExceededError`

---

## Environment Variables

- **App / Database:** `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`
- **Encryption:** `BRIDGE_ENCRYPTION_KEY` (valid Fernet key for clinic bridge secrets)
- **LLM Providers:** `OPENAI_API_KEY`, `GEMINI_API_KEY`
- **Test-Only:** `TEST_DATABASE_URL`, `CI`, `ALLOW_DB_SKIP`

---

## Database Tables & Migrations

- `0001_initial_schema`: 11 tables (`clinics`, `source_documents`, `source_chunks`, `content_plans`, `plan_items`, `posts`, `post_versions`, `jobs`, `notifications`, `publish_logs`, `llm_usage`) using PostgreSQL + `pgvector`. Task 5 stores `specialty`, `services`, `locations`, `doctors`, `tone`, `topics_to_include`, `topics_and_claims_to_avoid`, `common_patient_questions`, posting schedule, and `notifications_enabled` in `clinics.profile` (JSONB), with `whatsapp_consent`, `whatsapp_consent_at`, `bridge_url`, and Fernet-encrypted `bridge_secret_encrypted` on `clinics`.

---

## Decisions Made

- **Repository-Enforced Tenant Isolation:** All clinic-owned data is accessed through clinic-scoped repositories; cross-tenant worker/system operations live in `SystemSourceRepository` and `SystemJobRepository`.
- **Fernet Encryption & SecretStr for Bridge Secrets:** Bridge secrets are passed as `SecretStr` (never stripped or logged) and stored encrypted via `cryptography.fernet.Fernet` (`BRIDGE_ENCRYPTION_KEY`).
- **Consent & Profile Validation:** `whatsapp_consent` defaults to `False` with `whatsapp_consent_at=None`; enabling notifications requires `whatsapp_consent=True`, a timezone-aware `whatsapp_consent_at`, and an E.164 `whatsapp_number`. Profile fields enforce `ZoneInfo` timezones, `HH:MM` posting times, 5 patient questions, and `max_length` bounds.
- **Explicit Post Lifecycle, Postgres Job Queue, & YAML-Driven LLM Routing:** Enforced via `ALLOWED_POST_TRANSITIONS`, `FOR UPDATE SKIP LOCKED` in `JobRunner`, and `config/models.yaml` + per-clinic monthly spend caps in `llm.call`.
- **Strict Quality Gates:** All changes pass `pytest` (25 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

- **Known Issue:** `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. Workaround: run `uv run alembic upgrade head` directly.
- **Unfinished:** Source ingestion & chunking (`sources/`), DataForSEO & topic planning (`planning/`), drafting & fact-checking (`drafting/`, `verify/`), WhatsApp preview/HOLD (`whatsapp/`), PHP bridge & publishing (`publish/`, `bridge/`), FastAPI endpoints beyond `/health`, and end-to-end integration tests.
