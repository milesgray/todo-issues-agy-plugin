# Todo Issues — Domain Design Decisions

## DD-1: Four-Stage Isolated Workflow (`Stage 0 → Stage 1 → Stage 2 → Stage 3`)
- **Context**: Early iterations ran Stage 1 (`/new`) and Stage 2 (`/full-flow`) inside a single ever-growing conversation, causing planning exploration context and Stage 2 implementation turns to compound into closeout and inflate cached input tokens.
- **Decision**: Structure execution into four explicit stages orchestrated by `WorkflowOrchestrator`:
  - **Stage 0 (`validating`)**: Fast read-only validity check (`ValidityCheckResult`) in `project_path` before creating a worktree.
  - **Stage 1 (`new`)**: Provisions the isolated git worktree, runs `/new` (or `WorkflowSettings.stage1_command`), and writes `.agents/plans/[slug]/`.
  - **Stage 2 (`full_flow`)**: By default (`SidecarConfig.fresh_stage2_conversation = True`), launches a **fresh** Stage 2 conversation seeded from `.agents/plans/[slug]/` so Stage 0/1 exploration tokens do not compound across implementation waves (can be set `False` to send-message into Stage 1's conversation).
  - **Stage 3 (`closeout`)**: When `WorkflowSettings.stage3_enabled = True`, launches a **fresh** Stage 3 closeout conversation seeded with issue, git/worktree, plan, and Stage 2 summary context to execute `/verify` (skipped in `quick`), `/save-todo`, `/review`, `/address`, and `/merge-todo`.
- **Consequences**: Clean context windows for implementation and closeout, lower cumulative token cost, and deterministic fail-fast gates between stages.

## DD-2: Worktree-Isolated Concurrent Project Execution & Dependency Gating
- **Context**: Running `/new` and `/full-flow-todo` directly in the primary repository checkout forced a strict `1`-issue-per-project concurrency limit to prevent branch checkout collisions.
- **Decision**: Default `SidecarConfig.use_worktrees = True` and `max_concurrent_per_project = 3` (configurable `1..16`), isolating each active issue in its own git worktree (`worktree_root` or `.worktrees/<slug>`). Enforce hard prerequisite gating via `issue_dependencies` and `UNBLOCKED_SQL` so blocked issues cannot start manually or via auto-queue until all `depends_on` issues reach `done`. (When `use_worktrees = False`, users can set `max_concurrent_per_project = 1` for single-checkout safety.)
- **Consequences**: Up to 3 independent, unblocked issues in the same repository execute concurrently in isolated worktrees while prerequisite dependencies are strictly respected.

## DD-3: Isolated Module Namespace (`todo_issues_core` + `todo_issues_sidecar_models`)
- **Context**: The Gravitron Hub dynamically mounts `plugins/<slug>/api.py` routers in a shared Python process and inserts each plugin directory into `sys.path`.
- **Decision**: Colocate Pydantic v2 models in `sidecar/models.py` per repository standards, and load them via `importlib.util.spec_from_file_location("todo_issues_sidecar_models", ...)` inside `todo_issues_core/__init__.py`.
- **Consequences**: Eliminates `sys.modules["models"]` collisions with other plugins while keeping `sidecar/models.py` colocated with the daemon.

## DD-4: On-Demand-Only Archify Diagram Pipeline & Disk Reconciliation
- **Context**: Developers need interactive Archify diagrams to inspect an issue's architecture, workflow, or dataflow without burning model quota automatically on issue creation or batch ingestion. Existing diagrams on disk should also link and render automatically.
- **Decision**: Initialize newly created (`POST /issues`) and batch-ingested (`POST /issues/ingest`) issues with `diagram_status = "none"`. Expose **◇ Explain with Archify** / **↻ Rebuild Diagram** and a diagram type selector directly inside the Issue Detail Modal (`SteeringCard.jsx` / `InlineDiagram.jsx`), calling `POST /api/plugins/todo-issues/issues/{id}/diagram/generate` on demand and writing artifacts strictly to `DATA_DIR/diagrams/<issue_id>/` (controlled by `WorkflowSettings.archify_enabled` and `archify_dir`). Whenever an issue is loaded or listed, `DiagramOrchestrator.reconcile_issue_diagram()` checks `DATA_DIR/diagrams/<issue_id>/diagram.html` and reconciles `diagram_status = "ready"` if present.
- **Consequences**: Zero background Archify quota consumption on creation/ingestion, automatic discovery of existing diagram artifacts on disk, and inline + full-screen diagram inspection.

## DD-5: Non-Collapsing Issue Detail Modal Top Control Area
- **Context**: In flex column containers (`overflow-y: auto`), children without `flex-shrink: 0` collapse vertically when long markdown descriptions and acceptance criteria follow them, clipping workflow controls.
- **Decision**: Enforce `flex-shrink: 0` on `.ti-drawer-header` and `.ti-steering-card` (`#actionDrawer`) inside `IssueDetailModal.jsx` so the header, status/model/stop-phase/budget controls, steering input, and Archify controls remain unclipped regardless of description length.
- **Consequences**: Workflow execution controls remain 100% visible and interactive above scrollable transcripts, token analytics charts, inline diagrams, and markdown descriptions.

## DD-6: Terminal Immutability Guard for `done` Issues
- **Context**: Once an issue reaches `done`, accidental clicks or automated calls to start, cancel, or retry could re-run or corrupt a completed feature record.
- **Decision**: Enforce a strict guard in `WorkflowOrchestrator.start_issue`, `cancel_issue`, and `retry_issue` rejecting operations when `issue.status == IssueStatus.DONE` unless the user manually changes status away from `done` via `PATCH /api/plugins/todo-issues/issues/{id}` or the UI Status selector / Kanban drag-and-drop. Mirror this guard in the React UI (`IssueCard.jsx`, `ListView.jsx`, `SteeringCard.jsx`).
- **Consequences**: Completed issues cannot be inadvertently restarted or cancelled; reopening requires an explicit user status change.

## DD-7: Token-Saving `quick` Flow Mode (`/full-flow-todo quick`) & Intelligent Classification
- **Context**: Documentation updates, typos, comments, and minor single-file fixes do not need multi-pass `plan-critic`, `replan-graph`, `design-pass`, or 2-auditor quality waves.
- **Decision**:
  1. Support `FlowStopPhase.QUICK = "quick"` (`Proceed → Save → Merge`) across `WorkflowOrchestrator`, `skills/full-flow-todo/SKILL.md`, and the Web UI.
  2. In `quick` mode, Stage 2 skips Phase 1 and quality audits, runs only `/proceed`, commits cleanly, and exits so Stage 3 Closeout executes `/save-todo` → `/merge-todo` (skipping `/verify` and `/review` in `quick` closeout).
  3. Run `infer_optimal_stop_phase(issue)` in `todo_issues_core/workflow.py` when automatic schedulers pick up issues configured with the default `FULL` stop phase, selecting `QUICK` for docs/typos/trivial tasks (`size:xs`, `size:s`, `docs`, `chore`, `typo`, `trivial`, or doc-only `target_files`).
- **Consequences**: Significant token and latency savings on low-risk tasks, both manually and in auto-queue/autonomous mode.

## DD-8: React + Vite Viewport Layout & Near-Full-Screen Issue Detail Modal
- **Context**: A static 440px side drawer cramped the 5 Kanban columns horizontally, and static HTML/CSS/JS files were hard to maintain as token charts, steering, and inline diagrams grew.
- **Decision**: Build the Web UI as a React + Vite SPA (`web/src/`, bundled to `web/index.html` and `web/dist/` assets) with local `@gravitron-ui` components (`web/src/components/gravitron/`). Use a viewport flex-fill board layout (`Board.jsx`, `KanbanView.jsx`, `ListView.jsx`) whose bottom padding tracks `--ti-dock-height` (`48px` when collapsed), and render `#issueDetailDrawer` inside a near-full-screen modal (`#issueDetailModal`, `IssueDetailModal.jsx`) opened via each card/row's **Details** button while preserving single-click card selection for the bottom dock (`Dock.jsx`).
- **Consequences**: Full-width, full-height Kanban and List views with spacious inspection for descriptions, token analytics charts, transcripts, and Archify diagrams.

## DD-9: Pre-`/new` Validity Check Stage (Stage 0) & Deferred Worktree Provisioning
- **Context**: Queued issues can become stale if another PR already implemented or superseded the work.
- **Decision**: Insert Stage 0 (`RunStage.VALIDATING`, controlled by `SidecarConfig.validity_check_enabled = True`, `validity_check_model`, and `DispatchIssueRequest.skip_validity_check`) before Stage 1 (`/new`). Stage 0 runs read-only in `project_path` before `setup_issue_worktree()` and returns a Pydantic `ValidityCheckResult` (`valid`, `needs_update`, `already_done`, `obsolete`). `already_done` short-circuits to `done`; `obsolete` short-circuits to `cancelled`; `valid` / `needs_update` provision the worktree and dispatch `/new` in the same conversation (injecting `related_changes` for `needs_update`), failing safe to `/new` on unparseable output (`validity_parse_fallback`).
- **Consequences**: Prevents wasted worktrees and tokens on already-finished or obsolete issues while enriching valid runs with recent context.

## DD-10: Async-Aware Transcript Monitoring, Completion Gate, and Stall Reminders
- **Context**: Agents running `/new`, `/full-flow-todo`, or closeout frequently end a turn (`MODEL` `PLANNER_RESPONSE`, `status == "DONE"`, `tool_calls=[]`) while waiting on `<SYSTEM_MESSAGE>` wakeups from `invoke_subagent`, `schedule`, `run_workflow`, or backgrounded `run_command` tasks. Evaluating only recent lines caused premature stage transitions or false `done` markings.
- **Decision**:
  1. **Full-Transcript Async Tracker (`extract_pending_async_work`, `limit=0`)**: Tracks active `invoke_subagent` / `send_message` subagents, background tasks with `task_id`, `schedule` timers (respecting `TimerCondition`), and non-ambient `/swarm` members (`swarm` `add`/`status`/`kill`, `read_board`, `post_message`, `swarm_wait`, excluding ambient `narrator` / `monitor` roles). Any pending async work keeps `_inspect_stage_state()` in `"running"`.
  2. **Stage 2/3 Completion Gate (`CompletionGateResult` & `verify_completion_gates()`)**: For `FULL` and `QUICK` runs in git repositories, requires **both** `pr_merged == True` (via bounded REST `gh api` or local `base_commit_sha` ancestry) and `worktree_deleted == True` (absent on disk and in `git worktree list --porcelain`), tolerating transient `pr_state == "unknown"` API errors.
  3. **Throttled Stall Reminders**: When Stage 3 yields with no pending async work and fails the gate after `completion_stall_grace_seconds` (default `30`), dispatches up to `max_completion_reminders` (default `3`) targeted reminders (`completion_reminder_cooldown_seconds` default `120`) before failing with `completion_gate_failed`.
- **Consequences**: Eliminates premature transitions during parallel waves and guarantees clean PR merges and worktree deletion before `done`.

## DD-11: Thresholded `/swarm` Stage 2 Execution & Zero-Timer Ambient Policy
- **Context**: Spawning a full `/swarm` coordinator + `monitor` cron timers on tiny 1–3 task issues wastes `1M–2M` tokens on coordination overhead.
- **Decision**: Enable `SidecarConfig.use_swarm = True` with `min_swarm_tasks = 4`. `should_use_swarm_for_stage2()` activates `/swarm` + `/full-flow-todo-swarm` only when `use_swarm=True`, `stop_phase != "quick"`, and `count_compiled_plan_tasks() >= min_swarm_tasks`; smaller or `quick` plans run single-coordinator `/full-flow-todo` with `invoke_subagent`. In `/full-flow-todo-swarm`, `monitor` is NOT spawned by default because `WorkflowOrchestrator` already monitors stalls in Python at 0 tokens, and workers use pre-sliced `<350`-token task capsules from `scripts/ti_wave_capsule.py` with `workspace:"share"` authors landed atomically before `swarm kill`.
- **Consequences**: Parallelizes large multi-wave plans while avoiding multi-million-token swarm overhead on small tasks.

## DD-12: Real-Time Token Tracking, Granular Analytics & Soft Token Budgets
- **Context**: Users need both live per-issue token totals and deep diagnostics (which workflow phase, tool, conversation, or output driver consumed tokens) without double-counting or heavy re-parsing.
- **Decision**: Parse `MODEL` `PLANNER_RESPONSE` records from `transcript_full.jsonl` / `transcript.jsonl` via cycle-safe BFS (`main`, `subagent`, `swarm_worker`, `diagram`), caching `(file_mtime, file_size)` and serialized `ConversationAnalytics` (`analytics_json`) in `issue_conversation_tokens`. Expose `GET /issues/{id}/tokens/analytics` (`IssueTokenAnalyticsResponse`) rendered by `TokenBreakdown.jsx` / `TokenCharts.jsx`. Support optional per-issue `token_budget` (`1M..64M` presets or raw integer) that triggers a one-time soft-limit notice (`token_budget_exceeded`) to the active conversation without aborting work.
- **Consequences**: Fast live polling, rich bottleneck attribution, and non-destructive budget visibility.

## DD-13: External Persistent `DATA_DIR` & Unified Sidecar Server
- **Context**: Storing `issues.db`, `config.json`, and `diagrams/` inside the plugin install directory risked data loss on plugin upgrades/reinstalls, and running the web UI required the full Gravitron Hub even in standalone Antigravity sidecar mode.
- **Decision**: Resolve `DATA_DIR` outside the plugin directory (`TODO_ISSUES_DATA_DIR` → `ANTIGRAVITY_SIDECAR_DATA_DIR` → `~/.gemini/antigravity/sidecar_data/todo-issues/`) with automatic one-time legacy migration. Package a unified Node launcher (`sidecars/todo-issues/launch.mjs`) and FastAPI + `uvicorn` + `TodoIssuesDaemon` server (`sidecar/server.py`) supporting dual loopback listeners (`ANTIGRAVITY_SIDECAR_WEB_PORT` with `X-Sidecar-Token` + standalone `TODO_ISSUES_PORT` default `54124`, persisted in `DATA_DIR/runtime.json`).
- **Consequences**: Safe plugin upgrades without data loss, resilient sidecar supervision, and seamless standalone browser or Antigravity auxiliary pane hosting.

## DD-14: Hard Issue Dependencies & Automatic Feature/Prerequisite Enrichment
- **Context**: Autonomous and batch-ingested issues often have strict prerequisite ordering (`A depends_on B`) that priority/FIFO ranking alone cannot enforce.
- **Decision**: Add `issue_dependencies` with cycle detection (`DependencyCycleError`), `UNBLOCKED_SQL` filtering, `Depends on:` line parsing (`parse_dependency_refs`), automatic feature classification and conservative prerequisite inference on creation/ingest (`todo_issues_core/enrichment.py`), and an optional `dependency-mapper` agent (`agents/dependency-mapper/agent.md`, `auto_infer_dependencies_enabled`).
- **Consequences**: Dependent issues remain safely gated until prerequisites are `done`, with full cycle protection and UI/API visibility (`depends_on`, `blocked_by`, `blocks`, `shared_dependency_peers`).

## DD-15: Modular `WorkflowSettings` & 1-Turn Token-Efficiency CLI Scripts
- **Context**: Hardcoding slash commands prevented users from swapping external skills (`/plan`, `/verify`, `/review`, `graphify`/`sigmap`), while multi-turn `curl`/shell loops in skills burned context tokens and caused quoting errors.
- **Decision**: Extract `WorkflowSettings` onto `SidecarConfig` (`stage1_enabled`, `stage1_command`, `stage2_command`, `stage3_enabled`, `stage3_*_command`, `discovery_tool`, `archify_enabled`, `external_skill_overrides`), and provide Pydantic-validated 1-turn CLI helpers in `scripts/` (`ti_context.py`, `ti_ingest.py`, `ti_wave_capsule.py`, `ti_closeout_preflight.py`, `ti_merge_worktree.py`).
- **Consequences**: Pluggable workflow customization per installation and dramatically lower skill/agent token usage.
