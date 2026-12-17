# Todo Issues

> An issue tracker for Antigravity that runs on your machine and works through its own queue. It checks whether each issue is still relevant, plans it, implements it, opens a PR, and merges it.

**Version** `0.4.0` · **License** [MIT](LICENSE) · **Repo** [milesgray/todo-issues-agy-plugin](https://github.com/milesgray/todo-issues-agy-plugin)

Todo Issues is an Antigravity plugin. It keeps issues in a local SQLite database and drives each one through a four-stage agent workflow, giving every issue its own git worktree. A PR only counts as finished once it has been merged and its worktree has been removed. After each merge, analyzers suggest follow-up work, and those suggestions are deduplicated before they reach the queue.

---

## How it works

```mermaid
flowchart LR
    R["Ready issue"] --> S0["Stage 0<br/>Validity check<br/>(read-only)"]
    S0 -->|already_done| D["Done"]
    S0 -->|obsolete| C["Cancelled"]
    S0 -->|valid / needs_update| S1["Stage 1<br/>/new<br/>worktree + plan"]
    S1 --> S2["Stage 2<br/>/full-flow-todo<br/>or /swarm"]
    S2 --> S3["Stage 3<br/>Closeout<br/>verify → save → review → merge"]
    S3 -->|PR merged + worktree removed| D
```

| Stage | What happens |
| --- | --- |
| **0 · Validate** | A quick read-only agent turn checks whether the work is already done or no longer relevant. No worktree is created at this stage. |
| **1 · Plan** | `/new` sets up the worktree and branch, then writes the plan to `.agents/plans/<slug>/`. |
| **2 · Implement** | Runs in a new conversation that starts from the plan. Plans with at least 4 tasks use `/swarm` + `/full-flow-todo-swarm`; smaller plans use `/full-flow-todo`. |
| **3 · Closeout** | Runs in another new conversation: `/verify` → `/save-todo` → `/review` → `/address` → `/merge-todo`. The issue becomes `done` only after the PR is merged **and** the worktree is deleted. |

Setting `stop_phase` to `quick` skips the critique and audit steps, so only proceed → save → merge runs. Auto-queue picks `quick` on its own for docs, typo, and trivial issues.

---

## Features

- **Concurrent worktrees.** Runs up to 3 issues per project in parallel by default (configurable from 1 to 16), each in its own git worktree.
- **Hard dependencies.** Supports `depends_on`, `blocked_by`, and `blocks` edges, rejects cycles, and parses `Depends on:` lines. Blocked issues don't start until their dependencies are done.
- **Auto-queue and autonomous mode.** Picks the highest-priority unblocked issue. Can watch spec files and post-PR hooks to generate new work.
- **Live steering.** Lets you send messages to a running conversation, or resume a stopped one.
- **Token tracking.** Counts tokens per issue across main conversations, subagents, swarm workers, and diagram jobs. Breaks usage down by phase, tool, and output type, with an optional soft `token_budget`.
- **Quota protection.** Pauses runs before account quota runs out or when a 429 comes back, and resumes with one click.
- **On-demand Archify diagrams.** Builds architecture or workflow diagrams for an issue, but only when you ask.
- **Configurable workflow.** You can replace any stage command or skill path, choose a discovery tool (`graphify` / `sigmap`), and override individual skills.

---

## Installation

Todo Issues runs as an Antigravity sidecar. `sidecars/todo-issues/launch.mjs` finds a Python interpreter and starts `sidecar/server.py`.

```bash
# Python backend (FastAPI + uvicorn + pydantic + gravitron-sdk)
pip install -r requirements.txt

# Web UI (React + Vite, built into web/index.html)
cd web && npm install && npm run build
```

If the Python dependencies are missing, the sidecar pane shows a setup page with a **Retry** button.

| Endpoint | Default |
| --- | --- |
| Standalone web UI | `http://127.0.0.1:54124` (`TODO_ISSUES_PORT`) |
| REST API | `/api/plugins/todo-issues/*` |
| Antigravity pane | `ANTIGRAVITY_SIDECAR_WEB_PORT` (protected by `X-Sidecar-Token`) |

### Data location

Runtime data lives **outside** the plugin directory, so upgrades and reinstalls don't touch it. That data is `issues.db`, `config.json`, `state.json`, `ipc.sock`, `runtime.json`, `diagrams/`, and logs.

The location is resolved in this order:

1. `TODO_ISSUES_DATA_DIR`
2. `ANTIGRAVITY_SIDECAR_DATA_DIR`
3. `~/.gemini/antigravity/sidecar_data/todo-issues/`

---

## Skills and agents

| Skill / agent | Purpose |
| --- | --- |
| `todo-issues` | Create, query, update, and dispatch issues |
| `new-issue` | Turn a rough idea into a structured issue (or several linked issues) |
| `full-flow-todo` | Stage 2 with a single coordinator (`quick`, `1`, `2`, `full`) |
| `full-flow-todo-swarm` | Stage 2 swarm coordinator protocol for multi-wave plans |
| `save-todo` / `merge-todo` | Stage 3: commit and open the PR, then merge and remove the worktree |
| `code-improve-todo` | Post-PR suggestions for deepening the architecture |
| `next-steps-cartographer-todo` | Post-merge and spec-change planner (skill + agent) |
| `issue-selector` (agent) | Optional LLM tie-breaker for autonomous mode |
| `dependency-mapper` (agent) | Infers conservative prerequisite edges |

The skills use single-turn helper scripts in `scripts/` instead of multi-turn `curl`/git loops: `ti_context.py`, `ti_ingest.py`, `ti_wave_capsule.py`, `ti_closeout_preflight.py`, and `ti_merge_worktree.py`.

---

## Repository layout

```text
plugin.json              Plugin manifest
api.py                   FastAPI router (/api/plugins/todo-issues)
todo_issues_core/        Storage, workflow orchestrator, diagrams, enrichment, tokens, transcripts
sidecar/                 server.py, daemon.py, Pydantic models.py
sidecars/todo-issues/    Antigravity sidecar manifest + Node launcher
scripts/                 Single-turn CLI helpers for skills/agents
skills/  agents/         Antigravity skills and subagent definitions
web/                     React + Vite Mission Control UI
docs/                    Specs: architecture, design decisions, user stories, failure cases
tests/                   Pytest suite
```

---

## Development

```bash
# Backend tests (disabling autoload avoids unrelated global pytest plugins)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 CI=true pytest

# Frontend
cd web
npm run dev     # Vite dev server
npm test        # vitest run
npm run build   # bundle into web/index.html
```

All data models are Pydantic v2, and they live in `sidecar/models.py` and `scripts/models.py`.

---

## Documentation

- [Plugin specification](docs/README.md)
- [Architecture & state flow](docs/architecture.md)
- [Design decisions](docs/design-decisions.md)
- [User stories](docs/user-stories.md)
- [Failure cases & runbooks](docs/failure-cases.md)
