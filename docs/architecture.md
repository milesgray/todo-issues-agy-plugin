# Todo Issues — Domain Architecture & State Flow

## 1. Component Topology

```mermaid
flowchart TB
    subgraph Browser["Bespoke Web UI (/plugins/todo-issues/)"]
        TOP["GravitronUI.TopBar"]
        BOARD["Kanban Board & Tabular List View"]
        DRAWER["Issue Detail & Live Steering Drawer"]
        CHAT["GravitronUI.LiveTranscript (/shared/gravitron-ui/)"]
    end

    subgraph Hub["Gravitron Hub Gateway (Port 4123)"]
        API["FastAPI Router (plugins/todo-issues/api.py)"]
        SHARED_TR["Shared Transcript Package & Router (shared/transcript/, hub/router_transcripts.py)"]
        WS["WebSocket Manager (/ws/telemetry/todo-issues)"]
    end

    subgraph Core["Namespaced Core (todo_issues_core/)"]
        REPO["IssueRepository (SQLite WAL: issues.db)"]
        ORCH["WorkflowOrchestrator (/new -> /swarm + /full-flow-todo)"]
        TOKENS["IssueTokenTracker (Transcript Parser + BFS Rollup)"]
    end

    subgraph Sidecar["Autonomous Sidecar (plugins/todo-issues/sidecar/)"]
        DAEMON["TodoIssuesDaemon (gravitron_sdk)"]
        IPC["Unix Domain Socket (ipc.sock)"]
        STATE["state.json & config.json"]
    end

    subgraph Runtime["Antigravity AgentAPI Runtime"]
        CLI["agentapi new-conversation / send-message"]
        BRAIN["brain/<cid>/.system_generated/logs/transcript.jsonl"]
    end

    BOARD <-->|REST JSON| API
    DRAWER <-->|Start / Steer / Cancel / Transcript| API
    WS -.->|Live Reload & Telemetry| BOARD
    API <--> REPO
    API <--> ORCH
    API -->|Newline JSON Command| IPC
    IPC -->|on_ipc_message| DAEMON
    DAEMON -->|every(poll_interval)| ORCH
    DAEMON <--> REPO
    DAEMON --> STATE
    ORCH -->|Subprocess| CLI
    ORCH -->|Tail & Parse| BRAIN
    TOKENS -->|Incremental Stat + Parse| BRAIN
    TOKENS <-->|Per-Conversation & Issue Totals| REPO
    DAEMON -->|tick: sync_active_issues| TOKENS
    API -->|Active/Detail Sync & /tokens/live| TOKENS
```

---

## 2. Four-Stage Workflow State Machine (Stage 0 → Stage 1 → Stage 2 → Stage 3)

```mermaid
stateDiagram-v2
    [*] --> backlog: Created (Backlog)
    [*] --> ready: Created (Ready)
    backlog --> ready: Move to Ready
    ready --> planning: Manual Start or Auto-Queue Pickup (Stage 0: Validity Check, or Stage 1: /new if bypassed)
    planning --> done: Stage 0 Verdict already_done (Short-Circuit)
    planning --> cancelled: Stage 0 Verdict obsolete (Short-Circuit) or User Cancel
    planning --> planning: Stage 0 Verdict valid / needs_update (Provision Worktree -> Send /new)
    planning --> implementing: Stage 1 PLANNER_RESPONSE DONE (Gate Passed -> Send /swarm + /full-flow-todo if use_swarm, else /full-flow)
    planning --> failed: Stage 0 or Stage 1 CLI Error / Step ERROR / Timeout (Abort)
    implementing --> implementing: Stage 2 Clean Exit -> Launch Fresh Stage 3 Closeout Conversation (/verify, /save-todo, /review, /merge-todo)
    implementing --> implementing: Stage 3 Yield With Active Subagents/Tasks (Wait) or Unmet PR/Worktree Gate (Send Stall Reminder)
    implementing --> done: Stage 3 Gate Passed (PR Merged + Worktree Deleted; persists pr_number/pr_url)
    implementing --> failed: Stage 2/3 Step ERROR / Timeout / Completion Gate Exhausted
    implementing --> cancelled: User Cancel
    done --> ready: Explicit User Status Change Only (Start/Cancel/Retry Blocked While Done)
    done --> backlog: Explicit User Status Change Only
    failed --> ready: Retry Issue
    cancelled --> ready: Retry Issue
```

---

## 3. Data Schema (`sidecar/issues.db`)

- **`issues`**:
  - `id` (`TEXT PRIMARY KEY`, e.g., `ISS-001`)
  - `title`, `description`, `acceptance_criteria_json`, `labels_json`
  - `status` (`backlog` | `ready` | `planning` | `implementing` | `done` | `failed` | `cancelled`)
  - `priority` (`critical` | `high` | `medium` | `low`) & `priority_rank` (`0..3`)
  - `project_path`, `model_tier` (`flash_lite` | `flash` | `pro`), `stop_phase` (`full` | `quick` | `1` | `2`)
  - `auto_queue_eligible`, `conversation_id`, `branch_name`, `worktree_path`, `pr_number`, `pr_url`, `current_stage`, `last_error`, `run_count`
  - `diagram_status` (`none` | `pending` | `generating` | `ready` | `failed`), `diagram_type`, `diagram_path`, `diagram_conversation_id`, `diagram_error`, `diagram_updated_at`
  - `input_tokens`, `cache_read_tokens`, `output_tokens`, `total_tokens`, `token_conversation_count`, `token_subagent_count`, `token_step_count`, `tokens_updated_at`
  - `created_at`, `updated_at`, `started_at`, `completed_at`
- **`issue_events`**: Chronological audit log per issue (`created`, `status_changed`, `dispatched_new`, `dispatched_full_flow`, `dispatched_closeout`, `steering_sent`, `completion_reminder_sent`, `completion_gate_failed`, `completed`, `failed`, `cancelled`, `retried`, `diagram_dispatched`, `diagram_ready`, `diagram_failed`).
- **`workflow_runs`**: Execution record per attempt tracking `conversation_id`, `stage`, `status`, `pr_number`, `pr_url`, `last_step_index`, `stage_baseline_step`, `base_commit_sha`, `completion_reminder_count`, and `last_completion_reminder_at`.
- **`issue_conversation_tokens`**: Per-conversation token attribution & file-stat cache keyed by `(issue_id, conversation_id)`, storing `role` (`main` | `subagent` | `swarm_worker` | `diagram`), `agent_name`, `parent_conversation_id`, `model`, `input_tokens`, `cache_read_tokens`, `output_tokens`, `total_tokens`, `step_count`, `file_mtime`, `file_size`, and `updated_at`.
- **On-Demand Archify Diagram Artifacts (`sidecar/diagrams/<issue_id>/`)**: Isolated per-issue folder storing `candidate.json`, `diagram.html`, and finalize receipts without touching target repositories. Diagrams are generated strictly on demand when the user clicks the Archify trigger button in the Issue Detail Drawer top control deck (never automatically on issue creation or batch ingestion).

---

## 4. Real-Time Token Tracking Flow

1. **Transcript Source & Deduplication**: `IssueTokenTracker` reads `transcript_full.jsonl` (falling back to `transcript.jsonl`) from `brain/<cid>/.system_generated/logs/`, extracting `input_tokens`, `cache_read_tokens` (and `cache_creation_input_tokens`), and `output_tokens` from `MODEL` `PLANNER_RESPONSE` records while deduplicating wrapped/replayed steps by `(step_index, created_at)`.
2. **Cycle-Safe BFS Discovery**: Starting from `issue.conversation_id`, all `workflow_runs.conversation_id` values, and `issue.diagram_conversation_id`, `discover_child_conversations()` walks paired `MODEL` `PLANNER_RESPONSE` tool calls (`invoke_subagent`, `swarm` `add`/`status`, `manage_subagents` `list`) and `GENERIC` responses to discover child subagent and swarm worker conversations without double-counting or cycles.
3. **Stat Cache & Incremental Rollup**: Each conversation's `(file_mtime, file_size)` is cached in `issue_conversation_tokens`; unchanged transcripts are skipped on subsequent syncs, and historical cached records are preserved even if a transcript is later removed from disk.
4. **Sync Triggers & Live Polling**: Syncs run automatically in `TodoIssuesDaemon.tick()` (`sync_active_issues`), `WorkflowOrchestrator` (active runs + terminal transitions), `DiagramOrchestrator` (diagram jobs + completion), and API routes (`GET /issues`, `GET /issues/board`, `GET /issues/{id}`, `GET /issues/{id}/tokens`, and `GET /tokens/live` polled by the Web UI).
