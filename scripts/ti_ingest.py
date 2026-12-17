#!/usr/bin/env python3
"""
1-turn Pydantic-validated batch ingest, completed-issue reconciliation, and
topological multi-issue DAG creator for Todo Issues.

Eliminates:
  1. Multi-kilobyte `curl -d` shell JSON escaping errors & retry turns.
  2. Multi-turn sequential `POST /issues` loops when `/new-issue` splits a feature DAG.
  3. Multi-turn sequential `PATCH /issues/{id}` reconciliation calls in cartographer.
  4. 400/409 round-trips from forgetting `status="backlog"` on dependent items or
     submitting cyclic `client_ref` edges.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, PLUGIN_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import models as sm  # noqa: E402
from scripts.ti_context import check_master_switches  # noqa: E402
from todo_issues_core import CONFIG_FILE, DB_PATH, get_runtime_api_base, models as cm  # noqa: E402
from todo_issues_core.storage import DependencyCycleError, IssueRepository  # noqa: E402

DEFAULT_API_BASE = get_runtime_api_base()


def _build_no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(
    method: str,
    url: str,
    payload: Optional[dict] = None,
    *,
    timeout: int = 15,
) -> Tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    opener = _build_no_proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw.strip() else {"detail": raw}
        except Exception:
            body = {"detail": raw or str(exc)}
        return exc.code, body


def topological_sort_items(items: List[sm.ScriptIssueItem]) -> List[sm.ScriptIssueItem]:
    """
    Validates that intra-batch `client_ref` dependencies are unique and acyclic,
    returning items in topological order (roots first).
    Raises ValueError on duplicate client_ref or dependency cycle.
    """
    by_ref: Dict[str, int] = {}
    for idx, it in enumerate(items):
        if it.client_ref:
            ref = it.client_ref.strip()
            if ref in by_ref:
                raise ValueError(f"Duplicate client_ref '{ref}' in submission batch")
            by_ref[ref] = idx

    state: Dict[int, int] = {}  # 0=unvisited, 1=visiting, 2=done
    ordered: List[sm.ScriptIssueItem] = []

    def _visit(idx: int, trail: List[str]) -> None:
        st = state.get(idx, 0)
        if st == 2:
            return
        label = items[idx].client_ref or f"item[{idx}]"
        if st == 1:
            raise ValueError(f"Cycle detected in batch dependencies: {' -> '.join(trail + [label])}")
        state[idx] = 1
        for dep in items[idx].depends_on:
            dep_clean = dep.strip()
            if dep_clean in by_ref:
                _visit(by_ref[dep_clean], trail + [label])
        state[idx] = 2
        ordered.append(items[idx])

    for i in range(len(items)):
        _visit(i, [])
    return ordered


def normalize_items(
    payload: sm.ScriptSubmissionPayload,
) -> List[sm.ScriptIssueItem]:
    """Applies batch-level defaults and enforces `depends_on => status='backlog'` invariant."""
    ordered = topological_sort_items(payload.items)
    normalized: List[sm.ScriptIssueItem] = []
    for it in ordered:
        clean_deps = [d.strip() for d in it.depends_on if d and d.strip()]
        status = "backlog" if clean_deps else it.status
        normalized.append(
            it.model_copy(
                update={
                    "depends_on": clean_deps,
                    "status": status,
                    "feature": it.feature or payload.feature,
                    "source_type": it.source_type or payload.source_type,
                    "source_ref": it.source_ref or payload.source_ref,
                    "target_files": sorted({f.strip() for f in it.target_files if f and f.strip()}),
                }
            )
        )
    return normalized


def execute_against_repository(
    repo: IssueRepository,
    payload: sm.ScriptSubmissionPayload,
    items: List[sm.ScriptIssueItem],
) -> sm.SubmissionReceipt:
    """Direct SQLite execution path (used with `--direct-db` or when Hub HTTP is offline)."""
    reconciled: List[str] = []
    for raw_id in payload.reconcile_done:
        iss_id = raw_id.strip().upper()
        existing = repo.get_issue(iss_id)
        if existing and existing.status in (cm.IssueStatus.BACKLOG, cm.IssueStatus.READY):
            repo.update_issue(iss_id, cm.IssueUpdateRequest(status=cm.IssueStatus.DONE))
            reconciled.append(iss_id)

    results: List[sm.SubmissionItemOutcome] = []
    created_count = 0
    deduped_count = 0

    if payload.mode == "create":
        ref_to_id: Dict[str, str] = {}
        for it in items:
            resolved_deps = [ref_to_id.get(d, d) for d in it.depends_on]
            warnings: List[str] = []
            req = cm.IssueCreateRequest(
                title=it.title,
                description=it.description,
                acceptance_criteria=it.acceptance_criteria,
                priority=cm.IssuePriority(it.priority),
                status=cm.IssueStatus(it.status),
                project_path=payload.project_path,
                labels=it.labels,
                feature=it.feature,
                source_type=it.source_type or payload.source_type,
                source_ref=it.source_ref,
                source_citation=it.source_citation,
                target_files=it.target_files,
                dedupe_key=it.dedupe_key,
                client_ref=it.client_ref,
                depends_on=[],
                stop_phase=cm.FlowStopPhase(it.stop_phase) if it.stop_phase else None,
                model_tier=it.model_tier,
                auto_queue_eligible=it.auto_queue_eligible,
            )
            created = repo.create_issue(req, default_project=payload.project_path)
            if it.client_ref:
                ref_to_id[it.client_ref.strip()] = created.id
            actual_deps: List[str] = []
            for dep_ref in resolved_deps:
                target_id = dep_ref
                if not target_id.upper().startswith("ISS-"):
                    by_key = [
                        cand.id
                        for cand in repo.list_issues(project_path=payload.project_path)
                        if cand.dedupe_key and cand.dedupe_key.lower() == dep_ref.lower()
                    ]
                    if by_key:
                        target_id = by_key[0]
                try:
                    repo.add_dependency(
                        created.id,
                        target_id.upper() if target_id.upper().startswith("ISS-") else target_id,
                        source=cm.DependencySource.DECLARED,
                        rationale="Declared via ti_ingest.py",
                    )
                    actual_deps.append(target_id.upper())
                except (LookupError, ValueError, DependencyCycleError) as exc:
                    warnings.append(str(exc))
            refreshed = repo.get_issue(created.id) or created
            created_count += 1
            results.append(
                sm.SubmissionItemOutcome(
                    outcome="created",
                    issue_id=refreshed.id,
                    client_ref=it.client_ref,
                    title=refreshed.title,
                    status=refreshed.status.value,
                    priority=refreshed.priority.value,
                    depends_on=list(refreshed.depends_on or actual_deps),
                    warnings=warnings,
                )
            )
    else:
        req_items = [
            cm.IssueCreateRequest(
                title=it.title,
                description=it.description,
                acceptance_criteria=it.acceptance_criteria,
                priority=cm.IssuePriority(it.priority),
                status=cm.IssueStatus(it.status),
                project_path=payload.project_path,
                labels=it.labels,
                feature=it.feature,
                source_type=it.source_type or payload.source_type,
                source_ref=it.source_ref or payload.source_ref,
                source_citation=it.source_citation,
                target_files=it.target_files,
                dedupe_key=it.dedupe_key,
                client_ref=it.client_ref,
                depends_on=it.depends_on,
                stop_phase=cm.FlowStopPhase(it.stop_phase) if it.stop_phase else None,
                model_tier=it.model_tier,
                auto_queue_eligible=it.auto_queue_eligible,
            )
            for it in items
        ]
        batch_res = repo.ingest_batch(
            cm.BatchIngestRequest(
                project_path=payload.project_path,
                source_type=payload.source_type,
                source_ref=payload.source_ref,
                dedupe_against_done=payload.dedupe_against_done,
                items=req_items,
            ),
            default_project=payload.project_path,
        )
        created_count = batch_res.created_count
        deduped_count = batch_res.deduped_count
        for src_item, res in zip(items, batch_res.results):
            results.append(
                sm.SubmissionItemOutcome(
                    outcome="created" if res.outcome == "created" else "deduped",
                    issue_id=res.issue.id if res.issue else None,
                    client_ref=src_item.client_ref,
                    title=res.issue.title if res.issue else src_item.title,
                    status=res.issue.status.value if res.issue else src_item.status,
                    priority=res.issue.priority.value if res.issue else src_item.priority,
                    depends_on=list(res.issue.depends_on) if res.issue else list(src_item.depends_on),
                    matched_issue_id=res.matched_issue_id,
                    match_reason=res.match_reason,
                    warnings=list(getattr(res, "dependency_warnings", []) or []),
                )
            )

    return sm.SubmissionReceipt(
        status="ok",
        mode=payload.mode,
        project_path=payload.project_path,
        reconciled_done=reconciled,
        created_count=created_count,
        deduped_count=deduped_count,
        results=results,
        message=f"{payload.mode}: created={created_count}, deduped={deduped_count}, reconciled={len(reconciled)}",
    )


def execute_against_http(
    api_base: str,
    payload: sm.ScriptSubmissionPayload,
    items: List[sm.ScriptIssueItem],
) -> Optional[sm.SubmissionReceipt]:
    """Submits via Gravitron Hub REST API; returns None on connection error so caller can fall back if allowed."""
    base = api_base.rstrip("/")
    reconciled: List[str] = []
    try:
        for raw_id in payload.reconcile_done:
            iss_id = raw_id.strip().upper()
            code, _ = _http_json("PATCH", f"{base}/issues/{iss_id}", {"status": "done"})
            if 200 <= code < 300:
                reconciled.append(iss_id)

        results: List[sm.SubmissionItemOutcome] = []
        created_count = 0
        deduped_count = 0

        if payload.mode == "create":
            ref_to_id: Dict[str, str] = {}
            for it in items:
                resolved_deps = [ref_to_id.get(d, d) for d in it.depends_on]
                body = it.model_dump(mode="json", exclude_none=True)
                body["project_path"] = payload.project_path
                body["depends_on"] = resolved_deps
                code, resp = _http_json("POST", f"{base}/issues", body)
                if code == 403:
                    return sm.SubmissionReceipt(
                        status="blocked",
                        mode=payload.mode,
                        project_path=payload.project_path,
                        message=str(resp.get("detail") or "Issue creation disabled (HTTP 403)"),
                    )
                if not (200 <= code < 300):
                    results.append(
                        sm.SubmissionItemOutcome(
                            outcome="error",
                            client_ref=it.client_ref,
                            title=it.title,
                            warnings=[f"HTTP {code}: {resp.get('detail') or resp}"],
                        )
                    )
                    continue
                new_id = str(resp.get("id") or "")
                if it.client_ref and new_id:
                    ref_to_id[it.client_ref.strip()] = new_id
                created_count += 1
                results.append(
                    sm.SubmissionItemOutcome(
                        outcome="created",
                        issue_id=new_id or None,
                        client_ref=it.client_ref,
                        title=str(resp.get("title") or it.title),
                        status=str(resp.get("status") or it.status),
                        priority=str(resp.get("priority") or it.priority),
                        depends_on=list(resp.get("depends_on") or resolved_deps),
                    )
                )
        else:
            if items:
                ingest_body = {
                    "project_path": payload.project_path,
                    "source_type": payload.source_type,
                    "source_ref": payload.source_ref,
                    "dedupe_against_done": payload.dedupe_against_done,
                    "items": [it.model_dump(mode="json", exclude_none=True) for it in items],
                }
                code, resp = _http_json("POST", f"{base}/issues/ingest", ingest_body)
                if code == 403:
                    return sm.SubmissionReceipt(
                        status="blocked",
                        mode=payload.mode,
                        project_path=payload.project_path,
                        message=str(resp.get("detail") or "Issue ingestion disabled (HTTP 403)"),
                    )
                if not (200 <= code < 300):
                    return sm.SubmissionReceipt(
                        status="error",
                        mode=payload.mode,
                        project_path=payload.project_path,
                        reconciled_done=reconciled,
                        message=f"HTTP {code}: {resp.get('detail') or resp}",
                    )
                created_count = int(resp.get("created_count") or 0)
                deduped_count = int(resp.get("deduped_count") or 0)
                for src_item, r_item in zip(items, resp.get("results") or []):
                    iss_obj = r_item.get("issue") or {}
                    results.append(
                        sm.SubmissionItemOutcome(
                            outcome="created" if r_item.get("outcome") == "created" else "deduped",
                            issue_id=iss_obj.get("id"),
                            client_ref=src_item.client_ref,
                            title=iss_obj.get("title") or src_item.title,
                            status=iss_obj.get("status") or src_item.status,
                            priority=iss_obj.get("priority") or src_item.priority,
                            depends_on=list(iss_obj.get("depends_on") or src_item.depends_on),
                            matched_issue_id=r_item.get("matched_issue_id"),
                            match_reason=r_item.get("match_reason"),
                            warnings=list(r_item.get("dependency_warnings") or []),
                        )
                    )

        return sm.SubmissionReceipt(
            status="ok",
            mode=payload.mode,
            project_path=payload.project_path,
            reconciled_done=reconciled,
            created_count=created_count,
            deduped_count=deduped_count,
            results=results,
            message=f"{payload.mode}: created={created_count}, deduped={deduped_count}, reconciled={len(reconciled)}",
        )
    except urllib.error.URLError:
        return None


def format_markdown_receipt(rec: sm.SubmissionReceipt) -> str:
    lines = [
        f"## Todo Issues Submission (`{rec.status}` — `{rec.mode}`)",
        f"- Created: **{rec.created_count}** | Deduped: **{rec.deduped_count}** | Reconciled Done: **{len(rec.reconciled_done)}**",
    ]
    if rec.reconciled_done:
        lines.append(f"- Reconciled IDs: {', '.join(rec.reconciled_done)}")
    if rec.results:
        lines.extend(
            [
                "",
                "| Outcome | ID | Priority | Status | Depends On | Title / Match |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for r in rec.results:
            deps = ", ".join(r.depends_on) if r.depends_on else "—"
            note = r.title
            if r.outcome == "deduped" and r.matched_issue_id:
                note = f"{r.title} *(matched {r.matched_issue_id}: {r.match_reason})*"
            if r.warnings:
                note = f"{note} ⚠️ {'; '.join(r.warnings)}"
            lines.append(
                f"| {r.outcome} | {r.issue_id or '—'} | {r.priority or '—'} | {r.status or '—'} | {deps} | {note} |"
            )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="1-turn validated batch ingest & topological DAG creator")
    parser.add_argument("--file", "-f", default="-", help="JSON payload file path (or '-' for stdin)")
    parser.add_argument("--project", default=None, help="Override project_path in payload")
    parser.add_argument("--api-url", default=DEFAULT_API_BASE)
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--config", default=str(CONFIG_FILE))
    parser.add_argument("--direct-db", action="store_true", help="Write directly to SQLite instead of Hub HTTP")
    parser.add_argument("--json", action="store_true", help="Emit Pydantic JSON receipt")
    args = parser.parse_args(argv)

    raw_text = (
        sys.stdin.read()
        if args.file == "-"
        else Path(args.file).read_text(encoding="utf-8")
    )
    payload = sm.ScriptSubmissionPayload.model_validate_json(raw_text)
    project_path = str(Path(args.project or payload.project_path or os.getcwd()).resolve())
    payload = payload.model_copy(update={"project_path": project_path})

    gate = sm.GateMode.CREATE
    if payload.source_type == "next-steps-cartographer":
        gate = sm.GateMode.CARTOGRAPHER
    elif payload.source_type == "code-improve":
        gate = sm.GateMode.CODE_IMPROVE

    switches = check_master_switches(gate, config_path=Path(args.config))
    if not switches.allowed:
        rec = sm.SubmissionReceipt(
            status="blocked",
            mode=payload.mode,
            project_path=project_path,
            message=switches.blocked_reason or "Blocked by master switch",
        )
        print(rec.model_dump_json(indent=2) if args.json else f"BLOCKED: {rec.message}")
        return 2

    try:
        items = normalize_items(payload)
    except ValueError as exc:
        rec = sm.SubmissionReceipt(
            status="error",
            mode=payload.mode,
            project_path=project_path,
            message=str(exc),
        )
        print(rec.model_dump_json(indent=2) if args.json else f"ERROR: {rec.message}")
        return 1

    receipt: Optional[sm.SubmissionReceipt] = None
    if not args.direct_db:
        receipt = execute_against_http(args.api_url, payload, items)
    if receipt is None:
        repo = IssueRepository(Path(args.db))
        receipt = execute_against_repository(repo, payload, items)

    if args.json:
        print(receipt.model_dump_json(indent=2))
    else:
        print(format_markdown_receipt(receipt))
    return 0 if receipt.status == "ok" else (2 if receipt.status == "blocked" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
