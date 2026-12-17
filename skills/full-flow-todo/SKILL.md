---
name: full-flow-todo
description: Autonomous end-to-end execution workflow after /new for Todo Issues (supports quick, 1, 2, or full modes)
version: 2.0.0
---

# Full Flow — Todo Issues (`/full-flow-todo`)

Advance automatically from phase to phase with a 1–2 sentence status update—do **not** pause for permission unless blocked by a genuine spec contradiction or unresolvable test failure. Fold any mid-flow user steering note into `compiled/status.json` and resume.

## Parameter Modes

- **`quick` (`/full-flow-todo quick`)**: Low-risk fixes, typos, or doc updates. Run **only** [proceed](slashCommand;proceed), commit cleanly on the feature branch, and exit so the orchestrator launches Stage 3 Closeout (`/save-todo` -> `/merge-todo`) in a fresh conversation.
- **`1` or `2`**: Stop cleanly after Phase 1 or Phase 2.
- **Default (`full` / no parameter)**: Execute Phases 1–2 below using isolated subagents, commit all changes cleanly on the feature branch, and exit cleanly so the orchestrator launches **Stage 3: Closeout** in a brand-new conversation.

## Phase 1: Plan Refine (skipped in `quick` mode)

[plan-critic](slashCommand;plan-critic) -> [replan-graph](slashCommand;replan-graph)

## Phase 2: Implementation & Parallel Subagent Quality Wave

1. **Execute waves (`proceed`)**: Run [proceed](slashCommand;proceed).
   - Generate self-contained `<350`-token worker capsules in 1 turn via:
     `python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_wave_capsule.py brief --init-status`
   - Fan out disjoint tasks in parallel via `invoke_subagent(TypeName="self")` (forbidding workers from reading `plan.md`, `graph.json`, `waves.json`, or running full test suites), then land commits + update `status.json` in 1 turn via `ti_wave_capsule.py land --done T1:<sha>`.
2. **Conditional UI Audit**: Run [design-pass](slashCommand;design-pass) **only** if frontend/UI presentation files changed in `git diff main...HEAD`; skip completely for backend, CLI, schema, or infra-only diffs.
3. **Parallel Quality Audit Wave (2 combined `inherit` subagents — skipped in `quick` mode)**:
   Instead of spawning 5 separate review subagents or loading review skills into `main`, fan out **exactly 2 parallel read-only subagents** (`invoke_subagent(TypeName="self", Model="inherit")`) over `git diff main...HEAD`:
   - **Auditor 1 (Correctness & Security)**: [code-critic](slashCommand;code-critic) + [code-security](slashCommand;code-security) — high-confidence bugs, contract regressions, privacy/security flaws.
   - **Auditor 2 (Simplification & Performance)**: [code-simplification](slashCommand;code-simplification) + [code-optimization](slashCommand;code-optimization) *(include [dieter-rams-design](slashCommand;dieter-rams-design) ONLY if UI/frontend files changed in `git diff main...HEAD`)*.
   Each auditor returns **only high-confidence findings** (`<350` tokens, `file:L###` + concrete fix). Deduplicate findings, apply **one** consolidated fix + docstring pass ([code-documentation](slashCommand;code-documentation)), run targeted tests once (`CI=true timeout 60 ...`), and commit (`refactor: apply quality audit fixes`).

## Handoff to Stage 3: Closeout (Separate Orchestrated Conversation)

**Do NOT run Phase 3 (`/verify`, `/save-todo`, `/review`, `/address`, `/merge-todo`) inside Stage 2.**
`WorkflowOrchestrator` automatically launches **Stage 3: Closeout** in a brand-new conversation seeded with the full issue, git/worktree, plan, and Stage 2 summary context as soon as Stage 2 exits cleanly.

To finish Stage 2:
1. Ensure all implementation and quality-audit edits are committed cleanly on the feature branch inside the worktree (`git status --short` clean).
2. Output a concise 5-line handoff summary (changes made, targeted tests run, any caveats for `/verify` or `/save-todo`) and stop immediately.
