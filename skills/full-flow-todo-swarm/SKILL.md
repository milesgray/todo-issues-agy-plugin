---
name: full-flow-todo-swarm
description: Token-lean Swarm Coordinator protocol for multi-wave Todo Issues execution (Stage 2)
version: 2.0.0
---

# Swarm Execution Protocol (`/full-flow-todo-swarm`)

Act as the **Swarm Coordinator** (`native_swarm`) for multi-wave Stage 2 issues (`>= 4` tasks, non-`quick` mode). Never edit source files inline—delegate waves, audits, and closeout while keeping worker briefs and board chatter minimal.

## 1. Turn 1 Setup & Ambient Worker Policy (Zero Timer Bloat)

- **Name the swarm**: `swarm{action:"title", title:"<issue-id>: <short summary>"}`.
- **Do NOT spawn `monitor` by default**: `WorkflowOrchestrator` already monitors stalls in Python at 0 tokens (an LLM `monitor` burns `1M–2M` tokens polling cron timers). Only add `narrator` if `swarm_narrator` is in `<skills>` and mode is `full`.
- **Compile Wave 1 capsules in 1 turn**:
  ```bash
  python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_wave_capsule.py brief --init-status
  ```
- Spawn Wave 1 workers and end Turn 1 with the `open_board` line so the Swarm UI renders. Use `swarm_wait{since:<seq>}` + `read_board{since:<seq>}` (never poll in a loop).

## 2. Workspace, Model Tiering & Pre-Sliced Task Capsules

- **No redundant repo/plan reading**: Pass each author its `<350`-token `worker_brief` from `ti_wave_capsule.py brief`. Workers **must NOT** read `plan.md`, `graph.json`, `waves.json`, or unrelated `docs/`—they use `graphify explain "<Symbol>"` (if `graphify-out/graph.json` exists) or `rg`/`sigmap` + line-bounded `read_file` on their owned files only.
- **Concurrent authors (`workspace:"share"`)**: Spawn parallel disjoint-file authors with `workspace:"share"`. Each author runs only its targeted test (`CI=true timeout 60 ...`), commits owned files (`task <id>: <summary>`), and posts `@coordinator [done] commit=<sha> <notes>` in `<150` tokens.
- **Atomic Merge-Before-Kill (1 turn per wave)**: Land all finished `workspace:"share"` commits and update `compiled/status.json` BEFORE calling `swarm{action:"kill"}` (which deletes the share workspace):
  ```bash
  python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_wave_capsule.py land \
    --done T1:<sha1> --done T2:<sha2>
  ```
- **Model tiering**: Pin purely mechanical closeout workers (`save-todo`, `merge-todo`) to `model:"gemini-4-hydrogen-low"` (or the lowest available `low`/`flash` tier from `swarm{action:"models"}`); keep wave authors, quality auditors (`critic-security`, `simplify-perf`), and `review` on default/inherit.

## 3. Mode-by-Mode Pipeline

### Quick Mode (`quick`)
Skip Phase 1 and quality audits:
1. [proceed](slashCommand;proceed) (`/proceed`) -> land commits -> kill authors.
2. Post `[done] Phase 2 complete (quick)` with NO `@mention` and stop so `WorkflowOrchestrator` launches Stage 3 Closeout (`/save-todo` -> `/merge-todo`) in a fresh conversation.

### Standard Modes (`1`, `2`, or `full`)
- **Phase 1 — Plan Refine (`workspace:"inherit"`)**:
  1. `plan-critic` (`/plan-critic`, `<400`-token critique).
  2. `replan-graph` (`/replan-graph`).
  *(If mode is `1`, kill Phase 1 workers, post `[done] Phase 1 complete` with NO `@mention`, and stop.)*
- **Phase 2 — Waves & Parallel Read-Only Audit**:
  1. Execute waves via `ti_wave_capsule.py brief` -> parallel `workspace:"share"` authors (`/test`) -> `ti_wave_capsule.py land` -> kill wave authors.
  2. Run `design-pass` (`/design-pass`) **only** if UI/frontend files changed in `git diff main...HEAD`.
  3. Spawn **2 combined read-only audit workers** (`workspace:"inherit"`, default/inherit model, `<350` tokens each over `git diff main...HEAD`):
     - `critic-security`: `/code-critic` + `/code-security`.
     - `simplify-perf`: `/code-simplification` + `/code-optimization` *(include `/dieter-rams-design` ONLY if UI/frontend files changed)*.
     Then run **one** `workspace:"inherit"` fixer to apply deduplicated fixes + docstrings, run targeted tests once, and commit cleanly on the feature branch.
- **Handoff to Stage 3 — Closeout (Separate Orchestrated Conversation)**:
  - **Do NOT run `/verify`, `/save-todo`, `/review`, `/address`, or `/merge-todo` inside the Stage 2 swarm.**
  - Once all Phase 2 commits are landed in the issue worktree and all non-ambient workers are killed, post `[done] <concise summary of changes & tests>` **with NO `@mention`** and stop. `WorkflowOrchestrator` immediately launches **Stage 3: Closeout** in a brand-new conversation seeded with full issue, git/worktree, plan, and Stage 2 context.

## 4. Guardrails & Final Handoff Post

- Never invoke `archify` unless explicitly requested; never run `git checkout main` inside an issue worktree.
- Once all non-ambient workers are killed and all Phase 2 changes are committed cleanly on the feature branch, post one final board message starting with `[done] <concise summary>` **with NO `@mention`**.
