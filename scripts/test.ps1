$ErrorActionPreference = "Stop"
uv run pytest
exit $LASTEXITCODE
