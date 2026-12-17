---
name: save-todo
description: Close out a completed task for Todo Issues in 2 guarded turns (test/lint gate, commit, push, open PR).
---

# Task Closeout & Save (`/save-todo`)

Perform a clean, 2-turn closeout for a functionally complete Todo Issues task. Do **not** auto-chain `/review` or `/merge-todo` when invoked standalone (`/full-flow-todo` orchestrates downstream steps explicitly).

## 1. Preflight & Bounded Test/Lint Gate (Turn 1)

Run the consolidated preflight + bounded `CI=true` check runner in **one** command:

```bash
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_closeout_preflight.py inspect \
  --run-checks --timeout 180
```
*(Pass `--test-cmd "<cmd>"` or `--lint-cmd "<cmd>"` when the repo uses a non-standard runner.)*

- If `on_protected_branch` is `true` (`main`/`master`), create and switch to `feature/<slug>` before committing.
- If `forbidden_files` is non-empty (`.env*`, `dist/`, `node_modules/`, `__pycache__/`), clean or `.gitignore` them.
- Fix **only** test/lint failures introduced by this task (no repo-wide lint refactors) and re-run affected checks until green.

## 2. Enduring Docs (Skip If `/verify` Already Reconciled This Diff)

- If `/verify` has **not** already run on this diff, update only directly affected sections of `README.md`, `docs/`, `CHANGELOG.md` (`[Unreleased]`), or `CONTEXT.md` / `docs/adr/`.
- **Never write per-task logs to `AGENTS.md`** (`AGENTS.md` loads into every turn of every future conversation).

## 3. Stage, Commit, Push & Open PR (Turn 2)

1. Write a factual PR body to `/tmp/pr_body_$$.md` (populating `.github/PULL_REQUEST_TEMPLATE.md` headings returned by `inspect` if present; never write `pr_body.md` inside the repository tree).
2. Commit (Conventional Commits: `<type>(<scope>): <imperative summary <=72 chars>`), push, and open the PR via HTTP/2-guarded `gh pr create` in **one** command:

```bash
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_closeout_preflight.py ship \
  --message "<type>(<scope>): <imperative summary>" \
  --body-file /tmp/pr_body_$$.md \
  --cleanup-body-file \
  --base main
```

3. Output a compact closeout summary (`Branch`, `Commit`, `Tests/Lint`, `Docs`, `PR URL`).
