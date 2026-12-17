#!/usr/bin/env python3
"""
Non-blocking post-creation Archify diagram orchestrator for Todo Issues.
Dispatches dedicated AgentAPI conversations that invoke the `archify` skill
and save validated standalone HTML diagrams into sidecar/diagrams/<issue_id>/
without dirtying target project repositories or consuming the workflow slot.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from typing import Callable, List, Optional

from . import DIAGRAMS_DIR, PLUGIN_DIR, get_runtime_api_base, models
from .storage import IssueRepository
from .workflow import (
    UUID_PATTERN,
    CommandRunner,
    WorkflowOrchestrator,
    _parse_iso_to_epoch,
    default_command_runner,
    detect_quota_exhaustion,
    resolve_agentapi_binary,
)

logger = logging.getLogger("todo_issues.diagram_orchestrator")

CONFIG_ROOT = PLUGIN_DIR.parent.parent
DEFAULT_ARCHIFY_DIR = CONFIG_ROOT / "skills" / "archify"


def resolve_archify_dir(configured_dir: Optional[str] = None) -> Optional[Path]:
    """Resolves the Archify skill directory from explicit config or standard Antigravity skill roots."""
    candidates: List[Path] = []
    if configured_dir and str(configured_dir).strip():
        candidates.append(Path(str(configured_dir).strip()).expanduser())
    candidates.extend(
        [
            Path.home() / ".gemini" / "config" / "skills" / "archify",
            Path.home() / ".agents" / "skills" / "archify",
            DEFAULT_ARCHIFY_DIR,
        ]
    )
    for cand in candidates:
        if cand.is_dir() and (cand / "SKILL.md").is_file():
            return cand
    return None


def build_archify_diagram_prompt(
    issue: models.Issue,
    output_dir: Path,
    archify_dir: Path = DEFAULT_ARCHIFY_DIR,
    preferred_type: Optional[str] = None,
    api_base: Optional[str] = None,
) -> str:
    """Builds a self-contained prompt invoking the archify skill for an issue."""
    skill_md = archify_dir / "SKILL.md"
    archify_cli = archify_dir / "bin" / "archify.mjs"
    candidate_path = output_dir / "candidate.json"
    html_path = output_dir / "diagram.html"

    has_repo = bool(issue.project_path and Path(issue.project_path).is_dir())
    repo_flag = f" --repo-root {issue.project_path}" if has_repo else ""
    type_guidance = (
        f"Use diagram type `{preferred_type}`."
        if preferred_type
        else (
            "Choose the single best Archify diagram type (`architecture`, `workflow`, "
            "`sequence`, `dataflow`, or `lifecycle`) for this issue."
        )
    )

    lines = [
        f"Generate a polished, validated interactive HTML diagram for Todo Issue {issue.id} using the Archify skill.",
        "",
        "## Issue Details",
        f"- **ID**: {issue.id}",
        f"- **Title**: {issue.title}",
        f"- **Priority**: {issue.priority.value}",
        f"- **Source**: {issue.source_type}",
    ]
    if issue.project_path:
        lines.append(f"- **Target Project**: {issue.project_path}")
    if issue.labels:
        lines.append(f"- **Labels**: {', '.join(issue.labels)}")
    if issue.source_citation:
        lines.append(f"- **Spec Citation**: {issue.source_citation}")
    if issue.target_files:
        lines.append(f"- **Target Files**: {', '.join(issue.target_files)}")
    if issue.description.strip():
        lines.extend(["", "### Description", issue.description.strip()])
    if issue.acceptance_criteria:
        lines.extend(["", "### Acceptance Criteria"])
        for criterion in issue.acceptance_criteria:
            lines.append(f"- {criterion}")

    lines.extend(
        [
            "",
            "## Strict Execution Instructions",
            f"1. Read `{skill_md}` first and follow its fast authoring path.",
            f"2. {type_guidance}",
            (
                f"3. Inspect relevant files in `{issue.project_path}` (read-only) to ground the diagram in real components and flows."
                if has_repo
                else "3. Author the diagram directly from the issue specification above."
            ),
            f"4. Write the candidate JSON to `{candidate_path}` and set `meta.output` to `{html_path}`. "
            "Do NOT write any files inside the target project repository.",
            "5. Run the Archify finalize command until it exits 0:",
            "```bash",
            f"node {archify_cli} finalize <type> {candidate_path} {html_path}{repo_flag} --quality showcase --json",
            "```",
            f"6. After finalize succeeds, notify the Todo Issues API:",
            "```bash",
            f"curl -sS -X POST {(api_base or get_runtime_api_base()).rstrip('/')}/issues/{issue.id}/diagram/complete \\",
            "  -H 'Content-Type: application/json' \\",
            f"  -d '{{\"status\": \"ready\", \"diagram_type\": \"<type>\", \"diagram_path\": \"{html_path}\"}}'",
            "```",
        ]
    )
    return "\n".join(lines)


class DiagramOrchestrator:
    """Coordinates non-blocking Archify diagram generation and monitoring for issues."""

    def __init__(
        self,
        repo: IssueRepository,
        *,
        workflow_orchestrator: Optional[WorkflowOrchestrator] = None,
        diagrams_dir: Path = DIAGRAMS_DIR,
        archify_dir: Path = DEFAULT_ARCHIFY_DIR,
        command_runner: Optional[CommandRunner] = None,
        binary_resolver: Optional[Callable[[], Optional[str]]] = None,
        cli_timeout_seconds: int = 45,
    ):
        self.repo = repo
        self.workflow = workflow_orchestrator or WorkflowOrchestrator(
            repo,
            command_runner=command_runner,
            binary_resolver=binary_resolver,
            cli_timeout_seconds=cli_timeout_seconds,
        )
        self.diagrams_dir = Path(diagrams_dir)
        self.archify_dir = Path(archify_dir)
        self._runner: CommandRunner = command_runner or self.workflow._runner
        self._resolve_binary = binary_resolver or self.workflow._resolve_binary
        self.cli_timeout_seconds = cli_timeout_seconds

    def issue_diagram_dir(self, issue_id: str) -> Path:
        safe_id = "".join(ch for ch in issue_id if ch.isalnum() or ch in ("-", "_"))
        if not safe_id:
            raise ValueError(f"Invalid issue_id for diagram directory: {issue_id!r}")
        return self.diagrams_dir / safe_id

    def resolve_diagram_file(self, issue: models.Issue) -> Optional[Path]:
        """Safely resolves an issue's generated HTML path, preventing path traversal."""
        root = self.diagrams_dir.resolve()
        candidates: List[Path] = []
        if issue.diagram_path:
            candidates.append(Path(issue.diagram_path))
        try:
            candidates.append(self.issue_diagram_dir(issue.id) / "diagram.html")
        except ValueError:
            return None

        for cand in candidates:
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            if resolved.is_relative_to(root) and resolved.is_file():
                return resolved
        return None

    def reconcile_issue_diagram(self, issue: models.Issue, *, persist: bool = True) -> models.Issue:
        """
        Reconciles an issue's diagram metadata with on-disk artifacts under
        sidecar/diagrams/<issue_id>/diagram.html so any pre-existing or externally
        generated diagram is automatically linked and rendered inline in the UI.
        """
        html_file = self.resolve_diagram_file(issue)
        if html_file is None:
            return issue

        output_dir = html_file.parent
        inferred_type = self._infer_diagram_type(output_dir, issue.diagram_type)
        resolved_str = str(html_file)

        if (
            issue.diagram_status != models.DiagramStatus.READY
            or issue.diagram_path != resolved_str
            or (inferred_type and issue.diagram_type != inferred_type)
        ):
            if persist:
                updated = self.repo.update_diagram_state(
                    issue.id,
                    status=models.DiagramStatus.READY,
                    diagram_type=inferred_type,
                    diagram_path=resolved_str,
                    clear_error=True,
                )
                if updated is not None:
                    return updated
            return issue.model_copy(
                update={
                    "diagram_status": models.DiagramStatus.READY,
                    "diagram_type": inferred_type or issue.diagram_type,
                    "diagram_path": resolved_str,
                    "diagram_error": None,
                }
            )
        return issue

    @staticmethod
    def _infer_diagram_type(output_dir: Path, fallback: Optional[str] = None) -> Optional[str]:
        """Infers diagram type from Archify finalize summary or candidate.json."""
        for filename in ("diagram.finalize-summary.json", "candidate.json"):
            fpath = output_dir / filename
            if not fpath.is_file():
                continue
            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                for key in ("diagramType", "type", "mode"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip().lower()
                meta = data.get("meta")
                if isinstance(meta, dict):
                    for key in ("type", "diagramType", "mode"):
                        val = meta.get(key)
                        if isinstance(val, str) and val.strip():
                            return val.strip().lower()
            except Exception:
                continue
        return fallback

    def dispatch_diagram(
        self,
        issue_id: str,
        *,
        model_tier: Optional[models.ModelTierChoice] = None,
        force: bool = False,
        preferred_type: Optional[str] = None,
        archify_enabled: bool = True,
        archify_dir: Optional[str] = None,
    ) -> models.ActionResponse:
        """Dispatches a non-blocking Archify AgentAPI conversation for an issue."""
        if not archify_enabled:
            return models.ActionResponse(
                status="disabled",
                action="generate_diagram",
                dispatched=False,
                message="Archify diagram generation is disabled in workflow settings.",
            )
        resolved_archify = resolve_archify_dir(archify_dir)
        if resolved_archify is not None:
            self.archify_dir = resolved_archify
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return models.ActionResponse(
                status="error",
                action="generate_diagram",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        quota_state = self.workflow.get_quota_pause_state()
        if quota_state.paused:
            return models.ActionResponse(
                status="quota_paused",
                action="generate_diagram",
                dispatched=False,
                message=f"Diagram generation paused — model quota exhausted: {quota_state.reason or 'quota limit reached'}",
                issue=issue,
            )

        if issue.diagram_status == models.DiagramStatus.GENERATING and not force:
            return models.ActionResponse(
                status="ok",
                action="generate_diagram",
                dispatched=False,
                message=f"Diagram generation already in progress for {issue.id}",
                issue=issue,
            )

        if issue.diagram_status == models.DiagramStatus.READY and not force:
            if self.resolve_diagram_file(issue) is not None:
                return models.ActionResponse(
                    status="ok",
                    action="generate_diagram",
                    dispatched=False,
                    message=f"Diagram already ready for {issue.id}",
                    issue=issue,
                )

        binary = self._resolve_binary()
        if not binary:
            msg = "Could not locate the 'agentapi' binary for Archify diagram generation."
            updated = self.repo.update_diagram_state(
                issue.id,
                status=models.DiagramStatus.FAILED,
                error=msg,
                event_type="diagram_failed",
                event_message=msg,
            )
            return models.ActionResponse(
                status="error",
                action="generate_diagram",
                dispatched=False,
                message=msg,
                issue=updated or issue,
            )

        output_dir = self.issue_diagram_dir(issue.id)
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "diagram.html"
        if force and html_path.exists():
            html_path.unlink(missing_ok=True)

        tier = model_tier or issue.model_tier
        prompt = build_archify_diagram_prompt(
            issue,
            output_dir=output_dir,
            archify_dir=self.archify_dir,
            preferred_type=preferred_type,
        )
        cmd = [
            binary,
            "new-conversation",
            f"--model={models.model_id_str(tier)}",
            f"--title=[Archify] {issue.id}: {issue.title[:70]}",
            prompt,
        ]
        cwd = issue.project_path if (issue.project_path and Path(issue.project_path).is_dir()) else str(output_dir)

        result = self._runner(cmd, cwd, self.cli_timeout_seconds)
        match = UUID_PATTERN.search(result.stdout or "")
        if result.returncode != 0 or not match:
            err = (
                result.stderr
                or result.stdout
                or f"agentapi new-conversation exited with code {result.returncode}"
            )
            if detect_quota_exhaustion(err):
                self.workflow.trip_quota_pause(
                    project_path=issue.project_path or "",
                    raw_error=err,
                    source="archify_diagram",
                )
                requeued = self.repo.update_diagram_state(
                    issue.id,
                    status=models.DiagramStatus.PENDING,
                    error=f"Paused (quota exhausted): {err[:220]}",
                    event_type="diagram_quota_paused",
                    event_message=f"Archify diagram generation paused due to quota exhaustion: {err[:220]}",
                )
                return models.ActionResponse(
                    status="quota_paused",
                    action="generate_diagram",
                    dispatched=False,
                    message=f"Diagram generation paused — model quota exhausted: {err[:220]}",
                    issue=requeued or issue,
                )

            failed = self.repo.update_diagram_state(
                issue.id,
                status=models.DiagramStatus.FAILED,
                error=f"Archify dispatch failed: {err}",
                event_type="diagram_failed",
                event_message=f"Archify diagram dispatch failed: {err[:300]}",
            )
            return models.ActionResponse(
                status="error",
                action="generate_diagram",
                dispatched=False,
                message=f"Failed to start Archify diagram for {issue.id}: {err}",
                issue=failed or issue,
            )

        cid = match.group(1)
        updated = self.repo.update_diagram_state(
            issue.id,
            status=models.DiagramStatus.GENERATING,
            diagram_type=preferred_type,
            diagram_path=str(html_path),
            conversation_id=cid,
            clear_error=True,
            event_type="diagram_dispatched",
            event_message=f"Dispatched Archify diagram generation ({models.model_id_str(tier)}) in conversation {cid[:8]}",
        )
        return models.ActionResponse(
            status="ok",
            action="generate_diagram",
            dispatched=True,
            message=f"Started Archify diagram generation for {issue.id} ({cid[:8]})",
            issue=updated or issue,
        )

    def _sync_issue_tokens(self, issue_id: str, *, force: bool = False) -> None:
        """Best-effort token sync; never raises."""
        try:
            self.workflow._token_tracker.sync_issue_tokens(issue_id, force=force)
        except Exception as exc:
            logger.warning("Diagram token sync failed for %s: %s", issue_id, exc)

    def complete_diagram(
        self, issue_id: str, req: models.DiagramCompleteRequest
    ) -> Optional[models.Issue]:
        """Handles explicit completion callback from the Archify agent."""
        result = self._complete_diagram_inner(issue_id, req)
        if result is not None:
            self._sync_issue_tokens(issue_id, force=True)
            return self.repo.get_issue(issue_id) or result
        return result

    def _complete_diagram_inner(
        self, issue_id: str, req: models.DiagramCompleteRequest
    ) -> Optional[models.Issue]:
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return None

        output_dir = self.issue_diagram_dir(issue.id)
        if req.status == models.DiagramStatus.READY:
            candidate_path = Path(req.diagram_path) if req.diagram_path else (output_dir / "diagram.html")
            resolved_root = self.diagrams_dir.resolve()
            try:
                resolved = candidate_path.resolve()
            except OSError:
                resolved = None
            if resolved is None or not resolved.is_relative_to(resolved_root) or not resolved.is_file():
                msg = f"Callback reported ready, but diagram file not found under {output_dir}"
                return self.repo.update_diagram_state(
                    issue.id,
                    status=models.DiagramStatus.FAILED,
                    error=msg,
                    event_type="diagram_failed",
                    event_message=msg,
                )

            inferred_type = req.diagram_type or self._infer_diagram_type(output_dir, issue.diagram_type)
            return self.repo.update_diagram_state(
                issue.id,
                status=models.DiagramStatus.READY,
                diagram_type=inferred_type,
                diagram_path=str(resolved),
                clear_error=True,
                event_type="diagram_ready",
                event_message=f"Archify diagram ready ({inferred_type or 'diagram'})",
            )

        err = req.error_message or "Archify agent reported diagram generation failure"
        return self.repo.update_diagram_state(
            issue.id,
            status=models.DiagramStatus.FAILED,
            error=err,
            event_type="diagram_failed",
            event_message=f"Archify diagram failed: {err[:300]}",
        )

    def advance_diagram_jobs(self, *, timeout_minutes: int = 15) -> List[str]:
        """Polls active Archify diagram jobs, syncing token usage around each pass."""
        try:
            generating_ids = [i.id for i in self.repo.list_generating_diagram_issues()]
        except Exception as exc:
            logger.warning("Listing generating diagrams for token sync failed: %s", exc)
            generating_ids = []
        for iid in generating_ids:
            self._sync_issue_tokens(iid)
        transitions = self._advance_diagram_jobs_inner(timeout_minutes=timeout_minutes)
        for iid in generating_ids:
            if any(t.startswith(f"{iid}:") for t in transitions):
                self._sync_issue_tokens(iid, force=True)
        return transitions

    def _advance_diagram_jobs_inner(self, *, timeout_minutes: int = 15) -> List[str]:
        """Polls active Archify diagram jobs via transcript.jsonl + output file checks."""
        transitions: List[str] = []
        generating = self.repo.list_generating_diagram_issues()
        now_epoch = time.time()

        for issue in generating:
            output_dir = self.issue_diagram_dir(issue.id)
            html_file = self.resolve_diagram_file(issue)

            stage_state = "running"
            detail: Optional[str] = None
            if issue.diagram_conversation_id:
                stage_state, _, detail = self.workflow._inspect_stage_state(
                    issue.diagram_conversation_id, -1
                )

            if stage_state == "error":
                if detect_quota_exhaustion(detail):
                    self.workflow.trip_quota_pause(
                        project_path=issue.project_path or "",
                        raw_error=detail or "Model quota exhausted during Archify generation",
                        source="archify_diagram_transcript",
                    )
                    self.repo.update_diagram_state(
                        issue.id,
                        status=models.DiagramStatus.PENDING,
                        error=f"Paused (quota exhausted): {(detail or '')[:220]}",
                        event_type="diagram_quota_paused",
                        event_message="Archify diagram generation paused due to quota exhaustion",
                    )
                    transitions.append(f"{issue.id}: diagram quota_paused")
                    continue

                reason = f"Archify generation errored: {detail or 'Unknown error'}"
                self.repo.update_diagram_state(
                    issue.id,
                    status=models.DiagramStatus.FAILED,
                    error=reason,
                    event_type="diagram_failed",
                    event_message=reason[:300],
                )
                transitions.append(f"{issue.id}: diagram failed")
                continue

            if stage_state == "completed":
                if html_file is not None:
                    inferred_type = self._infer_diagram_type(output_dir, issue.diagram_type)
                    self.repo.update_diagram_state(
                        issue.id,
                        status=models.DiagramStatus.READY,
                        diagram_type=inferred_type,
                        diagram_path=str(html_file),
                        clear_error=True,
                        event_type="diagram_ready",
                        event_message=f"Archify diagram ready ({inferred_type or 'diagram'})",
                    )
                    transitions.append(f"{issue.id}: diagram ready")
                else:
                    reason = "Archify conversation completed without producing diagram.html"
                    self.repo.update_diagram_state(
                        issue.id,
                        status=models.DiagramStatus.FAILED,
                        error=reason,
                        event_type="diagram_failed",
                        event_message=reason,
                    )
                    transitions.append(f"{issue.id}: diagram failed (missing html)")
                continue

            # Check timeout
            ref_ts = _parse_iso_to_epoch(issue.diagram_updated_at) or _parse_iso_to_epoch(issue.updated_at)
            if ref_ts is not None and (now_epoch - ref_ts) > (timeout_minutes * 60):
                if html_file is not None:
                    inferred_type = self._infer_diagram_type(output_dir, issue.diagram_type)
                    self.repo.update_diagram_state(
                        issue.id,
                        status=models.DiagramStatus.READY,
                        diagram_type=inferred_type,
                        diagram_path=str(html_file),
                        clear_error=True,
                        event_type="diagram_ready",
                        event_message=f"Archify diagram recovered from disk after timeout ({inferred_type or 'diagram'})",
                    )
                    transitions.append(f"{issue.id}: diagram ready (recovered)")
                else:
                    reason = f"Archify diagram generation timed out after {timeout_minutes} minutes"
                    self.repo.update_diagram_state(
                        issue.id,
                        status=models.DiagramStatus.FAILED,
                        error=reason,
                        event_type="diagram_failed",
                        event_message=reason,
                    )
                    transitions.append(f"{issue.id}: diagram failed (timeout)")

        return transitions

    def dispatch_pending_diagrams(
        self,
        *,
        max_concurrent: int = 1,
        model_tier: Optional[models.ModelTierChoice] = None,
        project_path: Optional[str] = None,
    ) -> List[str]:
        """Dispatches queued pending issues up to max_concurrent active diagram jobs."""
        if self.workflow.get_quota_pause_state().paused:
            return []

        active_count = self.repo.count_generating_diagrams()
        available_slots = max(0, max_concurrent - active_count)
        if available_slots <= 0:
            return []

        pending = self.repo.list_pending_diagram_issues(
            project_path=project_path, limit=available_slots
        )
        notes: List[str] = []
        for issue in pending:
            res = self.dispatch_diagram(issue.id, model_tier=model_tier)
            if res.dispatched:
                notes.append(res.message)
            elif res.status == "quota_paused":
                notes.append(res.message)
                break
        return notes

    def cleanup_issue_diagram(self, issue_id: str) -> bool:
        """Safely deletes the per-issue diagram artifact directory."""
        try:
            target = self.issue_diagram_dir(issue_id).resolve()
            root = self.diagrams_dir.resolve()
        except (ValueError, OSError):
            return False
        if not target.is_relative_to(root) or target == root:
            return False
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
            return True
        return False
