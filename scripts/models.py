#!/usr/bin/env python3
"""
Colocated Pydantic v2 schemas for Todo Issues token-efficiency CLI scripts.
Follows the Strongly Typed Pydantic Data Modeling Standard (`ConfigDict(extra="ignore")`).
"""

from __future__ import annotations

import sys
from enum import Enum
from pathlib import Path
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from todo_issues_core import models as core_models  # noqa: E402

# Re-export core SidecarConfig and SidecarState per scaffolding convention
SidecarConfig = core_models.SidecarConfig
SidecarState = core_models.SidecarState


class GateMode(str, Enum):
    NONE = "none"
    CREATE = "create"
    CARTOGRAPHER = "cartographer"
    CODE_IMPROVE = "code-improve"


class MasterSwitchStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")

    issue_creation_enabled: bool = Field(default=True)
    cartographer_enabled: bool = Field(default=True)
    code_improve_enabled: bool = Field(default=True)
    use_swarm: bool = Field(default=True)
    allowed: bool = Field(default=True)
    blocked_reason: Optional[str] = Field(default=None)


class CompactOpenIssue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    status: str
    priority: str
    source_type: str = Field(default="manual")
    feature: Optional[str] = Field(default=None)
    title: str
    dedupe_key: Optional[str] = Field(default=None)
    source_citation: Optional[str] = Field(default=None)
    target_files: List[str] = Field(default_factory=list)
    depends_on: List[str] = Field(default_factory=list)
    blocked_by: List[str] = Field(default_factory=list)
    blocks: List[str] = Field(default_factory=list)


class CompactDoneIssue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    status: str
    title: str
    dedupe_key: Optional[str] = Field(default=None)
    source_citation: Optional[str] = Field(default=None)


class HotspotFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str
    touches: int = Field(default=1, ge=0)


class PullRequestMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    number: int
    title: str = Field(default="")
    state: str = Field(default="")
    base_ref: str = Field(default="main")
    head_ref: str = Field(default="")
    labels: List[str] = Field(default_factory=list)
    body_excerpt: str = Field(default="")


class SpecFileDelta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str
    change_type: Literal["added", "modified", "unchanged", "deleted"] = Field(default="modified")
    sha256_prefix: str = Field(default="")
    headings: List[str] = Field(default_factory=list)
    diff_excerpt: str = Field(default="")


class ContextDigest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["queue", "post-pr", "spec-sync", "grill"]
    project_path: str
    switches: MasterSwitchStatus
    counts: Dict[str, int] = Field(default_factory=dict)
    open_issues: List[CompactOpenIssue] = Field(default_factory=list)
    recent_closed_issues: List[CompactDoneIssue] = Field(default_factory=list)
    merge_sha: Optional[str] = Field(default=None)
    commit_header: Optional[str] = Field(default=None)
    diff_stat: Optional[str] = Field(default=None)
    changed_files: List[str] = Field(default_factory=list)
    added_todo_markers: List[str] = Field(default_factory=list)
    hotspots: List[HotspotFile] = Field(default_factory=list)
    pr_meta: Optional[PullRequestMeta] = Field(default=None)
    spec_hash: Optional[str] = Field(default=None)
    previous_spec_hash: Optional[str] = Field(default=None)
    changed_specs: List[SpecFileDelta] = Field(default_factory=list)
    unchanged_spec_headings: List[SpecFileDelta] = Field(default_factory=list)
    code_discovery_output: Optional[str] = Field(default=None)


class ScriptIssueItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=1, max_length=240)
    description: str = Field(default="")
    acceptance_criteria: List[str] = Field(default_factory=list)
    priority: Literal["critical", "high", "medium", "low"] = Field(default="medium")
    status: Literal["backlog", "ready"] = Field(default="ready")
    labels: List[str] = Field(default_factory=list)
    feature: Optional[str] = Field(default=None)
    source_type: Optional[str] = Field(default=None)
    source_ref: Optional[str] = Field(default=None)
    source_citation: Optional[str] = Field(default=None)
    target_files: List[str] = Field(default_factory=list)
    dedupe_key: Optional[str] = Field(default=None)
    client_ref: Optional[str] = Field(default=None, max_length=120)
    depends_on: List[str] = Field(default_factory=list)
    stop_phase: Optional[Literal["full", "quick", "1", "2"]] = Field(default=None)
    model_tier: Optional[str] = Field(default=None)
    auto_queue_eligible: bool = Field(default=True)


class ScriptSubmissionPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["ingest", "create"] = Field(default="ingest")
    project_path: str = Field(default="")
    source_type: str = Field(default="manual")
    source_ref: Optional[str] = Field(default=None)
    feature: Optional[str] = Field(default=None)
    dedupe_against_done: bool = Field(default=True)
    reconcile_done: List[str] = Field(default_factory=list)
    items: List[ScriptIssueItem] = Field(default_factory=list)


class SubmissionItemOutcome(BaseModel):
    model_config = ConfigDict(extra="ignore")

    outcome: Literal["created", "deduped", "error"]
    issue_id: Optional[str] = Field(default=None)
    client_ref: Optional[str] = Field(default=None)
    title: str = Field(default="")
    status: Optional[str] = Field(default=None)
    priority: Optional[str] = Field(default=None)
    depends_on: List[str] = Field(default_factory=list)
    matched_issue_id: Optional[str] = Field(default=None)
    match_reason: Optional[str] = Field(default=None)
    warnings: List[str] = Field(default_factory=list)


class SubmissionReceipt(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "blocked", "error"] = Field(default="ok")
    mode: Literal["ingest", "create"] = Field(default="ingest")
    project_path: str = Field(default="")
    reconciled_done: List[str] = Field(default_factory=list)
    created_count: int = Field(default=0)
    deduped_count: int = Field(default=0)
    results: List[SubmissionItemOutcome] = Field(default_factory=list)
    message: str = Field(default="")


class CheckRunOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    command: str
    executed: bool = Field(default=False)
    returncode: int = Field(default=0)
    passed: bool = Field(default=True)
    output_tail: str = Field(default="")


class CloseoutInspectReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "error"] = Field(default="ok")
    repo_root: str = Field(default="")
    main_repo_root: str = Field(default="")
    is_worktree: bool = Field(default=False)
    branch: str = Field(default="")
    on_protected_branch: bool = Field(default=False)
    issue_id: Optional[str] = Field(default=None)
    issue_title: Optional[str] = Field(default=None)
    acceptance_criteria: List[str] = Field(default_factory=list)
    changed_files: List[str] = Field(default_factory=list)
    forbidden_files: List[str] = Field(default_factory=list)
    diff_stat: str = Field(default="")
    pr_template_path: Optional[str] = Field(default=None)
    pr_template_headings: List[str] = Field(default_factory=list)
    detected_test_commands: List[str] = Field(default_factory=list)
    detected_lint_commands: List[str] = Field(default_factory=list)
    check_results: List[CheckRunOutput] = Field(default_factory=list)
    message: str = Field(default="")


class CloseoutShipReceipt(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "error"] = Field(default="ok")
    branch: str = Field(default="")
    base_branch: str = Field(default="main")
    commit_sha: str = Field(default="")
    commit_subject: str = Field(default="")
    pushed: bool = Field(default=False)
    pr_url: Optional[str] = Field(default=None)
    pr_number: Optional[int] = Field(default=None)
    message: str = Field(default="")


class MergeWorktreeReceipt(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "error"] = Field(default="ok")
    main_repo: str = Field(default="")
    worktree_dir: str = Field(default="")
    branch: str = Field(default="")
    base_branch: str = Field(default="main")
    pr_number: Optional[int] = Field(default=None)
    merge_method: str = Field(default="squash")
    merge_sha: str = Field(default="")
    remote_branch_deleted: bool = Field(default=False)
    worktree_removed: bool = Field(default=False)
    local_branch_deleted: bool = Field(default=False)
    hook_notified: bool = Field(default=False)
    hook_message: str = Field(default="")
    message: str = Field(default="")


class PlanTaskRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str = Field(default="")
    description: str = Field(default="")
    depends_on: List[str] = Field(default_factory=list)
    status: str = Field(default="pending")
    files: List[str] = Field(default_factory=list)
    produces: List[str] = Field(default_factory=list)
    consumes: List[str] = Field(default_factory=list)
    commit: Optional[str] = Field(default=None)
    notes: str = Field(default="")


class PlanStatusDocument(BaseModel):
    model_config = ConfigDict(extra="ignore")

    updated: str = Field(default="")
    tasks: List[PlanTaskRecord] = Field(default_factory=list)


class WaveTaskCapsule(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_id: str
    title: str
    owned_files: List[str] = Field(default_factory=list)
    do_not_touch_files: List[str] = Field(default_factory=list)
    depends_on: List[str] = Field(default_factory=list)
    upstream_notes: List[str] = Field(default_factory=list)
    produces: List[str] = Field(default_factory=list)
    consumes: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    discovery_hint: str = Field(default="")
    worker_brief: str = Field(default="")


class WaveBriefBundle(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "complete", "blocked", "error"] = Field(default="ok")
    plan_dir: str = Field(default="")
    wave_index: int = Field(default=0)
    total_tasks: int = Field(default=0)
    done_tasks: int = Field(default=0)
    pending_tasks: int = Field(default=0)
    recommend_swarm: bool = Field(default=False)
    has_overlapping_files: bool = Field(default=False)
    capsules: List[WaveTaskCapsule] = Field(default_factory=list)
    message: str = Field(default="")


class WaveLandReceipt(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "error"] = Field(default="ok")
    plan_dir: str = Field(default="")
    landed_commits: List[str] = Field(default_factory=list)
    updated_done: List[str] = Field(default_factory=list)
    updated_failed: List[str] = Field(default_factory=list)
    updated_blocked: List[str] = Field(default_factory=list)
    status_file: str = Field(default="")
    message: str = Field(default="")
