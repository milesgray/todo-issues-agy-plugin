---
name: merge-todo
description: Worktree-safe PR Merge Workflow with worktree cleanup and Todo Issues completion hook
---

# PR Merge Workflow (`/merge-todo`)

Todo Issues runs issues inside isolated git worktrees (`<repo>/.worktrees/<issue-slug>`).

> **CRITICAL WORKTREE RULE**: **Never run `git checkout main` or `gh pr merge --delete-branch`** inside a worktree (`main` is already checked out in `$MAIN_REPO`, and deleting the worktree mid-shell breaks subsequent `cwd` commands).

## 1-Turn Atomic Merge, Worktree Cleanup & Post-PR Hook

Run the consolidated worktree merge script in **one** command:

```bash
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_merge_worktree.py \
  --worktree "$(pwd)" \
  --method squash \
  --base main
```
*(Pass `--method merge` or `--method rebase` if required by repo convention, `--pr <number>` if overriding PR lookup, or `--local-only` for offline non-GitHub fast-forward merges in `$MAIN_REPO`.)*

What `ti_merge_worktree.py` executes atomically:
1. Verifies no uncommitted files remain in the issue worktree and `os.chdir(MAIN_REPO)` before cleanup.
2. Merges the PR via HTTP/2-guarded REST (`timeout 15 gh api -X PUT repos/{owner}/{repo}/pulls/{pr}/merge`) and deletes the remote branch (`DELETE repos/{owner}/{repo}/git/refs/heads/{branch}`).
3. Fetches `origin/main` (fast-forwarding `$MAIN_REPO` only when its working tree is clean) and captures `merge_sha`.
4. Removes the issue worktree (`git worktree remove --force`), deletes the merged local branch, prunes stale worktrees, and POSTs `{"project_path": MAIN_REPO, "merge_sha": merge_sha}` to `http://127.0.0.1:54124/api/plugins/todo-issues/hooks/pr-completed`.

Report the returned `pr_number`, `merge_sha`, `worktree_removed`, and `hook_message` from the JSON receipt.
