# Operator Kit: Hydrogen runs Argon (browser) to build the clinic SEO platform

## What this is
Hydrogen (in Antigravity) is the OPERATOR. Argon in a browser tab is the WRITER. A second Argon account in another browser profile is the REVIEWER. Hydrogen moves text between them, writes files, runs tests and reports. Argon writes the application code. The human (Ja) approves each task.

## One-time setup (human, about 30 minutes)
1. Create a new empty project folder and open it in Antigravity. Copy this kit's files into it (AGENTS.md at the root, plus docs/ and prompts/).
2. Export the build plan doc ("Build Plan: Working Version") as Markdown and save it as docs/BUILD_PLAN.md.
3. Run everything inside a dev container or a Python virtual environment. Generated code gets executed on this machine, so do not run it on a machine that holds real secrets or client data.
4. Browser: two separate profiles. Writer profile logged in to Gemini account 1, Reviewer profile logged in to account 2. In both, select Gemini 4 Argon.
5. Do NOT put real API keys in .env yet. Use fake values until a task needs a live call (tasks 7, 9, 14), and then edit .env yourself. Never type keys into the chat.
6. git init, then commit this kit as the first commit.

## First message to give Hydrogen
"Read AGENTS.md and docs/OPERATOR_RUNBOOK.md completely. Then do Step 0 (setup and smoke test) from the runbook and report back. Do not start Task 1 until I say go."

## Then, per task
Say "go task N". Hydrogen runs the loop in the runbook and reports at the end. You review, then say "go task N+1".
