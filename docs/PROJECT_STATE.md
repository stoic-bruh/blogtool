# PROJECT_STATE.md

**Current Milestone:** Task 6 (Source Packs) Complete
**Verification Status:** All checks passing — `pytest` (38 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Completed Tasks

- **Task 1 — Project Skeleton:** FastAPI app factory, health endpoint, project tooling (`uv`, `ruff`, `mypy`, `pytest`), and migration script.
- **Task 2 — Database & Tenant Isolation:** 11 SQLAlchemy ORM tables, `0001_initial_schema` Alembic migration, pgvector embedding dimension config (`1536`), tenant-scoped and system-level repositories, and post status transition guards.
- **Task 3 — Job Runner:** `JobStatus`, idempotent `JobRepository.enqueue`, `SystemJobRepository`, `JobRegistry`, and `JobRunner` using PostgreSQL `FOR UPDATE SKIP LOCKED` with retry backoff.
- **Task 4 — LLM Layer:** YAML-configured multi-provider LLM abstraction (`OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`), per-clinic monthly spend cap enforcement, transient retry with backoff, `max_tokens` enforcement, Pydantic/JSON Schema validation, and `LLMUsage` recording.
- **Task 5 — Clinic Profile:** Pydantic clinic profile models (`PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`), `ZoneInfo`/E.164/`HH:MM`/length/consent validation, Fernet encryption (`BRIDGE_ENCRYPTION_KEY`) for bridge secrets, and `ClinicRepository` profile CRUD methods.
- **Task 6 — Source Packs:** CLI (`sources add <niche> <url> --license-note ...`, `sources approve <id>`), HTML main-text extraction, ~500-token chunking, embedding abstraction (`OpenAIEmbeddingProvider`, `FakeEmbeddingProvider`) configured in `config/models.yaml`, and pgvector `retrieve(niche, query, k)` strictly filtering `approved = True`.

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
├── sources/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   ├── embeddings.py
│   ├── ingest.py
│   └── retriever.py
├── tests/
│   ├── test_clinic_profile.py  # 7 tests (Task 5)
│   ├── test_llm.py             # 4 tests (Task 4)
│   ├── test_sources.py         # 13 tests (Task 6)
│   └── ...                     # 14 tests (Tasks 1–3; 38 tests total)
└── workers/
    ├── __init__.py
    ├── registry.py
    └── runner.py
```

---

## Dependencies

- Runtime (`pyproject.toml`, `uv.lock`): `alembic`, `fastapi`, `pgvector`, `psycopg[binary]`, `pydantic`, `sqlalchemy`, `uvicorn`, `pyyaml>=6.0.4`, `openai>=3.66.0`, `google-genai>=3.9.0` (with `cryptography>=51.0.1` installed in `.venv`).
- Script entrypoint (`pyproject.toml`): `[project.scripts] sources = "sources.cli:main"`.
- Dev: `httpx`, `mypy`, `pytest`, `ruff`, `types-pyyaml`.

---

## Public Module Interfaces & Signatures

### `app/main.py`
- `HealthResponse`, `health()`, `create_app()`, `app`

### `app/clinic_profile.py`
- `BRIDGE_ENCRYPTION_ENV_VAR`, `BridgeEncryptionError`, `get_fernet`, `encrypt_bridge_secret`, `decrypt_bridge_secret`
- `PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`

### `app/db/session.py`, `app/db/models.py`, `app/db/__init__.py`
- `get_database_url()`, `create_db_engine()`, `create_session_factory()`, `get_session()`
- `EMBEDDING_DIMENSIONS = 1536`, `PostStatus`, `JobStatus`, `Base`, and all 11 ORM models.

### `app/db/repositories.py`
- `ALLOWED_POST_TRANSITIONS`, `PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES`, `InvalidPostStatusTransitionError`, `ClinicNotFoundError`
- `ClinicRepository` (includes `create_with_profile`, `get_profile`, `update_profile`, `get_decrypted_bridge_secret`)
- `SystemSourceRepository` (`create_shared_document` with duplicate `(niche, url)` check, `add_shared_chunk`, `approve_document`, `retrieve_approved_chunks`)
- `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository`, `PostVersionRepository`, `JobRepository`, `SystemJobRepository`, `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`

### `workers/` & `llm/` & `config/models.yaml`
- `workers/`: `JobRegistry`, `JobRunner`, `WorkerConfig`, `JobExecutionResult`, `calculate_backoff_seconds`
- `llm/`: `llm.call(...)`, `load_models_config`, `OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`, error hierarchy
- `config/models.yaml`: `default_monthly_spend_cap_usd`, `tasks` (`topic_planning`, `article_drafting`, `fact_checking`), `embeddings` (`provider: openai`, `model: text-embedding-3-small`, `dimensions: 1536`)

### `sources/`
- `sources/embeddings.py`: `EMBEDDING_DIMENSIONS = 1536`, `EmbeddingConfig`, `EmbeddingProvider`, `load_embedding_config`, `OpenAIEmbeddingProvider`, `FakeEmbeddingProvider`, `build_embedding_provider`
- `sources/ingest.py`: `IngestedSource`, `validate_url`, `validate_license_note`, `fetch_url`, `extract_main_text`, `estimate_tokens`, `chunk_text`, `ingest_source`, `approve_source`
- `sources/retriever.py`: `RetrievedChunk`, `retrieve(niche, query, k=5, *, session=None, clinic_id=None, embedder=None, config_path=None) -> list[RetrievedChunk]`
- `sources/cli.py` & `sources/__main__.py`: `main(argv=None, *, session=None, embedder=None, fetcher=None) -> int` (`sources add <niche> <url> --license-note ...`, `sources approve <id>`)
- `sources/__init__.py`: re-exports `IngestedSource`, `RetrievedChunk`, `approve_source`, `ingest_source`, `retrieve`

---

## Environment Variables

- **App / Database:** `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`
- **Encryption:** `BRIDGE_ENCRYPTION_KEY`
- **LLM & Embeddings Providers:** `OPENAI_API_KEY`, `GEMINI_API_KEY`
- **Test-Only:** `TEST_DATABASE_URL`, `CI`, `ALLOW_DB_SKIP`

---

## Database Tables & Migrations

- `0001_initial_schema`: 11 tables (`clinics`, `source_documents`, `source_chunks`, `content_plans`, `plan_items`, `posts`, `post_versions`, `jobs`, `notifications`, `publish_logs`, `llm_usage`) using PostgreSQL + `pgvector`.

---

## Decisions Made

- **Repository-Enforced Tenant Isolation & Approval Gate:** Shared source documents (`clinic_id IS NULL`) are ingested as `approved=False` with a required non-restrictive `license_note` and duplicate `(niche, url)` rejection. `retrieve()` uses pgvector cosine distance and strictly filters `SourceDocument.approved.is_(True)`, matching `niche`, and `clinic_id` scope (`None` or `clinic_id`).
- **Stdlib HTML Extraction & Deterministic Chunking:** `sources/ingest.py` uses Python stdlib (`urllib.request`, `html.parser`) and `estimate_tokens` (`max(words, ceil(chars/4))`) with ~500-token chunks and 50-token overlap, keeping dependencies minimal.
- **Strict Quality Gates:** All changes pass `pytest` (38 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

- **Known Issue:** `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. Workaround: run `uv run alembic upgrade head` directly.
- **Unfinished:** DataForSEO & topic planning (`planning/`), drafting & fact-checking (`drafting/`, `verify/`), WhatsApp preview/HOLD (`whatsapp/`), PHP bridge & publishing (`publish/`, `bridge/`), FastAPI endpoints beyond `/health`, and end-to-end integration tests.
