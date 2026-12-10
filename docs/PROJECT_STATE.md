# PROJECT_STATE

## Built So Far
- Task 1 (Project skeleton) completed and verified: `uv run pytest` passes and `app.main:app` serves `GET /health` (`{"status": "ok"}`).
- Task 2 (Database and tenant isolation) completed and verified: Alembic initial migration (`0001_initial_schema`) applies and rolls back cleanly with PostgreSQL + `pgvector`, and tenant-scoped repositories enforce `clinic_id` isolation, input validation, and Section 5 post lifecycle rules.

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
│   ├── test_migrations.py
│   └── test_tenant_isolation.py
├── uv.lock
├── verify/
│   └── __init__.py
├── whatsapp/
│   └── __init__.py
└── workers/
    └── __init__.py
```

## Public Interfaces & Signatures
- `app/main.py`
  - `class HealthResponse(BaseModel)` (`status: str`)
  - `def health() -> HealthResponse`
  - `def create_app() -> FastAPI`
  - `app: FastAPI`
- `app/db/session.py`
  - `def get_database_url() -> str`
  - `def create_db_engine(database_url: str | None = None) -> Engine`
  - `def create_session_factory(engine: Engine | None = None) -> sessionmaker[Session]`
  - `def get_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]`
- `app/db/models.py`
  - `EMBEDDING_DIMENSIONS = 1536`
  - `class PostStatus(StrEnum)` (`PLANNED`, `DRAFTING`, `DRAFTED`, `CHECKING`, `HELD_FOR_REVIEW`, `APPROVED`, `SCHEDULED`, `PREVIEW_SENT`, `ON_HOLD`, `PUBLISHING`, `PUBLISHED`, `FAILED`)
  - `class Base(DeclarativeBase)`
  - `class Clinic(Base)`, `SourceDocument(Base)`, `SourceChunk(Base)`, `ContentPlan(Base)`, `PlanItem(Base)`, `Post(Base)`, `PostVersion(Base)`, `Job(Base)`, `Notification(Base)`, `PublishLog(Base)`, `LLMUsage(Base)`
- `app/db/repositories.py`
  - `ALLOWED_POST_TRANSITIONS: dict[PostStatus, frozenset[PostStatus]]`
  - `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES: frozenset[PostStatus]`
  - `class InvalidPostStatusTransitionError(ValueError)`
  - `class ClinicRepository`: `create(...) -> Clinic`, `get_by_id(clinic_id: uuid.UUID) -> Clinic | None`, `set_paused(clinic_id: uuid.UUID, *, paused: bool) -> Clinic | None`
  - `class SystemSourceRepository`: `create_shared_document(...) -> SourceDocument`
  - `class SourceRepository`: `create_document(clinic_id: uuid.UUID, ...) -> SourceDocument`, `list_approved_documents(clinic_id: uuid.UUID) -> list[SourceDocument]`, `add_chunk(clinic_id: uuid.UUID, ...) -> SourceChunk`, `list_chunks_for_document(clinic_id: uuid.UUID, document_id: uuid.UUID) -> list[SourceChunk]`
  - `class ContentPlanRepository`: `create(clinic_id: uuid.UUID, ...) -> ContentPlan`, `get_by_id(clinic_id: uuid.UUID, plan_id: uuid.UUID) -> ContentPlan | None`, `list_for_clinic(clinic_id: uuid.UUID) -> list[ContentPlan]`
  - `class PlanItemRepository`: `create(clinic_id: uuid.UUID, ...) -> PlanItem`, `get_by_id(clinic_id: uuid.UUID, item_id: uuid.UUID) -> PlanItem | None`, `list_for_plan(clinic_id: uuid.UUID, content_plan_id: uuid.UUID) -> list[PlanItem]`
  - `class PostRepository`: `create(clinic_id: uuid.UUID, ...) -> Post`, `get_by_id(clinic_id: uuid.UUID, post_id: uuid.UUID) -> Post | None`, `list_for_clinic(clinic_id: uuid.UUID) -> list[Post]`, `transition_status(clinic_id: uuid.UUID, post_id: uuid.UUID, new_status: PostStatus) -> Post`, `assert_can_preview_or_publish(clinic_id: uuid.UUID, post_id: uuid.UUID, *, action: str) -> Post`
  - `class PostVersionRepository`: `create_snapshot(clinic_id: uuid.UUID, ...) -> PostVersion`, `list_for_post(clinic_id: uuid.UUID, post_id: uuid.UUID) -> list[PostVersion]`
  - `class JobRepository`: `enqueue(clinic_id: uuid.UUID, ...) -> Job`, `list_for_clinic(clinic_id: uuid.UUID) -> list[Job]`, `get_by_id_for_clinic(clinic_id: uuid.UUID, job_id: uuid.UUID) -> Job | None`
  - `class NotificationRepository`: `create(clinic_id: uuid.UUID, ...) -> Notification`, `list_for_clinic(clinic_id: uuid.UUID) -> list[Notification]`
  - `class PublishLogRepository`: `create(clinic_id: uuid.UUID, ...) -> PublishLog`, `list_for_clinic(clinic_id: uuid.UUID) -> list[PublishLog]`
  - `class LLMUsageRepository`: `record(clinic_id: uuid.UUID, ...) -> LLMUsage`, `list_for_clinic(clinic_id: uuid.UUID) -> list[LLMUsage]`
- `app/db/__init__.py`
  - Re-exports session helpers, ORM models, `PostStatus`, `InvalidPostStatusTransitionError`, and all repository classes.
- `app/__init__.py`, `workers/__init__.py`, `llm/__init__.py`, `sources/__init__.py`, `planning/__init__.py`, `drafting/__init__.py`, `verify/__init__.py`, `publish/__init__.py`, `whatsapp/__init__.py`
  - Empty package initializers (no public functions yet).
- `tests/conftest.py`, `tests/test_health.py`, `tests/test_migrations.py`, `tests/test_tenant_isolation.py`

## Environment Variables
Application & DB environment variables (with `.env.example` / compose / script defaults where configured):
- `APP_ENV` (`development`)
- `APP_HOST` (`127.0.0.1`)
- `APP_PORT` (`8000`)
- `LOG_LEVEL` (`INFO`)
- `POSTGRES_USER` (`clinic_blog`)
- `POSTGRES_PASSWORD` (`change_me`)
- `POSTGRES_DB` (`clinic_blog`)
- `POSTGRES_HOST` (`localhost`)
- `POSTGRES_PORT` (`5432`)
- `DATABASE_URL` (required at runtime for `app.db.session.get_database_url()` and `alembic/env.py`; no hardcoded fallback in `app/db/session.py`)

Test-only environment variables (`tests/conftest.py`):
- `TEST_DATABASE_URL` (optional fallback if `DATABASE_URL` is unset when running DB tests)
- `CI` (when set, DB connection failures raise rather than skip)
- `ALLOW_DB_SKIP` (`1` outside CI allows skipping DB tests if Postgres is unreachable, with password redacted)

## Database Tables & Migrations So Far
- Migrations:
  - `alembic/versions/0001_initial_schema.py` (`0001_initial_schema`, head): enables `vector` extension and creates/drops all 11 tables, indexes, unique constraints, and check constraints.
- Tables:
  - `clinics`, `source_documents`, `source_chunks` (`Vector(1536)`), `content_plans` (`UNIQUE (clinic_id, month)`), `plan_items`, `posts` (explicit article fields, claims, scorecard, `public_url`, Section 5 status `CheckConstraint`, partial unique index `uq_posts_clinic_slug_non_empty` on `(clinic_id, slug)` where `slug <> ''`), `post_versions` (`UNIQUE (post_id, version)`), `jobs` (partial unique indexes `uq_jobs_clinic_idempotency_key` and `uq_jobs_system_idempotency_key`), `notifications`, `publish_logs`, `llm_usage`.

## Decisions Made
- Runtime & tooling: Python 3.12 managed via `uv` using a flat multi-root layout (no `[build-system]` in `pyproject.toml`), `ruff` for linting/formatting, and `mypy` in `strict = true` mode.
- Database & queue architecture: PostgreSQL 16 with `pgvector` (`Vector(1536)`), SQLAlchemy 2.x + `psycopg` (v3) + Alembic, and a Postgres-backed job queue (no Redis). `get_database_url()` requires `DATABASE_URL` with no hardcoded fallback URL.
- Multi-tenancy & security: Every tenant repository query/write checks `clinic_id` and verifies cross-table ownership (`PlanItem`, `Post`, `SourceDocument`) before writing. Shared (`clinic_id IS NULL`) source documents are created via `SystemSourceRepository` and read-scoped by niche in `SourceRepository`, while tenant `SourceRepository` writes only target clinic-owned documents. `bridge_secret_encrypted` is stored opaquely in Task 2.
- Input & workflow validation: `ClinicRepository` validates `website` (`http`/`https`) and `bridge_url` (`https`), `ContentPlanRepository` validates `YYYY-MM` months, `PostRepository` validates kebab-case slugs, enforces Section 5 status transitions under `.with_for_update()`, and blocks preview/publish when `on_hold` or prior to `approved`.

## Known Issues
- None in passing test, lint (`ruff`), or strict type-check (`mypy`) runs after Task 2 fixes.
- Note: `scripts/migrate.ps1` has `$ErrorActionPreference = "Stop"`, which causes PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`; running `uv run alembic upgrade head` directly works cleanly.

## Anything Still Unfinished
- Worker queue claiming/locking/retry mechanics (Postgres `FOR UPDATE SKIP LOCKED` / backoff helpers) and system-level job scheduling helpers.
- Encryption/decryption helper for `clinics.bridge_secret_encrypted` (deferred to Task 5 / Task 17).
- Model configuration in `config/models.yaml`, prompt templates in `prompts/`, topic planning (`planning/`), source ingestion/chunking/embeddings (`sources/`), drafting & fact-checking (`drafting/`, `verify/`, `llm/`), WhatsApp preview/hold flow (`whatsapp/`), PHP bridge & live verification (`publish/`, `verify/`, `bridge/`), and FastAPI application endpoints/routes (`app/`).
