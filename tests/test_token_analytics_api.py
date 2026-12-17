#!/usr/bin/env python3
"""FastAPI TestClient tests for GET /issues/{issue_id}/tokens/analytics."""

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


class TestTokenAnalyticsApi(unittest.TestCase):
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
        self._orig = (
            todo_api.CONFIG_FILE,
            todo_api.STATE_FILE,
            todo_api.repo,
            todo_api.orchestrator,
        )
        todo_api.CONFIG_FILE = self.cfg
        todo_api.STATE_FILE = self.root / "state.json"
        todo_api.repo = self.repo
        todo_api.orchestrator = _FakeOrch(self.brain)
        app = FastAPI()
        app.include_router(todo_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        (
            todo_api.CONFIG_FILE,
            todo_api.STATE_FILE,
            todo_api.repo,
            todo_api.orchestrator,
        ) = self._orig
        self.tmp.cleanup()

    def test_404_on_missing_issue(self) -> None:
        res = self.client.get(f"{BASE}/issues/ISS-999/tokens/analytics")
        self.assertEqual(res.status_code, 404)

    def test_empty_issue_returns_zero_analytics(self) -> None:
        iss = self.repo.create_issue(
            models.IssueCreateRequest(title="Empty issue", project_path=str(self.project))
        )
        res = self.client.get(f"{BASE}/issues/{iss.id}/tokens/analytics")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["issue_id"], iss.id)
        self.assertEqual(body["steps"], [])
        self.assertEqual(body["tools"], [])
        self.assertEqual(body["bottleneck"]["peak_context_tokens"], 0)

    def test_analytics_endpoint_returns_steps_phases_tools_and_filter(self) -> None:
        cid = "api-conv-1"
        log_path = self.brain / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "source": "USER_EXPLICIT",
                            "type": "USER_INPUT",
                            "step_index": 0,
                            "created_at": "2026-12-10T10:00:00Z",
                            "content": "/new Implement charts",
                        }
                    ),
                    json.dumps(
                        {
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "step_index": 1,
                            "created_at": "2026-12-10T10:00:02Z",
                            "input_tokens": 900,
                            "cache_read_tokens": 300,
                            "output_tokens": 90,
                            "tool_calls": [{"name": "read_file", "args": {"Path": "x.py"}}],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Active issue",
                status=models.IssueStatus.IMPLEMENTING,
                project_path=str(self.project),
            )
        )
        self.repo.set_issue_runtime_fields(iss.id, conversation_id=cid)

        res = self.client.get(f"{BASE}/issues/{iss.id}/tokens/analytics")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["steps"]), 1)
        self.assertEqual(body["steps"][0]["phase"], "planning")
        self.assertEqual(body["tools"][0]["tool_name"], "read_file")
        self.assertEqual(body["bottleneck"]["top_phase"], "planning")
        self.assertEqual(body["bottleneck"]["peak_context_tokens"], 1200)

        # Filtering to non-existent conversation returns empty steps
        res_filtered = self.client.get(
            f"{BASE}/issues/{iss.id}/tokens/analytics?conversation_id=other"
        )
        self.assertEqual(res_filtered.status_code, 200)
        self.assertEqual(res_filtered.json()["steps"], [])
