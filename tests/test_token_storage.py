#!/usr/bin/env python3
"""Unit tests for token-tracking SQLite persistence and queries in storage.py."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from todo_issues_core import models  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402


class TestTokenStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.db_path = self.root / "issues.db"
        self.repo = IssueRepository(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_legacy_db_migration_adds_token_columns_and_table(self) -> None:
        legacy_db = self.root / "legacy_issues.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta (key, value) VALUES ('next_issue_seq', '2');
            CREATE TABLE issues (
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
                conversation_id TEXT,
                branch_name TEXT,
                current_stage TEXT,
                last_error TEXT,
                run_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT
            );
            INSERT INTO issues (id, title, created_at, updated_at)
            VALUES ('ISS-001', 'Legacy issue', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            """
        )
        conn.commit()
        conn.close()

        migrated_repo = IssueRepository(legacy_db)

        with sqlite3.connect(str(legacy_db)) as check_conn:
            cols = {
                r[1]
                for r in check_conn.execute("PRAGMA table_info(issues)").fetchall()
            }
            for expected_col in (
                "input_tokens",
                "cache_read_tokens",
                "output_tokens",
                "total_tokens",
                "token_conversation_count",
                "token_subagent_count",
                "token_step_count",
                "tokens_updated_at",
            ):
                self.assertIn(expected_col, cols)

            tables = {
                r[0]
                for r in check_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertIn("issue_conversation_tokens", tables)

            indexes = {
                r[0]
                for r in check_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            self.assertIn("idx_conv_tokens_issue", indexes)

        legacy = migrated_repo.get_issue("ISS-001")
        self.assertIsNotNone(legacy)
        assert legacy is not None
        self.assertEqual(legacy.token_usage.input_tokens, 0)
        self.assertEqual(legacy.token_usage.cache_read_tokens, 0)
        self.assertEqual(legacy.token_usage.output_tokens, 0)
        self.assertEqual(legacy.token_usage.total_tokens, 0)
        self.assertEqual(legacy.token_usage.non_cached_tokens, 0)
        self.assertEqual(legacy.token_usage.conversation_count, 0)
        self.assertEqual(legacy.token_usage.subagent_count, 0)
        self.assertEqual(legacy.token_usage.step_count, 0)
        self.assertIsNone(legacy.token_usage.last_synced_at)
        self.assertFalse(legacy.token_usage.is_live)

    def test_row_to_issue_hydrates_token_usage_and_is_live(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Hydration check",
                status=models.IssueStatus.READY,
                project_path="/tmp/proj-a",
            )
        )
        synced_at = "2026-12-08T01:00:00+00:00"
        self.repo.update_issue_token_totals(
            issue.id,
            models.IssueTokenUsage(
                input_tokens=1200,
                cache_read_tokens=500,
                output_tokens=300,
                total_tokens=2000,
                non_cached_tokens=1500,
                conversation_count=3,
                subagent_count=2,
                step_count=11,
                last_synced_at=synced_at,
            ),
        )

        # Ready issue with diagram_status='none' -> is_live=False
        loaded = self.repo.get_issue(issue.id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.token_usage.input_tokens, 1200)
        self.assertEqual(loaded.token_usage.cache_read_tokens, 500)
        self.assertEqual(loaded.token_usage.output_tokens, 300)
        self.assertEqual(loaded.token_usage.total_tokens, 2000)
        self.assertEqual(loaded.token_usage.non_cached_tokens, 1500)
        self.assertEqual(loaded.token_usage.conversation_count, 3)
        self.assertEqual(loaded.token_usage.subagent_count, 2)
        self.assertEqual(loaded.token_usage.step_count, 11)
        self.assertEqual(loaded.token_usage.last_synced_at, synced_at)
        self.assertFalse(loaded.token_usage.is_live)

        # Status planning -> is_live=True
        self.repo.set_issue_runtime_fields(issue.id, status=models.IssueStatus.PLANNING)
        planning_issue = self.repo.get_issue(issue.id)
        assert planning_issue is not None
        self.assertTrue(planning_issue.token_usage.is_live)

        # Status implementing -> is_live=True
        self.repo.set_issue_runtime_fields(issue.id, status=models.IssueStatus.IMPLEMENTING)
        impl_issue = self.repo.get_issue(issue.id)
        assert impl_issue is not None
        self.assertTrue(impl_issue.token_usage.is_live)

        # Status done + diagram_status='generating' -> is_live=True
        self.repo.set_issue_runtime_fields(issue.id, status=models.IssueStatus.DONE)
        self.repo.update_diagram_state(issue.id, status=models.DiagramStatus.GENERATING)
        diag_issue = self.repo.get_issue(issue.id)
        assert diag_issue is not None
        self.assertTrue(diag_issue.token_usage.is_live)

    def test_row_to_issue_handles_missing_token_columns(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Partial row test",
                status=models.IssueStatus.READY,
                project_path="/tmp/proj-a",
            )
        )
        with self.repo._connect() as conn:
            partial_row = conn.execute(
                """
                SELECT id, title, description, acceptance_criteria_json, status,
                       priority, labels_json, project_path, model_tier, stop_phase,
                       auto_queue_eligible, conversation_id, branch_name, current_stage,
                       last_error, run_count, created_at, updated_at, started_at, completed_at
                FROM issues
                WHERE id = ?
                """,
                (issue.id,),
            ).fetchone()
        hydrated = self.repo._row_to_issue(partial_row)
        self.assertEqual(hydrated.id, issue.id)
        self.assertEqual(hydrated.token_usage.total_tokens, 0)
        self.assertEqual(hydrated.token_usage.non_cached_tokens, 0)
        self.assertFalse(hydrated.token_usage.is_live)

    def test_upsert_and_get_issue_conversation_tokens(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(title="Conversation records", project_path="/tmp/proj-a")
        )
        # Empty list should be a safe no-op
        self.repo.upsert_issue_conversation_tokens([])
        self.assertEqual(self.repo.get_issue_conversation_tokens(issue.id), [])

        rec_main = models.ConversationTokenRecord(
            issue_id=issue.id,
            conversation_id="conv-main",
            role=models.ConversationTokenRole.MAIN,
            agent_name="coordinator",
            model="gemini-2.5-pro",
            input_tokens=400,
            cache_read_tokens=100,
            output_tokens=80,
            total_tokens=580,
            step_count=3,
            file_mtime=1700000000.5,
            file_size=1024,
            updated_at="2026-12-08T01:00:00+00:00",
        )
        rec_sub = models.ConversationTokenRecord(
            issue_id=issue.id,
            conversation_id="conv-worker-1",
            role=models.ConversationTokenRole.SWARM_WORKER,
            agent_name="worker-t2",
            parent_conversation_id="conv-main",
            model="gemini-2.5-flash",
            input_tokens=900,
            cache_read_tokens=200,
            output_tokens=150,
            total_tokens=1250,
            step_count=5,
            file_mtime=1700000010.0,
            file_size=2048,
            updated_at="2026-12-08T01:00:10+00:00",
        )
        self.repo.upsert_issue_conversation_tokens([rec_sub, rec_main])

        records = self.repo.get_issue_conversation_tokens(issue.id)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].conversation_id, "conv-main")
        self.assertEqual(records[1].conversation_id, "conv-worker-1")
        self.assertEqual(records[1].parent_conversation_id, "conv-main")

        # Upsert updates existing (issue_id, conversation_id) in place
        updated_sub = rec_sub.model_copy(
            update={
                "input_tokens": 1100,
                "output_tokens": 250,
                "total_tokens": 1550,
                "step_count": 7,
                "file_size": 4096,
            }
        )
        self.repo.upsert_issue_conversation_tokens([updated_sub])
        after = self.repo.get_issue_conversation_tokens(issue.id)
        self.assertEqual(len(after), 2)
        by_cid = {r.conversation_id: r for r in after}
        self.assertEqual(by_cid["conv-worker-1"].total_tokens, 1550)
        self.assertEqual(by_cid["conv-worker-1"].step_count, 7)
        self.assertEqual(by_cid["conv-worker-1"].file_size, 4096)

    def test_update_issue_token_totals_preserves_updated_at(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(title="Totals test", project_path="/tmp/proj-a")
        )
        original_updated_at = issue.updated_at

        missing = self.repo.update_issue_token_totals(
            "ISS-999",
            models.IssueTokenUsage(input_tokens=10, total_tokens=10),
        )
        self.assertIsNone(missing)

        synced_at = "2026-12-08T01:05:00+00:00"
        updated = self.repo.update_issue_token_totals(
            issue.id,
            models.IssueTokenUsage(
                input_tokens=1500,
                cache_read_tokens=300,
                output_tokens=250,
                total_tokens=2050,
                non_cached_tokens=1750,
                conversation_count=2,
                subagent_count=1,
                step_count=9,
                last_synced_at=synced_at,
            ),
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated.updated_at, original_updated_at)
        self.assertEqual(updated.token_usage.input_tokens, 1500)
        self.assertEqual(updated.token_usage.cache_read_tokens, 300)
        self.assertEqual(updated.token_usage.output_tokens, 250)
        self.assertEqual(updated.token_usage.total_tokens, 2050)
        self.assertEqual(updated.token_usage.non_cached_tokens, 1750)
        self.assertEqual(updated.token_usage.conversation_count, 2)
        self.assertEqual(updated.token_usage.subagent_count, 1)
        self.assertEqual(updated.token_usage.step_count, 9)
        self.assertEqual(updated.token_usage.last_synced_at, synced_at)

    def test_get_issue_token_breakdown(self) -> None:
        self.assertIsNone(self.repo.get_issue_token_breakdown("ISS-404"))

        issue = self.repo.create_issue(
            models.IssueCreateRequest(title="Breakdown test", project_path="/tmp/proj-a")
        )
        self.repo.upsert_issue_conversation_tokens(
            [
                models.ConversationTokenRecord(
                    issue_id=issue.id,
                    conversation_id="conv-main",
                    role=models.ConversationTokenRole.MAIN,
                    input_tokens=500,
                    output_tokens=100,
                    total_tokens=600,
                    step_count=2,
                ),
                models.ConversationTokenRecord(
                    issue_id=issue.id,
                    conversation_id="conv-diag",
                    role=models.ConversationTokenRole.DIAGRAM,
                    input_tokens=200,
                    output_tokens=50,
                    total_tokens=250,
                    step_count=1,
                ),
            ]
        )
        self.repo.update_issue_token_totals(
            issue.id,
            models.IssueTokenUsage(
                input_tokens=700,
                output_tokens=150,
                total_tokens=850,
                conversation_count=2,
                subagent_count=0,
                step_count=3,
                last_synced_at="2026-12-08T01:10:00+00:00",
            ),
        )

        breakdown = self.repo.get_issue_token_breakdown(issue.id)
        self.assertIsNotNone(breakdown)
        assert breakdown is not None
        self.assertEqual(breakdown.issue_id, issue.id)
        self.assertEqual(breakdown.token_usage.total_tokens, 850)
        self.assertEqual(breakdown.token_usage.non_cached_tokens, 850)
        self.assertEqual(len(breakdown.conversations), 2)
        self.assertEqual(breakdown.conversations[0].conversation_id, "conv-main")
        self.assertEqual(breakdown.conversations[1].role, models.ConversationTokenRole.DIAGRAM)

    def test_list_live_issue_tokens_filters_active_recent_and_project(self) -> None:
        now = datetime.now(timezone.utc)
        recent_ts = (now - timedelta(seconds=5)).isoformat()
        stale_ts = (now - timedelta(seconds=60)).isoformat()

        iss_active = self.repo.create_issue(
            models.IssueCreateRequest(title="Active implementing", project_path="/tmp/proj-a")
        )
        self.repo.set_issue_runtime_fields(iss_active.id, status=models.IssueStatus.IMPLEMENTING)

        iss_diag = self.repo.create_issue(
            models.IssueCreateRequest(title="Active diagram", project_path="/tmp/proj-a")
        )
        self.repo.update_diagram_state(iss_diag.id, status=models.DiagramStatus.GENERATING)

        iss_recent = self.repo.create_issue(
            models.IssueCreateRequest(title="Recently synced done", project_path="/tmp/proj-a")
        )
        self.repo.set_issue_runtime_fields(iss_recent.id, status=models.IssueStatus.DONE)
        self.repo.update_issue_token_totals(
            iss_recent.id,
            models.IssueTokenUsage(total_tokens=300, last_synced_at=recent_ts),
        )

        iss_stale = self.repo.create_issue(
            models.IssueCreateRequest(title="Stale done", project_path="/tmp/proj-a")
        )
        self.repo.set_issue_runtime_fields(iss_stale.id, status=models.IssueStatus.DONE)
        self.repo.update_issue_token_totals(
            iss_stale.id,
            models.IssueTokenUsage(total_tokens=400, last_synced_at=stale_ts),
        )

        iss_other_proj = self.repo.create_issue(
            models.IssueCreateRequest(title="Other project active", project_path="/tmp/proj-b")
        )
        self.repo.set_issue_runtime_fields(iss_other_proj.id, status=models.IssueStatus.PLANNING)

        res_proj_a = self.repo.list_live_issue_tokens(
            project_path="/tmp/proj-a",
            include_all_projects=False,
            include_recent_seconds=15,
        )
        ids_proj_a = {item.issue_id for item in res_proj_a.items}
        self.assertEqual(ids_proj_a, {iss_active.id, iss_diag.id, iss_recent.id})

        by_id = {item.issue_id: item for item in res_proj_a.items}
        self.assertTrue(by_id[iss_active.id].token_usage.is_live)
        self.assertTrue(by_id[iss_diag.id].token_usage.is_live)
        self.assertFalse(by_id[iss_recent.id].token_usage.is_live)

        # include_recent_seconds=0 excludes recently synced inactive issues
        res_live_only = self.repo.list_live_issue_tokens(
            project_path="/tmp/proj-a",
            include_all_projects=False,
            include_recent_seconds=0,
        )
        self.assertEqual(
            {item.issue_id for item in res_live_only.items},
            {iss_active.id, iss_diag.id},
        )

        # include_all_projects=True returns across proj-a and proj-b
        res_all = self.repo.list_live_issue_tokens(
            project_path="/tmp/proj-a",
            include_all_projects=True,
            include_recent_seconds=15,
        )
        self.assertEqual(
            {item.issue_id for item in res_all.items},
            {iss_active.id, iss_diag.id, iss_recent.id, iss_other_proj.id},
        )

    def test_list_issue_run_conversation_ids_and_cascade_delete(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(title="Cascade & runs", project_path="/tmp/proj-a")
        )
        self.repo.create_run(issue, conversation_id="conv-1")
        self.repo.create_run(issue, conversation_id="conv-1")
        self.repo.create_run(issue, conversation_id=None)
        self.repo.create_run(issue, conversation_id="   ")
        self.repo.create_run(issue, conversation_id="conv-2")

        self.assertEqual(
            self.repo.list_issue_run_conversation_ids(issue.id),
            ["conv-1", "conv-2"],
        )

        self.repo.upsert_issue_conversation_tokens(
            [
                models.ConversationTokenRecord(
                    issue_id=issue.id,
                    conversation_id="conv-1",
                    total_tokens=100,
                ),
                models.ConversationTokenRecord(
                    issue_id=issue.id,
                    conversation_id="conv-2",
                    total_tokens=200,
                ),
            ]
        )
        self.assertEqual(len(self.repo.get_issue_conversation_tokens(issue.id)), 2)

        self.assertTrue(self.repo.delete_issue(issue.id))
        self.assertEqual(self.repo.get_issue_conversation_tokens(issue.id), [])
        self.assertIsNone(self.repo.get_issue_token_breakdown(issue.id))


if __name__ == "__main__":
    unittest.main()
