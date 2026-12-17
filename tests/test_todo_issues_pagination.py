#!/usr/bin/env python3
"""
Unit and FastAPI integration tests for Todo Issues pagination (`GET /issues`,
`GET /issues/board`, and `IssueRepository` paginated query methods).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import api as todo_api  # noqa: E402
from sidecar import models  # noqa: E402
from todo_issues_core import save_sidecar_config  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402


class TestTodoIssuesPagination(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "repo_alpha"
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.other_project_dir = self.root / "repo_beta"
        self.other_project_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = self.root / "issues.db"
        self.cfg_path = self.root / "config.json"
        self.state_path = self.root / "state.json"

        save_sidecar_config(
            models.SidecarConfig(
                enabled=True,
                active_project=str(self.project_dir),
                issue_creation_enabled=True,
            ),
            self.cfg_path,
        )

        self.repo = IssueRepository(self.db_path)

        # Save original globals so tests restore cleanly
        self._orig_cfg = todo_api.CONFIG_FILE
        self._orig_state = todo_api.STATE_FILE
        self._orig_repo = todo_api.repo

        todo_api.CONFIG_FILE = self.cfg_path
        todo_api.STATE_FILE = self.state_path
        todo_api.repo = self.repo

        app = FastAPI()
        app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
        self.client = TestClient(app)

    def tearDown(self):
        todo_api.CONFIG_FILE = self._orig_cfg
        todo_api.STATE_FILE = self._orig_state
        todo_api.repo = self._orig_repo
        self.tmp_dir.cleanup()

    def _seed_issues(
        self,
        *,
        backlog: int = 0,
        ready: int = 0,
        planning: int = 0,
        implementing: int = 0,
        done: int = 0,
        failed: int = 0,
        cancelled: int = 0,
        project: str | None = None,
    ) -> list[models.Issue]:
        target = project or str(self.project_dir)
        created: list[models.Issue] = []
        plan = [
            (models.IssueStatus.BACKLOG, backlog),
            (models.IssueStatus.READY, ready),
            (models.IssueStatus.PLANNING, planning),
            (models.IssueStatus.IMPLEMENTING, implementing),
            (models.IssueStatus.DONE, done),
            (models.IssueStatus.FAILED, failed),
            (models.IssueStatus.CANCELLED, cancelled),
        ]
        for status, count in plan:
            for idx in range(count):
                iss = self.repo.create_issue(
                    models.IssueCreateRequest(
                        title=f"{status.value} task #{idx + 1}",
                        description=f"Details for {status.value} #{idx + 1}",
                        status=status,
                        priority=models.IssuePriority.MEDIUM,
                        project_path=target,
                    ),
                    default_project=target,
                )
                if status in (models.IssueStatus.PLANNING, models.IssueStatus.IMPLEMENTING):
                    iss = self.repo.update_issue(
                        iss.id, models.IssueUpdateRequest(status=status)
                    ) or iss
                created.append(iss)
        return created

    def test_repository_paginated_list_and_count(self):
        self._seed_issues(backlog=12, ready=8, done=15)
        self._seed_issues(done=4, project=str(self.other_project_dir))

        # Total for active project only
        self.assertEqual(self.repo.count_issues(project_path=str(self.project_dir)), 35)
        # Total across all projects
        self.assertEqual(self.repo.count_issues(include_all_projects=True), 39)

        page1, total1 = self.repo.list_issues_paginated(
            project_path=str(self.project_dir),
            limit=10,
            offset=0,
        )
        page2, total2 = self.repo.list_issues_paginated(
            project_path=str(self.project_dir),
            limit=10,
            offset=10,
        )
        self.assertEqual(total1, 35)
        self.assertEqual(total2, 35)
        self.assertEqual(len(page1), 10)
        self.assertEqual(len(page2), 10)
        self.assertTrue({i.id for i in page1}.isdisjoint({i.id for i in page2}))

    def test_api_issues_backward_compatible_when_limit_omitted(self):
        self._seed_issues(backlog=6, ready=5, done=7)
        res = self.client.get("/api/plugins/todo-issues/issues")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["total"], 18)
        self.assertEqual(len(body["issues"]), 18)
        self.assertIsNone(body["limit"])
        self.assertEqual(body["offset"], 0)
        self.assertFalse(body["has_more"])

    def test_api_issues_paginated_slices_and_statuses_filter(self):
        self._seed_issues(planning=3, implementing=4, done=12)

        # Multi-status filter (active column)
        res_active = self.client.get(
            "/api/plugins/todo-issues/issues",
            params={"statuses": "planning,implementing", "limit": 5, "offset": 0},
        )
        self.assertEqual(res_active.status_code, 200)
        body1 = res_active.json()
        self.assertEqual(body1["total"], 7)
        self.assertEqual(len(body1["issues"]), 5)
        self.assertTrue(body1["has_more"])
        self.assertEqual(body1["limit"], 5)
        self.assertEqual(body1["offset"], 0)

        res_active_2 = self.client.get(
            "/api/plugins/todo-issues/issues",
            params={"statuses": "planning,implementing", "limit": 5, "offset": 5},
        )
        self.assertEqual(res_active_2.status_code, 200)
        body2 = res_active_2.json()
        self.assertEqual(body2["total"], 7)
        self.assertEqual(len(body2["issues"]), 2)
        self.assertFalse(body2["has_more"])
        self.assertTrue(
            {i["id"] for i in body1["issues"]}.isdisjoint({i["id"] for i in body2["issues"]})
        )

        # Invalid status returns 400
        res_bad = self.client.get(
            "/api/plugins/todo-issues/issues",
            params={"statuses": "done,not_a_real_status"},
        )
        self.assertEqual(res_bad.status_code, 400)

    def test_api_board_endpoint_per_column_limits_and_scoped_reconciliation(self):
        self._seed_issues(
            backlog=15,
            ready=8,
            planning=2,
            implementing=2,
            done=30,
            failed=4,
            cancelled=3,
        )

        reconciled_ids: list[str] = []
        orig_reconcile = todo_api.diagram_orchestrator.reconcile_issue_diagram

        def _spy_reconcile(issue, persist=True):
            reconciled_ids.append(issue.id)
            return orig_reconcile(issue, persist=persist)

        with patch.object(
            todo_api.diagram_orchestrator,
            "reconcile_issue_diagram",
            side_effect=_spy_reconcile,
        ):
            res = self.client.get(
                "/api/plugins/todo-issues/issues/board",
                params={"page_size": 5, "done_limit": 12},
            )

        self.assertEqual(res.status_code, 200)
        data = res.json()
        cols = data["columns"]

        self.assertEqual(cols["backlog"]["total"], 15)
        self.assertEqual(len(cols["backlog"]["items"]), 5)
        self.assertTrue(cols["backlog"]["has_more"])

        self.assertEqual(cols["ready"]["total"], 8)
        self.assertEqual(len(cols["ready"]["items"]), 5)
        self.assertTrue(cols["ready"]["has_more"])

        self.assertEqual(cols["active"]["total"], 4)
        self.assertEqual(len(cols["active"]["items"]), 4)
        self.assertFalse(cols["active"]["has_more"])

        self.assertEqual(cols["done"]["total"], 30)
        self.assertEqual(len(cols["done"]["items"]), 12)
        self.assertEqual(cols["done"]["limit"], 12)
        self.assertTrue(cols["done"]["has_more"])

        self.assertEqual(cols["failed"]["total"], 7)
        self.assertEqual(len(cols["failed"]["items"]), 5)
        self.assertTrue(cols["failed"]["has_more"])

        # Total seeded = 64, but only 5 + 5 + 4 + 12 + 5 = 31 returned & reconciled!
        self.assertEqual(len(reconciled_ids), 31)

    def test_board_filters_by_search_and_priority(self):
        self._seed_issues(done=10)
        self.repo.create_issue(
            models.IssueCreateRequest(
                title="Critical memory leak fix",
                status=models.IssueStatus.DONE,
                priority=models.IssuePriority.CRITICAL,
                project_path=str(self.project_dir),
            ),
            default_project=str(self.project_dir),
        )

        res = self.client.get(
            "/api/plugins/todo-issues/issues/board",
            params={"page_size": 5, "priority": "critical", "search": "memory leak"},
        )
        self.assertEqual(res.status_code, 200)
        done_col = res.json()["columns"]["done"]
        self.assertEqual(done_col["total"], 1)
        self.assertEqual(len(done_col["items"]), 1)
        self.assertFalse(done_col["has_more"])
        self.assertEqual(done_col["items"][0]["title"], "Critical memory leak fix")

    def test_done_and_cancelled_ordered_by_date_newest_first(self):
        # Older critical issue vs newer low-priority issue: newest should be first
        old_done = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Old critical done",
                status=models.IssueStatus.DONE,
                priority=models.IssuePriority.CRITICAL,
                project_path=str(self.project_dir),
            ),
            default_project=str(self.project_dir),
        )
        new_done = self.repo.create_issue(
            models.IssueCreateRequest(
                title="New low done",
                status=models.IssueStatus.DONE,
                priority=models.IssuePriority.LOW,
                project_path=str(self.project_dir),
            ),
            default_project=str(self.project_dir),
        )
        old_cancelled = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Old critical cancelled",
                status=models.IssueStatus.CANCELLED,
                priority=models.IssuePriority.CRITICAL,
                project_path=str(self.project_dir),
            ),
            default_project=str(self.project_dir),
        )
        new_cancelled = self.repo.create_issue(
            models.IssueCreateRequest(
                title="New low cancelled",
                status=models.IssueStatus.CANCELLED,
                priority=models.IssuePriority.LOW,
                project_path=str(self.project_dir),
            ),
            default_project=str(self.project_dir),
        )

        with self.repo._connect() as conn:
            conn.execute(
                "UPDATE issues SET updated_at = ? WHERE id = ?",
                ("2026-01-01T00:00:00+00:00", old_done.id),
            )
            conn.execute(
                "UPDATE issues SET updated_at = ? WHERE id = ?",
                ("2026-01-02T00:00:00+00:00", new_done.id),
            )
            conn.execute(
                "UPDATE issues SET updated_at = ? WHERE id = ?",
                ("2026-01-01T00:00:00+00:00", old_cancelled.id),
            )
            conn.execute(
                "UPDATE issues SET updated_at = ? WHERE id = ?",
                ("2026-01-02T00:00:00+00:00", new_cancelled.id),
            )

        res = self.client.get("/api/plugins/todo-issues/issues/board", params={"page_size": 10})
        self.assertEqual(res.status_code, 200)
        cols = res.json()["columns"]
        self.assertEqual([i["id"] for i in cols["done"]["items"]], [new_done.id, old_done.id])
        self.assertEqual(
            [i["id"] for i in cols["failed"]["items"]],
            [new_cancelled.id, old_cancelled.id],
        )


if __name__ == "__main__":
    unittest.main()
