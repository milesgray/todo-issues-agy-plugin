#!/usr/bin/env python3
"""FastAPI TestClient tests for token hydration and /tokens endpoints."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import api as todo_api  # noqa: E402
from sidecar import models  # noqa: E402
from todo_issues_core import save_sidecar_config  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402

BASE = "/api/plugins/todo-issues"


class _FakeOrch:
    def __init__(self, brain: Path) -> None:
        self._brain_dirs = [brain]


class TestTokenApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.brain = self.root / "brain"
        self.brain.mkdir()
        self.project = self.root / "proj"
        self.project.mkdir()
        self.cfg = self.root / "config.json"
        save_sidecar_config(
            models.SidecarConfig(enabled=True, active_project=str(self.project)), self.cfg
        )
        self.repo = IssueRepository(self.root / "issues.db")
        self._orig = (todo_api.CONFIG_FILE, todo_api.STATE_FILE, todo_api.repo, todo_api.orchestrator)
        todo_api.CONFIG_FILE = self.cfg
        todo_api.STATE_FILE = self.root / "state.json"
        todo_api.repo = self.repo
        todo_api.orchestrator = _FakeOrch(self.brain)
        app = FastAPI()
        app.include_router(todo_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        (todo_api.CONFIG_FILE, todo_api.STATE_FILE, todo_api.repo, todo_api.orchestrator) = self._orig
        self.tmp.cleanup()

    def _issue(self, status: models.IssueStatus, conv: str | None = None) -> models.Issue:
        iss = self.repo.create_issue(
            models.IssueCreateRequest(title="t", project_path=str(self.project))
        )
        if status != models.IssueStatus.BACKLOG:
            self.repo.update_issue(iss.id, models.IssueUpdateRequest(status=status))
        if conv:
            self.repo.set_issue_runtime_fields(iss.id, conversation_id=conv)
            log = self.brain / conv / ".system_generated" / "logs" / "transcript_full.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps({"type": "noop"}) + "\n", encoding="utf-8")
        return self.repo.get_issue(iss.id)

    def test_tokens_404(self) -> None:
        self.assertEqual(self.client.get(f"{BASE}/issues/NOPE/tokens").status_code, 404)

    def test_tokens_breakdown_and_never_synced_sync(self) -> None:
        iss = self._issue(models.IssueStatus.DONE, conv="conv-1")
        self.assertIsNone(iss.token_usage.last_synced_at)
        r = self.client.get(f"{BASE}/issues/{iss.id}/tokens")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["issue_id"], iss.id)
        self.assertIsNotNone(body["token_usage"]["last_synced_at"])

    def test_no_conversation_skipped(self) -> None:
        iss = self._issue(models.IssueStatus.DONE)
        r = self.client.get(f"{BASE}/issues/{iss.id}/tokens")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["token_usage"]["last_synced_at"])

    def test_list_does_not_sync_inactive(self) -> None:
        iss = self._issue(models.IssueStatus.DONE, conv="conv-2")
        r = self.client.get(f"{BASE}/issues")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(self.repo.get_issue(iss.id).token_usage.last_synced_at)

    def test_list_syncs_active_and_live(self) -> None:
        iss = self._issue(models.IssueStatus.IMPLEMENTING, conv="conv-3")
        r = self.client.get(f"{BASE}/issues")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(self.repo.get_issue(iss.id).token_usage.last_synced_at)
        live = self.client.get(f"{BASE}/tokens/live")
        self.assertEqual(live.status_code, 200)
        self.assertIn(iss.id, [i["issue_id"] for i in live.json()["items"]])

    def test_board_ok(self) -> None:
        self._issue(models.IssueStatus.IMPLEMENTING, conv="conv-4")
        self.assertEqual(self.client.get(f"{BASE}/issues/board").status_code, 200)


if __name__ == "__main__":
    unittest.main()
