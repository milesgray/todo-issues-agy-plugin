# Todo Issues — Domain User Stories

## US-1: Create and Prioritize Scoped Work Items
**As a** developer using Gravitron,  
**I want** to create structured issues with acceptance criteria, priority, model ID (`model_tier`), `/full-flow-todo` stop phase, optional `token_budget`, and prerequisite dependencies (`depends_on`) scoped to my active project,  
**So that** work items are stored durably in local SQLite (`DATA_DIR/issues.db`) and ready for deterministic execution.

- **Given** the Todo Issues dashboard (`/` or `/plugins/todo-issues/`),
- **When** I submit the "New Issue" modal (`IssueFormModal`) with title, description, acceptance criteria, priority `high`, model `pro`, stop phase `2`, and optional token budget,
- **Then** the plugin persists a new `ISS-xxx` record in `issues.db`, auto-classifies `feature` / infers conservative dependencies (if enabled), logs a `created` audit event, and renders the card in `Ready` (or `Backlog` if blocked).

---

## US-2: Manual One-Click Four-Stage Dispatch (Stage 0 → Stage 1 → Stage 2 → Stage 3)
**As a** developer,  
**I want** to start an issue manually and have the plugin validate it, run `/new`, execute Stage 2 in a clean conversation (using `/swarm` + `/full-flow-todo-swarm` for multi-wave plans when enabled), and launch Stage 3 closeout automatically,  
**So that** validity checking, worktree setup, planning, implementation, PR creation, review, and merge happen end-to-end without manual copy-pasting.

- **Given** an unblocked issue in `ready` or `backlog` status with an available project concurrency slot (`max_concurrent_per_project`, default `3`),
- **When** I click `▶ Start`,
- **Then** Stage 0 runs a read-only validity check (`validating`); if `valid`/`needs_update`, the orchestrator provisions a worktree, runs Stage 1 (`/new`), transitions to Stage 2 in a fresh conversation (`fresh_stage2_conversation=True`) using `/swarm` + `/full-flow-todo-swarm` (if `use_swarm=True`, non-`quick`, and `plan_task_count >= min_swarm_tasks`) or `/full-flow-todo`, and then launches a fresh Stage 3 closeout conversation (`/verify` → `/save-todo` → `/review` → `/address` → `/merge-todo`) before verifying the PR merge & worktree deletion gate to mark the issue `done`.

---

## US-3: Fail-Fast Stage Gate on Stage 0 / Stage 1 Errors
**As a** developer,  
**I want** any failure in Stage 0 (`validating`) or Stage 1 (`/new`) to abort Stage 2 and Stage 3,  
**So that** implementation never executes against a missing or broken plan.

- **Given** an issue executing Stage 0 or Stage 1 (`planning`),
- **When** `agentapi` returns a non-zero exit code or the conversation transcript records a terminal `ERROR` step,
- **Then** the orchestrator aborts immediately without dispatching Stage 2, transitions the issue to `failed`, records the error reason in `last_error`, and frees the project's concurrency slot.

---

## US-4: Toggleable Concurrent Worktree Auto-Queue & Resume
**As a** developer,  
**I want** to toggle an Auto-Queue mode that picks up the highest-priority unblocked `ready` issues up to my project's worktree concurrency limit (`max_concurrent_per_project`), and lets me resume stopped/failed/cancelled issues in their existing conversation,  
**So that** queued work items execute in parallel across isolated worktrees without manual intervention.

- **Given** Auto-Queue is toggled `ON` for the active project and fewer than `max_concurrent_per_project` issues are in `planning` or `implementing`,
- **When** the sidecar heartbeat fires (or an issue moves to `ready` / a prerequisite finishes),
- **Then** the highest-priority (`critical` > `high` > `medium` > `low`, then oldest) unblocked (`UNBLOCKED_SQL`), auto-queue-eligible `ready` issue is automatically dispatched to Stage 0/1.
- **And when** an interrupted, failed, or cancelled issue already has a `conversation_id`,
- **Then** `POST /api/plugins/todo-issues/issues/{id}/resume` resumes execution in that existing conversation.

---

## US-5: Live Conversation Steering & Interruption
**As a** developer,  
**I want** to send a steering message directly into a running issue's `agentapi` conversation from `#issueDetailModal`,  
**So that** I can course-correct execution mid-run without cancelling.

- **Given** an active issue with an assigned `conversation_id`,
- **When** I submit a steering message in `SteeringCard`,
- **Then** `agentapi send-message <conversation_id> <message>` is executed, an audit event `steering_sent` is logged, and the live transcript stream reflects the new turn.

---

## US-6: Top Workflow Control Deck & On-Demand Archify Diagram
**As a** developer inspecting an issue in `#issueDetailModal`,  
**I want** a non-collapsing top control deck (`Model Tier`, `Stop Phase`, `Status`, `Token Budget`, execution actions, live steering) plus an explicit button to trigger Archify to build a diagram explaining the issue on demand (and never automatically),  
**So that** I can configure and launch execution or generate an explanatory architecture/workflow diagram only when I ask for it.

- **Given** a newly created or ingested issue,
- **When** it is saved to `issues.db`,
- **Then** its `diagram_status` is `"none"` and **no** Archify diagram generation is triggered automatically.
- **When** I select the issue and click **◇ Explain with Archify** in the top control deck,
- **Then** `POST /api/plugins/todo-issues/issues/{id}/diagram/generate` dispatches an isolated Archify diagram job on demand into `DATA_DIR/diagrams/<issue_id>/`, updates the status badge (`GENERATING…` → `READY`), and embeds/expands the interactive diagram.

---

## US-7: Terminal Lock on `done` Issues Against Start, Cancel, or Retry
**As a** developer managing completed issues,  
**I want** issues in `done` status to be locked against starting, cancelling, or retrying unless I manually change their status away from `done`,  
**So that** completed tasks are never accidentally re-dispatched or marked cancelled.

- **Given** an issue with `status == "done"`,
- **When** `POST /api/plugins/todo-issues/issues/{id}/start`, `/cancel`, or `/retry` (or `/action`) is called,
- **Then** the orchestrator rejects the request (`409` / `400`), and the Web UI hides/disables Start, Cancel, and Retry controls until the user manually updates status via the dropdown or Kanban drag-and-drop.

---

## US-8: Quick Flow Mode (`/full-flow-todo quick`) & Intelligent Scheduler Auto-Selection
**As a** developer running simple tasks like documentation updates or minor fixes,  
**I want** a `quick` option on issues and in `full-flow-todo` that skips Phase 1 and quality audits to run only `/proceed` (followed by `/save-todo` → `/merge-todo` in Stage 3 closeout), and I want automatic schedulers to select `quick` for simple issues,  
**So that** trivial changes and documentation tasks ship rapidly without wasting tokens.

- **Given** an issue configured with `stop_phase == "quick"` (or automatically classified as `quick` by `infer_optimal_stop_phase()` when starting),
- **When** Stage 1 (`/new`) completes and transitions to Stage 2,
- **Then** the orchestrator dispatches `/full-flow-todo quick`, running only `/proceed`, and Stage 3 Closeout executes `/save-todo` → `/merge-todo`.

---

## US-9: Full-Height Board Layout & Near-Full-Screen Issue Detail Modal
**As a** developer triaging issues on the Todo Issues dashboard,  
**I want** the Kanban columns and paginated List view to fill the viewport height down to the bottom dock, and an explicit **Details** button on each card and list row that opens `#issueDetailModal`,  
**So that** I can scan more issues at once and inspect descriptions, workflow controls, token charts, and Archify diagrams comfortably.

- **Given** the Todo Issues dashboard with the bottom telemetry dock collapsed (`48px`),
- **When** the page loads (or when I expand, resize, or collapse the bottom dock),
- **Then** all 5 Kanban columns (and the List view) span the full viewport width and stretch cleanly down to just above the bottom dock.
- **When** I click **Details** on any Kanban card or List row (including `done` issues),
- **Then** `#issueDetailModal` opens at near-full-screen dimensions (`min(94vw, 1360px)` × `min(90vh, 920px)`) and closes cleanly via close button, backdrop click, or `Escape`.

---

## US-10: Pre-`/new` Validity Check for Already-Done or Changed Work
**As a** developer running queued issues against an actively changing codebase,  
**I want** Todo Issues to automatically run a fast read-only validity check before `/new` to determine if the work is already done or superseded,  
**So that** stale issues close automatically without creating worktrees, while valid issues affected by recent changes pass updated context into `/new`.

- **Given** an issue in `ready` status and `validity_check_enabled == true`,
- **When** the issue starts (manually or via Auto-Queue),
- **Then** Stage 0 (`RunStage.VALIDATING`) inspects the repository read-only without creating a worktree and acts on `already_done`, `obsolete`, `needs_update`, or `valid`.

---

## US-11: Real-Time Token Tracking, Granular Analytics & Soft Token Budgets
**As a** developer monitoring active and completed issues in Todo Issues,  
**I want** live token counts on cards/rows, granular step/phase/tool/output-driver analytics in `#issueDetailModal`, and an optional per-issue `token_budget`,  
**So that** I can diagnose token bottlenecks across main, subagent, swarm, and diagram trees and gently nudge conversations that exceed budget.

- **Given** an issue with one or more conversations (`main`, `subagent`, `swarm_worker`, `diagram`),
- **When** the daemon ticks, the UI polls `GET /api/plugins/todo-issues/tokens/live`, or I inspect the Token Breakdown & Charts calling `GET /api/plugins/todo-issues/issues/{id}/tokens/analytics`,
- **Then** `IssueTokenTracker` incrementally parses modified transcripts (`mtime`/`size` + `analytics_json` cache) and displays live totals, per-conversation rows, and step/phase/tool/driver charts, sending a one-time soft notice if `token_budget` is exceeded.

---

## US-12: Hard Issue Dependencies & Automatic Feature/Prerequisite Linking
**As a** developer or planner creating multi-part work,  
**I want** Todo Issues to enforce hard prerequisite edges (`depends_on`, `blocked_by`, `blocks`) with cycle detection and automatic feature/dependency inference on creation/ingest,  
**So that** dependent tasks never start prematurely out of order.

- **Given** issue `ISS-002` depends on `ISS-001` (via `depends_on`, `Depends on:` description lines, `POST /issues/{id}/dependencies`, or `ti_ingest.py`),
- **When** `ISS-001` is not yet `done`,
- **Then** `ISS-002` displays `blocked_by: ["ISS-001"]` and cannot be started manually or picked up by Auto-Queue until `ISS-001` completes (`done`).

---

## US-13: Modular Workflow Customization & Account Quota Safety Guardrails
**As a** developer using custom Antigravity skills or managing limited model quota,  
**I want** to customize stage commands, skill paths, discovery tools (`graphify`/`sigmap`), and external skill overrides via `WorkflowSettings`, and automatically pause execution before exhausting account quota,  
**So that** Todo Issues adapts to my toolchain and protects active runs from `429` quota failures.

- **Given** the Settings modal (`ConfigModal`) or `PATCH /api/plugins/todo-issues/config`,
- **When** I update `workflow.*` fields (`stage1_command`, `stage2_command`, `stage3_*_command`, `discovery_tool`, `external_skill_overrides`),
- **Then** `WorkflowOrchestrator` builds stage prompts using those configured commands/skills; and when live account quota hits `QUOTA_STOP_THRESHOLD_PCT` (or `429` occurs), active runs pause cleanly in `ready` until resumed via `POST /quota/resume`.
