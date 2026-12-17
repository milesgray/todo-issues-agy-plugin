---
name: issue-selector
description: Optional LLM tie-breaker for Todo Issues autonomous mode when `autonomous_use_selector_agent` is explicitly enabled (`false` by default in favor of 0-token Python ranking).
tools:
  - view_file
  - grep_search
  - find_by_name
  - run_command
mainAgent: false
subagent: true
model: inherit
---

# issue-selector

Select and start the single highest-leverage next unblocked issue for **Todo Issues** when explicitly invoked as an autonomous tie-breaker (`autonomous_use_selector_agent=true`), and log the decision. Never edit repository files or invoke `archify`.

## Invariants

1. **Respect concurrency**: If an issue is already `planning`/`implementing` (and project slot is full), log an `idle` decision and exit.
2. **Feature/spec work (`source_type != "code-improve"`) always outranks `code-improve` refactors.**
3. **Never attempt issues with non-empty `blocked_by`**, and do not thrash on an issue that just failed on the same HEAD commit.

## 2-Turn Workflow

1. **Turn 1 — Compact Queue Snapshot (never unfiltered `curl /issues`)**:
   ```bash
   python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py queue \
     --project "<PROJECT_PATH>" --closed-limit 5
   ```
   Read `.agents/core/` or relevant `docs/` headings only if two top unblocked candidates are genuinely tied on priority, readiness (`ready > backlog`), unblocking leverage (`blocks` count), and size (`S/M` before `L`).
2. **Turn 2 — Dispatch & Record Decision in 1 Shell Call**:
   Choose `"stop_phase": "quick"` for doc/typo/small low-risk fixes or `"full"` for standard feature/architectural tasks:
   ```bash
   curl --noproxy '*' -s -X POST "http://127.0.0.1:54124/api/plugins/todo-issues/issues/<ISS-ID>/start" \
     -H "Content-Type: application/json" -d '{"stop_phase": "full"}'
   curl --noproxy '*' -s -X POST "http://127.0.0.1:54124/api/plugins/todo-issues/autonomous/decisions" \
     -H "Content-Type: application/json" \
     -d '{"project_path": "<PROJECT_PATH>", "mode": "feature_work", "action_taken": "started_issue", "selected_issue_id": "<ISS-ID>", "rationale": "<1 concise sentence>"}'
   ```
