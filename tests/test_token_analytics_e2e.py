#!/usr/bin/env python3
"""End-to-end integration tests for multi-conversation token analytics and Web UI assets."""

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


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


class TestTokenAnalyticsE2E(unittest.TestCase):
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

    def test_e2e_main_subagent_swarm_and_diagram_analytics(self) -> None:
        main_cid = "e2e-main"
        sub_cid = "e2e-sub"
        swarm_cid = "e2e-swarm-1"
        diag_cid = "e2e-diag"

        _write_jsonl(
            self.brain / main_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
            [
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "step_index": 0,
                    "created_at": "2026-12-10T12:00:00Z",
                    "content": "/new Build charts",
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-10T12:00:02Z",
                    "input_tokens": 1000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                    "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "Planner"}}],
                },
                {
                    "source": "MODEL",
                    "type": "GENERIC",
                    "step_index": 2,
                    "content": f'Created the following subagent:\n{{"conversationId": "{sub_cid}"}}',
                },
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "step_index": 3,
                    "created_at": "2026-12-10T12:01:00Z",
                    "content": "/full-flow-todo",
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "step_index": 4,
                    "created_at": "2026-12-10T12:01:02Z",
                    "input_tokens": 600,
                    "cache_read_tokens": 1000,
                    "output_tokens": 80,
                    "tool_calls": [{"name": "swarm", "args": {"action": "add", "name": "worker"}}],
                },
                {
                    "source": "MODEL",
                    "type": "GENERIC",
                    "step_index": 5,
                    "content": json.dumps({"status": "added", "conversationId": swarm_cid}),
                },
            ],
        )
        _write_jsonl(
            self.brain / sub_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-10T12:00:10Z",
                    "input_tokens": 400,
                    "cache_read_tokens": 200,
                    "output_tokens": 50,
                }
            ],
        )
        _write_jsonl(
            self.brain / swarm_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-10T12:01:10Z",
                    "input_tokens": 2000,
                    "cache_read_tokens": 500,
                    "output_tokens": 300,
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "app.js"}}],
                }
            ],
        )
        _write_jsonl(
            self.brain / diag_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-10T12:02:00Z",
                    "input_tokens": 300,
                    "cache_read_tokens": 0,
                    "output_tokens": 40,
                }
            ],
        )

        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="E2E Analytics",
                status=models.IssueStatus.IMPLEMENTING,
                project_path=str(self.project),
            )
        )
        self.repo.set_issue_runtime_fields(iss.id, conversation_id=main_cid)
        self.repo.update_diagram_state(
            iss.id,
            status=models.DiagramStatus.READY,
            conversation_id=diag_cid,
        )

        res = self.client.get(f"{BASE}/issues/{iss.id}/tokens/analytics")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["conversations"]), 4)
        self.assertEqual(len(body["steps"]), 5)
        self.assertEqual(body["token_usage"]["total_tokens"], 6570)
        self.assertEqual(body["bottleneck"]["top_conversation_id"], swarm_cid)

        phases = {p["phase"] for p in body["phases"]}
        self.assertIn("planning", phases)
        self.assertIn("implementing", phases)
        self.assertIn("diagram", phases)

    def test_web_sources_wire_token_charts(self) -> None:
        src = PLUGIN_DIR / "web" / "src" / "components" / "tokens"
        breakdown = (src / "TokenBreakdown.jsx").read_text(encoding="utf-8")
        charts = (src / "TokenCharts.jsx").read_text(encoding="utf-8")

        self.assertIn("TokenCharts.jsx", breakdown)
        self.assertIn("/tokens", breakdown)
        for name in (
            "BottleneckSummary",
            "StepStackedBarChart",
            "MultiAgentTimelineChart",
            "AgentBreakdownChart",
            "ToolCostChart",
            "OutputDriversChart",
        ):
            self.assertIn(f"export function {name}(", charts)

    def test_phase_labels_use_pipeline_stages(self) -> None:
        charts = (
            PLUGIN_DIR / "web" / "src" / "components" / "tokens" / "TokenCharts.jsx"
        ).read_text(encoding="utf-8")
        self.assertIn("'Stage 0: Validity'", charts)
        self.assertIn("'Stage 1: /new'", charts)
        self.assertIn("'Stage 2: /full-flow'", charts)
