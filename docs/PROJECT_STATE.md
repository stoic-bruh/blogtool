# PROJECT_STATE.md

**Current Milestone:** All 17 Tasks + Free Gemini Mode + Branding Cloner, Visual Editor & Editorial Template Complete
**Verification Status:** All checks passing — `pytest --ignore=tests/test_migrations.py` (127 passed, 2 skipped live tests gated by `RUN_LIVE_TESTS=1`), `.\scripts\e2e.ps1` (1 passed), `ruff check`, `ruff format --check`, and strict `mypy` (79 source files).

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
- **Task 10 — Claim Verifier & Quality Gate:** Implemented cross-family claim extraction & verification (`verify/schemas.py`, `verify/prompts.py`, `verify/rules.py`, `verify/verifier.py`) with XML prompt-injection fencing, deterministic rule checks (dosage, banned phrases, clinic avoid list, required disclaimer, raw URL & citation allowlist, ungrounded statistics, Flesch readability, word bounds, clinic details, duplicate similarity threshold), single-pass section regeneration, and `PostStatus.CHECKING` -> `APPROVED` / `HELD_FOR_REVIEW` + `PostVersion` persistence (`config/models.yaml` `quality_gate:`).
- **Task 11 — Quality Test Harness:** Implemented `eval run --n 10` (`eval/cli.py`, `eval/runner.py`, `eval/__main__.py`) seeding sample physiotherapy and dental clinics with approved sources, running `generate_article_draft` + `verify_and_gate_article`, generating a no-source single-prompt baseline, rendering side-by-side HTML previews with verification scorecards, and writing a blind `review_scores.csv` + `blind_key.json` + `summary.json`.
- **Task 12 — Publisher Interface & cPanel Bridge:** Implemented `Publisher` protocol and HMAC-SHA256 `BridgePublisher` (`publish/publisher.py`, `publish/__init__.py`) plus standalone PHP 8.6-compatible bridge (`bridge/bridge.php`, `bridge/template.html`) with canonical request signing (`METHOD\nPATH\nTIMESTAMP\nNONCE\n` + body), 5-minute timestamp drift, nonce replay protection, `CLINIC_BRIDGE_CLINIC_ID` tenant check, out-of-docroot secret/state files, slug validation, allowlist HTML sanitization (`rel="noopener noreferrer"`), JSON-LD (`BlogPosting` + `FAQPage`), `/blog/index.html`, `/blog/sitemap.xml`, and `publish`/`update`/`unpublish`/`verify` actions.
- **Task 13 — Publish Worker & Verification:** Implemented scheduled publish job (`publish/worker.py`, `publish/__init__.py`) with row-locked eligibility checks (`SCHEDULED`/`PREVIEW_SENT`, not held, clinic not paused), SSRF-safe & size-bounded live-page verification (`verify_live_page` following up to 5 validated redirects, HTTP 200, `<head><title>` + `<link rel="canonical">` check), `PUBLISHED` transition + confirmation queueing, and 3-attempt custom retry schedule (`5m`, `30m`, `2h`) culminating in `FAILED` + failure alert.
- **Task 14 — WhatsApp:** Implemented Meta WhatsApp Cloud API v21.0 client (`whatsapp/client.py`, `config/whatsapp.yaml`), HMAC-signed 48h preview tokens & HTML preview route (`whatsapp/preview.py`, `templates/preview.html`, `GET /preview/{token}` with `Content-Security-Policy`), consent-enforced & idempotent worker handlers (`whatsapp/worker.py`: `send_post_preview`, `send_publish_confirmation`, `send_publish_failure_alert`, `send_admin_alert`), and `X-Hub-Signature-256`-verified webhook (`whatsapp/webhook.py`: `GET`/`POST /webhooks/whatsapp`) with 300s timestamp window, sender-phone + consent checks, row-locked `HOLD:<clinic_id>:<post_id>` handling (`ON_HOLD`), and WhatsApp test suite (`tests/test_whatsapp.py`).
- **Task 15 — Scheduler:** Implemented timezone-aware monthly slot calculation (`scheduling/slots.py`, defaulting to `Asia/Kolkata`) and chained pipeline workers (`scheduling/worker.py`, `scheduling/__init__.py`): `plan_month` -> `draft_post` (72h lead time) -> `verify_post` -> `SCHEDULED` + `send_post_preview` (24h lead time) + `publish_post` (or `HELD_FOR_REVIEW` + `send_admin_alert` on gate failure), plus automatic next-month `plan_month` enqueueing and paused-clinic skipping, verified by a simulated-clock full-month test (`tests/test_scheduler.py`).
- **Task 16 — Admin Pages:** Implemented server-rendered FastAPI + Jinja2 Admin UI (`app/admin/`, `app/main.py`) with env-configured login (`ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_SESSION_SECRET`), HMAC-signed HttpOnly session cookies, CSRF protection, clinic onboarding/editing/pause-resume, monthly plan view, post list & detail (scorecard, preview, pre-publish edit with `admin_edit` version snapshot, hold/release, regenerate), logs/notifications/per-clinic AI cost view, and `run-now` job scheduling (`tests/test_admin.py`).
- **Task 17 — Hardening-lite:** Implemented structured JSON logging (`app/logging_config.py`), in-memory sliding-window rate limiting on `/webhooks/whatsapp` and `/preview/{token}` (`app/rate_limit.py`, `whatsapp/webhook.py`), admin WhatsApp error alerting for unhandled HTTP exceptions and terminal job failures (`app/alerts.py`, `app/main.py`, `workers/runner.py`), PostgreSQL backup scripts (`scripts/backup_db.sh`, `scripts/backup_db.ps1`), documentation (`README.md`, `docs/RUNBOOK.md`), and offline end-to-end verification (`tests/test_hardening.py`, `tests/test_e2e_offline.py`, `scripts/e2e.ps1`).
- **Free Gemini-Only Mode:** Added `config/models.free.yaml` (`MODEL_CONFIG_PATH` override), per-task `api_key_env` support (`llm/client.py`, `llm/providers.py`), `quality_gate.require_cross_family` / `ALLOW_SAME_FAMILY_VERIFIER=1` opt-out (`verify/verifier.py`), `GeminiEmbeddingProvider` (`gemini-embedding-001` at 1536 dims in `sources/embeddings.py`), and `ClinicSeedDataForSEOClient` fallback (`planning/dataforseo.py`, `planning/keyword_plan.py`) while keeping all paid providers intact (`tests/test_free_mode.py`).
- **Branding Cloner & Visual Editor:** Added SSRF-safe website branding cloner (`app/branding.py`, `POST /admin/clinics/{clinic_id}/clone-branding` in `app/admin/router.py`, `clinic_form.html`), visual post editor toolbar with safe `https://` image insertion (`post_detail.html`, `publish/worker.py`), and `branding` + `<figure>`/`<img>` rendering/sanitization in `publish/publisher.py`, `bridge/bridge.php`, and `bridge/template.html` (`tests/test_branding_and_editor.py`).
- **Editorial Template & Blog Index Grid:** Extracted sanitized `body_class` in `app/branding.py` for light/dark site theme inheritance, upgraded `bridge/template.html` and `bridge/bridge.php` with breadcrumb, author/date/reading time, collapsible FAQ accordions (`{{FAQ_HTML}}`), responsive `.bt-grid` `/blog/index.html` cards, and `CLINIC_BRIDGE_PRESERVE_INDEX=1` support.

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
│   ├── admin/
│   │   ├── __init__.py
│   │   ├── auth.py
│   │   ├── queries.py
│   │   ├── router.py
│   │   └── templates/
│   └── db/
│       ├── __init__.py
│       ├── models.py
│       ├── repositories.py
│       └── session.py
├── bridge/
│   ├── bridge.php
│   └── template.html
├── config/
│   └── models.yaml
├── drafting/
│   ├── __init__.py
│   ├── generator.py
│   ├── prompts.py
│   └── schemas.py
├── eval/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   └── runner.py
├── llm/
│   ├── __init__.py
│   ├── client.py
│   └── providers.py
├── planning/
│   ├── __init__.py
│   ├── dataforseo.py
│   ├── duplicates.py
│   └── keyword_plan.py
├── publish/
│   ├── __init__.py
│   ├── publisher.py
│   └── worker.py
├── scheduling/
│   ├── __init__.py
│   ├── slots.py
│   └── worker.py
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
│   ├── test_admin.py           # 5 tests (Task 16)
│   ├── test_clinic_profile.py  # 7 tests (Task 5)
│   ├── test_dataforseo.py      # 5 tests (Task 7)
│   ├── test_drafting.py        # 5 tests + 1 gated e2e live test (Task 9)
│   ├── test_duplicates.py      # 5 tests (Task 8)
│   ├── test_eval.py            # 3 tests (Task 11)
│   ├── test_keyword_plan.py    # 5 tests (Task 7)
│   ├── test_llm.py             # 4 tests (Task 4)
│   ├── test_publish_worker.py  # 10 tests (Task 13)
│   ├── test_publisher_bridge.py # 12 tests (Task 12)
│   ├── test_scheduler.py       # 8 tests (Task 15)
│   ├── test_sources.py         # 13 tests (Task 6)
│   ├── test_verify.py          # 7 tests (Task 10)
│   ├── test_whatsapp.py        # 7 tests + 1 gated live test (Task 14)
│   └── ...                     # 14 tests (Tasks 1–3; 112 tests total)
├── templates/
│   └── preview.html
├── verify/
│   ├── __init__.py
│   ├── prompts.py
│   ├── rules.py
│   ├── schemas.py
│   └── verifier.py
├── whatsapp/
│   ├── __init__.py
│   ├── client.py
│   ├── preview.py
│   ├── webhook.py
│   └── worker.py
└── workers/
    ├── __init__.py
    ├── registry.py
    └── runner.py
```

---

## Dependencies

- Runtime (`pyproject.toml`, `uv.lock`): `alembic`, `fastapi`, `jinja2`, `pgvector`, `psycopg[binary]`, `pydantic`, `python-multipart`, `sqlalchemy`, `uvicorn`, `pyyaml>=6.0.4`, `openai>=3.66.0`, `google-genai>=3.9.0` (with `cryptography>=51.0.1` installed in `.venv`).
- Script entrypoint (`pyproject.toml`): `[project.scripts] sources = "sources.cli:main"`, `eval = "eval.cli:main"`.
- Dev: `httpx`, `mypy`, `pytest`, `ruff`, `types-pyyaml`.

---

## Public Module Interfaces & Signatures

### `app/`
- `app/main.py`: `HealthResponse`, `health()`, `create_app()`, `app` (mounts `app.admin.router`)
- `app/admin/`: `auth.py` (HMAC-signed session cookies + CSRF + env credentials), `queries.py`, `router.py` (`/admin/login`, `/admin/logout`, `/admin/clinics*`, `/admin/logs`, `/admin/clinics/{id}/jobs/run-now`), and Jinja2 templates in `app/admin/templates/`
- `app/clinic_profile.py`: `BRIDGE_ENCRYPTION_ENV_VAR`, `BridgeEncryptionError`, `get_fernet`, `encrypt_bridge_secret`, `decrypt_bridge_secret`, `PostingSchedule`, `ClinicProfileBase`, `ClinicProfileCreate`, `ClinicProfileUpdate`, `ClinicProfile`
- `app/db/session.py`, `app/db/models.py`, `app/db/__init__.py`: `get_database_url`, `create_db_engine`, `create_session_factory`, `get_session`, `EMBEDDING_DIMENSIONS = 1536`, `PostStatus`, `JobStatus`, `Base`, and all 11 ORM models (`Post` includes `embedding: Vector(1536) | None`).
- `app/db/repositories.py`: `ClinicRepository`, `SystemSourceRepository`, `SourceRepository`, `ContentPlanRepository`, `PlanItemRepository`, `PostRepository` (includes `has_embeddings`, `set_embedding`, `find_similar_posts`), `PostVersionRepository`, `JobRepository`, `SystemJobRepository`, `NotificationRepository`, `PublishLogRepository`, `LLMUsageRepository`

### `workers/`, `llm/`, `config/`, `sources/`
- `workers/`: `JobRegistry`, `JobRunner`, `WorkerConfig`, `JobExecutionResult`, `calculate_backoff_seconds`
- `llm/`: `llm.call(...)`, `load_models_config`, `OpenAIProvider`, `GeminiProvider`, `FakeLLMProvider`, error hierarchy
- `config/models.yaml`: `default_monthly_spend_cap_usd`, `tasks` (`topic_planning`, `article_drafting`, `fact_checking`), `embeddings` (`provider: openai`, `model: text-embedding-3-small`, `dimensions: 1536`), `duplicate_detection` (`similarity_threshold: 0.60`), `quality_gate` (`support_rate_threshold: 0.95`, `min_words`, `max_words`, `required_disclaimer`, `banned_phrases`)
- `sources/`: `IngestedSource`, `RetrievedChunk`, `approve_source`, `ingest_source`, `retrieve`, `sources.cli:main`

### `drafting/`
- `drafting/schemas.py`: `ClinicalClaim`, `DraftSection`, `FAQItem`, `InternalLinkSuggestion`, `CallToAction`, `ArticleBrief`, `OutlineSection`, `ArticleOutline`, `ArticleDraft`, `DraftResult`
- `drafting/prompts.py`: `DRAFTING_SYSTEM_RULES`, `build_brief_prompt`, `build_outline_prompt`, `build_draft_prompt`
- `drafting/generator.py`: `generate_article_draft`, `InsufficientSourcesError`, `InvalidClaimSourceError`, `MissingPlanItemError`, `MissingClinicProfileError`
- `drafting/__init__.py`: re-exports all public symbols from `drafting.schemas`, `drafting.prompts`, and `drafting.generator`.

### `verify/`
- `verify/schemas.py`: `ClaimStatus`, `FactCheckDecision`, `ExtractedClaim`, `ClaimExtractionResult`, `VerifiedClaim`, `ClaimVerdictItem`, `ClaimVerificationResult`, `SectionRegenResult`, `QualityScorecard`
- `verify/prompts.py`: `VERIFIER_SYSTEM_RULES`, `build_claim_extraction_prompt`, `build_claim_verification_prompt`, `build_section_regeneration_prompt`
- `verify/rules.py`: `RuleFinding`, `RuleCheckOutcome`, `normalize_url`, `extract_urls`, `calculate_flesch_reading_ease`, `count_words`, `check_clinic_details_present`, `run_rule_checks`
- `verify/verifier.py`: `VerificationError`, `CrossFamilyModelError`, `VerificationReport`, `assert_cross_family_models`, `load_quality_gate_config`, `verify_and_gate_article`
- `verify/__init__.py`: re-exports public symbols from `verify.schemas`, `verify.rules`, and `verify.verifier`.

### `eval/`
- `eval/cli.py`, `eval/__main__.py`: `eval run --n 10 [--offline] [--out DIR] [--config PATH]` CLI (`build_parser`, `main`)
- `eval/runner.py`: `REVIEW_CSV_COLUMNS`, `BaselineArticle`, `BlindAssignment`, `EvalItemResult`, `EvalRunReport`, `DraftAdapter`, `OfflineEvalEmbeddingProvider`, `OfflineEvalLLMProvider`, `run_evaluation`
- `eval/__init__.py`: re-exports public symbols from `eval.runner`.

### `planning/`
- `planning/dataforseo.py`: `DataForSEOClient`, `HttpDataForSEOClient`, `FakeDataForSEOClient`, `KeywordIdea`, `SerpResult`, errors
- `planning/duplicates.py`: `DuplicateMatch`, `DuplicateTopicError`, `load_duplicate_threshold`, `build_duplicate_embedding_text`, `embed_post_text`, `find_duplicate_posts`, `assert_not_duplicate_before_drafting`
- `planning/keyword_plan.py`: `TopicCandidate`, `TopicPlanLLMOutput`, `PlannedTopic`, `KeywordPlanResult`, `format_plan_item_reasoning`, `generate_keyword_plan` (supports `embedder` for semantic duplicate filtering)
- `planning/__init__.py`: re-exports all public symbols from `planning.dataforseo`, `planning.duplicates`, and `planning.keyword_plan`.

### `publish/` & `bridge/`
- `publish/publisher.py`: `Publisher`, `BridgePublisher`, `PublishPayload`, `PublishResult`, `UnpublishResult`, `VerifyResult`, `FaqEntry`, `BridgeRequestError`, `BridgeAuthError`, `BridgeHttpError`, `sign_payload`, `build_bridge_publisher_for_clinic`
- `publish/worker.py`: `PUBLISH_POST_JOB_TYPE`, `SEND_PUBLISH_CONFIRMATION_JOB_TYPE`, `SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE`, `PUBLISH_RETRY_DELAYS_SECONDS`, `MAX_PUBLISH_RETRIES`, `LivePageVerificationError`, `LivePageVerificationResult`, `verify_live_page`, `enqueue_publish_post`, `make_publish_post_handler`, `register_publish_worker`
- `publish/__init__.py`: re-exports `publish.publisher` and `publish.worker` public symbols.

### `scheduling/`
- `scheduling/slots.py`: `DEFAULT_TIMEZONE = "Asia/Kolkata"`, `DEFAULT_DRAFT_LEAD_TIME`, `DEFAULT_PREVIEW_LEAD_TIME`, `resolve_timezone`, `parse_posting_time`, `parse_posting_days`, `parse_year_month`, `format_year_month`, `next_month_ym`, `compute_monthly_slots`, `compute_stage_times`, `compute_next_month_plan_run_at`
- `scheduling/worker.py`: `PLAN_MONTH_JOB_TYPE`, `DRAFT_POST_JOB_TYPE`, `VERIFY_POST_JOB_TYPE`, `SEND_POST_PREVIEW_JOB_TYPE`, `SEND_ADMIN_ALERT_JOB_TYPE`, `enqueue_plan_month`, `enqueue_draft_post`, `enqueue_verify_post`, `enqueue_post_preview`, `enqueue_admin_alert`, `make_plan_month_handler`, `make_draft_post_handler`, `make_verify_post_handler`, `register_scheduler_workers`
- `scheduling/__init__.py`: re-exports `scheduling.slots` and `scheduling.worker` public symbols.
- `bridge/bridge.php` & `bridge/template.html`: standalone PHP 8.6-compatible cPanel endpoint (`publish`, `update`, `unpublish`, `verify`) with HMAC verification, nonce replay protection, HTML sanitization, JSON-LD, `/blog/index.html`, and `/blog/sitemap.xml`.

---

## Environment Variables

- **App / Database:** `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`
- **Encryption:** `BRIDGE_ENCRYPTION_KEY`
- **LLM & Embeddings Providers:** `OPENAI_API_KEY`, `GEMINI_API_KEY`
- **DataForSEO:** `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD`
- **Admin UI:** `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_SESSION_SECRET`
- **WhatsApp:** `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`, `PREVIEW_SIGNING_SECRET`, `APP_BASE_URL`, `ADMIN_WHATSAPP_PHONE`
- **Test-Only:** `TEST_DATABASE_URL`, `CI`, `ALLOW_DB_SKIP`, `RUN_LIVE_TESTS`

---

## Database Tables & Migrations

- `0001_initial_schema`: 11 tables (`clinics`, `source_documents`, `source_chunks`, `content_plans`, `plan_items`, `posts`, `post_versions`, `jobs`, `notifications`, `publish_logs`, `llm_usage`) using PostgreSQL + `pgvector`.
- `0002_post_embedding` (head): adds nullable `posts.embedding` (`Vector(1536)`) column.

---

## Decisions Made

- **Calibrated pgvector Duplicate Threshold (`0.60`):** Measured cosine similarity under `FakeEmbeddingProvider` on realistic clinic near-duplicates (`0.6647`–`0.7153`) vs. distinct topics (`0.0772`–`0.0927`) and configured `duplicate_detection.similarity_threshold: 0.60` in `config/models.yaml`.
- **Two-Stage Duplicate Enforcement:** Semantic duplicate checks run during `generate_keyword_plan` (skipping near-duplicates) and via `assert_not_duplicate_before_drafting` (raising `DuplicateTopicError`) before article drafting, always scoped by `clinic_id`.
- **Strict Quality Gates:** All changes pass `pytest` (115 passed, 2 skipped live tests), `.\scripts\e2e.ps1` (offline E2E passing), `ruff check`, `ruff format --check`, and strict `mypy`.

---

## Known Issues & Unfinished Work

- **Known Issue:** `scripts/migrate.ps1` sets `$ErrorActionPreference = "Stop"`, causing PowerShell to throw a `NativeCommandError` when Alembic writes `INFO` logs to `stderr`. Workaround: run `uv run alembic upgrade head` directly.
- **Unfinished:** None — all 17 tasks in `docs/BUILD_PLAN.md` are complete.
