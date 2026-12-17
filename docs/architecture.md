# Todo Issues — Domain Architecture & State Flow

## 1. Component Topology

```mermaid
flowchart TB
    subgraph Browser["React + Vite Web UI (web/src/ -> web/index.html)"]
        TOP["TopBarHost / Gravitron TopBar"]
        BOARD["Header + Kanban / Paginated List View (Board.jsx)"]
        MODAL["IssueDetailModal (#issueDetailModal) + TokenCharts + InlineDiagram"]
        DOCK["Bottom Telemetry Dock (LiveTranscript + Timeline + Runs)"]
    end

    subgraph Server["Sidecar & API Server (sidecar/server.py + api.py)"]
        API["FastAPI Router (/api/plugins/todo-issues/*)"]
        WS["WebSocket Manager (/ws/telemetry/todo-issues, /ws/live-reload)"]
        LAUNCHER["Node Launcher (sidecars/todo-issues/launch.mjs)"]
    end

    subgraph Core["Namespaced Core (todo_issues_core/)"]
        REPO["IssueRepository (SQLite WAL: DATA_DIR/issues.db)"]
        ORCH["WorkflowOrchestrator (Stage 0 -> 1 -> 2 -> 3)"]
        DIAG["DiagramOrchestrator (On-Demand Archify)"]
        ENRICH["Enrichment (Feature & Dependency Inference)"]
        TOKENS["IssueTokenTracker (Incremental Parser + BFS + Analytics)"]
        TRANSCRIPT["Transcript Package (todo_issues_core/transcript/)"]
    end

    subgraph Sidecar["Autonomous Sidecar & Persistent Data (DATA_DIR)"]
        DAEMON["TodoIssuesDaemon (sidecar/daemon.py, gravitron_sdk)"]
        IPC["Unix Domain Socket (DATA_DIR/ipc.sock)"]
        STATE["config.json, state.json, runtime.json, diagrams/"]
    end

    subgraph Runtime["Antigravity AgentAPI & CLI Scripts"]
        CLI["agentapi new-conversation / send-message"]
        SCRIPTS["scripts/ti_*.py (context, ingest, wave_capsule, preflight, merge)"]
        BRAIN["brain/<cid>/.system_generated/logs/transcript_full.jsonl | transcript.jsonl"]
    end

    LAUNCHER -->|Spawns & Supervises| Server
    BOARD <-->|REST JSON| API
    MODAL <-->|Start / Steer / Resume / Cancel / Tokens / Diagram| API
    WS -.->|Tick & Live Reload| BOARD
    API <--> REPO
    API <--> ORCH
    API <--> DIAG
    API -->|Newline JSON Command| IPC
    IPC -->|on_ipc_message| DAEMON
    DAEMON -->|every(poll_interval)| ORCH
    DAEMON -->|tick| DIAG
    DAEMON -->|tick: sync_active_issues| TOKENS
    DAEMON --> STATE
    REPO <--> ENRICH
    ORCH -->|Subprocess| CLI
    ORCH -->|Tail & Parse| TRANSCRIPT
    DIAG -->|Subprocess & Artifacts| CLI
    TRANSCRIPT -->|Read| BRAIN
    TOKENS -->|Stat Cache + Analytics| BRAIN
    TOKENS <-->|Per-Conversation & Issue Totals| REPO
    SCRIPTS <-->|Direct Repo / Runtime API| API
```

- **External `DATA_DIR` Resolution (`todo_issues_core/__init__.py`)**: Persistent runtime state (`issues.db`, `config.json`, `state.json`, `ipc.sock`, `runtime.json`, `diagrams/`, `todo-issues.log`, `todo-issues.pid`) is resolved outside the plugin install tree via `TODO_ISSUES_DATA_DIR` → `ANTIGRAVITY_SIDECAR_DATA_DIR` → `$ANTIGRAVITY_APP_DATA_DIR/sidecar_data/todo-issues` → `~/.gemini/antigravity/sidecar_data/todo-issues` (with one-time legacy migration via `migrate_legacy_data_if_needed()`).
- **Dual Loopback Listeners (`sidecar/server.py`)**: Serves the built SPA and API on `TODO_ISSUES_PORT` (default `54124`, written to `runtime.json` for CLI scripts) and optionally on `ANTIGRAVITY_SIDECAR_WEB_PORT` with `X-Sidecar-Token` enforcement for the Antigravity auxiliary pane.

---

## 2. Four-Stage Workflow State Machine (Stage 0 → Stage 1 → Stage 2 → Stage 3)

```mermaid
stateDiagram-v2
    [*] --> backlog: Created (Backlog or Has Open Dependencies)
    [*] --> ready: Created (Ready & Unblocked)
    backlog --> ready: Move to Ready / Dependencies Done
    ready --> planning: Manual Start or Auto-Queue Pickup (Stage 0: Validity Check, or Stage 1 if skipped)
    planning --> done: Stage 0 Verdict already_done (Short-Circuit)
    planning --> cancelled: Stage 0 Verdict obsolete (Short-Circuit) or User Cancel
    planning --> planning: Stage 0 Verdict valid / needs_update (Provision Worktree -> Send Stage 1 /new)
    planning --> implementing: Stage 1 DONE (Fresh Stage 2 Conv if fresh_stage2_conversation=True; /swarm + /full-flow-todo-swarm if >=min_swarm_tasks & non-quick, else /full-flow-todo)
    planning --> ready: Low Account Quota Pause (pause_all_active_runs_for_low_quota)
    planning --> failed: Stage 0 or Stage 1 CLI Error / Step ERROR / Timeout (Abort)
    implementing --> implementing: Stage 2 Yield With Pending Async/Swarm Work (Wait)
    implementing --> implementing: Stage 2 Clean Exit -> Stage 3 Fresh Closeout Conv (/verify -> /save-todo -> /review -> /address -> /merge-todo)
    implementing --> implementing: Stage 3 Unmet PR/Worktree Gate (Send Throttled Stall Reminder)
    implementing --> done: Stage 3 Gate Passed (PR Merged + Worktree Deleted; persists pr_number/pr_url)
    implementing --> ready: Low Account Quota Pause
    implementing --> failed: Stage 2/3 Step ERROR / Timeout / Completion Gate Exhausted
    implementing --> cancelled: User Cancel
    done --> ready: Explicit User Status Change Only (Start/Cancel/Retry Blocked While Done)
    done --> backlog: Explicit User Status Change Only
    failed --> ready: Retry Issue (or Resume in Existing Conv)
    cancelled --> ready: Retry Issue (or Resume in Existing Conv)
```

---

## 3. Data Schema (`DATA_DIR/issues.db`)

- **`meta`**: Key-value metadata (`next_issue_seq`, quota pause JSON state, `last_seen_spec_hash:<project>`, dependency inference timestamps).
- **`issues`**:
  - Core fields: `id` (`ISS-001`, ...), `title`, `description`, `acceptance_criteria_json`, `status` (`backlog` | `ready` | `planning` | `implementing` | `done` | `failed` | `cancelled`), `priority` (`critical` | `high` | `medium` | `low`), `priority_rank` (`0..3`), `labels_json`, `project_path`, `feature`.
  - Execution config & runtime: `model_tier` (free-form `ModelId`, default `flash`), `stop_phase` (`full` | `quick` | `1` | `2`), `auto_queue_eligible`, `token_budget` (optional integer raw tokens), `conversation_id`, `branch_name`, `worktree_path`, `pr_number`, `pr_url`, `current_stage` (`queued` | `validating` | `new` | `full_flow` | `closeout` | `completed` | `failed` | `cancelled`), `last_error`, `run_count`.
  - Deduplication & provenance: `source_type`, `source_ref`, `source_citation`, `dedupe_key`, `target_files_json`, `fingerprint`, `seen_count`, `last_seen_at`.
  - Diagram state: `diagram_status` (`none` | `pending` | `generating` | `ready` | `failed`), `diagram_type`, `diagram_path`, `diagram_conversation_id`, `diagram_error`, `diagram_updated_at`.
  - Aggregated token counters: `input_tokens`, `cache_read_tokens`, `output_tokens`, `total_tokens`, `token_conversation_count`, `token_subagent_count`, `token_step_count`, `tokens_updated_at`.
  - Timestamps: `created_at`, `updated_at`, `started_at`, `completed_at`.
- **`issue_events`**: Chronological audit log per issue (`created`, `status_changed`, `dispatched_new`, `dispatched_full_flow`, `dispatched_closeout`, `steering_sent`, `resumed`, `token_budget_exceeded`, `completion_reminder_sent`, `completion_gate_failed`, `completed`, `failed`, `cancelled`, `retried`, `diagram_dispatched`, `diagram_ready`, `diagram_failed`, etc.).
- **`workflow_runs`**: Per-attempt execution record tracking `conversation_id`, `stage`, `status`, `worktree_path`, `branch_name`, `base_commit_sha`, `pr_number`, `pr_url`, `last_step_index`, `stage_baseline_step`, `completion_reminder_count`, and `last_completion_reminder_at`.
- **`analyzer_runs`**: Background analyzer runs (`code-improve` | `next-steps-cartographer`) tracking `conversation_id`, `trigger_source`, `status`, and `last_step_index`.
- **`processed_prs`**: Processed merge SHAs per project (`merge_sha`, `pr_number`, `pr_title`, `code_improve_cid`, `cartographer_cid`).
- **`autonomous_decisions`**: Audit log of autonomous scheduler/triage cycles (`mode`, `action_taken`, `selected_issue_id`, `spec_hash`, `rationale`).
- **`issue_dependencies`**: Directed prerequisite DAG (`PRIMARY KEY (issue_id, depends_on_id)`, `CHECK (issue_id != depends_on_id)`, `ON DELETE CASCADE`) storing `source` (`manual` | `declared` | `parsed` | `inferred`) and `rationale`. Hydrated onto `Issue` as `depends_on`, `blocked_by`, `blocks`, and `shared_dependency_peers`.
- **`issue_conversation_tokens`**: Per-conversation token attribution, stat cache, and serialized granular analytics (`PRIMARY KEY (issue_id, conversation_id)`), storing `role` (`main` | `subagent` | `swarm_worker` | `diagram`), `agent_name`, `parent_conversation_id`, `model`, `input_tokens`, `cache_read_tokens`, `output_tokens`, `total_tokens`, `step_count`, `file_mtime`, `file_size`, `updated_at`, and `analytics_json`.
- **On-Demand Archify Diagram Artifacts (`DATA_DIR/diagrams/<issue_id>/`)**: Isolated per-issue folder storing `candidate.json`, `diagram.html`, and finalize receipts without touching target repositories. Diagrams are generated strictly on demand via UI button or `POST /issues/{id}/diagram/generate`.

---

## 4. Real-Time Token Tracking, Granular Analytics & Quota Guardrails

1. **Transcript Source & Deduplication**: `IssueTokenTracker` reads `transcript_full.jsonl` (falling back to `transcript.jsonl`) from `brain/<cid>/.system_generated/logs/`, extracting `input_tokens`, `cache_read_tokens` (including `cache_creation_input_tokens`), and `output_tokens` from `MODEL` `PLANNER_RESPONSE` records while deduplicating replayed steps by `(step_index, created_at)`.
2. **Cycle-Safe BFS Discovery**: Starting from `issue.conversation_id`, all `workflow_runs.conversation_id` values, Stage 1/2/3 conversation IDs recorded in `issue_events`, and `issue.diagram_conversation_id`, `discover_child_conversations()` walks paired `MODEL` `PLANNER_RESPONSE` tool calls (`invoke_subagent`, `swarm` `add`/`status`, `manage_subagents` `list`) and `GENERIC` responses to discover child subagent and swarm worker conversations without double-counting or cycles.
3. **Stat Cache & Granular Analytics (`analytics_json`)**: Each conversation's `(file_mtime, file_size)` and `ConversationAnalytics` payload are cached in `issue_conversation_tokens`; unchanged transcripts are skipped on subsequent syncs and historical records are preserved if a transcript is removed from disk. `GET /issues/{id}/tokens/analytics` returns per-step telemetry (`TokenStepTelemetry`), workflow phase breakdown (`WorkflowPhase`), per-tool cost (`ToolTokenCost`), output-driver attribution (`thinking` | `tool_calls` | `text_response`), and `BottleneckSummary`.
4. **Sync Triggers, Budgets & Quota Guardrails**: Syncs run in `TodoIssuesDaemon.tick()`, `WorkflowOrchestrator`, `DiagramOrchestrator`, and API routes (`GET /issues`, `GET /issues/board`, `GET /issues/{id}`, `GET /issues/{id}/tokens`, `GET /issues/{id}/tokens/analytics`, `GET /tokens/live`). When an issue has `token_budget` set and exceeds it, `_notify_token_budget_exceeded_once()` sends a one-time soft-limit notice to the active conversation without aborting the run. Live account quota is checked via `_check_live_quota_threshold()` before dispatches, with capacity estimation exposed via `GET /quota/estimate` and `GET /issues/{id}/quota-estimate`.
