# PROJECT_STATE.md

**Current Milestone:** Task 7 (Keyword Plan) Complete
**Verification Status:** All checks passing — `pytest` (48 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Completed Tasks

- **Task 1 — Project Skeleton:** FastAPI app factory, health endpoint, project tooling (`uv`, `ruff`, `mypy`, `pytest`), and migration script.
- **Task 2 — Database & Tenant Isolation:** 11 SQLAlchemy ORM tables, `0001_initial_schema` Alembic migration, pgvector embedding dimension config (`1536`), tenant-scoped and system-level repositories, and post status transition guards.
- **Task 3 — Job Runner:** `JobStatus`, idempotent `JobRepository.enqueue`, `SystemJobRepository`, `JobRegistry`, and `JobRunner` using PostgreSQL `FOR UPDATE SKIP LOCKED` with retry backoff.
- **Task 4 — LLM Layer:** YAML-configured multi-provider LLM abstraction (`OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`), per-clinic monthly spend cap enforcement, transient retry with backoff, `max_tokens` enforcement, Pydantic/JSON Schema validation, and `LLMUsage` recording.
- **Task 5 — Clinic Profile:** Pydantic clinic profile models (`PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`), `ZoneInfo`/E.164/`HH:MM`/length/consent validation, Fernet encryption (`BRIDGE_ENCRYPTION_KEY`) for bridge secrets, and `ClinicRepository` profile CRUD methods.
- **Task 6 — Source Packs:** CLI (`sources add <niche> <url> --license-note ...`, `sources approve <id>`), HTML main-text extraction, ~500-token chunking, embedding abstraction (`OpenAIEmbeddingProvider`, `FakeEmbeddingProvider`) configured in `config/models.yaml`, and pgvector `retrieve(niche, query, k)` strictly filtering `approved = True`.
- **Task 7 — Keyword Plan:** DataForSEO v3 client (`HttpDataForSEOClient`, `FakeDataForSEOClient`) behind `DataForSEOClient` protocol and `generate_keyword_plan(...)` clustering ideas + SERP results via `llm.call("topic_planning", ...)`, skipping existing post duplicates, and persisting `ContentPlan` + 8 `PlanItem` rows scoped by `clinic_id`.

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
├── planning/
│   ├── __init__.py
│   ├── dataforseo.py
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
│   ├── test_keyword_plan.py    # 5 tests (Task 7)
│   ├── test_llm.py             # 4 tests (Task 4)
│   ├── test_sources.py         # 13 tests (Task 6)
│   └── ...                     # 14 tests (Tasks 1–3; 48 tests total)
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
- `app/db/session.py`, `app/db/models.py`, `app/db/__init__.py`: `get_database_url`, `create_db_engine`, `create_session_factory`, `get_session`, `EMBEDDING_DIMENSIONS = 1536`, `PostStatus`, `JobStatus`, `Base`, and all 11 ORM models.
- `app/db/repositories.py`: `ClinicRepository`, `SystemSourceRepository`, `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository`, `PostVersionRepository`, `JobRepository`, `SystemJobRepository`, `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`

### `workers/`, `llm/`, `config/`, `sources/`
- `workers/`: `JobRegistry`, `JobRunner`, `WorkerConfig`, `JobExecutionResult`, `calculate_backoff_seconds`
- `llm/`: `llm.call(...)`, `load_models_config`, `OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`, error hierarchy
- `config/models.yaml`: `default_monthly_spend_cap_usd`, `tasks` (`topic_planning`, `article_drafting`, `fact_checking`), `embeddings` (`provider: openai`, `model: text-embedding-3-small`, `dimensions: 1536`)
- `sources/`: `IngestedSource`, `RetrievedChunk`, `approve_source`, `ingest_source`, `retrieve`, `sources.cli:main`

### `planning/`
- `planning/dataforseo.py`: `KEYWORD_IDEAS_URL`, `SERP_ORGANIC_URL`, `DataForSEOError`, `DataForSEOConfigError`, `DataForSEOTransportError`, `DataForSEOAPIError`, `KeywordIdea`, `SerpResult`, `DataForSEOClient` (Protocol), `HttpDataForSEOClient` (`from_env`, `fetch_keyword_ideas`, `fetch_serp_results`), `FakeDataForSEOClient`
- `planning/keyword_plan.py`: `TopicCandidate`, `TopicPlanLLMOutput`, `PlannedTopic`, `KeywordPlanResult`, `format_plan_item_reasoning`, `generate_keyword_plan(session, clinic_id, *, month, dataforseo_client, target_count=8, serp_top_n=10, keyword_idea_limit=50, llm_provider=None, config_path=None) -> KeywordPlanResult`
- `planning/__init__.py`: re-exports all public symbols from `planning.dataforseo` and `planning.keyword_plan`.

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

---

## Decisions Made

- **DataForSEO v3 Stdlib Client:** `HttpDataForSEOClient` uses Python stdlib `urllib.request` with Basic Auth (`DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD`) against `/v3/dataforseo_labs/google/keyword_ideas/live` and `/v3/serp/google/organic/live/regular`, paired with `FakeDataForSEOClient` for offline testing.
- **Duplicate Prevention & Tenant Isolation:** `generate_keyword_plan` checks existing `(clinic_id, month)` plans, collects normalized titles/slugs/primary keywords from existing `Post` + linked `PlanItem` rows for `clinic_id`, passes them to `llm.call("topic_planning", ...)`, filters duplicates, and persists `ContentPlan` + `PlanItem` rows (`reasoning` stores both `local_angle` and `reason`).
- **Strict Quality Gates:** All changes pass `pytest` (48 passed), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

- **Known Issue:** `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. Workaround: run `uv run alembic upgrade head` directly.
- **Unfinished:** Drafting & fact-checking (`drafting/`, `verify/`), WhatsApp preview/HOLD (`whatsapp/`), PHP bridge & publishing (`publish/`, `bridge/`), FastAPI endpoints beyond `/health`, and end-to-end integration tests.
