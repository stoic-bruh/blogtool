# PROJECT_STATE.md

**Current Milestone:** Task 9 (Draft Generator) Complete
**Verification Status:** All checks passing — `pytest` (58 passed, 1 skipped live `@pytest.mark.e2e` test gated by `RUN_LIVE_TESTS=1` + `OPENAI_API_KEY`), `ruff check`, `ruff format --check`, and strict `mypy` (43 source files).

---

## Completed Tasks

- **Task 1 — Project Skeleton:** FastAPI app factory, health endpoint, project tooling (`uv`, `ruff`, `mypy`, `pytest`), and migration script.
- **Task 2 — Database & Tenant Isolation:** 11 SQLAlchemy ORM tables, `0001_initial_schema` Alembic migration, pgvector embedding dimension config (`1536`), tenant-scoped and system-level repositories, and post status transition guards.
- **Task 3 — Job Runner:** `JobStatus`, idempotent `JobRepository.enqueue`, `SystemJobRepository`, `JobRegistry`, and `JobRunner` using PostgreSQL `FOR UPDATE SKIP LOCKED` with retry backoff.
- **Task 4 — LLM Layer:** YAML-configured multi-provider LLM abstraction (`OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`), per-clinic monthly spend cap enforcement, transient retry with backoff, `max_tokens` enforcement, Pydantic/JSON Schema validation, and `LLMUsage` recording.
- **Task 5 — Clinic Profile:** Pydantic clinic profile models (`PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`), `ZoneInfo`/E.164/`HH:MM`/length/consent validation, Fernet encryption (`BRIDGE_ENCRYPTION_KEY`) for bridge secrets, and `ClinicRepository` profile CRUD methods.
- **Task 6 — Source Packs:** CLI (`sources add <niche> <url> --license-note ...`, `sources approve <id>`), HTML main-text extraction, ~500-token chunking, embedding abstraction (`OpenAIEmbeddingProvider`, `FakeEmbeddingProvider`) configured in `config/models.yaml`, and pgvector `retrieve(niche, query, k)` strictly filtering `approved = True`.
- **Task 7 — Keyword Plan:** DataForSEO v3 client (`HttpDataForSEOClient`, `FakeDataForSEOClient`) and `generate_keyword_plan(...)` clustering ideas + SERP results via `llm.call("topic_planning", ...)`.
- **Task 8 — Duplicate Detection:** Added `posts.embedding` (`Vector(1536)`) via `0002_post_embedding` migration, calibrated `duplicate_detection.similarity_threshold: 0.60` in `config/models.yaml`, added `planning/duplicates.py` (`find_duplicate_posts`, `assert_not_duplicate_before_drafting`), and integrated semantic duplicate filtering into `generate_keyword_plan`.
- **Task 9 — Draft Generator:** Implemented 3-step article drafting (`drafting/schemas.py`, `drafting/prompts.py`, `drafting/generator.py`) with clinic profile + pgvector source retrieval, brief -> outline -> draft JSON generation via `llm.call("article_drafting", ...)`, strict claim-to-source-chunk validation, `Post` creation/transition (`DRAFTING` -> `DRAFTED`), and `PostVersion` (`initial_draft`) snapshotting.

---

## File Tree

```text
.
├── docs/PROJECT_STATE.md
├── pyproject.toml
├── uv.lock
├── alembic/
│   └── versions/
│       ├── 0001_initial_schema.py
│       └── 0002_post_embedding.py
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
├── drafting/
│   ├── __init__.py
│   ├── generator.py
│   ├── prompts.py
│   └── schemas.py
├── llm/
│   ├── __init__.py
│   ├── client.py
│   └── providers.py
├── planning/
│   ├── __init__.py
│   ├── dataforseo.py
│   ├── duplicates.py
│   └── keyword_plan.py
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
│   ├── test_dataforseo.py      # 5 tests (Task 7)
│   ├── test_drafting.py        # 5 tests + 1 gated e2e live test (Task 9)
│   ├── test_duplicates.py      # 5 tests (Task 8)
│   ├── test_keyword_plan.py    # 5 tests (Task 7)
│   ├── test_llm.py             # 4 tests (Task 4)
│   ├── test_sources.py         # 13 tests (Task 6)
│   └── ...                     # 14 tests (Tasks 1–3; 59 tests total)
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

### `app/`
- `app/main.py`: `HealthResponse`, `health()`, `create_app()`, `app`
- `app/clinic_profile.py`: `BRIDGE_ENCRYPTION_ENV_VAR`, `BridgeEncryptionError`, `get_fernet`, `encrypt_bridge_secret`, `decrypt_bridge_secret`, `PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`
- `app/db/session.py`, `app/db/models.py`, `app/db/__init__.py`: `get_database_url`, `create_db_engine`, `create_session_factory`, `get_session`, `EMBEDDING_DIMENSIONS = 1536`, `PostStatus`, `JobStatus`, `Base`, and all 11 ORM models (`Post` includes `embedding: Vector(1536) | None`).
- `app/db/repositories.py`: `ClinicRepository`, `SystemSourceRepository`, `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository` (includes `has_embeddings`, `set_embedding`, `find_similar_posts`), `PostVersionRepository`, `JobRepository`, `SystemJobRepository`, `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`

### `workers/`, `llm/`, `config/`, `sources/`
- `workers/`: `JobRegistry`, `JobRunner`, `WorkerConfig`, `JobExecutionResult`, `calculate_backoff_seconds`
- `llm/`: `llm.call(...)`, `load_models_config`, `OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`, error hierarchy
- `config/models.yaml`: `default_monthly_spend_cap_usd`, `tasks` (`topic_planning`, `article_drafting`, `fact_checking`), `embeddings` (`provider: openai`, `model: text-embedding-3-small`, `dimensions: 1536`), `duplicate_detection` (`similarity_threshold: 0.60`)
- `sources/`: `IngestedSource`, `RetrievedChunk`, `approve_source`, `ingest_source`, `retrieve`, `sources.cli:main`

### `drafting/`
- `drafting/schemas.py`: `ClinicalClaim`, `DraftSection`, `FAQItem`, `InternalLinkSuggestion`, `CallToAction`, `ArticleBrief`, `OutlineSection`, `ArticleOutline`, `ArticleDraft`, `DraftResult`
- `drafting/prompts.py`: `DRAFTING_SYSTEM_RULES`, `build_brief_prompt`, `build_outline_prompt`, `build_draft_prompt`
- `drafting/generator.py`: `generate_article_draft`, `InsufficientSourcesError`, `InvalidClaimSourceError`, `MissingPlanItemError`, `MissingClinicProfileError`
- `drafting/__init__.py`: re-exports all public symbols from `drafting.schemas`, `drafting.prompts`, and `drafting.generator`.

### `planning/`
- `planning/dataforseo.py`: `DataForSEOClient`, `HttpDataForSEOClient`, `FakeDataForSEOClient`, `KeywordIdea`, `SerpResult`, errors
- `planning/duplicates.py`: `DuplicateMatch`, `DuplicateTopicError`, `load_duplicate_threshold`, `build_duplicate_embedding_text`, `embed_post_text`, `find_duplicate_posts`, `assert_not_duplicate_before_drafting`
- `planning/keyword_plan.py`: `TopicCandidate`, `TopicPlanLLMOutput`, `PlannedTopic`, `KeywordPlanResult`, `format_plan_item_reasoning`, `generate_keyword_plan` (supports `embedder` for semantic duplicate filtering)
- `planning/__init__.py`: re-exports all public symbols from `planning.dataforseo`, `planning.duplicates`, and `planning.keyword_plan`.

---

## Environment Variables

- **App / Database:** `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`
- **Encryption:** `BRIDGE_ENCRYPTION_KEY`
- **LLM & Embeddings Providers:** `OPENAI_API_KEY`, `GEMINI_API_KEY`
- **DataForSEO:** `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD`
- **Test-Only:** `TEST_DATABASE_URL`, `CI`, `ALLOW_DB_SKIP`

---

## Database Tables & Migrations

- `0001_initial_schema`: 11 tables (`clinics`, `source_documents`, `source_chunks`, `content_plans`, `plan_items`, `posts`, `post_versions`, `jobs`, `notifications`, `publish_logs`, `llm_usage`) using PostgreSQL + `pgvector`.
- `0002_post_embedding` (head): adds nullable `posts.embedding` (`Vector(1536)`) column.

---

## Decisions Made

- **Calibrated pgvector Duplicate Threshold (`0.60`):** Measured cosine similarity under `FakeEmbeddingProvider` on realistic clinic near-duplicates (`0.6647`–`0.7153`) vs. distinct topics (`0.0772`–`0.0927`) and configured `duplicate_detection.similarity_threshold: 0.60` in `config/models.yaml`.
- **Two-Stage Duplicate Enforcement:** Semantic duplicate checks run during `generate_keyword_plan` (skipping near-duplicates) and via `assert_not_duplicate_before_drafting` (raising `DuplicateTopicError`) before article drafting, always scoped by `clinic_id`.
- **Strict Quality Gates:** All changes pass `pytest` (58 passed, 1 skipped live `@pytest.mark.e2e` test), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

- **Known Issue:** `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. Workaround: run `uv run alembic upgrade head` directly.
- **Unfinished:** Fact-checking (`verify/`), WhatsApp preview/HOLD (`whatsapp/`), PHP bridge & publishing (`publish/`, `bridge/`), FastAPI endpoints beyond `/health`, and end-to-end integration tests.
