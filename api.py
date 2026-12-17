#!/usr/bin/env python3
"""
Dynamic FastAPI Router for Todo Issues (todo-issues).
Mounted automatically at /api/plugins/todo-issues/ by the Gravitron Hub.
Strictly adheres to repository Pydantic v2 data modeling standards.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from todo_issues_core.transcript import (
    OpenFileRequest,
    OpenFileResponse,
    open_file_in_ide as _shared_open_file_in_ide,
    parse_file_target as _shared_parse_file_target,
)

from todo_issues_core import (
    CONFIG_FILE,
    DATA_DIR,
    DB_PATH,
    DIAGRAMS_DIR,
    IPC_SOCKET,
    STATE_FILE,
    get_runtime_api_base,
    get_runtime_web_url,
    load_sidecar_config,
    load_sidecar_state,
    models,
    save_sidecar_config,
    save_sidecar_state,
)
from todo_issues_core.diagram_orchestrator import DiagramOrchestrator
from todo_issues_core.storage import DependencyCycleError, IssueRepository
from todo_issues_core.tokens import IssueTokenTracker
from todo_issues_core.workflow import WorkflowOrchestrator

router = APIRouter()

repo = IssueRepository(DB_PATH)
orchestrator = WorkflowOrchestrator(repo)
diagram_orchestrator = DiagramOrchestrator(repo, workflow_orchestrator=orchestrator)


PID_FILE = IPC_SOCKET.parent / "todo-issues.pid"
_in_process_daemon_active = False
_scheduler_paused = False


def set_in_process_daemon_state(*, active: bool, paused: Optional[bool] = None) -> None:
    """Called by sidecar/server.py to expose in-process daemon/scheduler state to API routes."""
    global _in_process_daemon_active, _scheduler_paused
    _in_process_daemon_active = active
    if paused is not None:
        _scheduler_paused = paused


def is_scheduler_paused() -> bool:
    return _scheduler_paused


def is_daemon_alive(timeout: float = 0.25) -> bool:
    """
    Verifies whether the Todo Issues sidecar daemon is genuinely running by
    checking in-process server state, probing the Unix Domain Socket, or live PID.
    """
    if _in_process_daemon_active:
        return not _scheduler_paused
    if IPC_SOCKET.exists():
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(str(IPC_SOCKET))
            return True
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    if PID_FILE.is_file():
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if pid > 0:
                os.kill(pid, 0)
                return True
        except (ValueError, OSError):
            pass

    return False


def send_ipc_command(action: str, payload: dict | None = None, timeout: float = 2.0) -> bool:
    """Dispatches a newline-delimited JSON command over the private Unix Domain Socket."""
    if not IPC_SOCKET.exists():
        return False
    cmd = models.IPCCommand(action=action, payload=payload or {})
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(timeout)
        client.connect(str(IPC_SOCKET))
        client.sendall((cmd.model_dump_json() + "\n").encode("utf-8"))
        client.close()
        return True
    except Exception:
        return False


def _refresh_state_snapshot(last_event: Optional[str] = None) -> models.SidecarState:
    cfg = load_sidecar_config(CONFIG_FILE)
    state = load_sidecar_state(STATE_FILE)
    quota_pause = orchestrator.get_quota_pause_state()
    state.quota_pause = quota_pause
    state.active_project = cfg.active_project
    state.auto_queue_enabled = cfg.auto_queue_enabled
    state.post_pr_hooks_enabled = cfg.post_pr_hooks_enabled
    state.autonomous_mode_enabled = cfg.autonomous_mode_enabled
    if cfg.active_project:
        state.last_spec_hash = repo.get_meta(f"last_seen_spec_hash:{cfg.active_project}")
    recent_dec = repo.list_decisions(cfg.active_project or None, limit=1)
    if recent_dec:
        state.last_decision = recent_dec[0]
        state.autonomous_phase = (
            models.AutonomousPhase.QUOTA_PAUSED.value if quota_pause.paused else recent_dec[0].mode
        )
    if last_event:
        state.last_event = last_event
    try:
        orchestrator.advance_active_analyzers()
    except Exception:
        pass
    active_runs = repo.get_active_runs()
    state.active_runs = {r.issue_id: r for r in active_runs}
    state.active_analyzers = repo.get_active_analyzer_runs()
    state.issue_counts = repo.get_status_counts(cfg.active_project or None)
    daemon_alive = is_daemon_alive()
    if quota_pause.paused:
        state.status = "PAUSED"
    elif daemon_alive:
        state.status = "RUNNING"
    else:
        state.status = "STOPPED"
    save_sidecar_state(state, STATE_FILE)
    return state


@router.get("/status", response_model=models.PluginStatusResponse)
async def get_plugin_status() -> models.PluginStatusResponse:
    """Returns live daemon status, sidecar config, active runs, and issue counts."""
    cfg = load_sidecar_config(CONFIG_FILE)
    ipc_alive = is_daemon_alive()
    state = _refresh_state_snapshot()
    return models.PluginStatusResponse(
        slug="todo-issues",
        name="Todo Issues",
        state=state,
        config=cfg,
        ipc_socket_exists=ipc_alive,
        daemon_running=ipc_alive,
    )


@router.get("/config", response_model=models.SidecarConfig)
async def get_config() -> models.SidecarConfig:
    """Returns current sidecar configuration."""
    return load_sidecar_config(CONFIG_FILE)


@router.patch("/config", response_model=models.SidecarConfig)
async def update_config(req: models.ConfigUpdateRequest) -> models.SidecarConfig:
    """Updates sidecar configuration and notifies running daemon via IPC."""
    cfg = load_sidecar_config(CONFIG_FILE)
    project_changed = False
    auto_queue_changed = False

    if req.active_project is not None:
        cleaned = req.active_project.strip()
        if cleaned and not Path(cleaned).is_dir():
            raise HTTPException(status_code=400, detail=f"Project directory does not exist: {cleaned}")
        project_changed = cleaned != cfg.active_project
        cfg.active_project = cleaned
    if req.poll_interval_seconds is not None:
        cfg.poll_interval_seconds = req.poll_interval_seconds
    if req.auto_queue_enabled is not None:
        auto_queue_changed = req.auto_queue_enabled != cfg.auto_queue_enabled
        cfg.auto_queue_enabled = req.auto_queue_enabled
    if req.max_concurrent_per_project is not None:
        cfg.max_concurrent_per_project = req.max_concurrent_per_project
    if req.use_worktrees is not None:
        cfg.use_worktrees = req.use_worktrees
    if req.worktree_root is not None:
        cfg.worktree_root = req.worktree_root.strip() or None
    if req.default_model is not None:
        cfg.default_model = req.default_model
    if req.default_stop_phase is not None:
        cfg.default_stop_phase = req.default_stop_phase
    if req.use_swarm is not None:
        cfg.use_swarm = req.use_swarm
    if req.fresh_stage2_conversation is not None:
        cfg.fresh_stage2_conversation = req.fresh_stage2_conversation
    if req.min_swarm_tasks is not None:
        cfg.min_swarm_tasks = req.min_swarm_tasks
    if req.stage_timeout_minutes is not None:
        cfg.stage_timeout_minutes = req.stage_timeout_minutes
    if req.post_pr_hooks_enabled is not None:
        cfg.post_pr_hooks_enabled = req.post_pr_hooks_enabled
    if req.post_pr_run_code_improve is not None:
        cfg.post_pr_run_code_improve = req.post_pr_run_code_improve
    if req.post_pr_run_cartographer is not None:
        cfg.post_pr_run_cartographer = req.post_pr_run_cartographer
    if req.post_pr_branch is not None and req.post_pr_branch.strip():
        cfg.post_pr_branch = req.post_pr_branch.strip()
    if req.autonomous_mode_enabled is not None:
        cfg.autonomous_mode_enabled = req.autonomous_mode_enabled
    if req.autonomous_use_selector_agent is not None:
        cfg.autonomous_use_selector_agent = req.autonomous_use_selector_agent
    if req.spec_watch_enabled is not None:
        cfg.spec_watch_enabled = req.spec_watch_enabled
    if req.spec_watch_globs is not None:
        cfg.spec_watch_globs = [g.strip() for g in req.spec_watch_globs if g.strip()]
    if req.improve_cooldown_minutes is not None:
        cfg.improve_cooldown_minutes = req.improve_cooldown_minutes
    if req.cartographer_enabled is not None:
        cfg.cartographer_enabled = req.cartographer_enabled
    if req.issue_creation_enabled is not None:
        cfg.issue_creation_enabled = req.issue_creation_enabled
    if req.code_improve_enabled is not None:
        cfg.code_improve_enabled = req.code_improve_enabled
    if req.diagram_model is not None:
        cfg.diagram_model = req.diagram_model
    if req.diagram_timeout_minutes is not None:
        cfg.diagram_timeout_minutes = req.diagram_timeout_minutes
    if req.max_concurrent_diagrams is not None:
        cfg.max_concurrent_diagrams = req.max_concurrent_diagrams
    if req.validity_check_enabled is not None:
        cfg.validity_check_enabled = req.validity_check_enabled
    if req.validity_check_model is not None:
        cfg.validity_check_model = req.validity_check_model
    if req.completion_stall_grace_seconds is not None:
        cfg.completion_stall_grace_seconds = req.completion_stall_grace_seconds
    if req.completion_reminder_cooldown_seconds is not None:
        cfg.completion_reminder_cooldown_seconds = req.completion_reminder_cooldown_seconds
    if req.max_completion_reminders is not None:
        cfg.max_completion_reminders = req.max_completion_reminders
    if req.workflow is not None:
        wf_upd = req.workflow
        wf = cfg.workflow
        if wf_upd.stage1_enabled is not None:
            wf.stage1_enabled = wf_upd.stage1_enabled
        if wf_upd.stage1_command is not None:
            wf.stage1_command = wf_upd.stage1_command.strip() or "/new"
        if wf_upd.stage1_skill_path is not None:
            wf.stage1_skill_path = wf_upd.stage1_skill_path.strip() or None
        if wf_upd.stage2_command is not None:
            wf.stage2_command = wf_upd.stage2_command.strip() or "/full-flow-todo"
        if wf_upd.stage2_skill_path is not None:
            wf.stage2_skill_path = wf_upd.stage2_skill_path.strip() or None
        if wf_upd.stage2_swarm_command is not None:
            wf.stage2_swarm_command = wf_upd.stage2_swarm_command.strip() or "/swarm"
        if wf_upd.stage2_swarm_skill_path is not None:
            wf.stage2_swarm_skill_path = wf_upd.stage2_swarm_skill_path.strip() or None
        if wf_upd.stage3_enabled is not None:
            wf.stage3_enabled = wf_upd.stage3_enabled
        if wf_upd.stage3_skill_path is not None:
            wf.stage3_skill_path = wf_upd.stage3_skill_path.strip() or None
        if wf_upd.stage3_verify_command is not None:
            wf.stage3_verify_command = wf_upd.stage3_verify_command.strip() or None
        if wf_upd.stage3_save_command is not None:
            wf.stage3_save_command = wf_upd.stage3_save_command.strip() or "/save-todo"
        if wf_upd.stage3_review_command is not None:
            wf.stage3_review_command = wf_upd.stage3_review_command.strip() or None
        if wf_upd.stage3_address_command is not None:
            wf.stage3_address_command = wf_upd.stage3_address_command.strip() or None
        if wf_upd.stage3_merge_command is not None:
            wf.stage3_merge_command = wf_upd.stage3_merge_command.strip() or "/merge-todo"
        if wf_upd.code_improve_command is not None:
            wf.code_improve_command = wf_upd.code_improve_command.strip() or "/code-improve-todo"
        if wf_upd.cartographer_agent is not None:
            wf.cartographer_agent = wf_upd.cartographer_agent.strip() or "next-steps-cartographer-todo"
        if wf_upd.discovery_tool is not None:
            wf.discovery_tool = wf_upd.discovery_tool
        if wf_upd.archify_enabled is not None:
            wf.archify_enabled = wf_upd.archify_enabled
        if wf_upd.archify_dir is not None:
            wf.archify_dir = wf_upd.archify_dir.strip() or None
        if wf_upd.external_skill_overrides is not None:
            wf.external_skill_overrides = {
                str(k).strip(): str(v).strip()
                for k, v in wf_upd.external_skill_overrides.items()
                if str(k).strip() and str(v).strip()
            }

    save_sidecar_config(cfg, CONFIG_FILE)

    if project_changed:
        send_ipc_command("set_project", {"project_path": cfg.active_project})
    if auto_queue_changed:
        if not send_ipc_command("toggle_auto_queue", {"enabled": cfg.auto_queue_enabled}):
            if cfg.auto_queue_enabled and cfg.active_project:
                orchestrator.dispatch_next_auto_queue(
                    cfg.active_project,
                    max_concurrent_per_project=cfg.max_concurrent_per_project,
                    use_worktrees=cfg.use_worktrees,
                    worktree_root=cfg.worktree_root,
                    validity_check_enabled=cfg.validity_check_enabled,
                    validity_check_model=cfg.validity_check_model,
                    use_swarm=cfg.use_swarm,
                )
    else:
        send_ipc_command("refresh", {})

    _refresh_state_snapshot()
    return cfg


def _parse_statuses_param(
    status: Optional[models.IssueStatus],
    statuses: Optional[str],
) -> Optional[list[models.IssueStatus]]:
    """Parses optional comma-separated `statuses` query param combined with `status`."""
    parsed: list[models.IssueStatus] = []
    if status is not None:
        parsed.append(status)
    if statuses:
        for raw in statuses.split(","):
            token = raw.strip()
            if not token:
                continue
            try:
                st = models.IssueStatus(token)
            except ValueError as exc:
                valid = ", ".join(s.value for s in models.IssueStatus)
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid status '{token}'. Valid values: {valid}",
                ) from exc
            if st not in parsed:
                parsed.append(st)
    return parsed or None


def _token_tracker() -> IssueTokenTracker:
    """Builds a tracker against the *current* module-level repo/orchestrator (monkeypatch-friendly)."""
    return IssueTokenTracker(repo, brain_dirs=getattr(orchestrator, "_brain_dirs", None))


def _is_active_for_tokens(iss: models.Issue) -> bool:
    return (
        iss.status in (models.IssueStatus.PLANNING, models.IssueStatus.IMPLEMENTING)
        or iss.diagram_status == models.DiagramStatus.GENERATING
    )


def _has_any_conversation(iss: models.Issue) -> bool:
    if (iss.conversation_id or "").strip() or (iss.diagram_conversation_id or "").strip():
        return True
    return bool(repo.list_issue_run_conversation_ids(iss.id))


def _sync_active_tokens(issues: list[models.Issue]) -> list[models.Issue]:
    """Syncs tokens for active issues only; returns issues refreshed with hydrated usage."""
    result: list[models.Issue] = []
    tracker: Optional[IssueTokenTracker] = None
    for iss in issues:
        if _is_active_for_tokens(iss):
            try:
                tracker = tracker or _token_tracker()
                usage = tracker.sync_issue_tokens(iss.id)
                if usage is not None:
                    iss = iss.model_copy(update={"token_usage": usage})
            except Exception:
                pass
        result.append(iss)
    return result


def _sync_issue_tokens_for_detail(iss: models.Issue) -> models.Issue:
    """Syncs active issues, plus never-synced issues that have at least one conversation."""
    if not _is_active_for_tokens(iss):
        if iss.token_usage.last_synced_at is not None or not _has_any_conversation(iss):
            return iss
    try:
        usage = _token_tracker().sync_issue_tokens(iss.id)
    except Exception:
        return iss
    if usage is not None:
        iss = iss.model_copy(update={"token_usage": usage})
    return iss


@router.get("/issues", response_model=models.IssueListResponse)
async def list_issues(
    project_path: Optional[str] = Query(default=None, description="Filter by project path"),
    status: Optional[models.IssueStatus] = Query(default=None, description="Filter by issue status"),
    statuses: Optional[str] = Query(
        default=None,
        description="Comma-separated list of issue statuses (e.g. 'planning,implementing')",
    ),
    priority: Optional[models.IssuePriority] = Query(default=None, description="Filter by priority"),
    search: Optional[str] = Query(default=None, description="Search title, ID, description, labels, feature"),
    feature: Optional[str] = Query(default=None, description="Filter by feature grouping"),
    all_projects: bool = Query(default=False, description="Include issues across all projects"),
    limit: Optional[int] = Query(
        default=None,
        ge=1,
        le=500,
        description="Maximum number of issues to return (omit for all matching issues)",
    ),
    offset: int = Query(default=0, ge=0, description="Pagination offset into the matching result set"),
) -> models.IssueListResponse:
    """Lists tracked issues filtered by project, status(es), priority, feature, and search query with optional pagination."""
    cfg = load_sidecar_config(CONFIG_FILE)
    target_project = project_path if project_path is not None else cfg.active_project
    status_list = _parse_statuses_param(status, statuses)
    raw_issues, total = repo.list_issues_paginated(
        project_path=target_project,
        statuses=status_list,
        priority=priority,
        search=search,
        feature=feature,
        include_all_projects=all_projects,
        limit=limit,
        offset=offset,
    )
    issues = [
        diagram_orchestrator.reconcile_issue_diagram(iss, persist=True)
        for iss in _sync_active_tokens(raw_issues)
    ]
    counts = repo.get_status_counts(None if all_projects else (target_project or None))
    known_projects = repo.list_known_issue_projects()
    if cfg.active_project and cfg.active_project not in known_projects:
        known_projects.insert(0, cfg.active_project)

    has_more = (offset + len(issues)) < total if limit is not None else False
    return models.IssueListResponse(
        issues=issues,
        total=total,
        limit=limit,
        offset=offset,
        has_more=has_more,
        counts=counts,
        active_project=cfg.active_project,
        projects=known_projects,
    )


@router.get("/issues/board", response_model=models.KanbanBoardResponse)
async def get_issues_board(
    project_path: Optional[str] = Query(default=None, description="Filter by project path"),
    priority: Optional[models.IssuePriority] = Query(default=None, description="Filter by priority"),
    search: Optional[str] = Query(default=None, description="Search title, ID, description, labels, feature"),
    feature: Optional[str] = Query(default=None, description="Filter by feature grouping"),
    all_projects: bool = Query(default=False, description="Include issues across all projects"),
    page_size: int = Query(default=20, ge=1, le=200, description="Default maximum issues per Kanban column"),
    backlog_limit: Optional[int] = Query(default=None, ge=1, le=500),
    ready_limit: Optional[int] = Query(default=None, ge=1, le=500),
    active_limit: Optional[int] = Query(default=None, ge=1, le=500),
    done_limit: Optional[int] = Query(default=None, ge=1, le=500),
    failed_limit: Optional[int] = Query(default=None, ge=1, le=500),
) -> models.KanbanBoardResponse:
    """Returns bounded per-column slices for all 5 Kanban columns in a single HTTP request."""
    cfg = load_sidecar_config(CONFIG_FILE)
    target_project = project_path if project_path is not None else cfg.active_project
    col_limits: dict[str, int] = {
        "backlog": backlog_limit if backlog_limit is not None else page_size,
        "ready": ready_limit if ready_limit is not None else page_size,
        "active": active_limit if active_limit is not None else page_size,
        "done": done_limit if done_limit is not None else page_size,
        "failed": failed_limit if failed_limit is not None else page_size,
    }
    raw_board = repo.list_kanban_board(
        project_path=target_project,
        priority=priority,
        search=search,
        feature=feature,
        include_all_projects=all_projects,
        column_limits=col_limits,
        default_limit=page_size,
    )
    columns: dict[str, models.IssueColumnPage] = {}
    for col_key, (raw_items, total, applied_limit) in raw_board.items():
        reconciled = [
            diagram_orchestrator.reconcile_issue_diagram(iss, persist=True)
            for iss in _sync_active_tokens(raw_items)
        ]
        columns[col_key] = models.IssueColumnPage(
            items=reconciled,
            total=total,
            limit=applied_limit,
            offset=0,
            has_more=len(reconciled) < total,
        )

    counts = repo.get_status_counts(None if all_projects else (target_project or None))
    known_projects = repo.list_known_issue_projects()
    if cfg.active_project and cfg.active_project not in known_projects:
        known_projects.insert(0, cfg.active_project)

    return models.KanbanBoardResponse(
        columns=columns,
        counts=counts,
        active_project=cfg.active_project,
        projects=known_projects,
    )


@router.post("/issues", response_model=models.Issue, status_code=201)
async def create_issue(req: models.IssueCreateRequest) -> models.Issue:
    """Creates a new issue in the local SQLite database (Archify diagrams are on-demand only)."""
    cfg = load_sidecar_config(CONFIG_FILE)
    if not cfg.issue_creation_enabled:
        raise HTTPException(
            status_code=403,
            detail="Issue creation is disabled in Todo Issues settings (issue_creation_enabled=false).",
        )
    issue = repo.create_issue(
        req,
        default_project=cfg.active_project,
        default_model=cfg.default_model,
        default_stop_phase=cfg.default_stop_phase,
        auto_diagram=False,
    )
    _refresh_state_snapshot(last_event=f"Created {issue.id}: {issue.title}")
    if cfg.auto_queue_enabled and issue.status == models.IssueStatus.READY:
        if not send_ipc_command("refresh", {}):
            if issue.project_path:
                orchestrator.dispatch_next_auto_queue(
                    issue.project_path,
                    max_concurrent_per_project=cfg.max_concurrent_per_project,
                    use_worktrees=cfg.use_worktrees,
                    worktree_root=cfg.worktree_root,
                    validity_check_enabled=cfg.validity_check_enabled,
                    validity_check_model=cfg.validity_check_model,
                    use_swarm=cfg.use_swarm,
                )
                issue = repo.get_issue(issue.id) or issue
                _refresh_state_snapshot()
    return issue


@router.post("/issues/ingest", response_model=models.BatchIngestResponse)
async def ingest_issues_batch(req: models.BatchIngestRequest) -> models.BatchIngestResponse:
    """
    Dedupe-aware batch ingestion endpoint for code-improve-issues and next-steps-cartographer-issues.
    Suppresses duplicate suggestions across exact dedupe_key, canonical fingerprint, citation/file overlap,
    and fuzzy lexical similarity while incrementing seen_count on matched issues.
    Archify diagrams are never triggered automatically during ingestion.
    """
    cfg = load_sidecar_config(CONFIG_FILE)
    if not cfg.issue_creation_enabled:
        raise HTTPException(
            status_code=403,
            detail=(
                "Issue creation is disabled in Todo Issues settings (issue_creation_enabled=false); "
                f"rejected {len(req.items)} item(s) from {req.source_type}."
            ),
        )
    res = repo.ingest_batch(
        req,
        default_project=cfg.active_project,
        default_model=cfg.default_model,
        default_stop_phase=cfg.default_stop_phase,
        auto_diagram=False,
    )
    _refresh_state_snapshot(
        last_event=f"Ingested {res.created_count} new / {res.deduped_count} deduped ({req.source_type})"
    )
    send_ipc_command("refresh", {})
    return res


@router.post("/hooks/pr-completed", response_model=models.PRCompletedResponse)
async def trigger_pr_completed_hook(req: models.PRCompletedRequest) -> models.PRCompletedResponse:
    """
    Idempotently triggers code-improve-issues and next-steps-cartographer-issues
    in response to a completed PR / merge commit.
    """
    cfg = load_sidecar_config(CONFIG_FILE)
    project_path = (req.project_path or cfg.active_project or "").strip()
    run_ci = req.run_code_improve if req.run_code_improve is not None else cfg.post_pr_run_code_improve
    run_cart = req.run_cartographer if req.run_cartographer is not None else cfg.post_pr_run_cartographer

    res = orchestrator.trigger_post_pr_analyzers(
        project_path,
        merge_sha=req.merge_sha,
        pr_number=req.pr_number,
        pr_title=req.pr_title,
        run_code_improve=run_ci,
        run_cartographer=run_cart,
        model_tier=cfg.default_model,
        branch=cfg.post_pr_branch,
        force=req.force,
        cartographer_enabled=cfg.cartographer_enabled,
        issue_creation_enabled=cfg.issue_creation_enabled,
        code_improve_enabled=cfg.code_improve_enabled,
        trigger_source="manual_pr_scan" if req.force else "post_pr",
    )
    _refresh_state_snapshot(last_event=res.message)
    send_ipc_command("refresh", {})
    return res


@router.get("/hooks/processed-prs", response_model=list[models.ProcessedPRRecord])
async def list_processed_prs(
    project_path: Optional[str] = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
) -> list[models.ProcessedPRRecord]:
    """Lists recently processed completed PRs / merge commits."""
    cfg = load_sidecar_config(CONFIG_FILE)
    return repo.list_processed_prs(project_path or cfg.active_project or None, limit=limit)


@router.post("/hooks/spec-changed", response_model=models.SpecChangedResponse)
async def trigger_spec_changed_hook(req: models.SpecChangedRequest) -> models.SpecChangedResponse:
    """Checks repository spec documents for changes and dispatches next-steps-cartographer-issues."""
    cfg = load_sidecar_config(CONFIG_FILE)
    project_path = (req.project_path or cfg.active_project or "").strip()
    if not (cfg.cartographer_enabled and cfg.issue_creation_enabled):
        reason = "issue creation disabled" if not cfg.issue_creation_enabled else "cartographer disabled"
        return models.SpecChangedResponse(
            status="ok",
            changed=False,
            message=f"Spec-change cartographer skipped ({reason})",
        )
    res = orchestrator.poll_spec_changes(
        project_path,
        spec_globs=cfg.spec_watch_globs,
        model_tier=cfg.default_model,
        force=req.force,
    )
    _refresh_state_snapshot(last_event=res.message)
    send_ipc_command("refresh", {})
    return res


@router.post("/autonomous/cycle", response_model=models.AutonomousCycleResponse)
async def run_autonomous_cycle_endpoint(
    req: Optional[models.AutonomousCycleRequest] = None,
) -> models.AutonomousCycleResponse:
    """Executes one autonomous triage & dispatch cycle (spec sync -> feature work -> codebase improvement)."""
    cfg = load_sidecar_config(CONFIG_FILE)
    project_path = ((req.project_path if req else None) or cfg.active_project or "").strip()
    use_agent = (
        req.use_selector_agent
        if (req and req.use_selector_agent is not None)
        else cfg.autonomous_use_selector_agent
    )
    force_spec = req.force_spec_check if req else False

    res = orchestrator.run_autonomous_cycle(
        project_path,
        use_selector_agent=use_agent,
        spec_watch_enabled=cfg.spec_watch_enabled,
        spec_globs=cfg.spec_watch_globs,
        model_tier=cfg.default_model,
        improve_cooldown_minutes=cfg.improve_cooldown_minutes,
        force_spec_check=force_spec,
        max_concurrent_per_project=cfg.max_concurrent_per_project,
        use_worktrees=cfg.use_worktrees,
        worktree_root=cfg.worktree_root,
        cartographer_enabled=cfg.cartographer_enabled,
        issue_creation_enabled=cfg.issue_creation_enabled,
        code_improve_enabled=cfg.code_improve_enabled,
        validity_check_enabled=cfg.validity_check_enabled,
        validity_check_model=cfg.validity_check_model,
        use_swarm=cfg.use_swarm,
    )
    _refresh_state_snapshot(last_event=res.message)
    send_ipc_command("refresh", {})
    return res


@router.get("/autonomous/decisions", response_model=list[models.AutonomousDecision])
async def list_autonomous_decisions(
    project_path: Optional[str] = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
) -> list[models.AutonomousDecision]:
    """Returns recent autonomous triage/selection decisions."""
    cfg = load_sidecar_config(CONFIG_FILE)
    return repo.list_decisions(project_path or cfg.active_project or None, limit=limit)


@router.post("/autonomous/decisions", response_model=models.AutonomousDecision, status_code=201)
async def create_autonomous_decision(
    req: models.AutonomousDecisionCreateRequest,
) -> models.AutonomousDecision:
    """Allows the issue-selector agent to record a structured autonomous decision."""
    cfg = load_sidecar_config(CONFIG_FILE)
    project_path = (req.project_path or cfg.active_project or "").strip()
    dec = repo.record_decision(
        project_path,
        mode=req.mode,
        action_taken=req.action_taken,
        selected_issue_id=req.selected_issue_id,
        conversation_id=req.conversation_id,
        spec_hash=req.spec_hash,
        rationale=req.rationale,
    )
    _refresh_state_snapshot(last_event=f"Selector [{dec.mode}]: {dec.rationale[:80]}")
    return dec


@router.get("/quota/status", response_model=models.QuotaPauseState)
async def get_quota_status() -> models.QuotaPauseState:
    """Returns current quota exhaustion circuit-breaker state."""
    return orchestrator.get_quota_pause_state()


@router.post("/quota/resume", response_model=models.QuotaPauseState)
async def resume_from_quota_pause() -> models.QuotaPauseState:
    """Clears the quota pause and resumes any issues that were paused waiting for quota refill."""
    cfg = load_sidecar_config(CONFIG_FILE)
    resumed = orchestrator.resume_paused_issues(
        cfg.active_project,
        max_concurrent_per_project=cfg.max_concurrent_per_project,
        use_worktrees=cfg.use_worktrees,
        worktree_root=cfg.worktree_root,
        use_swarm=cfg.use_swarm,
    )
    cleared = orchestrator.get_quota_pause_state()
    note = (
        f"Resumed execution after quota pause ({len(resumed)} issue(s) resumed)"
        if resumed
        else "Resumed execution after quota pause"
    )
    _refresh_state_snapshot(last_event=note)
    send_ipc_command("refresh", {})
    return cleared


@router.get("/quota/estimate", response_model=models.QuotaCapacityEstimate)
async def get_running_quota_estimate() -> models.QuotaCapacityEstimate:
    """Returns the latest persisted running quota-to-token capacity estimate."""
    raw = repo.get_meta("quota_capacity_estimate")
    if raw:
        try:
            return models.QuotaCapacityEstimate.model_validate_json(raw)
        except Exception:
            pass
    return models.QuotaCapacityEstimate(quota_pct_before=0.0, quota_pct_after=0.0, quota_pct_used=0.0)


@router.get("/issues/{issue_id}/quota-estimate", response_model=models.QuotaCapacityEstimate)
async def get_issue_quota_estimate(
    issue_id: str,
    quota_pct_before: float = Query(..., ge=0.0, le=100.0, description="Account quota % before the issue ran"),
    quota_pct_after: Optional[float] = Query(default=None, ge=0.0, le=100.0, description="Account quota % after (defaults to live quota)"),
) -> models.QuotaCapacityEstimate:
    """Estimates total and remaining token capacity (in, out, cached) from an issue's token usage and quota % delta."""
    detail = orchestrator.get_issue_detail(issue_id)
    if not detail:
        raise HTTPException(status_code=404, detail=f"Issue {issue_id} not found")
    after_pct = quota_pct_after
    if after_pct is None:
        live = orchestrator.get_quota_pause_state().account_quota_pct
        if live is None:
            raise HTTPException(status_code=503, detail="Live account quota unavailable; pass quota_pct_after explicitly")
        after_pct = live
    usage = repo.get_issue_token_usage(issue_id)
    in_tok = usage.input_tokens if usage else 0
    out_tok = usage.output_tokens if usage else 0
    cache_tok = usage.cache_read_tokens if usage else 0
    return estimate_quota_capacity(
        quota_pct_before=quota_pct_before,
        quota_pct_after=after_pct,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cache_read_tokens=cache_tok,
    )


@router.get("/issues/{issue_id}", response_model=models.IssueDetailResponse)
async def get_issue_detail(issue_id: str) -> models.IssueDetailResponse:
    """Retrieves full issue metadata, audit event timeline, and workflow run history."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    issue = diagram_orchestrator.reconcile_issue_diagram(issue, persist=True)
    issue = _sync_issue_tokens_for_detail(issue)
    events = repo.list_events(issue_id)
    runs = repo.list_runs(issue_id)
    return models.IssueDetailResponse(issue=issue, events=events, runs=runs)


@router.get("/issues/{issue_id}/tokens", response_model=models.IssueTokenBreakdownResponse)
async def get_issue_tokens(issue_id: str) -> models.IssueTokenBreakdownResponse:
    """Returns an issue's token summary with per-conversation attribution."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    _sync_issue_tokens_for_detail(issue)
    breakdown = repo.get_issue_token_breakdown(issue_id)
    if breakdown is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    return breakdown


@router.get(
    "/issues/{issue_id}/tokens/analytics",
    response_model=models.IssueTokenAnalyticsResponse,
)
async def get_issue_token_analytics(
    issue_id: str,
    conversation_id: Optional[str] = Query(
        default=None,
        description="Optional conversation_id to filter step, phase, tool, and driver analytics",
    ),
) -> models.IssueTokenAnalyticsResponse:
    """Returns granular step, phase, tool, output-driver, and bottleneck token analytics."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    should_sync = _is_active_for_tokens(issue) or (
        issue.token_usage.last_synced_at is None and _has_any_conversation(issue)
    )
    analytics = await asyncio.to_thread(
        _token_tracker().get_issue_token_analytics,
        issue_id,
        conversation_id=conversation_id,
        sync=should_sync,
    )
    if analytics is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    return analytics


@router.get("/tokens/live", response_model=models.LiveIssueTokensResponse)
async def get_live_tokens(
    project_path: Optional[str] = Query(default=None, description="Filter by project path"),
    all_projects: bool = Query(default=False, description="Include issues across all projects"),
    include_recent_seconds: int = Query(default=15, ge=0, le=3600),
) -> models.LiveIssueTokensResponse:
    """Syncs active issues and returns live token snapshots."""
    cfg = load_sidecar_config(CONFIG_FILE)
    target = project_path if project_path is not None else cfg.active_project
    snapshot = repo.list_live_issue_tokens(
        project_path=target,
        include_all_projects=all_projects,
        include_recent_seconds=include_recent_seconds,
    )
    active_ids = [
        it.issue_id
        for it in snapshot.items
        if it.status in (models.IssueStatus.PLANNING, models.IssueStatus.IMPLEMENTING)
        or it.diagram_status == models.DiagramStatus.GENERATING
    ]
    if not active_ids:
        return snapshot
    tracker = _token_tracker()
    for iid in active_ids:
        try:
            tracker.sync_issue_tokens(iid)
        except Exception:
            pass
    return repo.list_live_issue_tokens(
        project_path=target,
        include_all_projects=all_projects,
        include_recent_seconds=include_recent_seconds,
    )


@router.get("/issues/{issue_id}/dependencies", response_model=models.DependencyListResponse)
async def get_issue_dependencies(issue_id: str) -> models.DependencyListResponse:
    """Returns incoming and outgoing hard dependencies for an issue."""
    deps = repo.get_dependencies(issue_id)
    if deps is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    return deps


@router.post("/issues/{issue_id}/dependencies", response_model=models.IssueDependency, status_code=201)
async def add_issue_dependency(
    issue_id: str,
    req: models.DependencyAddRequest,
) -> models.IssueDependency:
    """Adds a hard dependency edge (issue_id depends on req.depends_on_id) with cycle detection."""
    try:
        dep = repo.add_dependency(
            issue_id,
            req.depends_on_id,
            source=req.source,
            rationale=req.rationale,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except DependencyCycleError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=f"Linked {dep.issue_id} -> {dep.depends_on_id}")
    return dep


@router.delete("/issues/{issue_id}/dependencies/{depends_on_id}", response_model=models.ActionResponse)
async def delete_issue_dependency(issue_id: str, depends_on_id: str) -> models.ActionResponse:
    """Removes a hard dependency edge between two issues."""
    removed = repo.remove_dependency(issue_id, depends_on_id)
    if not removed:
        raise HTTPException(
            status_code=404,
            detail=f"Dependency {issue_id} -> {depends_on_id} not found",
        )
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=f"Unlinked {issue_id} -> {depends_on_id}")
    return models.ActionResponse(
        status="ok",
        action="delete_dependency",
        dispatched=True,
        message=f"Removed dependency {issue_id} -> {depends_on_id}",
    )


@router.patch("/issues/{issue_id}", response_model=models.Issue)
async def update_issue(issue_id: str, req: models.IssueUpdateRequest) -> models.Issue:
    """Updates an existing issue's fields or status."""
    updated = repo.update_issue(issue_id, req)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    cfg = load_sidecar_config(CONFIG_FILE)
    _refresh_state_snapshot(last_event=f"Updated {updated.id}")
    if cfg.auto_queue_enabled and updated.status == models.IssueStatus.READY:
        if not send_ipc_command("refresh", {}):
            if updated.project_path:
                orchestrator.dispatch_next_auto_queue(
                    updated.project_path,
                    max_concurrent_per_project=cfg.max_concurrent_per_project,
                    use_worktrees=cfg.use_worktrees,
                    worktree_root=cfg.worktree_root,
                    validity_check_enabled=cfg.validity_check_enabled,
                    validity_check_model=cfg.validity_check_model,
                    use_swarm=cfg.use_swarm,
                )
                updated = repo.get_issue(updated.id) or updated
                _refresh_state_snapshot()
    return updated


@router.delete("/issues/{issue_id}", response_model=models.ActionResponse)
async def delete_issue(issue_id: str) -> models.ActionResponse:
    """Deletes an issue and its associated events and workflow runs."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    if issue.status in (models.IssueStatus.PLANNING, models.IssueStatus.IMPLEMENTING):
        orchestrator.cancel_issue(issue_id, reason="Cancelled prior to deletion")
    orchestrator.cleanup_issue_worktree(issue.project_path, issue.worktree_path)
    diagram_orchestrator.cleanup_issue_diagram(issue_id)
    repo.delete_issue(issue_id)
    _refresh_state_snapshot(last_event=f"Deleted {issue_id}")
    return models.ActionResponse(
        status="ok",
        action="delete_issue",
        dispatched=True,
        message=f"Deleted issue {issue_id}",
    )


@router.post("/issues/{issue_id}/start", response_model=models.ActionResponse)
async def start_issue_workflow(
    issue_id: str,
    req: Optional[models.DispatchIssueRequest] = None,
) -> models.ActionResponse:
    """Manually dispatches an issue to the two-stage (/new -> /full-flow) workflow."""
    cfg = load_sidecar_config(CONFIG_FILE)
    model_override = req.model_tier if req else None
    stop_override = req.stop_phase if req else None
    skip_validity = req.skip_validity_check if req else False

    res = orchestrator.start_issue(
        issue_id,
        default_project=cfg.active_project,
        model_override=model_override,
        stop_phase_override=stop_override,
        trigger_source="manual",
        max_concurrent_per_project=cfg.max_concurrent_per_project,
        use_worktrees=cfg.use_worktrees,
        worktree_root=cfg.worktree_root,
        validity_check_enabled=cfg.validity_check_enabled,
        validity_check_model=cfg.validity_check_model,
        skip_validity_check=skip_validity,
        use_swarm=cfg.use_swarm,
    )
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "quota_paused":
        raise HTTPException(status_code=429, detail=res.message)
    if res.status == "error":
        raise HTTPException(status_code=409, detail=res.message)
    return res


@router.post("/issues/{issue_id}/steer", response_model=models.ActionResponse)
async def steer_issue_workflow(
    issue_id: str,
    req: models.SteerIssueRequest,
) -> models.ActionResponse:
    """Sends a live steering/interrupt message into an active issue's conversation."""
    res = orchestrator.steer_issue(issue_id, req.message)
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "error":
        raise HTTPException(status_code=400, detail=res.message)
    return res


@router.post("/issues/{issue_id}/cancel", response_model=models.ActionResponse)
async def cancel_issue_workflow(issue_id: str) -> models.ActionResponse:
    """Cancels an active workflow run and frees the project concurrency slot."""
    res = orchestrator.cancel_issue(issue_id)
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "error":
        code = 404 if "not found" in res.message.lower() else 409
        raise HTTPException(status_code=code, detail=res.message)
    return res


@router.post("/issues/{issue_id}/resume", response_model=models.ActionResponse)
async def resume_issue_workflow(
    issue_id: str,
    req: Optional[models.ResumeIssueRequest] = None,
) -> models.ActionResponse:
    """Resumes a stopped, paused, failed, or cancelled issue in its existing conversation."""
    cfg = load_sidecar_config(CONFIG_FILE)
    res = orchestrator.resume_issue(
        issue_id,
        message=req.message if req else None,
        default_project=cfg.active_project,
        max_concurrent_per_project=cfg.max_concurrent_per_project,
        use_worktrees=cfg.use_worktrees,
        worktree_root=cfg.worktree_root,
        use_swarm=cfg.use_swarm,
    )
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "error":
        raise HTTPException(status_code=400, detail=res.message)
    return res


@router.post("/issues/{issue_id}/retry", response_model=models.ActionResponse)
async def retry_issue_workflow(
    issue_id: str,
    req: Optional[models.RetryIssueRequest] = None,
) -> models.ActionResponse:
    """Moves a failed or cancelled issue back to Ready and optionally starts it immediately."""
    cfg = load_sidecar_config(CONFIG_FILE)
    auto_start = req.auto_start if req else False
    res = orchestrator.retry_issue(
        issue_id,
        auto_start=auto_start,
        default_project=cfg.active_project,
        use_swarm=cfg.use_swarm,
    )
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "error":
        raise HTTPException(status_code=400, detail=res.message)
    return res


@router.get("/issues/{issue_id}/transcript", response_model=models.TranscriptResponse)
async def get_issue_transcript(
    issue_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
) -> models.TranscriptResponse:
    """Returns normalized live transcript steps for GravitronUI.ChatStream."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    return orchestrator.get_issue_transcript(issue_id, limit=limit)


@router.get("/issues/{issue_id}/diagram", response_class=HTMLResponse)
async def get_issue_diagram(issue_id: str) -> HTMLResponse:
    """Serves the generated standalone Archify HTML diagram for an issue."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    issue = diagram_orchestrator.reconcile_issue_diagram(issue, persist=True)
    html_file = diagram_orchestrator.resolve_diagram_file(issue)
    if html_file is None:
        raise HTTPException(
            status_code=404,
            detail=f"Diagram not available for '{issue_id}' (status={issue.diagram_status.value})",
        )
    content = html_file.read_text(encoding="utf-8", errors="replace")
    return HTMLResponse(
        content=content,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@router.get("/issues/{issue_id}/diagram/status", response_model=models.DiagramStatusResponse)
async def get_issue_diagram_status(issue_id: str) -> models.DiagramStatusResponse:
    """Returns structured status metadata for an issue's Archify diagram."""
    issue = repo.get_issue(issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    issue = diagram_orchestrator.reconcile_issue_diagram(issue, persist=True)
    html_file = diagram_orchestrator.resolve_diagram_file(issue)
    diagram_url = (
        f"/api/plugins/todo-issues/issues/{issue.id}/diagram"
        if (issue.diagram_status == models.DiagramStatus.READY and html_file is not None)
        else None
    )
    return models.DiagramStatusResponse(
        issue_id=issue.id,
        diagram_status=issue.diagram_status,
        diagram_type=issue.diagram_type,
        diagram_path=issue.diagram_path,
        diagram_url=diagram_url,
        diagram_conversation_id=issue.diagram_conversation_id,
        diagram_error=issue.diagram_error,
        diagram_updated_at=issue.diagram_updated_at,
    )


@router.post("/issues/{issue_id}/diagram/generate", response_model=models.ActionResponse)
async def generate_issue_diagram(
    issue_id: str,
    req: Optional[models.DiagramGenerateRequest] = None,
) -> models.ActionResponse:
    """Manually triggers or regenerates an Archify diagram for an issue."""
    cfg = load_sidecar_config(CONFIG_FILE)
    model_override = (req.model_tier if req else None) or cfg.diagram_model or cfg.default_model
    force = req.force if req else True
    preferred_type = req.diagram_type.value if (req and req.diagram_type) else None

    res = diagram_orchestrator.dispatch_diagram(
        issue_id,
        model_tier=model_override,
        force=force,
        preferred_type=preferred_type,
        archify_enabled=cfg.workflow.archify_enabled,
        archify_dir=cfg.workflow.archify_dir,
    )
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event=res.message)
    if res.status == "quota_paused":
        raise HTTPException(status_code=429, detail=res.message)
    if res.status == "disabled":
        raise HTTPException(status_code=400, detail=res.message)
    if res.status == "error":
        code = 404 if "not found" in res.message.lower() else 500
        raise HTTPException(status_code=code, detail=res.message)
    return res


@router.post("/issues/{issue_id}/diagram/complete", response_model=models.Issue)
async def complete_issue_diagram(
    issue_id: str,
    req: models.DiagramCompleteRequest,
) -> models.Issue:
    """Callback endpoint for the Archify agent to report completion or failure."""
    updated = diagram_orchestrator.complete_diagram(issue_id, req)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Issue '{issue_id}' not found")
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(
        last_event=f"Diagram {updated.diagram_status.value} for {updated.id}"
    )
    return updated


@router.post("/action", response_model=models.ActionResponse)
async def dispatch_action(req: models.ActionRequest) -> models.ActionResponse:
    """Generic Gravitron IPC action endpoint supporting UI steering controls."""
    cfg = load_sidecar_config(CONFIG_FILE)
    action = req.action
    payload = req.payload

    if action == "start_issue":
        issue_id = str(payload.get("issue_id") or "")
        model_raw = payload.get("model_tier")
        stop_raw = payload.get("stop_phase")
        skip_validity = bool(payload.get("skip_validity_check", False))
        res = orchestrator.start_issue(
            issue_id,
            default_project=cfg.active_project,
            model_override=models.model_id_str(model_raw, default="") or None if model_raw else None,
            stop_phase_override=models.FlowStopPhase(stop_raw) if stop_raw else None,
            max_concurrent_per_project=cfg.max_concurrent_per_project,
            use_worktrees=cfg.use_worktrees,
            worktree_root=cfg.worktree_root,
            validity_check_enabled=cfg.validity_check_enabled,
            validity_check_model=cfg.validity_check_model,
            skip_validity_check=skip_validity,
            use_swarm=cfg.use_swarm,
        )
        send_ipc_command("refresh", {})
        _refresh_state_snapshot(last_event=res.message)
        return res

    if action == "steer_issue":
        issue_id = str(payload.get("issue_id") or "")
        msg = str(payload.get("message") or "")
        res = orchestrator.steer_issue(issue_id, msg)
        send_ipc_command("refresh", {})
        _refresh_state_snapshot(last_event=res.message)
        return res

    if action == "cancel_issue":
        issue_id = str(payload.get("issue_id") or "")
        reason = str(payload.get("reason") or "Cancelled by user")
        res = orchestrator.cancel_issue(issue_id, reason=reason)
        send_ipc_command("refresh", {})
        _refresh_state_snapshot(last_event=res.message)
        return res

    if action == "retry_issue":
        issue_id = str(payload.get("issue_id") or "")
        auto_start = bool(payload.get("auto_start", False))
        res = orchestrator.retry_issue(
            issue_id,
            auto_start=auto_start,
            default_project=cfg.active_project,
            use_swarm=cfg.use_swarm,
        )
        send_ipc_command("refresh", {})
        _refresh_state_snapshot(last_event=res.message)
        return res

    if action == "toggle_auto_queue":
        enabled = bool(payload.get("enabled", not cfg.auto_queue_enabled))
        cfg.auto_queue_enabled = enabled
        save_sidecar_config(cfg, CONFIG_FILE)
        dispatched = send_ipc_command("toggle_auto_queue", {"enabled": enabled})
        if not dispatched and enabled and cfg.active_project:
            orchestrator.dispatch_next_auto_queue(
                cfg.active_project,
                max_concurrent_per_project=cfg.max_concurrent_per_project,
                use_worktrees=cfg.use_worktrees,
                worktree_root=cfg.worktree_root,
                validity_check_enabled=cfg.validity_check_enabled,
                validity_check_model=cfg.validity_check_model,
                use_swarm=cfg.use_swarm,
            )
        label = "ENABLED" if enabled else "DISABLED"
        _refresh_state_snapshot(last_event=f"Auto-queue {label}")
        return models.ActionResponse(
            status="ok",
            action=action,
            dispatched=dispatched,
            message=f"Auto-queue {label}",
        )

    if action == "set_project":
        project_path = str(payload.get("project_path") or payload.get("repo_path") or "").strip()
        if not project_path or not Path(project_path).is_dir():
            return models.ActionResponse(
                status="error",
                action=action,
                dispatched=False,
                message=f"Invalid project path: {project_path}",
            )
        cfg.active_project = project_path
        save_sidecar_config(cfg, CONFIG_FILE)
        dispatched = send_ipc_command("set_project", {"project_path": project_path})
        _refresh_state_snapshot(last_event=f"Active project set to {Path(project_path).name}")
        return models.ActionResponse(
            status="ok",
            action=action,
            dispatched=dispatched,
            message=f"Active project set to {project_path}",
        )

    if action in ("tick", "advance_runs"):
        transitions = orchestrator.advance_active_runs(
            stage_timeout_minutes=cfg.stage_timeout_minutes,
            use_worktrees=cfg.use_worktrees,
            worktree_root=cfg.worktree_root,
            use_swarm=cfg.use_swarm,
            fresh_stage2_conversation=cfg.fresh_stage2_conversation,
            min_swarm_tasks=cfg.min_swarm_tasks,
        )
        transitions.extend(orchestrator.advance_active_analyzers())
        if cfg.auto_queue_enabled and cfg.active_project:
            auto_res = orchestrator.dispatch_next_auto_queue(
                cfg.active_project,
                max_concurrent_per_project=cfg.max_concurrent_per_project,
                use_worktrees=cfg.use_worktrees,
                worktree_root=cfg.worktree_root,
                validity_check_enabled=cfg.validity_check_enabled,
                validity_check_model=cfg.validity_check_model,
                use_swarm=cfg.use_swarm,
            )
            if auto_res:
                transitions.append(auto_res.message)
        msg = "; ".join(transitions) if transitions else "Checked active runs"
        _refresh_state_snapshot(last_event=msg)
        return models.ActionResponse(
            status="ok",
            action=action,
            dispatched=True,
            message=msg,
        )

    dispatched = send_ipc_command(action, payload)
    _refresh_state_snapshot()
    return models.ActionResponse(
        status="ok" if dispatched else "local",
        action=action,
        dispatched=dispatched,
        message=f"Dispatched '{action}' via IPC" if dispatched else f"Handled '{action}' locally",
    )


def _parse_file_target(raw_path: str, explicit_line: Optional[int] = None) -> tuple[Path, Optional[int]]:
    """Backward-compatible wrapper delegating to shared.transcript.parse_file_target."""
    try:
        return _shared_parse_file_target(raw_path, explicit_line)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects")
async def list_projects() -> dict:
    """Returns known project paths for standalone/sidecar UIs without Gravitron Hub."""
    cfg = load_sidecar_config(CONFIG_FILE)
    known = repo.list_known_issue_projects()
    if cfg.active_project and cfg.active_project not in known:
        known.insert(0, cfg.active_project)
    return {"projects": [{"path": p} for p in known]}


@router.get("/runtime-info")
async def get_runtime_info_endpoint() -> dict:
    """Returns active web app URL, API base, data directory, and daemon state."""
    return {
        "web_url": get_runtime_web_url(),
        "api_base": get_runtime_api_base(),
        "data_dir": str(DATA_DIR),
        "daemon_running": is_daemon_alive(),
        "scheduler_paused": _scheduler_paused,
    }


@router.post("/start", response_model=models.ActionResponse)
async def start_scheduler() -> models.ActionResponse:
    """Resumes the in-process background scheduler (or pings external daemon)."""
    global _scheduler_paused
    _scheduler_paused = False
    send_ipc_command("refresh", {})
    _refresh_state_snapshot(last_event="Scheduler resumed")
    return models.ActionResponse(
        status="ok",
        action="start",
        dispatched=True,
        message="Todo Issues scheduler running",
    )


@router.post("/stop", response_model=models.ActionResponse)
async def stop_scheduler() -> models.ActionResponse:
    """Pauses the in-process background scheduler without killing the web UI server."""
    global _scheduler_paused
    _scheduler_paused = True
    _refresh_state_snapshot(last_event="Scheduler paused")
    return models.ActionResponse(
        status="ok",
        action="stop",
        dispatched=True,
        message="Todo Issues scheduler paused",
    )


@router.post("/open-file", response_model=OpenFileResponse)
async def open_file_in_ide(req: OpenFileRequest) -> OpenFileResponse:
    """Attempt to open a local file in Antigravity IDE, VS Code, or xdg-open (delegates to shared.transcript)."""
    try:
        return _shared_open_file_in_ide(req.path, req.line)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
