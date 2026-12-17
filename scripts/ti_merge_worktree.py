#!/usr/bin/env python3
"""
1-turn atomic worktree-safe PR merge, remote/local branch cleanup, worktree
deletion, and Todo Issues post-PR hook notifier (`merge-todo`).

Eliminates:
  - 4-step subshell variable loss (`$MAIN_REPO`, `$WORKTREE_DIR`, `$BRANCH`, `$MERGE_SHA`).
  - `gh pr merge` worktree failures & HTTP/2 hangs (uses guarded `gh api` REST calls).
  - Deleted-worktree `cwd` crashes before `/hooks/pr-completed` fires (switches Python
    `os.chdir(MAIN_REPO)` BEFORE removing `$WORKTREE_DIR`).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, PLUGIN_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import models as sm  # noqa: E402
from todo_issues_core.workflow import parse_github_owner_repo  # noqa: E402

from todo_issues_core import get_runtime_api_base  # noqa: E402

DEFAULT_HOOK_URL = f"{get_runtime_api_base()}/hooks/pr-completed"


def _guarded_gh_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["GODEBUG"] = "http2client=0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GH_NO_UPDATE_NOTIFIER"] = "1"
    return env


def _run_cmd(
    cmd: List[str],
    *,
    cwd: str,
    timeout: int = 20,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"Timed out after {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


def _resolve_worktree_and_main(cwd: str) -> Tuple[str, str]:
    rc, top, _ = _run_cmd(["git", "rev-parse", "--show-toplevel"], cwd=cwd, timeout=5)
    wt_dir = str(Path(top).resolve()) if (rc == 0 and top) else str(Path(cwd).resolve())

    rc_wt, wt_out, _ = _run_cmd(["git", "worktree", "list", "--porcelain"], cwd=wt_dir, timeout=5)
    main_repo = wt_dir
    if rc_wt == 0 and wt_out:
        for line in wt_out.splitlines():
            if line.startswith("worktree "):
                main_repo = str(Path(line.split(" ", 1)[1].strip()).resolve())
                break
    return wt_dir, main_repo


def _resolve_open_pr_number(
    main_repo: str,
    owner: str,
    repo_name: str,
    branch: str,
) -> Optional[int]:
    rc, out, _ = _run_cmd(
        [
            "gh",
            "api",
            f"repos/{owner}/{repo_name}/pulls?head={owner}:{branch}&state=all&per_page=5",
        ],
        cwd=main_repo,
        timeout=15,
        env=_guarded_gh_env(),
    )
    if rc != 0 or not out:
        return None
    try:
        items = json.loads(out)
        if isinstance(items, list) and items:
            for item in items:
                if isinstance(item, dict) and item.get("state") == "open":
                    return int(item["number"])
            if isinstance(items[0], dict) and items[0].get("number"):
                return int(items[0]["number"])
    except Exception:
        pass
    return None


def _notify_post_pr_hook(
    hook_url: str,
    project_path: str,
    merge_sha: str,
    pr_number: Optional[int] = None,
) -> Tuple[bool, str]:
    payload: Dict[str, object] = {"project_path": project_path, "merge_sha": merge_sha}
    if pr_number is not None:
        payload["pr_number"] = pr_number
    req = urllib.request.Request(
        hook_url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                try:
                    data = json.loads(raw)
                    return True, str(data.get("message") or "Post-PR hook notified")
                except Exception:
                    return True, "Post-PR hook notified"
            return False, f"HTTP {resp.status}: {raw[:200]}"
    except Exception as exc:
        return False, f"Hook unreachable (non-fatal): {exc}"


def execute_merge_worktree(args: argparse.Namespace) -> sm.MergeWorktreeReceipt:
    wt_dir, main_repo = _resolve_worktree_and_main(args.worktree)
    _, branch, _ = _run_cmd(
        ["git", "branch", "--show-current"],
        cwd=wt_dir,
        timeout=5,
    )
    branch = (args.branch or branch or "").strip()
    if not branch or branch in {args.base, "master"}:
        return sm.MergeWorktreeReceipt(
            status="error",
            main_repo=main_repo,
            worktree_dir=wt_dir,
            branch=branch,
            base_branch=args.base,
            merge_method=args.method,
            message=f"Refusing to merge protected or empty branch '{branch}'",
        )

    # 1. Ensure worktree has no uncommitted edits before deleting it
    _, dirty_wt, _ = _run_cmd(["git", "status", "--porcelain"], cwd=wt_dir, timeout=10)
    if dirty_wt.strip() and not args.allow_dirty_worktree:
        return sm.MergeWorktreeReceipt(
            status="error",
            main_repo=main_repo,
            worktree_dir=wt_dir,
            branch=branch,
            base_branch=args.base,
            merge_method=args.method,
            message=f"Uncommitted changes remain in worktree {wt_dir}; commit or clean first.",
        )

    # Pin our process cwd to MAIN_REPO before any merge/removal operations
    prev_cwd = None
    try:
        prev_cwd = os.getcwd()
    except OSError:
        prev_cwd = None
    os.chdir(main_repo)
    try:
        return _execute_merge_from_main_repo(args, wt_dir, main_repo, branch)
    finally:
        if prev_cwd and Path(prev_cwd).exists():
            try:
                os.chdir(prev_cwd)
            except OSError:
                pass


def _execute_merge_from_main_repo(
    args: argparse.Namespace,
    wt_dir: str,
    main_repo: str,
    branch: str,
) -> sm.MergeWorktreeReceipt:

    pr_number: Optional[int] = args.pr
    merge_sha = ""
    remote_deleted = False

    if args.local_only:
        # Local fast-forward merge in MAIN_REPO (for offline/non-GitHub repos or tests)
        _, main_dirty, _ = _run_cmd(["git", "status", "--porcelain"], cwd=main_repo, timeout=10)
        real_dirty = [
            ln for ln in (main_dirty or "").splitlines()
            if ln.strip() and not ln[3:].strip().startswith(".worktrees")
        ]
        if real_dirty:
            return sm.MergeWorktreeReceipt(
                status="error",
                main_repo=main_repo,
                worktree_dir=wt_dir,
                branch=branch,
                base_branch=args.base,
                merge_method="local-ff",
                message=f"Primary repo {main_repo} has uncommitted changes; cannot run local merge.",
            )
        rc_m, out_m, err_m = _run_cmd(
            ["git", "merge", "--ff-only", branch],
            cwd=main_repo,
            timeout=20,
        )
        if rc_m != 0:
            return sm.MergeWorktreeReceipt(
                status="error",
                main_repo=main_repo,
                worktree_dir=wt_dir,
                branch=branch,
                base_branch=args.base,
                merge_method="local-ff",
                message=f"Local fast-forward merge failed: {err_m or out_m}",
            )
        _, merge_sha, _ = _run_cmd(["git", "rev-parse", "HEAD"], cwd=main_repo, timeout=5)
    else:
        if not shutil.which("gh"):
            return sm.MergeWorktreeReceipt(
                status="error",
                main_repo=main_repo,
                worktree_dir=wt_dir,
                branch=branch,
                base_branch=args.base,
                merge_method=args.method,
                message="GitHub CLI ('gh') not found; pass --local-only for local merge.",
            )
        rc_rem, remote_url, _ = _run_cmd(
            ["git", "remote", "get-url", "origin"], cwd=main_repo, timeout=5
        )
        parsed = parse_github_owner_repo(remote_url) if rc_rem == 0 else None
        if not parsed:
            return sm.MergeWorktreeReceipt(
                status="error",
                main_repo=main_repo,
                worktree_dir=wt_dir,
                branch=branch,
                base_branch=args.base,
                merge_method=args.method,
                message=f"Could not parse GitHub owner/repo from origin '{remote_url}'",
            )
        owner, repo_name = parsed
        if pr_number is None:
            pr_number = _resolve_open_pr_number(main_repo, owner, repo_name, branch)
        if pr_number is None:
            return sm.MergeWorktreeReceipt(
                status="error",
                main_repo=main_repo,
                worktree_dir=wt_dir,
                branch=branch,
                base_branch=args.base,
                merge_method=args.method,
                message=f"No GitHub PR found for branch '{branch}' in {owner}/{repo_name}",
            )

        gh_env = _guarded_gh_env()
        # Check if already merged before PUT /merge so retries are idempotent
        rc_view, view_out, _ = _run_cmd(
            ["gh", "api", f"repos/{owner}/{repo_name}/pulls/{pr_number}"],
            cwd=main_repo,
            timeout=15,
            env=gh_env,
        )
        already_merged = False
        if rc_view == 0 and view_out:
            try:
                pr_data = json.loads(view_out)
                if pr_data.get("merged"):
                    already_merged = True
                    merge_sha = str(pr_data.get("merge_commit_sha") or "")
            except Exception:
                pass

        if not already_merged:
            rc_put, put_out, put_err = _run_cmd(
                [
                    "gh",
                    "api",
                    "-X",
                    "PUT",
                    f"repos/{owner}/{repo_name}/pulls/{pr_number}/merge",
                    "-f",
                    f"merge_method={args.method}",
                ],
                cwd=main_repo,
                timeout=15,
                env=gh_env,
            )
            if rc_put != 0:
                return sm.MergeWorktreeReceipt(
                    status="error",
                    main_repo=main_repo,
                    worktree_dir=wt_dir,
                    branch=branch,
                    base_branch=args.base,
                    pr_number=pr_number,
                    merge_method=args.method,
                    message=f"GitHub REST merge failed for PR #{pr_number}: {put_err or put_out}",
                )
            try:
                merge_sha = str(json.loads(put_out).get("sha") or "")
            except Exception:
                pass

        # Delete remote feature branch via REST (idempotent if auto-deleted on GitHub)
        rc_del, _, _ = _run_cmd(
            [
                "gh",
                "api",
                "-X",
                "DELETE",
                f"repos/{owner}/{repo_name}/git/refs/heads/{branch}",
            ],
            cwd=main_repo,
            timeout=10,
            env=gh_env,
        )
        remote_deleted = rc_del == 0

        # Sync MAIN_REPO safely (never checkout inside worktree; ff-only pull only if MAIN_REPO is clean)
        _run_cmd(["git", "fetch", "origin", args.base], cwd=main_repo, timeout=20)
        _, main_dirty, _ = _run_cmd(["git", "status", "--porcelain"], cwd=main_repo, timeout=10)
        real_dirty = [
            ln for ln in (main_dirty or "").splitlines()
            if ln.strip() and not ln[3:].strip().startswith(".worktrees")
        ]
        if not real_dirty:
            _run_cmd(["git", "pull", "--ff-only", "origin", args.base], cwd=main_repo, timeout=20)
        if not merge_sha:
            _, merge_sha, _ = _run_cmd(
                ["git", "rev-parse", f"origin/{args.base}"], cwd=main_repo, timeout=5
            )

    # 3. Remove issue worktree (guarded so MAIN_REPO is never removed)
    wt_removed = False
    if wt_dir != main_repo and Path(wt_dir).exists():
        rc_rm, _, _ = _run_cmd(
            ["git", "worktree", "remove", "--force", wt_dir],
            cwd=main_repo,
            timeout=20,
        )
        if rc_rm != 0 and Path(wt_dir).exists():
            shutil.rmtree(wt_dir, ignore_errors=True)
        wt_removed = not Path(wt_dir).exists()
    elif wt_dir != main_repo:
        wt_removed = True

    _run_cmd(["git", "worktree", "prune"], cwd=main_repo, timeout=10)
    rc_br, _, _ = _run_cmd(["git", "branch", "-D", branch], cwd=main_repo, timeout=10)
    local_deleted = rc_br == 0
    _run_cmd(["git", "remote", "prune", "origin"], cwd=main_repo, timeout=15)

    # 4. Notify Todo Issues Post-PR Hook using MAIN_REPO
    hook_ok = False
    hook_msg = "Skipped (--no-hook)"
    if not args.no_hook and merge_sha:
        hook_ok, hook_msg = _notify_post_pr_hook(
            args.hook_url,
            main_repo,
            merge_sha,
            pr_number=pr_number,
        )

    return sm.MergeWorktreeReceipt(
        status="ok",
        main_repo=main_repo,
        worktree_dir=wt_dir,
        branch=branch,
        base_branch=args.base,
        pr_number=pr_number,
        merge_method="local-ff" if args.local_only else args.method,
        merge_sha=merge_sha,
        remote_branch_deleted=remote_deleted,
        worktree_removed=wt_removed,
        local_branch_deleted=local_deleted,
        hook_notified=hook_ok,
        hook_message=hook_msg,
        message=(
            f"Merged {branch} ({merge_sha[:8]})"
            + (f" via PR #{pr_number}" if pr_number else "")
            + ("; worktree removed" if wt_removed else "")
        ),
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="1-turn atomic worktree PR merge & post-PR hook")
    parser.add_argument("--worktree", default=os.getcwd(), help="Issue worktree path (defaults to cwd)")
    parser.add_argument("--branch", default=None, help="Feature branch override")
    parser.add_argument("--pr", type=int, default=None, help="Explicit PR number override")
    parser.add_argument("--method", choices=["squash", "merge", "rebase"], default="squash")
    parser.add_argument("--base", default="main")
    parser.add_argument("--local-only", action="store_true", help="Fast-forward merge locally in MAIN_REPO without GitHub")
    parser.add_argument("--allow-dirty-worktree", action="store_true")
    parser.add_argument("--no-hook", action="store_true", help="Skip POST /hooks/pr-completed")
    parser.add_argument("--hook-url", default=DEFAULT_HOOK_URL)
    args = parser.parse_args(argv)

    rec = execute_merge_worktree(args)
    print(rec.model_dump_json(indent=2))
    return 0 if rec.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
