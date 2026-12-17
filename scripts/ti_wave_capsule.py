#!/usr/bin/env python3
"""
Pre-sliced `<350`-token worker Task Capsule compiler & `workspace:"share"` commit
lander for `full-flow-todo` and `full-flow-todo-swarm`.

Eliminates:
  - `20+` swarm workers or subagents redundantly reading `plan.md`, `graph.json`,
    `waves.json`, `handoff.md`, `CONTEXT.md`, and `docs/` (`600-800` `read_file` calls/issue).
  - Multi-turn manual `git cherry-pick` + `compiled/status.json` JSON editing between waves.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, PLUGIN_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import models as sm  # noqa: E402
from todo_issues_core.workflow import find_latest_plan_dir  # noqa: E402


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_git(cmd: List[str], cwd: str) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git"] + cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=25,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


def _as_str_list(val: object) -> List[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def _extract_handoff_constraints(plan_dir: Path) -> List[str]:
    handoff = plan_dir / "handoff.md"
    if not handoff.is_file():
        return []
    text = handoff.read_text(encoding="utf-8", errors="replace")
    bullets: List[str] = []
    in_constraints = False
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if ln.startswith("## "):
            in_constraints = any(k in ln.lower() for k in ("constraint", "risk", "invariant", "seam"))
            continue
        if in_constraints and ln.startswith(("- ", "* ")):
            bullets.append(ln[2:].strip()[:220])
    if not bullets:
        for raw_ln in text.splitlines():
            ln = raw_ln.strip()
            if ln.startswith(("- ", "* ")) and not ln.lower().startswith(("- **feature**", "- **branch**", "- **plan**")):
                bullets.append(ln[2:].strip()[:220])
    return bullets[:4]


_PENDING_STATUSES = {
    "",
    "pending",
    "not_started",
    "not-started",
    "todo",
    "planned",
    "ready",
    "open",
    "queued",
    "new",
}
_IN_PROGRESS_STATUSES = {"in_progress", "in-progress", "running", "active"}
_DONE_STATUSES = {"done", "completed", "complete", "passed", "merged"}
_FAILED_STATUSES = {"failed", "error", "errored"}
_BLOCKED_STATUSES = {"blocked", "skipped", "cancelled", "canceled"}


def _normalize_task_status(raw: object) -> str:
    val = str(raw or "").strip().lower()
    if val in _DONE_STATUSES:
        return "done"
    if val in _IN_PROGRESS_STATUSES:
        return "in_progress"
    if val in _FAILED_STATUSES:
        return "failed"
    if val in _BLOCKED_STATUSES:
        return "blocked"
    if val in _PENDING_STATUSES:
        return "pending"
    return "pending"


def _load_plan_tasks(plan_dir: Path) -> Tuple[List[sm.PlanTaskRecord], Path]:
    compiled_dir = plan_dir / "compiled"
    status_path = compiled_dir / "status.json"
    graph_path = plan_dir / "graph.json"
    waves_path = compiled_dir / "waves.json"

    by_id: Dict[str, sm.PlanTaskRecord] = {}

    def _ingest_dict(raw: dict) -> None:
        tid = str(raw.get("id") or raw.get("task_id") or "").strip()
        if not tid:
            return
        files = (
            _as_str_list(raw.get("files"))
            or _as_str_list(raw.get("owned_files"))
            or _as_str_list(raw.get("target_files"))
        )
        existing = by_id.get(tid)
        rec = sm.PlanTaskRecord(
            id=tid,
            title=str(raw.get("title") or (existing.title if existing else "") or tid),
            description=str(raw.get("description") or raw.get("summary") or (existing.description if existing else ""))[:500],
            depends_on=_as_str_list(raw.get("depends_on") if "depends_on" in raw else (existing.depends_on if existing else [])),
            status=_normalize_task_status(
                raw.get("status") if "status" in raw else (existing.status if existing else "pending")
            ),
            files=files or (existing.files if existing else []),
            produces=_as_str_list(raw.get("produces")) or (existing.produces if existing else []),
            consumes=_as_str_list(raw.get("consumes")) or (existing.consumes if existing else []),
            commit=raw.get("commit") if "commit" in raw else (existing.commit if existing else None),
            notes=str(raw.get("notes") if "notes" in raw else (existing.notes if existing else "")),
        )
        by_id[tid] = rec

    if graph_path.is_file():
        try:
            g_data = json.loads(graph_path.read_text(encoding="utf-8"))
            if isinstance(g_data, dict):
                nodes = g_data.get("tasks") or g_data.get("nodes") or []
                for n in nodes:
                    if isinstance(n, dict) and not n.get("children"):
                        _ingest_dict(n)
        except Exception:
            pass

    if waves_path.is_file():
        try:
            w_data = json.loads(waves_path.read_text(encoding="utf-8"))
            waves = w_data.get("waves") if isinstance(w_data, dict) else w_data
            if isinstance(waves, list):
                for w in waves:
                    entries = w.get("tasks") if isinstance(w, dict) else w
                    if isinstance(entries, list):
                        for entry in entries:
                            if isinstance(entry, dict):
                                _ingest_dict(entry)
                            elif isinstance(entry, str) and entry.strip() and entry.strip() not in by_id:
                                _ingest_dict({"id": entry.strip()})
        except Exception:
            pass

    if status_path.is_file():
        try:
            s_doc = sm.PlanStatusDocument.model_validate_json(
                status_path.read_text(encoding="utf-8")
            )
            for t in s_doc.tasks:
                _ingest_dict(t.model_dump(mode="json"))
        except Exception:
            pass

    return list(by_id.values()), status_path


def _save_status_doc(status_path: Path, tasks: List[sm.PlanTaskRecord]) -> None:
    status_path.parent.mkdir(parents=True, exist_ok=True)
    doc = sm.PlanStatusDocument(updated=_utc_now_iso(), tasks=tasks)
    status_path.write_text(doc.model_dump_json(indent=2) + "\n", encoding="utf-8")


def _build_worker_brief(
    task: sm.PlanTaskRecord,
    *,
    do_not_touch: List[str],
    upstream_notes: List[str],
    constraints: List[str],
    has_graphify: bool,
) -> Tuple[str, str]:
    if has_graphify:
        disc = 'Use `graphify explain "<Symbol>"` + line-bounded `read_file` only; do NOT read `plan.md`, `graph.json`, `waves.json`, or unrelated `docs/`.'
    else:
        disc = 'Use `rg` / `sigmap ask "<query>" --json` + line-bounded `read_file` only; do NOT read `plan.md`, `graph.json`, `waves.json`, or unrelated `docs/`.'

    lines: List[str] = [f"Task {task.id}: {task.title}"]
    if task.description:
        lines.append(f"Goal: {task.description}")
    if task.files:
        lines.append(f"Owned Files: {', '.join(task.files)}")
    if do_not_touch:
        lines.append(f"Do NOT Touch (sibling wave files): {', '.join(do_not_touch[:10])}")
    if task.produces:
        lines.append(f"Produces: {'; '.join(task.produces[:4])}")
    if task.consumes:
        lines.append(f"Consumes: {'; '.join(task.consumes[:4])}")
    if upstream_notes:
        lines.append(f"Upstream Handoff: {' | '.join(upstream_notes[:3])}")
    if constraints:
        lines.append(f"Key Constraints: {' | '.join(constraints[:3])}")
    lines.append(f"Discovery: {disc}")
    lines.append(
        f"Done Criteria: Write/update seam test -> implement -> run ONLY targeted test file (`CI=true timeout 60 ...`) -> commit owned files (`task {task.id}: <summary>`) -> reply in <200 tokens with `commit=<sha>` and compact notes."
    )
    return disc, "\n".join(lines)


def run_brief(args: argparse.Namespace) -> sm.WaveBriefBundle:
    repo_root = str(Path(args.cwd).resolve())
    plan_dir = Path(args.plan_dir).resolve() if args.plan_dir else find_latest_plan_dir(repo_root)
    if plan_dir is None or not plan_dir.is_dir():
        return sm.WaveBriefBundle(
            status="error",
            message=f"No `.agents/plans/<slug>` directory found under {repo_root}",
        )

    tasks, status_path = _load_plan_tasks(plan_dir)
    if not tasks:
        return sm.WaveBriefBundle(
            status="error",
            plan_dir=str(plan_dir),
            message=f"No tasks found in {plan_dir} (checked status.json, waves.json, graph.json)",
        )

    if args.init_status and not status_path.is_file():
        _save_status_doc(status_path, tasks)

    by_id = {t.id: t for t in tasks}
    done_ids = {t.id for t in tasks if t.status == "done"}
    pending = [t for t in tasks if t.status in ("pending", "in_progress")]

    if not pending and len(done_ids) == len(tasks):
        return sm.WaveBriefBundle(
            status="complete",
            plan_dir=str(plan_dir),
            total_tasks=len(tasks),
            done_tasks=len(done_ids),
            pending_tasks=0,
            recommend_swarm=False,
            message="All tasks in plan are done.",
        )

    ready = [
        t
        for t in tasks
        if t.status == "pending"
        and all((dep not in by_id or dep in done_ids) for dep in t.depends_on)
    ]
    if not ready:
        return sm.WaveBriefBundle(
            status="blocked",
            plan_dir=str(plan_dir),
            total_tasks=len(tasks),
            done_tasks=len(done_ids),
            pending_tasks=len(pending),
            recommend_swarm=False,
            message="No ready pending tasks (remaining tasks are blocked or failed).",
        )

    constraints = _extract_handoff_constraints(plan_dir)
    has_graphify = (Path(repo_root) / "graphify-out" / "graph.json").is_file()

    # Check overlapping owned files across concurrent tasks in this wave
    seen_files: Set[str] = set()
    has_overlap = False
    for t in ready:
        norm = {f.strip() for f in t.files if f.strip()}
        if seen_files & norm:
            has_overlap = True
        seen_files |= norm

    capsules: List[sm.WaveTaskCapsule] = []
    for t in ready:
        sibling_files = sorted(
            {
                f
                for peer in ready
                if peer.id != t.id
                for f in peer.files
                if f not in set(t.files)
            }
        )
        up_notes = [
            f"{dep}: {by_id[dep].notes}"
            for dep in t.depends_on
            if dep in by_id and by_id[dep].notes.strip()
        ]
        disc, brief = _build_worker_brief(
            t,
            do_not_touch=sibling_files,
            upstream_notes=up_notes,
            constraints=constraints,
            has_graphify=has_graphify,
        )
        capsules.append(
            sm.WaveTaskCapsule(
                task_id=t.id,
                title=t.title,
                owned_files=list(t.files),
                do_not_touch_files=sibling_files,
                depends_on=list(t.depends_on),
                upstream_notes=up_notes,
                produces=list(t.produces),
                consumes=list(t.consumes),
                constraints=constraints,
                discovery_hint=disc,
                worker_brief=brief,
            )
        )

    return sm.WaveBriefBundle(
        status="ok",
        plan_dir=str(plan_dir),
        total_tasks=len(tasks),
        done_tasks=len(done_ids),
        pending_tasks=len(pending),
        recommend_swarm=(len(tasks) >= args.min_swarm_tasks),
        has_overlapping_files=has_overlap,
        capsules=capsules,
        message=f"Compiled {len(capsules)} ready task capsule(s) ({len(done_ids)}/{len(tasks)} done)",
    )


def _parse_spec_arg(spec: str) -> Tuple[str, str, str]:
    """Parses `TASK_ID:COMMIT_OR_REASON[:NOTES]`."""
    parts = spec.split(":", 2)
    tid = parts[0].strip()
    second = parts[1].strip() if len(parts) >= 2 else ""
    third = parts[2].strip() if len(parts) >= 3 else ""
    return tid, second, third


def run_land(args: argparse.Namespace) -> sm.WaveLandReceipt:
    repo_root = str(Path(args.cwd).resolve())
    plan_dir = Path(args.plan_dir).resolve() if args.plan_dir else find_latest_plan_dir(repo_root)
    if plan_dir is None or not plan_dir.is_dir():
        return sm.WaveLandReceipt(
            status="error",
            message=f"No `.agents/plans/<slug>` directory found under {repo_root}",
        )

    tasks, status_path = _load_plan_tasks(plan_dir)
    by_id = {t.id: t for t in tasks}
    landed_commits: List[str] = []
    updated_done: List[str] = []
    updated_failed: List[str] = []

    for raw_done in args.done or []:
        tid, commit_sha, notes = _parse_spec_arg(raw_done)
        if commit_sha and not args.no_cherry_pick:
            # Check if commit_sha is already an ancestor of HEAD (e.g. workspace:"inherit")
            rc_anc, _, _ = _run_git(["merge-base", "--is-ancestor", commit_sha, "HEAD"], cwd=repo_root)
            if rc_anc != 0:
                rc_cp, out_cp, err_cp = _run_git(["cherry-pick", commit_sha], cwd=repo_root)
                if rc_cp != 0:
                    _run_git(["cherry-pick", "--abort"], cwd=repo_root)
                    return sm.WaveLandReceipt(
                        status="error",
                        plan_dir=str(plan_dir),
                        landed_commits=landed_commits,
                        status_file=str(status_path),
                        message=f"Failed cherry-picking {commit_sha} for {tid}: {err_cp or out_cp}",
                    )
                landed_commits.append(commit_sha)
        if tid in by_id:
            by_id[tid].status = "done"
            if commit_sha:
                by_id[tid].commit = commit_sha
            if notes:
                by_id[tid].notes = notes
            updated_done.append(tid)

    for raw_fail in args.failed or []:
        tid, reason, _ = _parse_spec_arg(raw_fail)
        if tid in by_id:
            by_id[tid].status = "failed"
            if reason:
                by_id[tid].notes = reason
            updated_failed.append(tid)

    # Mark transitive dependents of failed tasks as `blocked`
    blocked_set = {t.id for t in tasks if t.status in ("failed", "blocked")}
    updated_blocked: List[str] = []
    changed = True
    while changed:
        changed = False
        for t in tasks:
            if t.status == "pending" and any(dep in blocked_set for dep in t.depends_on):
                t.status = "blocked"
                blocked_set.add(t.id)
                updated_blocked.append(t.id)
                changed = True

    _save_status_doc(status_path, tasks)
    return sm.WaveLandReceipt(
        status="ok",
        plan_dir=str(plan_dir),
        landed_commits=landed_commits,
        updated_done=updated_done,
        updated_failed=updated_failed,
        updated_blocked=updated_blocked,
        status_file=str(status_path),
        message=(
            f"Updated {status_path.name}: done={updated_done}, "
            f"cherry_picked={len(landed_commits)}, failed={updated_failed}, blocked={updated_blocked}"
        ),
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-sliced worker Task Capsule compiler & wave commit lander")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_brief = sub.add_parser("brief", help="Emit <350-token worker briefs for the next ready wave")
    p_brief.add_argument("--cwd", default=os.getcwd())
    p_brief.add_argument("--plan-dir", default=None)
    p_brief.add_argument("--min-swarm-tasks", type=int, default=4)
    p_brief.add_argument("--init-status", action="store_true", help="Initialize compiled/status.json if absent")
    p_brief.add_argument("--json", action="store_true")

    p_land = sub.add_parser("land", help="Cherry-pick share-worker commits and update compiled/status.json")
    p_land.add_argument("--cwd", default=os.getcwd())
    p_land.add_argument("--plan-dir", default=None)
    p_land.add_argument("--done", action="append", default=[], help="TASK_ID[:COMMIT_SHA[:NOTES]]")
    p_land.add_argument("--failed", action="append", default=[], help="TASK_ID[:REASON]")
    p_land.add_argument("--no-cherry-pick", action="store_true")

    args = parser.parse_args(argv)
    if args.subcmd == "brief":
        bundle = run_brief(args)
        if args.json or bundle.status != "ok":
            print(bundle.model_dump_json(indent=2))
        else:
            print(
                f"# Ready Wave ({len(bundle.capsules)} task(s) | {bundle.done_tasks}/{bundle.total_tasks} done"
                f" | overlap={bundle.has_overlapping_files} | recommend_swarm={bundle.recommend_swarm})\n"
            )
            for cap in bundle.capsules:
                print(f"--- [{cap.task_id}] ---\n{cap.worker_brief}\n")
        return 0 if bundle.status in ("ok", "complete") else 1

    rec = run_land(args)
    print(rec.model_dump_json(indent=2))
    return 0 if rec.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
