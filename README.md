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

## Environment Variables

| Category | Variables |
| --- | --- |
| App / DB | `DATABASE_URL`, `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL` |
| Encryption | `BRIDGE_ENCRYPTION_KEY` (Fernet key) |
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
