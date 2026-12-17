#!/usr/bin/env python3
"""
Strongly typed Pydantic v2 data models for the Todo Issues enriched Gravitron plugin.
Colocated in sidecar/models.py per repository data modeling standards.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import sys
from typing import Annotated, Any, Dict, List, Optional, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from todo_issues_core.transcript.models import (
    OpenFileRequest,
    OpenFileResponse,
    TranscriptFeedResponse,
    TranscriptRecord,
    TranscriptToolCall,
)


def utc_now_iso() -> str:
    """Returns a deterministic UTC ISO-8601 timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class IssueStatus(str, Enum):
    BACKLOG = "backlog"
    READY = "ready"
    PLANNING = "planning"
    IMPLEMENTING = "implementing"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class IssuePriority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


PRIORITY_RANK: Dict[IssuePriority, int] = {
    IssuePriority.CRITICAL: 0,
    IssuePriority.HIGH: 1,
    IssuePriority.MEDIUM: 2,
    IssuePriority.LOW: 3,
}


class ModelTierChoice(str, Enum):
    FLASH_LITE = "flash_lite"
    FLASH = "flash"
    PRO = "pro"


def model_id_str(value: Union[str, ModelTierChoice, None], default: str = "flash") -> str:
    """Coerces a model ID or legacy ModelTierChoice enum to a stripped string."""
    if value is None:
        return default
    raw = value.value if isinstance(value, Enum) else str(value)
    cleaned = raw.strip()
    return cleaned or default


def _validate_model_id(v: Any) -> str:
    if isinstance(v, Enum):
        v = v.value
    if not isinstance(v, str) or not v.strip():
        raise ValueError("Model ID must be a non-empty string (e.g. 'gemini-3.8-flash-high' or 'flash')")
    return v.strip()


def _validate_optional_model_id(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, Enum):
        v = v.value
    if isinstance(v, str):
        cleaned = v.strip()
        return cleaned or None
    raise ValueError("Model ID must be a string or null")


ModelId = Annotated[str, BeforeValidator(_validate_model_id)]
OptionalModelId = Annotated[Optional[str], BeforeValidator(_validate_optional_model_id)]

TOKEN_BUDGET_MILLIONS_PRESETS: tuple[int, ...] = (1, 2, 4, 8, 16, 32, 64)


def _validate_optional_token_budget(v: Any) -> Optional[int]:
    """Coerces optional token budget (in raw tokens) or 'unlimited'/null to Optional[int]."""
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("token_budget must be a positive integer or null (unlimited)")
    if isinstance(v, str):
        cleaned = v.strip().lower()
        if cleaned in ("", "unlimited", "none", "null"):
            return None
        try:
            v = int(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid token_budget value: {v!r}") from exc
    if isinstance(v, int):
        if v < 0:
            raise ValueError("token_budget must be >= 0 (or null for unlimited)")
        if v == 0:
            return None
        return v
    raise ValueError("token_budget must be an integer (raw tokens) or null (unlimited)")


OptionalTokenBudget = Annotated[Optional[int], BeforeValidator(_validate_optional_token_budget)]


class FlowStopPhase(str, Enum):
    FULL = "full"
    QUICK = "quick"
    PHASE_1 = "1"
    PHASE_2 = "2"


class RunStage(str, Enum):
    QUEUED = "queued"
    VALIDATING = "validating"
    NEW = "new"
    FULL_FLOW = "full_flow"
    CLOSEOUT = "closeout"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ValidityVerdict(str, Enum):
    """Structured outcome of the Stage 0 pre-/new validity check."""

    VALID = "valid"
    NEEDS_UPDATE = "needs_update"
    ALREADY_DONE = "already_done"
    OBSOLETE = "obsolete"


def _normalize_validity_verdict(v: Any) -> Any:
    if isinstance(v, str):
        return v.strip().lower().replace("-", "_").replace(" ", "_")
    return v


class ValidityCheckResult(BaseModel):
    """Typed result emitted by the Stage 0 pre-/new validity check agent turn."""

    model_config = ConfigDict(extra="ignore")

    verdict: Annotated[ValidityVerdict, BeforeValidator(_normalize_validity_verdict)]
    rationale: str = Field(default="")
    evidence: List[str] = Field(default_factory=list)
    related_changes: List[str] = Field(default_factory=list)
    updated_context: Optional[str] = Field(default=None)


class WorkflowRunStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AnalyzerKind(str, Enum):
    CODE_IMPROVE = "code-improve"
    CARTOGRAPHER = "next-steps-cartographer"


class AnalyzerRunStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class IssueSourceType(str, Enum):
    MANUAL = "manual"
    CODE_IMPROVE = "code-improve"
    CARTOGRAPHER = "next-steps-cartographer"
    API = "api"


class AutonomousPhase(str, Enum):
    IDLE = "idle"
    SPEC_SYNC = "spec_sync"
    FEATURE_WORK = "feature_work"
    CODE_IMPROVE = "code_improve"
    AGENT_SELECTING = "agent_selecting"
    QUOTA_PAUSED = "quota_paused"


class DiagramStatus(str, Enum):
    NONE = "none"
    PENDING = "pending"
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"


class DiagramType(str, Enum):
    ARCHITECTURE = "architecture"
    WORKFLOW = "workflow"
    SEQUENCE = "sequence"
    DATAFLOW = "dataflow"
    LIFECYCLE = "lifecycle"


class DependencySource(str, Enum):
    """Origin of a hard dependency edge between two issues."""

    MANUAL = "manual"  # added by a human via UI/API
    DECLARED = "declared"  # explicit depends_on on create/update/ingest
    PARSED = "parsed"  # extracted from a 'Depends on:' description line
    INFERRED = "inferred"  # proposed by the dependency-mapper agent


class IssueDependency(BaseModel):
    """A hard dependency edge: `issue_id` cannot start until `depends_on_id` is done."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    depends_on_id: str
    source: DependencySource = Field(default=DependencySource.MANUAL)
    rationale: str = Field(default="")
    created_at: str = Field(default_factory=utc_now_iso)
    issue_title: Optional[str] = Field(default=None, description="Title of the issue on the far side of the edge")
    issue_status: Optional[IssueStatus] = Field(default=None, description="Status of the issue on the far side of the edge")


class QuotaPauseState(BaseModel):
    """Persistent circuit-breaker state tripped when model quota is exhausted."""

    model_config = ConfigDict(extra="ignore")

    paused: bool = Field(default=False)
    paused_at: Optional[str] = Field(default=None)
    reason: Optional[str] = Field(default=None)
    reset_hint: Optional[str] = Field(default=None)
    affected_issue_id: Optional[str] = Field(default=None)
    paused_issue_ids: List[str] = Field(default_factory=list, description="Issues paused cleanly in Ready to be resumed when quota refills")
    source: Optional[str] = Field(default=None)
    notified_desktop: bool = Field(default=False)
    account_quota_pct: Optional[float] = Field(default=None, description="Live remaining account quota percentage (0-100)")
    account_quota_reset_at: Optional[str] = Field(default=None, description="ISO timestamp when the account quota resets")


class QuotaCapacityEstimate(BaseModel):
    """Estimated token capacity of the account quota derived from issue token usage and quota percentage delta."""

    model_config = ConfigDict(extra="ignore")

    quota_pct_before: float = Field(..., ge=0.0, le=100.0)
    quota_pct_after: float = Field(..., ge=0.0, le=100.0)
    quota_pct_used: float = Field(..., ge=0.0, le=100.0)
    issue_input_tokens: int = Field(default=0, ge=0)
    issue_output_tokens: int = Field(default=0, ge=0)
    issue_cache_read_tokens: int = Field(default=0, ge=0)
    issue_total_tokens: int = Field(default=0, ge=0)
    estimated_total_input_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_total_output_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_total_cache_read_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_total_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_remaining_input_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_remaining_output_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_remaining_cache_read_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_remaining_tokens: Optional[int] = Field(default=None, ge=0)


class ConversationTokenRole(str, Enum):
    """Attribution role for a conversation contributing tokens to an issue."""

    MAIN = "main"
    SUBAGENT = "subagent"
    SWARM_WORKER = "swarm_worker"
    DIAGRAM = "diagram"


class IssueTokenUsage(BaseModel):
    """Aggregated token usage summary attached to an Issue."""

    model_config = ConfigDict(extra="ignore")

    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    non_cached_tokens: int = Field(default=0, ge=0)
    conversation_count: int = Field(default=0, ge=0)
    subagent_count: int = Field(default=0, ge=0)
    step_count: int = Field(default=0, ge=0)
    last_synced_at: Optional[str] = Field(default=None)
    is_live: bool = Field(default=False)


class ConversationTokenRecord(BaseModel):
    """Per-conversation token attribution record linked to an issue."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    conversation_id: str
    role: ConversationTokenRole = Field(default=ConversationTokenRole.MAIN)
    agent_name: Optional[str] = Field(default=None)
    parent_conversation_id: Optional[str] = Field(default=None)
    model: Optional[str] = Field(default=None)
    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    step_count: int = Field(default=0, ge=0)
    file_mtime: float = Field(default=0.0, ge=0.0)
    file_size: int = Field(default=0, ge=0)
    updated_at: str = Field(default_factory=utc_now_iso)
    analytics_json: Optional[str] = Field(default=None, exclude=True)


class Issue(BaseModel):
    """Canonical domain model for a tracked work item / issue."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="Human-readable issue identifier (e.g. ISS-001)")
    title: str = Field(..., min_length=1, max_length=240)
    description: str = Field(default="")
    acceptance_criteria: List[str] = Field(default_factory=list)
    status: IssueStatus = Field(default=IssueStatus.BACKLOG)
    priority: IssuePriority = Field(default=IssuePriority.MEDIUM)
    labels: List[str] = Field(default_factory=list)
    project_path: str = Field(default="")
    model_tier: ModelId = Field(default=ModelTierChoice.FLASH.value)
    stop_phase: FlowStopPhase = Field(default=FlowStopPhase.FULL)
    auto_queue_eligible: bool = Field(default=True)
    source_type: str = Field(default=IssueSourceType.MANUAL.value)
    source_ref: Optional[str] = Field(default=None, description="Originating PR number or commit SHA")
    source_citation: Optional[str] = Field(default=None, description="Spec/doc citation (e.g. docs/arch.md#section)")
    dedupe_key: Optional[str] = Field(default=None, description="Deterministic deduplication key")
    target_files: List[str] = Field(default_factory=list, description="Normalized repo-relative target file paths")
    fingerprint: Optional[str] = Field(default=None, description="Computed canonical dedupe fingerprint")
    seen_count: int = Field(default=1, ge=1)
    last_seen_at: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    branch_name: Optional[str] = Field(default=None)
    worktree_path: Optional[str] = Field(default=None)
    pr_number: Optional[int] = Field(default=None, description="Associated GitHub PR number")
    pr_url: Optional[str] = Field(default=None, description="Associated GitHub PR URL")
    current_stage: Optional[RunStage] = Field(default=None)
    last_error: Optional[str] = Field(default=None)
    run_count: int = Field(default=0, ge=0)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    started_at: Optional[str] = Field(default=None)
    completed_at: Optional[str] = Field(default=None)
    diagram_status: DiagramStatus = Field(default=DiagramStatus.NONE)
    diagram_type: Optional[str] = Field(default=None)
    diagram_path: Optional[str] = Field(default=None)
    diagram_conversation_id: Optional[str] = Field(default=None)
    diagram_error: Optional[str] = Field(default=None)
    diagram_updated_at: Optional[str] = Field(default=None)
    depends_on: List[str] = Field(default_factory=list, description="Issue ids this issue requires (hydrated)")
    blocked_by: List[str] = Field(default_factory=list, description="Required issue ids not yet done (hydrated)")
    blocks: List[str] = Field(default_factory=list, description="Issue ids that require this issue (hydrated)")
    feature: Optional[str] = Field(default=None, description="Logical feature or epic grouping for this issue")
    shared_dependency_peers: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Map of prerequisite issue_id -> other open issue IDs that also depend on it (hydrated)",
    )
    token_budget: OptionalTokenBudget = Field(
        default=None,
        description="Optional overall token budget in raw tokens (e.g. 1_000_000..64_000_000); None means unlimited",
    )
    token_usage: IssueTokenUsage = Field(default_factory=IssueTokenUsage)


class IssueEvent(BaseModel):
    """Chronological audit log record attached to an issue."""

    model_config = ConfigDict(extra="ignore")

    id: Optional[int] = Field(default=None)
    issue_id: str
    event_type: str
    message: str
    stage: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    created_at: str = Field(default_factory=utc_now_iso)


class CompletionGateResult(BaseModel):
    """Typed ground-truth verification result for Stage 2 PR merge and worktree deletion."""

    model_config = ConfigDict(extra="ignore")

    passed: bool = Field(default=False)
    pr_merged: bool = Field(default=False)
    worktree_deleted: bool = Field(default=False)
    pr_state: str = Field(
        default="unknown",
        description="'merged' | 'open' | 'closed_unmerged' | 'not_found' | 'unknown' | 'skipped'",
    )
    pr_number: Optional[int] = Field(default=None)
    pr_url: Optional[str] = Field(default=None)
    branch_name: Optional[str] = Field(default=None)
    worktree_path: Optional[str] = Field(default=None)
    missing_items: List[str] = Field(default_factory=list)
    detail: str = Field(default="")
    checked_at: str = Field(default_factory=utc_now_iso)


class WorkflowRun(BaseModel):
    """Tracks a single two-stage (/new -> /full-flow) workflow execution attempt."""

    model_config = ConfigDict(extra="ignore")

    id: str
    issue_id: str
    project_path: str
    worktree_path: Optional[str] = Field(default=None)
    branch_name: Optional[str] = Field(default=None)
    base_commit_sha: Optional[str] = Field(default=None)
    pr_number: Optional[int] = Field(default=None)
    pr_url: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    model_tier: ModelId = Field(default=ModelTierChoice.FLASH.value)
    stop_phase: FlowStopPhase = Field(default=FlowStopPhase.FULL)
    stage: RunStage = Field(default=RunStage.NEW)
    status: WorkflowRunStatus = Field(default=WorkflowRunStatus.RUNNING)
    last_step_index: int = Field(default=-1)
    stage_baseline_step: int = Field(default=-1)
    completion_reminder_count: int = Field(default=0, ge=0)
    last_completion_reminder_at: Optional[str] = Field(default=None)
    started_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    completed_at: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)


class AnalyzerRun(BaseModel):
    """Tracks a background analyzer agent run (Cartographer or Code-Improve)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    kind: AnalyzerKind
    project_path: str
    conversation_id: str
    trigger_source: str = Field(default="post_pr")
    label: str = Field(default="")
    status: AnalyzerRunStatus = Field(default=AnalyzerRunStatus.RUNNING)
    last_step_index: int = Field(default=-1)
    started_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    completed_at: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)


class ProcessedPRRecord(BaseModel):
    """Tracks a completed PR / merge commit already processed by post-PR analyzers."""

    model_config = ConfigDict(extra="ignore")

    id: Optional[int] = Field(default=None)
    project_path: str
    merge_sha: str
    pr_number: Optional[int] = Field(default=None)
    pr_title: str = Field(default="")
    code_improve_cid: Optional[str] = Field(default=None)
    cartographer_cid: Optional[str] = Field(default=None)
    processed_at: str = Field(default_factory=utc_now_iso)


class AutonomousDecision(BaseModel):
    """Audit record of an autonomous triage/selection decision."""

    model_config = ConfigDict(extra="ignore")

    id: Optional[int] = Field(default=None)
    project_path: str
    mode: str = Field(default=AutonomousPhase.IDLE.value)
    action_taken: str = Field(default="noop")
    selected_issue_id: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    spec_hash: Optional[str] = Field(default=None)
    rationale: str = Field(default="")
    created_at: str = Field(default_factory=utc_now_iso)


class DiscoveryToolChoice(str, Enum):
    """Modular codebase discovery tool directive injected into Stage 1 prompts."""

    AUTO = "auto"
    GRAPHIFY = "graphify"
    SIGMAP = "sigmap"
    NONE = "none"


class WorkflowSettings(BaseModel):
    """Modular workflow and external-plugin integration settings."""

    model_config = ConfigDict(extra="ignore")

    stage1_enabled: bool = Field(
        default=True,
        description="When False, skips Stage 1 planning and dispatches Stage 2 directly.",
    )
    stage1_command: str = Field(
        default="/new",
        description="Slash command or prompt prefix for Stage 1 planning (e.g. /new, /plan, or custom workflow).",
    )
    stage1_skill_path: Optional[str] = Field(
        default=None,
        description="Optional path to a custom SKILL.md / workflow file whose instructions are used for Stage 1.",
    )
    stage2_command: str = Field(
        default="/full-flow-todo",
        description="Slash command or workflow name for non-swarm Stage 2 execution (e.g. /full-flow-todo, /full-flow, or custom).",
    )
    stage2_skill_path: Optional[str] = Field(
        default=None,
        description="Optional path to a custom SKILL.md / workflow file to execute in Stage 2 instead of stage2_command.",
    )
    stage2_swarm_command: str = Field(
        default="/swarm",
        description="Swarm coordinator command prefix when use_swarm is active.",
    )
    stage2_swarm_skill_path: Optional[str] = Field(
        default=None,
        description="Optional path to a custom swarm SKILL.md / workflow file (defaults to plugin's full-flow-todo-swarm).",
    )
    stage3_enabled: bool = Field(
        default=True,
        description="When True, launches a fresh Stage 3 closeout conversation after Stage 2 completes.",
    )
    stage3_skill_path: Optional[str] = Field(
        default=None,
        description="Optional path to a custom Stage 3 closeout SKILL.md / workflow file overriding built-in steps.",
    )
    stage3_verify_command: Optional[str] = Field(
        default="/verify",
        description="Optional verification skill/command in Stage 3 (clear/empty to skip external verification).",
    )
    stage3_save_command: str = Field(
        default="/save-todo",
        description="Save/PR creation command or skill in Stage 3.",
    )
    stage3_review_command: Optional[str] = Field(
        default="/review",
        description="Optional PR review skill/command in Stage 3 (clear/empty to skip external review).",
    )
    stage3_address_command: Optional[str] = Field(
        default="/address",
        description="Optional PR review-fix skill/command in Stage 3 (clear/empty to skip external address).",
    )
    stage3_merge_command: str = Field(
        default="/merge-todo",
        description="Merge and worktree cleanup command or skill in Stage 3.",
    )
    code_improve_command: str = Field(
        default="/code-improve-todo",
        description="Command or skill used for post-PR and autonomous codebase improvement scans.",
    )
    cartographer_agent: str = Field(
        default="next-steps-cartographer-todo",
        description="Agent profile or slash command used for post-PR and spec-sync next-step planning.",
    )
    discovery_tool: DiscoveryToolChoice = Field(
        default=DiscoveryToolChoice.AUTO,
        description="Codebase discovery directive injected into Stage 1 ('auto', 'graphify', 'sigmap', or 'none').",
    )
    archify_enabled: bool = Field(
        default=True,
        description="Enable on-demand Archify diagram generation when an archify skill is installed.",
    )
    archify_dir: Optional[str] = Field(
        default=None,
        description="Optional custom path to the archify skill directory (auto-discovered if omitted).",
    )
    external_skill_overrides: Dict[str, str] = Field(
        default_factory=dict,
        description="Optional map of logical step names (e.g. 'proceed', 'plan-critic', 'test', 'code-critic') to custom slash commands or SKILL.md paths.",
    )


class WorkflowSettingsUpdate(BaseModel):
    """Partial update payload for modular WorkflowSettings."""

    model_config = ConfigDict(extra="ignore")

    stage1_enabled: Optional[bool] = Field(default=None)
    stage1_command: Optional[str] = Field(default=None)
    stage1_skill_path: Optional[str] = Field(default=None)
    stage2_command: Optional[str] = Field(default=None)
    stage2_skill_path: Optional[str] = Field(default=None)
    stage2_swarm_command: Optional[str] = Field(default=None)
    stage2_swarm_skill_path: Optional[str] = Field(default=None)
    stage3_enabled: Optional[bool] = Field(default=None)
    stage3_skill_path: Optional[str] = Field(default=None)
    stage3_verify_command: Optional[str] = Field(default=None)
    stage3_save_command: Optional[str] = Field(default=None)
    stage3_review_command: Optional[str] = Field(default=None)
    stage3_address_command: Optional[str] = Field(default=None)
    stage3_merge_command: Optional[str] = Field(default=None)
    code_improve_command: Optional[str] = Field(default=None)
    cartographer_agent: Optional[str] = Field(default=None)
    discovery_tool: Optional[DiscoveryToolChoice] = Field(default=None)
    archify_enabled: Optional[bool] = Field(default=None)
    archify_dir: Optional[str] = Field(default=None)
    external_skill_overrides: Optional[Dict[str, str]] = Field(default=None)


class SidecarConfig(BaseModel):
    """Persistent configuration stored in sidecar/config.json."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(default=False)
    active_project: str = Field(default="")
    poll_interval_seconds: int = Field(default=5, ge=2, le=300)
    auto_queue_enabled: bool = Field(default=False)
    max_concurrent_per_project: int = Field(default=3, ge=1, le=16)
    use_worktrees: bool = Field(default=True)
    worktree_root: Optional[str] = Field(default=None)
    default_model: ModelId = Field(default=ModelTierChoice.FLASH.value)
    default_stop_phase: FlowStopPhase = Field(default=FlowStopPhase.FULL)
    use_swarm: bool = Field(
        default=True,
        description="When True, dispatches Stage 2 using /swarm + /full-flow-todo-swarm for multi-wave plans (>= min_swarm_tasks and non-quick).",
    )
    fresh_stage2_conversation: bool = Field(
        default=True,
        description="When True, launches Stage 2 in a fresh conversation seeded from .agents/plans/ instead of reusing Stage 0/1's planning conversation.",
    )
    min_swarm_tasks: int = Field(
        default=4,
        ge=1,
        le=32,
        description="Minimum compiled plan tasks required to activate /swarm in Stage 2; smaller or quick plans fall back to single-coordinator + subagents.",
    )
    stage_timeout_minutes: int = Field(default=60, ge=5, le=480)
    post_pr_hooks_enabled: bool = Field(default=True)
    post_pr_run_code_improve: bool = Field(default=True)
    post_pr_run_cartographer: bool = Field(default=True)
    post_pr_branch: str = Field(default="main")
    autonomous_mode_enabled: bool = Field(default=False)
    autonomous_use_selector_agent: bool = Field(default=False)
    spec_watch_enabled: bool = Field(default=True)
    spec_watch_globs: List[str] = Field(
        default_factory=lambda: ["docs/**/*.md", "CONTEXT.md", ".agents/core/**/*.md"]
    )
    improve_cooldown_minutes: int = Field(default=30, ge=5, le=1440)
    cartographer_enabled: bool = Field(
        default=True,
        description="Master switch: when False, next-steps-cartographer is never dispatched (post-PR, spec-change, autonomous).",
    )
    issue_creation_enabled: bool = Field(
        default=True,
        description="Master switch: when False, no new issues are created (API create/ingest rejected, generators not dispatched).",
    )
    code_improve_enabled: bool = Field(
        default=True,
        description="Master switch: when False, code-improve scans are never dispatched (post-PR merge, autonomous empty-queue scan).",
    )
    # Archify diagrams are strictly on-demand (UI button / explicit API call). There is
    # intentionally no auto-diagram setting; legacy `auto_diagram_enabled` keys are ignored.
    diagram_model: OptionalModelId = Field(default=None)
    diagram_timeout_minutes: int = Field(default=15, ge=2, le=120)
    max_concurrent_diagrams: int = Field(default=1, ge=1, le=4)
    auto_infer_dependencies_enabled: bool = Field(default=True)
    dependency_infer_cooldown_minutes: int = Field(default=30, ge=5, le=1440)
    validity_check_enabled: bool = Field(
        default=True,
        description="When True, runs a read-only Stage 0 validity check before /new to verify work is not already done or superseded.",
    )
    validity_check_model: OptionalModelId = Field(
        default=None,
        description="Optional model override for the Stage 0 pre-/new validity check (defaults to issue model_tier).",
    )
    completion_stall_grace_seconds: int = Field(default=30, ge=0, le=600)
    completion_reminder_cooldown_seconds: int = Field(default=120, ge=15, le=1800)
    max_completion_reminders: int = Field(default=3, ge=1, le=10)
    workflow: WorkflowSettings = Field(default_factory=WorkflowSettings)


class SidecarState(BaseModel):
    """Runtime status snapshot persisted to sidecar/state.json."""

    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="STOPPED")
    active_project: str = Field(default="")
    auto_queue_enabled: bool = Field(default=False)
    post_pr_hooks_enabled: bool = Field(default=True)
    autonomous_mode_enabled: bool = Field(default=False)
    autonomous_phase: str = Field(default=AutonomousPhase.IDLE.value)
    quota_pause: QuotaPauseState = Field(default_factory=QuotaPauseState)
    last_spec_hash: Optional[str] = Field(default=None)
    last_decision: Optional[AutonomousDecision] = Field(default=None)
    last_processed_pr_sha: Optional[str] = Field(default=None)
    cycle_count: int = Field(default=0, ge=0)
    last_event: str = Field(default="Daemon initialized")
    active_runs: Dict[str, WorkflowRun] = Field(default_factory=dict)
    active_analyzers: List[AnalyzerRun] = Field(default_factory=list)
    issue_counts: Dict[str, int] = Field(default_factory=dict)
    updated_at: str = Field(default_factory=utc_now_iso)


# --- API Request / Response Contracts ---


class IssueCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=1, max_length=240)
    description: str = Field(default="")
    acceptance_criteria: List[str] = Field(default_factory=list)
    status: IssueStatus = Field(default=IssueStatus.READY)
    priority: IssuePriority = Field(default=IssuePriority.MEDIUM)
    labels: List[str] = Field(default_factory=list)
    project_path: Optional[str] = Field(default=None)
    model_tier: OptionalModelId = Field(default=None)
    stop_phase: Optional[FlowStopPhase] = Field(default=None)
    auto_queue_eligible: bool = Field(default=True)
    source_type: str = Field(default=IssueSourceType.MANUAL.value)
    source_ref: Optional[str] = Field(default=None)
    source_citation: Optional[str] = Field(default=None)
    dedupe_key: Optional[str] = Field(default=None)
    target_files: List[str] = Field(default_factory=list)
    depends_on: List[str] = Field(
        default_factory=list,
        description="Required issues: issue ids, same-batch client_refs, or dedupe_keys",
    )
    client_ref: Optional[str] = Field(
        default=None, max_length=120, description="Batch-local handle other items may list in depends_on"
    )
    feature: Optional[str] = Field(default=None, max_length=120, description="Logical feature/epic name")
    token_budget: OptionalTokenBudget = Field(
        default=None,
        description="Optional overall token budget in raw tokens (e.g. 1_000_000..64_000_000); None means unlimited",
    )


class IssueUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: Optional[str] = Field(default=None, min_length=1, max_length=240)
    description: Optional[str] = Field(default=None)
    acceptance_criteria: Optional[List[str]] = Field(default=None)
    status: Optional[IssueStatus] = Field(default=None)
    priority: Optional[IssuePriority] = Field(default=None)
    labels: Optional[List[str]] = Field(default=None)
    project_path: Optional[str] = Field(default=None)
    model_tier: OptionalModelId = Field(default=None)
    stop_phase: Optional[FlowStopPhase] = Field(default=None)
    auto_queue_eligible: Optional[bool] = Field(default=None)
    branch_name: Optional[str] = Field(default=None)
    worktree_path: Optional[str] = Field(default=None)
    pr_number: Optional[int] = Field(default=None)
    pr_url: Optional[str] = Field(default=None)
    source_citation: Optional[str] = Field(default=None)
    target_files: Optional[List[str]] = Field(default=None)
    depends_on: Optional[List[str]] = Field(
        default=None, description="Full replacement set of required issue ids / dedupe_keys"
    )
    feature: Optional[str] = Field(default=None, max_length=120, description="Logical feature/epic name")
    token_budget: OptionalTokenBudget = Field(
        default=None,
        description="Optional overall token budget in raw tokens (None or 'unlimited' clears the budget)",
    )


class BatchIngestRequest(BaseModel):
    """Dedupe-aware batch submission payload used by code-improve-issues and next-steps-cartographer-todo."""

    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    source_type: str = Field(default=IssueSourceType.API.value)
    source_ref: Optional[str] = Field(default=None)
    items: List[IssueCreateRequest] = Field(default_factory=list)
    dedupe_against_done: bool = Field(
        default=True,
        description="Also suppress suggestions matching already completed/done issues",
    )


class IngestItemResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    outcome: str = Field(..., description="'created' | 'deduped'")
    issue: Issue
    matched_issue_id: Optional[str] = Field(default=None)
    match_reason: Optional[str] = Field(default=None)
    similarity_score: Optional[float] = Field(default=None)
    dependency_warnings: List[str] = Field(default_factory=list)


class BatchIngestResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    total_submitted: int = Field(default=0)
    created_count: int = Field(default=0)
    deduped_count: int = Field(default=0)
    results: List[IngestItemResult] = Field(default_factory=list)


class PRCompletedRequest(BaseModel):
    """Explicit trigger payload for completed PR / merge events."""

    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    merge_sha: Optional[str] = Field(default=None)
    pr_number: Optional[int] = Field(default=None)
    pr_title: Optional[str] = Field(default=None)
    run_code_improve: Optional[bool] = Field(default=None)
    run_cartographer: Optional[bool] = Field(default=None)
    force: bool = Field(default=False, description="Re-run even if merge_sha was already processed")


class PRCompletedResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok")
    skipped: bool = Field(default=False)
    message: str = Field(default="")
    record: Optional[ProcessedPRRecord] = Field(default=None)


class SpecChangedRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    force: bool = Field(default=False)


class SpecChangedResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok")
    changed: bool = Field(default=False)
    spec_hash: Optional[str] = Field(default=None)
    spec_file_count: int = Field(default=0)
    cartographer_cid: Optional[str] = Field(default=None)
    message: str = Field(default="")


class AutonomousCycleRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    use_selector_agent: Optional[bool] = Field(default=None)
    force_spec_check: bool = Field(default=False)


class AutonomousCycleResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok")
    mode: str = Field(default=AutonomousPhase.IDLE.value)
    action_taken: str = Field(default="noop")
    selected_issue_id: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    message: str = Field(default="")
    decision: Optional[AutonomousDecision] = Field(default=None)


class AutonomousDecisionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    mode: str = Field(default=AutonomousPhase.IDLE.value)
    action_taken: str = Field(default="selected")
    selected_issue_id: Optional[str] = Field(default=None)
    conversation_id: Optional[str] = Field(default=None)
    spec_hash: Optional[str] = Field(default=None)
    rationale: str = Field(default="")


class DispatchIssueRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model_tier: OptionalModelId = Field(default=None)
    stop_phase: Optional[FlowStopPhase] = Field(default=None)
    skip_validity_check: bool = Field(default=False)


class SteerIssueRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(..., min_length=1, max_length=4000)


class RetryIssueRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    auto_start: bool = Field(default=False)


class ResumeIssueRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: Optional[str] = Field(default=None, max_length=4000)


class ConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    active_project: Optional[str] = Field(default=None)
    poll_interval_seconds: Optional[int] = Field(default=None, ge=2, le=300)
    auto_queue_enabled: Optional[bool] = Field(default=None)
    max_concurrent_per_project: Optional[int] = Field(default=None, ge=1, le=16)
    use_worktrees: Optional[bool] = Field(default=None)
    worktree_root: Optional[str] = Field(default=None)
    default_model: OptionalModelId = Field(default=None)
    default_stop_phase: Optional[FlowStopPhase] = Field(default=None)
    use_swarm: Optional[bool] = Field(default=None)
    fresh_stage2_conversation: Optional[bool] = Field(default=None)
    min_swarm_tasks: Optional[int] = Field(default=None, ge=1, le=32)
    stage_timeout_minutes: Optional[int] = Field(default=None, ge=5, le=480)
    post_pr_hooks_enabled: Optional[bool] = Field(default=None)
    post_pr_run_code_improve: Optional[bool] = Field(default=None)
    post_pr_run_cartographer: Optional[bool] = Field(default=None)
    post_pr_branch: Optional[str] = Field(default=None)
    autonomous_mode_enabled: Optional[bool] = Field(default=None)
    autonomous_use_selector_agent: Optional[bool] = Field(default=None)
    spec_watch_enabled: Optional[bool] = Field(default=None)
    spec_watch_globs: Optional[List[str]] = Field(default=None)
    improve_cooldown_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    cartographer_enabled: Optional[bool] = Field(default=None)
    issue_creation_enabled: Optional[bool] = Field(default=None)
    code_improve_enabled: Optional[bool] = Field(default=None)
    diagram_model: OptionalModelId = Field(default=None)
    diagram_timeout_minutes: Optional[int] = Field(default=None, ge=2, le=120)
    max_concurrent_diagrams: Optional[int] = Field(default=None, ge=1, le=4)
    auto_infer_dependencies_enabled: Optional[bool] = Field(default=None)
    dependency_infer_cooldown_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    validity_check_enabled: Optional[bool] = Field(default=None)
    validity_check_model: OptionalModelId = Field(default=None)
    completion_stall_grace_seconds: Optional[int] = Field(default=None, ge=0, le=600)
    completion_reminder_cooldown_seconds: Optional[int] = Field(default=None, ge=15, le=1800)
    max_completion_reminders: Optional[int] = Field(default=None, ge=1, le=10)
    workflow: Optional[WorkflowSettingsUpdate] = Field(default=None)


class DependencyAddRequest(BaseModel):
    """Payload to add a hard dependency edge to an issue."""

    model_config = ConfigDict(extra="ignore")

    depends_on_id: str = Field(..., min_length=1, max_length=64)
    source: DependencySource = Field(default=DependencySource.MANUAL)
    rationale: str = Field(default="", max_length=1000)


class DependencyListResponse(BaseModel):
    """Both directions of an issue's dependency edges."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    depends_on: List[IssueDependency] = Field(default_factory=list)
    blocks: List[IssueDependency] = Field(default_factory=list)
    blocked: bool = Field(default=False)


class DependencyInferRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_path: Optional[str] = Field(default=None)
    model_tier: OptionalModelId = Field(default=None)
    force: bool = Field(default=False, description="Ignore the inference cooldown")


class DependencyInferResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok")
    dispatched: bool = Field(default=False)
    conversation_id: Optional[str] = Field(default=None)
    message: str = Field(default="")


class DiagramGenerateRequest(BaseModel):
    """Request payload to generate or regenerate an Archify diagram for an issue."""

    model_config = ConfigDict(extra="ignore")

    model_tier: OptionalModelId = Field(default=None)
    force: bool = Field(default=False)
    diagram_type: Optional[DiagramType] = Field(default=None)


class DiagramCompleteRequest(BaseModel):
    """Callback payload allowing the Archify agent to register completion metadata."""

    model_config = ConfigDict(extra="ignore")

    status: DiagramStatus = Field(default=DiagramStatus.READY)
    diagram_type: Optional[str] = Field(default=None)
    diagram_path: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)


class DiagramStatusResponse(BaseModel):
    """Typed status view of an issue's Archify diagram."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    diagram_status: DiagramStatus = Field(default=DiagramStatus.NONE)
    diagram_type: Optional[str] = Field(default=None)
    diagram_path: Optional[str] = Field(default=None)
    diagram_url: Optional[str] = Field(default=None)
    diagram_conversation_id: Optional[str] = Field(default=None)
    diagram_error: Optional[str] = Field(default=None)
    diagram_updated_at: Optional[str] = Field(default=None)


class IPCCommand(BaseModel):
    """Typed IPC command envelope sent over sidecar/ipc.sock."""

    model_config = ConfigDict(extra="ignore")

    action: str = Field(..., min_length=1)
    payload: Dict[str, Any] = Field(default_factory=dict)


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: str = Field(..., min_length=1)
    payload: Dict[str, Any] = Field(default_factory=dict)


class ActionResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok")
    action: str
    dispatched: bool = Field(default=False)
    message: str = Field(default="")
    issue: Optional[Issue] = Field(default=None)
    run: Optional[WorkflowRun] = Field(default=None)


class IssueListResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    issues: List[Issue] = Field(default_factory=list)
    total: int = Field(default=0)
    limit: Optional[int] = Field(default=None)
    offset: int = Field(default=0, ge=0)
    has_more: bool = Field(default=False)
    counts: Dict[str, int] = Field(default_factory=dict)
    active_project: str = Field(default="")
    projects: List[str] = Field(default_factory=list)


class IssueColumnPage(BaseModel):
    """Paginated slice of issues for a single Kanban board column."""

    model_config = ConfigDict(extra="ignore")

    items: List[Issue] = Field(default_factory=list)
    total: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1)
    offset: int = Field(default=0, ge=0)
    has_more: bool = Field(default=False)


class KanbanBoardResponse(BaseModel):
    """Single-request paginated snapshot of all 5 Kanban board columns."""

    model_config = ConfigDict(extra="ignore")

    columns: Dict[str, IssueColumnPage] = Field(default_factory=dict)
    counts: Dict[str, int] = Field(default_factory=dict)
    active_project: str = Field(default="")
    projects: List[str] = Field(default_factory=list)


class IssueDetailResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    issue: Issue
    events: List[IssueEvent] = Field(default_factory=list)
    runs: List[WorkflowRun] = Field(default_factory=list)


class TranscriptResponse(TranscriptFeedResponse):
    """Issue-scoped live transcript response (extends shared TranscriptFeedResponse)."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str


class WorkflowPhase(str, Enum):
    """Workflow phase attribution for step-level token analytics."""

    VALIDATING = "validating"
    PLANNING = "planning"
    IMPLEMENTING = "implementing"
    CLOSEOUT = "closeout"
    DIAGRAM = "diagram"
    STEERING = "steering"
    UNKNOWN = "unknown"


class OutputDriverCategory(str, Enum):
    """Breakdown categories for what produced model output tokens."""

    THINKING = "thinking"
    TOOL_CALLS = "tool_calls"
    TEXT_RESPONSE = "text_response"


class TokenStepTelemetry(BaseModel):
    """Per-step token telemetry extracted from a transcript PLANNER_RESPONSE record."""

    model_config = ConfigDict(extra="ignore")

    step_index: int = Field(default=0, ge=0)
    timeline_index: int = Field(default=0, ge=0)
    timestamp: Optional[str] = Field(default=None)
    conversation_id: str
    role: ConversationTokenRole = Field(default=ConversationTokenRole.MAIN)
    agent_name: Optional[str] = Field(default=None)
    phase: WorkflowPhase = Field(default=WorkflowPhase.UNKNOWN)
    model: Optional[str] = Field(default=None)
    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cumulative_tokens: int = Field(default=0, ge=0)
    context_tokens: int = Field(default=0, ge=0)
    tools: List[str] = Field(default_factory=list)
    thinking_output_tokens: int = Field(default=0, ge=0)
    tool_call_output_tokens: int = Field(default=0, ge=0)
    text_output_tokens: int = Field(default=0, ge=0)


class ToolTokenCost(BaseModel):
    """Aggregated token cost and result volume attributed to a specific tool."""

    model_config = ConfigDict(extra="ignore")

    tool_name: str
    call_count: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    marginal_input_tokens: int = Field(default=0, ge=0)
    result_chars: int = Field(default=0, ge=0)
    est_result_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    share_pct: float = Field(default=0.0, ge=0.0)


class PhaseTokenBreakdown(BaseModel):
    """Aggregated token usage for a single workflow phase."""

    model_config = ConfigDict(extra="ignore")

    phase: WorkflowPhase
    step_count: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    share_pct: float = Field(default=0.0, ge=0.0)


class OutputDriverBreakdown(BaseModel):
    """Aggregated output-token attribution by generation driver."""

    model_config = ConfigDict(extra="ignore")

    category: OutputDriverCategory
    output_tokens: int = Field(default=0, ge=0)
    step_count: int = Field(default=0, ge=0)
    share_pct: float = Field(default=0.0, ge=0.0)


class ConversationAnalytics(BaseModel):
    """Cached per-conversation granular token analytics."""

    model_config = ConfigDict(extra="ignore")

    analytics_version: int = Field(default=1)
    conversation_id: str
    role: ConversationTokenRole = Field(default=ConversationTokenRole.MAIN)
    agent_name: Optional[str] = Field(default=None)
    model: Optional[str] = Field(default=None)
    steps: List[TokenStepTelemetry] = Field(default_factory=list)
    tools: List[ToolTokenCost] = Field(default_factory=list)
    phases: List[PhaseTokenBreakdown] = Field(default_factory=list)
    output_drivers: List[OutputDriverBreakdown] = Field(default_factory=list)
    peak_context_tokens: int = Field(default=0, ge=0)
    total_input_tokens: int = Field(default=0, ge=0)
    total_cache_read_tokens: int = Field(default=0, ge=0)
    total_output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class BottleneckSummary(BaseModel):
    """High-signal summary of where tokens and context are bottlenecked."""

    model_config = ConfigDict(extra="ignore")

    cache_hit_rate_pct: float = Field(default=0.0, ge=0.0)
    peak_context_tokens: int = Field(default=0, ge=0)
    output_to_non_cached_ratio: float = Field(default=0.0, ge=0.0)
    top_phase: Optional[WorkflowPhase] = Field(default=None)
    top_phase_tokens: int = Field(default=0, ge=0)
    top_tool: Optional[str] = Field(default=None)
    top_tool_tokens: int = Field(default=0, ge=0)
    top_output_driver: Optional[OutputDriverCategory] = Field(default=None)
    top_output_driver_tokens: int = Field(default=0, ge=0)
    top_conversation_id: Optional[str] = Field(default=None)
    top_conversation_label: Optional[str] = Field(default=None)
    top_conversation_tokens: int = Field(default=0, ge=0)


class IssueTokenAnalyticsResponse(BaseModel):
    """Granular multi-chart token analytics payload for a single issue."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    filter_conversation_id: Optional[str] = Field(default=None)
    token_usage: IssueTokenUsage = Field(default_factory=IssueTokenUsage)
    conversations: List[ConversationTokenRecord] = Field(default_factory=list)
    steps: List[TokenStepTelemetry] = Field(default_factory=list)
    phases: List[PhaseTokenBreakdown] = Field(default_factory=list)
    tools: List[ToolTokenCost] = Field(default_factory=list)
    output_drivers: List[OutputDriverBreakdown] = Field(default_factory=list)
    bottleneck: BottleneckSummary = Field(default_factory=BottleneckSummary)


class IssueTokenBreakdownResponse(BaseModel):
    """Per-issue token summary with per-conversation attribution breakdown."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    token_usage: IssueTokenUsage = Field(default_factory=IssueTokenUsage)
    conversations: List[ConversationTokenRecord] = Field(default_factory=list)


class LiveIssueTokensItem(BaseModel):
    """Single issue snapshot returned by the live token polling endpoint."""

    model_config = ConfigDict(extra="ignore")

    issue_id: str
    status: IssueStatus
    diagram_status: DiagramStatus = Field(default=DiagramStatus.NONE)
    token_usage: IssueTokenUsage = Field(default_factory=IssueTokenUsage)


class LiveIssueTokensResponse(BaseModel):
    """Live token usage snapshot across active and recently synced issues."""

    model_config = ConfigDict(extra="ignore")

    items: List[LiveIssueTokensItem] = Field(default_factory=list)
    synced_at: str = Field(default_factory=utc_now_iso)


class PluginStatusResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: str = Field(default="todo-issues")
    name: str = Field(default="Todo Issues")
    state: SidecarState = Field(default_factory=SidecarState)
    config: SidecarConfig = Field(default_factory=SidecarConfig)
    ipc_socket_exists: bool = Field(default=False)
    daemon_running: bool = Field(default=False)
