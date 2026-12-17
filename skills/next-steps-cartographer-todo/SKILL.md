---
name: next-steps-cartographer-todo
description: Post-merge and spec-change planner for Todo Issues
---

# next-steps-cartographer-todo (`/next-steps-cartographer-todo`)

Recompute the shortest meaningful frontier between *what just changed* and *documented intent*, reconcile completed open issues, and ingest **2–5** ranked, deduplicated tasks into Todo Issues. Never modify source code, open PRs, write `TODO.md`, or invoke `archify`.

Follow the canonical execution contract in [`agents/next-steps-cartographer-todo/agent.md`](file://${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/agents/next-steps-cartographer-todo/agent.md):

1. **Turn 1 — Master-Switch Gate & Delta Digest** (never run unbounded `curl /issues` or glob all `/docs/`):
   - Post-PR mode:
     `python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py post-pr --project "<PROJECT_PATH>" --gate cartographer [--sha <SHA>] [--pr <N>]`
   - Spec-change mode:
     `python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py spec-sync --project "<PROJECT_PATH>" --gate cartographer`
   *(If exit code is `2`, master switches disabled creation—stop immediately.)*
2. **Targeted Verification**: Read `.agents/core` (if present), `CONTEXT.md`, and **only** changed spec sections or docs directly touching the merge delta. Verify completion/gaps in the tree via `rg` or `graphify explain` + line-bounded `read_file` (use parallel `flash` subagents returning `<250`-token rows **only** if a full-repo doc audit was explicitly forced).
3. **Final Turn — Atomic Reconcile + Ingest**: Submit `reconcile_done` + `2–5` ranked `items` (`source_type: "next-steps-cartographer"`, real `source_citation`, `target_files`, `dedupe_key: "cartographer:<citation>:<kebab-topic>"`, mechanically checkable `acceptance_criteria`) in 1 call via `python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_ingest.py --file /tmp/cartographer_batch.json`.
