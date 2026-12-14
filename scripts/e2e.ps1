$ErrorActionPreference = "Stop"

$env:RUN_LIVE_TESTS = "0"
uv run pytest -m e2e
exit $LASTEXITCODE

