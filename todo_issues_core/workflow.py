#!/usr/bin/env python3
"""
Two-stage (/new -> /full-flow) AgentAPI workflow dispatcher and transcript monitor
for the Todo Issues enriched Gravitron plugin.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from . import PLUGIN_DIR, get_runtime_api_base, get_runtime_web_url, models
from .storage import IssueRepository
from .tokens import IssueTokenTracker
from .transcript.parser import (
    default_brain_dirs as _default_brain_dirs,
    find_transcript_path as _shared_find_transcript_path,
    parse_iso_to_epoch as _parse_iso_to_epoch,
    read_transcript_records as _shared_read_transcript_records,
)

logger = logging.getLogger("todo_issues.workflow")

UUID_PATTERN = re.compile(
    r"([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})",
    re.IGNORECASE,
)

QUOTA_EXHAUSTION_PATTERN = re.compile(
    r"(resource_exhausted|quota\s+exceeded|out\s+of\s+quota|quota\s+exhausted|"
    r"quota\s+limit|daily\s+quota|usage\s+limit\s+reached|credits?\s+exhausted|"
    r"insufficient\s+quota|rate\s+limit\s+exceeded|429\s+too\s+many\s+requests|"
    r"exceeded\s+your\s+current\s+quota|model\s+quota|credit\s+balance)",
    re.IGNORECASE,
)

QUOTA_RESET_HINT_PATTERN = re.compile(
    r"(resets?\s+(?:in|at)\s+[^\n.;]{2,48}|try\s+again\s+(?:in|after)\s+[^\n.;]{2,48}|"
    r"retry\s+after\s+[^\n.;]{2,32})",
    re.IGNORECASE,
)

QUOTA_META_KEY = "quota_pause_state"
QUOTA_STOP_THRESHOLD_PCT = 5.0

# Issue-creation AgentAPI conversations (post-PR and spec-sync) carry this directive so
# the Archify skill is never invoked proactively during issue generation.
# Active issue working prompts omit it; Archify diagrams for issues are generated ONLY
# via the explicit on-demand "Explain with Archify" action.
NO_ARCHIFY_DIRECTIVE = (
    "[archify explainer: off] Do NOT invoke, load, or read the `archify` skill in this conversation, "
    "and do not create Archify diagrams, explainer pages, or HTML reports unless the user explicitly asks "
    "for Archify in a later message. Answer in plain text/markdown instead."
)

SIGMAP_DISCOVERY_DIRECTIVE = (
    'For codebase discovery and pre-flight checks, run `sigmap plan "<goal>" --json` '
    'or `sigmap ask "<query>" --json` first, then `read_file` only the returned line ranges.'
)

CODEBASE_DISCOVERY_DIRECTIVE = (
    "If `graphify-out/graph.json` exists, batch symbol/path lookups into 1 shell turn "
    '(`graphify explain "<Symbol>"` / `graphify query "<terms>" --budget 800`, never loading the `graphify` SKILL.md), '
    f"then line-bounded `read_file`. Otherwise: {SIGMAP_DISCOVERY_DIRECTIVE}"
)


def build_discovery_directive(choice: models.DiscoveryToolChoice = models.DiscoveryToolChoice.AUTO) -> Optional[str]:
    """Returns the codebase discovery directive for the configured DiscoveryToolChoice, or None."""
    if choice == models.DiscoveryToolChoice.NONE:
        return None
    if choice == models.DiscoveryToolChoice.SIGMAP:
        return SIGMAP_DISCOVERY_DIRECTIVE
    if choice == models.DiscoveryToolChoice.GRAPHIFY:
        return (
            "If `graphify-out/graph.json` exists, batch symbol/path lookups into 1 shell turn "
            '(`graphify explain "<Symbol>"` / `graphify query "<terms>" --budget 800`, never loading the `graphify` SKILL.md), '
            "then line-bounded `read_file`."
        )
    return CODEBASE_DISCOVERY_DIRECTIVE


def _load_optional_skill_body(skill_path_str: Optional[str]) -> Optional[str]:
    """Reads an optional custom SKILL.md path and strips YAML frontmatter if it exists."""
    if not skill_path_str or not str(skill_path_str).strip():
        return None
    p = Path(str(skill_path_str).strip()).expanduser()
    if not p.is_file():
        return None
    try:
        raw = p.read_text(encoding="utf-8")
        body = _SKILL_FRONTMATTER_RE.sub("", raw, count=1).strip()
        return body or None
    except OSError:
        return None


def with_no_archify(prompt: str) -> str:
    """Appends the hard Archify opt-out directive to an issue-creation agent prompt (idempotent)."""
    if NO_ARCHIFY_DIRECTIVE in prompt:
        return prompt
    return f"{prompt.rstrip()}\n\n{NO_ARCHIFY_DIRECTIVE}"


def detect_quota_exhaustion(text: Optional[str]) -> Optional[str]:
    """Returns a concise excerpt if text indicates model/API quota exhaustion, else None."""
    if not text:
        return None
    if QUOTA_EXHAUSTION_PATTERN.search(text):
        cleaned = " ".join(text.strip().split())
        return cleaned[:320]
    return None


def extract_quota_reset_hint(text: Optional[str]) -> Optional[str]:
    """Extracts a human-readable reset/retry hint from a quota error message if present."""
    if not text:
        return None
    m = QUOTA_RESET_HINT_PATTERN.search(text)
    return m.group(1).strip() if m else None


def send_desktop_notification(title: str, body: str) -> bool:
    """Best-effort desktop notification via notify-send on Linux."""
    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return False
    try:
        subprocess.Popen(
            [notify_bin, "-u", "critical", "-a", "Gravitron Todo Issues", title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False

Issue = models.Issue
WorkflowRun = models.WorkflowRun
IssueStatus = models.IssueStatus
IssuePriority = models.IssuePriority
ModelTierChoice = models.ModelTierChoice
FlowStopPhase = models.FlowStopPhase
RunStage = models.RunStage
WorkflowRunStatus = models.WorkflowRunStatus
ValidityVerdict = models.ValidityVerdict
ValidityCheckResult = models.ValidityCheckResult
ActionResponse = models.ActionResponse
TranscriptRecord = models.TranscriptRecord
TranscriptToolCall = models.TranscriptToolCall
TranscriptResponse = models.TranscriptResponse
utc_now_iso = models.utc_now_iso


_QUICK_LABELS = {
    "quick",
    "docs",
    "doc",
    "documentation",
    "document",
    "typo",
    "chore",
    "trivial",
    "minor",
    "size:xs",
    "size:s",
    "readme",
    "changelog",
    "comment",
    "comments",
}

_COMPLEX_LABELS = {
    "size:l",
    "size:xl",
    "risk:high",
    "security",
    "breaking",
    "architecture",
    "migration",
}

_DOC_FILE_EXTENSIONS = (".md", ".mdx", ".rst", ".txt", ".adoc")
_DOC_FILE_BASENAMES = ("readme", "changelog", "history", "license", "context", "authors", "contributing")

_QUICK_TITLE_PATTERN = re.compile(
    r"\b("
    r"docs?|documentation|readme|changelog|comments?|docstrings?|typos?|spelling|"
    r"minor\s+fix(?:es)?|small\s+fix(?:es)?|trivial|quick\s+fix|update\s+docs?|"
    r"fix\s+typo|bump\s+version|formatting|lint\s+fix"
    r")\b",
    re.IGNORECASE,
)

_COMPLEX_TEXT_PATTERN = re.compile(
    r"\b("
    r"migration|database\s+schema|security|authentication|authorization|oauth|"
    r"concurrency|multi-agent|orchestrator|redesign|breaking\s+change|state\s+machine"
    r")\b",
    re.IGNORECASE,
)


def _is_doc_file_path(path_str: str) -> bool:
    p = path_str.strip().lower().replace("\\", "/")
    if not p:
        return False
    if p.endswith(_DOC_FILE_EXTENSIONS):
        return True
    if p.startswith("docs/") or "/docs/" in p:
        return True
    base = p.rsplit("/", 1)[-1].split(".", 1)[0]
    return base in _DOC_FILE_BASENAMES


def infer_optimal_stop_phase(issue: Issue) -> FlowStopPhase:
    """
    Intelligently determines whether an issue started by the automatic scheduler
    should execute in token-saving `FlowStopPhase.QUICK` mode (proceed -> save-todo -> merge-todo)
    or standard `FlowStopPhase.FULL` mode.

    Preserves any explicit non-FULL stop_phase already set on the issue (`quick`, `1`, `2`).
    Selects `FlowStopPhase.QUICK` for documentation updates, typos, small/low-risk tasks,
    and doc-only target file sets while keeping complex, multi-file, or critical issues on `FULL`.
    """
    if issue.stop_phase != FlowStopPhase.FULL:
        return issue.stop_phase

    # Critical priority issues always run the full verification & review pipeline
    if issue.priority == IssuePriority.CRITICAL:
        return FlowStopPhase.FULL

    labels = {lbl.strip().lower() for lbl in (issue.labels or []) if lbl.strip()}
    if labels & _COMPLEX_LABELS:
        return FlowStopPhase.FULL

    target_files = [f.strip() for f in (issue.target_files or []) if f.strip()]
    title = (issue.title or "").strip()
    desc = (issue.description or "").strip()
    combined_text = f"{title} {desc}"

    # 1. Explicit quick/documentation/small-size labels (when target file count is small)
    if (labels & _QUICK_LABELS) and len(target_files) <= 3:
        if not _COMPLEX_TEXT_PATTERN.search(title):
            return FlowStopPhase.QUICK

    # 2. All target files are documentation / markdown files
    if target_files and all(_is_doc_file_path(f) for f in target_files):
        return FlowStopPhase.QUICK

    # 3. Title/description indicates a documentation update, typo fix, or minor tweak
    if _QUICK_TITLE_PATTERN.search(title) and not _COMPLEX_TEXT_PATTERN.search(combined_text):
        if len(target_files) <= 2 and len(issue.acceptance_criteria or []) <= 4:
            return FlowStopPhase.QUICK

    # 4. Very small single-file low-priority maintenance task without complex keywords
    if (
        issue.priority == IssuePriority.LOW
        and len(target_files) == 1
        and len(issue.acceptance_criteria or []) <= 2
        and not _COMPLEX_TEXT_PATTERN.search(combined_text)
    ):
        return FlowStopPhase.QUICK

    return FlowStopPhase.FULL


class CommandResult(BaseModel):
    """Typed result of executing an external CLI command."""

    model_config = ConfigDict(extra="ignore")

    returncode: int = Field(default=0)
    stdout: str = Field(default="")
    stderr: str = Field(default="")


CommandRunner = Callable[[List[str], Optional[str], int], CommandResult]


_WRAPPER_EXEC_RE = re.compile(r'^\s*exec\s+(?:"([^"]+)"|\'([^\']+)\'|(\S+))', re.MULTILINE)


def is_runnable_agentapi(path: Path) -> bool:
    """
    Returns True if `path` is an executable agentapi binary and, when it is a
    shell wrapper (`#!/bin/sh` with `exec <target>`), that its target exists.
    """
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    try:
        head = path.read_bytes()[:512]
        if head.startswith(b"#!"):
            text = head.decode("utf-8", errors="replace")
            m = _WRAPPER_EXEC_RE.search(text)
            if m:
                target = m.group(1) or m.group(2) or m.group(3)
                if target and target.startswith("/"):
                    target_path = Path(target)
                    return target_path.is_file() and os.access(target_path, os.X_OK)
    except OSError:
        return False
    return True


def build_agentapi_cmd(binary: str, *args: str) -> List[str]:
    """Builds an agentapi CLI command, inserting `agentapi` subcommand when binary is `agy`."""
    if Path(binary).name != "agentapi":
        return [binary, "agentapi", *args]
    return [binary, *args]


def resolve_agentapi_binary() -> Optional[str]:
    """Locates a runnable local Antigravity agentapi executable, skipping stale wrappers."""
    seen: set[Path] = set()
    candidates: List[Path] = []

    which_path = shutil.which("agentapi")
    if which_path:
        candidates.append(Path(which_path))

    candidates.extend(
        [
            Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi",
            Path.home() / ".gemini" / "antigravity-ide" / "bin" / "agentapi",
        ]
    )

    gemini_dir = Path.home() / ".gemini"
    if gemini_dir.is_dir():
        discovered = sorted(
            gemini_dir.glob("**/bin/agentapi"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        candidates.extend(discovered)

    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if is_runnable_agentapi(cand):
            return str(cand)

    env_exe = (os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or "").strip()
    if env_exe and Path(env_exe).is_file() and os.access(env_exe, os.X_OK):
        return env_exe

    return None


def _is_tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _parse_host_port(addr: str) -> Optional[Tuple[str, int]]:
    if not addr or ":" not in addr:
        return None
    host, _, port_str = addr.rpartition(":")
    host = host.strip().strip("[]") or "127.0.0.1"
    try:
        return host, int(port_str.strip())
    except ValueError:
        return None


def resolve_live_antigravity_env(
    base_env: Optional[dict[str, str]] = None,
    daemon_dirs: Optional[List[Path]] = None,
) -> dict[str, str]:
    """
    Returns an environment dict for agentapi with a live ANTIGRAVITY_LS_ADDRESS and
    ANTIGRAVITY_CSRF_TOKEN. Automatically refreshes stale values if the Antigravity
    language server restarted on a new ephemeral port after this sidecar booted.
    """
    env = dict(base_env if base_env is not None else os.environ)
    env.pop("ANTIGRAVITY_CONVERSATION_ID", None)

    current_addr = env.get("ANTIGRAVITY_LS_ADDRESS", "")
    parsed = _parse_host_port(current_addr)
    if parsed and _is_tcp_port_open(parsed[0], parsed[1]):
        return env

    search_dirs = daemon_dirs or [
        Path.home() / ".gemini" / "antigravity" / "daemon",
        Path.home() / ".gemini" / "antigravity-ide" / "daemon",
    ]

    candidates: List[Path] = []
    for d in search_dirs:
        if d.is_dir():
            candidates.extend(d.glob("hub_*.json"))

    candidates.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)

    for cand in candidates:
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
            pid = int(data.get("pid", 0))
            http_port = int(data.get("httpPort", 0))
            csrf_token = str(data.get("csrfToken") or "").strip()
            if not (pid > 0 and http_port > 0 and csrf_token):
                continue
            try:
                os.kill(pid, 0)
            except OSError:
                continue
            if _is_tcp_port_open("127.0.0.1", http_port):
                new_addr = f"localhost:{http_port}"
                if current_addr != new_addr:
                    logger.info(
                        "Refreshed stale ANTIGRAVITY_LS_ADDRESS (%s -> %s, pid=%d)",
                        current_addr or "unset",
                        new_addr,
                        pid,
                    )
                env["ANTIGRAVITY_LS_ADDRESS"] = new_addr
                env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token
                return env
        except Exception:
            continue

    return env


def _resolve_existing_cwd(*candidates: Optional[str]) -> Optional[str]:
    """Returns the first candidate directory path that actually exists on disk, else None."""
    for c in candidates:
        if c and isinstance(c, str) and c.strip() and Path(c.strip()).is_dir():
            return c.strip()
    return None


def default_command_runner(cmd: List[str], cwd: Optional[str], timeout_seconds: int) -> CommandResult:
    """Executes an agentapi CLI command with isolated conversation environment."""
    if os.environ.get("DISABLE_AGENTAPI") == "1":
        return CommandResult(
            returncode=1,
            stderr="AgentAPI execution blocked by DISABLE_AGENTAPI=1",
        )

    env = resolve_live_antigravity_env()

    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_seconds,
        )
        return CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout.strip(),
            stderr=proc.stderr.strip(),
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            returncode=124,
            stderr=f"Command timed out after {timeout_seconds}s",
        )
    except Exception as exc:
        return CommandResult(returncode=1, stderr=str(exc))


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def build_validity_check_prompt(issue: Issue, *, project_path: str = "") -> str:
    """
    Formats Stage 0 (pre-/new) read-only validity check prompt.
    Instructs the agent to verify whether the issue's work is already done or affected by
    recent changes before provisioning a branch/worktree or invoking /new.
    """
    lines = [
        f"Pre-Flight Validity Check (Stage 0) for issue {issue.id}: {issue.title}",
        "",
        "IMPORTANT: This is a READ-ONLY pre-flight check before `/new`.",
        "Do NOT edit files, do NOT create branches or commits, and do NOT invoke `/new` or `/full-flow` yet.",
        "",
        "Your task:",
        f"1. Inspect the repository at `{project_path or issue.project_path or '.'}` (recent `git log`, target files, relevant symbols, and specs).",
        f"   {CODEBASE_DISCOVERY_DIRECTIVE}",
        "2. Determine whether this issue's work is still valid:",
        "   - `already_done`: The requested work has already been implemented in the codebase (fully or substantially).",
        "   - `obsolete`: Related code, architecture, or specifications changed or were removed such that this issue is superseded or no longer applicable.",
        "   - `needs_update`: Related code or specifications changed (e.g., renamed files, updated interfaces, partial progress) so the work is still needed, but `/new` must account for those changes.",
        "   - `valid`: The work is still needed and valid as described.",
        "",
        "Issue Details:",
        f"- ID: {issue.id}",
        f"- Title: {issue.title}",
        f"- Priority: {issue.priority.value}",
    ]
    if issue.labels:
        lines.append(f"- Labels: {', '.join(issue.labels)}")
    if issue.target_files:
        lines.append(f"- Target Files: {', '.join(issue.target_files)}")
    if issue.source_citation:
        lines.append(f"- Source Citation: {issue.source_citation}")
    if issue.source_ref:
        lines.append(f"- Source Ref: {issue.source_ref}")
    if issue.description.strip():
        lines.extend(["", "Description:", issue.description.strip()])
    if issue.acceptance_criteria:
        lines.extend(["", "Acceptance Criteria:"])
        for item in issue.acceptance_criteria:
            lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "End your response with a single fenced ```json block matching this exact schema:",
            "```json",
            "{",
            '  "verdict": "valid | needs_update | already_done | obsolete",',
            '  "rationale": "Concise explanation of what you checked and why this verdict applies",',
            '  "evidence": ["commit SHA or file path:symbol checked"],',
            '  "related_changes": ["recent commit or code/spec change related to this issue (if any)"],',
            '  "updated_context": "Optional guidance for /new if verdict is needs_update, else null"',
            "}",
            "```",
            "Only choose `already_done` or `obsolete` when you have concrete repository evidence; if uncertain, choose `valid` or `needs_update`.",
        ]
    )
    return "\n".join(lines)


def _try_parse_validity_json(raw_json: str) -> Optional[ValidityCheckResult]:
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict) or "verdict" not in parsed:
        return None
    try:
        return ValidityCheckResult.model_validate(parsed)
    except Exception:
        return None


def parse_validity_check_result(records: List[TranscriptRecord]) -> Optional[ValidityCheckResult]:
    """
    Extracts and validates a ValidityCheckResult JSON payload from Stage 0 transcript records.
    Returns None if no valid verdict JSON is found (callers should fail-safe to proceeding).
    """
    for rec in reversed(records):
        if rec.source.upper() != "MODEL" or not rec.content:
            continue
        text = rec.content.strip()
        if not text:
            continue

        # 1. Prefer fenced JSON blocks (check last block first)
        fenced_matches = list(_JSON_FENCE_RE.finditer(text))
        for match in reversed(fenced_matches):
            res = _try_parse_validity_json(match.group(1))
            if res is not None:
                return res

        # 2. Fallback: raw JSON body or inline JSON object containing "verdict"
        direct = _try_parse_validity_json(text)
        if direct is not None:
            return direct

        decoder = json.JSONDecoder()
        idx = text.rfind("{")
        while idx != -1:
            if '"verdict"' in text[idx:]:
                try:
                    obj, _ = decoder.raw_decode(text[idx:])
                    if isinstance(obj, dict) and "verdict" in obj:
                        return ValidityCheckResult.model_validate(obj)
                except Exception:
                    pass
            idx = text.rfind("{", 0, idx)

    return None


def format_validity_notes(result: ValidityCheckResult) -> str:
    """Formats a ValidityCheckResult into concise context notes for Stage 1 (/new)."""
    parts: List[str] = []
    if result.rationale.strip():
        parts.append(f"- Summary: {result.rationale.strip()}")
    if result.related_changes:
        parts.append("- Related Changes:")
        for ch in result.related_changes[:8]:
            if ch.strip():
                parts.append(f"  - {ch.strip()}")
    if result.evidence:
        parts.append(f"- Checked Evidence: {', '.join(e.strip() for e in result.evidence[:8] if e.strip())}")
    if result.updated_context and result.updated_context.strip():
        parts.append(f"- Updated Guidance: {result.updated_context.strip()}")
    return "\n".join(parts)


def build_new_command_prompt(
    issue: Issue,
    *,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    validity_notes: Optional[str] = None,
    use_swarm: bool = True,
    workflow: Optional[models.WorkflowSettings] = None,
) -> str:
    """
    Formats the Stage 1 planning prompt (default `/new`).

    Stage 1 runs single-agent planning (or a custom `workflow.stage1_command` /
    `workflow.stage1_skill_path`) so Stage 2 can launch cleanly from the committed
    `.agents/plans/<slug>/` artifacts without carrying Stage 0/1 exploration baggage.
    """
    _ = use_swarm  # Stage 2 controls adaptive /swarm activation; Stage 1 is always single-agent.
    wf = workflow or models.WorkflowSettings()
    cmd = (wf.stage1_command or "/new").strip()
    lines = [f"{cmd} {issue.id}: {issue.title}"]
    if issue.target_files:
        lines.append(f"Target Files: {', '.join(issue.target_files)}")
    if issue.source_citation:
        lines.append(f"Source Citation: {issue.source_citation}")
    if issue.description.strip():
        lines.extend(["", issue.description.strip()])
    if issue.acceptance_criteria:
        lines.extend(["", "Acceptance Criteria:"])
        for item in issue.acceptance_criteria:
            lines.append(f"- {item}")
    if validity_notes and validity_notes.strip():
        lines.extend(
            [
                "",
                "Pre-Flight Validity Check Notes (related changes detected — account for these in your plan):",
                validity_notes.strip(),
            ]
        )
    if worktree_path:
        br = branch_name or issue.branch_name or f"feature/{issue.id.lower()}"
        lines.extend(
            [
                "",
                f"Worktree Environment: Dedicated git worktree is already provisioned and checked out at `{worktree_path}` on branch `{br}`.",
                f"Perform all edits, commits, and plans inside `{worktree_path}` on `{br}` (do not checkout `main` or modify the primary repository root).",
            ]
        )
    meta_parts = [f"issue_id={issue.id}", f"priority={issue.priority.value}"]
    if issue.labels:
        meta_parts.append(f"labels={','.join(issue.labels)}")
    if worktree_path:
        meta_parts.append(f"worktree={worktree_path}")
    if branch_name or issue.branch_name:
        meta_parts.append(f"branch={branch_name or issue.branch_name}")
    discovery = build_discovery_directive(wf.discovery_tool)
    if discovery:
        lines.extend(["", f"Codebase Discovery: {discovery}"])
    custom_body = _load_optional_skill_body(wf.stage1_skill_path)
    if custom_body:
        lines.extend(["", "## Custom Stage 1 Workflow Instructions", custom_body])
    if wf.external_skill_overrides:
        lines.extend(["", "## Configured Skill Overrides"])
        for step_name, target in wf.external_skill_overrides.items():
            lines.append(f"- `{step_name}` -> `{target}`")
    lines.extend(["", f"Context: {' | '.join(meta_parts)}"])
    return "\n".join(lines)


_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def build_issue_worktree_slug(issue: Issue) -> str:
    """Builds a deterministic kebab-case worktree & branch slug for an issue."""
    id_part = _SLUG_CLEAN_RE.sub("-", issue.id.lower()).strip("-") or "issue"
    title_part = _SLUG_CLEAN_RE.sub("-", issue.title.lower()).strip("-")[:40].rstrip("-")
    return f"{id_part}-{title_part}" if title_part else id_part


def is_git_repository(project_path: str) -> bool:
    """Returns True if project_path is a git repository or worktree."""
    if not project_path:
        return False
    p = Path(project_path)
    return p.is_dir() and (p / ".git").exists()


def _ensure_worktrees_git_excluded(repo_dir: Path) -> None:
    """Adds `.worktrees/` to `.git/info/exclude` so worktrees never dirty `git status`."""
    git_dir = repo_dir / ".git"
    if not git_dir.is_dir():
        return
    exclude_file = git_dir / "info" / "exclude"
    try:
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
        if ".worktrees" not in existing:
            prefix = "" if (not existing or existing.endswith("\n")) else "\n"
            exclude_file.write_text(f"{existing}{prefix}.worktrees/\n", encoding="utf-8")
    except OSError:
        pass


def resolve_sigmap_binary() -> Optional[str]:
    """Locates a runnable local `sigmap` executable, including nvm Node installations."""
    seen: set[Path] = set()
    candidates: List[Path] = []

    which_path = shutil.which("sigmap")
    if which_path:
        candidates.append(Path(which_path))

    candidates.extend(
        [
            Path.home() / ".local" / "bin" / "sigmap",
            Path("/usr/local/bin/sigmap"),
        ]
    )

    nvm_versions_dir = Path.home() / ".nvm" / "versions" / "node"
    if nvm_versions_dir.is_dir():
        discovered = sorted(
            nvm_versions_dir.glob("*/bin/sigmap"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        candidates.extend(discovered)

    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    return None


def _run_sigmap_in_worktree(worktree_path: str) -> bool:
    """Best-effort runs `sigmap` in a newly provisioned worktree to generate context."""
    sigmap_bin = resolve_sigmap_binary()
    if not sigmap_bin:
        logger.debug("sigmap binary not found; skipping post-worktree sigmap run for %s", worktree_path)
        return False
    env = os.environ.copy()
    bin_dir = str(Path(sigmap_bin).parent)
    existing_path = env.get("PATH", "")
    if bin_dir not in existing_path.split(os.pathsep):
        env["PATH"] = f"{bin_dir}{os.pathsep}{existing_path}" if existing_path else bin_dir
    try:
        res = subprocess.run(
            [sigmap_bin],
            cwd=worktree_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
        )
        if res.returncode == 0:
            logger.info("Generated sigmap context in newly created worktree %s", worktree_path)
            return True
        logger.warning(
            "sigmap exited with %d in worktree %s: %s",
            res.returncode,
            worktree_path,
            (res.stderr or res.stdout or "").strip()[:240],
        )
    except Exception as exc:
        logger.warning("Non-fatal error running sigmap in worktree %s: %s", worktree_path, exc)
    return False


def setup_issue_worktree(
    project_path: str,
    issue: Issue,
    worktree_root: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Idempotently provisions an isolated git worktree for `issue`.
    Returns `(worktree_path_str, branch_name)` on success, or `(None, None)` if
    `project_path` is not a git repository or worktree creation fails.
    """
    if not is_git_repository(project_path):
        return None, None

    try:
        repo_dir = Path(project_path).resolve()
        slug = build_issue_worktree_slug(issue)
        branch = (issue.branch_name or "").strip() or f"feature/{slug}"

        if worktree_root and worktree_root.strip():
            wt_base = Path(worktree_root.strip()).resolve()
        else:
            wt_base = repo_dir / ".worktrees"
            _ensure_worktrees_git_excluded(repo_dir)

        wt_base.mkdir(parents=True, exist_ok=True)
        wt_path = (wt_base / slug).resolve()

        # Check if already registered and present on disk
        if wt_path.exists() and (wt_path / ".git").exists():
            subprocess.run(
                ["git", "checkout", "-B", branch],
                cwd=str(wt_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )
            return str(wt_path), branch

        subprocess.run(
            ["git", "worktree", "prune"],
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )

        # Determine appropriate `git worktree add` command
        local_br = subprocess.run(
            ["git", "branch", "--list", branch],
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        if local_br.returncode == 0 and local_br.stdout.strip():
            cmd = ["git", "worktree", "add", "--force", str(wt_path), branch]
        else:
            rem_br = subprocess.run(
                ["git", "branch", "-r", "--list", f"origin/{branch}"],
                cwd=str(repo_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            if rem_br.returncode == 0 and rem_br.stdout.strip():
                cmd = ["git", "worktree", "add", "--force", "-b", branch, str(wt_path), f"origin/{branch}"]
            else:
                cmd = ["git", "worktree", "add", "--force", "-B", branch, str(wt_path)]

        res = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
        )
        if res.returncode == 0 and wt_path.exists():
            logger.info("Provisioned git worktree for %s at %s (branch=%s)", issue.id, wt_path, branch)
            _run_sigmap_in_worktree(str(wt_path))
            return str(wt_path), branch

        # Retry once after cleaning stale directory
        if wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
            subprocess.run(
                ["git", "worktree", "prune"],
                cwd=str(repo_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            res2 = subprocess.run(
                cmd,
                cwd=str(repo_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=30,
            )
            if res2.returncode == 0 and wt_path.exists():
                logger.info("Provisioned git worktree on retry for %s at %s", issue.id, wt_path)
                _run_sigmap_in_worktree(str(wt_path))
                return str(wt_path), branch
        logger.warning(
            "Failed provisioning worktree for %s (%s), falling back to project root: %s",
            issue.id,
            project_path,
            (res.stderr or res.stdout or "").strip(),
        )
    except Exception as exc:
        logger.warning("Worktree setup error for %s: %s", issue.id, exc)

    return None, None


def cleanup_issue_worktree(project_path: str, worktree_path: Optional[str]) -> bool:
    """Safely removes and prunes an issue's dedicated git worktree."""
    if not worktree_path:
        return False
    try:
        wt = Path(worktree_path).resolve()
        if project_path and Path(project_path).is_dir():
            repo_dir = Path(project_path).resolve()
            if wt == repo_dir:
                return False
            if (repo_dir / ".git").exists():
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(wt)],
                    cwd=str(repo_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                )
                subprocess.run(
                    ["git", "worktree", "prune"],
                    cwd=str(repo_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                )
        if wt.exists() and ".worktrees" in wt.parts:
            shutil.rmtree(wt, ignore_errors=True)
        return not wt.exists()
    except Exception as exc:
        logger.warning("Non-fatal error cleaning worktree %s: %s", worktree_path, exc)
        return False


def _legacy_full_flow_command(stop_phase: FlowStopPhase, base_command: str = "/full-flow-todo") -> str:
    cmd = (base_command or "/full-flow-todo").strip()
    if stop_phase == FlowStopPhase.QUICK:
        return f"{cmd} quick"
    if stop_phase == FlowStopPhase.PHASE_1:
        return f"{cmd} 1"
    if stop_phase == FlowStopPhase.PHASE_2:
        return f"{cmd} 2"
    return cmd


DEFAULT_FULL_FLOW_SKILL_PATH = PLUGIN_DIR / "skills" / "full-flow-todo" / "SKILL.md"
DEFAULT_FULL_FLOW_SWARM_SKILL_PATH = PLUGIN_DIR / "skills" / "full-flow-todo-swarm" / "SKILL.md"
_SKILL_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*(?:\n|$)", re.DOTALL)
_DEFAULT_FULL_FLOW_FALLBACK = """# Issue Completion Protocol
[verify](slashCommand;verify) ->
[save-todo](slashCommand;save-todo) ->
[review](slashCommand;review) ->
[address](slashCommand;address) ->
[merge-todo](slashCommand;merge-todo)"""


def _load_full_flow_skill_content(skill_path: Path = DEFAULT_FULL_FLOW_SWARM_SKILL_PATH) -> str:
    """Reads a full-flow SKILL.md from disk (no cache) and strips YAML frontmatter."""
    try:
        raw = skill_path.read_text(encoding="utf-8")
        body = _SKILL_FRONTMATTER_RE.sub("", raw, count=1).strip()
        if body:
            return body
    except Exception as exc:
        logger.warning("Failed to read full-flow SKILL.md at %s: %s", skill_path, exc)
    return _DEFAULT_FULL_FLOW_FALLBACK


def find_latest_plan_dir(exec_cwd: Optional[str]) -> Optional[Path]:
    """Returns the most recently modified `.agents/plans/<slug>` directory in `exec_cwd`, if any."""
    if not exec_cwd:
        return None
    plans_root = Path(exec_cwd) / ".agents" / "plans"
    if not plans_root.is_dir():
        return None
    candidates = [p for p in plans_root.iterdir() if p.is_dir()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
    return candidates[0]


def count_compiled_plan_tasks(exec_cwd: Optional[str]) -> Optional[int]:
    """
    Counts leaf tasks in the active `.agents/plans/<slug>/` directory (`compiled/status.json`,
    `compiled/waves.json`, or `graph.json`). Returns None when no structured plan file exists.
    """
    plan_dir = find_latest_plan_dir(exec_cwd)
    if plan_dir is None:
        return None
    status_file = plan_dir / "compiled" / "status.json"
    if status_file.is_file():
        try:
            data = json.loads(status_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tasks"), list):
                return len(data["tasks"])
        except Exception:
            pass
    waves_file = plan_dir / "compiled" / "waves.json"
    if waves_file.is_file():
        try:
            data = json.loads(waves_file.read_text(encoding="utf-8"))
            waves = data.get("waves") if isinstance(data, dict) else data
            if isinstance(waves, list):
                total = 0
                for w in waves:
                    if isinstance(w, list):
                        total += len(w)
                    elif isinstance(w, dict) and isinstance(w.get("tasks"), list):
                        total += len(w["tasks"])
                if total > 0:
                    return total
        except Exception:
            pass
    graph_file = plan_dir / "graph.json"
    if graph_file.is_file():
        try:
            data = json.loads(graph_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("tasks"), list):
                    return len(data["tasks"])
                if isinstance(data.get("nodes"), list):
                    leaves = [
                        n
                        for n in data["nodes"]
                        if isinstance(n, dict) and not n.get("children")
                    ]
                    return len(leaves) if leaves else len(data["nodes"])
        except Exception:
            pass
    return None


def should_use_swarm_for_stage2(
    stop_phase: FlowStopPhase,
    *,
    use_swarm: bool = True,
    plan_task_count: Optional[int] = None,
    min_swarm_tasks: int = 4,
) -> bool:
    """
    Adaptive Stage 2 swarm gate:
    - Never uses `/swarm` when `use_swarm=False` or `stop_phase == QUICK`.
    - Bypasses `/swarm` when a compiled plan exists and has `< min_swarm_tasks` (default 4) tasks,
      using single-coordinator `/full-flow-todo` + `invoke_subagent` instead.
    """
    if not use_swarm:
        return False
    if stop_phase == FlowStopPhase.QUICK:
        return False
    if plan_task_count is not None and plan_task_count < max(1, int(min_swarm_tasks)):
        return False
    return True


def _build_stage2_context_header(
    stop_phase: FlowStopPhase,
    *,
    issue: Optional[Issue] = None,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    plan_dir: Optional[Path] = None,
) -> str:
    """Builds a compact (<180-token) handoff block for a fresh Stage 2 conversation."""
    parts: List[str] = [f"Requested Mode / Stop Phase: `{stop_phase.value}`"]
    if issue is not None:
        parts.append(f"Issue: `{issue.id}` — {issue.title}")
        if issue.target_files:
            parts.append(f"Target Files: {', '.join(issue.target_files[:12])}")
    if worktree_path:
        br = branch_name or (issue.branch_name if issue else None) or "feature-branch"
        parts.append(
            f"Worktree: `{worktree_path}` on branch `{br}` (never checkout `main` inside the worktree)."
        )
    elif branch_name:
        parts.append(f"Branch: `{branch_name}`")
    if plan_dir is not None:
        parts.append(
            f"Stage 1 Plan Artifacts: `{plan_dir}` (`handoff.md`, `plan.md`, `graph.json`, `compiled/waves.json`)."
        )
    else:
        parts.append(
            "Stage 1 Plan Artifacts: inspect `.agents/plans/` (`handoff.md` and `compiled/waves.json`)."
        )
    return "\n".join(f"- {p}" for p in parts)


def build_full_flow_prompt(
    stop_phase: FlowStopPhase,
    *,
    use_swarm: bool = True,
    issue: Optional[Issue] = None,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    skill_path: Optional[Path] = None,
    plan_task_count: Optional[int] = None,
    min_swarm_tasks: int = 4,
    fresh_conversation: bool = False,
    workflow: Optional[models.WorkflowSettings] = None,
) -> str:
    """
    Formats the Stage 2 execution prompt with explicit `stop_phase` propagation,
    adaptive `/swarm` gating, and modular `WorkflowSettings` overrides.
    """
    wf = workflow or models.WorkflowSettings()
    if skill_path is not None:
        body = _load_full_flow_skill_content(skill_path)
        if stop_phase == FlowStopPhase.FULL and issue is None and not fresh_conversation:
            return body
        header = _build_stage2_context_header(
            stop_phase,
            issue=issue,
            worktree_path=worktree_path,
            branch_name=branch_name,
        )
        return f"{header}\n\n{body}"

    effective_swarm = should_use_swarm_for_stage2(
        stop_phase,
        use_swarm=use_swarm,
        plan_task_count=plan_task_count,
        min_swarm_tasks=min_swarm_tasks,
    )
    exec_root = worktree_path or (issue.worktree_path if issue else None) or (issue.project_path if issue else None)
    plan_dir = find_latest_plan_dir(exec_root)

    override_note = ""
    if wf.external_skill_overrides:
        override_lines = "\n".join(f"- `{k}` -> `{v}`" for k, v in wf.external_skill_overrides.items())
        override_note = f"\n\nConfigured Skill Overrides:\n{override_lines}"

    if not effective_swarm:
        custom_stage2_body = _load_optional_skill_body(wf.stage2_skill_path)
        if custom_stage2_body:
            header = _build_stage2_context_header(
                stop_phase,
                issue=issue,
                worktree_path=worktree_path,
                branch_name=branch_name,
                plan_dir=plan_dir,
            )
            return f"Stage 2 Handoff Context:\n{header}{override_note}\n\n{custom_stage2_body}"
        cmd_line = _legacy_full_flow_command(stop_phase, base_command=wf.stage2_command)
        if not fresh_conversation and not override_note:
            return cmd_line
        header = _build_stage2_context_header(
            stop_phase,
            issue=issue,
            worktree_path=worktree_path,
            branch_name=branch_name,
            plan_dir=plan_dir,
        )
        return f"{cmd_line}\n\nStage 2 Handoff Context:\n{header}{override_note}"

    swarm_skill_path = (
        Path(wf.stage2_swarm_skill_path).expanduser()
        if wf.stage2_swarm_skill_path and Path(wf.stage2_swarm_skill_path).expanduser().is_file()
        else DEFAULT_FULL_FLOW_SWARM_SKILL_PATH
    )
    swarm_body = _load_full_flow_skill_content(swarm_skill_path)
    swarm_cmd = (wf.stage2_swarm_command or "/swarm").strip()
    issue_head = f"{issue.id}: {issue.title}" if issue is not None else "Stage 2 Execution"
    header = _build_stage2_context_header(
        stop_phase,
        issue=issue,
        worktree_path=worktree_path,
        branch_name=branch_name,
        plan_dir=plan_dir,
    )
    return f"{swarm_cmd} {issue_head} (mode={stop_phase.value})\n\nStage 2 Handoff Context:\n{header}{override_note}\n\n{swarm_body}"


def _collect_closeout_git_context(
    exec_cwd: Optional[str],
    *,
    target_branch: str = "main",
    base_commit_sha: Optional[str] = None,
) -> dict[str, str]:
    """Collects bounded, read-only git log, diff --stat, and working-tree status for Stage 3 Closeout."""
    out: dict[str, str] = {"commits": "", "diff_stat": "", "status": ""}
    if not exec_cwd or not is_git_repository(exec_cwd):
        return out

    def _run_git(*args: str, max_lines: int = 30) -> str:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=exec_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=8,
            )
            if proc.returncode != 0:
                return ""
            lines = [ln.rstrip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            if len(lines) > max_lines:
                extra = len(lines) - max_lines
                lines = lines[:max_lines] + [f"... (+{extra} more lines)"]
            return "\n".join(lines)
        except Exception:
            return ""

    base_ref = (base_commit_sha or "").strip()
    if not base_ref:
        # Prefer origin/<target_branch>, then <target_branch>
        for candidate in (f"origin/{target_branch}", target_branch):
            if _run_git("rev-parse", "--verify", "--quiet", candidate, max_lines=2):
                base_ref = candidate
                break

    if base_ref:
        out["commits"] = _run_git("log", "--oneline", f"{base_ref}..HEAD", max_lines=20)
        out["diff_stat"] = _run_git("diff", "--stat", f"{base_ref}...HEAD", max_lines=40)
    else:
        out["commits"] = _run_git("log", "--oneline", "-n", "15", max_lines=15)
    out["status"] = _run_git("status", "--short", max_lines=30)
    return out


def _read_closeout_plan_context(exec_cwd: Optional[str]) -> Tuple[Optional[Path], Optional[str], Optional[str]]:
    """Reads concise excerpts of Stage 1/2 plan artifacts (`compiled/status.json`, `handoff.md`) for Stage 3."""
    plan_dir = find_latest_plan_dir(exec_cwd)
    if plan_dir is None:
        return None, None, None

    status_excerpt: Optional[str] = None
    handoff_excerpt: Optional[str] = None

    status_file = plan_dir / "compiled" / "status.json"
    if status_file.is_file():
        try:
            raw_status = status_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw_status:
                status_excerpt = raw_status[:600] + ("..." if len(raw_status) > 600 else "")
        except OSError:
            pass

    handoff_file = plan_dir / "handoff.md"
    if handoff_file.is_file():
        try:
            raw_handoff = handoff_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw_handoff:
                handoff_excerpt = raw_handoff[:900] + ("..." if len(raw_handoff) > 900 else "")
        except OSError:
            pass

    return plan_dir, status_excerpt, handoff_excerpt


def build_closeout_prompt(
    issue: Issue,
    run: WorkflowRun,
    *,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    target_branch: str = "main",
    stage2_summary: Optional[str] = None,
    workflow: Optional[models.WorkflowSettings] = None,
) -> str:
    """
    Formats the dedicated Stage 3 (Closeout) prompt for a brand-new conversation,
    respecting modular `WorkflowSettings` commands and optional external steps.
    """
    wf = workflow or models.WorkflowSettings()
    mode = run.stop_phase
    wt = worktree_path or run.worktree_path or issue.worktree_path
    br = branch_name or run.branch_name or issue.branch_name or f"feature/{issue.id.lower()}"
    proj = run.project_path or issue.project_path or "."
    exec_cwd = _resolve_existing_cwd(wt, proj)

    git_ctx = _collect_closeout_git_context(
        exec_cwd,
        target_branch=target_branch,
        base_commit_sha=run.base_commit_sha,
    )
    plan_dir, status_excerpt, handoff_excerpt = _read_closeout_plan_context(exec_cwd)

    lines: List[str] = [
        f"[Todo Issues Stage 3: Closeout — {issue.id}] {issue.title}",
        "",
        "You are starting a **fresh Stage 3 Closeout conversation** for an already-implemented issue.",
        "Stage 1 (`/new`) and Stage 2 (implementation & quality audits) are complete on the feature branch.",
        "Your job is to verify, test, open the PR, review/address if needed, merge via GitHub REST API, and delete the worktree.",
        "",
        "## Issue Context",
        f"- Issue ID: `{issue.id}`",
        f"- Title: {issue.title}",
        f"- Priority: `{issue.priority.value}`",
        f"- Mode: `{mode.value}`",
    ]
    if issue.feature:
        lines.append(f"- Feature: `{issue.feature}`")
    if issue.labels:
        lines.append(f"- Labels: {', '.join(issue.labels)}")
    if issue.source_citation:
        lines.append(f"- Source Citation: `{issue.source_citation}`")
    if issue.target_files:
        lines.append(f"- Target Files: {', '.join(issue.target_files[:16])}")
    if issue.description.strip():
        desc = issue.description.strip()
        if len(desc) > 2000:
            desc = desc[:2000].rstrip() + "\n... (truncated)"
        lines.extend(["", "### Description", desc])
    if issue.acceptance_criteria:
        lines.extend(["", "### Acceptance Criteria"])
        for item in issue.acceptance_criteria:
            lines.append(f"- {item}")

    lines.extend(
        [
            "",
            "## Repository & Worktree Environment",
            f"- Primary Repo: `{proj}`",
            f"- Feature Branch: `{br}`",
            f"- Target Base Branch: `{target_branch}`",
        ]
    )
    if wt:
        lines.append(f"- Dedicated Worktree: `{wt}`")
        lines.append(
            f"- **CRITICAL WORKTREE RULE**: Perform all edits, tests, and commits inside `{wt}` on `{br}`. "
            f"NEVER run `git checkout {target_branch}` or `gh pr merge --delete-branch` inside the worktree."
        )
    if run.base_commit_sha:
        lines.append(f"- Base Commit SHA: `{run.base_commit_sha}`")
    if run.conversation_id:
        lines.append(f"- Previous Stage 2 Conversation: `{run.conversation_id}`")
    if plan_dir is not None:
        lines.append(
            f"- Plan Artifacts: `{plan_dir}` (`handoff.md`, `plan.md`, `compiled/status.json`)"
        )

    if git_ctx["commits"] or git_ctx["diff_stat"] or git_ctx["status"]:
        lines.extend(["", "## Current Implementation Snapshot"])
        if git_ctx["commits"]:
            lines.extend(["### Commits on Branch", "```", git_ctx["commits"], "```"])
        if git_ctx["diff_stat"]:
            lines.extend(["### Changed Files (`git diff --stat`)", "```", git_ctx["diff_stat"], "```"])
        lines.extend(
            [
                "### Working Tree Status",
                "```",
                git_ctx["status"] or "(clean)",
                "```",
            ]
        )

    if status_excerpt:
        lines.extend(["", "### Plan Execution Status (`compiled/status.json`)", "```json", status_excerpt, "```"])
    if handoff_excerpt:
        lines.extend(["", "### Stage 1 Handoff (`handoff.md`)", handoff_excerpt])
    if stage2_summary and stage2_summary.strip():
        s2 = stage2_summary.strip()
        if len(s2) > 800:
            s2 = s2[:800].rstrip() + "..."
        lines.extend(["", "### Stage 2 Final Notes", s2])

    lines.extend(["", "## Stage 3 Closeout Procedure"])
    wt_arg = wt or proj
    custom_stage3_body = _load_optional_skill_body(wf.stage3_skill_path)
    if custom_stage3_body:
        lines.append(custom_stage3_body)
    else:
        step_num = 1
        verify_cmd = (wf.stage3_verify_command or "").strip() if mode != FlowStopPhase.QUICK else ""
        save_cmd = (wf.stage3_save_command or "").strip()
        review_cmd = (wf.stage3_review_command or "").strip() if mode != FlowStopPhase.QUICK else ""
        address_cmd = (wf.stage3_address_command or "").strip() if mode != FlowStopPhase.QUICK else ""
        merge_cmd = (wf.stage3_merge_command or "").strip()

        if mode == FlowStopPhase.QUICK:
            lines.append("Mode is **`quick`** — skip verification and PR review. Execute only:")
        else:
            lines.append("Mode is **`full`** — execute the configured closeout steps cleanly:")

        if verify_cmd:
            lines.extend(
                [
                    f"{step_num}. **`{verify_cmd}`**:",
                    f"   - Reconcile affected docs/ADRs and targeted seam tests against `git diff {target_branch}...HEAD`.",
                ]
            )
            step_num += 1
        if save_cmd:
            lines.extend(
                [
                    f"{step_num}. **`{save_cmd}`** (`{PLUGIN_DIR}/skills/save-todo/SKILL.md`):",
                    f"   - Run `python3 {PLUGIN_DIR}/scripts/ti_closeout_preflight.py inspect --run-checks --timeout 180`.",
                    f"   - Fix any regressions introduced by this task, then commit, push, and open the PR via `ti_closeout_preflight.py ship --message \"...\" --body-file /tmp/pr_body_$$.md --cleanup-body-file --base {target_branch}`.",
                ]
            )
            step_num += 1
        if review_cmd:
            lines.extend(
                [
                    f"{step_num}. **Bounded PR Review (`{review_cmd}`)**:",
                    f"   - Run `{review_cmd}` inside an isolated read-only subagent (`Model=\"inherit\"`, scoped strictly to `git diff {target_branch}...HEAD`, `<400`-token findings).",
                ]
            )
            if address_cmd:
                lines.append(
                    f"   - If actionable issues exist: run `{address_cmd}` and re-check (**max 2 review/address rounds**), then proceed."
                )
            step_num += 1
        if merge_cmd:
            lines.extend(
                [
                    f"{step_num}. **`{merge_cmd}`** (`{PLUGIN_DIR}/skills/merge-todo/SKILL.md`):",
                    f'   - Run `python3 {PLUGIN_DIR}/scripts/ti_merge_worktree.py --worktree "{wt_arg}" --method squash --base "{target_branch}"`.',
                ]
            )

    lines.extend(
        [
            "",
            "## Completion Requirement",
            "- Do NOT stop until the PR is merged into `" + target_branch + "` and `git worktree list` no longer includes this issue's worktree.",
            "- End with a concise 5-line closeout receipt: `PR URL`, `PR #`, `merge_sha`, `worktree_removed`, and `hook_status`.",
        ]
    )
    return "\n".join(lines)


_SUBAGENT_CREATED_RE = re.compile(r'"conversationId"\s*:\s*"([a-f0-9-]{36})"', re.IGNORECASE)
_BG_TASK_ID_RE = re.compile(
    r"Tool is running as a background task with task id:\s*([^\s\r\n\\\"']+)",
    re.IGNORECASE,
)
_SYSTEM_SENDER_RE = re.compile(r"\bsender=([^\s\]\r\n]+)")
_SYSTEM_SUBAGENT_ERR_RE = re.compile(
    r'with id\s+"([a-f0-9-]{36})"\s+encountered an error|'
    r'\bsubagent\b[^"\n]*?\b([a-f0-9-]{36})\b[^.\n]*?\b(?:stopped|failed|terminated|killed|errored)\b',
    re.IGNORECASE,
)
_TASK_STATUS_RE = re.compile(
    r"^\s*Task:\s*([^\s\r\n]+).*?^\s*Status:\s*(DONE|FAILED|ERROR|CANCELED|CANCELLED)\b",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_JSON_ARRAY_RE = re.compile(r"(\[\s*\{.*\}\s*\])", re.DOTALL)
_INACTIVE_SUBAGENT_STATES = frozenset(
    {"idle", "errored", "stopped", "killed", "completed", "failed", "waiting_for_message"}
)
_AMBIENT_SWARM_MEMBER_RE = re.compile(r"^(?:narrator|monitor)(?:-\d+)?$", re.IGNORECASE)
_BOARD_MENTION_RE = re.compile(r"(?:^|(?<!\w))@([a-zA-Z0-9][a-zA-Z0-9_-]*)")
_SWARM_WAIT_GENERIC_RE = re.compile(r"\bWaiting for a message\b", re.IGNORECASE)


def _is_ignored_swarm_member(name: str) -> bool:
    """Returns True for coordinator, broadcast `all`, and ambient narrator/monitor roles."""
    cleaned = (name or "").strip().lower()
    if not cleaned or cleaned in ("coordinator", "all"):
        return True
    if cleaned.startswith("coordinator-"):
        return True
    return bool(_AMBIENT_SWARM_MEMBER_RE.match(cleaned))


def _discard_swarm_worker_or_group(
    pending_subagents: set[str],
    known_swarm_workers: set[str],
    name: str,
) -> None:
    """Removes `swarm:<name>` (and any `swarm:<name>-*` group prefix) from tracked sets."""
    cleaned = (name or "").strip().lower()
    if not cleaned:
        return
    exact_key = f"swarm:{cleaned}"
    group_prefix = f"swarm:{cleaned}-"
    for entry in list(pending_subagents):
        if entry == exact_key or entry.startswith(group_prefix):
            pending_subagents.discard(entry)
    worker_prefix = f"{cleaned}-"
    for worker in list(known_swarm_workers):
        if worker == cleaned or worker.startswith(worker_prefix):
            known_swarm_workers.discard(worker)


def _extract_json_dicts(content: str) -> List[dict]:
    """Extracts JSON dict payloads from a GENERIC tool result string."""
    stripped = (content or "").strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return [parsed]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except (json.JSONDecodeError, TypeError):
        pass

    results: List[dict] = []
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(stripped):
        brace_pos = stripped.find("{", idx)
        if brace_pos == -1:
            break
        try:
            obj, end_offset = decoder.raw_decode(stripped[brace_pos:])
            if isinstance(obj, dict):
                results.append(obj)
            idx = brace_pos + max(1, end_offset)
        except (json.JSONDecodeError, ValueError):
            idx = brace_pos + 1
    return results


def _register_swarm_member(
    pending_subagents: set[str],
    known_swarm_workers: set[str],
    swarm_cid_to_name: dict[str, str],
    raw_name: object,
    raw_cid: object = None,
) -> None:
    """Registers a non-ambient swarm worker in `pending_subagents` and `known_swarm_workers`."""
    name_lower = str(raw_name or "").strip().lower()
    if _is_ignored_swarm_member(name_lower):
        return
    known_swarm_workers.add(name_lower)
    pending_subagents.add(f"swarm:{name_lower}")
    cid_str = str(raw_cid or "").strip().lower()
    if cid_str and UUID_PATTERN.fullmatch(cid_str):
        swarm_cid_to_name[cid_str] = name_lower


def _handle_swarm_post_message(
    text: str,
    pending_subagents: set[str],
    known_swarm_workers: set[str],
) -> None:
    """Updates tracked swarm worker activity from a coordinator `post_message` body."""
    if not text:
        return
    mentions = [m.lower() for m in _BOARD_MENTION_RE.findall(text)]
    if not mentions and "[done]" in text.lower():
        for entry in list(pending_subagents):
            if entry.startswith("swarm:"):
                pending_subagents.discard(entry)
        return

    for mention in mentions:
        if mention == "all":
            for worker in known_swarm_workers:
                pending_subagents.add(f"swarm:{worker}")
        elif _is_ignored_swarm_member(mention):
            continue
        elif mention in known_swarm_workers:
            pending_subagents.add(f"swarm:{mention}")
        else:
            group_matches = [w for w in known_swarm_workers if w.startswith(f"{mention}-")]
            if group_matches:
                for worker in group_matches:
                    pending_subagents.add(f"swarm:{worker}")
            else:
                known_swarm_workers.add(mention)
                pending_subagents.add(f"swarm:{mention}")


def _reconcile_swarm_status(
    members: list[object],
    pending_subagents: set[str],
    known_swarm_workers: set[str],
    swarm_cid_to_name: dict[str, str],
) -> None:
    """Reconciles `swarm{action:"status"}` member states against tracked swarm workers."""
    for member in members:
        if not isinstance(member, dict):
            continue
        m_name = str(member.get("name") or "").strip().lower()
        if _is_ignored_swarm_member(m_name):
            continue
        m_state = str(member.get("state") or "").strip().lower()
        is_killed = bool(member.get("killed"))
        m_cid = str(
            member.get("conversation_id") or member.get("conversationId") or ""
        ).strip().lower()
        if m_cid and UUID_PATTERN.fullmatch(m_cid):
            swarm_cid_to_name[m_cid] = m_name
        key = f"swarm:{m_name}"
        if is_killed or m_state == "killed":
            pending_subagents.discard(key)
            known_swarm_workers.discard(m_name)
        elif m_state == "working":
            known_swarm_workers.add(m_name)
            pending_subagents.add(key)
        else:
            known_swarm_workers.add(m_name)
            pending_subagents.discard(key)


def _reconcile_read_board_messages(
    messages: list[object],
    pending_subagents: set[str],
    known_swarm_workers: set[str],
    seen_board_seqs: set[int],
) -> None:
    """Marks non-ambient workers idle when unseen `read_board` posts target `@coordinator` or `[done]`."""
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        seq_val = msg.get("seq")
        if isinstance(seq_val, int):
            if seq_val in seen_board_seqs:
                continue
            seen_board_seqs.add(seq_val)
        agent_name = str(msg.get("agent") or "").strip().lower()
        msg_text = str(msg.get("text") or "")
        if _is_ignored_swarm_member(agent_name):
            continue
        known_swarm_workers.add(agent_name)
        mentions = {m.lower() for m in _BOARD_MENTION_RE.findall(msg_text)}
        if "coordinator" in mentions or "[done]" in msg_text.lower():
            pending_subagents.discard(f"swarm:{agent_name}")


def _parse_tool_arg(raw: object) -> object:
    """Decodes JSON-encoded tool argument values while preserving native Python types."""
    if not isinstance(raw, str):
        return raw
    stripped = raw.strip()
    if not stripped:
        return ""
    try:
        return json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        return raw


def _tool_arg_bool(args: dict[str, object], *keys: str, default: bool = False) -> bool:
    for key in keys:
        if key in args:
            val = _parse_tool_arg(args[key])
            if isinstance(val, bool):
                return val
            if isinstance(val, str):
                lowered = val.strip().lower()
                if lowered in ("true", "1", "yes"):
                    return True
                if lowered in ("false", "0", "no"):
                    return False
            return bool(val)
    return default


def _tool_arg_str(args: dict[str, object], *keys: str, default: str = "") -> str:
    for key in keys:
        if key in args:
            val = _parse_tool_arg(args[key])
            if val is None:
                return default
            return str(val).strip()
    return default


def _clear_matching_timers(pending_tasks: dict[str, str], trigger_id: str) -> None:
    """Clears `trigger_id` and any pending timers whose TimerCondition is satisfied by `trigger_id`."""
    trigger_lower = trigger_id.strip().lower()
    pending_tasks.pop(trigger_id, None)
    for tid, cond in list(pending_tasks.items()):
        cond_lower = (cond or "").strip().lower()
        if (cond_lower == "any" and trigger_lower != "system") or (
            cond_lower not in ("", "never", "any") and cond_lower == trigger_lower
        ):
            pending_tasks.pop(tid, None)


def _pop_bg_tool_meta(
    recent_bg_tool_meta: List[Tuple[str, bool, str]], content: str
) -> Optional[Tuple[str, bool, str]]:
    """Matches a background-task GENERIC output with the corresponding tool invocation metadata."""
    if not recent_bg_tool_meta:
        return None
    if "Task Description: Timer:" in content or "Task Description: Cron:" in content:
        for idx, item in enumerate(recent_bg_tool_meta):
            if item[0] == "schedule":
                return recent_bg_tool_meta.pop(idx)
    return recent_bg_tool_meta.pop(0)


def extract_pending_async_work(
    records: List[TranscriptRecord],
    *,
    conversation_id: Optional[str] = None,
) -> Tuple[set[str], dict[str, str]]:
    """
    Scans a full conversation transcript in file/append chronological order to find
    unresolved asynchronous subagents, native swarm workers/waits, and non-daemon
    background tasks (schedule, run_workflow, run_command).

    Processes records in append order (not sorted by `step_index`, which can wrap or
    interleave on server restarts and concurrent turns) and ignores subagent transcript
    contents leaked via `read_file`.
    Returns `(pending_subagents, pending_tasks)` where `pending_tasks` maps `task_id -> timer_condition`.
    """
    pending_subagents: set[str] = set()
    pending_tasks: dict[str, str] = {}
    known_swarm_workers: set[str] = set()
    swarm_cid_to_name: dict[str, str] = {}
    seen_board_seqs: set[int] = set()
    recent_bg_tool_meta: List[Tuple[str, bool, str]] = []
    recent_subagent_launches = 0
    recent_list_subagents = False
    recent_list_tasks = False
    recent_swarm_adds = 0
    recent_swarm_statuses = 0
    recent_swarm_kills = 0
    recent_read_boards = 0
    recent_swarm_waits = 0
    recent_other_tools = 0
    swarm_wait_turn_pending = False

    for rec in records:
        rec_source = rec.source.upper()
        rec_type = rec.type.upper()

        if rec_source == "USER_EXPLICIT" or rec_type == "USER_INPUT":
            swarm_wait_turn_pending = False

        elif rec_source == "MODEL" and rec_type == "PLANNER_RESPONSE":
            recent_bg_tool_meta = []
            recent_subagent_launches = 0
            recent_list_subagents = False
            recent_list_tasks = False
            recent_swarm_adds = 0
            recent_swarm_statuses = 0
            recent_swarm_kills = 0
            recent_read_boards = 0
            recent_swarm_waits = 0
            recent_other_tools = 0

            tool_calls = rec.tool_calls or []
            has_swarm_wait = any(
                (tc.name or "").strip().lower() == "swarm_wait" for tc in tool_calls
            )
            if swarm_wait_turn_pending:
                if not tool_calls:
                    swarm_wait_turn_pending = False
                elif not has_swarm_wait:
                    pending_tasks.pop("swarm_wait", None)
                    swarm_wait_turn_pending = False
            elif not has_swarm_wait:
                pending_tasks.pop("swarm_wait", None)

            for tc in tool_calls:
                name = (tc.name or "").strip().lower()
                args = tc.arguments if isinstance(tc.arguments, dict) else {}

                if name == "invoke_subagent":
                    recent_subagent_launches += 1
                elif name == "send_message":
                    recipient = _tool_arg_str(args, "Recipient", "recipient").lower()
                    if recipient and UUID_PATTERN.fullmatch(recipient):
                        pending_subagents.add(recipient)
                elif name == "manage_subagents":
                    action = _tool_arg_str(args, "Action", "action").lower()
                    if action == "kill_all":
                        pending_subagents.clear()
                    elif action == "kill":
                        raw_ids = _parse_tool_arg(
                            args.get("ConversationIds") if "ConversationIds" in args else args.get("conversation_ids")
                        )
                        if isinstance(raw_ids, list):
                            for cid in raw_ids:
                                pending_subagents.discard(str(cid).strip().lower())
                    elif action == "list":
                        recent_list_subagents = True
                elif name == "manage_task":
                    action = _tool_arg_str(args, "Action", "action").lower()
                    if action == "kill":
                        tid = _tool_arg_str(args, "TaskId", "task_id")
                        if tid:
                            pending_tasks.pop(tid, None)
                    elif action == "list":
                        recent_list_tasks = True
                elif name == "schedule":
                    is_daemon = _tool_arg_bool(args, "IsDaemon", "is_daemon", default=False)
                    cond = _tool_arg_str(args, "TimerCondition", "timer_condition", default="never") or "never"
                    recent_bg_tool_meta.append(("schedule", is_daemon, cond))
                elif name == "run_command":
                    is_daemon = _tool_arg_bool(args, "IsDaemon", "is_daemon", default=False)
                    recent_bg_tool_meta.append(("run_command", is_daemon, "never"))
                elif name == "run_workflow":
                    recent_bg_tool_meta.append(("run_workflow", False, "never"))
                elif name == "swarm":
                    action = _tool_arg_str(args, "action").lower()
                    if action == "add":
                        recent_swarm_adds += 1
                    elif action == "status":
                        recent_swarm_statuses += 1
                    elif action == "kill":
                        recent_swarm_kills += 1
                        kill_target = _tool_arg_str(args, "name").lower()
                        if kill_target and not _is_ignored_swarm_member(kill_target):
                            _discard_swarm_worker_or_group(
                                pending_subagents, known_swarm_workers, kill_target
                            )
                elif name == "post_message":
                    _handle_swarm_post_message(
                        _tool_arg_str(args, "text"), pending_subagents, known_swarm_workers
                    )
                elif name == "read_board":
                    recent_read_boards += 1
                elif name == "swarm_wait":
                    recent_swarm_waits += 1
                    pending_tasks["swarm_wait"] = "any"
                    swarm_wait_turn_pending = True
                else:
                    recent_other_tools += 1

        elif rec_type == "GENERIC" and rec.content:
            content = rec.content

            # Reconcile authoritative manage_subagents list output
            if recent_list_subagents:
                if "You have 0 active subagent(s)" in content:
                    pending_subagents.clear()
                    recent_list_subagents = False
                elif "active subagent(s):" in content:
                    m_arr = _JSON_ARRAY_RE.search(content)
                    if m_arr:
                        try:
                            items = json.loads(m_arr.group(1))
                            if isinstance(items, list):
                                for item in items:
                                    if isinstance(item, dict):
                                        cid_val = str(item.get("conversationId") or "").strip().lower()
                                        st_val = str(item.get("state") or "").strip().lower()
                                        if cid_val and st_val in _INACTIVE_SUBAGENT_STATES:
                                            pending_subagents.discard(cid_val)
                                            _clear_matching_timers(pending_tasks, cid_val)
                        except (json.JSONDecodeError, TypeError):
                            pass
                    recent_list_subagents = False

            # Reconcile authoritative manage_task list / status output
            if recent_list_tasks:
                if "You have 0 background task(s)" in content:
                    for existing_tid in list(pending_tasks.keys()):
                        if existing_tid != "swarm_wait":
                            pending_tasks.pop(existing_tid, None)
                    recent_list_tasks = False
                elif "background task(s)" in content:
                    m_arr = _JSON_ARRAY_RE.search(content)
                    if m_arr:
                        try:
                            items = json.loads(m_arr.group(1))
                            if isinstance(items, list):
                                live_ids = {
                                    str(item.get("taskId") or "").strip()
                                    for item in items
                                    if isinstance(item, dict) and item.get("taskId")
                                }
                                for existing_tid in list(pending_tasks.keys()):
                                    if existing_tid != "swarm_wait" and existing_tid not in live_ids:
                                        pending_tasks.pop(existing_tid, None)
                        except (json.JSONDecodeError, TypeError):
                            pass
                    recent_list_tasks = False

            # Native swarm GENERIC responses (guarded by turn tool invocations)
            if (
                recent_swarm_adds > 0
                or recent_swarm_statuses > 0
                or recent_swarm_kills > 0
                or recent_read_boards > 0
            ):
                matched_add = False
                matched_status = False
                matched_kill = False
                matched_board = False
                for obj in _extract_json_dicts(content):
                    status_val = str(obj.get("status") or "").strip().lower()
                    if recent_swarm_adds > 0 and status_val == "added":
                        if "name" in obj:
                            _register_swarm_member(
                                pending_subagents,
                                known_swarm_workers,
                                swarm_cid_to_name,
                                obj.get("name"),
                                obj.get("conversation_id") or obj.get("conversationId"),
                            )
                        if isinstance(obj.get("names"), list):
                            for w_name in obj["names"]:
                                _register_swarm_member(
                                    pending_subagents, known_swarm_workers, swarm_cid_to_name, w_name
                                )
                        if isinstance(obj.get("members"), list):
                            for member in obj["members"]:
                                if isinstance(member, dict):
                                    _register_swarm_member(
                                        pending_subagents,
                                        known_swarm_workers,
                                        swarm_cid_to_name,
                                        member.get("name"),
                                        member.get("conversation_id") or member.get("conversationId"),
                                    )
                        matched_add = True

                    elif recent_swarm_statuses > 0 and isinstance(obj.get("members"), list):
                        _reconcile_swarm_status(
                            obj["members"],
                            pending_subagents,
                            known_swarm_workers,
                            swarm_cid_to_name,
                        )
                        matched_status = True

                    elif recent_swarm_kills > 0 and status_val == "killed":
                        kill_candidates: List[object] = []
                        if "name" in obj:
                            kill_candidates.append(obj.get("name"))
                        if isinstance(obj.get("names"), list):
                            kill_candidates.extend(obj["names"])
                        for k_item in kill_candidates:
                            k_name = str(k_item or "").strip().lower()
                            if k_name and not _is_ignored_swarm_member(k_name):
                                _discard_swarm_worker_or_group(
                                    pending_subagents, known_swarm_workers, k_name
                                )
                        matched_kill = True

                    elif recent_read_boards > 0 and isinstance(obj.get("messages"), list):
                        _reconcile_read_board_messages(
                            obj["messages"],
                            pending_subagents,
                            known_swarm_workers,
                            seen_board_seqs,
                        )
                        matched_board = True

                if matched_add:
                    recent_swarm_adds = max(0, recent_swarm_adds - 1)
                if matched_status:
                    recent_swarm_statuses = max(0, recent_swarm_statuses - 1)
                if matched_kill:
                    recent_swarm_kills = max(0, recent_swarm_kills - 1)
                if matched_board:
                    recent_read_boards = max(0, recent_read_boards - 1)

            if (recent_swarm_waits > 0 or recent_other_tools == 0) and _SWARM_WAIT_GENERIC_RE.search(content):
                pending_tasks["swarm_wait"] = "any"
                swarm_wait_turn_pending = True
                if recent_swarm_waits > 0:
                    recent_swarm_waits = max(0, recent_swarm_waits - 1)

            m_status = _TASK_STATUS_RE.search(content)
            if m_status:
                _clear_matching_timers(pending_tasks, m_status.group(1).strip())

            # Subagent creation only applies to actual invoke_subagent tool calls in this turn
            if recent_subagent_launches > 0 and "Created the following subagent" in content:
                for m in _SUBAGENT_CREATED_RE.finditer(content):
                    pending_subagents.add(m.group(1).lower())
                    recent_subagent_launches = max(0, recent_subagent_launches - 1)

            bg_match = _BG_TASK_ID_RE.search(content)
            if bg_match:
                tid = bg_match.group(1).strip()
                belongs_to_conv = (
                    conversation_id is None
                    or "/" not in tid
                    or tid.lower().startswith(f"{conversation_id.lower()}/")
                )
                if belongs_to_conv and recent_bg_tool_meta:
                    meta = _pop_bg_tool_meta(recent_bg_tool_meta, content)
                    if meta is not None:
                        _, is_daemon, cond = meta
                        if not is_daemon and tid:
                            pending_tasks[tid] = cond
            elif (
                "Command exited" in content
                or "Command timed out" in content
                or "No output from the command" in content
            ):
                # Synchronous run_command completed; drop its placeholder so it doesn't shift a subsequent schedule()
                for idx, item in enumerate(recent_bg_tool_meta):
                    if item[0] == "run_command":
                        recent_bg_tool_meta.pop(idx)
                        break

        elif rec_source == "SYSTEM" or rec_type == "SYSTEM_MESSAGE":
            content = rec.content or ""
            pending_tasks.pop("swarm_wait", None)
            swarm_wait_turn_pending = False

            if "All your subagents and background tasks have been stopped" in content:
                pending_subagents.clear()
                pending_tasks.clear()
            else:
                if "All your background tasks have been stopped" in content:
                    pending_tasks.clear()
                if "All your subagents have been stopped" in content:
                    pending_subagents.clear()

            for m_err in _SYSTEM_SUBAGENT_ERR_RE.finditer(content):
                failed_cid = (m_err.group(1) or m_err.group(2) or "").strip().lower()
                if failed_cid:
                    pending_subagents.discard(failed_cid)
                    if failed_cid in swarm_cid_to_name:
                        pending_subagents.discard(f"swarm:{swarm_cid_to_name[failed_cid]}")
                    _clear_matching_timers(pending_tasks, failed_cid)

            for m in _SYSTEM_SENDER_RE.finditer(content):
                sender = m.group(1).strip()
                sender_lower = sender.lower()
                pending_subagents.discard(sender_lower)
                if sender_lower in swarm_cid_to_name:
                    pending_subagents.discard(f"swarm:{swarm_cid_to_name[sender_lower]}")
                _clear_matching_timers(pending_tasks, sender)

    return pending_subagents, pending_tasks


_GITHUB_REMOTE_RE = re.compile(
    r"^(?:https?://github\.com/|ssh://git@github\.com/|git@github\.com:)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def parse_github_owner_repo(remote_url: str) -> Optional[Tuple[str, str]]:
    """Extracts `(owner, repo)` from a GitHub HTTPS or SSH remote URL, or None if non-GitHub."""
    cleaned = (remote_url or "").strip()
    if not cleaned:
        return None
    m = _GITHUB_REMOTE_RE.match(cleaned)
    if not m:
        return None
    return m.group(1), m.group(2)


def _detect_git_head(project_path: str) -> Optional[str]:
    """Returns the current HEAD commit SHA for `project_path`, or None if unavailable."""
    if not project_path or not Path(project_path).is_dir():
        return None
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            sha = res.stdout.strip()
            return sha or None
    except Exception:
        pass
    return None


def _detect_git_branch(project_path: str) -> Optional[str]:
    if not project_path or not Path(project_path).is_dir():
        return None
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=project_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            branch = res.stdout.strip()
            if branch and branch != "HEAD":
                return branch
    except Exception:
        pass
    return None


def is_worktree_deleted(project_path: str, worktree_path: Optional[str]) -> Tuple[bool, Optional[str]]:
    """
    Verifies that an issue's dedicated git worktree is absent both from disk and from
    `git worktree list --porcelain` in `project_path`.
    """
    if not worktree_path or not worktree_path.strip():
        return True, None

    try:
        wt = Path(worktree_path).resolve()
    except OSError:
        wt = Path(worktree_path)

    if wt.exists():
        return False, f"Worktree directory still exists at {wt}"

    if is_git_repository(project_path):
        try:
            res = subprocess.run(
                ["git", "worktree", "list", "--porcelain"],
                cwd=project_path,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if line.startswith("worktree "):
                        listed_raw = line[len("worktree "):].strip()
                        try:
                            listed = Path(listed_raw).resolve()
                        except OSError:
                            listed = Path(listed_raw)
                        if listed == wt:
                            return (
                                False,
                                f"Worktree is still registered in git worktree list ({wt}); run git worktree prune",
                            )
        except Exception as exc:
            logger.warning("Failed checking git worktree list for %s: %s", project_path, exc)

    return True, None


def _resolve_local_base_ref(
    project_path: str,
    target_branch: str = "main",
    base_commit_sha: Optional[str] = None,
) -> Optional[Tuple[str, str]]:
    """Returns `(ref_name, head_sha)` for the primary target branch (or fetched remote tracking ref) in `project_path`."""
    candidates: List[str] = []
    for ref in (target_branch, f"origin/{target_branch}", "main", "origin/main", "master", "origin/master"):
        if ref and ref not in candidates:
            candidates.append(ref)
    resolved_refs: List[Tuple[str, str]] = []
    for ref in candidates:
        try:
            res = subprocess.run(
                ["git", "rev-parse", "--verify", ref],
                cwd=project_path,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                resolved_refs.append((ref, res.stdout.strip()))
        except Exception:
            continue
    if not resolved_refs:
        return None
    if base_commit_sha:
        for ref, sha in resolved_refs:
            if sha != base_commit_sha:
                return ref, sha
    return resolved_refs[0]


def _check_local_branch_merged(
    project_path: str,
    branch_name: str,
    *,
    target_branch: str = "main",
    base_commit_sha: Optional[str] = None,
) -> Tuple[bool, str, Optional[int], Optional[str], str]:
    """Verifies whether `branch_name` has been merged locally into `target_branch` without 0-commit false positives."""
    resolved = _resolve_local_base_ref(
        project_path, target_branch=target_branch, base_commit_sha=base_commit_sha
    )
    if resolved is None:
        return False, "not_found", None, None, f"Target branch '{target_branch}' not found in '{project_path}'"

    base_ref, base_head = resolved

    try:
        ref_check = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
            cwd=project_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        branch_exists = ref_check.returncode == 0
    except Exception:
        branch_exists = False

    if branch_exists:
        try:
            cnt_res = subprocess.run(
                ["git", "rev-list", "--count", f"{base_ref}..{branch_name}"],
                cwd=project_path,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
            )
            if cnt_res.returncode != 0:
                return False, "unknown", None, None, f"Failed counting commits ahead of '{base_ref}'"
            ahead_count = int((cnt_res.stdout or "0").strip() or "0")
        except Exception as exc:
            return False, "unknown", None, None, f"Git rev-list check failed: {exc}"

        if ahead_count > 0:
            return (
                False,
                "open",
                None,
                None,
                f"Branch '{branch_name}' has {ahead_count} unmerged commit(s) ahead of '{base_ref}'",
            )
        if base_commit_sha and base_head == base_commit_sha:
            return (
                False,
                "not_found",
                None,
                None,
                f"Base branch '{base_ref}' has not advanced since run start",
            )
        if base_commit_sha and base_head != base_commit_sha:
            return True, "merged", None, None, f"Branch '{branch_name}' merged into '{base_ref}'"
        return (
            False,
            "not_found",
            None,
            None,
            f"Unable to confirm merge for '{branch_name}' without base commit advance",
        )

    if base_commit_sha and base_head != base_commit_sha:
        return True, "merged", None, None, f"Branch '{branch_name}' merged into '{base_ref}' and deleted"
    return (
        False,
        "not_found",
        None,
        None,
        f"Branch '{branch_name}' not found and '{base_ref}' has not advanced",
    )


def check_pr_merged(
    project_path: str,
    branch_name: Optional[str],
    *,
    target_branch: str = "main",
    base_commit_sha: Optional[str] = None,
) -> Tuple[bool, str, Optional[int], Optional[str], str]:
    """
    Verifies whether the issue's PR/branch is merged using bounded GitHub REST (`gh api`)
    when `origin` points to GitHub, falling back to local branch ancestry against `base_commit_sha`.
    Returns `(merged, pr_state, pr_number, pr_url, detail)`.
    """
    cleaned_branch = (branch_name or "").strip()
    if not cleaned_branch or cleaned_branch in ("main", "master", "HEAD", target_branch):
        return False, "not_found", None, None, "No feature branch recorded for PR verification"

    if not is_git_repository(project_path):
        return False, "not_found", None, None, f"Project path is not a git repository: '{project_path}'"

    origin_url = ""
    try:
        rem_res = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=project_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        if rem_res.returncode == 0:
            origin_url = rem_res.stdout.strip()
    except Exception:
        origin_url = ""

    gh_repo = parse_github_owner_repo(origin_url)
    gh_bin = shutil.which("gh") if gh_repo else None
    if gh_repo and gh_bin:
        owner, repo_name = gh_repo
        env = dict(os.environ)
        env["GODEBUG"] = "http2client=0"
        env["GH_PROMPT_DISABLED"] = "1"
        env["GH_NO_UPDATE_NOTIFIER"] = "1"
        try:
            api_res = subprocess.run(
                [
                    gh_bin,
                    "api",
                    f"repos/{owner}/{repo_name}/pulls?head={owner}:{cleaned_branch}&state=all&per_page=10",
                ],
                cwd=project_path,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )
            if api_res.returncode != 0:
                err_txt = (api_res.stderr or api_res.stdout or f"exit code {api_res.returncode}").strip()
                return False, "unknown", None, None, f"GitHub API check failed: {err_txt[:220]}"
            pulls = json.loads(api_res.stdout or "[]")
            if not isinstance(pulls, list):
                return False, "unknown", None, None, "GitHub API returned unexpected non-list PR payload"
        except Exception as exc:
            return False, "unknown", None, None, f"GitHub API check failed: {exc}"

        for pr in pulls:
            if isinstance(pr, dict) and pr.get("merged_at"):
                pr_num = int(pr["number"]) if pr.get("number") is not None else None
                pr_url = str(pr.get("html_url") or "") or None
                return True, "merged", pr_num, pr_url, f"PR #{pr_num} merged"
        for pr in pulls:
            if isinstance(pr, dict) and str(pr.get("state") or "").lower() == "open":
                pr_num = int(pr["number"]) if pr.get("number") is not None else None
                pr_url = str(pr.get("html_url") or "") or None
                return False, "open", pr_num, pr_url, f"PR #{pr_num} is still open"
        for pr in pulls:
            if isinstance(pr, dict):
                pr_num = int(pr["number"]) if pr.get("number") is not None else None
                pr_url = str(pr.get("html_url") or "") or None
                return False, "closed_unmerged", pr_num, pr_url, f"PR #{pr_num} closed without merging"

        # No GitHub PR found; fallback to local ancestry check if branch was merged directly
        local_merged, local_state, _, _, local_detail = _check_local_branch_merged(
            project_path,
            cleaned_branch,
            target_branch=target_branch,
            base_commit_sha=base_commit_sha,
        )
        if local_merged:
            return True, local_state, None, None, local_detail
        return False, "not_found", None, None, f"No PR found for branch '{cleaned_branch}'"

    return _check_local_branch_merged(
        project_path,
        cleaned_branch,
        target_branch=target_branch,
        base_commit_sha=base_commit_sha,
    )


def build_completion_reminder_prompt(
    issue: Issue,
    run: WorkflowRun,
    gate: models.CompletionGateResult,
    *,
    target_branch: str = "main",
    use_swarm: bool = False,
) -> str:
    """Formats a targeted closeout reminder telling a stalled conversation what remains before completion."""
    branch = gate.branch_name or run.branch_name or issue.branch_name or f"feature/{issue.id.lower()}"
    wt_path = gate.worktree_path or run.worktree_path or issue.worktree_path
    project_path = run.project_path or issue.project_path
    missing_lines = "\n".join(f"- {item}" for item in (gate.missing_items or ["PR merge and worktree deletion"]))

    lines = [
        f"[Todo Issues Completion Gate — {issue.id}] This issue cannot be marked `done` yet.",
        "",
        "Missing completion requirements:",
        missing_lines,
        "",
    ]
    if not gate.pr_merged:
        if gate.pr_number:
            pr_ref = f"PR #{gate.pr_number}" + (f" ({gate.pr_url})" if gate.pr_url else "")
            lines.append(f"1. Merge {pr_ref} now (do NOT run `git checkout {target_branch}` or `gh pr merge --delete-branch` inside a worktree):")
            lines.extend(
                [
                    "```bash",
                    f'GODEBUG=http2client=0 GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 timeout 15 gh api -X PUT repos/{{owner}}/{{repo}}/pulls/{gate.pr_number}/merge -f merge_method=squash',
                    f'GODEBUG=http2client=0 GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 timeout 15 gh api -X DELETE repos/{{owner}}/{{repo}}/git/refs/heads/{branch}',
                    "```",
                ]
            )
        else:
            lines.append(
                f"1. Finish `/save-todo` and `/merge-todo` for branch `{branch}` (open/merge the PR into `{target_branch}` without running `git checkout {target_branch}` or `gh pr merge --delete-branch` inside a worktree)."
            )
        lines.append("")

    if not gate.worktree_deleted and wt_path:
        step_num = "2" if not gate.pr_merged else "1"
        lines.extend(
            [
                f"{step_num}. Delete and prune the dedicated git worktree cleanly from the primary repo:",
                "```bash",
                f'cd "{project_path}" && git worktree remove --force "{wt_path}" && git branch -D "{branch}" 2>/dev/null || true && git worktree prune',
                "```",
                "",
            ]
        )

    if use_swarm:
        lines.extend(
            [
                "Swarm closeout expectations (`/swarm`):",
                "- Do not edit files inline as coordinator; delegate any remaining `save-todo` / `merge-todo` / cleanup work to a `workspace:\"inherit\"` worker (and merge any `workspace:\"share\"` worker commits into the issue worktree before `swarm{action:\"kill\"}`).",
                "- Once PR merge and worktree deletion are verified, kill finished non-ambient workers and post `[done] <summary>` on the board with NO `@mention`.",
                "",
            ]
        )

    lines.append(
        "Complete these remaining closeout actions now and verify `git worktree list` no longer includes this issue's worktree."
    )
    return "\n".join(lines)


class WorkflowOrchestrator:
    """Coordinates three-stage (validity check -> /new -> /full-flow) execution, monitoring, and steering."""

    def __init__(
        self,
        repo: IssueRepository,
        *,
        command_runner: Optional[CommandRunner] = None,
        binary_resolver: Optional[Callable[[], Optional[str]]] = None,
        brain_dirs: Optional[List[Path]] = None,
        notifier: Optional[Callable[[str, str], bool]] = None,
        idle_grace_seconds: float = 3.0,
        cli_timeout_seconds: int = 45,
        max_concurrent_per_project: int = 3,
        use_worktrees: bool = True,
        worktree_root: Optional[str] = None,
        validity_check_enabled: bool = True,
        fresh_stage2_conversation: bool = True,
        min_swarm_tasks: int = 4,
        workflow_settings: Optional[models.WorkflowSettings] = None,
        completion_gate_checker: Optional[
            Callable[[Issue, WorkflowRun, str], models.CompletionGateResult]
        ] = None,
    ):
        self.repo = repo
        base_runner: CommandRunner = command_runner or default_command_runner
        self._runner: CommandRunner = self._wrap_runner_with_quota(base_runner)
        self._resolve_binary = binary_resolver or resolve_agentapi_binary
        self._notify = notifier or send_desktop_notification
        self._brain_dirs = brain_dirs or _default_brain_dirs()
        self.idle_grace_seconds = idle_grace_seconds
        self.cli_timeout_seconds = cli_timeout_seconds
        self.max_concurrent_per_project = max(1, int(max_concurrent_per_project))
        self.use_worktrees = use_worktrees
        self.worktree_root = worktree_root
        self.validity_check_enabled = validity_check_enabled
        self.fresh_stage2_conversation = fresh_stage2_conversation
        self.min_swarm_tasks = max(1, int(min_swarm_tasks))
        self.workflow_settings = workflow_settings or models.WorkflowSettings()
        self._completion_gate_checker = completion_gate_checker
        self._token_tracker = IssueTokenTracker(repo, brain_dirs=self._brain_dirs)
        self._budget_notified_runs: set[Tuple[str, int]] = set()

    def _extract_issue_id_from_cmd(self, cmd: List[str]) -> Optional[str]:
        """Extracts an issue ID (e.g. ISS-001) from an agentapi command's --title flag or recipient conversation_id."""
        for arg in cmd:
            if not isinstance(arg, str) or not arg.startswith("--title="):
                continue
            m = re.match(r"^--title=(?:\[(ISS-\d+)\]|\[Archify\]\s+(ISS-\d+)\b)", arg)
            if m:
                return m.group(1) or m.group(2)
        if len(cmd) >= 4 and cmd[1] == "send-message":
            for arg in cmd[2:-1]:
                if isinstance(arg, str) and not arg.startswith("-"):
                    m = UUID_PATTERN.search(arg)
                    if m:
                        try:
                            found = self.repo.get_issue_by_conversation_id(m.group(1))
                            if found is not None:
                                return found.id
                        except Exception:
                            pass
        return None

    @staticmethod
    def _extract_model_from_cmd(cmd: List[str]) -> Optional[str]:
        for arg in cmd:
            if isinstance(arg, str) and arg.startswith("--model="):
                val = arg.split("=", 1)[1].strip()
                if val:
                    return val
        return None

    @staticmethod
    def _select_quota_group_for_model(quota_status: Any, model_tier: Optional[str]) -> Any:
        groups = getattr(quota_status, "model_groups", None) or []
        if not groups:
            return None
        normalized = (model_tier or "").strip().lower()
        if any(tok in normalized for tok in ("claude", "gpt", "opus", "sonnet", "haiku")):
            target_id = "claude_gpt"
        elif "flash" in normalized or "argon" in normalized:
            target_id = "gemini_flash"
        else:
            target_id = "gemini_pro"
        for grp in groups:
            if getattr(grp, "group_id", None) == target_id:
                return grp
        return groups[0]

    def _get_live_provider_quota_status(self) -> Any:
        """Returns live AccountQuotaStatus only when backed by a real provider snapshot (never telemetry fallback)."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        try:
            from hub.quota_models import AccountQuotaSource
            from hub.quota_service import AccountQuotaService

            if not hasattr(self, "_account_quota_service"):
                self._account_quota_service = AccountQuotaService()
            q = self._account_quota_service.get_account_quota()
            if q.source == AccountQuotaSource.PROVIDER_SNAPSHOT:
                return q
        except Exception:
            pass
        return None

    def _format_account_quota_note(self, model_tier: Optional[str] = None) -> Optional[str]:
        """Formats live account quota for injection into outgoing prompts."""
        live_q = self._get_live_provider_quota_status()
        if live_q is not None:
            grp = self._select_quota_group_for_model(live_q, model_tier)
            if grp is not None:
                parts: List[str] = []
                if grp.five_hour is not None:
                    r5 = f" (resets {grp.five_hour.reset_at})" if grp.five_hour.reset_at else ""
                    parts.append(f"{grp.five_hour.remaining_pct:.1f}% 5h{r5}")
                if grp.weekly is not None:
                    rw = f" (resets {grp.weekly.reset_at})" if grp.weekly.reset_at else ""
                    parts.append(f"{grp.weekly.remaining_pct:.1f}% weekly{rw}")
                if parts:
                    return f"[Account Quota Remaining ({grp.label}): {' | '.join(parts)}]"
            reset_note = f" (resets {live_q.reset_at})" if live_q.reset_at else ""
            return f"[Account Quota Remaining: {live_q.remaining_pct:.1f}%{reset_note}]"

        # Fallback for unit tests mocking get_quota_pause_state()
        q = self.get_quota_pause_state()
        if q.account_quota_pct is not None:
            reset_note = f" (resets {q.account_quota_reset_at})" if q.account_quota_reset_at else ""
            return f"[Account Quota Remaining: {q.account_quota_pct:.1f}%{reset_note}]"
        return None

    @staticmethod
    def _check_token_budget_exceeded(issue: Issue) -> Optional[str]:
        """Returns a human-readable reason if the issue has reached or exceeded its token budget, else None."""
        if issue.token_budget is None:
            return None
        budget = int(issue.token_budget)
        if budget <= 0:
            return None
        used = max(0, int(issue.token_usage.total_tokens or 0))
        if used >= budget:
            return f"Token budget exceeded ({used:,} / {budget:,} tokens)"
        return None

    def _notify_token_budget_exceeded_once(self, issue: Issue, run: WorkflowRun) -> bool:
        """Sends a one-time soft-limit notice to the active conversation when token_budget is exceeded. Never stops the issue."""
        reason = self._check_token_budget_exceeded(issue)
        if not reason or issue.token_budget is None or not run.conversation_id:
            return False
        key = (run.id, int(issue.token_budget))
        if key in self._budget_notified_runs:
            return False
        self._budget_notified_runs.add(key)

        binary = self._resolve_binary()
        if not binary:
            return False
        notice_msg = (
            f"[Token Budget Notice] {reason}. "
            f"This is a soft budget limit — please be mindful of token usage."
        )
        notice_cmd = [
            binary,
            "send-message",
            f"--title=[{issue.id}] Token Budget Notice",
            run.conversation_id,
            notice_msg,
        ]
        exec_cwd = _resolve_existing_cwd(run.worktree_path, issue.worktree_path, run.project_path)
        try:
            self._runner(notice_cmd, exec_cwd, min(15, self.cli_timeout_seconds))
            self.repo.record_event(
                issue.id,
                "token_budget_exceeded",
                f"Sent soft token budget notice: {reason}",
                stage=run.stage.value,
                conversation_id=run.conversation_id,
            )
            return True
        except Exception as exc:
            logger.debug("Failed sending soft token budget notice for %s: %s", issue.id, exc)
            return False

    def _check_live_quota_threshold(
        self, model_tier: Optional[str] = None
    ) -> Optional[Tuple[float, str, str]]:
        """
        Returns (effective_remaining_pct, label, reset_at) when live PROVIDER_SNAPSHOT quota
        is at or below QUOTA_STOP_THRESHOLD_PCT (5%), else None.
        """
        live_q = self._get_live_provider_quota_status()
        if live_q is None:
            return None
        if model_tier:
            grp = self._select_quota_group_for_model(live_q, model_tier)
            if grp is not None:
                eff_pct = float(grp.effective_remaining_pct)
                if eff_pct <= QUOTA_STOP_THRESHOLD_PCT:
                    reset_str = (
                        (grp.five_hour.reset_at if grp.five_hour and grp.five_hour.remaining_pct <= QUOTA_STOP_THRESHOLD_PCT else None)
                        or (grp.weekly.reset_at if grp.weekly and grp.weekly.remaining_pct <= QUOTA_STOP_THRESHOLD_PCT else None)
                        or live_q.reset_at
                        or ""
                    )
                    return eff_pct, grp.label, reset_str
                return None

        eff_pct = float(live_q.remaining_pct)
        if eff_pct <= QUOTA_STOP_THRESHOLD_PCT:
            return eff_pct, "Account", live_q.reset_at or ""
        return None

    def pause_all_active_runs_for_low_quota(
        self,
        *,
        project_path: str = "",
        reason: str,
        source: str = "live_quota_threshold",
    ) -> List[str]:
        """
        Gracefully pauses ALL active runs when live account quota reaches <= 5%,
        placing each issue back into 'ready' (waiting state) so it can cleanly resume once quota refills.
        """
        transitions: List[str] = []
        active_runs = self.repo.get_active_runs()
        now = utc_now_iso()
        binary = self._resolve_binary()
        first_issue_id: Optional[str] = None
        resolved_project = project_path

        for run in active_runs:
            issue = self.repo.get_issue(run.issue_id)
            if first_issue_id is None:
                first_issue_id = run.issue_id
            if not resolved_project and run.project_path:
                resolved_project = run.project_path

            # Best-effort polite halt message so the live agent stops before hitting an API quota error
            if binary and run.conversation_id:
                pause_msg = (
                    f"[Account Quota Safety Pause] {reason}. "
                    f"Pausing gracefully before quota exhaustion — please stop further work now; "
                    f"this issue is being placed in a waiting state and will resume once quota refills."
                )
                pause_cmd = [
                    binary,
                    "send-message",
                    f"--title=[{run.issue_id}] Quota Safety Pause",
                    run.conversation_id,
                    pause_msg,
                ]
                exec_cwd = _resolve_existing_cwd(
                    run.worktree_path,
                    issue.worktree_path if issue else None,
                    run.project_path,
                )
                try:
                    self._runner(pause_cmd, exec_cwd, min(15, self.cli_timeout_seconds))
                except Exception as exc:
                    logger.debug("Failed sending quota pause notice to %s: %s", run.issue_id, exc)

            self.repo.update_run(
                run.id,
                status=WorkflowRunStatus.CANCELLED,
                completed_at=now,
                error_message=f"Waiting for quota refill: {reason}",
            )
            if issue is not None:
                self.repo.set_issue_runtime_fields(
                    issue.id,
                    status=IssueStatus.READY,
                    clear_stage=True,
                    last_error=f"Waiting for quota refill: {reason}",
                )
                self.repo.record_event(
                    issue.id,
                    "quota_paused",
                    f"Paused gracefully in Ready waiting for quota refill ({source}): {reason}",
                    stage=run.stage.value,
                    conversation_id=run.conversation_id,
                )
                transitions.append(f"{issue.id}: paused in ready (quota <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%)")

        paused_ids = [r.issue_id for r in active_runs]
        # Trip global quota_pause circuit breaker (preserving issues already moved to ready)
        self.trip_quota_pause(
            project_path=resolved_project or "",
            raw_error=reason,
            source=source,
            issue_id=first_issue_id if not active_runs else None,
            paused_issue_ids=paused_ids,
        )
        return transitions

    def resume_paused_issues(
        self,
        project_path: str = "",
        *,
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        use_swarm: bool = True,
    ) -> List[str]:
        """
        Clears quota_pause and resumes all issues that were paused waiting for quota refill
        (continuing their existing conversations where available).
        """
        prev_state = self.get_quota_pause_state()
        candidate_ids: List[str] = []
        seen: set[str] = set()
        for iid in prev_state.paused_issue_ids:
            if iid and iid not in seen:
                seen.add(iid)
                candidate_ids.append(iid)
        if prev_state.affected_issue_id and prev_state.affected_issue_id not in seen:
            seen.add(prev_state.affected_issue_id)
            candidate_ids.append(prev_state.affected_issue_id)

        try:
            ready_issues = self.repo.list_issues(
                project_path=project_path or None,
                status=IssueStatus.READY,
                limit=200,
            )
            for iss in ready_issues:
                if iss.last_error and (
                    iss.last_error.startswith("Waiting for quota refill:")
                    or iss.last_error.startswith("Paused (quota exhausted):")
                ):
                    if iss.id not in seen:
                        seen.add(iss.id)
                        candidate_ids.append(iss.id)
        except Exception as exc:
            logger.debug("Failed listing quota-waiting ready issues: %s", exc)

        self.resume_from_quota_pause(project_path=project_path)

        resumed_msgs: List[str] = []
        for iid in candidate_ids:
            iss = self.repo.get_issue(iid)
            if iss is None or iss.status != IssueStatus.READY:
                continue
            if iss.last_error and (
                iss.last_error.startswith("Waiting for quota refill:")
                or iss.last_error.startswith("Paused (quota exhausted):")
            ):
                self.repo.set_issue_runtime_fields(iss.id, clear_error=True)
            if not iss.conversation_id:
                continue
            res = self.resume_issue(
                iss.id,
                default_project=project_path,
                max_concurrent_per_project=max_concurrent_per_project,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                use_swarm=use_swarm,
            )
            if res.dispatched:
                resumed_msgs.append(f"{iss.id}: resumed")
        return resumed_msgs

    def maybe_auto_resume_quota_pause(
        self,
        project_path: str = "",
        *,
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        use_swarm: bool = True,
    ) -> bool:
        """
        Automatically resumes from quota_pause once live PROVIDER_SNAPSHOT quota has refilled
        above QUOTA_STOP_THRESHOLD_PCT (5%), resuming paused issues cleanly.
        """
        state = self.get_quota_pause_state()
        if not state.paused:
            return False
        live_q = self._get_live_provider_quota_status()
        if live_q is None:
            return False
        if float(live_q.remaining_pct) <= QUOTA_STOP_THRESHOLD_PCT:
            return False

        resumed = self.resume_paused_issues(
            project_path=project_path,
            max_concurrent_per_project=max_concurrent_per_project,
            use_worktrees=use_worktrees,
            worktree_root=worktree_root,
            use_swarm=use_swarm,
        )
        logger.info(
            "QUOTA REFILLED (%.1f%% > %.1f%%) — auto-resumed execution (%d issue(s) resumed)",
            live_q.remaining_pct,
            QUOTA_STOP_THRESHOLD_PCT,
            len(resumed),
        )
        return True

    @staticmethod
    def format_issue_token_budget_note(issue: Issue) -> str:
        """Formats the per-turn remaining issue token budget annotation."""
        used = max(0, int(issue.token_usage.total_tokens or 0))
        if issue.token_budget is None:
            return f"[Issue Token Budget Remaining: Unlimited ({used:,} used)]"
        budget = int(issue.token_budget)
        remaining = budget - used
        if remaining >= 0:
            pct = (remaining / budget) * 100.0 if budget > 0 else 0.0
            return (
                f"[Issue Token Budget Remaining: {remaining:,} / {budget:,} tokens "
                f"({pct:.1f}% remaining, {used:,} used)]"
            )
        over = abs(remaining)
        return (
            f"[Issue Token Budget Remaining: 0 / {budget:,} tokens "
            f"(EXCEEDED by {over:,} tokens, {used:,} used)]"
        )

    @staticmethod
    def _append_turn_note_to_cmd(cmd: List[str], note: str) -> List[str]:
        """Appends a turn-level context note to -p/--prompt or positional agentapi prompts."""
        updated = list(cmd)
        for idx, arg in enumerate(updated):
            if arg in ("-p", "--prompt") and idx + 1 < len(updated):
                updated[idx + 1] = f"{updated[idx + 1]}{note}"
                return updated
        if (
            len(updated) >= 3
            and updated[1] in ("new-conversation", "send-message")
            and isinstance(updated[-1], str)
            and not updated[-1].startswith("-")
        ):
            updated[-1] = f"{updated[-1]}{note}"
        return updated

    def _wrap_runner_with_quota(self, runner: CommandRunner) -> CommandRunner:
        """Wraps the command runner to inject live remaining account quota and issue token budget into outgoing prompts."""

        def _wrapped(cmd: List[str], cwd: str, timeout: int):
            notes: List[str] = []
            in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
            issue_id = self._extract_issue_id_from_cmd(cmd)
            issue: Optional[Issue] = None
            if issue_id:
                try:
                    self._sync_issue_tokens(issue_id)
                    issue = self.repo.get_issue(issue_id)
                except Exception:
                    issue = None

            model_tier = self._extract_model_from_cmd(cmd) or (issue.model_tier if issue else None)

            if not in_pytest:
                try:
                    quota_note = self._format_account_quota_note(model_tier=model_tier)
                    if quota_note:
                        notes.append(quota_note)
                except Exception:
                    pass

            if issue is not None and (issue.token_budget is not None or not in_pytest):
                try:
                    notes.append(self.format_issue_token_budget_note(issue))
                except Exception:
                    pass

            if notes:
                cmd = self._append_turn_note_to_cmd(cmd, "\n\n" + "\n".join(notes))
            return runner(cmd, cwd, timeout)

        return _wrapped

    def _sync_issue_tokens(self, issue_id: str, *, force: bool = False) -> None:
        """Best-effort token sync; never raises."""
        try:
            self._token_tracker.sync_issue_tokens(issue_id, force=force)
        except Exception as exc:
            logger.warning("Token sync failed for %s: %s", issue_id, exc)

    def cleanup_issue_worktree(self, project_path: str, worktree_path: Optional[str]) -> bool:
        return cleanup_issue_worktree(project_path, worktree_path)

    def _effective_concurrency_limit(
        self,
        project_path: str,
        *,
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
    ) -> Tuple[int, bool]:
        """
        Determines (effective_max_concurrent, should_use_worktrees) for a target project.
        When git worktrees are enabled and `project_path` is a git repository, issues run
        concurrently in separate worktrees up to `max_concurrent_per_project`. When sharing a
        single non-git working directory without worktrees, concurrency defaults to 1.
        """
        wt_enabled = self.use_worktrees if use_worktrees is None else use_worktrees
        can_use_wt = bool(wt_enabled and is_git_repository(project_path))
        if max_concurrent_per_project is not None:
            return max(1, int(max_concurrent_per_project)), can_use_wt
        if can_use_wt:
            return max(1, int(self.max_concurrent_per_project)), True
        return 1, False

    # -------------------------------------------------------------------------
    # Quota Exhaustion Circuit-Breaker & User Notification
    # -------------------------------------------------------------------------

    def get_quota_pause_state(self) -> models.QuotaPauseState:
        """Reads the persisted quota circuit-breaker state from SQLite meta and enriches with live account quota."""
        raw = self.repo.get_meta(QUOTA_META_KEY)
        if not raw:
            state = models.QuotaPauseState()
        else:
            try:
                state = models.QuotaPauseState.model_validate_json(raw)
            except Exception:
                state = models.QuotaPauseState()

        if not os.environ.get("PYTEST_CURRENT_TEST"):
            q = self._get_live_provider_quota_status()
            if q is not None:
                state.account_quota_pct = q.remaining_pct
                state.account_quota_reset_at = q.reset_at

        return state

    def trip_quota_pause(
        self,
        *,
        project_path: str,
        raw_error: str,
        source: str = "workflow",
        issue_id: Optional[str] = None,
        run_id: Optional[str] = None,
        paused_issue_ids: Optional[List[str]] = None,
    ) -> models.QuotaPauseState:
        """
        Trips the quota circuit-breaker, cleanly pauses the interrupted issue in 'ready'
        (preserving its conversation_id), logs an autonomous decision, and notifies the user.
        """
        excerpt = detect_quota_exhaustion(raw_error) or raw_error.strip()[:320]
        reset_hint = extract_quota_reset_hint(raw_error)
        now = utc_now_iso()

        # Preserve interrupted issue cleanly so it is ready to resume once quota resets
        if run_id:
            self.repo.update_run(
                run_id,
                stage=RunStage.FAILED,
                status=WorkflowRunStatus.FAILED,
                completed_at=now,
                error_message=f"Paused (quota exhausted): {excerpt}",
            )
        if issue_id:
            self.repo.set_issue_runtime_fields(
                issue_id,
                status=IssueStatus.READY,
                clear_stage=True,
                last_error=f"Paused (quota exhausted): {excerpt}",
            )
            self.repo.record_event(
                issue_id,
                "quota_paused",
                f"Execution paused automatically due to quota exhaustion ({source}): {excerpt}",
            )

        body_parts = [f"Execution paused automatically ({source})."]
        if issue_id:
            body_parts.append(f"Issue {issue_id} was preserved in Ready.")
        if reset_hint:
            body_parts.append(f"Hint: {reset_hint}.")
        body_parts.append(f"Resume from {get_runtime_web_url()} once quota resets.")
        notified = self._notify("Todo Issues — Model Quota Exhausted", " ".join(body_parts))

        all_paused_ids: List[str] = []
        for iid in list(paused_issue_ids or []) + ([issue_id] if issue_id else []):
            if iid and iid not in all_paused_ids:
                all_paused_ids.append(iid)

        pause_state = models.QuotaPauseState(
            paused=True,
            paused_at=now,
            reason=excerpt,
            reset_hint=reset_hint,
            affected_issue_id=issue_id or (all_paused_ids[0] if all_paused_ids else None),
            paused_issue_ids=all_paused_ids,
            source=source,
            notified_desktop=notified,
        )
        self.repo.set_meta(QUOTA_META_KEY, pause_state.model_dump_json())
        self.repo.record_decision(
            project_path or "",
            mode=models.AutonomousPhase.QUOTA_PAUSED.value,
            action_taken="halted_on_quota_exhaustion",
            selected_issue_id=issue_id,
            rationale=f"Quota exhausted ({source}): {excerpt}",
        )
        logger.warning("QUOTA EXHAUSTED — execution halted (%s): %s", source, excerpt)
        return pause_state

    def resume_from_quota_pause(self, project_path: str = "") -> models.QuotaPauseState:
        """Clears the quota circuit-breaker so manual and autonomous execution can resume."""
        cleared = models.QuotaPauseState(paused=False)
        self.repo.set_meta(QUOTA_META_KEY, cleared.model_dump_json())
        self.repo.record_decision(
            project_path or "",
            mode=models.AutonomousPhase.IDLE.value,
            action_taken="resumed_after_quota_pause",
            rationale="User manually resumed execution after quota pause.",
        )
        logger.info("Quota pause cleared by user; execution resumed.")
        return cleared

    def find_transcript_path(
        self, conversation_id: str, *, prefer_full: bool = False
    ) -> Optional[Path]:
        """Locates transcript.jsonl (or transcript_full.jsonl when prefer_full=True) for a conversation."""
        return _shared_find_transcript_path(
            conversation_id,
            prefer_full=prefer_full,
            brain_dirs=self._brain_dirs,
        )

    def read_transcript_records(
        self, conversation_id: str, limit: int = 200, *, prefer_full: bool = False
    ) -> Tuple[bool, int, List[TranscriptRecord]]:
        """Reads and parses transcript steps into strongly typed TranscriptRecord objects."""
        return _shared_read_transcript_records(
            conversation_id,
            limit=limit,
            prefer_full=prefer_full,
            brain_dirs=self._brain_dirs,
        )

    def get_issue_transcript(self, issue_id: str, limit: int = 200) -> TranscriptResponse:
        issue = self.repo.get_issue(issue_id)
        if issue is None or not issue.conversation_id:
            return TranscriptResponse(
                issue_id=issue_id,
                conversation_id=issue.conversation_id if issue else None,
                transcript_found=False,
                total_steps=0,
                records=[],
            )
        found, total, records = self.read_transcript_records(issue.conversation_id, limit=limit)
        return TranscriptResponse(
            issue_id=issue_id,
            conversation_id=issue.conversation_id,
            transcript_found=found,
            total_steps=total,
            records=records,
        )

    def _inspect_stage_state(
        self,
        conversation_id: str,
        baseline_step: int,
        *,
        stage_baseline_ts: Optional[float] = None,
    ) -> Tuple[str, int, Optional[str]]:
        """
        Evaluates transcript state relative to baseline_step.
        Returns (state, latest_step_index, detail_message) where state is:
        'running' | 'completed' | 'error'.
        """
        path = self.find_transcript_path(conversation_id)
        if path is None:
            return "running", baseline_step, None

        found, _, records = self.read_transcript_records(conversation_id, limit=0)
        if not found or not records:
            return "running", baseline_step, None

        latest = records[-1]
        wrapped_past_baseline = (
            baseline_step >= 0
            and stage_baseline_ts is not None
            and latest.timestamp is not None
            and latest.timestamp > (stage_baseline_ts + 1.0)
        )
        if latest.step_index <= baseline_step and not wrapped_past_baseline:
            return "running", latest.step_index, None

        if latest.status.upper() == "ERROR":
            err_detail = (latest.content or "Agent step reported ERROR status").strip()
            # Quota exhaustion is always terminal regardless of step type
            if detect_quota_exhaustion(err_detail):
                return "error", latest.step_index, err_detail[:500]
            # Tool execution steps (GENERIC) with ERROR (e.g. read_file on a missing file)
            # are recoverable — the planner receives the error and continues the turn.
            if latest.type.upper() == "GENERIC":
                return "running", latest.step_index, None
            if self.idle_grace_seconds > 0:
                try:
                    age = time.time() - path.stat().st_mtime
                    if age < self.idle_grace_seconds:
                        return "running", latest.step_index, None
                except OSError:
                    pass
            return "error", latest.step_index, err_detail[:500]

        is_terminal_model = (
            latest.source.upper() == "MODEL"
            and latest.type.upper() == "PLANNER_RESPONSE"
            and latest.status.upper() == "DONE"
            and len(latest.tool_calls) == 0
        )
        if is_terminal_model:
            pending_subagents, pending_tasks = extract_pending_async_work(
                records, conversation_id=conversation_id
            )
            if pending_subagents or pending_tasks:
                return "running", latest.step_index, None
            if self.idle_grace_seconds > 0:
                try:
                    age = time.time() - path.stat().st_mtime
                    if age < self.idle_grace_seconds:
                        return "running", latest.step_index, None
                except OSError:
                    pass
            return "completed", latest.step_index, None

        return "running", latest.step_index, None

    def start_issue(
        self,
        issue_id: str,
        *,
        default_project: str = "",
        model_override: Optional[ModelTierChoice] = None,
        stop_phase_override: Optional[FlowStopPhase] = None,
        trigger_source: str = "manual",
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        validity_check_enabled: Optional[bool] = None,
        validity_check_model: Optional[ModelTierChoice] = None,
        skip_validity_check: bool = False,
        use_swarm: bool = True,
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> ActionResponse:
        """
        Starts an issue in a fresh agentapi conversation.
        When validity_check_enabled is True (default) and skip_validity_check is False, launches
        Stage 0 (read-only validity check in project_path) first and defers worktree provisioning
        until validity passes; otherwise provisions the worktree and launches Stage 1 (/new) directly.
        """
        quota_state = self.get_quota_pause_state()
        if quota_state.paused:
            return ActionResponse(
                status="quota_paused",
                action="start_issue",
                dispatched=False,
                message=(
                    f"Execution is paused due to model quota exhaustion "
                    f"({quota_state.reason or 'quota limit reached'}). "
                    f"Click Resume Execution once quota resets."
                ),
            )

        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        if issue.status == IssueStatus.DONE:
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=(
                    f"Issue '{issue_id}' is marked 'done' and cannot be started unless its status "
                    f"is manually changed to something other than 'done'."
                ),
                issue=issue,
            )

        if issue.status in (IssueStatus.PLANNING, IssueStatus.IMPLEMENTING):
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' is already running ({issue.status.value})",
                issue=issue,
            )

        if issue.blocked_by:
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=(
                    f"Issue '{issue_id}' is blocked by incomplete dependencies: "
                    f"{', '.join(issue.blocked_by)}. Complete those prerequisites first."
                ),
                issue=issue,
            )

        # Enforce live provider quota 5% safety floor before dispatching (never hit hard quota error)
        target_model = model_override or issue.model_tier
        low_quota = self._check_live_quota_threshold(models.model_id_str(target_model))
        if low_quota is not None:
            eff_pct, grp_label, reset_str = low_quota
            reason = (
                f"Account quota reached safety threshold for {grp_label} "
                f"({eff_pct:.1f}% remaining <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%"
                f"{f', resets {reset_str}' if reset_str else ''})"
            )
            self.pause_all_active_runs_for_low_quota(
                project_path=issue.project_path or default_project or "",
                reason=reason,
                source="live_quota_threshold",
            )
            return ActionResponse(
                status="quota_paused",
                action="start_issue",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id) or issue,
            )

        project_path = (issue.project_path or default_project).strip()
        if not project_path or not Path(project_path).is_dir():
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=f"Target project directory does not exist: '{project_path or '(unset)'}'",
                issue=issue,
            )

        limit, should_use_worktree = self._effective_concurrency_limit(
            project_path,
            max_concurrent_per_project=max_concurrent_per_project,
            use_worktrees=use_worktrees,
        )
        active_issues = [
            i for i in self.repo.list_active_issues_for_project(project_path) if i.id != issue.id
        ]
        active_runs = [
            r for r in self.repo.list_active_runs_for_project(project_path) if r.issue_id != issue.id
        ]
        active_issue_ids = sorted({i.id for i in active_issues} | {r.issue_id for r in active_runs})
        if len(active_issue_ids) >= limit:
            if limit == 1:
                first_active = active_issues[0] if active_issues else None
                if first_active:
                    msg = (
                        f"Project already has an active issue ({first_active.id} in "
                        f"{first_active.status.value}). Only 1 active issue per project is allowed."
                    )
                else:
                    first_run = active_runs[0]
                    msg = (
                        f"Project already has an active workflow run ({first_run.id} for "
                        f"{first_run.issue_id}). Only 1 active issue per project is allowed."
                    )
            else:
                msg = (
                    f"Project already has {len(active_issue_ids)} active concurrent issues "
                    f"({', '.join(active_issue_ids)}). Max {limit} concurrent issues per project reached."
                )
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=msg,
                issue=issue,
            )

        binary = self._resolve_binary()
        if not binary:
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message="Could not locate the 'agentapi' binary. Ensure Antigravity IDE is installed.",
                issue=issue,
            )

        tier = model_override or issue.model_tier
        if stop_phase_override is not None:
            stop_phase = stop_phase_override
        elif trigger_source == "auto_queue":
            stop_phase = infer_optimal_stop_phase(issue)
        else:
            stop_phase = issue.stop_phase

        effective_validity_enabled = (
            self.validity_check_enabled
            if validity_check_enabled is None
            else bool(validity_check_enabled)
        )
        run_validity = effective_validity_enabled and not skip_validity_check

        wt_path: Optional[str] = None
        wt_branch: Optional[str] = None
        if should_use_worktree and not run_validity:
            wt_path, wt_branch = setup_issue_worktree(
                project_path,
                issue,
                worktree_root=worktree_root if worktree_root is not None else self.worktree_root,
            )

        exec_cwd = wt_path or project_path

        if (
            issue.project_path != project_path
            or issue.model_tier != tier
            or issue.stop_phase != stop_phase
            or (wt_path and issue.worktree_path != wt_path)
            or (wt_branch and issue.branch_name != wt_branch)
        ):
            issue = self.repo.update_issue(
                issue.id,
                models.IssueUpdateRequest(
                    project_path=project_path,
                    model_tier=tier,
                    stop_phase=stop_phase,
                    worktree_path=wt_path,
                    branch_name=wt_branch,
                ),
            ) or issue

        wf = workflow or self.workflow_settings
        stage1_active = bool(wf.stage1_enabled and ((wf.stage1_command or "").strip() or (wf.stage1_skill_path or "").strip()))
        initial_stage = RunStage.VALIDATING if run_validity else (RunStage.NEW if stage1_active else RunStage.FULL_FLOW)
        dispatch_model = (validity_check_model or tier) if run_validity else tier
        if run_validity:
            prompt = build_validity_check_prompt(issue, project_path=project_path)
            title = f"[{issue.id}] Validity Check: {issue.title[:64]}"
        elif stage1_active:
            prompt = build_new_command_prompt(
                issue,
                worktree_path=wt_path,
                branch_name=wt_branch,
                use_swarm=use_swarm,
                workflow=wf,
            )
            title = f"[{issue.id}] {issue.title[:80]}"
        else:
            prompt = build_full_flow_prompt(
                stop_phase,
                use_swarm=use_swarm,
                issue=issue,
                worktree_path=wt_path,
                branch_name=wt_branch,
                fresh_conversation=True,
                workflow=wf,
            )
            title = f"[{issue.id}] Stage 2 ({stop_phase.value}): {issue.title[:60]}"

        cmd = [
            binary,
            "new-conversation",
            f"--model={models.model_id_str(dispatch_model)}",
            f"--title={title}",
            prompt,
        ]

        base_commit_sha = _detect_git_head(project_path)
        run = self.repo.create_run(
            issue,
            model_tier=tier,
            stop_phase=stop_phase,
            worktree_path=wt_path,
            branch_name=wt_branch,
            base_commit_sha=base_commit_sha,
            stage=initial_stage,
        )
        now = utc_now_iso()
        issue = self.repo.set_issue_runtime_fields(
            issue.id,
            status=IssueStatus.PLANNING if initial_stage in (RunStage.VALIDATING, RunStage.NEW) else IssueStatus.IMPLEMENTING,
            current_stage=initial_stage,
            worktree_path=wt_path,
            branch_name=wt_branch,
            clear_error=True,
            clear_completed_at=True,
            increment_run_count=True,
            started_at=now,
        ) or issue

        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        match = UUID_PATTERN.search(result.stdout or "")
        if result.returncode != 0 or not match:
            err = (
                result.stderr
                or result.stdout
                or f"agentapi new-conversation exited with code {result.returncode} without a conversation ID"
            )
            stage_label = "Stage 0 (validity check)" if run_validity else "Stage 1 (/new)"
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=project_path,
                    raw_error=err,
                    source="stage_0_validity" if run_validity else "stage_1_new",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return ActionResponse(
                    status="quota_paused",
                    action="start_issue",
                    dispatched=False,
                    message=f"Execution paused — model quota exhausted: {err[:220]}",
                    issue=self.repo.get_issue(issue.id),
                    run=self.repo.get_run(run.id),
                )
            self._mark_failed(
                issue.id,
                run.id,
                stage=initial_stage,
                reason=f"{stage_label} dispatch failed: {err}",
            )
            failed_issue = self.repo.get_issue(issue.id)
            failed_run = self.repo.get_run(run.id)
            return ActionResponse(
                status="error",
                action="start_issue",
                dispatched=False,
                message=f"{stage_label} failed to start: {err}",
                issue=failed_issue,
                run=failed_run,
            )

        cid = match.group(1)
        run = (
            self.repo.update_run(
                run.id,
                conversation_id=cid,
                stage=initial_stage,
                status=WorkflowRunStatus.RUNNING,
            )
            or run
        )
        issue = self.repo.set_issue_runtime_fields(
            issue.id,
            conversation_id=cid,
            status=IssueStatus.PLANNING if initial_stage in (RunStage.VALIDATING, RunStage.NEW) else IssueStatus.IMPLEMENTING,
            current_stage=initial_stage,
            clear_error=True,
            clear_completed_at=True,
        ) or issue

        prefix = "Auto-queue dispatched" if trigger_source == "auto_queue" else "Dispatched"
        if run_validity:
            self.repo.record_event(
                issue.id,
                "auto_picked" if trigger_source == "auto_queue" else "dispatched_validity_check",
                f"{prefix} Stage 0 (validity check) with model '{models.model_id_str(dispatch_model)}' (stop_phase={stop_phase.value})",
                stage=RunStage.VALIDATING.value,
                conversation_id=cid,
            )
            return ActionResponse(
                status="ok",
                action="start_issue",
                dispatched=True,
                message=f"Started Stage 0 (validity check) for {issue.id} in conversation {cid}",
                issue=issue,
                run=run,
            )

        wt_note = f" in worktree '{Path(wt_path).name}'" if wt_path else ""
        self.repo.record_event(
            issue.id,
            "auto_picked" if trigger_source == "auto_queue" else "dispatched_new",
            f"{prefix} Stage 1 (/new) with model '{models.model_id_str(tier)}' (stop_phase={stop_phase.value}){wt_note}",
            stage=RunStage.NEW.value,
            conversation_id=cid,
        )
        return ActionResponse(
            status="ok",
            action="start_issue",
            dispatched=True,
            message=f"Started Stage 1 (/new) for {issue.id}{wt_note} in conversation {cid}",
            issue=issue,
            run=run,
        )

    def _dispatch_new(
        self,
        issue: Issue,
        run: WorkflowRun,
        baseline_step: int,
        *,
        validity_result: Optional[ValidityCheckResult] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        use_swarm: bool = True,
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> ActionResponse:
        """
        Transitions a validated run from Stage 0 (VALIDATING) into Stage 1 (/new) inside the
        same conversation_id, provisioning a dedicated git worktree now if enabled.
        """
        binary = self._resolve_binary()
        if not binary or not run.conversation_id:
            reason = "Missing agentapi binary or conversation_id before Stage 1 (/new)"
            self._mark_failed(issue.id, run.id, stage=RunStage.NEW, reason=reason)
            return ActionResponse(
                status="error",
                action="dispatch_new",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        project_path = run.project_path or issue.project_path
        wt_path = run.worktree_path or issue.worktree_path
        wt_branch = run.branch_name or issue.branch_name
        _, should_use_worktree = self._effective_concurrency_limit(
            project_path, use_worktrees=use_worktrees
        )
        if should_use_worktree and not wt_path:
            wt_path, wt_branch = setup_issue_worktree(
                project_path,
                issue,
                worktree_root=worktree_root if worktree_root is not None else self.worktree_root,
            )

        exec_cwd = wt_path or project_path or None
        validity_notes: Optional[str] = None
        if validity_result is not None and (
            validity_result.verdict == ValidityVerdict.NEEDS_UPDATE
            or validity_result.related_changes
            or (validity_result.updated_context and validity_result.updated_context.strip())
        ):
            validity_notes = format_validity_notes(validity_result)

        prompt = build_new_command_prompt(
            issue,
            worktree_path=wt_path,
            branch_name=wt_branch,
            validity_notes=validity_notes,
            use_swarm=use_swarm,
            workflow=workflow or self.workflow_settings,
        )
        cmd = [
            binary,
            "send-message",
            f"--title=[{issue.id}] {issue.title[:80]}",
            run.conversation_id,
            prompt,
        ]
        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        if result.returncode != 0:
            err = result.stderr or result.stdout or f"agentapi send-message exited with {result.returncode}"
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=project_path,
                    raw_error=err,
                    source="stage_1_new",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return ActionResponse(
                    status="quota_paused",
                    action="dispatch_new",
                    dispatched=False,
                    message=f"Execution paused — model quota exhausted before Stage 1 (/new): {err[:220]}",
                    issue=self.repo.get_issue(issue.id),
                    run=self.repo.get_run(run.id),
                )
            self._mark_failed(
                issue.id,
                run.id,
                stage=RunStage.NEW,
                reason=f"Stage 1 (/new) dispatch failed: {err}",
            )
            return ActionResponse(
                status="error",
                action="dispatch_new",
                dispatched=False,
                message=f"Stage 1 (/new) dispatch failed: {err}",
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        base_commit_sha = run.base_commit_sha or _detect_git_head(project_path)
        updated_run = self.repo.update_run(
            run.id,
            stage=RunStage.NEW,
            worktree_path=wt_path,
            branch_name=wt_branch,
            base_commit_sha=base_commit_sha,
            stage_baseline_step=baseline_step,
            last_step_index=baseline_step,
        )
        updated_issue = self.repo.set_issue_runtime_fields(
            issue.id,
            status=IssueStatus.PLANNING,
            current_stage=RunStage.NEW,
            worktree_path=wt_path,
            branch_name=wt_branch,
        )
        wt_note = f" in worktree '{Path(wt_path).name}'" if wt_path else ""
        notes_note = " (with validity context notes)" if validity_notes else ""
        self.repo.record_event(
            issue.id,
            "dispatched_new",
            f"Stage 0 validity passed; dispatched Stage 1 (/new){wt_note}{notes_note}",
            stage=RunStage.NEW.value,
            conversation_id=run.conversation_id,
        )
        return ActionResponse(
            status="ok",
            action="dispatch_new",
            dispatched=True,
            message=f"Transitioned {issue.id} to Stage 1 (/new){wt_note}{notes_note}",
            issue=updated_issue,
            run=updated_run,
        )

    def _handle_validity_completion(
        self,
        issue: Issue,
        run: WorkflowRun,
        latest_step: int,
        *,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        use_swarm: bool = True,
    ) -> str:
        """
        Evaluates the structured ValidityCheckResult from Stage 0 and either:
        - short-circuits `already_done` -> IssueStatus.DONE / WorkflowRunStatus.COMPLETED
        - short-circuits `obsolete` -> IssueStatus.CANCELLED / WorkflowRunStatus.CANCELLED
        - proceeds to Stage 1 (`/new`) for `valid`, `needs_update`, or unparseable fallback
        """
        _, _, records = self.read_transcript_records(
            run.conversation_id or "", limit=50, prefer_full=True
        )
        verdict_res = parse_validity_check_result(records)

        if verdict_res is None:
            self.repo.record_event(
                issue.id,
                "validity_parse_fallback",
                "Stage 0 validity check completed without a parseable JSON verdict; proceeding safely to Stage 1 (/new).",
                stage=RunStage.VALIDATING.value,
                conversation_id=run.conversation_id,
            )
            res = self._dispatch_new(
                issue,
                run,
                baseline_step=latest_step,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                use_swarm=use_swarm,
            )
            return res.message

        evidence_str = "; ".join(verdict_res.evidence[:5]) if verdict_res.evidence else ""
        changes_str = "; ".join(verdict_res.related_changes[:5]) if verdict_res.related_changes else ""
        rationale = verdict_res.rationale.strip() or f"Stage 0 verdict: {verdict_res.verdict.value}"

        if verdict_res.verdict == ValidityVerdict.ALREADY_DONE:
            now = utc_now_iso()
            summary = f"Pre-/new validity check: work already done — {rationale}"
            if evidence_str:
                summary = f"{summary} (Evidence: {evidence_str})"
            if run.worktree_path or issue.worktree_path:
                self.cleanup_issue_worktree(run.project_path, run.worktree_path or issue.worktree_path)
            self.repo.update_run(
                run.id,
                stage=RunStage.COMPLETED,
                status=WorkflowRunStatus.COMPLETED,
                completed_at=now,
            )
            self.repo.set_issue_runtime_fields(
                issue.id,
                status=IssueStatus.DONE,
                current_stage=RunStage.COMPLETED,
                clear_error=True,
                completed_at=now,
            )
            self.repo.record_event(
                issue.id,
                "validity_already_done",
                summary,
                stage=RunStage.VALIDATING.value,
                conversation_id=run.conversation_id,
            )
            self._sync_issue_tokens(issue.id, force=True)
            return f"short-circuited as done (already_done: {rationale[:140]})"

        if verdict_res.verdict == ValidityVerdict.OBSOLETE:
            now = utc_now_iso()
            summary = f"Pre-/new validity check: issue obsolete/superseded — {rationale}"
            if changes_str:
                summary = f"{summary} (Related changes: {changes_str})"
            if evidence_str:
                summary = f"{summary} (Evidence: {evidence_str})"
            if run.worktree_path or issue.worktree_path:
                self.cleanup_issue_worktree(run.project_path, run.worktree_path or issue.worktree_path)
            self.repo.update_run(
                run.id,
                stage=RunStage.CANCELLED,
                status=WorkflowRunStatus.CANCELLED,
                completed_at=now,
                error_message=summary,
            )
            self.repo.set_issue_runtime_fields(
                issue.id,
                status=IssueStatus.CANCELLED,
                current_stage=RunStage.CANCELLED,
                last_error=summary,
                completed_at=now,
            )
            self.repo.record_event(
                issue.id,
                "validity_obsolete",
                summary,
                stage=RunStage.VALIDATING.value,
                conversation_id=run.conversation_id,
            )
            self._sync_issue_tokens(issue.id, force=True)
            return f"short-circuited as cancelled (obsolete: {rationale[:140]})"

        if verdict_res.verdict == ValidityVerdict.NEEDS_UPDATE:
            note = f"Validity check passed with related-change notes: {rationale}"
            if changes_str:
                note = f"{note} (Changes: {changes_str})"
            self.repo.record_event(
                issue.id,
                "validity_needs_update",
                note,
                stage=RunStage.VALIDATING.value,
                conversation_id=run.conversation_id,
            )
            res = self._dispatch_new(
                issue,
                run,
                baseline_step=latest_step,
                validity_result=verdict_res,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                use_swarm=use_swarm,
            )
            return res.message

        self.repo.record_event(
            issue.id,
            "validity_passed",
            f"Validity check passed: {rationale}",
            stage=RunStage.VALIDATING.value,
            conversation_id=run.conversation_id,
        )
        res = self._dispatch_new(
            issue,
            run,
            baseline_step=latest_step,
            validity_result=verdict_res,
            use_worktrees=use_worktrees,
            worktree_root=worktree_root,
            use_swarm=use_swarm,
        )
        return res.message

    def _dispatch_full_flow(
        self,
        issue: Issue,
        run: WorkflowRun,
        baseline_step: int,
        *,
        use_swarm: bool = True,
        fresh_stage2_conversation: Optional[bool] = None,
        min_swarm_tasks: Optional[int] = None,
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> ActionResponse:
        """
        Dispatches Stage 2 (`/swarm` + `full-flow-todo-swarm` or `/full-flow-todo <mode>`).
        When `fresh_stage2_conversation` is True (default), starts a clean Stage 2 conversation
        seeded from `.agents/plans/<slug>/` so Stage 0/1 exploration tokens do not compound across Stage 2.
        """
        binary = self._resolve_binary()
        if not binary or not run.conversation_id:
            reason = "Missing agentapi binary or conversation_id before Stage 2 (/full-flow)"
            self._mark_failed(issue.id, run.id, stage=RunStage.FULL_FLOW, reason=reason)
            return ActionResponse(
                status="error",
                action="dispatch_full_flow",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        # Snapshot Stage 0/1 token usage before transitioning (and preserve Stage 1 cid via issue_events).
        self._sync_issue_tokens(issue.id, force=True)

        low_quota = self._check_live_quota_threshold(models.model_id_str(run.model_tier))
        if low_quota is not None:
            eff_pct, grp_label, reset_str = low_quota
            reason = (
                f"Account quota reached safety threshold for {grp_label} "
                f"({eff_pct:.1f}% remaining <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%"
                f"{f', resets {reset_str}' if reset_str else ''})"
            )
            self.pause_all_active_runs_for_low_quota(
                project_path=run.project_path or issue.project_path or "",
                reason=reason,
                source="live_quota_threshold",
            )
            return ActionResponse(
                status="quota_paused",
                action="dispatch_full_flow",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        use_fresh = (
            self.fresh_stage2_conversation
            if fresh_stage2_conversation is None
            else bool(fresh_stage2_conversation)
        )
        effective_min_tasks = (
            self.min_swarm_tasks if min_swarm_tasks is None else max(1, int(min_swarm_tasks))
        )

        wt_path = run.worktree_path or issue.worktree_path
        branch_name = run.branch_name or issue.branch_name
        # If the recorded worktree was removed/pruned before Stage 2, re-provision it (or fall back to project_path)
        if wt_path and not Path(wt_path).is_dir():
            logger.warning(
                "Stage 2 worktree missing on disk for %s (%s); attempting to re-provision",
                issue.id,
                wt_path,
            )
            re_wt, re_branch = (
                setup_issue_worktree(run.project_path, issue, worktree_root=self.worktree_root)
                if (run.project_path and is_git_repository(run.project_path))
                else (None, None)
            )
            if re_wt and Path(re_wt).is_dir():
                wt_path = re_wt
                branch_name = re_branch or branch_name
                self.repo.update_run(run.id, worktree_path=wt_path, branch_name=branch_name)
                self.repo.set_issue_runtime_fields(issue.id, worktree_path=wt_path, branch_name=branch_name)
            else:
                wt_path = None
        exec_cwd = _resolve_existing_cwd(wt_path, run.project_path, issue.project_path)
        plan_task_count = count_compiled_plan_tasks(exec_cwd)
        effective_swarm = should_use_swarm_for_stage2(
            run.stop_phase,
            use_swarm=use_swarm,
            plan_task_count=plan_task_count,
            min_swarm_tasks=effective_min_tasks,
        )
        wf = workflow or self.workflow_settings
        prompt = build_full_flow_prompt(
            run.stop_phase,
            use_swarm=effective_swarm,
            issue=issue,
            worktree_path=wt_path,
            branch_name=branch_name,
            plan_task_count=plan_task_count,
            min_swarm_tasks=effective_min_tasks,
            fresh_conversation=use_fresh,
            workflow=wf,
        )
        stage_label = (
            f"{(wf.stage2_swarm_command or '/swarm').strip()} {(wf.stage2_command or '/full-flow-todo').strip()} {run.stop_phase.value}"
            if effective_swarm
            else _legacy_full_flow_command(run.stop_phase, base_command=wf.stage2_command)
        )

        target_cid = run.conversation_id
        next_baseline_step = baseline_step

        if use_fresh:
            cmd = [
                binary,
                "new-conversation",
                f"--model={models.model_id_str(run.model_tier)}",
                f"--title=[{issue.id}] Stage 2 ({run.stop_phase.value}): {issue.title[:60]}",
                prompt,
            ]
        else:
            cmd = [
                binary,
                "send-message",
                f"--title=[{issue.id}] Full-Flow",
                run.conversation_id,
                prompt,
            ]

        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        new_match = UUID_PATTERN.search(result.stdout or "") if use_fresh else None
        if result.returncode != 0 or (use_fresh and not new_match):
            err = (
                result.stderr
                or result.stdout
                or f"agentapi {'new-conversation' if use_fresh else 'send-message'} exited with {result.returncode}"
            )
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=run.project_path,
                    raw_error=err,
                    source="stage_2_full_flow",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return ActionResponse(
                    status="quota_paused",
                    action="dispatch_full_flow",
                    dispatched=False,
                    message=f"Execution paused — model quota exhausted before Stage 2: {err[:220]}",
                    issue=self.repo.get_issue(issue.id),
                    run=self.repo.get_run(run.id),
                )
            self._mark_failed(
                issue.id,
                run.id,
                stage=RunStage.FULL_FLOW,
                reason=f"Stage 2 ({stage_label}) dispatch failed: {err}",
            )
            return ActionResponse(
                status="error",
                action="dispatch_full_flow",
                dispatched=False,
                message=f"Stage 2 ({stage_label}) dispatch failed: {err}",
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        if use_fresh and new_match:
            target_cid = new_match.group(1)
            next_baseline_step = -1

        branch = _detect_git_branch(exec_cwd or run.project_path) or run.branch_name or issue.branch_name
        updated_run = self.repo.update_run(
            run.id,
            conversation_id=target_cid,
            stage=RunStage.FULL_FLOW,
            branch_name=branch,
            stage_baseline_step=next_baseline_step,
            last_step_index=next_baseline_step,
        )
        updated_issue = self.repo.set_issue_runtime_fields(
            issue.id,
            conversation_id=target_cid,
            status=IssueStatus.IMPLEMENTING,
            current_stage=RunStage.FULL_FLOW,
            branch_name=branch,
        )
        conv_note = " in fresh Stage 2 conversation" if use_fresh else ""
        self.repo.record_event(
            issue.id,
            "dispatched_full_flow",
            f"Stage 1 (/new) completed cleanly; dispatched Stage 2 ({stage_label}){conv_note}",
            stage=RunStage.FULL_FLOW.value,
            conversation_id=target_cid,
        )
        return ActionResponse(
            status="ok",
            action="dispatch_full_flow",
            dispatched=True,
            message=f"Transitioned {issue.id} to Stage 2 ({stage_label})",
            issue=updated_issue,
            run=updated_run,
        )

    def _extract_last_model_summary(self, conversation_id: Optional[str]) -> Optional[str]:
        """Returns the last non-empty MODEL text content from a conversation transcript, if available."""
        if not conversation_id:
            return None
        try:
            found, _, records = self.read_transcript_records(conversation_id, limit=40)
            if not found:
                return None
        except Exception:
            return None
        for rec in reversed(records):
            if rec.source.upper() == "MODEL" and rec.content and rec.content.strip():
                return rec.content.strip()
        return None

    def _dispatch_closeout(
        self,
        issue: Issue,
        run: WorkflowRun,
        *,
        target_branch: str = "main",
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> ActionResponse:
        """
        Dispatches Stage 3 (Closeout) in a brand-new conversation seeded with full issue,
        git/worktree, plan, and Stage 2 context so closeout (`/verify` -> `/save-todo` ->
        `/review`+`/address` -> `/merge-todo`) runs in a clean context window.
        """
        binary = self._resolve_binary()
        if not binary:
            reason = "Missing agentapi binary before Stage 3 (Closeout)"
            self._mark_failed(issue.id, run.id, stage=RunStage.CLOSEOUT, reason=reason)
            return ActionResponse(
                status="error",
                action="dispatch_closeout",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        # Snapshot Stage 2 token usage before transitioning (and preserve Stage 2 cid via issue_events).
        self._sync_issue_tokens(issue.id, force=True)

        low_quota = self._check_live_quota_threshold(models.model_id_str(run.model_tier))
        if low_quota is not None:
            eff_pct, grp_label, reset_str = low_quota
            reason = (
                f"Account quota reached safety threshold for {grp_label} "
                f"({eff_pct:.1f}% remaining <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%"
                f"{f', resets {reset_str}' if reset_str else ''})"
            )
            self.pause_all_active_runs_for_low_quota(
                project_path=run.project_path or issue.project_path or "",
                reason=reason,
                source="live_quota_threshold",
            )
            return ActionResponse(
                status="quota_paused",
                action="dispatch_closeout",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        wt_path = run.worktree_path or issue.worktree_path
        branch_name = run.branch_name or issue.branch_name
        exec_cwd = _resolve_existing_cwd(wt_path, run.project_path, issue.project_path)
        stage2_summary = self._extract_last_model_summary(run.conversation_id)
        prompt = build_closeout_prompt(
            issue,
            run,
            worktree_path=wt_path,
            branch_name=branch_name,
            target_branch=target_branch,
            stage2_summary=stage2_summary,
            workflow=workflow or self.workflow_settings,
        )

        cmd = [
            binary,
            "new-conversation",
            f"--model={models.model_id_str(run.model_tier)}",
            f"--title=[{issue.id}] Stage 3 (Closeout): {issue.title[:60]}",
            prompt,
        ]
        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        new_match = UUID_PATTERN.search(result.stdout or "")
        if result.returncode != 0 or not new_match:
            err = (
                result.stderr
                or result.stdout
                or f"agentapi new-conversation exited with {result.returncode}"
            )
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=run.project_path,
                    raw_error=err,
                    source="stage_3_closeout",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return ActionResponse(
                    status="quota_paused",
                    action="dispatch_closeout",
                    dispatched=False,
                    message=f"Execution paused — model quota exhausted before Stage 3: {err[:220]}",
                    issue=self.repo.get_issue(issue.id),
                    run=self.repo.get_run(run.id),
                )
            self._mark_failed(
                issue.id,
                run.id,
                stage=RunStage.CLOSEOUT,
                reason=f"Stage 3 (Closeout) dispatch failed: {err}",
            )
            return ActionResponse(
                status="error",
                action="dispatch_closeout",
                dispatched=False,
                message=f"Stage 3 (Closeout) dispatch failed: {err}",
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        closeout_cid = new_match.group(1)
        branch = _detect_git_branch(exec_cwd or run.project_path) or branch_name
        updated_run = self.repo.update_run(
            run.id,
            conversation_id=closeout_cid,
            stage=RunStage.CLOSEOUT,
            branch_name=branch,
            stage_baseline_step=-1,
            last_step_index=-1,
            completion_reminder_count=0,
        )
        updated_issue = self.repo.set_issue_runtime_fields(
            issue.id,
            conversation_id=closeout_cid,
            status=IssueStatus.IMPLEMENTING,
            current_stage=RunStage.CLOSEOUT,
            branch_name=branch,
        )
        self.repo.record_event(
            issue.id,
            "dispatched_closeout",
            f"Stage 2 completed; dispatched Stage 3 (Closeout, mode={run.stop_phase.value}) in fresh conversation",
            stage=RunStage.CLOSEOUT.value,
            conversation_id=closeout_cid,
        )
        return ActionResponse(
            status="ok",
            action="dispatch_closeout",
            dispatched=True,
            message=f"Transitioned {issue.id} to Stage 3 (Closeout)",
            issue=updated_issue,
            run=updated_run,
        )

    def _mark_failed(self, issue_id: str, run_id: str, stage: RunStage, reason: str) -> None:
        now = utc_now_iso()
        run = self.repo.get_run(run_id)
        cid = run.conversation_id if run else None
        self.repo.update_run(
            run_id,
            stage=RunStage.FAILED,
            status=WorkflowRunStatus.FAILED,
            completed_at=now,
            error_message=reason,
        )
        self.repo.set_issue_runtime_fields(
            issue_id,
            status=IssueStatus.FAILED,
            current_stage=RunStage.FAILED,
            last_error=reason,
            completed_at=now,
        )
        self.repo.record_event(
            issue_id,
            "failed",
            reason,
            stage=stage.value,
            conversation_id=cid,
        )
        self._sync_issue_tokens(issue_id, force=True)

    def _mark_completed(
        self,
        issue_id: str,
        run_id: str,
        *,
        detail: Optional[str] = None,
        pr_number: Optional[int] = None,
        pr_url: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        run = self.repo.get_run(run_id)
        cid = run.conversation_id if run else None
        branch = (
            _detect_git_branch((run.worktree_path or run.project_path) if run else "")
            or (run.branch_name if run else None)
        )
        eff_pr_num = pr_number if pr_number is not None else (run.pr_number if run else None)
        eff_pr_url = pr_url or (run.pr_url if run else None)
        self.repo.update_run(
            run_id,
            stage=RunStage.COMPLETED,
            status=WorkflowRunStatus.COMPLETED,
            pr_number=eff_pr_num,
            pr_url=eff_pr_url,
            completed_at=now,
        )
        self.repo.set_issue_runtime_fields(
            issue_id,
            status=IssueStatus.DONE,
            current_stage=RunStage.COMPLETED,
            branch_name=branch,
            pr_number=eff_pr_num,
            pr_url=eff_pr_url,
            clear_error=True,
            completed_at=now,
        )
        stage_prefix = (
            "Stage 3 (Closeout)"
            if (run is not None and run.stage == RunStage.CLOSEOUT)
            else "Stage 2 (/full-flow)"
        )
        msg = f"{stage_prefix} completed cleanly; issue marked Done"
        if detail:
            msg = f"{msg} ({detail})"
        self.repo.record_event(
            issue_id,
            "completed",
            msg,
            stage=RunStage.COMPLETED.value,
            conversation_id=cid,
        )
        self._sync_issue_tokens(issue_id, force=True)

    def verify_completion_gates(
        self,
        issue: Issue,
        run: WorkflowRun,
        *,
        target_branch: str = "main",
    ) -> models.CompletionGateResult:
        """Evaluates Stage 2 PR-merge and worktree-deletion completion gates for `issue`/`run`."""
        if self._completion_gate_checker is not None:
            return self._completion_gate_checker(issue, run, target_branch)

        project_path = run.project_path or issue.project_path
        wt_path = run.worktree_path or issue.worktree_path
        live_branch = _detect_git_branch(wt_path) if wt_path else None
        if live_branch in ("main", "master", "HEAD", target_branch):
            live_branch = None
        branch = (
            live_branch
            or run.branch_name
            or issue.branch_name
            or _detect_git_branch(project_path)
        )

        pr_merged, pr_state, pr_number, pr_url, pr_detail = check_pr_merged(
            project_path,
            branch,
            target_branch=target_branch,
            base_commit_sha=run.base_commit_sha,
        )
        wt_deleted, wt_detail = is_worktree_deleted(project_path, wt_path)

        missing: List[str] = []
        if not pr_merged:
            missing.append(pr_detail)
        if not wt_deleted and wt_detail:
            missing.append(wt_detail)

        passed = bool(pr_merged and wt_deleted)
        details = [pr_detail]
        if wt_path:
            details.append("worktree deleted" if wt_deleted else (wt_detail or "worktree present"))

        return models.CompletionGateResult(
            passed=passed,
            pr_merged=pr_merged,
            worktree_deleted=wt_deleted,
            pr_state=pr_state,
            pr_number=pr_number,
            pr_url=pr_url,
            branch_name=branch,
            worktree_path=wt_path,
            missing_items=missing,
            detail="; ".join(d for d in details if d),
        )

    def _send_completion_reminder(
        self,
        issue: Issue,
        run: WorkflowRun,
        gate: models.CompletionGateResult,
        latest_step: int,
        *,
        target_branch: str = "main",
        use_swarm: bool = False,
    ) -> str:
        """Dispatches a targeted closeout reminder into a stalled Stage 2 conversation."""
        binary = self._resolve_binary()
        if not binary or not run.conversation_id:
            return "reminder skipped (missing agentapi binary or conversation_id)"

        prompt = build_completion_reminder_prompt(
            issue, run, gate, target_branch=target_branch, use_swarm=use_swarm
        )
        exec_cwd = (
            (run.worktree_path if run.worktree_path and Path(run.worktree_path).is_dir() else None)
            or (issue.worktree_path if issue.worktree_path and Path(issue.worktree_path).is_dir() else None)
            or run.project_path
            or None
        )
        cmd = [
            binary,
            "send-message",
            f"--title=[{issue.id}] Complete PR Merge & Worktree Cleanup",
            run.conversation_id,
            prompt,
        ]
        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        if result.returncode != 0:
            err = result.stderr or result.stdout or f"exit code {result.returncode}"
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=run.project_path,
                    raw_error=err,
                    source="completion_reminder",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return f"quota_paused while sending completion reminder: {err[:160]}"
            logger.warning("Failed sending completion reminder for %s: %s", issue.id, err)
            return f"completion reminder dispatch failed: {err[:160]}"

        new_count = (run.completion_reminder_count or 0) + 1
        now = utc_now_iso()
        self.repo.update_run(
            run.id,
            completion_reminder_count=new_count,
            last_completion_reminder_at=now,
            stage_baseline_step=latest_step,
            last_step_index=latest_step,
        )
        self.repo.record_event(
            issue.id,
            "completion_reminder_sent",
            f"Sent closeout reminder #{new_count} for unmet {run.stage.value} gate: {'; '.join(gate.missing_items) or gate.detail}",
            stage=run.stage.value,
            conversation_id=run.conversation_id,
        )
        return f"sent completion reminder #{new_count}"

    def advance_active_runs(
        self,
        stage_timeout_minutes: int = 60,
        *,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        completion_stall_grace_seconds: int = 30,
        completion_reminder_cooldown_seconds: int = 120,
        max_completion_reminders: int = 3,
        post_pr_branch: str = "main",
        use_swarm: bool = True,
        fresh_stage2_conversation: Optional[bool] = None,
        min_swarm_tasks: Optional[int] = None,
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> List[str]:
        """Polls all running WorkflowRuns and advances Stage 0 (validity) -> Stage 1 (/new) -> Stage 2 (/full-flow) -> Done/Failed."""
        wf = workflow or self.workflow_settings
        transitions: List[str] = []
        active_runs = self.repo.get_active_runs()
        now_epoch = time.time()

        # Gracefully pause ALL active issues if live account quota for any active run's model pool reaches <= 5%
        if active_runs:
            low_quota: Optional[Tuple[float, str, str]] = None
            for run in active_runs:
                low_quota = self._check_live_quota_threshold(models.model_id_str(run.model_tier))
                if low_quota is not None:
                    break
            if low_quota is not None:
                eff_pct, grp_label, reset_str = low_quota
                reason = (
                    f"Account quota reached safety threshold for {grp_label} "
                    f"({eff_pct:.1f}% remaining <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%"
                    f"{f', resets {reset_str}' if reset_str else ''})"
                )
                return self.pause_all_active_runs_for_low_quota(
                    project_path=active_runs[0].project_path or "",
                    reason=reason,
                    source="live_quota_threshold",
                )

        for run in active_runs:
            issue = self.repo.get_issue(run.issue_id)
            if issue is None:
                self.repo.update_run(
                    run.id,
                    stage=RunStage.CANCELLED,
                    status=WorkflowRunStatus.CANCELLED,
                    completed_at=utc_now_iso(),
                    error_message="Parent issue was deleted",
                )
                continue

            self._sync_issue_tokens(issue.id)
            issue = self.repo.get_issue(run.issue_id) or issue

            # Soft token budget: send a one-time notice if exceeded, but NEVER stop or alter the issue
            if self._notify_token_budget_exceeded_once(issue, run):
                transitions.append(f"{issue.id}: notified soft token budget exceeded")

            if not run.conversation_id:
                # Allow a grace window while agentapi new-conversation is still launching
                started_ts = _parse_iso_to_epoch(run.started_at)
                grace_seconds = max(60, self.cli_timeout_seconds + 15)
                if started_ts is not None and (now_epoch - started_ts) < grace_seconds:
                    continue
                self._mark_failed(
                    issue.id,
                    run.id,
                    stage=run.stage,
                    reason="Active run has no associated conversation_id",
                )
                transitions.append(f"{issue.id}: failed (missing conversation_id)")
                continue

            # Check stage timeout (respect recent transcript writes even if step_index wrapped)
            t_path = self.find_transcript_path(run.conversation_id)
            transcript_mtime: Optional[float] = None
            if t_path is not None:
                try:
                    transcript_mtime = t_path.stat().st_mtime
                except OSError:
                    transcript_mtime = None
            ts_candidates = [
                ts
                for ts in (
                    _parse_iso_to_epoch(run.updated_at),
                    _parse_iso_to_epoch(run.started_at),
                    transcript_mtime,
                )
                if ts is not None
            ]
            ref_ts = max(ts_candidates) if ts_candidates else None
            if ref_ts is not None and (now_epoch - ref_ts) > (stage_timeout_minutes * 60):
                reason = f"Stage '{run.stage.value}' exceeded timeout of {stage_timeout_minutes} minutes"
                self._mark_failed(issue.id, run.id, stage=run.stage, reason=reason)
                transitions.append(f"{issue.id}: failed (timeout)")
                continue

            stage_state, latest_step, detail = self._inspect_stage_state(
                run.conversation_id,
                run.stage_baseline_step,
                stage_baseline_ts=_parse_iso_to_epoch(run.updated_at),
            )

            if latest_step > run.last_step_index:
                self.repo.update_run(run.id, last_step_index=latest_step)

            if stage_state == "error":
                if run.stage == RunStage.VALIDATING:
                    stage_label = "Stage 0 (validity check)"
                elif run.stage == RunStage.NEW:
                    stage_label = "Stage 1 (/new)"
                elif run.stage == RunStage.CLOSEOUT:
                    stage_label = "Stage 3 (Closeout)"
                else:
                    stage_label = "Stage 2 (/full-flow)"
                if detect_quota_exhaustion(detail):
                    self.trip_quota_pause(
                        project_path=run.project_path,
                        raw_error=detail or "Model quota exhausted during conversation",
                        source=f"transcript_{run.stage.value}",
                        issue_id=issue.id,
                        run_id=run.id,
                    )
                    transitions.append(f"{issue.id}: quota_paused ({stage_label})")
                    continue
                if run.stage == RunStage.VALIDATING:
                    abort_note = " — aborted Stage 1 (/new) and Stage 2 (/full-flow)"
                elif run.stage == RunStage.NEW:
                    abort_note = " — aborted Stage 2 (/full-flow)"
                else:
                    abort_note = ""
                reason = f"{stage_label} errored{abort_note}: {detail or 'Unknown error'}"
                self._mark_failed(issue.id, run.id, stage=run.stage, reason=reason)
                transitions.append(f"{issue.id}: failed ({stage_label})")
                continue

            if stage_state == "completed":
                if run.stage == RunStage.VALIDATING:
                    msg = self._handle_validity_completion(
                        issue,
                        run,
                        latest_step=latest_step,
                        use_worktrees=use_worktrees,
                        worktree_root=worktree_root,
                        use_swarm=use_swarm,
                    )
                    transitions.append(f"{issue.id}: {msg}")
                elif run.stage == RunStage.NEW:
                    res = self._dispatch_full_flow(
                        issue,
                        run,
                        baseline_step=latest_step,
                        use_swarm=use_swarm,
                        fresh_stage2_conversation=fresh_stage2_conversation,
                        min_swarm_tasks=min_swarm_tasks,
                        workflow=wf,
                    )
                    transitions.append(f"{issue.id}: {res.message}")
                elif run.stage == RunStage.FULL_FLOW:
                    requires_gate = (
                        wf.stage3_enabled
                        and run.stop_phase in (
                            FlowStopPhase.FULL,
                            FlowStopPhase.QUICK,
                        )
                        and (
                            is_git_repository(run.project_path)
                            or bool(run.worktree_path or issue.worktree_path)
                        )
                    )
                    if not requires_gate:
                        self._mark_completed(issue.id, run.id)
                        transitions.append(f"{issue.id}: completed")
                        continue

                    gate = self.verify_completion_gates(
                        issue, run, target_branch=post_pr_branch
                    )
                    if gate.pr_url or gate.pr_number is not None:
                        self.repo.update_run(
                            run.id, pr_number=gate.pr_number, pr_url=gate.pr_url
                        )
                        self.repo.set_issue_runtime_fields(
                            issue.id, pr_number=gate.pr_number, pr_url=gate.pr_url
                        )
                    if gate.passed:
                        self._mark_completed(
                            issue.id,
                            run.id,
                            detail=gate.detail,
                            pr_number=gate.pr_number,
                            pr_url=gate.pr_url,
                        )
                        transitions.append(f"{issue.id}: completed")
                        continue

                    res = self._dispatch_closeout(
                        issue,
                        run,
                        target_branch=post_pr_branch,
                        workflow=wf,
                    )
                    transitions.append(f"{issue.id}: {res.message}")
                elif run.stage == RunStage.CLOSEOUT:
                    gate = self.verify_completion_gates(
                        issue, run, target_branch=post_pr_branch
                    )
                    if gate.pr_url or gate.pr_number is not None:
                        self.repo.update_run(
                            run.id, pr_number=gate.pr_number, pr_url=gate.pr_url
                        )
                        self.repo.set_issue_runtime_fields(
                            issue.id, pr_number=gate.pr_number, pr_url=gate.pr_url
                        )
                    if gate.passed:
                        self._mark_completed(
                            issue.id,
                            run.id,
                            detail=gate.detail,
                            pr_number=gate.pr_number,
                            pr_url=gate.pr_url,
                        )
                        transitions.append(f"{issue.id}: completed")
                        continue

                    # Transient GitHub API failure (with worktree already deleted or unknown PR status):
                    # wait silently and retry on next tick without sending spurious reminders.
                    if gate.pr_state == "unknown":
                        continue

                    if completion_stall_grace_seconds > 0:
                        t_path = self.find_transcript_path(run.conversation_id)
                        if t_path is not None:
                            try:
                                if (now_epoch - t_path.stat().st_mtime) < completion_stall_grace_seconds:
                                    continue
                            except OSError:
                                pass

                    if run.last_completion_reminder_at:
                        last_rem_ts = _parse_iso_to_epoch(run.last_completion_reminder_at)
                        if (
                            last_rem_ts is not None
                            and (now_epoch - last_rem_ts) < completion_reminder_cooldown_seconds
                        ):
                            continue

                    if (run.completion_reminder_count or 0) >= max_completion_reminders:
                        fail_reason = (
                            f"Stage 3 completion gate unmet after {run.completion_reminder_count} reminder(s): "
                            f"{'; '.join(gate.missing_items) or gate.detail}"
                        )
                        self.repo.record_event(
                            issue.id,
                            "completion_gate_failed",
                            fail_reason,
                            stage=RunStage.CLOSEOUT.value,
                            conversation_id=run.conversation_id,
                        )
                        self._mark_failed(
                            issue.id,
                            run.id,
                            stage=RunStage.CLOSEOUT,
                            reason=fail_reason,
                        )
                        transitions.append(f"{issue.id}: failed (completion gate unmet)")
                        continue

                    rem_msg = self._send_completion_reminder(
                        issue,
                        run,
                        gate,
                        latest_step=latest_step,
                        target_branch=post_pr_branch,
                        use_swarm=False,
                    )
                    transitions.append(f"{issue.id}: {rem_msg}")

        return transitions

    def advance_active_analyzers(self, *, timeout_minutes: int = 30) -> List[str]:
        """Polls running background analyzer agents (Cartographer / Code-Improve) and marks completion or failure."""
        transitions: List[str] = []
        active = self.repo.get_active_analyzer_runs()
        if not active:
            return transitions

        now_epoch = time.time()
        timeout_secs = max(60, timeout_minutes * 60)

        for ar in active:
            t_path = self.find_transcript_path(ar.conversation_id)
            transcript_mtime: Optional[float] = None
            if t_path is not None:
                try:
                    transcript_mtime = t_path.stat().st_mtime
                except OSError:
                    transcript_mtime = None

            ts_candidates = [
                ts
                for ts in (
                    _parse_iso_to_epoch(ar.started_at),
                    _parse_iso_to_epoch(ar.updated_at),
                    transcript_mtime,
                )
                if ts is not None
            ]
            last_activity_ts = max(ts_candidates) if ts_candidates else now_epoch

            state, latest_step, detail = self._inspect_stage_state(ar.conversation_id, baseline_step=-1)
            label_desc = ar.label or ar.conversation_id[:8]

            if state == "completed":
                self.repo.update_analyzer_run(
                    ar.id,
                    status=models.AnalyzerRunStatus.COMPLETED,
                    last_step_index=latest_step,
                    completed_at=utc_now_iso(),
                )
                transitions.append(f"{ar.kind.value} ({label_desc}) completed")
                continue

            if state == "error":
                self.repo.update_analyzer_run(
                    ar.id,
                    status=models.AnalyzerRunStatus.FAILED,
                    last_step_index=latest_step,
                    completed_at=utc_now_iso(),
                    error_message=detail or "Analyzer reported error",
                )
                transitions.append(f"{ar.kind.value} ({label_desc}) failed")
                continue

            if (now_epoch - last_activity_ts) > timeout_secs:
                self.repo.update_analyzer_run(
                    ar.id,
                    status=models.AnalyzerRunStatus.FAILED,
                    last_step_index=latest_step,
                    completed_at=utc_now_iso(),
                    error_message=f"Timed out after {timeout_minutes}m without activity",
                )
                transitions.append(f"{ar.kind.value} ({label_desc}) timed out")
                continue

            if latest_step != ar.last_step_index:
                self.repo.update_analyzer_run(ar.id, last_step_index=latest_step)

        return transitions

    def steer_issue(self, issue_id: str, message: str) -> ActionResponse:
        """Sends a live steering/interrupt message into an active issue's conversation."""
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return ActionResponse(
                status="error",
                action="steer_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        if not issue.conversation_id:
            return ActionResponse(
                status="error",
                action="steer_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' has no active conversation to steer",
                issue=issue,
            )

        binary = self._resolve_binary()
        if not binary:
            return ActionResponse(
                status="error",
                action="steer_issue",
                dispatched=False,
                message="Could not locate the 'agentapi' binary",
                issue=issue,
            )

        cmd = [
            binary,
            "send-message",
            f"--title=[{issue.id}] Steering",
            issue.conversation_id,
            message.strip(),
        ]
        exec_cwd = _resolve_existing_cwd(issue.worktree_path, issue.project_path)
        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        if result.returncode != 0:
            err = result.stderr or result.stdout or f"Exit code {result.returncode}"
            return ActionResponse(
                status="error",
                action="steer_issue",
                dispatched=False,
                message=f"Failed sending steering message: {err}",
                issue=issue,
            )

        self.repo.record_event(
            issue.id,
            "steering_sent",
            f"Sent steering message: {message.strip()[:240]}",
            stage=issue.current_stage.value if issue.current_stage else None,
            conversation_id=issue.conversation_id,
        )
        return ActionResponse(
            status="ok",
            action="steer_issue",
            dispatched=True,
            message=f"Steering message delivered to conversation {issue.conversation_id}",
            issue=issue,
        )

    def resume_issue(
        self,
        issue_id: str,
        *,
        message: Optional[str] = None,
        default_project: str = "",
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        use_swarm: bool = True,
        workflow: Optional[models.WorkflowSettings] = None,
    ) -> ActionResponse:
        """
        Resumes a stopped, paused, failed, or cancelled issue by continuing its existing
        conversation_id (or starting fresh if none exists).
        """
        quota_state = self.get_quota_pause_state()
        if quota_state.paused:
            return ActionResponse(
                status="quota_paused",
                action="resume_issue",
                dispatched=False,
                message=(
                    f"Execution is paused due to model quota ({quota_state.reason or 'quota threshold reached'}). "
                    f"Resume execution once quota refills."
                ),
            )

        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        if issue.status == IssueStatus.DONE:
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' is already marked 'done'.",
                issue=issue,
            )

        if issue.status in (IssueStatus.PLANNING, IssueStatus.IMPLEMENTING):
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' is already running ({issue.status.value}).",
                issue=issue,
            )

        if issue.blocked_by:
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' is blocked by incomplete dependencies: {', '.join(issue.blocked_by)}.",
                issue=issue,
            )

        # If there is no prior conversation to resume, fall back cleanly to start_issue
        if not issue.conversation_id:
            return self.start_issue(
                issue.id,
                default_project=default_project,
                max_concurrent_per_project=max_concurrent_per_project,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                use_swarm=use_swarm,
            )

        low_quota = self._check_live_quota_threshold(models.model_id_str(issue.model_tier))
        if low_quota is not None:
            eff_pct, grp_label, reset_str = low_quota
            reason = (
                f"Account quota reached safety threshold for {grp_label} "
                f"({eff_pct:.1f}% remaining <= {QUOTA_STOP_THRESHOLD_PCT:.0f}%"
                f"{f', resets {reset_str}' if reset_str else ''})"
            )
            self.pause_all_active_runs_for_low_quota(
                project_path=issue.project_path or default_project or "",
                reason=reason,
                source="live_quota_threshold",
            )
            return ActionResponse(
                status="quota_paused",
                action="resume_issue",
                dispatched=False,
                message=reason,
                issue=self.repo.get_issue(issue.id) or issue,
            )

        project_path = (issue.project_path or default_project).strip()
        if project_path:
            effective_limit, _ = self._effective_concurrency_limit(
                project_path,
                max_concurrent_per_project=max_concurrent_per_project,
                use_worktrees=use_worktrees,
            )
            active_for_proj = [
                r for r in self.repo.get_active_runs() if (r.project_path or "").strip() == project_path
            ]
            if len(active_for_proj) >= effective_limit:
                return ActionResponse(
                    status="busy",
                    action="resume_issue",
                    dispatched=False,
                    message=f"Project concurrency limit ({effective_limit}) reached; {issue.id} remains ready to resume.",
                    issue=issue,
                )

        binary = self._resolve_binary()
        if not binary:
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message="Could not locate the 'agentapi' binary",
                issue=issue,
            )

        # Determine which stage the issue was in before stopping
        recent_runs = self.repo.list_runs(issue.id, limit=5)
        latest_run = recent_runs[0] if recent_runs else None
        target_stage = RunStage.NEW
        if latest_run and latest_run.stage in (
            RunStage.VALIDATING,
            RunStage.NEW,
            RunStage.FULL_FLOW,
            RunStage.CLOSEOUT,
        ):
            target_stage = latest_run.stage
        elif issue.current_stage in (
            RunStage.VALIDATING,
            RunStage.NEW,
            RunStage.FULL_FLOW,
            RunStage.CLOSEOUT,
        ):
            target_stage = issue.current_stage

        target_status = (
            IssueStatus.IMPLEMENTING
            if target_stage in (RunStage.FULL_FLOW, RunStage.CLOSEOUT)
            else IssueStatus.PLANNING
        )

        # Capture current transcript step as baseline so advance_active_runs waits for new progress
        _, latest_step, _ = self._inspect_stage_state(issue.conversation_id, -1)
        baseline_step = max(-1, latest_step)

        run = self.repo.create_run(
            issue,
            model_tier=issue.model_tier,
            stop_phase=issue.stop_phase,
            conversation_id=issue.conversation_id,
            worktree_path=issue.worktree_path,
            branch_name=issue.branch_name,
            base_commit_sha=latest_run.base_commit_sha if latest_run else _detect_git_head(project_path),
            stage=target_stage,
        )
        self.repo.update_run(
            run.id,
            stage_baseline_step=baseline_step,
            last_step_index=baseline_step,
        )

        updated_issue = self.repo.set_issue_runtime_fields(
            issue.id,
            status=target_status,
            current_stage=target_stage,
            clear_error=True,
            clear_completed_at=True,
        ) or issue

        resume_text = (message or "").strip() or (
            "Execution has been resumed. Please continue from where you left off and complete the current stage."
        )
        cmd = [
            binary,
            "send-message",
            f"--title=[{issue.id}] Resume",
            issue.conversation_id,
            resume_text,
        ]
        exec_cwd = (
            (issue.worktree_path if issue.worktree_path and Path(issue.worktree_path).is_dir() else None)
            or (project_path if project_path and Path(project_path).is_dir() else None)
            or None
        )
        result = self._runner(cmd, exec_cwd, self.cli_timeout_seconds)
        if result.returncode != 0:
            err = result.stderr or result.stdout or f"agentapi send-message exited with {result.returncode}"
            if detect_quota_exhaustion(err):
                self.trip_quota_pause(
                    project_path=project_path,
                    raw_error=err,
                    source="resume_issue",
                    issue_id=issue.id,
                    run_id=run.id,
                )
                return ActionResponse(
                    status="quota_paused",
                    action="resume_issue",
                    dispatched=False,
                    message=f"Quota exhausted while resuming {issue.id}: {err[:220]}",
                    issue=self.repo.get_issue(issue.id),
                    run=self.repo.get_run(run.id),
                )
            self._mark_failed(issue.id, run.id, stage=target_stage, reason=f"Resume failed: {err}")
            return ActionResponse(
                status="error",
                action="resume_issue",
                dispatched=False,
                message=f"Failed to resume {issue.id}: {err}",
                issue=self.repo.get_issue(issue.id),
                run=self.repo.get_run(run.id),
            )

        self.repo.record_event(
            issue.id,
            "resumed",
            f"Resumed conversation {issue.conversation_id[:12]} at stage '{target_stage.value}'",
            stage=target_stage.value,
            conversation_id=issue.conversation_id,
        )
        return ActionResponse(
            status="ok",
            action="resume_issue",
            dispatched=True,
            message=f"Resumed {issue.id} in existing conversation ({target_stage.value})",
            issue=self.repo.get_issue(issue.id) or updated_issue,
            run=self.repo.get_run(run.id) or run,
        )

    def cancel_issue(self, issue_id: str, reason: str = "Cancelled by user") -> ActionResponse:
        """Cancels an active or queued issue and frees the project's concurrency slot."""
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return ActionResponse(
                status="error",
                action="cancel_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        if issue.status == IssueStatus.DONE:
            return ActionResponse(
                status="error",
                action="cancel_issue",
                dispatched=False,
                message=(
                    f"Issue '{issue_id}' is marked 'done' and cannot be cancelled unless its status "
                    f"is manually changed to something other than 'done'."
                ),
                issue=issue,
            )

        now = utc_now_iso()
        active_run = self.repo.get_active_run_for_issue(issue.id)
        if active_run:
            self.repo.update_run(
                active_run.id,
                stage=RunStage.CANCELLED,
                status=WorkflowRunStatus.CANCELLED,
                completed_at=now,
                error_message=reason,
            )

        updated = self.repo.set_issue_runtime_fields(
            issue.id,
            status=IssueStatus.CANCELLED,
            current_stage=RunStage.CANCELLED,
            last_error=reason,
            completed_at=now,
        )
        self.repo.record_event(
            issue.id,
            "cancelled",
            reason,
            stage=active_run.stage.value if active_run else None,
            conversation_id=issue.conversation_id,
        )
        self._sync_issue_tokens(issue.id, force=True)
        return ActionResponse(
            status="ok",
            action="cancel_issue",
            dispatched=True,
            message=f"Cancelled issue {issue.id}",
            issue=updated,
            run=self.repo.get_run(active_run.id) if active_run else None,
        )

    def retry_issue(
        self,
        issue_id: str,
        *,
        auto_start: bool = False,
        default_project: str = "",
        use_swarm: bool = True,
    ) -> ActionResponse:
        """Resets a failed/cancelled issue back to 'ready' and optionally dispatches immediately."""
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return ActionResponse(
                status="error",
                action="retry_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' not found",
            )

        if issue.status == IssueStatus.DONE:
            return ActionResponse(
                status="error",
                action="retry_issue",
                dispatched=False,
                message=(
                    f"Issue '{issue_id}' is marked 'done' and cannot be retried or started unless its status "
                    f"is manually changed to something other than 'done'."
                ),
                issue=issue,
            )

        if issue.status in (IssueStatus.PLANNING, IssueStatus.IMPLEMENTING):
            return ActionResponse(
                status="error",
                action="retry_issue",
                dispatched=False,
                message=f"Issue '{issue_id}' is currently active; cancel it before retrying",
                issue=issue,
            )

        updated = self.repo.set_issue_runtime_fields(
            issue.id,
            status=IssueStatus.READY,
            clear_stage=True,
            clear_error=True,
            clear_completed_at=True,
        )
        self.repo.record_event(
            issue.id,
            "retried",
            "Issue reset to 'ready' for retry",
        )

        if auto_start:
            return self.start_issue(
                issue.id,
                default_project=default_project,
                trigger_source="manual",
                use_swarm=use_swarm,
            )

        return ActionResponse(
            status="ok",
            action="retry_issue",
            dispatched=False,
            message=f"Issue {issue.id} moved back to Ready",
            issue=updated,
        )

    def dispatch_next_auto_queue(
        self,
        project_path: str,
        *,
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        validity_check_enabled: Optional[bool] = None,
        validity_check_model: Optional[ModelTierChoice] = None,
        use_swarm: bool = True,
    ) -> Optional[ActionResponse]:
        """Picks and dispatches Ready issues up to the project's concurrent worktree capacity."""
        if self.get_quota_pause_state().paused:
            return None
        if not project_path or not Path(project_path).is_dir():
            return None

        limit, _ = self._effective_concurrency_limit(
            project_path,
            max_concurrent_per_project=max_concurrent_per_project,
            use_worktrees=use_worktrees,
        )
        active_ids = {
            i.id for i in self.repo.list_active_issues_for_project(project_path)
        } | {
            r.issue_id for r in self.repo.list_active_runs_for_project(project_path)
        }
        available_slots = max(0, limit - len(active_ids))
        if available_slots <= 0:
            return None

        candidates = self.repo.pick_ready_issues(project_path, limit=available_slots)
        if not candidates:
            return None

        dispatched_responses: List[ActionResponse] = []
        for cand in candidates:
            res = self.start_issue(
                cand.id,
                default_project=project_path,
                trigger_source="auto_queue",
                max_concurrent_per_project=limit,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                validity_check_enabled=validity_check_enabled,
                validity_check_model=validity_check_model,
                use_swarm=use_swarm,
            )
            dispatched_responses.append(res)
            if res.status == "quota_paused" or not res.dispatched:
                break

        if not dispatched_responses:
            return None
        if len(dispatched_responses) == 1:
            return dispatched_responses[0]
        last = dispatched_responses[-1]
        combined_msg = "; ".join(r.message for r in dispatched_responses if r.dispatched)
        return last.model_copy(update={"message": combined_msg or last.message})

    # -------------------------------------------------------------------------
    # Post-PR Completed Analyzers (code-improve-issues & next-steps-cartographer-todo)
    # -------------------------------------------------------------------------

    @staticmethod
    def detect_latest_merge(
        project_path: str, branch: str = "main"
    ) -> Tuple[Optional[str], Optional[int], str]:
        """
        Inspects the target repository for the latest completed PR (via gh CLI)
        or latest commit on the target branch (via git).
        Returns (merge_sha, pr_number, pr_title).
        """
        if not project_path or not Path(project_path).is_dir():
            return None, None, ""

        # 1. Prefer GitHub CLI if available and repo has a GitHub remote
        if shutil.which("gh"):
            try:
                gh_res = subprocess.run(
                    [
                        "gh",
                        "pr",
                        "list",
                        "--state",
                        "merged",
                        "--base",
                        branch,
                        "--limit",
                        "1",
                        "--json",
                        "number,title,mergeCommit",
                    ],
                    cwd=project_path,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=8,
                )
                if gh_res.returncode == 0 and gh_res.stdout.strip():
                    parsed = json.loads(gh_res.stdout)
                    if isinstance(parsed, list) and parsed:
                        pr = parsed[0]
                        mc = pr.get("mergeCommit") or {}
                        sha = mc.get("oid") if isinstance(mc, dict) else None
                        if sha:
                            return (
                                str(sha),
                                int(pr["number"]) if pr.get("number") is not None else None,
                                str(pr.get("title") or ""),
                            )
            except Exception:
                pass

        # 2. Fallback to local git log on target branch (or HEAD)
        for ref in (branch, "master", "HEAD"):
            try:
                git_res = subprocess.run(
                    ["git", "log", "-1", "--format=%H|%s", ref],
                    cwd=project_path,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=5,
                )
                if git_res.returncode == 0 and "|" in git_res.stdout:
                    sha, subject = git_res.stdout.strip().split("|", 1)
                    pr_num: Optional[int] = None
                    m_pr = re.search(r"#(\d+)", subject)
                    if m_pr:
                        pr_num = int(m_pr.group(1))
                    return sha.strip(), pr_num, subject.strip()
            except Exception:
                continue

        return None, None, ""

    def trigger_post_pr_analyzers(
        self,
        project_path: str,
        *,
        merge_sha: Optional[str] = None,
        pr_number: Optional[int] = None,
        pr_title: Optional[str] = None,
        run_code_improve: bool = True,
        run_cartographer: bool = True,
        model_tier: ModelTierChoice = ModelTierChoice.FLASH,
        branch: str = "main",
        force: bool = False,
        cartographer_enabled: bool = True,
        issue_creation_enabled: bool = True,
        code_improve_enabled: bool = True,
        trigger_source: str = "post_pr",
    ) -> models.PRCompletedResponse:
        """
        Idempotently dispatches code-improve-issues and next-steps-cartographer-todo
        in response to a completed PR / merge commit.

        Master switches override per-call flags: `cartographer_enabled=False` never
        dispatches the cartographer; `code_improve_enabled=False` never dispatches
        code-improve; `issue_creation_enabled=False` dispatches neither issue generator.
        """
        run_cartographer = run_cartographer and cartographer_enabled and issue_creation_enabled
        run_code_improve = run_code_improve and code_improve_enabled and issue_creation_enabled
        if not (run_code_improve or run_cartographer):
            reasons = []
            if not issue_creation_enabled:
                reasons.append("issue creation disabled")
            else:
                if not cartographer_enabled:
                    reasons.append("cartographer disabled")
                if not code_improve_enabled:
                    reasons.append("code-improve disabled")
            return models.PRCompletedResponse(
                status="ok",
                skipped=True,
                message=f"Post-PR analyzers skipped ({', '.join(reasons) or 'all analyzers disabled'})",
            )
        if not project_path or not Path(project_path).is_dir():
            return models.PRCompletedResponse(
                status="error",
                skipped=True,
                message=f"Target project directory does not exist: '{project_path}'",
            )

        if not merge_sha:
            det_sha, det_pr, det_title = self.detect_latest_merge(project_path, branch=branch)
            merge_sha = det_sha
            if pr_number is None:
                pr_number = det_pr
            if not pr_title:
                pr_title = det_title

        if not merge_sha:
            return models.PRCompletedResponse(
                status="error",
                skipped=True,
                message=f"Unable to determine merge commit SHA for '{project_path}'",
            )

        existing = self.repo.get_processed_pr(project_path, merge_sha)
        if existing is not None and not force:
            return models.PRCompletedResponse(
                status="ok",
                skipped=True,
                message=f"Merge {merge_sha[:8]} already processed at {existing.processed_at}",
                record=existing,
            )

        binary = self._resolve_binary()
        if not binary:
            return models.PRCompletedResponse(
                status="error",
                skipped=True,
                message="Could not locate the 'agentapi' binary.",
            )

        pr_label = f"PR #{pr_number}" if pr_number else f"commit {merge_sha[:8]}"
        title_suffix = f" ({pr_title[:60]})" if pr_title else ""
        ci_cid: Optional[str] = None
        cart_cid: Optional[str] = None
        notes: List[str] = []

        if run_code_improve:
            ci_cmd_name = (self.workflow_settings.code_improve_command or "/code-improve-todo").strip()
            ci_prompt = (
                f"{ci_cmd_name}\n\n"
                f"Post-PR trigger context:\n"
                f"- project_path: {project_path}\n"
                f"- merge_sha: {merge_sha}\n"
                f"- pr_number: {pr_number or 'N/A'}\n"
                f"- pr_title: {pr_title or 'N/A'}\n\n"
                f"Run `python3 {PLUGIN_DIR}/scripts/ti_context.py post-pr --project {project_path} --sha {merge_sha}` "
                f"in 1 turn first (do NOT call unfiltered `curl /issues`), inspect only the files and hot spots touched by {pr_label}, "
                f"and submit deepening candidates in 1 turn via `python3 {PLUGIN_DIR}/scripts/ti_ingest.py` "
                f"with source_type='code-improve', source_ref='{pr_label} ({merge_sha[:8]})', deterministic dedupe_key, "
                f"and target_files. Do NOT write HTML/JSON review files."
            )
            ci_cmd = [
                binary,
                "new-conversation",
                f"--model={models.model_id_str(model_tier)}",
                f"--title=[Code-Improve] {pr_label}{title_suffix}",
                with_no_archify(ci_prompt),
            ]
            res = self._runner(ci_cmd, project_path, self.cli_timeout_seconds)
            match = UUID_PATTERN.search(res.stdout or "")
            if res.returncode == 0 and match:
                ci_cid = match.group(1)
                self.repo.create_analyzer_run(
                    kind=models.AnalyzerKind.CODE_IMPROVE,
                    project_path=project_path,
                    conversation_id=ci_cid,
                    trigger_source=trigger_source,
                    label=pr_label,
                )
                notes.append(f"code-improve-todo ({ci_cid[:8]})")
            else:
                notes.append(f"code-improve-todo failed: {res.stderr or res.stdout or res.returncode}")

        if run_cartographer:
            cart_target = (self.workflow_settings.cartographer_agent or "next-steps-cartographer-todo").strip()
            is_slash = cart_target.startswith("/")
            cart_prompt = (
                f"{cart_target + chr(10) + chr(10) if is_slash else ''}You are running as the {cart_target} post-merge agent.\n"
                f"Post-PR trigger context:\n"
                f"- project_path: {project_path}\n"
                f"- merge_sha: {merge_sha}\n"
                f"- pr_number: {pr_number or 'N/A'}\n"
                f"- pr_title: {pr_title or 'N/A'}\n\n"
                f"Follow {PLUGIN_DIR}/agents/next-steps-cartographer-todo/agent.md strictly: "
                f"run `python3 {PLUGIN_DIR}/scripts/ti_context.py post-pr --project {project_path} --sha {merge_sha}` in Turn 1 "
                f"(never call unfiltered `curl /issues` or read unchanged docs), reconcile completed open todo-issues "
                f"and submit the ranked 2-5 next tasks in 1 turn via `python3 {PLUGIN_DIR}/scripts/ti_ingest.py` "
                f"with source_type='next-steps-cartographer', source_ref='{pr_label} ({merge_sha[:8]})', "
                f"source_citation, target_files, and deterministic dedupe_key. Do NOT write TODO.md."
            )
            cart_cmd = [
                binary,
                "new-conversation",
                f"--model={models.model_id_str(model_tier)}",
                *([] if is_slash else [f"--profile={cart_target}"]),
                f"--title=[Cartographer] {pr_label}{title_suffix}",
                with_no_archify(cart_prompt),
            ]
            res = self._runner(cart_cmd, project_path, self.cli_timeout_seconds)
            match = UUID_PATTERN.search(res.stdout or "")
            if res.returncode == 0 and match:
                cart_cid = match.group(1)
                self.repo.create_analyzer_run(
                    kind=models.AnalyzerKind.CARTOGRAPHER,
                    project_path=project_path,
                    conversation_id=cart_cid,
                    trigger_source=trigger_source,
                    label=pr_label,
                )
                notes.append(f"next-steps-cartographer-todo ({cart_cid[:8]})")
            else:
                notes.append(f"cartographer failed: {res.stderr or res.stdout or res.returncode}")

        record = self.repo.record_processed_pr(
            project_path,
            merge_sha,
            pr_number=pr_number,
            pr_title=pr_title or "",
            code_improve_cid=ci_cid,
            cartographer_cid=cart_cid,
        )
        self.repo.set_meta(f"last_seen_pr_sha:{project_path}", merge_sha)

        return models.PRCompletedResponse(
            status="ok",
            skipped=False,
            message=f"Post-PR analyzers triggered for {pr_label}: {'; '.join(notes)}",
            record=record,
        )

    def poll_completed_prs(
        self,
        project_path: str,
        *,
        branch: str = "main",
        run_code_improve: bool = True,
        run_cartographer: bool = True,
        model_tier: ModelTierChoice = ModelTierChoice.FLASH,
        cartographer_enabled: bool = True,
        issue_creation_enabled: bool = True,
        code_improve_enabled: bool = True,
    ) -> Optional[models.PRCompletedResponse]:
        """
        Watches a project for newly completed PRs / merge commits on the target branch.
        Initializes a baseline SHA on first observation so historical commits are not replayed.
        """
        run_cartographer = run_cartographer and cartographer_enabled and issue_creation_enabled
        run_code_improve = run_code_improve and code_improve_enabled and issue_creation_enabled
        if not project_path or not Path(project_path).is_dir():
            return None
        if not (run_code_improve or run_cartographer):
            return None

        merge_sha, pr_number, pr_title = self.detect_latest_merge(project_path, branch=branch)
        if not merge_sha:
            return None

        meta_key = f"last_seen_pr_sha:{project_path}"
        last_seen = self.repo.get_meta(meta_key)
        if last_seen is None:
            # First time seeing this project: record baseline without firing historical runs
            self.repo.set_meta(meta_key, merge_sha)
            return None

        if merge_sha == last_seen:
            return None

        if self.repo.get_processed_pr(project_path, merge_sha) is not None:
            self.repo.set_meta(meta_key, merge_sha)
            return None

        return self.trigger_post_pr_analyzers(
            project_path,
            merge_sha=merge_sha,
            pr_number=pr_number,
            pr_title=pr_title,
            run_code_improve=run_code_improve,
            run_cartographer=run_cartographer,
            model_tier=model_tier,
            branch=branch,
            force=False,
        )

    # -------------------------------------------------------------------------
    # Spec-Change Watcher & Autonomous Issue Selector Loop
    # -------------------------------------------------------------------------

    @staticmethod
    def compute_spec_snapshot(
        project_path: str,
        spec_globs: Optional[List[str]] = None,
    ) -> Tuple[str, List[str]]:
        """
        Deterministically hashes all specification documents in project_path.
        Returns (sha256_prefix, sorted_relative_paths).
        """
        root = Path(project_path)
        if not root.is_dir():
            return "", []

        patterns = spec_globs or ["docs/**/*.md", "CONTEXT.md", ".agents/core/**/*.md"]
        matched_files: dict[str, Path] = {}
        for pattern in patterns:
            for candidate in root.glob(pattern):
                if candidate.is_file():
                    try:
                        rel = candidate.relative_to(root).as_posix()
                    except ValueError:
                        continue
                    matched_files[rel] = candidate

        sorted_rels = sorted(matched_files.keys())
        hasher = hashlib.sha256()
        for rel in sorted_rels:
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\x00")
            try:
                hasher.update(matched_files[rel].read_bytes())
            except OSError:
                pass
            hasher.update(b"\n")
        return hasher.hexdigest()[:24], sorted_rels

    def poll_spec_changes(
        self,
        project_path: str,
        *,
        spec_globs: Optional[List[str]] = None,
        model_tier: ModelTierChoice = ModelTierChoice.FLASH,
        force: bool = False,
    ) -> models.SpecChangedResponse:
        """
        Detects changes to repository specification documents and triggers
        next-steps-cartographer-todo to create deduplicated feature tasks.
        """
        if not project_path or not Path(project_path).is_dir():
            return models.SpecChangedResponse(
                status="error",
                changed=False,
                message=f"Target project directory does not exist: '{project_path}'",
            )

        spec_hash, spec_files = self.compute_spec_snapshot(project_path, spec_globs)
        meta_key = f"last_seen_spec_hash:{project_path}"
        last_hash = self.repo.get_meta(meta_key)

        if last_hash is None and not force:
            # First observation: record baseline spec hash without spurious trigger
            self.repo.set_meta(meta_key, spec_hash)
            return models.SpecChangedResponse(
                status="ok",
                changed=False,
                spec_hash=spec_hash,
                spec_file_count=len(spec_files),
                message=f"Initialized spec baseline ({len(spec_files)} files, hash={spec_hash[:8]})",
            )

        if not force and last_hash == spec_hash:
            return models.SpecChangedResponse(
                status="ok",
                changed=False,
                spec_hash=spec_hash,
                spec_file_count=len(spec_files),
                message="Spec unchanged",
            )

        binary = self._resolve_binary()
        if not binary:
            return models.SpecChangedResponse(
                status="error",
                changed=True,
                spec_hash=spec_hash,
                spec_file_count=len(spec_files),
                message="Spec changed, but could not locate 'agentapi' binary",
            )

        cart_target = (self.workflow_settings.cartographer_agent or "next-steps-cartographer-todo").strip()
        is_slash = cart_target.startswith("/")
        prompt = (
            f"{cart_target + chr(10) + chr(10) if is_slash else ''}You are running as {cart_target} in SPEC-CHANGE mode.\n"
            f"Specification documents in {project_path} were modified "
            f"(previous hash={last_hash or 'none'}, new hash={spec_hash}, {len(spec_files)} files tracked).\n\n"
            f"1. Run `python3 {PLUGIN_DIR}/scripts/ti_context.py spec-sync --project {project_path}` in Turn 1 "
            f"(do NOT call unfiltered `curl /issues` and do NOT read unchanged docs — read ONLY changed spec files/sections).\n"
            f"2. Compare modified requirements against the current codebase tree.\n"
            f"3. Reconcile completed open todo-issues and submit 2-5 deduplicated tasks in 1 turn via "
            f"`python3 {PLUGIN_DIR}/scripts/ti_ingest.py` with "
            f"source_type='next-steps-cartographer', source_ref='spec-change ({spec_hash[:8]})', "
            f"status='ready', labels including 'spec-change' and 'feature', source_citation, "
            f"target_files, and deterministic dedupe_key. Do NOT write TODO.md."
        )
        cmd = [
            binary,
            "new-conversation",
            f"--model={models.model_id_str(model_tier)}",
            *([] if is_slash else [f"--profile={cart_target}"]),
            f"--title=[Spec-Sync] Spec Change ({spec_hash[:8]})",
            with_no_archify(prompt),
        ]
        res = self._runner(cmd, project_path, self.cli_timeout_seconds)
        match = UUID_PATTERN.search(res.stdout or "")
        cid = match.group(1) if (res.returncode == 0 and match) else None

        if cid is not None:
            self.repo.create_analyzer_run(
                kind=models.AnalyzerKind.CARTOGRAPHER,
                project_path=project_path,
                conversation_id=cid,
                trigger_source="manual_spec_sync" if force else "spec_change",
                label=f"Spec Change ({spec_hash[:8]})",
            )

        self.repo.set_meta(meta_key, spec_hash)
        self.repo.set_meta(f"last_spec_sync_ts:{project_path}", str(time.time()))

        self.repo.record_decision(
            project_path,
            mode=models.AutonomousPhase.SPEC_SYNC.value,
            action_taken="triggered_spec_sync",
            conversation_id=cid,
            spec_hash=spec_hash,
            rationale=(
                f"Detected spec change ({len(spec_files)} spec files, hash {spec_hash[:8]}); "
                f"dispatched next-steps-cartographer-todo to generate new feature tasks."
            ),
        )

        if cid is None:
            err = res.stderr or res.stdout or f"exit code {res.returncode}"
            return models.SpecChangedResponse(
                status="error",
                changed=True,
                spec_hash=spec_hash,
                spec_file_count=len(spec_files),
                message=f"Spec changed ({spec_hash[:8]}), but cartographer dispatch failed: {err}",
            )

        return models.SpecChangedResponse(
            status="ok",
            changed=True,
            spec_hash=spec_hash,
            spec_file_count=len(spec_files),
            cartographer_cid=cid,
            message=f"Spec changed ({spec_hash[:8]}); dispatched next-steps-cartographer-todo ({cid[:8]})",
        )

    def run_autonomous_cycle(
        self,
        project_path: str,
        *,
        use_selector_agent: bool = False,
        spec_watch_enabled: bool = True,
        spec_globs: Optional[List[str]] = None,
        model_tier: ModelTierChoice = ModelTierChoice.FLASH,
        improve_cooldown_minutes: int = 30,
        force_spec_check: bool = False,
        max_concurrent_per_project: Optional[int] = None,
        use_worktrees: Optional[bool] = None,
        worktree_root: Optional[str] = None,
        cartographer_enabled: bool = True,
        issue_creation_enabled: bool = True,
        code_improve_enabled: bool = True,
        validity_check_enabled: Optional[bool] = None,
        validity_check_model: Optional[ModelTierChoice] = None,
        use_swarm: bool = True,
    ) -> models.AutonomousCycleResponse:
        """
        Executes one autonomous decision cycle for project_path:
          1. Respects max_concurrent_per_project worktree slots (no-op if all slots busy).
          2. If spec documents changed -> syncs spec into feature tasks first.
          3. If open feature/spec issues exist -> Feature Mode (select & start top feature).
          4. If spec is stable & all features are completed -> Codebase Improvement Mode
             (select & start top code-improve issue, or scan for fresh deepening candidates).
        """
        if not project_path or not Path(project_path).is_dir():
            return models.AutonomousCycleResponse(
                status="error",
                mode=models.AutonomousPhase.IDLE.value,
                action_taken="invalid_project",
                message=f"Target project directory does not exist: '{project_path}'",
            )

        quota_state = self.get_quota_pause_state()
        if quota_state.paused:
            return models.AutonomousCycleResponse(
                status="quota_paused",
                mode=models.AutonomousPhase.QUOTA_PAUSED.value,
                action_taken="quota_paused",
                message=f"Autonomous loop paused due to quota exhaustion: {quota_state.reason or 'quota limit reached'}",
            )

        # 1. Concurrency gate
        limit, _ = self._effective_concurrency_limit(
            project_path,
            max_concurrent_per_project=max_concurrent_per_project,
            use_worktrees=use_worktrees,
        )
        active_issues = self.repo.list_active_issues_for_project(project_path)
        active_runs = self.repo.list_active_runs_for_project(project_path)
        active_ids = sorted({i.id for i in active_issues} | {r.issue_id for r in active_runs})
        if len(active_ids) >= limit:
            busy_id = active_ids[0]
            return models.AutonomousCycleResponse(
                status="ok",
                mode=models.AutonomousPhase.IDLE.value,
                action_taken="busy",
                selected_issue_id=busy_id,
                message=f"Project slots full ({len(active_ids)}/{limit} active: {', '.join(active_ids)})",
            )

        # 2. Check spec changes first
        spec_hash = self.repo.get_meta(f"last_seen_spec_hash:{project_path}")
        if (spec_watch_enabled or force_spec_check) and cartographer_enabled and issue_creation_enabled:
            spec_res = self.poll_spec_changes(
                project_path,
                spec_globs=spec_globs,
                model_tier=model_tier,
                force=force_spec_check,
            )
            spec_hash = spec_res.spec_hash or spec_hash
            if spec_res.changed:
                return models.AutonomousCycleResponse(
                    status=spec_res.status,
                    mode=models.AutonomousPhase.SPEC_SYNC.value,
                    action_taken="triggered_spec_sync",
                    conversation_id=spec_res.cartographer_cid,
                    message=spec_res.message,
                )

        open_features = self.repo.list_open_feature_issues(project_path)
        open_improves = self.repo.list_open_improve_issues(project_path)

        # 3. Optional LLM Issue Selector Agent when multiple candidates exist
        if use_selector_agent and (len(open_features) >= 2 or (not open_features and len(open_improves) >= 2)):
            selector_cooldown_key = f"last_selector_ts:{project_path}"
            last_sel_raw = self.repo.get_meta(selector_cooldown_key)
            now_ts = time.time()
            if last_sel_raw:
                try:
                    if (now_ts - float(last_sel_raw)) < 180.0:
                        return models.AutonomousCycleResponse(
                            status="ok",
                            mode=models.AutonomousPhase.AGENT_SELECTING.value,
                            action_taken="selector_in_cooldown",
                            message="Waiting for active issue-selector decision to complete",
                        )
                except ValueError:
                    pass

            binary = self._resolve_binary()
            if binary:
                target_mode = (
                    models.AutonomousPhase.FEATURE_WORK.value
                    if open_features
                    else models.AutonomousPhase.CODE_IMPROVE.value
                )
                candidates_summary = "\n".join(
                    f"- {i.id} [{i.priority.value}/{i.status.value}/{i.source_type}]: {i.title}"
                    for i in (open_features if open_features else open_improves)[:10]
                )
                api_base = get_runtime_api_base()
                sel_prompt = (
                    f"Run as the issue-selector agent for project_path={project_path}.\n"
                    f"Current autonomous mode: {target_mode} (spec_hash={spec_hash or 'none'}).\n"
                    f"Candidate issues:\n{candidates_summary}\n\n"
                    f"Evaluate dependencies and spec alignment, start the single best issue via "
                    f"POST {api_base}/issues/<ID>/start, "
                    f"and log your decision to POST {api_base}/autonomous/decisions."
                )
                cmd = [
                    binary,
                    "new-conversation",
                    f"--model={models.model_id_str(model_tier)}",
                    "--profile=issue-selector",
                    f"--title=[Selector] Choose next ({target_mode})",
                    sel_prompt,
                ]
                res = self._runner(cmd, project_path, self.cli_timeout_seconds)
                match = UUID_PATTERN.search(res.stdout or "")
                if res.returncode == 0 and match:
                    cid = match.group(1)
                    self.repo.set_meta(selector_cooldown_key, str(now_ts))
                    decision = self.repo.record_decision(
                        project_path,
                        mode=models.AutonomousPhase.AGENT_SELECTING.value,
                        action_taken="dispatched_issue_selector_agent",
                        conversation_id=cid,
                        spec_hash=spec_hash,
                        rationale=f"Dispatched issue-selector agent to choose among {len(open_features or open_improves)} {target_mode} candidates.",
                    )
                    return models.AutonomousCycleResponse(
                        status="ok",
                        mode=models.AutonomousPhase.AGENT_SELECTING.value,
                        action_taken="dispatched_issue_selector_agent",
                        conversation_id=cid,
                        message=f"Dispatched issue-selector agent ({cid[:8]}) for {target_mode}",
                        decision=decision,
                    )

        # 4. Feature Mode (deterministic pick: spec/feature issues always outrank code-improve)
        if open_features:
            chosen = open_features[0]
            start_res = self.start_issue(
                chosen.id,
                default_project=project_path,
                trigger_source="auto_queue",
                max_concurrent_per_project=limit,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                validity_check_enabled=validity_check_enabled,
                validity_check_model=validity_check_model,
                use_swarm=use_swarm,
            )
            decision = self.repo.record_decision(
                project_path,
                mode=models.AutonomousPhase.FEATURE_WORK.value,
                action_taken="started_feature_issue" if start_res.dispatched else "start_failed",
                selected_issue_id=chosen.id,
                conversation_id=start_res.issue.conversation_id if start_res.issue else None,
                spec_hash=spec_hash,
                rationale=(
                    f"Spec feature work pending ({len(open_features)} open); selected {chosen.id} "
                    f"({chosen.priority.value} priority, source={chosen.source_type})."
                ),
            )
            return models.AutonomousCycleResponse(
                status=start_res.status,
                mode=models.AutonomousPhase.FEATURE_WORK.value,
                action_taken=decision.action_taken,
                selected_issue_id=chosen.id,
                conversation_id=decision.conversation_id,
                message=start_res.message,
                decision=decision,
            )

        # 5. Codebase Improvement Mode (spec unchanged & all features completed)
        if open_improves:
            chosen = open_improves[0]
            start_res = self.start_issue(
                chosen.id,
                default_project=project_path,
                trigger_source="auto_queue",
                max_concurrent_per_project=limit,
                use_worktrees=use_worktrees,
                worktree_root=worktree_root,
                validity_check_enabled=validity_check_enabled,
                validity_check_model=validity_check_model,
                use_swarm=use_swarm,
            )
            decision = self.repo.record_decision(
                project_path,
                mode=models.AutonomousPhase.CODE_IMPROVE.value,
                action_taken="started_improve_issue" if start_res.dispatched else "start_failed",
                selected_issue_id=chosen.id,
                conversation_id=start_res.issue.conversation_id if start_res.issue else None,
                spec_hash=spec_hash,
                rationale=(
                    f"Spec stable and all features completed; shifted to Codebase Improvement mode "
                    f"and started {chosen.id} ({chosen.priority.value}, seen={chosen.seen_count})."
                ),
            )
            return models.AutonomousCycleResponse(
                status=start_res.status,
                mode=models.AutonomousPhase.CODE_IMPROVE.value,
                action_taken=decision.action_taken,
                selected_issue_id=chosen.id,
                conversation_id=decision.conversation_id,
                message=start_res.message,
                decision=decision,
            )

        # 6. Queue completely empty while spec is stable -> trigger fresh code-improve-issues scan (respecting cooldown)
        if not (issue_creation_enabled and code_improve_enabled):
            reason = "issue creation disabled" if not issue_creation_enabled else "code-improve disabled"
            return models.AutonomousCycleResponse(
                status="ok",
                mode=models.AutonomousPhase.IDLE.value,
                action_taken="noop",
                message=f"Queue empty; {reason} so no code-improve scan was dispatched",
            )
        cooldown_key = f"last_improve_scan_ts:{project_path}"
        last_scan_raw = self.repo.get_meta(cooldown_key)
        now_ts = time.time()
        if last_scan_raw:
            try:
                elapsed_min = (now_ts - float(last_scan_raw)) / 60.0
                if elapsed_min < improve_cooldown_minutes:
                    return models.AutonomousCycleResponse(
                        status="ok",
                        mode=models.AutonomousPhase.IDLE.value,
                        action_taken="improve_scan_cooldown",
                        message=(
                            f"All features & queued refactors completed; next code-improve scan "
                            f"in {int(improve_cooldown_minutes - elapsed_min)}m"
                        ),
                    )
            except ValueError:
                pass

        scan_res = self.trigger_post_pr_analyzers(
            project_path,
            merge_sha=f"autonomous-scan-{int(now_ts)}",
            pr_title="Autonomous Codebase Deepening Scan",
            run_code_improve=True,
            run_cartographer=False,
            model_tier=model_tier,
            force=True,
            trigger_source="autonomous_scan",
        )
        self.repo.set_meta(cooldown_key, str(now_ts))
        ci_cid = scan_res.record.code_improve_cid if scan_res.record else None
        decision = self.repo.record_decision(
            project_path,
            mode=models.AutonomousPhase.CODE_IMPROVE.value,
            action_taken="triggered_code_improve_scan",
            conversation_id=ci_cid,
            spec_hash=spec_hash,
            rationale="Spec stable, all features completed, and refactor queue empty; triggered code-improve-todo scan.",
        )
        return models.AutonomousCycleResponse(
            status=scan_res.status,
            mode=models.AutonomousPhase.CODE_IMPROVE.value,
            action_taken="triggered_code_improve_scan",
            conversation_id=ci_cid,
            message=scan_res.message,
            decision=decision,
        )
