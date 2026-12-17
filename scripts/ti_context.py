#!/usr/bin/env python3
"""
1-turn projected queue, master-switch gate, post-PR delta, spec-sync delta, and
codebase discovery digest for Todo Issues skills and agents.

Replaces unbounded `curl /api/plugins/todo-issues/issues?project_path=...` (which
dumps 300+ full Issue JSON objects into the LLM cached prefix) and 6-12 separate
git/gh/glob turns with a single <2.5k-token structured digest.

Exit codes:
  0 - Digest generated successfully
  2 - Blocked by sidecar/config.json master switch (stop immediately, do not retry)
  1 - Invalid arguments or missing project path
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, PLUGIN_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import models as sm  # noqa: E402
from todo_issues_core import CONFIG_FILE, DB_PATH, load_sidecar_config, models as cm  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.workflow import parse_github_owner_repo, resolve_sigmap_binary  # noqa: E402

_HEADING_RE = re.compile(r"^(#{1,3}\s+.+)$", re.MULTILINE)
_TODO_MARKER_RE = re.compile(r"^\+(?!\+\+).*\b(TODO|FIXME|XXX|HACK)\b.*$")


def _guarded_gh_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["GODEBUG"] = "http2client=0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GH_NO_UPDATE_NOTIFIER"] = "1"
    return env


def _run_cmd(
    cmd: List[str],
    *,
    cwd: Optional[str] = None,
    timeout: int = 15,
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
    except Exception as exc:
        return 1, "", str(exc)


def check_master_switches(
    gate: sm.GateMode,
    *,
    config_path: Path = CONFIG_FILE,
) -> sm.MasterSwitchStatus:
    cfg = load_sidecar_config(config_path)
    allowed = True
    reason: Optional[str] = None
    if gate in (sm.GateMode.CREATE, sm.GateMode.CARTOGRAPHER, sm.GateMode.CODE_IMPROVE):
        if not cfg.issue_creation_enabled:
            allowed = False
            reason = "issue_creation_enabled is false in sidecar/config.json"
        elif gate == sm.GateMode.CARTOGRAPHER and not cfg.cartographer_enabled:
            allowed = False
            reason = "cartographer_enabled is false in sidecar/config.json"
        elif gate == sm.GateMode.CODE_IMPROVE and not cfg.code_improve_enabled:
            allowed = False
            reason = "code_improve_enabled is false in sidecar/config.json"
    return sm.MasterSwitchStatus(
        issue_creation_enabled=cfg.issue_creation_enabled,
        cartographer_enabled=cfg.cartographer_enabled,
        code_improve_enabled=cfg.code_improve_enabled,
        use_swarm=cfg.use_swarm,
        allowed=allowed,
        blocked_reason=reason,
    )


def build_compact_queue(
    repo: IssueRepository,
    project_path: str,
    *,
    open_limit: int = 60,
    closed_limit: int = 40,
    search: Optional[str] = None,
) -> Tuple[Dict[str, int], List[sm.CompactOpenIssue], List[sm.CompactDoneIssue]]:
    counts = repo.get_status_counts(project_path or None)
    open_statuses = [
        cm.IssueStatus.READY,
        cm.IssueStatus.BACKLOG,
        cm.IssueStatus.PLANNING,
        cm.IssueStatus.IMPLEMENTING,
    ]
    open_raw, _ = repo.list_issues_paginated(
        project_path=project_path,
        statuses=open_statuses,
        search=search,
        limit=open_limit,
        offset=0,
    )
    closed_raw, _ = repo.list_issues_paginated(
        project_path=project_path,
        statuses=[cm.IssueStatus.DONE, cm.IssueStatus.CANCELLED],
        search=search,
        limit=closed_limit,
        offset=0,
    )
    open_items = [
        sm.CompactOpenIssue(
            id=i.id,
            status=i.status.value,
            priority=i.priority.value,
            source_type=i.source_type,
            feature=i.feature,
            title=i.title,
            dedupe_key=i.dedupe_key,
            source_citation=i.source_citation,
            target_files=list(i.target_files[:8]),
            depends_on=list(i.depends_on),
            blocked_by=list(i.blocked_by),
            blocks=list(i.blocks),
        )
        for i in open_raw
    ]
    closed_items = [
        sm.CompactDoneIssue(
            id=i.id,
            status=i.status.value,
            title=i.title,
            dedupe_key=i.dedupe_key,
            source_citation=i.source_citation,
        )
        for i in closed_raw
    ]
    return counts, open_items, closed_items


def _fetch_pr_meta(project_path: str, pr_number: int) -> Optional[sm.PullRequestMeta]:
    if not shutil.which("gh"):
        return None
    rc, remote_url, _ = _run_cmd(["git", "remote", "get-url", "origin"], cwd=project_path, timeout=5)
    parsed = parse_github_owner_repo(remote_url) if rc == 0 else None
    if not parsed:
        return None
    owner, repo_name = parsed
    rc, out, _ = _run_cmd(
        ["gh", "api", f"repos/{owner}/{repo_name}/pulls/{pr_number}"],
        cwd=project_path,
        timeout=15,
        env=_guarded_gh_env(),
    )
    if rc != 0 or not out:
        return None
    try:
        data = json.loads(out)
        labels = [
            str(lbl.get("name") or "")
            for lbl in (data.get("labels") or [])
            if isinstance(lbl, dict) and lbl.get("name")
        ]
        body = str(data.get("body") or "").strip()
        return sm.PullRequestMeta(
            number=int(data.get("number") or pr_number),
            title=str(data.get("title") or ""),
            state=str(data.get("state") or ""),
            base_ref=str((data.get("base") or {}).get("ref") or "main"),
            head_ref=str((data.get("head") or {}).get("ref") or ""),
            labels=labels,
            body_excerpt=body[:600],
        )
    except Exception:
        return None


def populate_post_pr_context(
    digest: sm.ContextDigest,
    *,
    sha: Optional[str] = None,
    pr_number: Optional[int] = None,
) -> None:
    proj = digest.project_path
    target_ref = (sha or "HEAD").strip()
    rc, resolved_sha, _ = _run_cmd(["git", "rev-parse", target_ref], cwd=proj, timeout=5)
    if rc == 0 and resolved_sha:
        digest.merge_sha = resolved_sha
    else:
        digest.merge_sha = target_ref

    _, header, _ = _run_cmd(["git", "log", "-1", "--format=%H %s%n%b", target_ref], cwd=proj, timeout=5)
    digest.commit_header = header[:800] if header else None

    # Resolve diff range cleanly for both merge commits and squash commits
    rc_parents, parents_line, _ = _run_cmd(
        ["git", "rev-list", "--parents", "-n", "1", target_ref], cwd=proj, timeout=5
    )
    parts = parents_line.split() if rc_parents == 0 else []
    diff_range = f"{parts[1]}..{parts[0]}" if len(parts) >= 2 else target_ref

    _, stat_out, _ = _run_cmd(["git", "diff", "--stat", diff_range], cwd=proj, timeout=10)
    digest.diff_stat = stat_out[:2000] if stat_out else None

    _, names_out, _ = _run_cmd(["git", "diff", "--name-only", diff_range], cwd=proj, timeout=10)
    if names_out:
        digest.changed_files = [ln.strip() for ln in names_out.splitlines() if ln.strip()][:60]

    _, patch_out, _ = _run_cmd(["git", "diff", "-U0", diff_range], cwd=proj, timeout=10)
    if patch_out:
        todos = [ln[:200] for ln in patch_out.splitlines() if _TODO_MARKER_RE.match(ln)]
        digest.added_todo_markers = todos[:20]

    _, hot_out, _ = _run_cmd(
        ["git", "log", "-n", "25", "--name-only", "--pretty=format:"], cwd=proj, timeout=10
    )
    if hot_out:
        counts = Counter(ln.strip() for ln in hot_out.splitlines() if ln.strip())
        digest.hotspots = [
            sm.HotspotFile(path=p, touches=c) for p, c in counts.most_common(12)
        ]

    if pr_number:
        digest.pr_meta = _fetch_pr_meta(proj, pr_number)


def populate_spec_sync_context(
    digest: sm.ContextDigest,
    repo: IssueRepository,
    *,
    spec_globs: Optional[List[str]] = None,
    persist_baseline: bool = True,
) -> None:
    root = Path(digest.project_path)
    patterns = spec_globs or ["docs/**/*.md", "CONTEXT.md", ".agents/core/**/*.md"]
    matched: Dict[str, Path] = {}
    for pat in patterns:
        for cand in root.glob(pat):
            if cand.is_file():
                try:
                    rel = cand.relative_to(root).as_posix()
                    matched[rel] = cand
                except ValueError:
                    continue

    meta_map_key = f"spec_file_hashes:{digest.project_path}"
    raw_prev_map = repo.get_meta(meta_map_key)
    prev_map: Dict[str, str] = {}
    if raw_prev_map:
        try:
            loaded = json.loads(raw_prev_map)
            if isinstance(loaded, dict):
                prev_map = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            prev_map = {}

    digest.previous_spec_hash = repo.get_meta(f"last_seen_spec_hash:{digest.project_path}")

    overall = hashlib.sha256()
    curr_map: Dict[str, str] = {}
    changed: List[sm.SpecFileDelta] = []
    unchanged: List[sm.SpecFileDelta] = []

    for rel in sorted(matched.keys()):
        p = matched[rel]
        try:
            raw_bytes = p.read_bytes()
        except OSError:
            continue
        file_sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
        curr_map[rel] = file_sha
        overall.update(rel.encode("utf-8") + b"\x00" + raw_bytes + b"\n")

        text = raw_bytes.decode("utf-8", errors="replace")
        headings = [m.group(1).strip() for m in _HEADING_RE.finditer(text)][:16]

        prev_sha = prev_map.get(rel)
        if not prev_map or prev_sha != file_sha:
            change_type = "added" if (prev_map and prev_sha is None) else "modified"
            _, git_diff, _ = _run_cmd(
                ["git", "diff", "HEAD~1", "--", rel], cwd=digest.project_path, timeout=5
            )
            excerpt = (git_diff or text)[:1500]
            changed.append(
                sm.SpecFileDelta(
                    path=rel,
                    change_type=change_type,
                    sha256_prefix=file_sha,
                    headings=headings,
                    diff_excerpt=excerpt,
                )
            )
        else:
            unchanged.append(
                sm.SpecFileDelta(
                    path=rel,
                    change_type="unchanged",
                    sha256_prefix=file_sha,
                    headings=headings[:8],
                )
            )

    for deleted_rel in sorted(set(prev_map.keys()) - set(curr_map.keys())):
        changed.append(sm.SpecFileDelta(path=deleted_rel, change_type="deleted"))

    digest.spec_hash = overall.hexdigest()[:24]
    digest.changed_specs = changed
    digest.unchanged_spec_headings = unchanged[:40]

    if persist_baseline:
        repo.set_meta(meta_map_key, json.dumps(curr_map, sort_keys=True))


def populate_grill_discovery(digest: sm.ContextDigest, query: str) -> None:
    if not query.strip():
        return
    proj = Path(digest.project_path)
    graph_json = proj / "graphify-out" / "graph.json"
    graphify_bin = shutil.which("graphify")
    if graph_json.is_file() and graphify_bin:
        rc, out, _ = _run_cmd(
            [graphify_bin, "query", query.strip(), "--budget", "800"],
            cwd=digest.project_path,
            timeout=15,
        )
        if rc == 0 and out:
            digest.code_discovery_output = out[:3200]
            return

    sigmap_bin = resolve_sigmap_binary()
    if sigmap_bin:
        rc, out, _ = _run_cmd(
            [sigmap_bin, "ask", query.strip(), "--json"],
            cwd=digest.project_path,
            timeout=15,
        )
        if rc == 0 and out:
            digest.code_discovery_output = out[:3200]


def format_markdown_digest(d: sm.ContextDigest) -> str:
    lines: List[str] = [
        f"# Todo Issues Context Digest (`{d.mode}`)",
        f"- Project: `{d.project_path}`",
        f"- Counts: " + ", ".join(f"{k}={v}" for k, v in d.counts.items() if v),
    ]
    if d.merge_sha:
        lines.append(f"- Merge SHA: `{d.merge_sha}`")
    if d.pr_meta:
        lines.append(
            f"- PR #{d.pr_meta.number}: {d.pr_meta.title} (`{d.pr_meta.head_ref}` -> `{d.pr_meta.base_ref}`)"
        )
    if d.commit_header:
        lines.extend(["", "## Commit", f"```\n{d.commit_header}\n```"])
    if d.diff_stat:
        lines.extend(["", "## Diff Stat", f"```\n{d.diff_stat}\n```"])
    if d.added_todo_markers:
        lines.extend(["", "## Added TODO/FIXME Markers"] + [f"- `{m}`" for m in d.added_todo_markers])
    if d.hotspots:
        lines.append(
            "\n## Recent Hotspots (25 commits): "
            + ", ".join(f"`{h.path}` ({h.touches}x)" for h in d.hotspots[:10])
        )
    if d.changed_specs:
        lines.append(f"\n## Changed Spec Files ({len(d.changed_specs)} — read ONLY these)")
        for sp in d.changed_specs[:20]:
            hdrs = "; ".join(sp.headings[:6])
            lines.append(f"- `{sp.path}` [{sp.change_type}] {hdrs}")
    if d.unchanged_spec_headings:
        lines.append(
            f"\n## Unchanged Spec Index ({len(d.unchanged_spec_headings)} files — do NOT read unless directly touched)"
        )
        for sp in d.unchanged_spec_headings[:25]:
            lines.append(f"- `{sp.path}`: {' | '.join(sp.headings[:4])}")

    lines.append(f"\n## Open Issues ({len(d.open_issues)})")
    for iss in d.open_issues:
        deps = f" blocked_by={iss.blocked_by}" if iss.blocked_by else ""
        feat = f" [{iss.feature}]" if iss.feature else ""
        dk = f" key=`{iss.dedupe_key}`" if iss.dedupe_key else ""
        files = f" files={iss.target_files}" if iss.target_files else ""
        lines.append(f"- **{iss.id}** ({iss.status}/{iss.priority}){feat}: {iss.title}{deps}{files}{dk}")

    if d.recent_closed_issues:
        lines.append(f"\n## Recent Done/Cancelled Issues for Dedupe ({len(d.recent_closed_issues)})")
        for iss in d.recent_closed_issues[:25]:
            dk = f" (`{iss.dedupe_key}`)" if iss.dedupe_key else ""
            lines.append(f"- {iss.id} [{iss.status}]: {iss.title}{dk}")

    if d.code_discovery_output:
        lines.extend(["", "## Codebase Discovery Hits", d.code_discovery_output])

    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="1-turn Todo Issues context & delta digest")
    parser.add_argument("mode", choices=["queue", "post-pr", "spec-sync", "grill"])
    parser.add_argument("--project", default=os.getcwd(), help="Repository root path")
    parser.add_argument("--db", default=str(DB_PATH), help="Path to issues.db")
    parser.add_argument("--config", default=str(CONFIG_FILE), help="Path to sidecar/config.json")
    parser.add_argument(
        "--gate",
        choices=[g.value for g in sm.GateMode],
        default=None,
        help="Master-switch gate to enforce (exits 2 when disabled)",
    )
    parser.add_argument("--sha", default=None, help="Merge/commit SHA for post-pr mode")
    parser.add_argument("--pr", type=int, default=None, help="PR number for post-pr mode")
    parser.add_argument("--query", default="", help="Search/discovery query for grill or queue mode")
    parser.add_argument("--open-limit", type=int, default=60)
    parser.add_argument("--closed-limit", type=int, default=35)
    parser.add_argument("--no-persist-spec", action="store_true", help="Do not update per-file spec hash map")
    parser.add_argument("--json", action="store_true", help="Emit Pydantic JSON instead of compact markdown")
    args = parser.parse_args(argv)

    project_path = str(Path(args.project).resolve())
    default_gate = {
        "post-pr": sm.GateMode.CREATE,
        "spec-sync": sm.GateMode.CARTOGRAPHER,
        "grill": sm.GateMode.CREATE,
        "queue": sm.GateMode.NONE,
    }[args.mode]
    gate = sm.GateMode(args.gate) if args.gate else default_gate

    cfg_path = Path(args.config)
    switches = check_master_switches(gate, config_path=cfg_path)
    if not switches.allowed:
        if args.json:
            blocked = sm.ContextDigest(
                mode=args.mode,
                project_path=project_path,
                switches=switches,
            )
            print(blocked.model_dump_json(indent=2))
        else:
            print(f"BLOCKED: {switches.blocked_reason} — stop immediately without retrying.")
        return 2

    repo = IssueRepository(Path(args.db))
    counts, open_issues, closed_issues = build_compact_queue(
        repo,
        project_path,
        open_limit=args.open_limit,
        closed_limit=args.closed_limit,
        search=args.query.strip() or None if args.mode == "queue" else None,
    )
    digest = sm.ContextDigest(
        mode=args.mode,
        project_path=project_path,
        switches=switches,
        counts=counts,
        open_issues=open_issues,
        recent_closed_issues=closed_issues,
    )

    if args.mode == "post-pr":
        populate_post_pr_context(digest, sha=args.sha, pr_number=args.pr)
    elif args.mode == "spec-sync":
        cfg = load_sidecar_config(cfg_path)
        populate_spec_sync_context(
            digest,
            repo,
            spec_globs=cfg.spec_watch_globs,
            persist_baseline=not args.no_persist_spec,
        )
    elif args.mode == "grill":
        populate_grill_discovery(digest, args.query)

    if args.json:
        print(digest.model_dump_json(indent=2))
    else:
        print(format_markdown_digest(digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
