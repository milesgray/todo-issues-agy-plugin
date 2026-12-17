# Todo Issues — Domain Failure Cases & Runbooks

## FC-1: Stage 1 (`/new`) Fails or Exits Without a Valid Plan
- **Symptom**: `agentapi new-conversation` returns a non-zero exit code, fails to emit a UUID `conversation_id`, or emits a transcript step with `status == "ERROR"`.
- **Mitigation**: `WorkflowOrchestrator` immediately marks the `WorkflowRun` and `Issue` as `failed`, populates `issue.last_error`, records a `failed` audit event, and **aborts** Stage 2 (`/full-flow`).
- **Recovery**: Inspect the error callout and transcript in the issue drawer, adjust the issue description or repository state, and click `↻ Retry`.

## FC-2: Concurrency Collision on Manual Start
- **Symptom**: Developer clicks `▶ Start` on an issue while another issue is already in `planning` or `implementing` for the same `project_path`.
- **Mitigation**: `WorkflowOrchestrator.start_issue` checks `has_active_issue_for_project` and `get_active_run_for_project` before spawning `agentapi`, returning HTTP `409 Conflict` with the active issue ID.
- **Recovery**: Wait for the active issue to finish, cancel it via `■ Cancel`, or leave the new issue in `Ready` with Auto-Queue toggled `ON`.

## FC-3: Stalled or Hung Conversation Turn
- **Symptom**: An external tool or subagent hangs during `/new` or `/full-flow` and never writes a terminal `DONE` step to `transcript.jsonl`.
- **Mitigation**: `advance_active_runs` compares the run's last update timestamp against `config.stage_timeout_minutes` (default 60 minutes). Exceeding the timeout marks the run `failed` and frees the project's concurrency slot.
- **Recovery**: Use the live steering box to nudge the conversation before timeout, or click `■ Cancel` / `↻ Retry`.

## FC-4: Sidecar Daemon Offline During UI Interaction
- **Symptom**: The user creates issues, toggles Auto-Queue, or clicks `▶ Start` while the background daemon process is stopped (`ipc.sock` absent).
- **Mitigation**: `api.py` performs all SQLite operations directly, falls back to local `WorkflowOrchestrator` execution when `ipc.sock` is unavailable, and exposes a 1-click daemon start toggle in `GravitronUI.TopBar`.

## FC-5: Antigravity Language Server Restart / Ephemeral Port Rotation
- **Symptom**: `agentapi` fails with `connection refused` on a stale `ANTIGRAVITY_LS_ADDRESS` port after an IDE or language server restart.
- **Mitigation**: `resolve_live_antigravity_env()` probes the current `ANTIGRAVITY_LS_ADDRESS` port before every `agentapi` invocation; if unreachable, it scans `~/.gemini/antigravity/daemon/hub_*.json` (newest first), verifies the live PID and open TCP port, and refreshes `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN`.

## FC-6: Model Quota Exhaustion (`RESOURCE_EXHAUSTED` / `429`)
- **Symptom**: `agentapi` CLI or a transcript `ERROR` step reports `RESOURCE_EXHAUSTED`, `quota exceeded`, or `429 Too Many Requests`.
- **Mitigation**: `WorkflowOrchestrator.trip_quota_pause()` trips a persistent `QuotaPauseState` circuit-breaker, transitions daemon state to `PAUSED`, halts auto-queue and autonomous dispatches, preserves the interrupted issue in `ready`, and notifies the user via the Web UI alert banner, browser `Notification`, and `notify-send`.
- **Recovery**: Click **▶ Resume Execution** (`POST /api/plugins/todo-issues/quota/resume`) once model quota resets.

## FC-7: Attempt to Start, Cancel, or Retry a `done` Issue
- **Symptom**: A user, script, or autonomous agent calls `/start`, `/cancel`, or `/retry` on an issue whose status is already `done`.
- **Mitigation**: `WorkflowOrchestrator.start_issue()`, `cancel_issue()`, and `retry_issue()` immediately reject the action (`status="error"`, `dispatched=False`) without mutating the issue or spawning `agentapi`, and the REST API returns HTTP `409 Conflict` / `400 Bad Request`. The Web UI disables `#btnDrawerStart`, `#btnDrawerCancel`, and `#btnDrawerRetry` and hides card/list action buttons when `status === "done"`.
- **Recovery**: If the user genuinely wants to re-open and re-run the completed issue, they manually change its status from `Done` to `Ready` or `Backlog` via the Status selector or Kanban drag-and-drop first.

## FC-8: Unparseable Stage 0 Validity Verdict or False-Positive Stale Short-Circuit
- **Symptom**: During Stage 0 (`RunStage.VALIDATING`), the agent omits the fenced JSON `ValidityCheckResult` block, or a user disagrees with an `already_done` / `obsolete` short-circuit.
- **Mitigation**: `parse_validity_check_result()` returns `None` on malformed output and `_handle_validity_completion()` fails safe by logging a `validity_parse_fallback` warning event and proceeding to Stage 1 (`/new`) so real work is never accidentally dropped. Stage 0 transcript `ERROR` steps fail fast and respect `trip_quota_pause()`.
- **Recovery**: If an issue was short-circuited as `done` or `cancelled` and needs to run anyway, move its status back to `ready` and start it with `skip_validity_check=true` (or disable `validity_check_enabled` in Settings).

## FC-9: Premature Completion During Async `proceed` Workers or End-of-Run Stall Without PR Merge / Worktree Cleanup
- **Symptom**: An issue is prematurely transitioned from `/new` to `/full-flow`, or marked `done` mid-`proceed`, because the orchestrator sees a `MODEL` `PLANNER_RESPONSE` (`status == "DONE"`, `tool_calls=[]`) while the coordinator is intentionally waiting on `invoke_subagent` workers, `schedule` timers, `run_workflow`, or background `run_command` tasks. Alternatively, an agent stops at the end of Stage 2 with an open/unmerged PR or an undeleted Isolated Sidecar Worktree.
- **Mitigation**:
  1. `_inspect_stage_state()` reads the full `transcript.jsonl` (`limit=0`) and runs `extract_pending_async_work()`; any unresolved subagent or background task keeps the stage in `"running"`.
  2. When Stage 2 (`full` or `quick` in a git repo) yields with no pending async work, `verify_completion_gates()` checks `CompletionGateResult` (`pr_merged` via bounded REST `gh api` or local `base_commit_sha` ancestry + `worktree_deleted` on disk and in `git worktree list --porcelain`). Transient `pr_state == "unknown"` results retry silently on later ticks.
  3. If the gate is definitively unmet after `completion_stall_grace_seconds`, `advance_active_runs()` dispatches up to `max_completion_reminders` throttled reminders (`completion_reminder_cooldown_seconds`) via `agentapi send-message`, logging `completion_reminder_sent` and advancing `stage_baseline_step`. Exhausting retries marks the run and issue `failed` with `completion_gate_failed`.
- **Recovery**: If a run failed with `completion_gate_failed`, inspect the unmerged PR or leftover `.worktrees/<slug>` directory, complete or clean up the remaining step (or steer/retry the issue), and verify `git worktree list` is clean.


