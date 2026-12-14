# Autonomous Clinic Blog Service

An autonomous, multi-tenant blog service for health clinics. It plans monthly topics from search data, drafts articles grounded in approved source documents, fact-checks every claim with a second model family, sends a WhatsApp preview 24 hours before publishing (reply `HOLD` to stop it), publishes to each clinic's website via a standalone PHP bridge, verifies the live page, and sends the published link on WhatsApp.

## Stack

- **Backend:** Python 3.12, FastAPI, Pydantic, Jinja2, SQLAlchemy 2.x, Alembic
- **Database:** PostgreSQL + `pgvector` (1536-dim embeddings) + Postgres-backed job queue (`FOR UPDATE SKIP LOCKED`, no Redis)
- **Publishing Bridge:** Standalone PHP 8.6-compatible `bridge/bridge.php`
- **Tooling:** `uv`, `pytest`, `ruff`, `mypy`

## Quick Start

1. **Install dependencies**
   ```bash
   uv sync
   ```

2. **Configure environment variables** (see list below; minimum for local dev: `DATABASE_URL`, `BRIDGE_ENCRYPTION_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_SESSION_SECRET`, `PREVIEW_SIGNING_SECRET`, `APP_BASE_URL`).

3. **Run database migrations**
   ```bash
   uv run alembic upgrade head
   ```

4. **Start the API & Admin UI**
   ```bash
   uv run uvicorn app.main:app --reload
   ```
   - Health check: `GET /health`
   - Admin UI: `GET /admin/login`

## Free Gemini-Only Mode vs. Paid Mode

All paid providers (OpenAI LLM, OpenAI Embeddings, DataForSEO) remain intact and are active by default via `config/models.yaml`.

### Running in 100% Free Gemini-Only Mode

Set `MODEL_CONFIG_PATH` to `config/models.free.yaml` and provide only `GEMINI_API_KEY` (leave `OPENAI_API_KEY`, `DATAFORSEO_LOGIN`, and `DATAFORSEO_PASSWORD` unset):

```powershell
$env:MODEL_CONFIG_PATH = "config/models.free.yaml"
$env:GEMINI_API_KEY = "your-gemini-api-key"
```

- **LLM & Fact-Checking:** Uses `gemini-2.5-flash` / `gemini-2.5-flash-lite` with `quality_gate.require_cross_family: false` (you can also override cross-family enforcement with `ALLOW_SAME_FAMILY_VERIFIER=1`).
- **Separate Keys per Task (Optional):** Any task in `models.yaml` / `models.free.yaml` can specify `api_key_env: MY_CUSTOM_GEMINI_KEY` to spread free-tier quota across multiple keys.
- **Embeddings:** Uses `gemini-embedding-001` with `outputDimensionality: 1536`, matching Postgres `Vector(1536)` with no migration changes.
- **Topic Planning:** When `DATAFORSEO_LOGIN` / `DATAFORSEO_PASSWORD` are unset, `build_dataforseo_client` automatically falls back to `ClinicSeedDataForSEOClient`, generating keyword ideas from each clinic's niche, city, services, and common patient questions.

### Switching Back to Paid Mode

Unset `MODEL_CONFIG_PATH` (or point it to `config/models.yaml`) and set `OPENAI_API_KEY`, `GEMINI_API_KEY`, `DATAFORSEO_LOGIN`, and `DATAFORSEO_PASSWORD`.

## Environment Variables

| Category | Variables |
| --- | --- |
| App / DB | `DATABASE_URL`, `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL` |
| Encryption | `BRIDGE_ENCRYPTION_KEY` (Fernet key) |
| Model Config | `MODEL_CONFIG_PATH` (default `config/models.yaml`), `ALLOW_SAME_FAMILY_VERIFIER` (default unset/`0`) |
| LLM / Search | `OPENAI_API_KEY`, `GEMINI_API_KEY`, `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` |
| Admin UI | `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_SESSION_SECRET` |
| WhatsApp | `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`, `PREVIEW_SIGNING_SECRET`, `APP_BASE_URL`, `ADMIN_WHATSAPP_PHONE` |
| Rate Limits | `WEBHOOK_RATE_LIMIT_PER_MIN` (default `60`), `PREVIEW_RATE_LIMIT_PER_MIN` (default `30`) |

## Testing & Verification

```powershell
# Full unit & integration test suite
uv run pytest

# Offline end-to-end flow (fake providers + local PHP bridge when php is on PATH)
.\scripts\e2e.ps1

# Lint, format, and strict type checking
uv run ruff check .
uv run ruff format --check .
uv run mypy .
```

## Database Backups

- **Linux (production):** `bash scripts/backup_db.sh`
- **Windows (PowerShell):** `.\scripts\backup_db.ps1`

See `docs/RUNBOOK.md` for operational procedures.
