# PROJECT_STATE

## Built So Far
- **Task 1 (Project skeleton):** Completed and verified. `uv run pytest` passes and `app.main:app` serves `GET /health` (`{"status": "ok"}`).
- **Task 2 (Database and tenant isolation):** Completed and verified. Alembic initial migration (`0001_initial_schema`) applies and rolls back cleanly with PostgreSQL + `pgvector`, and tenant-scoped repositories enforce `clinic_id` isolation, input validation, and Section 5 post lifecycle rules.
- **Task 3 (Job runner):** Completed and verified. Added `JobStatus`, `idempotency_key` deduplication on `JobRepository.enqueue`, `SystemJobRepository` for `clinic_id IS NULL` jobs, `JobRegistry`, and `JobRunner` with `FOR UPDATE SKIP LOCKED` concurrency, capped exponential backoff retries, error recording, and clinic-scoped job loading.
- **Verification Status:** `14 passed` in `pytest` (including 9 new tests in `tests/test_job_runner.py`), plus `ruff check`, `ruff format --check`, and strict `mypy` all pass.

## File Tree
```text
.
├── .dockerignore
├── .env.example
├── .gitignore
├── Dockerfile
├── alembic.ini
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
│       └── 0001_initial_schema.py
├── app/
│   ├── __init__.py
│   ├── db/
│   │   ├── __init__.py
│   │   ├── models.py
│   │   ├── repositories.py
│   │   └── session.py
│   └── main.py
├── bridge/
│   └── .gitkeep
├── config/
│   └── .gitkeep
├── docs/
│   └── PROJECT_STATE.md
├── docker-compose.yml
├── drafting/
│   └── __init__.py
├── llm/
│   └── __init__.py
├── planning/
│   └── __init__.py
├── prompts/
│   └── .gitkeep
├── publish/
│   └── __init__.py
├── pyproject.toml
├── scripts/
│   ├── e2e.ps1
│   ├── migrate.ps1
│   ├── run.ps1
│   └── test.ps1
├── sources/
│   └── __init__.py
├── tests/
│   ├── __init__.py
│   ├── conftest.py
│   ├── test_health.py
│   ├── test_job_runner.py
│   ├── test_migrations.py
│   └── test_tenant_isolation.py
├── uv.lock
├── verify/
│   └── __init__.py
├── whatsapp/
│   └── __init__.py
└── workers/
    ├── __init__.py
    ├── registry.py
    └── runner.py
```

## Public Interfaces & Signatures
- `app/main.py`:
  - `HealthResponse`, `health()`, `create_app()`, `app`
- `app/db/session.py`:
  - `get_database_url()`, `create_db_engine()`, `create_session_factory()`, `get_session()`
- `app/db/models.py`:
  - Constants & Enums: `EMBEDDING_DIMENSIONS = 1536`, `PostStatus(StrEnum)`, `JobStatus(StrEnum)` (`QUEUED`, `RUNNING`, `COMPLETED`, `FAILED`)
  - ORM Models: `Base`, `Clinic`, `SourceDocument`, `SourceChunk`, `ContentPlan`, `PlanItem`, `Post`, `PostVersion`, `Job`, `Notification`, `PublishLog`, `LLMUsage`
- `app/db/repositories.py`:
  - Lifecycle & Errors: `ALLOWED_POST_TRANSITIONS`, `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`, `InvalidPostStatusTransitionError`
  - Repositories: `ClinicRepository`, `SystemSourceRepository`, `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository`, `PostVersionRepository`, `JobRepository` (including `enqueue(...)` with `idempotency_key` deduplication), `SystemJobRepository` (`enqueue(...) -> Job`, `get_by_id(job_id: uuid.UUID) -> Job | None`), `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`
- `app/db/__init__.py`:
  - Re-exports session helpers, ORM models, `PostStatus`, `JobStatus`, `InvalidPostStatusTransitionError`, and all repository classes (including `SystemJobRepository`).
- `workers/registry.py`:
  - Types & Errors: `JobHandler = Callable[[Session, Job], None]`, `JobHandlerRegistrationError(ValueError)`, `JobHandlerNotFoundError(LookupError)`
  - `JobRegistry`: `register`, `handler`, `lookup`, `get`, `registered_types`
- `workers/runner.py`:
  - Functions: `calculate_backoff_seconds(attempt, *, base_delay_seconds, max_backoff_seconds) -> float`
  - Config & Results: `WorkerConfig` (`max_attempts=3`, `base_delay_seconds=60.0`, `max_backoff_seconds=3600.0`, `poll_interval_seconds=1.0`), `JobExecutionResult`
  - `JobRunner`: `run_once() -> JobExecutionResult | None`, `run_forever(*, stop_event=None, max_jobs=None) -> list[JobExecutionResult]`
- `workers/__init__.py`:
  - Re-exports `JobExecutionResult`, `JobHandler`, `JobHandlerNotFoundError`, `JobHandlerRegistrationError`, `JobRegistry`, `JobRunner`, `WorkerConfig`, `calculate_backoff_seconds`.

## Environment Variables
- **App / Database:** `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`
- **Test-Only:** `TEST_DATABASE_URL`, `CI`, `ALLOW_DB_SKIP`

## Database Tables & Migrations
- `0001_initial_schema`: 11 tables (`clinics`, `source_documents`, `source_chunks`, `content_plans`, `plan_items`, `posts`, `post_versions`, `jobs`, `notifications`, `publish_logs`, `llm_usage`) using PostgreSQL + `pgvector` (`1536`-dimension embeddings). No new migrations were required for Task 3 (`jobs` already stores status, attempts, scheduling, `last_error`, `clinic_id`, and `idempotency_key`).

## Decisions Made
- **PostgreSQL + `pgvector` as primary data and vector store:** Managed through SQLAlchemy and Alembic (`0001_initial_schema`) with `1536`-dimension embeddings on `source_chunks`.
- **Repository-enforced tenant isolation:** All tenant-owned entities require explicit `clinic_id` scoping in their repositories; system-level operations (`clinic_id IS NULL`) are isolated into dedicated `SystemSourceRepository` and `SystemJobRepository` classes to prevent accidental cross-tenant access.
- **Explicit post state machine:** Post status changes are validated against `ALLOWED_POST_TRANSITIONS` and `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`, raising `InvalidPostStatusTransitionError` on invalid transitions.
- **Postgres-backed job queue (`FOR UPDATE SKIP LOCKED`):** Implemented directly on the `jobs` table rather than introducing an external broker, ensuring safe multi-worker claiming and single-execution guarantees.
- **Idempotent enqueueing and capped exponential backoff:** Both `JobRepository.enqueue` and `SystemJobRepository.enqueue` deduplicate jobs via `idempotency_key` (`pg_insert ... on_conflict_do_nothing` / `IntegrityError` handling). `JobRunner` retries transient errors using `calculate_backoff_seconds` up to `WorkerConfig.max_attempts` (default `3`), records `last_error`, transitions exhausted or unregistered job types to `JobStatus.FAILED`, and loads jobs within clinic scope.

## Known Issues
- `scripts/migrate.ps1` has `$ErrorActionPreference = "Stop"`, which causes PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`; running `uv run alembic upgrade head` directly works cleanly.

## Still Unfinished
- **Domain & pipeline packages (currently empty scaffolds):**
  - `sources/`: Document ingestion, text chunking, and embedding generation for clinic and system sources.
  - `llm/`: LLM provider client wrapper, structured generation, and `llm_usage` token/cost logging.
  - `prompts/` and `config/`: Prompt templates and clinic/application configuration assets.
  - `planning/`: Content plan (`content_plans`) and topic/item (`plan_items`) generation jobs.
  - `drafting/`: Post drafting and `post_versions` creation workflows.
  - `verify/`: Pre-preview and pre-publish verification/guardrail checks.
  - `publish/`: Channel publishing adapters and `publish_logs` persistence.
  - `whatsapp/` and `bridge/`: WhatsApp messaging integration, approval notifications (`notifications`), and external bridge services.
- **Application & worker entrypoints:** FastAPI endpoints beyond `GET /health` and background worker process startup wiring in runtime scripts / `docker-compose.yml`.
