# Todo Issues — Domain Failure Cases & Runbooks

## FC-1: Stage 1 (`/new`) Fails or Exits Without a Valid Plan
- **Symptom**: `agentapi new-conversation` (or `send-message` after Stage 0) returns a non-zero exit code, fails to emit a UUID `conversation_id`, or writes a transcript step with `status == "ERROR"`.
- **Mitigation**: `WorkflowOrchestrator` immediately marks the `WorkflowRun` and `Issue` as `failed`, populates `issue.last_error`, records a `failed` audit event, and **aborts** Stage 2 and Stage 3.
- **Recovery**: Inspect the error callout and transcript in `#issueDetailModal`, adjust the issue description or repository state, and click `↻ Retry` (or use `POST /issues/{id}/resume` if resuming an existing session).

## FC-2: Concurrency Collision on Manual Start
- **Symptom**: Developer clicks `▶ Start` on an issue while the project already has `max_concurrent_per_project` active issues (`planning` or `implementing`, default `3` with `use_worktrees=True`).
- **Mitigation**: `WorkflowOrchestrator.start_issue` checks active project run counts against `max_concurrent_per_project` before spawning `agentapi`, returning HTTP `409 Conflict` with active issue details.
- **Recovery**: Wait for an active slot to free, cancel an active issue via `■ Cancel`, or leave the new issue in `Ready` with Auto-Queue toggled `ON`.

## FC-3: Stalled or Hung Conversation Turn
- **Symptom**: An external tool or subagent hangs during Stage 0/1/2/3 and never writes a terminal `DONE` step to `transcript.jsonl`.
- **Mitigation**: `advance_active_runs` compares the run's last update timestamp against `config.stage_timeout_minutes` (default `60` minutes). Exceeding the timeout marks the run `failed` and frees the concurrency slot.
- **Recovery**: Use the live steering box (`POST /issues/{id}/steer`) to nudge the conversation before timeout, or click `■ Cancel` / `↻ Retry` / `Resume`.

## FC-4: Sidecar Daemon Offline During UI Interaction
- **Symptom**: The user creates issues, toggles Auto-Queue, or clicks `▶ Start` while the background daemon process is stopped (`ipc.sock` absent and in-process daemon inactive).
- **Mitigation**: `api.py` performs all SQLite operations directly, falls back to local `WorkflowOrchestrator` execution when `ipc.sock` is unavailable, and exposes `/api/plugins/todo-issues/start` and `/stop` controls in the TopBar.
- **Recovery**: Start the daemon via TopBar or relaunch `sidecars/todo-issues/launch.mjs` (`sidecar/server.py`).

## FC-5: Antigravity Language Server Restart / Ephemeral Port Rotation
- **Symptom**: `agentapi` fails with `connection refused` on a stale `ANTIGRAVITY_LS_ADDRESS` port after an IDE or language server restart.
- **Mitigation**: `resolve_live_antigravity_env()` probes the current `ANTIGRAVITY_LS_ADDRESS` port before every `agentapi` invocation; if unreachable, it scans `~/.gemini/antigravity/daemon/hub_*.json` (newest first), verifies the live PID and open TCP port, and refreshes `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN`.

## FC-6: Model Quota Exhaustion (`RESOURCE_EXHAUSTED` / `429`) or Live Quota Safety Threshold
- **Symptom**: `agentapi` CLI or a transcript `ERROR` step reports `RESOURCE_EXHAUSTED`, `quota exceeded`, or `429 Too Many Requests`—or live remaining account quota drops at or below `QUOTA_STOP_THRESHOLD_PCT` before a stage dispatch.
- **Mitigation**: `WorkflowOrchestrator.trip_quota_pause()` or `pause_all_active_runs_for_low_quota()` trips a persistent `QuotaPauseState` circuit-breaker, transitions daemon state to `PAUSED`, halts auto-queue and autonomous dispatches, returns interrupted issues cleanly to `ready` (`paused_issue_ids`), and alerts the user via the Web UI `QuotaBanner`, browser `Notification`, and `notify-send`.
- **Recovery**: Click **▶ Resume Execution** (`POST /api/plugins/todo-issues/quota/resume`) once model quota resets (inspecting capacity via `GET /quota/estimate`).

## FC-7: Attempt to Start, Cancel, or Retry a `done` Issue
- **Symptom**: A user, script, or autonomous agent calls `/start`, `/cancel`, or `/retry` on an issue whose status is already `done`.
- **Mitigation**: `WorkflowOrchestrator.start_issue()`, `cancel_issue()`, and `retry_issue()` reject the action (`status="error"`, `dispatched=False`) without mutating the issue or spawning `agentapi`, and the REST API returns HTTP `409 Conflict` / `400 Bad Request`. The Web UI disables Start, Cancel, and Retry buttons and hides card/list action buttons when `status === "done"`.
- **Recovery**: Manually change the issue's status from `Done` to `Ready` or `Backlog` via the Status selector or Kanban drag-and-drop first.

## FC-8: Unparseable Stage 0 Validity Verdict or False-Positive Stale Short-Circuit
- **Symptom**: During Stage 0 (`RunStage.VALIDATING`), the agent omits the fenced JSON `ValidityCheckResult` block, or a user disagrees with an `already_done` / `obsolete` short-circuit.
- **Mitigation**: `parse_validity_check_result()` returns `None` on malformed output and `_handle_validity_completion()` fails safe by logging a `validity_parse_fallback` warning event and proceeding to Stage 1 (`/new`) so real work is never accidentally dropped. Stage 0 transcript `ERROR` steps fail fast and respect `trip_quota_pause()`.
- **Recovery**: Move the short-circuited issue back to `ready` and start it with `skip_validity_check=true` (or disable `validity_check_enabled` in Settings).

## FC-9: Premature Completion During Async Workers/Swarm or End-of-Run Stall Without PR Merge / Worktree Cleanup
- **Symptom**: An issue prematurely advances from Stage 1 to Stage 2, from Stage 2 to Stage 3, or marks `done` while waiting on `invoke_subagent` workers, `/swarm` workers, `schedule` timers, `run_workflow`, or background `run_command` tasks—or stops at the end of Stage 3 closeout with an unmerged PR or undeleted git worktree.
- **Mitigation**:
  1. `_inspect_stage_state()` parses the full transcript (`limit=0`) via `extract_pending_async_work()`; any pending subagent, background task, active timer, or non-ambient swarm worker keeps the stage in `"running"`.
  2. When Stage 3 (`full` or `quick` in a git repo) yields with no pending async work, `verify_completion_gates()` checks `CompletionGateResult` (`pr_merged` via bounded REST `gh api` or local `base_commit_sha` ancestry + `worktree_deleted` on disk and in `git worktree list --porcelain`). Transient `pr_state == "unknown"` results retry silently on later ticks.
  3. If the gate is definitively unmet after `completion_stall_grace_seconds`, `advance_active_runs()` dispatches up to `max_completion_reminders` throttled reminders (`completion_reminder_cooldown_seconds`) via `agentapi send-message`, logging `completion_reminder_sent` and advancing `stage_baseline_step`. Exhausting retries marks the run and issue `failed` with `completion_gate_failed`.
- **Recovery**: Inspect the unmerged PR or leftover worktree directory, complete or clean up the remaining step (or steer/resume/retry the issue), and verify `git worktree list` is clean.

## FC-10: Dependency Cycle or Blocked Issue Dispatch
- **Symptom**: Adding a dependency via `POST /issues/{id}/dependencies`, `PATCH /issues/{id}`, or `POST /issues/ingest` creates a cycle (`A -> B -> A`), or a user/auto-queue tries to start an issue with unfinished prerequisites (`blocked_by`).
- **Mitigation**: `IssueRepository.add_dependency()` runs a cycle check and raises `DependencyCycleError` (HTTP `400`/`409`), while `ti_ingest.py` validates DAG edges before ingestion. `start_issue()` and `UNBLOCKED_SQL` block starting any issue whose `depends_on` prerequisites are not yet `done`.
- **Recovery**: Remove or reorder the conflicting edge via `DELETE /issues/{id}/dependencies/{depends_on_id}` (or complete the prerequisite issues first).

## FC-11: Missing Python Dependencies or Unbuilt Web UI on Sidecar Launch
- **Symptom**: `sidecars/todo-issues/launch.mjs` cannot locate a Python interpreter with `fastapi`, `uvicorn`, `pydantic`, and `gravitron_sdk`, or `sidecar/server.py` starts without `web/index.html` built.
- **Mitigation**: When `ANTIGRAVITY_SIDECAR_WEB_PORT` is set and Python deps are missing, `launch.mjs` serves an interactive setup page with `pip install -r requirements.txt` instructions and a `/__launcher/retry` button. When `web/index.html` is absent, `sidecar/server.py` returns HTTP `503` instructing the developer to run `cd web && npm run build`.
- **Recovery**: Install `requirements.txt` into the plugin/data `.venv` (or set `TODO_ISSUES_PYTHON`) and run `cd web && npm install && npm run build`.

## FC-12: Issue `token_budget` Exceeded
- **Symptom**: An active issue's cumulative `total_tokens` meets or exceeds its configured `issue.token_budget`.
- **Mitigation**: `_notify_token_budget_exceeded_once()` in `WorkflowOrchestrator` records a `token_budget_exceeded` audit event and sends a one-time soft-limit notice via `agentapi send-message` into the active conversation urging concise wrap-up—without hard-killing or failing the issue.
- **Recovery**: Steer or adjust `token_budget` (via `PATCH /issues/{id}` or `#issueDetailModal`) if more headroom is desired, or let the current turn wrap up cleanly.
