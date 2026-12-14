$ErrorActionPreference = "Stop"

$BackupDir = if ($env:BACKUP_DIR) { $env:BACKUP_DIR } else { ".\backups" }
$RetentionDays = if ($env:BACKUP_RETENTION_DAYS) { [int]$env:BACKUP_RETENTION_DAYS } else { 14 }
$Timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$OutFile = Join-Path $BackupDir "clinic_blog_$Timestamp.sql"

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null

if ($env:DATABASE_URL) {
    $PgUri = $env:DATABASE_URL -replace '^postgresql\+psycopg://', 'postgresql://'
    & pg_dump $PgUri --no-owner --no-privileges --file $OutFile
} else {
    if (-not $env:POSTGRES_USER -or -not $env:POSTGRES_DB) {
        throw "Set DATABASE_URL or both POSTGRES_USER and POSTGRES_DB."
    }
    $env:PGHOST = if ($env:POSTGRES_HOST) { $env:POSTGRES_HOST } else { "localhost" }
    $env:PGPORT = if ($env:POSTGRES_PORT) { $env:POSTGRES_PORT } else { "5432" }
    if ($env:POSTGRES_PASSWORD) { $env:PGPASSWORD = $env:POSTGRES_PASSWORD }
    & pg_dump -U $env:POSTGRES_USER -d $env:POSTGRES_DB --no-owner --no-privileges --file $OutFile
}

if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
}

$Cutoff = (Get-Date).AddDays(-$RetentionDays)
Get-ChildItem -Path $BackupDir -Filter "clinic_blog_*.sql" |
    Where-Object { $_.LastWriteTime -lt $Cutoff } |
    Remove-Item -Force

Write-Host "Backup written to $OutFile"

