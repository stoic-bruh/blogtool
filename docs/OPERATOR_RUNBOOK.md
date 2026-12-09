# Operator runbook

## Step 0: setup and smoke test (once)
1. Split docs/BUILD_PLAN.md into docs/tasks/T01.md ... T17.md, one file per "### Task N:" section. Keep the Build and Done when text exactly.
2. Create docs/PROJECT_STATE.md from the starter, if it does not exist.
3. Smoke test the browser loop with the Writer tab:
   a. Open a new chat. Send: "Reply with two files in the format: path on its own line, then a code block. File 1 path: tmp/a.py containing print('a'). File 2 path: tmp/b.txt containing three lines."
   b. Extract both blocks exactly (use the copy buttons if present), write them, and confirm contents match what is on screen. Delete tmp/.
   c. Repeat once in the Reviewer tab with a one-line question to confirm it works.
4. Report to the human: whether copy, wait-for-finish and file-writing worked, and anything fragile. Then wait for "go task 1".

## Loop for task N (after the human says "go task N")
A. Prepare. Read docs/tasks/TNN.md and docs/PROJECT_STATE.md. Confirm git status is clean. Create docs/runlog/TNN/.
B. Start. In the Writer tab open a NEW chat. Fill prompts/writer_start.md with the state file and the task text, and send it. Wait until generation has fully finished (the stop button is gone). Save the reply to the run log.
   - If it asks questions the task or state file answers, reply "Approved. Use the task text and state file for those." If it needs documentation or a decision, stop and ask the human.
C. Build. Send prompts/writer_go.md. Wait for it to finish. Save the reply.
D. Extract. Pull every file block with its path. Check: no placeholders such as "...", "rest unchanged" or "same as before", no truncated code. If any file is incomplete, ask: "Resend <path> in full." Write the files exactly as given. Do not edit the content.
E. Run. Execute the commands the Writer gave for tests, lint and type checks. Capture the full output to the run log.
F. Fix loop. If anything fails, redact secrets and send prompts/fix.md with the real output. Apply the fixed files. Re-run. Maximum 3 rounds, then stop and report to the human.
G. Diff check when green. Run git diff --stat and git diff on tests. Stop for the human if: tests were weakened or deleted, files outside the task changed, or dependencies were added.
H. Review. In the Reviewer tab open a NEW chat and send prompts/review.md with the task spec, the code and the task-specific checklist below. Mandatory for tasks 2, 5, 10, 12, 13 and 14; do it for the others when time allows. Save the review. For each high or medium finding, send it to the Writer using prompts/fix.md, apply the fix, re-run all tests, and note anything left unresolved.
I. State. In the Writer chat send prompts/state_update.md. Write the result to docs/PROJECT_STATE.md.
J. Commit. git add and commit with the message "TNN: <task title>".
K. Report to the human, then wait for "go task N+1":
   - What was built (files created or changed)
   - Real test, lint and type-check results
   - Review findings and what was fixed or left open
   - Assumptions the Writer made
   - Decisions or inputs needed from the human

## Rules for chats
- One new Writer chat per task. If a chat gets long and answers drift or repeat, start a new chat with the latest PROJECT_STATE.md.
- Never reuse a Reviewer chat across tasks.

## Task-specific review focus
- T2 (database): every repository function requires clinic_id; no raw cross-clinic query; migrations reversible.
- T3 (jobs): safe under two workers, idempotent, retries bounded.
- T4 (LLM layer): no hardcoded model names; spend cap enforced; usage logged; parameters valid for the provider's current docs.
- T5 (clinic profile): consent defaults to false and is timestamped; secrets stored encrypted, never logged.
- T6 (sources): unapproved chunks can never be returned; licence note required.
- T10 (quality gate): invented statistics and citations rejected; the verifier model is from a different family than the writer; failures held, never published.
- T12 (bridge): HMAC compared in constant time; timestamp and nonce enforced; slug validated; no path traversal; HTML sanitised; request size limited; no hosting passwords stored.
- T13 (publish worker): held posts never publish; redirects followed; retries bounded; failures alert.
- T14 (WhatsApp): webhook signature verified; consent checked before every send; HOLD handling idempotent; no tokens in logs.
- All tasks: errors not swallowed; tests assert real behaviour; no invented library functions or API parameters.

## Tasks that need real credentials
Tasks 7 (DataForSEO), 9 and 10 (model APIs) and 14 (WhatsApp) need real keys for live runs. The human puts them in the local .env. Never paste them anywhere. Tell the human exactly which variables are needed and wait.
