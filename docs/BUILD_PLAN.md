# Build Plan: Working Version (One Clinic, End to End)

Written by Claude as planner, to be executed task by task by the coding model in Antigravity. Each task is self-contained: build it, run its tests, commit, then move on.

## 1. Goal and definition of done

One clinic runs end to end on a staging website:

keyword plan, then a draft written from approved sources, then a claim check and scorecard, then a WhatsApp preview 24 hours before publishing, then HOLD works, then automatic publishing, then a verified live URL, then a WhatsApp confirmation.

**Out of scope for this version:** billing, analytics dashboards, WordPress, cross-clinic similarity check, batch API, clinic-facing login.

## 2. Rules for the executor (read first)

1. Do one task at a time, in order. Do not start a task until the previous one's tests pass.
2. Write the tests first, then the code. Run all tests before saying a task is done.
3. Never hardcode model names, API keys, phone numbers or secrets. Models live in `config/models.yaml`, secrets in environment variables.
4. Do not add a dependency without saying why. Prefer the standard library and the dependencies already chosen.
5. Do not invent API behaviour. Check the provider's current documentation for every external API (OpenAI, Gemini, DataForSEO, Meta WhatsApp Cloud API) before writing the client.
6. Every database query on tenant data must include `clinic_id`. Use the repository functions; never raw cross-clinic queries.
7. Prompts live in `prompts/` as versioned files, not inside code.
8. Keep functions small and typed. Log every external call with clinic id and duration.
9. If the spec is ambiguous or something seems wrong, stop and ask instead of guessing.
10. Commit after each task with a clear message.

## 3. Stack

- **Language and API:** Python 3.12, FastAPI, Pydantic.
- **Database:** Postgres with pgvector, migrations with Alembic.
- **Jobs:** a Postgres jobs table and a worker loop. No Redis for this version.
- **Admin pages:** server-rendered Jinja templates, no JavaScript framework.
- **Tests:** pytest, with fake providers for every external service.
- **Hosting for the platform:** a small VPS or app platform that can run a long-lived worker. Not shared cPanel hosting.
- **Clinic sites:** a small PHP bridge installed once per site (task 12).

## 4. Data model (summary)

- `clinics`: id, name, website, niche, timezone, paused, whatsapp number, whatsapp consent and consent time, bridge URL, bridge secret (encrypted), profile (JSON).
- `source_documents`: niche, url, title, publisher, license note, approved, added by.
- `source_chunks`: document id, text, embedding.
- `content_plans` and `plan_items`: clinic id, month, topic, primary and secondary keywords, intent, reasoning, planned slot.
- `posts`: clinic id, plan item id, status, version, all article fields, claims, scorecard, public URL.
- `post_versions`: post id, version, snapshot, reason.
- `jobs`: type, payload, run at, status, attempts, last error, locked at, idempotency key.
- `notifications`: clinic id, post id, type, status, provider message id.
- `publish_logs`: post id, action, result, detail.
- `llm_usage`: clinic id, task, model, input tokens, output tokens, cost, time.

## 5. Post status flow

planned, drafting, drafted, checking, then either held\_for\_review or approved. Approved becomes scheduled, then preview\_sent, then either on\_hold or publishing, and finally published or failed.

Only `approved` and later states can be previewed or published. `on_hold` is never published until an admin releases it.

## 6. Model routing (config, not code)

Model IDs go in `config/models.yaml`. Check each provider's current model list before filling it in, because older models get retired.

| Task | Suggested model | Notes |
| --- | --- | --- |
| Classification, formatting, meta, slug, one-line summaries | Smallest OpenAI model (GPT-5 nano class) | Cheap, high volume |
| Keyword clustering, briefs, outlines | GPT-5 mini class |  |
| Article draft | GPT-5 mini class by default; stronger model for high-risk topics | Always from source packets |
| Claim extraction | GPT-5 nano or mini class |  |
| Claim verification | Gemini Flash class | Must be a different model family from the writer |
| Embeddings | OpenAI text-embedding-3-small |  |

Reasoning models may reject some parameters (for example a custom temperature, or the older max tokens name). Check the current API documentation when writing the client.

## 7. Tasks

### Task 1: Project skeleton

**Build:** repository layout with folders `app`, `workers`, `llm`, `sources`, `planning`, `drafting`, `verify`, `publish`, `whatsapp`, `prompts`, `config`, `tests`, `bridge`. Add `pyproject.toml`, `.env.example`, a Makefile (`test`, `run`, `migrate`, `e2e`), a Dockerfile, and docker-compose for Postgres with pgvector.

**Done when:** `make test` passes and `make run` serves `/health`.

### Task 2: Database and tenant isolation

**Build:** Alembic migrations for every table in section 4. A repository layer where every function requires `clinic_id`.

**Done when:** migrations go up and down cleanly, and a test proves a query for clinic A can never return clinic B's rows.

### Task 3: Job runner

**Build:** a worker that claims jobs with `FOR UPDATE SKIP LOCKED`, runs the handler registered for the job type, retries with exponential backoff up to a maximum, and records errors. Idempotency key prevents duplicate jobs.

**Done when:** tests show a job runs exactly once with two workers, and a failing job retries and then ends as failed.

### Task 4: LLM layer

**Build:** one function, `llm.call(task, messages, schema)`, that reads the model for that task from `config/models.yaml`, supports OpenAI and Gemini, returns structured JSON validated against a schema, retries on transient errors, enforces a maximum token limit per task, and writes a row to `llm_usage`. A per-clinic monthly spend cap raises an error when reached. Include a fake provider for tests.

**Done when:** changing a model means editing only the YAML file, and a test shows the spend cap stopping calls.

### Task 5: Clinic profile

**Build:** a Pydantic model and storage for: name, website, specialty, services, locations, doctors, tone, topics to include, topics and claims to avoid, five common patient questions, posting frequency, days and time, WhatsApp number, notification consent (default false, with a timestamp), and bridge URL and secret.

**Done when:** validation rejects a notification setup without recorded consent, and the secret is stored encrypted.

### Task 6: Source packs

**Build:** a command line tool. `sources add <niche> <url>` fetches the page, extracts the main text, splits it into chunks of about 500 tokens, embeds them, and stores them as unapproved with a required licence note. `sources approve <id>` marks a document usable. `retrieve(niche, query, k)` returns only approved chunks, with their document ids.

**Done when:** a test proves unapproved chunks are never returned. Only add sources whose licence allows this use.

### Task 7: Keyword plan

**Build:** a DataForSEO client behind an interface, with a fake for tests. Inputs are the clinic's services and locations. It fetches keyword ideas, volumes and the top search results. The small model then clusters them and chooses the monthly topics (default 8) with primary and secondary keywords, search intent, a local angle and a short reason. Topics that duplicate existing posts are skipped.

**Done when:** a plan for a sample clinic produces 8 distinct items and runs offline against the fake.

### Task 8: Duplicate detection

**Build:** embed title, primary keyword and summary. Use pgvector cosine similarity with a threshold in config. Used when planning and again before drafting.

**Done when:** tests flag near-duplicates and allow clearly different topics. Calibrate the threshold on real examples instead of assuming a value.

### Task 9: Draft generator

**Build:** three steps (brief, outline, draft) using the clinic profile and retrieved source chunks. The output is JSON with: SEO title (60 characters or fewer), meta description (155 or fewer), slug, H1, sections (each with an H2, body in Markdown, and a list of claims linked to source chunk ids), FAQs, internal link suggestions, call to action and a one-line summary.

Rules in the system prompt:

- Clinical facts only from the provided sources.
- No invented studies, citations, statistics or quotes.
- No diagnosis, treatment prescription or dosage for an individual.
- No cure or guarantee language.
- Use the clinic's real services, area and tone, and reflect the clinic's patient questions.

**Done when:** output validates against the schema, every clinical claim has a source id, and a live test run reads well.

### Task 10: Claim verifier and quality gate

**Build:**

1. Extract every factual claim from the draft.
2. Verify each claim against the retrieved chunks with a model from a different family than the writer. Each claim is marked supported, partially supported, unsupported or contradicted, with the evidence.
3. Rule checks: banned phrases, the clinic's avoid list, the required disclaimer, any cited study or link not in the source set (reject), and any statistic not in the sources (flag).
4. Scorecard: support rate, flags, readability, length, similarity to existing posts, and whether clinic-specific details are present.
5. Decision: pass if the support rate is at or above a configured value (start at 0.95) with no contradicted claims or rule flags. Otherwise regenerate only the failing sections once using the verifier notes, re-verify, and if it still fails set the status to held\_for\_review with the report.

**Done when:** a seeded bad article (invented statistic, a dosage) is rejected and a good article passes.

### Task 11: Quality test harness

**Build:** `eval run --n 10` generates articles for sample clinics and writes a report folder. Each article has an HTML preview, its scorecard, and a baseline article from a single plain prompt with no sources, side by side. Include a CSV with blank columns for a blind reviewer's scores.

**Done when:** the report generates. A physiotherapist or dentist reviews it. This is the go or no-go checkpoint for the whole project.

### Task 12: Publisher interface and cPanel bridge

**Build, Python side:** a `Publisher` interface with publish, update, unpublish and verify. A bridge client signs each request body with HMAC-SHA256 and sends the signature, a timestamp and a one-time nonce in headers.

**Build, PHP side:** a single file `bridge.php` installed on the clinic site, with its own secret kept outside the public web folder. It must:

- Verify the signature with a constant-time comparison.
- Reject timestamps older than 5 minutes and reused nonces.
- Accept only slugs matching `^[a-z0-9-]{3,80}$`, and write only under `/blog/`.
- Clean the HTML with an allowlist of tags.
- Limit request size.
- Write `/blog/<slug>/index.html` from `template.html`, which has placeholders for title, meta description, canonical URL, body and JSON-LD (BlogPosting and FAQPage).
- Update the blog index page and a blog sitemap file.
- Support update and unpublish, and return the public URL.

**Done when:** tests against PHP's built-in server show a valid signed request creates the page, a tampered signature is rejected, an old timestamp is rejected, a path-traversal slug is rejected, and update and unpublish work. No hosting passwords are ever stored.

### Task 13: Publish worker and verification

**Build:** a job at the scheduled time. It checks the post is scheduled, not on hold, and the clinic is not paused. It calls the publisher, then verifies the live page: follows redirects, expects a 200 response, and checks the title and canonical URL. On success it saves the public URL, sets published and queues the confirmation. On failure it retries three times (5 minutes, 30 minutes, 2 hours), then sets failed and sends an alert.

**Done when:** tests cover redirects, retries, and a held post never publishing.

### Task 14: WhatsApp

**Build:** a client for the WhatsApp Cloud API that sends template messages with parameters and quick-reply buttons. Template names live in config. A webhook endpoint handles the verification handshake, checks the `X-Hub-Signature-256` signature, and parses the HOLD button reply, which carries the post id. It sets the post to on\_hold and confirms. Messages:

- **Preview**, 24 hours before publishing: title, one-line summary, preview link, HOLD button.
- **Confirmation** after publishing: title and live URL.
- **Failure alert** to the admin and the clinic.

Send only when the clinic's consent is recorded. The preview link is a signed, expiring page at `/preview/<token>` that needs no login.

**Done when:** using Meta's test number, a preview arrives, tapping HOLD stops the publish, and a forged webhook is rejected.

### Task 15: Scheduler

**Build:** a monthly job per clinic that creates the plan and assigns publishing slots using the clinic's preferred days and time in its timezone (default Asia/Kolkata). For each slot it queues: a draft job a few days ahead, the quality gate, the preview at 24 hours before (only if the gate passed), and the publish job. A failed gate sets held\_for\_review and alerts the admin.

**Done when:** a simulated-clock test runs a whole month in seconds.

### Task 16: Admin pages

**Build:** FastAPI with Jinja templates and a single admin login from environment variables. Pages: clinic list and create or edit form, plan view, posts list (status, scorecard, preview, edit before publishing, hold or release, regenerate), logs (publishing, notifications, AI cost per clinic). Actions: pause a clinic, run a job now.

**Done when:** a clinic can be onboarded and its posts managed without touching the database.

### Task 17: Hardening-lite

**Build:** encrypt secrets with a key from the environment, enforce the per-clinic spend cap, structured logs, an error alert to the admin, rate limits on the webhook and preview routes, a database backup script, a README and a short runbook, and `make e2e`, which runs the full flow against fake providers.

**Done when:** `make e2e` passes offline.

## 8. Order of work

| Days | Tasks |
| --- | --- |
| 1 to 2 | 1, 2, 3, 4 |
| 3 to 8 | 5, 6, 7, 8, 9, 10, 11 (quality test at the end) |
| 9 to 10 | 12, 13 |
| 11 to 12 | 14, 15 |
| 13 to 14 | 16, 17 |

## 9. What the executor needs from Ja

- OpenAI project key with a spend limit, a Gemini API key, and DataForSEO login credentials.
- A Meta test phone number and token, under the Cooked Marketing account.
- A staging cPanel site with a header and footer to build `template.html` from.
- A VPS or app platform for the worker.
- A first set of approved sources for one niche (task 6), and a clinical reviewer for task 11.

## 10. Final acceptance run

1. Create a clinic with a profile and consent recorded.
2. Generate a monthly plan of 8 topics.
3. One post is drafted, passes the gate, and gets a slot.
4. The preview arrives on the test WhatsApp number 24 hours before.
5. Test once with HOLD (nothing publishes) and once without (it publishes).
6. The live URL verifies, and the confirmation arrives with the link.
7. Break the bridge on purpose and confirm the retries and the failure alert.
