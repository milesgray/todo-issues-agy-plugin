#!/usr/bin/env python3
"""Unit tests for analytics_json column migration and persistence in IssueRepository."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from todo_issues_core import models  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402


def test_legacy_db_migrates_analytics_json_column(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_issues.db"
    # Bootstrap a valid DB, then replace issue_conversation_tokens with legacy schema lacking analytics_json
    IssueRepository(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            DROP TABLE issue_conversation_tokens;
            CREATE TABLE issue_conversation_tokens (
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
                PRIMARY KEY (issue_id, conversation_id)
            );
            """
        )

    repo = IssueRepository(db_path)
    with repo._connect() as conn:
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(issue_conversation_tokens)").fetchall()
        }
    assert "analytics_json" in cols


def test_analytics_json_round_trip_and_scalar_exclusion(tmp_path: Path) -> None:
    db_path = tmp_path / "issues.db"
    repo = IssueRepository(db_path)
    issue = repo.create_issue(models.IssueCreateRequest(title="Analytics storage test"))

    sample_analytics = models.ConversationAnalytics(
        conversation_id="conv-main-1",
        role=models.ConversationTokenRole.MAIN,
        steps=[
            models.TokenStepTelemetry(
                step_index=1,
                conversation_id="conv-main-1",
                phase=models.WorkflowPhase.PLANNING,
                input_tokens=1000,
                cache_read_tokens=500,
                output_tokens=120,
                total_tokens=1620,
                cumulative_tokens=1620,
                context_tokens=1500,
                tools=["read_file"],
            )
        ],
        total_input_tokens=1000,
        total_cache_read_tokens=500,
        total_output_tokens=120,
        total_tokens=1620,
    )
    payload_str = sample_analytics.model_dump_json()

    rec = models.ConversationTokenRecord(
        issue_id=issue.id,
        conversation_id="conv-main-1",
        role=models.ConversationTokenRole.MAIN,
        input_tokens=1000,
        cache_read_tokens=500,
        output_tokens=120,
        total_tokens=1620,
        step_count=1,
        analytics_json=payload_str,
    )
    repo.upsert_issue_conversation_tokens([rec])

    # Default query excludes analytics_json blob for hot paths
    scalar_recs = repo.get_issue_conversation_tokens(issue.id)
    assert len(scalar_recs) == 1
    assert scalar_recs[0].analytics_json is None

    # include_analytics=True hydrates analytics_json
    full_recs = repo.get_issue_conversation_tokens(issue.id, include_analytics=True)
    assert len(full_recs) == 1
    assert full_recs[0].analytics_json is not None
    parsed = models.ConversationAnalytics.model_validate_json(full_recs[0].analytics_json)
    assert parsed.total_tokens == 1620
    assert parsed.steps[0].phase == models.WorkflowPhase.PLANNING
    assert parsed.steps[0].tools == ["read_file"]

    # model_dump() never leaks analytics_json
    dumped = json.loads(full_recs[0].model_dump_json())
    assert "analytics_json" not in dumped
