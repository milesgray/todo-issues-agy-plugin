#!/usr/bin/env python3
"""
2-turn closeout preflight & guarded PR publisher for `save-todo`.

Subcommands:
  - `inspect`: Batches branch verification, worktree/$MAIN_REPO detection, active
    issue acceptance criteria lookup, forbidden artifact/secret scan, PR template
    heading extraction, and optional bounded `CI=true timeout 180` test + lint runs
    into 1 turn.
  - `ship`: Stages clean changes, commits, pushes `-u origin <branch>`, creates
    the PR via HTTP/2-guarded `timeout 20 gh pr create`, cleans `/tmp` body files,
    and emits a compact closeout receipt in 1 turn.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, PLUGIN_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import models as sm  # noqa: E402
from todo_issues_core import DB_PATH  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402

_ISS_BRANCH_RE = re.compile(r"\b(iss-\d+)\b", re.IGNORECASE)
_PR_URL_RE = re.compile(r"https?://\S+/pull/(\d+)")
_HEADING_RE = re.compile(r"^(#{1,3}\s+.+)$", re.MULTILINE)
_FORBIDDEN_PARTS = ("node_modules/", "__pycache__/", ".pytest_cache/", "dist/", ".worktrees/")
_PROTECTED_BRANCHES = {"main", "master", "trunk", "production"}


def _run_shell(
    cmd: List[str],
    *,
    cwd: str,
    timeout: int = 30,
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
        return proc.returncode, proc.stdout.rstrip("\r\n"), proc.stderr.rstrip("\r\n")
    except subprocess.TimeoutExpired:
        return 124, "", f"Timed out after {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


def _resolve_repo_roots(cwd: str) -> Tuple[str, str, bool]:
    rc, top, _ = _run_shell(["git", "rev-parse", "--show-toplevel"], cwd=cwd, timeout=5)
    repo_root = str(Path(top).resolve()) if (rc == 0 and top) else str(Path(cwd).resolve())

    rc_wt, wt_out, _ = _run_shell(["git", "worktree", "list", "--porcelain"], cwd=repo_root, timeout=5)
    main_repo = repo_root
    if rc_wt == 0 and wt_out:
        for line in wt_out.splitlines():
            if line.startswith("worktree "):
                main_repo = str(Path(line.split(" ", 1)[1].strip()).resolve())
                break
    return repo_root, main_repo, (repo_root != main_repo)


def _is_forbidden_path(rel_path: str) -> bool:
    norm = rel_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return False
    base = Path(norm).name
    if base == ".env" or (base.startswith(".env.") and not base.endswith((".example", ".sample", ".template"))):
        return True
    if base.endswith((".pyc", ".pyo")) or base == "pr_body.md":
        return True
    padded = f"/{norm}"
    return any(f"/{part}" in padded or norm.startswith(part) for part in _FORBIDDEN_PARTS)


def _detect_commands(repo_root: Path) -> Tuple[List[str], List[str]]:
    tests: List[str] = []
    lints: List[str] = []

    pyproject = repo_root / "pyproject.toml"
    pytest_ini = repo_root / "pytest.ini"
    py_text = pyproject.read_text(encoding="utf-8", errors="replace") if pyproject.is_file() else ""
    if pytest_ini.is_file() or "[tool.pytest" in py_text or (repo_root / "tests").is_dir():
        if shutil.which("pytest"):
            tests.append("pytest -q")
        elif (repo_root / "backend" / "tests").is_dir():
            tests.append("python3 -m pytest backend/tests -q")
    if "[tool.ruff" in py_text or (repo_root / "ruff.toml").is_file():
        if shutil.which("ruff"):
            lints.append("ruff check .")

    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            if "test" in scripts:
                tests.append("npm test -- --watchAll=false")
            if "lint" in scripts:
                lints.append("npm run lint")
            if "typecheck" in scripts:
                lints.append("npm run typecheck")
            elif (repo_root / "tsconfig.json").is_file():
                lints.append("npx tsc --noEmit")
        except Exception:
            pass

    return tests, lints


def run_inspect(args: argparse.Namespace) -> sm.CloseoutInspectReport:
    repo_root, main_repo, is_wt = _resolve_repo_roots(args.cwd)
    _, branch_raw, _ = _run_shell(["git", "branch", "--show-current"], cwd=repo_root, timeout=5)
    branch = branch_raw.strip()
    on_protected = branch in _PROTECTED_BRANCHES

    issue_id = (args.issue or "").strip().upper() or None
    if not issue_id and branch:
        m = _ISS_BRANCH_RE.search(branch)
        if m:
            issue_id = m.group(1).upper()

    issue_title: Optional[str] = None
    criteria: List[str] = []
    if issue_id and Path(args.db).is_file():
        try:
            repo = IssueRepository(Path(args.db))
            iss = repo.get_issue(issue_id)
            if iss:
                issue_title = iss.title
                criteria = list(iss.acceptance_criteria or [])
        except Exception:
            pass

    _, status_out, _ = _run_shell(["git", "status", "--porcelain"], cwd=repo_root, timeout=10)
    changed_files: List[str] = []
    forbidden: List[str] = []
    for raw_ln in (status_out or "").splitlines():
        if len(raw_ln) < 4:
            continue
        rel = raw_ln[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        rel = rel.strip('"')
        changed_files.append(rel)
        if _is_forbidden_path(rel) and rel not in forbidden:
            forbidden.append(rel)
    for env_cand in Path(repo_root).glob(".env*"):
        rel_env = env_cand.name
        if _is_forbidden_path(rel_env) and rel_env not in forbidden:
            forbidden.append(rel_env)

    _, diff_stat, _ = _run_shell(["git", "diff", "--stat", "HEAD"], cwd=repo_root, timeout=10)

    pr_tpl_rel: Optional[str] = None
    pr_headings: List[str] = []
    for cand_rel in (".github/PULL_REQUEST_TEMPLATE.md", "PULL_REQUEST_TEMPLATE.md"):
        tpl = Path(repo_root) / cand_rel
        if tpl.is_file():
            pr_tpl_rel = cand_rel
            txt = tpl.read_text(encoding="utf-8", errors="replace")
            pr_headings = [m.group(1).strip() for m in _HEADING_RE.finditer(txt)]
            break

    det_tests, det_lints = _detect_commands(Path(repo_root))
    check_results: List[sm.CheckRunOutput] = []

    if args.run_checks:
        ci_env = dict(os.environ)
        ci_env["CI"] = "true"
        cmds_to_run: List[Tuple[str, str]] = []
        if args.test_cmd:
            cmds_to_run.append(("test", args.test_cmd))
        else:
            cmds_to_run.extend(("test", c) for c in det_tests[:1])
        if args.lint_cmd:
            cmds_to_run.append(("lint", args.lint_cmd))
        else:
            cmds_to_run.extend(("lint", c) for c in det_lints[:2])

        for kind, cmd_str in cmds_to_run:
            rc, out, err = _run_shell(
                ["bash", "-lc", cmd_str],
                cwd=repo_root,
                timeout=args.timeout,
                env=ci_env,
            )
            combined = "\n".join(x for x in (out, err) if x).strip()
            check_results.append(
                sm.CheckRunOutput(
                    name=kind,
                    command=cmd_str,
                    executed=True,
                    returncode=rc,
                    passed=(rc == 0),
                    output_tail=combined[-1600:],
                )
            )

    has_check_failure = any(not c.passed for c in check_results)
    status = "error" if (on_protected or has_check_failure) else "ok"
    msg_parts: List[str] = []
    if on_protected:
        msg_parts.append(f"Refusing closeout on protected branch '{branch}'")
    if forbidden:
        msg_parts.append(f"Unstage/remove forbidden paths before commit: {forbidden}")
    if has_check_failure:
        msg_parts.append("One or more test/lint checks failed")
    if not msg_parts:
        msg_parts.append("Preflight clean")

    return sm.CloseoutInspectReport(
        status=status,
        repo_root=repo_root,
        main_repo_root=main_repo,
        is_worktree=is_wt,
        branch=branch,
        on_protected_branch=on_protected,
        issue_id=issue_id,
        issue_title=issue_title,
        acceptance_criteria=criteria,
        changed_files=changed_files,
        forbidden_files=forbidden,
        diff_stat=diff_stat[:2000],
        pr_template_path=pr_tpl_rel,
        pr_template_headings=pr_headings,
        detected_test_commands=det_tests,
        detected_lint_commands=det_lints,
        check_results=check_results,
        message="; ".join(msg_parts),
    )


def run_ship(args: argparse.Namespace) -> sm.CloseoutShipReceipt:
    repo_root, _, _ = _resolve_repo_roots(args.cwd)
    _, branch_raw, _ = _run_shell(["git", "branch", "--show-current"], cwd=repo_root, timeout=5)
    branch = branch_raw.strip()
    if not branch or branch in _PROTECTED_BRANCHES:
        return sm.CloseoutShipReceipt(
            status="error",
            branch=branch,
            base_branch=args.base,
            message=f"Cannot ship from protected or detached branch '{branch or 'HEAD'}'",
        )

    commit_msg = (
        Path(args.message_file).read_text(encoding="utf-8").strip()
        if args.message_file
        else (args.message or "").strip()
    )
    if not commit_msg:
        return sm.CloseoutShipReceipt(
            status="error",
            branch=branch,
            base_branch=args.base,
            message="Missing commit message (--message or --message-file)",
        )

    # Stage changes, then explicitly unstage any forbidden files
    _run_shell(["git", "add", "-A"], cwd=repo_root, timeout=15)
    _, staged_out, _ = _run_shell(["git", "diff", "--cached", "--name-only"], cwd=repo_root, timeout=10)
    for rel in (staged_out or "").splitlines():
        if _is_forbidden_path(rel):
            _run_shell(["git", "reset", "HEAD", "--", rel], cwd=repo_root, timeout=5)

    _, remaining_staged, _ = _run_shell(["git", "diff", "--cached", "--name-only"], cwd=repo_root, timeout=10)
    if remaining_staged.strip():
        rc_c, out_c, err_c = _run_shell(
            ["git", "commit", "-m", commit_msg],
            cwd=repo_root,
            timeout=20,
        )
        if rc_c != 0:
            return sm.CloseoutShipReceipt(
                status="error",
                branch=branch,
                base_branch=args.base,
                message=f"git commit failed: {err_c or out_c}",
            )

    _, sha, _ = _run_shell(["git", "rev-parse", "--short", "HEAD"], cwd=repo_root, timeout=5)
    _, subj, _ = _run_shell(["git", "log", "-1", "--format=%s"], cwd=repo_root, timeout=5)

    pushed = False
    if not args.no_push:
        rc_p, out_p, err_p = _run_shell(
            ["git", "push", "-u", "origin", branch],
            cwd=repo_root,
            timeout=45,
        )
        if rc_p != 0:
            return sm.CloseoutShipReceipt(
                status="error",
                branch=branch,
                base_branch=args.base,
                commit_sha=sha,
                commit_subject=subj,
                pushed=False,
                message=f"git push failed: {err_p or out_p}",
            )
        pushed = True

    pr_url: Optional[str] = None
    pr_num: Optional[int] = None
    if not args.no_pr and shutil.which("gh"):
        pr_title = (args.pr_title or subj or commit_msg.splitlines()[0]).strip()
        body_text = (
            Path(args.body_file).read_text(encoding="utf-8")
            if args.body_file
            else (args.body or f"## Summary\n\n{commit_msg}\n")
        )
        gh_env = dict(os.environ)
        gh_env["GODEBUG"] = "http2client=0"
        gh_env["GH_PROMPT_DISABLED"] = "1"
        gh_env["GH_NO_UPDATE_NOTIFIER"] = "1"

        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tmp:
            tmp.write(body_text)
            tmp_body_path = tmp.name

        try:
            rc_pr, out_pr, err_pr = _run_shell(
                [
                    "gh",
                    "pr",
                    "create",
                    "--title",
                    pr_title,
                    "--body-file",
                    tmp_body_path,
                    "--base",
                    args.base,
                ],
                cwd=repo_root,
                timeout=20,
                env=gh_env,
            )
            combined_pr = f"{out_pr}\n{err_pr}"
            m_url = _PR_URL_RE.search(combined_pr)
            if m_url:
                pr_url = m_url.group(0)
                pr_num = int(m_url.group(1))
            elif rc_pr != 0:
                return sm.CloseoutShipReceipt(
                    status="error",
                    branch=branch,
                    base_branch=args.base,
                    commit_sha=sha,
                    commit_subject=subj,
                    pushed=pushed,
                    message=f"gh pr create failed: {err_pr or out_pr}",
                )
        finally:
            try:
                os.unlink(tmp_body_path)
            except OSError:
                pass
            if args.body_file and args.cleanup_body_file:
                try:
                    os.unlink(args.body_file)
                except OSError:
                    pass

    return sm.CloseoutShipReceipt(
        status="ok",
        branch=branch,
        base_branch=args.base,
        commit_sha=sha,
        commit_subject=subj,
        pushed=pushed,
        pr_url=pr_url,
        pr_number=pr_num,
        message=f"Shipped {branch} ({sha})" + (f" -> {pr_url}" if pr_url else ""),
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="2-turn closeout preflight & PR publisher")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_ins = sub.add_parser("inspect", help="1-turn branch, diff, artifact, and bounded test/lint check")
    p_ins.add_argument("--cwd", default=os.getcwd())
    p_ins.add_argument("--issue", default=None, help="Issue ID (e.g. ISS-042)")
    p_ins.add_argument("--db", default=str(DB_PATH))
    p_ins.add_argument("--run-checks", action="store_true", help="Execute bounded CI=true test & lint commands")
    p_ins.add_argument("--test-cmd", default=None, help="Explicit targeted/full test command override")
    p_ins.add_argument("--lint-cmd", default=None, help="Explicit lint/typecheck command override")
    p_ins.add_argument("--timeout", type=int, default=180)

    p_ship = sub.add_parser("ship", help="1-turn stage, commit, push, and HTTP/2-guarded PR create")
    p_ship.add_argument("--cwd", default=os.getcwd())
    p_ship.add_argument("--message", "-m", default=None, help="Conventional Commit message")
    p_ship.add_argument("--message-file", default=None, help="Path to commit message file")
    p_ship.add_argument("--pr-title", default=None)
    p_ship.add_argument("--body", default=None)
    p_ship.add_argument("--body-file", default=None)
    p_ship.add_argument("--cleanup-body-file", action="store_true")
    p_ship.add_argument("--base", default="main")
    p_ship.add_argument("--no-push", action="store_true")
    p_ship.add_argument("--no-pr", action="store_true")

    args = parser.parse_args(argv)
    if args.subcmd == "inspect":
        rep = run_inspect(args)
        print(rep.model_dump_json(indent=2))
        return 0 if rep.status == "ok" else 1

    rec = run_ship(args)
    print(rec.model_dump_json(indent=2))
    return 0 if rec.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
