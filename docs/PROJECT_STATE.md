# PROJECT_STATE

## Built So Far
- Task 1 (Project skeleton) completed and verified: `uv run pytest` passes and `app.main:app` serves `GET /health` (`{"status": "ok"}`).

## File Tree
```text
.
├── .dockerignore
├── .env.example
├── .gitignore
├── Dockerfile
├── docs/PROJECT_STATE.md
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── app/
│   ├── __init__.py
│   └── main.py
├── bridge/
│   └── .gitkeep
├── config/
│   └── .gitkeep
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
├── scripts/
│   ├── e2e.ps1
│   ├── migrate.ps1
│   ├── run.ps1
│   └── test.ps1
├── sources/
│   └── __init__.py
├── tests/
│   ├── __init__.py
│   └── test_health.py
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
- `app/__init__.py`, `workers/__init__.py`, `llm/__init__.py`, `sources/__init__.py`, `planning/__init__.py`, `drafting/__init__.py`, `verify/__init__.py`, `publish/__init__.py`, `whatsapp/__init__.py`
  - Empty package initializers (no public functions yet).
- `tests/test_health.py`
  - `def test_health_endpoint_returns_ok() -> None`
  - `def test_default_app_instance_serves_health() -> None`

## Environment Variables
Defined in `.env.example` (with fallbacks in `docker-compose.yml` and `scripts/run.ps1`):
- `APP_ENV` (`development`)
- `APP_HOST` (`127.0.0.1`)
- `APP_PORT` (`8000`)
- `LOG_LEVEL` (`INFO`)
- `POSTGRES_USER` (`clinic_blog`)
- `POSTGRES_PASSWORD` (`change_me`)
- `POSTGRES_DB` (`clinic_blog`)
- `POSTGRES_HOST` (`localhost`)
- `POSTGRES_PORT` (`5432`)
- `DATABASE_URL` (`postgresql+psycopg://clinic_blog:change_me@localhost:5432/clinic_blog`)

## Database Tables & Migrations
- Database tables: none
- Migrations: none (Alembic is not yet installed or initialized)

## Decisions Made
- Runtime & tooling: Python 3.12 managed via `uv` using a flat multi-root layout (no `[build-system]` in `pyproject.toml`), `ruff` for linting/formatting, and `mypy` in `strict = true` mode.
- Task runner: Replaced Makefile with PowerShell scripts in `scripts/` (`test.ps1`, `run.ps1`, `migrate.ps1`, `e2e.ps1`) wrapping `uv run` commands.
- Web framework: FastAPI + Pydantic v2 + Uvicorn. `GET /health` currently returns a static `200` JSON `{"status": "ok"}` so unit tests run without a live Postgres instance.
- Database & queue architecture: Postgres 16 with pgvector (`pgvector/pgvector:pg16` in `docker-compose.yml`), SQLAlchemy 2.x + `psycopg` (v3) for Task 2+, and a Postgres-backed job queue (no Redis).
- Multi-tenancy & configuration: Every query on tenant data must filter by `clinic_id`. Model names belong in `config/models.yaml` (not yet created); secrets belong strictly in environment variables.
- Portability: Production target is Linux (`Dockerfile` based on `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`); application code uses `pathlib` with no Windows-specific dependencies.

## Known Issues & Unfinished Work
- Known issues:
  - None in implemented code (`uv run pytest` passes).
  - `scripts/migrate.ps1` (`uv run alembic upgrade head`) and `scripts/e2e.ps1` (`uv run pytest -m e2e`) are wired for later tasks and will not execute real migrations or e2e tests until Alembic and `@pytest.mark.e2e` tests are added.
  - `uv.lock` was generated locally by `uv sync` and committed; `Dockerfile` currently uses `uv sync --no-dev --no-install-project` rather than `--frozen`.
- Unfinished:
  - Database dependencies (`sqlalchemy`, `psycopg`, `pgvector`, `alembic`), DB engine/session setup, initial Alembic migrations, tenant schema (`clinic_id`), and Postgres-backed job queue.
  - `config/models.yaml` schema/loader and Jinja/LLM prompt templates in `prompts/`.
  - Domain modules: `sources` (document ingestion & pgvector embeddings), `planning` (monthly topic planning from search data), `drafting` (article generation), `verify` (second-model fact-checking & live URL verification), `whatsapp` (24-hour preview & `HOLD` reply handling), `publish` & `bridge` (PHP bridge implementation + client), and `workers` (background queue workers).
  - End-to-end test suite (`@pytest.mark.e2e`).
