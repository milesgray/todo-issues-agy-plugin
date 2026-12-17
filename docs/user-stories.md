# Todo Issues — Domain User Stories

## US-1: Create and Prioritize Scoped Work Items
**As a** developer using Gravitron,  
**I want** to create structured issues with acceptance criteria, priority, model tier, and `/full-flow` stop phase scoped to my active project,  
**So that** work items are stored durably in local SQLite and ready for deterministic execution.

- **Given** the Todo Issues dashboard at `/plugins/todo-issues/`,
- **When** I submit the "New Issue" modal with title, description, acceptance criteria, priority `high`, model `pro`, and stop phase `2`,
- **Then** the plugin persists a new `ISS-xxx` record in `issues.db`, logs a `created` audit event, and renders the card in the `Ready` column.

---

## US-2: Manual One-Click Two-Stage Dispatch (`/new` → `/full-flow`)
**As a** developer,  
**I want** to start an issue manually and have the plugin automatically chain `/new` and `/full-flow` inside one `agentapi` conversation,  
**So that** feature branch creation, spec extraction, task graph planning, and implementation happen end-to-end without manual copy-pasting.

- **Given** an issue in `ready` or `backlog` status and no other active issue in the target project,
- **When** I click `▶ Start`,
- **Then** Stage 1 launches `agentapi new-conversation` with `/new <issue details>`, transitions the issue to `planning`, waits for `/new` to complete cleanly in `transcript.jsonl`, automatically dispatches `/full-flow [stop_phase]` via `agentapi send-message` into the same conversation (`implementing`), and marks the issue `done` upon completion.

---

## US-3: Fail-Fast Stage Gate on `/new` Errors
**As a** developer,  
**I want** any failure in Stage 1 (`/new`) to abort Stage 2 (`/full-flow`),  
**So that** `/full-flow` never executes against a missing or broken plan.

- **Given** an issue executing Stage 1 (`planning`),
- **When** `agentapi` returns a non-zero exit code or the conversation transcript records a terminal `ERROR` step,
- **Then** the orchestrator aborts immediately without sending `/full-flow`, transitions the issue to `failed`, records the error reason in `last_error`, and frees the project's concurrency slot.

---

## US-4: Toggleable Sequential Auto-Queue
**As a** developer,  
**I want** to toggle an Auto-Queue mode that sequentially picks up the next highest-priority `ready` issue when my project is idle,  
**So that** a batch of queued work items can be processed hands-free one at a time.

- **Given** Auto-Queue is toggled `ON` for the active project and 0 issues are currently in `planning` or `implementing`,
- **When** the sidecar heartbeat fires (or an issue moves to `ready`),
- **Then** the highest-priority (`critical` > `high` > `medium` > `low`, then oldest) auto-queue-eligible `ready` issue is automatically dispatched to Stage 1 (`/new`).

---

## US-5: Live Conversation Steering & Interruption
**As a** developer,  
**I want** to send a steering message directly into a running issue's `agentapi` conversation from the drawer,  
**So that** I can course-correct `/full-flow` mid-execution without cancelling the run.

- **Given** an active issue with an assigned `conversation_id`,
- **When** I submit a steering message in the drawer,
- **Then** `agentapi send-message <conversation_id> <message>` is executed, an audit event `steering_sent` is logged, and the live transcript stream reflects the new turn.

---

## US-6: Redesigned Top Workflow Control Deck & On-Demand Archify Diagram
**As a** developer inspecting an issue in the side panel,  
**I want** a clean, non-collapsing top control deck with input elements that control how the issue is worked (`Model Tier`, `Stop Phase`, `Status`, execution actions, live steering) plus an explicit button to trigger Archify to build a diagram explaining the issue on demand (and never automatically),  
**So that** I can configure and launch issue execution or generate an explanatory architecture/workflow diagram only when I ask for it.

- **Given** a newly created or ingested issue,
- **When** it is saved to `issues.db`,
- **Then** its `diagram_status` is `"none"` and **no** Archify diagram generation is triggered automatically.
- **When** I select the issue and click the **◇ Explain with Archify** button in the top control area of the side panel,
- **Then** `POST /api/plugins/todo-issues/issues/{id}/diagram/generate` dispatches an isolated Archify diagram job on demand, updates the top control bar status badge (`GENERATING…` → `READY`), and lets me view or open the interactive diagram modal with one click.

---

## US-7: Terminal Lock on `done` Issues Against Start, Cancel, or Retry
**As a** developer managing completed issues,  
**I want** issues in `done` status to be locked against starting, cancelling, or retrying unless I manually change their status to something other than `done`,  
**So that** completed tasks are never accidentally re-dispatched or marked cancelled.

- **Given** an issue with `status == "done"`,
- **When** `POST /api/plugins/todo-issues/issues/{id}/start`, `/cancel`, or `/retry` (or the `/action` equivalent) is called,
- **Then** the orchestrator rejects the request with an error explaining that the issue is already `done` and its status must be manually changed before starting or cancelling, and the Web UI hides/disables Start, Cancel, and Retry buttons until the user manually changes the status dropdown (or drags the card) to a non-`done` status.

---

## US-8: Quick Flow Mode (`/full-flow_todo quick`) & Intelligent Scheduler Auto-Selection
**As a** developer running simple tasks like documentation updates or minor fixes,  
**I want** a `quick` option on issues and in `full-flow_todo` that skips all steps other than `proceed` → `save-todo` → `merge-todo`, and I want the automatic scheduler to intelligently select `quick` when starting simple issues,  
**So that** trivial changes and documentation tasks ship rapidly without wasting tokens on multi-pass critique and review steps.

- **Given** an issue configured with `stop_phase == "quick"` (or automatically classified as `quick` by the scheduler when starting),
- **When** Stage 1 (`/new`) completes and transitions to Stage 2,
- **Then** the orchestrator dispatches `/full-flow_todo quick`, which executes only `proceed` → `save-todo` → `merge-todo`.

---

## US-9: Full-Height Kanban Board & Full-Screen Issue Detail Modal
**As a** developer triaging issues on the Todo Issues dashboard,  
**I want** the Kanban columns and List view to fill the full height and width of the viewport down to the bottom dock, and I want an explicit **Details** button on each card and list row that opens the issue details in a large modal taking up most of the screen,  
**So that** I can scan more issues at once without wasted screen space and read long descriptions, workflow controls, and Archify diagrams comfortably in a spacious dialog.

- **Given** the Todo Issues dashboard at `/plugins/todo-issues/` with the bottom telemetry dock collapsed,
- **When** the page loads (or when I expand, resize, or collapse the bottom dock),
- **Then** all 5 Kanban columns (and the List view) span the full viewport width and stretch cleanly down to just above the bottom dock with no premature cutoff.
- **When** I click the **Details** button on any Kanban card or List row (including `done` issues),
- **Then** `#issueDetailModal` opens at near-full-screen dimensions (`min(94vw, 1360px)` × `min(90vh, 920px)`) showing that issue's full details, workflow controls, steering box, and Archify diagram preview, and closes cleanly via the close button, backdrop click, or `Escape` key.

---

## US-10: Pre-`/new` Validity Check for Already-Done or Changed Work
**As a** developer running queued issues against an actively changing codebase,  
**I want** Todo Issues to automatically run a fast read-only validity check before `/new` to determine if the work has already been done or if related code/specs have changed,  
**So that** stale issues are closed or cancelled automatically without wasting tokens or creating unnecessary worktrees, and valid issues affected by recent changes pass updated context into `/new`.

- **Given** an issue in `ready` status and `validity_check_enabled == true`,
- **When** the issue starts (manually or via Auto-Queue),
- **Then** Stage 0 (`RunStage.VALIDATING`) inspects the repository read-only without creating a worktree:
  - If the verdict is `already_done`, the issue is marked `done` and `/new` is never dispatched.
  - If the verdict is `obsolete`, the issue is marked `cancelled` with the rationale in `last_error` and `/new` is never dispatched.
  - If the verdict is `needs_update`, related-change notes are injected into `/new` in the same conversation after provisioning the worktree.
  - If the verdict is `valid`, the worktree is provisioned and `/new` is dispatched in the same conversation.

---

## US-11: Real-Time Per-Issue Token Tracking & Conversation Breakdown
**As a** developer monitoring active and completed issues in Todo Issues,  
**I want** to see live token counts on Kanban cards, List rows, and the Issue Detail modal—including a per-conversation breakdown across main runs, `invoke_subagent` helpers, `/swarm` workers, and Archify diagram jobs,  
**So that** I can track LLM consumption in real time as work progresses without manual log inspection.

- **Given** an issue with one or more `workflow_runs`, spawned subagents, `/swarm` workers, or a `diagram_conversation_id`,
- **When** the sidecar daemon ticks or the Web UI polls `GET /api/plugins/todo-issues/tokens/live` (or I open the Issue Detail modal calling `GET /api/plugins/todo-issues/issues/{id}/tokens`),
- **Then** the tracker incrementally parses only modified transcripts (skipping unchanged files via `mtime`/`size` caching), attributes tokens without double-counting across the conversation tree, and displays live totals and per-conversation breakdowns (`main`, `subagent`, `swarm_worker`, `diagram`).
