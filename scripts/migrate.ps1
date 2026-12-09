$ErrorActionPreference = "Stop"
uv run alembic upgrade head
exit $LASTEXITCODE
