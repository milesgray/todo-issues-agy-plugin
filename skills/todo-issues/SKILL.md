---
name: todo-issues
description: Create, query, update, and dispatch work items in the Todo Issues plugin (/plugins/todo-issues/)
---

# Todo Issues Gravitron Skill

Track, query, link, and dispatch work items in the local **Todo Issues** plugin (`http://127.0.0.1:54124/plugins/todo-issues/`).

## Token-Efficient CLI Scripts (Prefer Over Raw `curl`)

Never run unbounded `GET /api/plugins/todo-issues/issues?project_path=...` without projection or pagination—it dumps hundreds of full `Issue` records (`400 KB+`) into context. Use the 1-turn Pydantic CLI scripts instead:

- **Compact Queue & Master-Switch Snapshot (`<6 KB`)**:
  ```bash
  python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py queue \
    --project "<abs-repo-path>" [--query "<filter>"]
  ```
- **Validated Create / Split-DAG / Batch Ingest + Reconcile (1 Turn)**:
  ```bash
  python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_ingest.py --file /tmp/ti_payload.json
  ```
  Supports `"mode": "create"` (topologically creates single or split multi-issue DAGs via `POST /issues` and wires `client_ref` → `ISS-xxx` dependencies automatically) and `"mode": "ingest"` (optional `"reconcile_done": ["ISS-012"]` + dedupe-aware `POST /issues/ingest`, auto-enforcing `status: "backlog"` whenever `depends_on` is non-empty).

## REST Endpoints (`http://127.0.0.1:54124/api/plugins/todo-issues`)

- **List Issues (always pass `statuses` & `limit`)**: `GET /issues?project_path=<path>&statuses=ready,backlog&limit=50`
- **Start Issue (`Stage 0 → Stage 1 /new → Fresh Stage 2`)**: `POST /issues/{issue_id}/start` with optional `{"stop_phase": "full" | "quick" | "1" | "2"}` (`409` if blocked or already `done`; `PATCH /issues/{issue_id}` to reopen a `done` issue)
- **Steer / Cancel / Retry**: `POST /issues/{issue_id}/steer` (`{"message": "..."}`), `/cancel`, or `/retry`
- **Dependencies**:
  - `GET /issues/{issue_id}/dependencies`
  - `POST /issues/{issue_id}/dependencies` (`{"depends_on_id": "ISS-003", "source": "manual", "rationale": "..."}` → `409` on cycle)
  - `DELETE /issues/{issue_id}/dependencies/{depends_on_id}`
  - Automatic deterministic feature & prerequisite linking runs on create/ingest (`enrichment.py` parses `Depends on:` lines and shared production `target_files`).

## Pipeline Architecture & Adaptive Stage 2 Swarm Gate

1. **Stage 0 (`VALIDATING`, optional `flash` preflight)**: Read-only check short-circuiting `already_done` or `obsolete` issues.
2. **Stage 1 (`/new`)**: Always single-agent planning inside the issue's git worktree, committing `.agents/plans/<slug>/{plan.md,graph.json,handoff.md}`.
3. **Stage 2 (`fresh_stage2_conversation=true`)**: Launches in a **clean conversation** seeded from `.agents/plans/<slug>/` so Stage 0/1 exploration tokens do not compound:
   - **`use_swarm=true` AND `stop_phase != "quick"` AND compiled tasks `>= min_swarm_tasks` (`4`)**: Dispatches `/swarm` + `full-flow-todo-swarm` with explicit `stop_phase`.
   - **Otherwise (`use_swarm=false`, `quick` mode, or `<= 3` tasks)**: Dispatches `/full-flow-todo [quick|1|2]` using lightweight `invoke_subagent` fan-out.

## Guardrails

- **Never invoke `archify`** unless the user explicitly asks for Archify in this conversation.
- **Honor `sidecar/config.json` master switches** (`ti_context.py` and `ti_ingest.py` enforce `issue_creation_enabled`, `cartographer_enabled`, and `code_improve_enabled` automatically and exit `2` when disabled—stop immediately, do not retry).
