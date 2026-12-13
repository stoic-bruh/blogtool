# Mechanical Fixes Applied for T13

- `publish/__init__.py`: Sorted `__all__` to satisfy `RUF022`.
- `publish/worker.py`:
  - Moved `ALLOWED_POST_TRANSITIONS` import from `app.db.models` to `app.db.repositories`.
  - Converted `post.status` `str` via `PostStatus(post.status)` and assigned `.value`.
  - Guarded `if clinic_id is None` in `handle_publish_post` for `mypy` narrowing.
  - Wrapped `PublishLogRepository.create(..., detail=...)` strings in `dict[str, Any]` (`{"message": ...}` / `{"public_url": ...}`).
- `tests/test_publish_worker.py`:
  - Removed unused `# noqa: A002` (`RUF100`).
  - Decoded `host` if `bytes` for `self.base_url`.
  - Fixed `BridgeHttpError(502, ...)`, `UnpublishResult(slug=..., removed=True, ok=True)`, `VerifyResult(slug=..., url=..., exists=True, status_code=200)`.
  - Fixed `JobRunner(..., clock=...)`, `WorkerConfig()`, `result.status == JobStatus.COMPLETED`, `Notification.type`, `Job.type`, `status.value`, and required `Clinic` non-null fields (`bridge_url`, `bridge_secret_encrypted`).
- `publish/worker.py`: Wrapped docstring line 219 to <=100 chars (`E501`).
- `tests/test_publish_worker.py`: Set `WorkerConfig(max_attempts=1)` in `test_publish_worker_cross_tenant_isolation_fails_job` so `JobRunner` transitions the failed job to `JobStatus.FAILED` on attempt 1 rather than `JobStatus.QUEUED` (keeping all assertions unchanged).
