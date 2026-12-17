#!/usr/bin/env python3
"""
Autonomous Background Sidecar Daemon for Todo Issues (todo-issues).
Pure-asyncio supervisor for modular multi-stage workflow execution and auto-queue.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from gravitron_sdk import (
    Agent,
    AgentAPIAgentConfig,
    TriggerContext,
    every,
    on_ipc_message,
)

SIDECAR_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SIDECAR_DIR.parent

if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from todo_issues_core import (
    CONFIG_FILE,
    DATA_DIR,
    DB_PATH,
    IPC_SOCKET,
    STATE_FILE,
    load_sidecar_config,
    load_sidecar_state,
    migrate_legacy_data_if_needed,
    models,
    save_sidecar_config,
    save_sidecar_state,
)
from todo_issues_core.diagram_orchestrator import DiagramOrchestrator
from todo_issues_core.storage import IssueRepository
from todo_issues_core.tokens import IssueTokenTracker
from todo_issues_core.workflow import WorkflowOrchestrator

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = DATA_DIR / "todo-issues.log"
PID_FILE = DATA_DIR / "todo-issues.pid"

logger = logging.getLogger("todo_issues.daemon")
logger.setLevel(logging.INFO)
_fmt = logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
_fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
_fh.setFormatter(_fmt)
logger.addHandler(_fh)
if sys.stdout.isatty():
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(_fmt)
    logger.addHandler(_sh)


class TodoIssuesDaemon:
    """Encapsulates sidecar state synchronization, IPC handling, and workflow ticks."""

    def __init__(
        self,
        repo: IssueRepository | None = None,
        orchestrator: WorkflowOrchestrator | None = None,
        diagram_orchestrator: DiagramOrchestrator | None = None,
        config_path: Path = CONFIG_FILE,
        state_path: Path = STATE_FILE,
    ):
        self.repo = repo or IssueRepository(DB_PATH)
        self.orchestrator = orchestrator or WorkflowOrchestrator(self.repo)
        self.diagram_orchestrator = diagram_orchestrator or DiagramOrchestrator(
            self.repo, workflow_orchestrator=self.orchestrator
        )
        self.token_tracker = IssueTokenTracker(
            self.repo, brain_dirs=getattr(self.orchestrator, "_brain_dirs", None)
        )
        self.config_path = config_path
        self.state_path = state_path
        self.config = load_sidecar_config(self.config_path)
        self.state = load_sidecar_state(self.state_path)
        self.state.status = "RUNNING"
        self.state.active_project = self.config.active_project
        self.state.auto_queue_enabled = self.config.auto_queue_enabled

    def sync_state(self, last_event: str | None = None) -> models.SidecarState:
        """Refreshes active runs and issue counts from SQLite and writes state.json atomically."""
        self.config = load_sidecar_config(self.config_path)
        quota_pause = self.orchestrator.get_quota_pause_state()
        self.state.quota_pause = quota_pause
        self.state.status = "PAUSED" if quota_pause.paused else "RUNNING"
        self.state.active_project = self.config.active_project
        self.state.auto_queue_enabled = self.config.auto_queue_enabled
        self.state.post_pr_hooks_enabled = self.config.post_pr_hooks_enabled
        self.state.autonomous_mode_enabled = self.config.autonomous_mode_enabled
        if last_event:
            self.state.last_event = last_event
        elif quota_pause.paused:
            self.state.last_event = f"PAUSED (Quota Exhausted): {(quota_pause.reason or '')[:90]}"

        active_runs_list = self.repo.get_active_runs()
        self.state.active_runs = {r.issue_id: r for r in active_runs_list}
        self.state.active_analyzers = self.repo.get_active_analyzer_runs()
        self.state.issue_counts = self.repo.get_status_counts(self.config.active_project or None)
        recent_prs = self.repo.list_processed_prs(self.config.active_project or None, limit=1)
        if recent_prs:
            self.state.last_processed_pr_sha = recent_prs[0].merge_sha
        if self.config.active_project:
            self.state.last_spec_hash = self.repo.get_meta(f"last_seen_spec_hash:{self.config.active_project}")
        recent_decisions = self.repo.list_decisions(self.config.active_project or None, limit=1)
        if recent_decisions:
            self.state.last_decision = recent_decisions[0]
            self.state.autonomous_phase = (
                models.AutonomousPhase.QUOTA_PAUSED.value if quota_pause.paused else recent_decisions[0].mode
            )
        save_sidecar_state(self.state, self.state_path)
        return self.state

    async def tick(self, ctx: TriggerContext | None = None) -> None:
        """Periodic heartbeat advancing active runs, watching PRs & specs, and driving autonomous mode."""
        try:
            self.config = load_sidecar_config(self.config_path)
            self.orchestrator.workflow_settings = self.config.workflow
            self.state.cycle_count += 1

            transitions = self.orchestrator.advance_active_runs(
                stage_timeout_minutes=self.config.stage_timeout_minutes,
                use_worktrees=self.config.use_worktrees,
                worktree_root=self.config.worktree_root,
                completion_stall_grace_seconds=self.config.completion_stall_grace_seconds,
                completion_reminder_cooldown_seconds=self.config.completion_reminder_cooldown_seconds,
                max_completion_reminders=self.config.max_completion_reminders,
                post_pr_branch=self.config.post_pr_branch,
                use_swarm=self.config.use_swarm,
                fresh_stage2_conversation=self.config.fresh_stage2_conversation,
                min_swarm_tasks=self.config.min_swarm_tasks,
                workflow=self.config.workflow,
            )
            diagram_transitions = self.diagram_orchestrator.advance_diagram_jobs(
                timeout_minutes=self.config.diagram_timeout_minutes
            )
            transitions.extend(diagram_transitions)
            analyzer_transitions = self.orchestrator.advance_active_analyzers()
            transitions.extend(analyzer_transitions)
            try:
                self.token_tracker.sync_active_issues()
            except Exception as exc:
                logger.warning("Token sync failed during tick: %s", exc)
            event_note: str | None = None
            if transitions:
                event_note = "; ".join(transitions)
                logger.info("Run transitions: %s", event_note)

            if self.orchestrator.maybe_auto_resume_quota_pause(
                self.config.active_project,
                max_concurrent_per_project=self.config.max_concurrent_per_project,
                use_worktrees=self.config.use_worktrees,
                worktree_root=self.config.worktree_root,
                use_swarm=self.config.use_swarm,
            ):
                event_note = "Account quota refilled above 5% — paused issues resumed automatically"
                logger.info(event_note)

            if self.orchestrator.get_quota_pause_state().paused:
                self.sync_state(last_event=event_note)
                return

            if self.config.post_pr_hooks_enabled and self.config.active_project:
                pr_res = self.orchestrator.poll_completed_prs(
                    self.config.active_project,
                    branch=self.config.post_pr_branch,
                    run_code_improve=self.config.post_pr_run_code_improve,
                    run_cartographer=self.config.post_pr_run_cartographer,
                    model_tier=self.config.default_model,
                    cartographer_enabled=self.config.cartographer_enabled,
                    issue_creation_enabled=self.config.issue_creation_enabled,
                    code_improve_enabled=self.config.code_improve_enabled,
                )
                if pr_res is not None and not pr_res.skipped:
                    event_note = pr_res.message
                    logger.info("Post-PR hook triggered: %s", pr_res.message)

            if self.config.autonomous_mode_enabled and self.config.active_project:
                cycle_res = self.orchestrator.run_autonomous_cycle(
                    self.config.active_project,
                    use_selector_agent=self.config.autonomous_use_selector_agent,
                    spec_watch_enabled=self.config.spec_watch_enabled,
                    spec_globs=self.config.spec_watch_globs,
                    model_tier=self.config.default_model,
                    improve_cooldown_minutes=self.config.improve_cooldown_minutes,
                    max_concurrent_per_project=self.config.max_concurrent_per_project,
                    use_worktrees=self.config.use_worktrees,
                    worktree_root=self.config.worktree_root,
                    cartographer_enabled=self.config.cartographer_enabled,
                    issue_creation_enabled=self.config.issue_creation_enabled,
                    code_improve_enabled=self.config.code_improve_enabled,
                    validity_check_enabled=self.config.validity_check_enabled,
                    validity_check_model=self.config.validity_check_model,
                    use_swarm=self.config.use_swarm,
                )
                self.state.autonomous_phase = cycle_res.mode
                if cycle_res.action_taken not in ("busy", "noop", "selector_in_cooldown", "improve_scan_cooldown"):
                    event_note = cycle_res.message
                    logger.info("Autonomous cycle [%s]: %s", cycle_res.mode, cycle_res.message)
            else:
                if (
                    self.config.spec_watch_enabled
                    and self.config.cartographer_enabled
                    and self.config.issue_creation_enabled
                    and self.config.active_project
                ):
                    spec_res = self.orchestrator.poll_spec_changes(
                        self.config.active_project,
                        spec_globs=self.config.spec_watch_globs,
                        model_tier=self.config.default_model,
                    )
                    if spec_res.changed:
                        event_note = spec_res.message
                        logger.info("Spec change detected: %s", spec_res.message)

                if self.config.auto_queue_enabled and self.config.active_project:
                    auto_res = self.orchestrator.dispatch_next_auto_queue(
                        self.config.active_project,
                        max_concurrent_per_project=self.config.max_concurrent_per_project,
                        use_worktrees=self.config.use_worktrees,
                        worktree_root=self.config.worktree_root,
                        validity_check_enabled=self.config.validity_check_enabled,
                        validity_check_model=self.config.validity_check_model,
                        use_swarm=self.config.use_swarm,
                    )
                    if auto_res is not None:
                        event_note = auto_res.message
                        logger.info("Auto-queue dispatch: %s", auto_res.message)

            self.sync_state(last_event=event_note)
        except Exception as exc:
            logger.exception("Error during daemon heartbeat tick: %s", exc)
            self.sync_state(last_event=f"Tick error: {exc}")

    async def handle_ipc(self, raw_cmd: Dict[str, Any], ctx: TriggerContext | None = None) -> models.ActionResponse:
        """Processes typed commands arriving over sidecar/ipc.sock."""
        try:
            cmd = models.IPCCommand.model_validate(raw_cmd)
        except Exception as exc:
            msg = f"Invalid IPC command payload: {exc}"
            logger.warning(msg)
            return models.ActionResponse(status="error", action="invalid", dispatched=False, message=msg)

        action = cmd.action
        payload = cmd.payload
        logger.info("Received IPC command: %s", action)

        if action == "ping":
            self.sync_state(last_event="Ping received")
            return models.ActionResponse(status="ok", action="ping", dispatched=True, message="pong")

        if action in ("refresh", "sync"):
            self.sync_state(last_event="State synchronized")
            return models.ActionResponse(status="ok", action=action, dispatched=True, message="State synchronized")

        if action == "set_project":
            new_proj = str(payload.get("project_path") or payload.get("repo_path") or "").strip()
            if new_proj:
                self.config = load_sidecar_config(self.config_path)
                self.config.active_project = new_proj
                save_sidecar_config(self.config, self.config_path)
                self.sync_state(last_event=f"Active project switched to {Path(new_proj).name or new_proj}")
                return models.ActionResponse(
                    status="ok",
                    action="set_project",
                    dispatched=True,
                    message=f"Active project set to {new_proj}",
                )
            return models.ActionResponse(
                status="error",
                action="set_project",
                dispatched=False,
                message="Missing project_path in payload",
            )

        if action == "toggle_auto_queue":
            enabled = bool(payload.get("enabled", not self.config.auto_queue_enabled))
            self.config = load_sidecar_config(self.config_path)
            self.config.auto_queue_enabled = enabled
            save_sidecar_config(self.config, self.config_path)
            state_label = "ENABLED" if enabled else "DISABLED"
            self.sync_state(last_event=f"Auto-queue {state_label}")
            if enabled and self.config.active_project:
                auto_res = self.orchestrator.dispatch_next_auto_queue(
                    self.config.active_project,
                    max_concurrent_per_project=self.config.max_concurrent_per_project,
                    use_worktrees=self.config.use_worktrees,
                    worktree_root=self.config.worktree_root,
                    validity_check_enabled=self.config.validity_check_enabled,
                    validity_check_model=self.config.validity_check_model,
                    use_swarm=self.config.use_swarm,
                )
                if auto_res:
                    self.sync_state(last_event=auto_res.message)
                    return auto_res
            return models.ActionResponse(
                status="ok",
                action="toggle_auto_queue",
                dispatched=True,
                message=f"Auto-queue {state_label}",
            )

        if action == "start_issue":
            self.config = load_sidecar_config(self.config_path)
            issue_id = str(payload.get("issue_id") or "").strip()
            model_raw = payload.get("model_tier")
            stop_raw = payload.get("stop_phase")
            skip_validity = bool(payload.get("skip_validity_check", False))
            model_override = models.model_id_str(model_raw, default="") or None if model_raw else None
            stop_override = models.FlowStopPhase(stop_raw) if stop_raw else None
            res = self.orchestrator.start_issue(
                issue_id,
                default_project=self.config.active_project,
                model_override=model_override,
                stop_phase_override=stop_override,
                trigger_source="manual",
                max_concurrent_per_project=self.config.max_concurrent_per_project,
                use_worktrees=self.config.use_worktrees,
                worktree_root=self.config.worktree_root,
                validity_check_enabled=self.config.validity_check_enabled,
                validity_check_model=self.config.validity_check_model,
                skip_validity_check=skip_validity,
                use_swarm=self.config.use_swarm,
            )
            self.sync_state(last_event=res.message)
            return res

        if action == "steer_issue":
            issue_id = str(payload.get("issue_id") or "").strip()
            message = str(payload.get("message") or "").strip()
            res = self.orchestrator.steer_issue(issue_id, message)
            self.sync_state(last_event=res.message)
            return res

        if action == "cancel_issue":
            issue_id = str(payload.get("issue_id") or "").strip()
            reason = str(payload.get("reason") or "Cancelled by user").strip()
            res = self.orchestrator.cancel_issue(issue_id, reason=reason)
            self.sync_state(last_event=res.message)
            return res

        if action == "retry_issue":
            self.config = load_sidecar_config(self.config_path)
            issue_id = str(payload.get("issue_id") or "").strip()
            auto_start = bool(payload.get("auto_start", False))
            res = self.orchestrator.retry_issue(
                issue_id,
                auto_start=auto_start,
                default_project=self.config.active_project,
                use_swarm=self.config.use_swarm,
            )
            self.sync_state(last_event=res.message)
            return res

        if action == "generate_diagram":
            self.config = load_sidecar_config(self.config_path)
            issue_id = str(payload.get("issue_id") or "").strip()
            force = bool(payload.get("force", True))
            preferred_type = str(payload.get("diagram_type") or "").strip() or None
            model_raw = payload.get("model_tier")
            model_tier = (
                models.model_id_str(model_raw)
                if model_raw
                else (self.config.diagram_model or self.config.default_model)
            )
            if issue_id:
                res = self.diagram_orchestrator.dispatch_diagram(
                    issue_id,
                    model_tier=model_tier,
                    force=force,
                    preferred_type=preferred_type,
                    archify_enabled=self.config.workflow.archify_enabled,
                    archify_dir=self.config.workflow.archify_dir,
                )
                self.sync_state(last_event=res.message)
                return res
            return models.ActionResponse(
                status="error",
                action="generate_diagram",
                dispatched=False,
                message="Missing issue_id for on-demand Archify diagram generation",
            )

        return models.ActionResponse(
            status="error",
            action=action,
            dispatched=False,
            message=f"Unknown IPC action: {action}",
        )


def build_gravitron_agent(
    daemon: TodoIssuesDaemon,
    *,
    is_paused_fn: Optional[Callable[[], bool]] = None,
    on_tick_complete: Optional[Callable[[], Any]] = None,
    socket_path: Path = IPC_SOCKET,
) -> Agent:
    """Builds the gravitron_sdk Agent hosting the periodic tick and IPC triggers."""
    poll_secs = max(2, int(daemon.config.poll_interval_seconds or 5))
    workspace = daemon.config.active_project or str(PLUGIN_DIR)

    async def _on_tick(ctx: TriggerContext) -> None:
        if is_paused_fn and is_paused_fn():
            return
        await daemon.tick(ctx)
        if on_tick_complete is not None:
            try:
                res = on_tick_complete()
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

    async def _on_ipc(cmd: Dict[str, Any], ctx: TriggerContext) -> None:
        await daemon.handle_ipc(cmd, ctx)

    agent_cfg = AgentAPIAgentConfig(
        model=models.model_id_str(daemon.config.default_model),
        title="Todo Issues Workflow Supervisor",
        active_project=workspace,
        workspaces=[workspace],
        triggers=[
            every(poll_secs, _on_tick),
            on_ipc_message(_on_ipc, socket_path=socket_path),
        ],
    )
    return Agent(agent_cfg)


def main() -> None:
    migrate_legacy_data_if_needed()
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    daemon = TodoIssuesDaemon()
    daemon.sync_state(last_event="Todo Issues Gravitron daemon started")

    agent = build_gravitron_agent(daemon, socket_path=IPC_SOCKET)

    async def _runner() -> None:
        async with agent:
            logger.info(
                "Todo Issues sidecar daemon active (project=%s, auto_queue=%s)",
                daemon.config.active_project or "(unset)",
                daemon.config.auto_queue_enabled,
            )
            while True:
                await asyncio.sleep(1.0)

    try:
        asyncio.run(_runner())
    except KeyboardInterrupt:
        logger.info("Stopping Todo Issues sidecar daemon...")
    finally:
        daemon.state.status = "STOPPED"
        daemon.state.last_event = "Daemon stopped"
        save_sidecar_state(daemon.state, daemon.state_path)
        PID_FILE.unlink(missing_ok=True)
        IPC_SOCKET.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
