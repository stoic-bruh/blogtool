# Mechanical Fixes Applied for T16

- `app/admin/router.py`:
  - Added `get_db_session(request: Request)` + `SessionDep = Annotated[Session, Depends(get_db_session)]` wrapping `app.db.session.get_session(factory)` (fixes FastAPI `sessionmaker` parameter error and `ruff` `B008`).
  - Aligned `_build_profile_payload` with `ClinicProfileCreate` / `ClinicProfileUpdate` (`website`, `specialty`, `posting_frequency`, `topics_and_claims_to_avoid`, `whatsapp_consent_at`).
  - Replaced `item.plan_id` with `item.content_plan_id`.
  - Replaced `post.scheduled_for` and `enqueue_publish_post(session, ...)` with `PlanItem.planned_slot` lookup and `enqueue_publish_post(JobRepository(session), ..., version=post.version)`.
- `app/admin/queries.py`: Used `usage.cost` instead of `cost_usd` on `LLMUsage`.
- `app/admin/templates/{plan_view,posts_list,logs}.html`: Aligned template attribute names (`item.topic`, `post.updated_at`, `log.action/result/detail`, `n.provider_message_id`).
- `tests/test_admin.py`: Removed unused `typing.Any`, wired `app.state.session_factory = db_session_factory`, and aligned ORM test fixtures with `PlanItem`, `Post`, `PublishLog`, `Notification`, and `LLMUsage` columns.
