$ErrorActionPreference = "Stop"
uv run pytest -m e2e
exit $LASTEXITCODE
