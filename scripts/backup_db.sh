#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/clinic_blog_${TIMESTAMP}.sql.gz"

mkdir -p "${BACKUP_DIR}"

if [[ -n "${DATABASE_URL:-}" ]]; then
  PG_URI="${DATABASE_URL/postgresql+psycopg:\/\//postgresql://}"
  pg_dump "${PG_URI}" --no-owner --no-privileges | gzip > "${OUT_FILE}"
else
  : "${POSTGRES_USER:?POSTGRES_USER is required when DATABASE_URL is unset}"
  : "${POSTGRES_DB:?POSTGRES_DB is required when DATABASE_URL is unset}"
  PGHOST="${POSTGRES_HOST:-localhost}" \
  PGPORT="${POSTGRES_PORT:-5432}" \
  PGPASSWORD="${POSTGRES_PASSWORD:-}" \
  pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --no-owner --no-privileges | gzip > "${OUT_FILE}"
fi

find "${BACKUP_DIR}" -type f -name "clinic_blog_*.sql.gz" -mtime +"${RETENTION_DAYS}" -delete
echo "Backup written to ${OUT_FILE}"

