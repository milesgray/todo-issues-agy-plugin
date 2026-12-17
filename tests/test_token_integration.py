#!/usr/bin/env python3
"""End-to-end integration tests for real-time per-issue token tracking."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import api as todo_api  # noqa: E402
from sidecar import models  # noqa: E402
from sidecar.daemon import TodoIssuesDaemon  # noqa: E402
from todo_issues_core import save_sidecar_config  # noqa: E402
from todo_issues_core.diagram_orchestrator import DiagramOrchestrator  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.tokens import parse_transcript_token_usage  # noqa: E402
from todo_issues_core.workflow import CommandResult, WorkflowOrchestrator  # noqa: E402

BASE = "/api/plugins/todo-issues"


def _write_jsonl(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(e) for e in entries) + "\n",
        encoding="utf-8",
    )


def _transcript_path(brain_dir: Path, cid: str) -> Path:
    return brain_dir / cid / ".system_generated" / "logs" / "transcript_full.jsonl"


def _noop_runner(cmd: list[str], cwd: str | None, timeout: int) -> CommandResult:
    return CommandResult(returncode=0, stdout="")


class TestTokenIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True, exist_ok=True)
        self.project_dir = self.root / "repo"
        self.project_dir.mkdir(parents=True, exist_ok=True)

        self.cfg_file = self.root / "config.json"
        self.state_file = self.root / "state.json"
        save_sidecar_config(
            models.SidecarConfig(
                enabled=True,
                active_project=str(self.project_dir),
                auto_queue_enabled=False,
                post_pr_hooks_enabled=False,
                spec_watch_enabled=False,
                autonomous_mode_enabled=False,
            ),
            self.cfg_file,
        )

        self.repo = IssueRepository(self.root / "issues.db")
        self.wf = WorkflowOrchestrator(
            self.repo,
            command_runner=_noop_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            use_worktrees=False,
        )
        self.diag = DiagramOrchestrator(
            self.repo,
            workflow_orchestrator=self.wf,
            diagrams_dir=self.root / "diagrams",
            command_runner=_noop_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
        )
        self.daemon = TodoIssuesDaemon(
            repo=self.repo,
            orchestrator=self.wf,
            diagram_orchestrator=self.diag,
            config_path=self.cfg_file,
            state_path=self.state_file,
        )

        self._orig_api = (
            todo_api.CONFIG_FILE,
            todo_api.STATE_FILE,
            todo_api.repo,
            todo_api.orchestrator,
        )
        todo_api.CONFIG_FILE = self.cfg_file
        todo_api.STATE_FILE = self.state_file
        todo_api.repo = self.repo
        todo_api.orchestrator = self.wf

        app = FastAPI()
        app.include_router(todo_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        (
            todo_api.CONFIG_FILE,
            todo_api.STATE_FILE,
            todo_api.repo,
            todo_api.orchestrator,
        ) = self._orig_api
        self.tmp.cleanup()

    def test_end_to_end_multi_run_swarm_subagent_diagram_and_cache(self) -> None:
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Integrate real-time token tracking",
                project_path=str(self.project_dir),
            )
        )
        self.repo.update_issue(
            issue.id,
            models.IssueUpdateRequest(status=models.IssueStatus.IMPLEMENTING),
        )

        cid_run1 = "conv-int-run-1"
        cid_run2 = "conv-int-run-2"
        cid_sub = "conv-int-sub-1"
        cid_swarm1 = "conv-int-swarm-1"
        cid_swarm2 = "conv-int-swarm-2"
        cid_diag = "conv-int-diag-1"

        # Historical Run 1 + active Run 2
        self.repo.create_run(
            issue,
            conversation_id=cid_run1,
            stage=models.RunStage.NEW,
        )
        run1 = self.repo.get_active_runs()[0]
        self.repo.update_run(run1.id, status=models.WorkflowRunStatus.FAILED)

        self.repo.create_run(
            issue,
            conversation_id=cid_run2,
            stage=models.RunStage.FULL_FLOW,
        )
        self.repo.set_issue_runtime_fields(
            issue.id,
            conversation_id=cid_run2,
            current_stage=models.RunStage.FULL_FLOW,
        )
        self.repo.update_diagram_state(
            issue.id,
            status=models.DiagramStatus.READY,
            conversation_id=cid_diag,
        )

        # Transcript 1: Historical run (100 in, 20 cache, 10 out)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_run1),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 100,
                    "cache_read_tokens": 20,
                    "output_tokens": 10,
                }
            ],
        )

        # Transcript 2: Active run with invoke_subagent + swarm add + swarm status
        # (includes duplicate step_index+created_at and repeated swarm_1 mention -> must not double count)
        # Totals: 500 in, 50 cache, 40 out
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_run2),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:00:00Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 400,
                    "cache_read_tokens": 50,
                    "output_tokens": 40,
                    "tool_calls": [
                        {"name": "invoke_subagent", "args": {"Role": "spec-checker"}},
                        {"name": "swarm", "args": {"action": "add", "name": "worker-a"}},
                        {"name": "swarm", "args": {"action": "status"}},
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created the following subagent:\n"
                        + json.dumps({"role": "spec-checker", "conversationId": cid_sub})
                    ),
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {"status": "added", "name": "worker-a", "conversation_id": cid_swarm1}
                    ),
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {
                            "members": [
                                {"name": "worker-a", "conversation_id": cid_swarm1, "state": "working"},
                                {"name": "worker-b", "conversationId": cid_swarm2, "state": "waiting"},
                            ]
                        }
                    ),
                },
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:00:30Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "tool_calls": [{"name": "swarm_wait", "args": {"since": 1}}],
                },
                # Duplicate step_index + created_at must be deduped
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:00:30Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "tool_calls": [{"name": "swarm_wait", "args": {"since": 1}}],
                },
            ],
        )

        # Transcript 3: Subagent (200 in, 30 cache, 25 out)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_sub),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:01:00Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 200,
                    "cache_read_tokens": 30,
                    "output_tokens": 25,
                }
            ],
        )

        # Transcript 4: Swarm worker-a (300 in, 0 cache, 35 out)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_swarm1),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:02:00Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 300,
                    "cache_read_tokens": 0,
                    "output_tokens": 35,
                }
            ],
        )

        # Transcript 5: Swarm worker-b (150 in, 10 cache, 15 out)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_swarm2),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:03:00Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 150,
                    "cache_read_tokens": 10,
                    "output_tokens": 15,
                }
            ],
        )

        # Transcript 6: Diagram conversation (80 in, 40 cache, 12 out)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_diag),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:04:00Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 80,
                    "cache_read_tokens": 40,
                    "output_tokens": 12,
                }
            ],
        )

        # 1. Drive daemon.tick() -> populates DB via IssueTokenTracker.sync_active_issues()
        asyncio.run(self.daemon.tick())

        expected_in = 100 + 500 + 200 + 300 + 150 + 80  # 1330
        expected_cache = 20 + 50 + 30 + 0 + 10 + 40     # 150
        expected_out = 10 + 40 + 25 + 35 + 15 + 12      # 137
        expected_total = expected_in + expected_cache + expected_out  # 1617
        expected_non_cached = expected_in + expected_out              # 1467

        # 2. Drive FastAPI endpoints and verify mtime/size cache skips re-parsing unchanged files
        with mock.patch(
            "todo_issues_core.tokens.parse_transcript_token_usage",
            wraps=parse_transcript_token_usage,
        ) as parse_spy:
            board_res = self.client.get(f"{BASE}/issues/board")
            self.assertEqual(board_res.status_code, 200)
            active_items = board_res.json()["columns"]["active"]["items"]
            self.assertEqual(len(active_items), 1)
            board_usage = active_items[0]["token_usage"]
            self.assertEqual(board_usage["input_tokens"], expected_in)
            self.assertEqual(board_usage["cache_read_tokens"], expected_cache)
            self.assertEqual(board_usage["output_tokens"], expected_out)
            self.assertEqual(board_usage["total_tokens"], expected_total)
            self.assertEqual(board_usage["non_cached_tokens"], expected_non_cached)
            self.assertEqual(board_usage["conversation_count"], 6)
            self.assertEqual(board_usage["subagent_count"], 3)
            self.assertEqual(board_usage["step_count"], 7)
            self.assertTrue(board_usage["is_live"])

            breakdown_res = self.client.get(f"{BASE}/issues/{issue.id}/tokens")
            self.assertEqual(breakdown_res.status_code, 200)
            breakdown = breakdown_res.json()
            self.assertEqual(breakdown["issue_id"], issue.id)
            self.assertEqual(breakdown["token_usage"]["total_tokens"], expected_total)
            convs = {c["conversation_id"]: c for c in breakdown["conversations"]}
            self.assertEqual(
                set(convs.keys()),
                {cid_run1, cid_run2, cid_sub, cid_swarm1, cid_swarm2, cid_diag},
            )
            self.assertEqual(convs[cid_sub]["role"], "subagent")
            self.assertEqual(convs[cid_sub]["agent_name"], "spec-checker")
            self.assertEqual(convs[cid_swarm1]["role"], "swarm_worker")
            self.assertEqual(convs[cid_swarm1]["agent_name"], "worker-a")
            self.assertEqual(convs[cid_swarm2]["role"], "swarm_worker")
            self.assertEqual(convs[cid_swarm2]["agent_name"], "worker-b")
            self.assertEqual(convs[cid_diag]["role"], "diagram")

            live_res = self.client.get(f"{BASE}/tokens/live")
            self.assertEqual(live_res.status_code, 200)
            live_items = live_res.json()["items"]
            self.assertEqual(len(live_items), 1)
            self.assertEqual(live_items[0]["issue_id"], issue.id)
            self.assertEqual(live_items[0]["token_usage"]["total_tokens"], expected_total)

            # None of the 6 unchanged transcripts should have been re-parsed
            self.assertEqual(parse_spy.call_count, 0)

        # 3. Append a new step to one transcript -> only that file is re-parsed
        swarm2_path = _transcript_path(self.brain_dir, cid_swarm2)
        with swarm2_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-07T02:05:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 50,
                        "cache_read_tokens": 5,
                        "output_tokens": 10,
                    }
                )
                + "\n"
            )

        with mock.patch(
            "todo_issues_core.tokens.parse_transcript_token_usage",
            wraps=parse_transcript_token_usage,
        ) as parse_spy:
            live_after = self.client.get(f"{BASE}/tokens/live")
            self.assertEqual(live_after.status_code, 200)
            self.assertEqual(parse_spy.call_count, 1)
            self.assertEqual(parse_spy.call_args.args[0], swarm2_path)
            updated_usage = live_after.json()["items"][0]["token_usage"]
            self.assertEqual(updated_usage["input_tokens"], expected_in + 50)
            self.assertEqual(updated_usage["cache_read_tokens"], expected_cache + 5)
            self.assertEqual(updated_usage["output_tokens"], expected_out + 10)
            self.assertEqual(updated_usage["total_tokens"], expected_total + 65)
            self.assertEqual(updated_usage["step_count"], 8)


if __name__ == "__main__":
    unittest.main()
