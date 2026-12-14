# Operations Runbook

## 1. Post Held for Review (`HELD_FOR_REVIEW`) or Clinic `HOLD` (`ON_HOLD`)
1. Open `/admin/clinics/{clinic_id}/posts/{post_id}` to inspect the quality scorecard and flagged claims.
2. Edit the article directly in the Admin UI (creates an `admin_edit` version snapshot) or trigger **Regenerate**.
3. Click **Release Hold** when ready to resume scheduled publishing.

## 2. Publish Failure (`FAILED`)
- The publish worker retries automatically at `+5m`, `+30m`, and `+2h` before marking the post `FAILED` and alerting `ADMIN_WHATSAPP_PHONE`.
- Check `/admin/logs` for the exact HTTP/bridge error.
- Verify the clinic's `bridge.php` endpoint is reachable over HTTPS and that the clinic's decrypted bridge secret matches the server's secret file.
- After fixing, re-queue `publish_post` from the Admin UI (`run-now`).

## 3. Clinic Monthly LLM Spend Cap Reached
- Monthly spend caps are configured in `config/models.yaml` (`default_monthly_spend_cap_usd`) and tracked in `llm_usage`.
- Inspect per-clinic spend on `/admin/logs`.
- Pause the clinic or raise its cap if legitimate, then re-run failed jobs.

## 4. Rate Limits on Webhook & Preview Routes
- `POST /webhooks/whatsapp` defaults to `60 req/min` per IP (`WEBHOOK_RATE_LIMIT_PER_MIN`).
- `GET /preview/{token}` defaults to `30 req/min` per IP (`PREVIEW_RATE_LIMIT_PER_MIN`).
- Exceeding limits returns HTTP `429` with a `Retry-After` header.

## 5. Database Backup & Restore
- **Backup (Linux):** `bash scripts/backup_db.sh` (writes timestamped `.sql.gz` into `./backups` and prunes files older than `BACKUP_RETENTION_DAYS`, default 14).
- **Restore (Linux):**
  ```bash
  gunzip -c backups/clinic_blog_<TIMESTAMP>.sql.gz | psql "$DATABASE_URL"
  ```
