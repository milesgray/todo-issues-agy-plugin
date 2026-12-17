#!/usr/bin/env python3
"""
Strongly typed SQLite (WAL mode) repository for Todo Issues.
Manages issues, chronological events, workflow runs, processed PR records,
and 4-layer suggestion deduplication with Pydantic v2 boundaries.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

from . import DB_PATH, enrichment, models

Issue = models.Issue
IssueEvent = models.IssueEvent
WorkflowRun = models.WorkflowRun
AnalyzerKind = models.AnalyzerKind
AnalyzerRunStatus = models.AnalyzerRunStatus
AnalyzerRun = models.AnalyzerRun
ProcessedPRRecord = models.ProcessedPRRecord
AutonomousDecision = models.AutonomousDecision
IssueStatus = models.IssueStatus
IssuePriority = models.IssuePriority
ModelTierChoice = models.ModelTierChoice
FlowStopPhase = models.FlowStopPhase
RunStage = models.RunStage
WorkflowRunStatus = models.WorkflowRunStatus
DiagramStatus = models.DiagramStatus
IssueCreateRequest = models.IssueCreateRequest
IssueUpdateRequest = models.IssueUpdateRequest
BatchIngestRequest = models.BatchIngestRequest
IngestItemResult = models.IngestItemResult
BatchIngestResponse = models.BatchIngestResponse
ConversationTokenRole = models.ConversationTokenRole
ConversationTokenRecord = models.ConversationTokenRecord
IssueTokenUsage = models.IssueTokenUsage
IssueTokenBreakdownResponse = models.IssueTokenBreakdownResponse
LiveIssueTokensItem = models.LiveIssueTokensItem
LiveIssueTokensResponse = models.LiveIssueTokensResponse
PRIORITY_RANK = models.PRIORITY_RANK
utc_now_iso = models.utc_now_iso

ACTIVE_ISSUE_STATUSES = (IssueStatus.PLANNING.value, IssueStatus.IMPLEMENTING.value)

STOP_WORDS: Set[str] = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "for", "with",
    "by", "from", "at", "as", "into", "onto", "via", "is", "are", "was", "were",
    "be", "been", "being", "that", "this", "these", "those", "it", "its", "so",
    "can", "will", "should", "must", "need", "needs", "all", "any", "new",
}

TOKEN_RE = re.compile(r"[a-z0-9_]+")


def normalize_file_paths(paths: List[str]) -> List[str]:
    """Normalizes repo-relative file paths for deterministic overlap & fingerprinting."""
    cleaned: Set[str] = set()
    for raw in paths or []:
        p = str(raw).strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        p = p.lstrip("/").lower()
        if p:
            cleaned.add(p)
    return sorted(cleaned)


def normalize_citation(citation: Optional[str]) -> str:
    if not citation:
        return ""
    c = citation.strip().replace("\\", "/").lower()
    while c.startswith("./"):
        c = c[2:]
    return c.lstrip("/")


def normalize_text_for_ratio(text: str) -> str:
    tokens = [t for t in TOKEN_RE.findall((text or "").lower()) if t not in STOP_WORDS]
    return " ".join(tokens)


def normalize_tokens(text: str) -> Set[str]:
    return {t for t in TOKEN_RE.findall((text or "").lower()) if len(t) > 1 and t not in STOP_WORDS}


def jaccard_similarity(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def compute_fingerprint(
    title: str,
    source_citation: Optional[str] = None,
    target_files: Optional[List[str]] = None,
) -> str:
    """Computes a canonical SHA-256 fingerprint for deduplication."""
    title_tokens = sorted(normalize_tokens(title))
    norm_cite = normalize_citation(source_citation)
    norm_files = normalize_file_paths(target_files or [])
    basis = "|".join(
        [
            " ".join(title_tokens),
            norm_cite,
            ",".join(norm_files),
        ]
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


# -----------------------------------------------------------------------------
# Hard issue dependencies
# -----------------------------------------------------------------------------

OPEN_ISSUE_STATUSES = (IssueStatus.BACKLOG.value, IssueStatus.READY.value)

ISSUE_ID_RE = re.compile(r"\bISS-\d+\b", re.IGNORECASE)
DEP_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?\s*(?:depends\s+on|blocked\s+by)\s*(?:\*\*|__)?\s*:",
    re.IGNORECASE,
)
UNBLOCKS_SPLIT_RE = re.compile(r"\bunblocks\b", re.IGNORECASE)
BACKTICK_RE = re.compile(r"`([^`\n]+)`")

# SQL predicate (on the `issues` table) that is true when every dependency is done.
UNBLOCKED_SQL = """NOT EXISTS (
    SELECT 1 FROM issue_dependencies d
    JOIN issues r ON r.id = d.depends_on_id
    WHERE d.issue_id = issues.id AND r.status != 'done'
)"""


class DependencyCycleError(ValueError):
    """Raised when adding an edge would make the dependency graph cyclic."""

    def __init__(self, path: List[str]):
        self.path = path
        super().__init__(f"Dependency cycle detected: {' -> '.join(path)}")


def parse_dependency_refs(text: Optional[str]) -> List[str]:
    """
    Extracts dependency references from `Depends on:` / `Blocked by:` lines.
    Returns issue ids (`ISS-012`) and backticked dedupe keys (`cartographer:...`), in order, deduplicated.
    Text after an `Unblocks` marker on the same line is ignored.
    """
    refs: List[str] = []
    for line in (text or "").splitlines():
        match = DEP_LINE_RE.match(line)
        if not match:
            continue
        rest = UNBLOCKS_SPLIT_RE.split(line[match.end():], maxsplit=1)[0]
        for token in BACKTICK_RE.findall(rest):
            token = token.strip()
            if ":" in token and not ISSUE_ID_RE.fullmatch(token):
                refs.append(token)
        refs.extend(m.upper() for m in ISSUE_ID_RE.findall(BACKTICK_RE.sub(" ", rest)))
        refs.extend(m.upper() for m in ISSUE_ID_RE.findall(" ".join(BACKTICK_RE.findall(rest))))
    return list(dict.fromkeys(refs))


class IssueRepository:
    """Local-first SQLite repository owning all todo-issues persistence."""

    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS issues (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'backlog',
                    priority TEXT NOT NULL DEFAULT 'medium',
                    priority_rank INTEGER NOT NULL DEFAULT 2,
                    labels_json TEXT NOT NULL DEFAULT '[]',
                    project_path TEXT NOT NULL DEFAULT '',
                    model_tier TEXT NOT NULL DEFAULT 'flash',
                    stop_phase TEXT NOT NULL DEFAULT 'full',
                    auto_queue_eligible INTEGER NOT NULL DEFAULT 1,
                    source_type TEXT NOT NULL DEFAULT 'manual',
                    source_ref TEXT,
                    source_citation TEXT,
                    dedupe_key TEXT,
                    target_files_json TEXT NOT NULL DEFAULT '[]',
                    fingerprint TEXT,
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    last_seen_at TEXT,
                    conversation_id TEXT,
                    branch_name TEXT,
                    worktree_path TEXT,
                    pr_number INTEGER,
                    pr_url TEXT,
                    current_stage TEXT,
                    last_error TEXT,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    diagram_status TEXT NOT NULL DEFAULT 'none',
                    diagram_type TEXT,
                    diagram_path TEXT,
                    diagram_conversation_id TEXT,
                    diagram_error TEXT,
                    diagram_updated_at TEXT,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    token_conversation_count INTEGER NOT NULL DEFAULT 0,
                    token_subagent_count INTEGER NOT NULL DEFAULT 0,
                    token_step_count INTEGER NOT NULL DEFAULT 0,
                    tokens_updated_at TEXT,
                    token_budget INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_issues_project_status
                    ON issues (project_path, status, priority_rank, created_at);

                CREATE INDEX IF NOT EXISTS idx_issues_board_sort
                    ON issues (project_path, status, priority_rank, updated_at DESC);

                CREATE TABLE IF NOT EXISTS issue_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    issue_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    stage TEXT,
                    conversation_id TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (issue_id) REFERENCES issues(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_events_issue_created
                    ON issue_events (issue_id, created_at);

                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY,
                    issue_id TEXT NOT NULL,
                    project_path TEXT NOT NULL,
                    worktree_path TEXT,
                    branch_name TEXT,
                    base_commit_sha TEXT,
                    pr_number INTEGER,
                    pr_url TEXT,
                    conversation_id TEXT,
                    model_tier TEXT NOT NULL DEFAULT 'flash',
                    stop_phase TEXT NOT NULL DEFAULT 'full',
                    stage TEXT NOT NULL DEFAULT 'new',
                    status TEXT NOT NULL DEFAULT 'running',
                    last_step_index INTEGER NOT NULL DEFAULT -1,
                    stage_baseline_step INTEGER NOT NULL DEFAULT -1,
                    completion_reminder_count INTEGER NOT NULL DEFAULT 0,
                    last_completion_reminder_at TEXT,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    error_message TEXT,
                    FOREIGN KEY (issue_id) REFERENCES issues(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_runs_issue_started
                    ON workflow_runs (issue_id, started_at);
                CREATE INDEX IF NOT EXISTS idx_runs_status
                    ON workflow_runs (status, project_path);

                CREATE TABLE IF NOT EXISTS analyzer_runs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    project_path TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    trigger_source TEXT NOT NULL DEFAULT 'post_pr',
                    label TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    last_step_index INTEGER NOT NULL DEFAULT -1,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    error_message TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_analyzer_runs_status
                    ON analyzer_runs (status, project_path);

                CREATE TABLE IF NOT EXISTS processed_prs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_path TEXT NOT NULL,
                    merge_sha TEXT NOT NULL,
                    pr_number INTEGER,
                    pr_title TEXT NOT NULL DEFAULT '',
                    code_improve_cid TEXT,
                    cartographer_cid TEXT,
                    processed_at TEXT NOT NULL,
                    UNIQUE(project_path, merge_sha)
                );

                CREATE INDEX IF NOT EXISTS idx_processed_prs_proj
                    ON processed_prs (project_path, processed_at DESC);

                CREATE TABLE IF NOT EXISTS autonomous_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_path TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    action_taken TEXT NOT NULL,
                    selected_issue_id TEXT,
                    conversation_id TEXT,
                    spec_hash TEXT,
                    rationale TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_decisions_proj
                    ON autonomous_decisions (project_path, id DESC);

                CREATE TABLE IF NOT EXISTS issue_dependencies (
                    issue_id TEXT NOT NULL,
                    depends_on_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    rationale TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (issue_id, depends_on_id),
                    CHECK (issue_id != depends_on_id),
                    FOREIGN KEY (issue_id) REFERENCES issues(id) ON DELETE CASCADE,
                    FOREIGN KEY (depends_on_id) REFERENCES issues(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_deps_depends_on
                    ON issue_dependencies (depends_on_id);

                CREATE TABLE IF NOT EXISTS issue_conversation_tokens (
                    issue_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'main',
                    agent_name TEXT,
                    parent_conversation_id TEXT,
                    model TEXT,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    step_count INTEGER NOT NULL DEFAULT 0,
                    file_mtime REAL NOT NULL DEFAULT 0.0,
                    file_size INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    analytics_json TEXT,
                    PRIMARY KEY (issue_id, conversation_id),
                    FOREIGN KEY (issue_id) REFERENCES issues(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_conv_tokens_issue
                    ON issue_conversation_tokens (issue_id);
                """
            )
            self._ensure_issue_columns(conn)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_issues_dedupe ON issues (project_path, dedupe_key, fingerprint)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('next_issue_seq', '1')"
            )

    @staticmethod
    def _ensure_issue_columns(conn: sqlite3.Connection) -> None:
        """Backward-compatible migration for existing issues.db tables."""
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(issues)").fetchall()
        }
        migrations = [
            ("source_type", "TEXT NOT NULL DEFAULT 'manual'"),
            ("source_ref", "TEXT"),
            ("source_citation", "TEXT"),
            ("dedupe_key", "TEXT"),
            ("target_files_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("fingerprint", "TEXT"),
            ("seen_count", "INTEGER NOT NULL DEFAULT 1"),
            ("last_seen_at", "TEXT"),
            ("diagram_status", "TEXT NOT NULL DEFAULT 'none'"),
            ("diagram_type", "TEXT"),
            ("diagram_path", "TEXT"),
            ("diagram_conversation_id", "TEXT"),
            ("diagram_error", "TEXT"),
            ("diagram_updated_at", "TEXT"),
            ("worktree_path", "TEXT"),
            ("feature", "TEXT"),
            ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("total_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("token_conversation_count", "INTEGER NOT NULL DEFAULT 0"),
            ("token_subagent_count", "INTEGER NOT NULL DEFAULT 0"),
            ("token_step_count", "INTEGER NOT NULL DEFAULT 0"),
            ("tokens_updated_at", "TEXT"),
            ("token_budget", "INTEGER"),
            ("pr_number", "INTEGER"),
            ("pr_url", "TEXT"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE issues ADD COLUMN {col_name} {col_def}")

        run_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(workflow_runs)").fetchall()
        }
        for col_name, col_def in [
            ("worktree_path", "TEXT"),
            ("branch_name", "TEXT"),
            ("base_commit_sha", "TEXT"),
            ("completion_reminder_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_completion_reminder_at", "TEXT"),
            ("pr_number", "INTEGER"),
            ("pr_url", "TEXT"),
        ]:
            if col_name not in run_cols:
                conn.execute(f"ALTER TABLE workflow_runs ADD COLUMN {col_name} {col_def}")

        conv_tok_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(issue_conversation_tokens)").fetchall()
        }
        if "analytics_json" not in conv_tok_cols:
            conn.execute("ALTER TABLE issue_conversation_tokens ADD COLUMN analytics_json TEXT")

    @staticmethod
    def _row_to_issue(row: sqlite3.Row) -> Issue:
        def _parse_list(raw_val: Optional[str]) -> List[str]:
            try:
                parsed = json.loads(raw_val or "[]")
                return [str(x) for x in parsed] if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                return []

        keys = set(row.keys())
        diagram_status_val = (
            row["diagram_status"]
            if ("diagram_status" in keys and row["diagram_status"])
            else DiagramStatus.NONE.value
        )
        input_tokens = max(0, int(row["input_tokens"] or 0)) if "input_tokens" in keys else 0
        cache_read_tokens = max(0, int(row["cache_read_tokens"] or 0)) if "cache_read_tokens" in keys else 0
        output_tokens = max(0, int(row["output_tokens"] or 0)) if "output_tokens" in keys else 0
        total_tokens = max(0, int(row["total_tokens"] or 0)) if "total_tokens" in keys else 0
        token_conversation_count = (
            max(0, int(row["token_conversation_count"] or 0))
            if "token_conversation_count" in keys
            else 0
        )
        token_subagent_count = (
            max(0, int(row["token_subagent_count"] or 0))
            if "token_subagent_count" in keys
            else 0
        )
        token_step_count = (
            max(0, int(row["token_step_count"] or 0))
            if "token_step_count" in keys
            else 0
        )
        tokens_updated_at = row["tokens_updated_at"] if "tokens_updated_at" in keys else None
        is_live = (
            row["status"] in ACTIVE_ISSUE_STATUSES
            or diagram_status_val == DiagramStatus.GENERATING.value
        )
        token_usage = IssueTokenUsage(
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            non_cached_tokens=input_tokens + output_tokens,
            conversation_count=token_conversation_count,
            subagent_count=token_subagent_count,
            step_count=token_step_count,
            last_synced_at=tokens_updated_at,
            is_live=is_live,
        )
        return Issue.model_validate(
            {
                "id": row["id"],
                "title": row["title"],
                "description": row["description"],
                "acceptance_criteria": _parse_list(row["acceptance_criteria_json"]),
                "status": row["status"],
                "priority": row["priority"],
                "labels": _parse_list(row["labels_json"]),
                "project_path": row["project_path"],
                "model_tier": row["model_tier"],
                "stop_phase": row["stop_phase"],
                "auto_queue_eligible": bool(row["auto_queue_eligible"]),
                "source_type": row["source_type"] if "source_type" in keys else "manual",
                "source_ref": row["source_ref"] if "source_ref" in keys else None,
                "source_citation": row["source_citation"] if "source_citation" in keys else None,
                "dedupe_key": row["dedupe_key"] if "dedupe_key" in keys else None,
                "target_files": _parse_list(row["target_files_json"]) if "target_files_json" in keys else [],
                "fingerprint": row["fingerprint"] if "fingerprint" in keys else None,
                "seen_count": int(row["seen_count"]) if ("seen_count" in keys and row["seen_count"]) else 1,
                "last_seen_at": row["last_seen_at"] if "last_seen_at" in keys else None,
                "conversation_id": row["conversation_id"],
                "branch_name": row["branch_name"],
                "worktree_path": row["worktree_path"] if "worktree_path" in keys else None,
                "pr_number": int(row["pr_number"]) if ("pr_number" in keys and row["pr_number"] is not None) else None,
                "pr_url": row["pr_url"] if "pr_url" in keys else None,
                "current_stage": row["current_stage"],
                "last_error": row["last_error"],
                "run_count": row["run_count"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "started_at": row["started_at"],
                "completed_at": row["completed_at"],
                "diagram_status": diagram_status_val,
                "diagram_type": row["diagram_type"] if "diagram_type" in keys else None,
                "diagram_path": row["diagram_path"] if "diagram_path" in keys else None,
                "diagram_conversation_id": (
                    row["diagram_conversation_id"] if "diagram_conversation_id" in keys else None
                ),
                "diagram_error": row["diagram_error"] if "diagram_error" in keys else None,
                "diagram_updated_at": row["diagram_updated_at"] if "diagram_updated_at" in keys else None,
                "feature": row["feature"] if "feature" in keys else None,
                "token_budget": (
                    int(row["token_budget"])
                    if ("token_budget" in keys and row["token_budget"] is not None and int(row["token_budget"]) > 0)
                    else None
                ),
                "token_usage": token_usage,
            }
        )

    @staticmethod
    def _hydrate_dependencies(conn: sqlite3.Connection, issues: List[Issue]) -> List[Issue]:
        """Populates depends_on, blocked_by, blocks, and shared_dependency_peers on issues in one batch."""
        if not issues:
            return issues
        ids = [i.id for i in issues]
        placeholders = ",".join("?" for _ in ids)

        # 1. Outgoing edges: issue_id -> depends_on_id (+ prerequisite status)
        out_rows = conn.execute(
            f"""
            SELECT d.issue_id, d.depends_on_id, r.status AS dep_status
            FROM issue_dependencies d
            JOIN issues r ON r.id = d.depends_on_id
            WHERE d.issue_id IN ({placeholders})
            ORDER BY d.depends_on_id ASC
            """,
            ids,
        ).fetchall()

        deps_map: Dict[str, List[str]] = {iid: [] for iid in ids}
        blocked_map: Dict[str, List[str]] = {iid: [] for iid in ids}
        all_prereq_ids: set[str] = set()
        for r in out_rows:
            iid, dep_id, dep_status = r["issue_id"], r["depends_on_id"], r["dep_status"]
            deps_map[iid].append(dep_id)
            all_prereq_ids.add(dep_id)
            if dep_status != IssueStatus.DONE.value:
                blocked_map[iid].append(dep_id)

        # 2. Incoming edges: issues that depend on any of these issues (`blocks`)
        in_rows = conn.execute(
            f"""
            SELECT d.depends_on_id, d.issue_id
            FROM issue_dependencies d
            JOIN issues dep ON dep.id = d.issue_id
            WHERE d.depends_on_id IN ({placeholders})
              AND dep.status != 'cancelled'
            ORDER BY d.issue_id ASC
            """,
            ids,
        ).fetchall()
        blocks_map: Dict[str, List[str]] = {iid: [] for iid in ids}
        for r in in_rows:
            blocks_map[r["depends_on_id"]].append(r["issue_id"])

        # 3. Shared dependency peers: for every prerequisite referenced by these issues,
        # find all OTHER open issues that also depend on that same prerequisite.
        prereq_dependents: Dict[str, List[str]] = {}
        if all_prereq_ids:
            p_list = sorted(all_prereq_ids)
            p_ph = ",".join("?" for _ in p_list)
            peer_rows = conn.execute(
                f"""
                SELECT d.depends_on_id, d.issue_id
                FROM issue_dependencies d
                JOIN issues dep ON dep.id = d.issue_id
                WHERE d.depends_on_id IN ({p_ph})
                  AND dep.status NOT IN ('done', 'cancelled')
                ORDER BY d.issue_id ASC
                """,
                p_list,
            ).fetchall()
            for r in peer_rows:
                prereq_dependents.setdefault(r["depends_on_id"], []).append(r["issue_id"])

        hydrated: List[Issue] = []
        for iss in issues:
            shared: Dict[str, List[str]] = {}
            for dep_id in deps_map[iss.id]:
                peers = [pid for pid in prereq_dependents.get(dep_id, []) if pid != iss.id]
                if peers:
                    shared[dep_id] = peers
            hydrated.append(
                iss.model_copy(
                    update={
                        "depends_on": deps_map[iss.id],
                        "blocked_by": blocked_map[iss.id],
                        "blocks": blocks_map[iss.id],
                        "shared_dependency_peers": shared,
                    }
                )
            )
        return hydrated

    def _hydrate_one(self, conn: sqlite3.Connection, issue: Optional[Issue]) -> Optional[Issue]:
        if issue is None:
            return None
        return self._hydrate_dependencies(conn, [issue])[0]

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> IssueEvent:
        return IssueEvent.model_validate(dict(row))

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> WorkflowRun:
        return WorkflowRun.model_validate(dict(row))

    @staticmethod
    def _row_to_analyzer_run(row: sqlite3.Row) -> AnalyzerRun:
        return AnalyzerRun.model_validate(dict(row))

    @staticmethod
    def _row_to_processed_pr(row: sqlite3.Row) -> ProcessedPRRecord:
        return ProcessedPRRecord.model_validate(dict(row))

    @staticmethod
    def _row_to_decision(row: sqlite3.Row) -> AutonomousDecision:
        return AutonomousDecision.model_validate(dict(row))

    @staticmethod
    def _row_to_conversation_token(row: sqlite3.Row) -> ConversationTokenRecord:
        return ConversationTokenRecord.model_validate(dict(row))

    @staticmethod
    def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
        if not raw or not isinstance(raw, str):
            return None
        cleaned = raw.strip()
        if not cleaned:
            return None
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(cleaned)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _next_issue_id(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = 'next_issue_seq'").fetchone()
        seq = int(row["value"]) if row else 1
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('next_issue_seq', ?)",
            (str(seq + 1),),
        )
        return f"ISS-{seq:03d}"

    def create_issue(
        self,
        req: IssueCreateRequest,
        default_project: str = "",
        default_model: ModelTierChoice = ModelTierChoice.FLASH,
        default_stop_phase: FlowStopPhase = FlowStopPhase.FULL,
        auto_diagram: bool = False,
        auto_enrich: bool = True,
    ) -> Issue:
        now = utc_now_iso()
        project_path = (req.project_path or default_project or "").strip()
        model_tier = req.model_tier or default_model
        stop_phase = req.stop_phase or default_stop_phase
        criteria = [c.strip() for c in req.acceptance_criteria if c.strip()]
        labels = sorted({lbl.strip() for lbl in req.labels if lbl.strip()})
        target_files = normalize_file_paths(req.target_files)
        norm_dedupe = req.dedupe_key.strip().lower() if req.dedupe_key and req.dedupe_key.strip() else None
        norm_cite = req.source_citation.strip() if req.source_citation and req.source_citation.strip() else None
        fingerprint = compute_fingerprint(req.title, norm_cite, target_files)
        initial_diagram_status = DiagramStatus.PENDING.value if auto_diagram else DiagramStatus.NONE.value

        initial_status = req.status
        if initial_status in (IssueStatus.PLANNING, IssueStatus.IMPLEMENTING):
            initial_status = IssueStatus.READY

        with self._connect() as conn:
            issue_id = self._next_issue_id(conn)
            conn.execute(
                """
                INSERT INTO issues (
                    id, title, description, acceptance_criteria_json,
                    status, priority, priority_rank, labels_json,
                    project_path, model_tier, stop_phase, auto_queue_eligible,
                    source_type, source_ref, source_citation, dedupe_key,
                    target_files_json, fingerprint, seen_count, last_seen_at,
                    created_at, updated_at, diagram_status, diagram_updated_at, feature,
                    token_budget
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    issue_id,
                    req.title.strip(),
                    req.description.strip(),
                    json.dumps(criteria),
                    initial_status.value,
                    req.priority.value,
                    PRIORITY_RANK[req.priority],
                    json.dumps(labels),
                    project_path,
                    models.model_id_str(model_tier),
                    stop_phase.value,
                    1 if req.auto_queue_eligible else 0,
                    (req.source_type or "manual").strip(),
                    req.source_ref.strip() if req.source_ref else None,
                    norm_cite,
                    norm_dedupe,
                    json.dumps(target_files),
                    fingerprint,
                    now,
                    now,
                    now,
                    initial_diagram_status,
                    now if auto_diagram else None,
                    req.feature.strip() if req.feature and req.feature.strip() else None,
                    req.token_budget,
                ),
            )
            source_note = f" via {req.source_type}" if req.source_type and req.source_type != "manual" else ""
            ref_note = f" ({req.source_ref})" if req.source_ref else ""
            conn.execute(
                """
                INSERT INTO issue_events (issue_id, event_type, message, created_at)
                VALUES (?, 'created', ?, ?)
                """,
                (
                    issue_id,
                    f"Issue created in '{initial_status.value}' ({req.priority.value} priority){source_note}{ref_note}",
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            created = self._row_to_issue(row)
        if req.depends_on:
            for dep_ref in req.depends_on:
                dep_id = dep_ref.strip().upper()
                if dep_id and dep_id != created.id:
                    try:
                        self.add_dependency(
                            created.id,
                            dep_id,
                            source=models.DependencySource.DECLARED,
                            rationale="Declared on issue creation",
                        )
                    except (LookupError, ValueError, DependencyCycleError):
                        pass

        if auto_enrich and project_path:
            existing_proj = self.list_issues(project_path=project_path, include_all_projects=False)
            existing_open = [
                p
                for p in existing_proj
                if p.id != created.id and p.status not in (IssueStatus.DONE, IssueStatus.CANCELLED)
            ]
            # 1. Auto-assign feature if not explicitly provided
            if not created.feature:
                inferred_feat = enrichment.infer_feature_for_issue(created, existing_proj)
                if inferred_feat:
                    updated = self.update_issue(
                        created.id,
                        IssueUpdateRequest(feature=inferred_feat),
                    )
                    if updated is not None:
                        created = updated

            # 2. Auto-link explicit & shared-production-file hard prerequisites
            inferred_deps = enrichment.infer_dependencies_for_new_issue(created, existing_open)
            for dep_id, dep_source, dep_rationale in inferred_deps:
                try:
                    self.add_dependency(
                        created.id,
                        dep_id,
                        source=dep_source,
                        rationale=dep_rationale,
                    )
                except (LookupError, ValueError, DependencyCycleError):
                    pass

        return self.get_issue(created.id) or created

    # -------------------------------------------------------------------------
    # 4-Layer Suggestion Deduplication Engine
    # -------------------------------------------------------------------------

    def find_duplicate_issue(
        self,
        project_path: str,
        req: IssueCreateRequest,
        *,
        dedupe_against_done: bool = True,
    ) -> Optional[Tuple[Issue, str, float]]:
        """
        Checks whether an incoming suggestion duplicates an existing issue in the same project.
        Layers:
          1. Exact normalized dedupe_key
          2. Exact canonical fingerprint (title tokens + citation + target files)
          3. Citation / target-file overlap + topic token Jaccard
          4. Fuzzy title similarity (SequenceMatcher >= 0.78) or title+desc token Jaccard >= 0.62
        """
        existing_issues = self.list_issues(project_path=project_path, include_all_projects=False)
        if not existing_issues:
            return None

        cand_dedupe = req.dedupe_key.strip().lower() if req.dedupe_key and req.dedupe_key.strip() else None
        cand_files = set(normalize_file_paths(req.target_files))
        cand_cite = normalize_citation(req.source_citation)
        cand_fp = compute_fingerprint(req.title, req.source_citation, list(cand_files))
        cand_title_norm = normalize_text_for_ratio(req.title)
        cand_title_tokens = normalize_tokens(req.title)
        cand_full_tokens = normalize_tokens(f"{req.title} {req.description}")

        best_match: Optional[Tuple[Issue, str, float]] = None

        for existing in existing_issues:
            if not dedupe_against_done and existing.status in (IssueStatus.DONE, IssueStatus.CANCELLED):
                continue

            # Layer 1: Exact dedupe_key
            if cand_dedupe and existing.dedupe_key and existing.dedupe_key.strip().lower() == cand_dedupe:
                return existing, "exact_dedupe_key", 1.0

            # Layer 2: Exact canonical fingerprint
            ex_fp = existing.fingerprint or compute_fingerprint(
                existing.title, existing.source_citation, existing.target_files
            )
            if cand_fp == ex_fp:
                return existing, "exact_fingerprint", 1.0

            ex_title_tokens = normalize_tokens(existing.title)
            title_jaccard = jaccard_similarity(cand_title_tokens, ex_title_tokens)

            # Layer 3a: Same doc/spec citation + overlapping topic
            ex_cite = normalize_citation(existing.source_citation)
            if cand_cite and ex_cite and cand_cite == ex_cite and title_jaccard >= 0.35:
                score = round(0.5 + 0.5 * title_jaccard, 3)
                if best_match is None or score > best_match[2]:
                    best_match = (existing, "same_citation_and_topic", score)
                continue

            # Layer 3b: Strong target_files overlap + overlapping topic
            ex_files = set(normalize_file_paths(existing.target_files))
            if cand_files and ex_files:
                file_jaccard = jaccard_similarity(cand_files, ex_files)
                if file_jaccard >= 0.55 and title_jaccard >= 0.40:
                    score = round((file_jaccard + title_jaccard) / 2.0, 3)
                    if best_match is None or score > best_match[2]:
                        best_match = (existing, "same_files_and_topic", score)
                    continue

            # Layer 4a: Fuzzy title sequence ratio
            ex_title_norm = normalize_text_for_ratio(existing.title)
            if cand_title_norm and ex_title_norm:
                ratio = SequenceMatcher(None, cand_title_norm, ex_title_norm).ratio()
                if ratio >= 0.78:
                    score = round(ratio, 3)
                    if best_match is None or score > best_match[2]:
                        best_match = (existing, "fuzzy_title_similarity", score)
                    continue

            # Layer 4b: Combined title+description token overlap
            ex_full_tokens = normalize_tokens(f"{existing.title} {existing.description}")
            full_jaccard = jaccard_similarity(cand_full_tokens, ex_full_tokens)
            if len(cand_full_tokens) >= 4 and full_jaccard >= 0.62:
                score = round(full_jaccard, 3)
                if best_match is None or score > best_match[2]:
                    best_match = (existing, "token_overlap", score)

        return best_match

    def ingest_issue(
        self,
        req: IssueCreateRequest,
        *,
        default_project: str = "",
        default_model: ModelTierChoice = ModelTierChoice.FLASH,
        default_stop_phase: FlowStopPhase = FlowStopPhase.FULL,
        dedupe_against_done: bool = True,
        auto_diagram: bool = False,
    ) -> IngestItemResult:
        """Dedupe-aware single issue ingestion."""
        project_path = (req.project_path or default_project or "").strip()
        dup = self.find_duplicate_issue(
            project_path,
            req,
            dedupe_against_done=dedupe_against_done,
        )
        if dup is not None:
            matched, reason, score = dup
            now = utc_now_iso()
            merged_labels = sorted(set(matched.labels) | {lbl.strip() for lbl in req.labels if lbl.strip()})
            merged_files = sorted(set(normalize_file_paths(matched.target_files)) | set(normalize_file_paths(req.target_files)))

            with self._connect() as conn:
                if matched.status in (IssueStatus.BACKLOG, IssueStatus.READY):
                    conn.execute(
                        """
                        UPDATE issues
                        SET seen_count = seen_count + 1,
                            last_seen_at = ?,
                            updated_at = ?,
                            labels_json = ?,
                            target_files_json = ?
                        WHERE id = ?
                        """,
                        (now, now, json.dumps(merged_labels), json.dumps(merged_files), matched.id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE issues
                        SET seen_count = seen_count + 1,
                            last_seen_at = ?
                        WHERE id = ?
                        """,
                        (now, matched.id),
                    )
                ref_note = f" from {req.source_ref}" if req.source_ref else ""
                conn.execute(
                    """
                    INSERT INTO issue_events (issue_id, event_type, message, created_at)
                    VALUES (?, 'deduped', ?, ?)
                    """,
                    (
                        matched.id,
                        f"Suppressed duplicate suggestion ({req.source_type}{ref_note}) via {reason} (score={score:.2f}): {req.title[:120]}",
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM issues WHERE id = ?", (matched.id,)).fetchone()
                refreshed = self._row_to_issue(row)

            return IngestItemResult(
                outcome="deduped",
                issue=refreshed,
                matched_issue_id=refreshed.id,
                match_reason=reason,
                similarity_score=score,
            )

        created = self.create_issue(
            req,
            default_project=project_path,
            default_model=default_model,
            default_stop_phase=default_stop_phase,
            auto_diagram=auto_diagram,
        )
        return IngestItemResult(
            outcome="created",
            issue=created,
            matched_issue_id=None,
            match_reason=None,
            similarity_score=None,
        )

    def ingest_batch(
        self,
        batch: BatchIngestRequest,
        *,
        default_project: str = "",
        default_model: ModelTierChoice = ModelTierChoice.FLASH,
        default_stop_phase: FlowStopPhase = FlowStopPhase.FULL,
        auto_diagram: bool = False,
    ) -> BatchIngestResponse:
        """Ingests a batch of suggestions with intra-batch and cross-run deduplication."""
        target_project = (batch.project_path or default_project or "").strip()
        results: List[IngestItemResult] = []
        created_count = 0
        deduped_count = 0

        for item in batch.items:
            enriched = item.model_copy(
                update={
                    "project_path": item.project_path or target_project,
                    "source_type": item.source_type if item.source_type != "manual" else batch.source_type,
                    "source_ref": item.source_ref or batch.source_ref,
                }
            )
            res = self.ingest_issue(
                enriched,
                default_project=target_project,
                default_model=default_model,
                default_stop_phase=default_stop_phase,
                dedupe_against_done=batch.dedupe_against_done,
                auto_diagram=auto_diagram,
            )
            results.append(res)
            if res.outcome == "created":
                created_count += 1
            else:
                deduped_count += 1

        return BatchIngestResponse(
            total_submitted=len(batch.items),
            created_count=created_count,
            deduped_count=deduped_count,
            results=results,
        )

    # -------------------------------------------------------------------------
    # Processed PR / Merge Tracking (Post-PR Hook Idempotency)
    # -------------------------------------------------------------------------

    def get_processed_pr(self, project_path: str, merge_sha: str) -> Optional[ProcessedPRRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM processed_prs WHERE project_path = ? AND merge_sha = ?",
                (project_path, merge_sha),
            ).fetchone()
            return self._row_to_processed_pr(row) if row else None

    def record_processed_pr(
        self,
        project_path: str,
        merge_sha: str,
        *,
        pr_number: Optional[int] = None,
        pr_title: str = "",
        code_improve_cid: Optional[str] = None,
        cartographer_cid: Optional[str] = None,
    ) -> ProcessedPRRecord:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO processed_prs (
                    project_path, merge_sha, pr_number, pr_title,
                    code_improve_cid, cartographer_cid, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_path, merge_sha) DO UPDATE SET
                    pr_number = COALESCE(excluded.pr_number, processed_prs.pr_number),
                    pr_title = CASE WHEN excluded.pr_title != '' THEN excluded.pr_title ELSE processed_prs.pr_title END,
                    code_improve_cid = COALESCE(excluded.code_improve_cid, processed_prs.code_improve_cid),
                    cartographer_cid = COALESCE(excluded.cartographer_cid, processed_prs.cartographer_cid),
                    processed_at = excluded.processed_at
                """,
                (project_path, merge_sha, pr_number, pr_title, code_improve_cid, cartographer_cid, now),
            )
            row = conn.execute(
                "SELECT * FROM processed_prs WHERE project_path = ? AND merge_sha = ?",
                (project_path, merge_sha),
            ).fetchone()
            return self._row_to_processed_pr(row)

    def list_processed_prs(self, project_path: Optional[str] = None, limit: int = 25) -> List[ProcessedPRRecord]:
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    "SELECT * FROM processed_prs WHERE project_path = ? ORDER BY id DESC LIMIT ?",
                    (project_path, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM processed_prs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_processed_pr(r) for r in rows]

    def get_meta(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    # -------------------------------------------------------------------------
    # Autonomous Decision Log & Mode-Aware Queue Queries
    # -------------------------------------------------------------------------

    def record_decision(
        self,
        project_path: str,
        *,
        mode: str,
        action_taken: str,
        selected_issue_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        spec_hash: Optional[str] = None,
        rationale: str = "",
    ) -> AutonomousDecision:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO autonomous_decisions (
                    project_path, mode, action_taken, selected_issue_id,
                    conversation_id, spec_hash, rationale, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_path,
                    mode,
                    action_taken,
                    selected_issue_id,
                    conversation_id,
                    spec_hash,
                    rationale,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM autonomous_decisions WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return self._row_to_decision(row)

    def list_decisions(
        self, project_path: Optional[str] = None, limit: int = 25
    ) -> List[AutonomousDecision]:
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    "SELECT * FROM autonomous_decisions WHERE project_path = ? ORDER BY id DESC LIMIT ?",
                    (project_path, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM autonomous_decisions ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_decision(r) for r in rows]

    @staticmethod
    def _candidate_sort_key(issue: Issue) -> tuple:
        """
        Deterministic multi-factor candidate ranking mirroring the issue-selector rubric
        at 0 LLM token cost:
          1. Readiness (`ready` before `backlog`)
          2. Priority (`critical` > `high` > `medium` > `low`)
          3. Unblocking leverage (more downstream `blocks` first)
          4. Category leverage (`harden`/`continue`/`feature` before pure `docs`/`chore`)
          5. Compact scope (`size:xs`/`size:s` before `size:l`/`size:xl` on equal value)
          6. Repeatedly observed friction (`seen_count` descending)
          7. FIFO tie-break (`created_at`, `id`)
        """
        labels = {lbl.strip().lower() for lbl in (issue.labels or []) if lbl.strip()}
        if labels & {"harden", "debt", "bug", "continue", "milestone", "unblock", "feature", "strong"}:
            cat_rank = 0
        elif labels & {"document", "docs", "doc", "chore", "speculative"}:
            cat_rank = 2
        else:
            cat_rank = 1

        if labels & {"size:xs", "size:s"}:
            size_rank = 0
        elif labels & {"size:l", "size:xl"}:
            size_rank = 2
        else:
            size_rank = 1

        return (
            0 if issue.status == IssueStatus.READY else 1,
            PRIORITY_RANK.get(issue.priority, 2),
            -len(issue.blocks or []),
            cat_rank,
            size_rank,
            -int(issue.seen_count or 0),
            issue.created_at or "",
            issue.id,
        )

    def list_open_feature_issues(self, project_path: str) -> List[Issue]:
        """Returns open, unblocked auto-queue-eligible non-refactor (spec/feature/manual) issues ordered by deterministic leverage."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM issues
                WHERE project_path = ?
                  AND status IN ('ready', 'backlog')
                  AND auto_queue_eligible = 1
                  AND source_type != 'code-improve'
                  AND {UNBLOCKED_SQL}
                ORDER BY
                  CASE WHEN status = 'ready' THEN 0 ELSE 1 END ASC,
                  priority_rank ASC,
                  created_at ASC
                """,
                (project_path,),
            ).fetchall()
            hydrated = self._hydrate_dependencies(conn, [self._row_to_issue(r) for r in rows])
            hydrated.sort(key=self._candidate_sort_key)
            return hydrated

    def list_open_improve_issues(self, project_path: str) -> List[Issue]:
        """Returns open, unblocked auto-queue-eligible codebase improvement issues ordered by deterministic leverage."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM issues
                WHERE project_path = ?
                  AND status IN ('ready', 'backlog')
                  AND auto_queue_eligible = 1
                  AND source_type = 'code-improve'
                  AND {UNBLOCKED_SQL}
                ORDER BY
                  CASE WHEN status = 'ready' THEN 0 ELSE 1 END ASC,
                  priority_rank ASC,
                  seen_count DESC,
                  created_at ASC
                """,
                (project_path,),
            ).fetchall()
            hydrated = self._hydrate_dependencies(conn, [self._row_to_issue(r) for r in rows])
            hydrated.sort(key=self._candidate_sort_key)
            return hydrated

    # -------------------------------------------------------------------------
    # Hard Issue Dependencies CRUD & Cycle Detection
    # -------------------------------------------------------------------------

    @staticmethod
    def _would_create_cycle(conn: sqlite3.Connection, issue_id: str, depends_on_id: str) -> bool:
        """Returns True if adding issue_id -> depends_on_id creates a cycle."""
        visited: set[str] = set()
        stack: List[str] = [depends_on_id]
        while stack:
            curr = stack.pop()
            if curr == issue_id:
                return True
            if curr in visited:
                continue
            visited.add(curr)
            rows = conn.execute(
                "SELECT depends_on_id FROM issue_dependencies WHERE issue_id = ?",
                (curr,),
            ).fetchall()
            for r in rows:
                stack.append(r["depends_on_id"])
        return False

    def add_dependency(
        self,
        issue_id: str,
        depends_on_id: str,
        *,
        source: models.DependencySource = models.DependencySource.MANUAL,
        rationale: str = "",
    ) -> models.IssueDependency:
        """Adds a hard dependency edge (issue_id depends on depends_on_id) with cycle protection."""
        src_id = issue_id.strip().upper()
        dep_id = depends_on_id.strip().upper()
        if src_id == dep_id:
            raise ValueError("An issue cannot depend on itself.")

        now = utc_now_iso()
        with self._connect() as conn:
            src_row = conn.execute(
                "SELECT id, project_path, title, status FROM issues WHERE id = ?", (src_id,)
            ).fetchone()
            if src_row is None:
                raise LookupError(f"Issue '{src_id}' not found")
            dep_row = conn.execute(
                "SELECT id, project_path, title, status FROM issues WHERE id = ?", (dep_id,)
            ).fetchone()
            if dep_row is None:
                raise LookupError(f"Dependency issue '{dep_id}' not found")
            if (
                src_row["project_path"]
                and dep_row["project_path"]
                and src_row["project_path"] != dep_row["project_path"]
            ):
                raise ValueError(
                    f"Cross-project dependencies are not allowed ({src_id} vs {dep_id})."
                )
            if self._would_create_cycle(conn, src_id, dep_id):
                raise DependencyCycleError([src_id, dep_id, src_id])

            conn.execute(
                """
                INSERT INTO issue_dependencies (issue_id, depends_on_id, source, rationale, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(issue_id, depends_on_id) DO UPDATE SET
                    source = excluded.source,
                    rationale = CASE WHEN excluded.rationale != '' THEN excluded.rationale ELSE issue_dependencies.rationale END
                """,
                (src_id, dep_id, source.value, rationale.strip()[:1000], now),
            )
            conn.execute(
                """
                INSERT INTO issue_events (issue_id, event_type, message, created_at)
                VALUES (?, 'dependency_added', ?, ?)
                """,
                (
                    src_id,
                    f"Added dependency on {dep_id} ({source.value})"
                    + (f": {rationale.strip()[:200]}" if rationale.strip() else ""),
                    now,
                ),
            )
            return models.IssueDependency(
                issue_id=src_id,
                depends_on_id=dep_id,
                source=source,
                rationale=rationale.strip()[:1000],
                created_at=now,
                issue_title=dep_row["title"],
                issue_status=IssueStatus(dep_row["status"]),
            )

    def remove_dependency(self, issue_id: str, depends_on_id: str) -> bool:
        src_id = issue_id.strip().upper()
        dep_id = depends_on_id.strip().upper()
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM issue_dependencies WHERE issue_id = ? AND depends_on_id = ?",
                (src_id, dep_id),
            )
            if cur.rowcount > 0:
                conn.execute(
                    """
                    INSERT INTO issue_events (issue_id, event_type, message, created_at)
                    VALUES (?, 'dependency_removed', ?, ?)
                    """,
                    (src_id, f"Removed dependency on {dep_id}", now),
                )
                return True
            return False

    def get_dependencies(self, issue_id: str) -> Optional[models.DependencyListResponse]:
        src_id = issue_id.strip().upper()
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM issues WHERE id = ?", (src_id,)).fetchone()
            if exists is None:
                return None
            out_rows = conn.execute(
                """
                SELECT d.issue_id, d.depends_on_id, d.source, d.rationale, d.created_at,
                       r.title AS far_title, r.status AS far_status
                FROM issue_dependencies d
                JOIN issues r ON r.id = d.depends_on_id
                WHERE d.issue_id = ?
                ORDER BY d.depends_on_id ASC
                """,
                (src_id,),
            ).fetchall()
            in_rows = conn.execute(
                """
                SELECT d.issue_id, d.depends_on_id, d.source, d.rationale, d.created_at,
                       r.title AS far_title, r.status AS far_status
                FROM issue_dependencies d
                JOIN issues r ON r.id = d.issue_id
                WHERE d.depends_on_id = ?
                ORDER BY d.issue_id ASC
                """,
                (src_id,),
            ).fetchall()

            depends_on = [
                models.IssueDependency(
                    issue_id=r["issue_id"],
                    depends_on_id=r["depends_on_id"],
                    source=models.DependencySource(r["source"]),
                    rationale=r["rationale"] or "",
                    created_at=r["created_at"],
                    issue_title=r["far_title"],
                    issue_status=IssueStatus(r["far_status"]),
                )
                for r in out_rows
            ]
            blocks = [
                models.IssueDependency(
                    issue_id=r["issue_id"],
                    depends_on_id=r["depends_on_id"],
                    source=models.DependencySource(r["source"]),
                    rationale=r["rationale"] or "",
                    created_at=r["created_at"],
                    issue_title=r["far_title"],
                    issue_status=IssueStatus(r["far_status"]),
                )
                for r in in_rows
            ]
            blocked = any(d.issue_status != IssueStatus.DONE for d in depends_on)
            return models.DependencyListResponse(
                issue_id=src_id,
                depends_on=depends_on,
                blocks=blocks,
                blocked=blocked,
            )

    # -------------------------------------------------------------------------
    # Standard Issue / Event / Run Queries
    # -------------------------------------------------------------------------

    def get_issue(self, issue_id: str) -> Optional[Issue]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            return self._hydrate_one(conn, self._row_to_issue(row) if row else None)

    def get_issue_by_conversation_id(self, conversation_id: str) -> Optional[Issue]:
        if not conversation_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM issues WHERE conversation_id = ? OR diagram_conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                (conversation_id, conversation_id),
            ).fetchone()
            if row is None:
                run_row = conn.execute(
                    "SELECT issue_id FROM workflow_runs WHERE conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (conversation_id,),
                ).fetchone()
                if run_row is not None:
                    row = conn.execute("SELECT * FROM issues WHERE id = ?", (run_row["issue_id"],)).fetchone()
            return self._hydrate_one(conn, self._row_to_issue(row) if row else None)

    KANBAN_COLUMN_STATUSES: Dict[str, List[IssueStatus]] = {
        "backlog": [IssueStatus.BACKLOG],
        "ready": [IssueStatus.READY],
        "active": [IssueStatus.PLANNING, IssueStatus.IMPLEMENTING],
        "done": [IssueStatus.DONE],
        "failed": [IssueStatus.FAILED, IssueStatus.CANCELLED],
    }

    @staticmethod
    def _build_issue_filter_sql(
        project_path: Optional[str] = None,
        status: Optional[IssueStatus] = None,
        statuses: Optional[List[IssueStatus]] = None,
        priority: Optional[IssuePriority] = None,
        search: Optional[str] = None,
        feature: Optional[str] = None,
        include_all_projects: bool = False,
    ) -> Tuple[str, List[object]]:
        clauses: List[str] = []
        params: List[object] = []

        if not include_all_projects and project_path:
            clauses.append("project_path = ?")
            params.append(project_path)

        status_values: List[str] = []
        if status is not None:
            status_values.append(status.value)
        if statuses:
            for st in statuses:
                val = st.value if isinstance(st, IssueStatus) else str(st)
                if val not in status_values:
                    status_values.append(val)
        if len(status_values) == 1:
            clauses.append("status = ?")
            params.append(status_values[0])
        elif len(status_values) > 1:
            placeholders = ",".join("?" for _ in status_values)
            clauses.append(f"status IN ({placeholders})")
            params.extend(status_values)

        if priority is not None:
            clauses.append("priority = ?")
            params.append(priority.value)
        if feature and feature.strip():
            clauses.append("feature = ?")
            params.append(feature.strip())
        if search and search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(id LIKE ? OR title LIKE ? OR description LIKE ? OR labels_json LIKE ? OR source_type LIKE ? OR COALESCE(feature, '') LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def count_issues(
        self,
        project_path: Optional[str] = None,
        status: Optional[IssueStatus] = None,
        statuses: Optional[List[IssueStatus]] = None,
        priority: Optional[IssuePriority] = None,
        search: Optional[str] = None,
        feature: Optional[str] = None,
        include_all_projects: bool = False,
    ) -> int:
        where_sql, params = self._build_issue_filter_sql(
            project_path=project_path,
            status=status,
            statuses=statuses,
            priority=priority,
            search=search,
            feature=feature,
            include_all_projects=include_all_projects,
        )
        with self._connect() as conn:
            row = conn.execute(f"SELECT COUNT(*) AS cnt FROM issues {where_sql}", params).fetchone()
            return int(row["cnt"]) if row else 0

    def list_issues(
        self,
        project_path: Optional[str] = None,
        status: Optional[IssueStatus] = None,
        statuses: Optional[List[IssueStatus]] = None,
        priority: Optional[IssuePriority] = None,
        search: Optional[str] = None,
        feature: Optional[str] = None,
        include_all_projects: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Issue]:
        issues, _ = self.list_issues_paginated(
            project_path=project_path,
            status=status,
            statuses=statuses,
            priority=priority,
            search=search,
            feature=feature,
            include_all_projects=include_all_projects,
            limit=limit,
            offset=offset,
        )
        return issues

    def list_issues_paginated(
        self,
        project_path: Optional[str] = None,
        status: Optional[IssueStatus] = None,
        statuses: Optional[List[IssueStatus]] = None,
        priority: Optional[IssuePriority] = None,
        search: Optional[str] = None,
        feature: Optional[str] = None,
        include_all_projects: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> Tuple[List[Issue], int]:
        """Returns (hydrated_page_issues, total_matching_count) in a single SQLite connection."""
        where_sql, params = self._build_issue_filter_sql(
            project_path=project_path,
            status=status,
            statuses=statuses,
            priority=priority,
            search=search,
            feature=feature,
            include_all_projects=include_all_projects,
        )
        safe_offset = max(0, int(offset))
        query_params = list(params)
        limit_sql = ""
        if limit is not None:
            safe_limit = max(1, int(limit))
            limit_sql = "LIMIT ? OFFSET ?"
            query_params.extend([safe_limit, safe_offset])
        elif safe_offset > 0:
            limit_sql = "LIMIT -1 OFFSET ?"
            query_params.append(safe_offset)

        sql = f"""
            SELECT * FROM issues
            {where_sql}
            ORDER BY priority_rank ASC, updated_at DESC
            {limit_sql}
        """
        with self._connect() as conn:
            count_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM issues {where_sql}", params
            ).fetchone()
            total = int(count_row["cnt"]) if count_row else 0
            rows = conn.execute(sql, query_params).fetchall()
            page_issues = self._hydrate_dependencies(conn, [self._row_to_issue(r) for r in rows])
            return page_issues, total

    def list_kanban_board(
        self,
        project_path: Optional[str] = None,
        priority: Optional[IssuePriority] = None,
        search: Optional[str] = None,
        feature: Optional[str] = None,
        include_all_projects: bool = False,
        column_limits: Optional[Dict[str, int]] = None,
        default_limit: int = 20,
    ) -> Dict[str, Tuple[List[Issue], int, int]]:
        """
        Fetches bounded slices for all 5 Kanban columns in one SQLite connection,
        hydrating dependencies in a single batch across only the returned cards.
        Returns {col_key: (hydrated_items, total_in_col, applied_limit)}.
        """
        limits = column_limits or {}
        raw_columns: Dict[str, Tuple[List[Issue], int, int]] = {}
        all_returned: List[Issue] = []

        with self._connect() as conn:
            for col_key, col_statuses in self.KANBAN_COLUMN_STATUSES.items():
                col_limit = max(1, int(limits.get(col_key, default_limit)))
                where_sql, params = self._build_issue_filter_sql(
                    project_path=project_path,
                    statuses=col_statuses,
                    priority=priority,
                    search=search,
                    feature=feature,
                    include_all_projects=include_all_projects,
                )
                count_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM issues {where_sql}", params
                ).fetchone()
                total = int(count_row["cnt"]) if count_row else 0
                order_by = (
                    "updated_at DESC"
                    if col_key in ("done", "failed")
                    else "priority_rank ASC, updated_at DESC"
                )
                rows = conn.execute(
                    f"""
                    SELECT * FROM issues
                    {where_sql}
                    ORDER BY {order_by}
                    LIMIT ? OFFSET 0
                    """,
                    [*params, col_limit],
                ).fetchall()
                items = [self._row_to_issue(r) for r in rows]
                raw_columns[col_key] = (items, total, col_limit)
                all_returned.extend(items)

            hydrated_all = self._hydrate_dependencies(conn, all_returned)
            hydrated_by_id = {iss.id: iss for iss in hydrated_all}

        return {
            col_key: (
                [hydrated_by_id[iss.id] for iss in items],
                total,
                col_limit,
            )
            for col_key, (items, total, col_limit) in raw_columns.items()
        }

    def update_issue(self, issue_id: str, req: IssueUpdateRequest) -> Optional[Issue]:
        existing = self.get_issue(issue_id)
        if existing is None:
            return None

        updates: Dict[str, object] = {}
        notes: List[str] = []

        if req.title is not None and req.title.strip() != existing.title:
            updates["title"] = req.title.strip()
            notes.append("title updated")
        if req.description is not None and req.description.strip() != existing.description:
            updates["description"] = req.description.strip()
            notes.append("description updated")
        if req.acceptance_criteria is not None:
            cleaned = [c.strip() for c in req.acceptance_criteria if c.strip()]
            updates["acceptance_criteria_json"] = json.dumps(cleaned)
            notes.append("acceptance criteria updated")
        if req.status is not None and req.status != existing.status:
            updates["status"] = req.status.value
            notes.append(f"status {existing.status.value} -> {req.status.value}")
            if req.status == IssueStatus.DONE and not existing.completed_at:
                updates["completed_at"] = utc_now_iso()
            elif req.status in (IssueStatus.BACKLOG, IssueStatus.READY):
                updates["completed_at"] = None
                updates["last_error"] = None
                updates["current_stage"] = None
        if req.priority is not None and req.priority != existing.priority:
            updates["priority"] = req.priority.value
            updates["priority_rank"] = PRIORITY_RANK[req.priority]
            notes.append(f"priority {existing.priority.value} -> {req.priority.value}")
        if req.labels is not None:
            cleaned_labels = sorted({lbl.strip() for lbl in req.labels if lbl.strip()})
            updates["labels_json"] = json.dumps(cleaned_labels)
            notes.append("labels updated")
        if req.project_path is not None and req.project_path.strip() != existing.project_path:
            updates["project_path"] = req.project_path.strip()
            notes.append(f"project -> {req.project_path.strip()}")
        if req.model_tier is not None and req.model_tier != existing.model_tier:
            updates["model_tier"] = models.model_id_str(req.model_tier)
            notes.append(f"model -> {updates['model_tier']}")
        if req.stop_phase is not None and req.stop_phase != existing.stop_phase:
            updates["stop_phase"] = req.stop_phase.value
            notes.append(f"stop_phase -> {req.stop_phase.value}")
        if req.auto_queue_eligible is not None and req.auto_queue_eligible != existing.auto_queue_eligible:
            updates["auto_queue_eligible"] = 1 if req.auto_queue_eligible else 0
            notes.append(f"auto_queue_eligible -> {req.auto_queue_eligible}")
        if req.branch_name is not None and req.branch_name != existing.branch_name:
            updates["branch_name"] = req.branch_name
            notes.append(f"branch -> {req.branch_name}")
        if req.worktree_path is not None and req.worktree_path != existing.worktree_path:
            updates["worktree_path"] = req.worktree_path.strip() or None
            notes.append(f"worktree -> {req.worktree_path.strip()}")
        if req.pr_number is not None and req.pr_number != existing.pr_number:
            updates["pr_number"] = req.pr_number
            notes.append(f"pr_number -> #{req.pr_number}")
        if req.pr_url is not None and req.pr_url != existing.pr_url:
            updates["pr_url"] = req.pr_url.strip() or None
            notes.append(f"pr_url -> {req.pr_url.strip()}")
        if req.source_citation is not None and req.source_citation != existing.source_citation:
            updates["source_citation"] = req.source_citation.strip() or None
            notes.append("source_citation updated")
        if req.target_files is not None:
            updates["target_files_json"] = json.dumps(normalize_file_paths(req.target_files))
            notes.append("target_files updated")
        if req.feature is not None:
            cleaned_feature = req.feature.strip() or None
            if cleaned_feature != existing.feature:
                updates["feature"] = cleaned_feature
                notes.append(f"feature -> {cleaned_feature or 'none'}")
        if "token_budget" in req.model_fields_set and req.token_budget != existing.token_budget:
            updates["token_budget"] = req.token_budget
            budget_label = f"{req.token_budget:,}" if req.token_budget is not None else "unlimited"
            notes.append(f"token_budget -> {budget_label}")

        if not updates and req.depends_on is None:
            return existing

        if updates:
            # Recompute canonical fingerprint if title, citation, or files changed
            new_title = str(updates.get("title", existing.title))
            new_cite = str(updates.get("source_citation", existing.source_citation or "")) or None
            new_files = (
                json.loads(str(updates["target_files_json"]))
                if "target_files_json" in updates
                else existing.target_files
            )
            updates["fingerprint"] = compute_fingerprint(new_title, new_cite, new_files)

            now = utc_now_iso()
            updates["updated_at"] = now
            set_clause = ", ".join(f"{col} = ?" for col in updates.keys())
            values = list(updates.values()) + [issue_id]

            with self._connect() as conn:
                conn.execute(f"UPDATE issues SET {set_clause} WHERE id = ?", values)
                event_type = "status_changed" if "status" in updates else "updated"
                conn.execute(
                    """
                    INSERT INTO issue_events (issue_id, event_type, message, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (issue_id, event_type, "; ".join(notes) or "Issue updated", now),
                )

        if req.depends_on is not None:
            desired = {d.strip().upper() for d in req.depends_on if d.strip()}
            current = set(existing.depends_on)
            for rem in sorted(current - desired):
                self.remove_dependency(issue_id, rem)
            for add_id in sorted(desired - current):
                self.add_dependency(
                    issue_id,
                    add_id,
                    source=models.DependencySource.DECLARED,
                    rationale="Updated via issue patch",
                )

        return self.get_issue(issue_id)

    def set_issue_runtime_fields(
        self,
        issue_id: str,
        *,
        status: Optional[IssueStatus] = None,
        current_stage: Optional[RunStage] = None,
        clear_stage: bool = False,
        conversation_id: Optional[str] = None,
        branch_name: Optional[str] = None,
        worktree_path: Optional[str] = None,
        pr_number: Optional[int] = None,
        pr_url: Optional[str] = None,
        last_error: Optional[str] = None,
        clear_error: bool = False,
        increment_run_count: bool = False,
        started_at: Optional[str] = None,
        completed_at: Optional[str] = None,
        clear_completed_at: bool = False,
    ) -> Optional[Issue]:
        now = utc_now_iso()
        sets: List[str] = ["updated_at = ?"]
        params: List[object] = [now]

        if status is not None:
            sets.append("status = ?")
            params.append(status.value)
        if clear_stage:
            sets.append("current_stage = NULL")
        elif current_stage is not None:
            sets.append("current_stage = ?")
            params.append(current_stage.value)
        if conversation_id is not None:
            sets.append("conversation_id = ?")
            params.append(conversation_id)
        if branch_name is not None:
            sets.append("branch_name = ?")
            params.append(branch_name)
        if worktree_path is not None:
            sets.append("worktree_path = ?")
            params.append(worktree_path)
        if pr_number is not None:
            sets.append("pr_number = ?")
            params.append(pr_number)
        if pr_url is not None:
            sets.append("pr_url = ?")
            params.append(pr_url)
        if clear_error:
            sets.append("last_error = NULL")
        elif last_error is not None:
            sets.append("last_error = ?")
            params.append(last_error)
        if increment_run_count:
            sets.append("run_count = run_count + 1")
        if started_at is not None:
            sets.append("started_at = ?")
            params.append(started_at)
        if clear_completed_at:
            sets.append("completed_at = NULL")
        elif completed_at is not None:
            sets.append("completed_at = ?")
            params.append(completed_at)

        params.append(issue_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE issues SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            return self._row_to_issue(row) if row else None

    def delete_issue(self, issue_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM issues WHERE id = ?", (issue_id,))
            return cur.rowcount > 0

    def record_event(
        self,
        issue_id: str,
        event_type: str,
        message: str,
        stage: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> IssueEvent:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO issue_events (issue_id, event_type, message, stage, conversation_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (issue_id, event_type, message, stage, conversation_id, now),
            )
            row = conn.execute("SELECT * FROM issue_events WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._row_to_event(row)

    def list_events(self, issue_id: str, limit: int = 100) -> List[IssueEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM issue_events
                WHERE issue_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (issue_id, limit),
            ).fetchall()
            return [self._row_to_event(r) for r in reversed(rows)]

    def create_run(
        self,
        issue: Issue,
        model_tier: Optional[ModelTierChoice] = None,
        stop_phase: Optional[FlowStopPhase] = None,
        conversation_id: Optional[str] = None,
        worktree_path: Optional[str] = None,
        branch_name: Optional[str] = None,
        base_commit_sha: Optional[str] = None,
        stage: RunStage = RunStage.NEW,
    ) -> WorkflowRun:
        now = utc_now_iso()
        run_id = f"RUN-{uuid.uuid4().hex[:8]}"
        tier = model_tier or issue.model_tier
        phase = stop_phase or issue.stop_phase
        wt = worktree_path if worktree_path is not None else issue.worktree_path
        br = branch_name if branch_name is not None else issue.branch_name
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    id, issue_id, project_path, worktree_path, branch_name, base_commit_sha, conversation_id,
                    model_tier, stop_phase, stage, status,
                    last_step_index, stage_baseline_step, completion_reminder_count, last_completion_reminder_at,
                    started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, -1, -1, 0, NULL, ?, ?)
                """,
                (
                    run_id,
                    issue.id,
                    issue.project_path,
                    wt,
                    br,
                    base_commit_sha,
                    conversation_id,
                    models.model_id_str(tier),
                    phase.value,
                    stage.value,
                    WorkflowRunStatus.RUNNING.value,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            return self._row_to_run(row)

    def update_run(
        self,
        run_id: str,
        *,
        conversation_id: Optional[str] = None,
        worktree_path: Optional[str] = None,
        branch_name: Optional[str] = None,
        base_commit_sha: Optional[str] = None,
        pr_number: Optional[int] = None,
        pr_url: Optional[str] = None,
        stage: Optional[RunStage] = None,
        status: Optional[WorkflowRunStatus] = None,
        last_step_index: Optional[int] = None,
        stage_baseline_step: Optional[int] = None,
        completion_reminder_count: Optional[int] = None,
        last_completion_reminder_at: Optional[str] = None,
        completed_at: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Optional[WorkflowRun]:
        now = utc_now_iso()
        sets: List[str] = ["updated_at = ?"]
        params: List[object] = [now]

        if conversation_id is not None:
            sets.append("conversation_id = ?")
            params.append(conversation_id)
        if worktree_path is not None:
            sets.append("worktree_path = ?")
            params.append(worktree_path)
        if pr_number is not None:
            sets.append("pr_number = ?")
            params.append(pr_number)
        if pr_url is not None:
            sets.append("pr_url = ?")
            params.append(pr_url)
        if branch_name is not None:
            sets.append("branch_name = ?")
            params.append(branch_name)
        if base_commit_sha is not None:
            sets.append("base_commit_sha = ?")
            params.append(base_commit_sha)
        if pr_number is not None:
            sets.append("pr_number = ?")
            params.append(pr_number)
        if pr_url is not None:
            sets.append("pr_url = ?")
            params.append(pr_url)
        if stage is not None:
            sets.append("stage = ?")
            params.append(stage.value)
        if status is not None:
            sets.append("status = ?")
            params.append(status.value)
        if last_step_index is not None:
            sets.append("last_step_index = ?")
            params.append(last_step_index)
        if stage_baseline_step is not None:
            sets.append("stage_baseline_step = ?")
            params.append(stage_baseline_step)
        if completion_reminder_count is not None:
            sets.append("completion_reminder_count = ?")
            params.append(completion_reminder_count)
        if last_completion_reminder_at is not None:
            sets.append("last_completion_reminder_at = ?")
            params.append(last_completion_reminder_at)
        if completed_at is not None:
            sets.append("completed_at = ?")
            params.append(completed_at)
        if error_message is not None:
            sets.append("error_message = ?")
            params.append(error_message)

        params.append(run_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE workflow_runs SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def get_run(self, run_id: str) -> Optional[WorkflowRun]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def get_active_run_for_issue(self, issue_id: str) -> Optional[WorkflowRun]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE issue_id = ? AND status = 'running'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (issue_id,),
            ).fetchone()
            return self._row_to_run(row) if row else None

    def get_active_run_for_project(self, project_path: str) -> Optional[WorkflowRun]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE project_path = ? AND status = 'running'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (project_path,),
            ).fetchone()
            return self._row_to_run(row) if row else None

    def get_active_runs(self) -> List[WorkflowRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_runs WHERE status = 'running' ORDER BY started_at ASC"
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def list_runs(self, issue_id: str, limit: int = 25) -> List[WorkflowRun]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE issue_id = ?
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (issue_id, limit),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def has_active_issue_for_project(self, project_path: str) -> Optional[Issue]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM issues
                WHERE project_path = ? AND status IN (?, ?)
                ORDER BY started_at ASC
                LIMIT 1
                """,
                (project_path, ACTIVE_ISSUE_STATUSES[0], ACTIVE_ISSUE_STATUSES[1]),
            ).fetchone()
            return self._row_to_issue(row) if row else None

    def list_active_issues_for_project(self, project_path: str) -> List[Issue]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM issues
                WHERE project_path = ? AND status IN (?, ?)
                ORDER BY started_at ASC
                """,
                (project_path, ACTIVE_ISSUE_STATUSES[0], ACTIVE_ISSUE_STATUSES[1]),
            ).fetchall()
            return [self._row_to_issue(r) for r in rows]

    def list_active_runs_for_project(self, project_path: str) -> List[WorkflowRun]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE project_path = ? AND status = 'running'
                ORDER BY started_at ASC
                """,
                (project_path,),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def create_analyzer_run(
        self,
        *,
        kind: AnalyzerKind,
        project_path: str,
        conversation_id: str,
        trigger_source: str = "post_pr",
        label: str = "",
    ) -> AnalyzerRun:
        now = models.utc_now_iso()
        run_id = f"anl-{uuid.uuid4().hex[:10]}"
        kind_val = kind.value if isinstance(kind, AnalyzerKind) else str(kind)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO analyzer_runs (
                    id, kind, project_path, conversation_id, trigger_source, label,
                    status, last_step_index, started_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, -1, ?, ?)
                """,
                (
                    run_id,
                    kind_val,
                    project_path,
                    conversation_id,
                    trigger_source,
                    label,
                    AnalyzerRunStatus.RUNNING.value,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM analyzer_runs WHERE id = ?", (run_id,)).fetchone()
            return self._row_to_analyzer_run(row)

    def update_analyzer_run(
        self,
        run_id: str,
        *,
        status: Optional[AnalyzerRunStatus] = None,
        last_step_index: Optional[int] = None,
        completed_at: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Optional[AnalyzerRun]:
        updates: List[str] = ["updated_at = ?"]
        params: List[object] = [models.utc_now_iso()]
        if status is not None:
            updates.append("status = ?")
            params.append(status.value if isinstance(status, AnalyzerRunStatus) else str(status))
        if last_step_index is not None:
            updates.append("last_step_index = ?")
            params.append(int(last_step_index))
        if completed_at is not None:
            updates.append("completed_at = ?")
            params.append(completed_at)
        if error_message is not None:
            updates.append("error_message = ?")
            params.append(error_message)
        params.append(run_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE analyzer_runs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute("SELECT * FROM analyzer_runs WHERE id = ?", (run_id,)).fetchone()
            return self._row_to_analyzer_run(row) if row else None

    def get_active_analyzer_runs(self, project_path: Optional[str] = None) -> List[AnalyzerRun]:
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    """
                    SELECT * FROM analyzer_runs
                    WHERE status = 'running' AND project_path = ?
                    ORDER BY started_at ASC
                    """,
                    (project_path,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM analyzer_runs
                    WHERE status = 'running'
                    ORDER BY started_at ASC
                    """
                ).fetchall()
            return [self._row_to_analyzer_run(r) for r in rows]

    def list_analyzer_runs(self, project_path: Optional[str] = None, limit: int = 25) -> List[AnalyzerRun]:
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    """
                    SELECT * FROM analyzer_runs
                    WHERE project_path = ?
                    ORDER BY started_at DESC
                    LIMIT ?
                    """,
                    (project_path, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM analyzer_runs
                    ORDER BY started_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [self._row_to_analyzer_run(r) for r in rows]

    def pick_ready_issues(self, project_path: str, limit: int = 1) -> List[Issue]:
        """Selects up to `limit` highest-priority unblocked auto-queue-eligible 'ready' issues for a project."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM issues
                WHERE project_path = ?
                  AND status = 'ready'
                  AND auto_queue_eligible = 1
                  AND {UNBLOCKED_SQL}
                ORDER BY priority_rank ASC, created_at ASC
                LIMIT ?
                """,
                (project_path, max(1, limit)),
            ).fetchall()
            return self._hydrate_dependencies(conn, [self._row_to_issue(r) for r in rows])

    def pick_next_ready_issue(self, project_path: str) -> Optional[Issue]:
        """Selects the highest-leverage unblocked auto-queue-eligible 'ready' issue for a project."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM issues
                WHERE project_path = ?
                  AND status = 'ready'
                  AND auto_queue_eligible = 1
                  AND {UNBLOCKED_SQL}
                ORDER BY priority_rank ASC, created_at ASC
                """,
                (project_path,),
            ).fetchall()
            if not rows:
                return None
            hydrated = self._hydrate_dependencies(conn, [self._row_to_issue(r) for r in rows])
            hydrated.sort(key=self._candidate_sort_key)
            return hydrated[0]

    def get_status_counts(self, project_path: Optional[str] = None) -> Dict[str, int]:
        counts = {s.value: 0 for s in IssueStatus}
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM issues WHERE project_path = ? GROUP BY status",
                    (project_path,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM issues GROUP BY status"
                ).fetchall()
            for r in rows:
                counts[r["status"]] = int(r["cnt"])
        return counts

    def list_known_issue_projects(self) -> List[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT project_path FROM issues WHERE project_path != '' ORDER BY project_path ASC"
            ).fetchall()
            return [str(r["project_path"]) for r in rows]

    # -------------------------------------------------------------------------
    # Archify Diagram Lifecycle Persistence
    # -------------------------------------------------------------------------

    def update_diagram_state(
        self,
        issue_id: str,
        *,
        status: DiagramStatus,
        diagram_type: Optional[str] = None,
        diagram_path: Optional[str] = None,
        conversation_id: Optional[str] = None,
        error: Optional[str] = None,
        clear_error: bool = False,
        event_type: Optional[str] = None,
        event_message: Optional[str] = None,
    ) -> Optional[Issue]:
        """Atomically updates an issue's Archify diagram metadata and optionally logs an audit event."""
        now = utc_now_iso()
        updates: Dict[str, object] = {
            "diagram_status": status.value,
            "diagram_updated_at": now,
            "updated_at": now,
        }
        if diagram_type is not None:
            updates["diagram_type"] = diagram_type.strip() or None
        if diagram_path is not None:
            updates["diagram_path"] = diagram_path.strip() or None
        if conversation_id is not None:
            updates["diagram_conversation_id"] = conversation_id.strip() or None
        if clear_error:
            updates["diagram_error"] = None
        elif error is not None:
            updates["diagram_error"] = error[:500]

        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        params = list(updates.values()) + [issue_id]
        with self._connect() as conn:
            cur = conn.execute(f"UPDATE issues SET {set_clause} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            if event_type and event_message:
                conn.execute(
                    """
                    INSERT INTO issue_events (issue_id, event_type, message, conversation_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (issue_id, event_type, event_message, conversation_id, now),
                )
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            return self._row_to_issue(row) if row else None

    def list_pending_diagram_issues(
        self, project_path: Optional[str] = None, limit: int = 10
    ) -> List[Issue]:
        """Returns oldest issues waiting for Archify diagram generation."""
        with self._connect() as conn:
            if project_path:
                rows = conn.execute(
                    """
                    SELECT * FROM issues
                    WHERE diagram_status = 'pending' AND project_path = ?
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (project_path, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM issues
                    WHERE diagram_status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [self._row_to_issue(r) for r in rows]

    def list_generating_diagram_issues(self) -> List[Issue]:
        """Returns all issues currently generating an Archify diagram."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM issues
                WHERE diagram_status = 'generating'
                ORDER BY diagram_updated_at ASC, created_at ASC
                """
            ).fetchall()
            return [self._row_to_issue(r) for r in rows]

    def count_generating_diagrams(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM issues WHERE diagram_status = 'generating'"
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # -------------------------------------------------------------------------
    # Real-Time Token Usage Persistence & Queries
    # -------------------------------------------------------------------------

    _CONV_TOKENS_SCALAR_COLS = (
        "issue_id, conversation_id, role, agent_name, parent_conversation_id, "
        "model, input_tokens, cache_read_tokens, output_tokens, total_tokens, "
        "step_count, file_mtime, file_size, updated_at"
    )

    _CONV_TOKENS_SELECT_SQL = f"""
        SELECT {_CONV_TOKENS_SCALAR_COLS} FROM issue_conversation_tokens
        WHERE issue_id = ?
        ORDER BY
            CASE role
                WHEN 'main' THEN 0
                WHEN 'diagram' THEN 1
                WHEN 'swarm_worker' THEN 2
                ELSE 3
            END ASC,
            total_tokens DESC,
            conversation_id ASC
    """

    _CONV_TOKENS_SELECT_WITH_ANALYTICS_SQL = f"""
        SELECT {_CONV_TOKENS_SCALAR_COLS}, analytics_json FROM issue_conversation_tokens
        WHERE issue_id = ?
        ORDER BY
            CASE role
                WHEN 'main' THEN 0
                WHEN 'diagram' THEN 1
                WHEN 'swarm_worker' THEN 2
                ELSE 3
            END ASC,
            total_tokens DESC,
            conversation_id ASC
    """

    def get_issue_conversation_tokens(
        self, issue_id: str, *, include_analytics: bool = False
    ) -> List[ConversationTokenRecord]:
        """Returns all per-conversation token attribution records for an issue."""
        sql = (
            self._CONV_TOKENS_SELECT_WITH_ANALYTICS_SQL
            if include_analytics
            else self._CONV_TOKENS_SELECT_SQL
        )
        with self._connect() as conn:
            rows = conn.execute(sql, (issue_id,)).fetchall()
            return [self._row_to_conversation_token(r) for r in rows]

    def upsert_issue_conversation_tokens(self, records: List[ConversationTokenRecord]) -> None:
        """Inserts or updates per-conversation token records keyed by (issue_id, conversation_id)."""
        if not records:
            return
        params = [
            (
                rec.issue_id,
                rec.conversation_id,
                rec.role.value,
                rec.agent_name,
                rec.parent_conversation_id,
                rec.model,
                rec.input_tokens,
                rec.cache_read_tokens,
                rec.output_tokens,
                rec.total_tokens,
                rec.step_count,
                rec.file_mtime,
                rec.file_size,
                rec.updated_at or utc_now_iso(),
                rec.analytics_json,
            )
            for rec in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO issue_conversation_tokens (
                    issue_id, conversation_id, role, agent_name, parent_conversation_id,
                    model, input_tokens, cache_read_tokens, output_tokens, total_tokens,
                    step_count, file_mtime, file_size, updated_at, analytics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(issue_id, conversation_id) DO UPDATE SET
                    role = excluded.role,
                    agent_name = excluded.agent_name,
                    parent_conversation_id = excluded.parent_conversation_id,
                    model = excluded.model,
                    input_tokens = excluded.input_tokens,
                    cache_read_tokens = excluded.cache_read_tokens,
                    output_tokens = excluded.output_tokens,
                    total_tokens = excluded.total_tokens,
                    step_count = excluded.step_count,
                    file_mtime = excluded.file_mtime,
                    file_size = excluded.file_size,
                    updated_at = excluded.updated_at,
                    analytics_json = COALESCE(excluded.analytics_json, issue_conversation_tokens.analytics_json)
                """,
                params,
            )

    def update_issue_token_totals(self, issue_id: str, usage: IssueTokenUsage) -> Optional[Issue]:
        """Persists aggregated token counters on an issue row without mutating updated_at."""
        synced_at = usage.last_synced_at or utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE issues
                SET input_tokens = ?,
                    cache_read_tokens = ?,
                    output_tokens = ?,
                    total_tokens = ?,
                    token_conversation_count = ?,
                    token_subagent_count = ?,
                    token_step_count = ?,
                    tokens_updated_at = ?
                WHERE id = ?
                """,
                (
                    usage.input_tokens,
                    usage.cache_read_tokens,
                    usage.output_tokens,
                    usage.total_tokens,
                    usage.conversation_count,
                    usage.subagent_count,
                    usage.step_count,
                    synced_at,
                    issue_id,
                ),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            return self._hydrate_one(conn, self._row_to_issue(row) if row else None)

    def get_issue_token_breakdown(self, issue_id: str) -> Optional[IssueTokenBreakdownResponse]:
        """Returns an issue's aggregated token summary and per-conversation attribution records."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            if row is None:
                return None
            issue = self._row_to_issue(row)
            conv_rows = conn.execute(self._CONV_TOKENS_SELECT_SQL, (issue_id,)).fetchall()
            conversations = [self._row_to_conversation_token(r) for r in conv_rows]
            return IssueTokenBreakdownResponse(
                issue_id=issue.id,
                token_usage=issue.token_usage,
                conversations=conversations,
            )

    def list_live_issue_tokens(
        self,
        project_path: Optional[str] = None,
        include_all_projects: bool = False,
        include_recent_seconds: int = 15,
    ) -> LiveIssueTokensResponse:
        """Returns token snapshots for active issues and issues synced within include_recent_seconds."""
        now_dt = datetime.now(timezone.utc)
        recent_secs = max(0, int(include_recent_seconds))
        cutoff_dt = now_dt - timedelta(seconds=recent_secs)

        clauses: List[str] = [
            "(status IN ('planning', 'implementing') OR diagram_status = 'generating' OR tokens_updated_at IS NOT NULL)"
        ]
        params: List[object] = []
        if not include_all_projects and project_path:
            clauses.append("project_path = ?")
            params.append(project_path)

        where_sql = f"WHERE {' AND '.join(clauses)}"
        items: List[LiveIssueTokensItem] = []
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM issues
                {where_sql}
                ORDER BY priority_rank ASC, updated_at DESC
                """,
                params,
            ).fetchall()

        for row in rows:
            issue = self._row_to_issue(row)
            is_recent = False
            if recent_secs > 0 and issue.token_usage.last_synced_at:
                synced_dt = self._parse_iso_utc(issue.token_usage.last_synced_at)
                is_recent = synced_dt is not None and synced_dt >= cutoff_dt
            if issue.token_usage.is_live or is_recent:
                items.append(
                    LiveIssueTokensItem(
                        issue_id=issue.id,
                        status=issue.status,
                        diagram_status=issue.diagram_status,
                        token_usage=issue.token_usage,
                    )
                )

        return LiveIssueTokensResponse(items=items, synced_at=now_dt.isoformat())

    def list_issue_run_conversation_ids(self, issue_id: str) -> List[str]:
        """Returns distinct non-empty conversation IDs from workflow_runs for an issue."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT conversation_id
                FROM workflow_runs
                WHERE issue_id = ?
                  AND conversation_id IS NOT NULL
                  AND TRIM(conversation_id) != ''
                ORDER BY started_at ASC, id ASC
                """,
                (issue_id,),
            ).fetchall()
            seen: List[str] = []
            seen_set: Set[str] = set()
            for r in rows:
                cid = str(r["conversation_id"]).strip()
                if cid and cid not in seen_set:
                    seen_set.add(cid)
                    seen.append(cid)
            return seen

    def list_issue_event_conversation_ids(self, issue_id: str) -> List[str]:
        """Returns distinct non-empty conversation IDs recorded in issue_events (preserves Stage 0/1 conversations across fresh Stage 2 splits)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT conversation_id
                FROM issue_events
                WHERE issue_id = ?
                  AND conversation_id IS NOT NULL
                  AND TRIM(conversation_id) != ''
                ORDER BY id ASC
                """,
                (issue_id,),
            ).fetchall()
            seen: List[str] = []
            seen_set: Set[str] = set()
            for r in rows:
                cid = str(r["conversation_id"]).strip()
                if cid and cid not in seen_set:
                    seen_set.add(cid)
                    seen.append(cid)
            return seen

    def list_issue_conversation_stages(self, issue_id: str) -> Dict[str, str]:
        """
        Returns a mapping of `conversation_id -> initial RunStage` for an issue
        from `issue_events` and `workflow_runs`, enabling accurate default phase
        attribution for fresh Stage 0/1/2/3 conversations and their child subagents.
        """
        stage_map: Dict[str, str] = {}
        valid_stages = {
            RunStage.VALIDATING.value,
            RunStage.NEW.value,
            RunStage.FULL_FLOW.value,
            RunStage.CLOSEOUT.value,
        }
        with self._connect() as conn:
            ev_rows = conn.execute(
                """
                SELECT conversation_id, stage
                FROM issue_events
                WHERE issue_id = ?
                  AND conversation_id IS NOT NULL
                  AND TRIM(conversation_id) != ''
                  AND stage IS NOT NULL
                  AND TRIM(stage) != ''
                ORDER BY id ASC
                """,
                (issue_id,),
            ).fetchall()
            for r in ev_rows:
                cid = str(r["conversation_id"]).strip()
                stg = str(r["stage"]).strip().lower()
                if cid and stg in valid_stages and cid not in stage_map:
                    stage_map[cid] = stg

            run_rows = conn.execute(
                """
                SELECT conversation_id, stage
                FROM workflow_runs
                WHERE issue_id = ?
                  AND conversation_id IS NOT NULL
                  AND TRIM(conversation_id) != ''
                ORDER BY started_at ASC, id ASC
                """,
                (issue_id,),
            ).fetchall()
            for r in run_rows:
                cid = str(r["conversation_id"]).strip()
                stg = str(r["stage"] or "").strip().lower()
                if cid and stg in valid_stages and cid not in stage_map:
                    stage_map[cid] = stg

        return stage_map
