$ErrorActionPreference = "Stop"
$appHost = if ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$appPort = if ($env:APP_PORT) { $env:APP_PORT } else { "8000" }
uv run uvicorn app.main:app --host $appHost --port $appPort --reload
exit $LASTEXITCODE
