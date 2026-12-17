#!/usr/bin/env python3
"""Unit tests for transcript token parsing, guarded child discovery, and IssueTokenTracker."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from todo_issues_core import models  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.tokens import (  # noqa: E402
    IssueTokenTracker,
    discover_child_conversations,
    is_valid_conversation_id,
    parse_transcript_token_usage,
)


def _write_jsonl(path: Path, entries: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        entry if isinstance(entry, str) else json.dumps(entry)
        for entry in entries
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _transcript_path(brain_dir: Path, cid: str, filename: str = "transcript_full.jsonl") -> Path:
    return brain_dir / cid / ".system_generated" / "logs" / filename


class TestTokenTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True, exist_ok=True)
        self.repo = IssueRepository(self.root / "issues.db")
        self.tracker = IssueTokenTracker(self.repo, brain_dirs=[self.brain_dir])

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_is_valid_conversation_id_rejects_traversal_and_unsafe_values(self) -> None:
        self.assertTrue(is_valid_conversation_id("11111111-2222-3333-4444-555555555555"))
        self.assertTrue(is_valid_conversation_id("conv_main-01"))
        self.assertTrue(is_valid_conversation_id("a" * 128))

        for bad in (
            None,
            "",
            " ",
            ".",
            "..",
            "../etc",
            "../../etc/passwd",
            "foo/bar",
            "foo\\bar",
            "conv id",
            "conv\n",
            "a" * 129,
        ):
            self.assertFalse(is_valid_conversation_id(bad), f"Expected invalid for {bad!r}")

    def test_parse_transcript_dedupes_wrapped_steps_and_handles_edge_values(self) -> None:
        path = self.root / "sample_transcript.jsonl"
        _write_jsonl(
            path,
            [
                "{not-valid-json",
                '"just-a-string"',
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-12-07T01:00:00Z",
                    "content": "hello",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:05Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 1000,
                    "cache_read_tokens": 200,
                    "output_tokens": 50,
                },
                # Duplicate of step_index=1 with identical created_at -> must be ignored
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:05Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 1000,
                    "cache_read_tokens": 200,
                    "output_tokens": 50,
                },
                # Wrapped step_index=1 after restart with new created_at -> must be counted
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 400,
                    "cache_read_tokens": None,
                    "output_tokens": -25,
                    "cache_creation_input_tokens": 100,
                },
                # Missing step_index lines with identical created_at -> fall back to line index
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:01:00Z",
                    "input_tokens": 300,
                    "output_tokens": 20,
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:01:00Z",
                    "input_tokens": 200,
                    "output_tokens": 10,
                },
            ],
        )

        parsed = parse_transcript_token_usage(path, fallback_agent_name="main-agent")
        self.assertEqual(parsed.input_tokens, 1000 + 400 + 100 + 300 + 200)
        self.assertEqual(parsed.cache_read_tokens, 200)
        self.assertEqual(parsed.output_tokens, 50 + 0 + 20 + 10)
        self.assertEqual(parsed.total_tokens, 2000 + 200 + 80)
        self.assertEqual(parsed.step_count, 4)
        self.assertEqual(parsed.model, "gemini-4-neon-medium")
        self.assertEqual(parsed.agent_name, "main-agent")

    def test_prefer_full_transcript_over_compact(self) -> None:
        cid = "conv-prefer-full"
        _write_jsonl(
            _transcript_path(self.brain_dir, cid, "transcript.jsonl"),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "input_tokens": 100,
                    "output_tokens": 10,
                }
            ],
        )
        _write_jsonl(
            _transcript_path(self.brain_dir, cid, "transcript_full.jsonl"),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 500,
                    "cache_read_tokens": 1500,
                    "output_tokens": 75,
                }
            ],
        )
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Prefer full transcript",
                status=models.IssueStatus.IMPLEMENTING,
                project_path="/repo/demo",
            )
        )
        self.repo.set_issue_runtime_fields(
            issue.id, status=models.IssueStatus.IMPLEMENTING, conversation_id=cid
        )

        usage = self.tracker.sync_issue_tokens(issue.id)
        self.assertIsNotNone(usage)
        assert usage is not None
        self.assertEqual(usage.input_tokens, 500)
        self.assertEqual(usage.cache_read_tokens, 1500)
        self.assertEqual(usage.output_tokens, 75)
        self.assertEqual(usage.total_tokens, 2075)
        self.assertEqual(usage.non_cached_tokens, 575)
        self.assertTrue(usage.is_live)

    def test_guarded_child_discovery_ignores_read_file_and_run_command_leaks(self) -> None:
        parent_cid = "conv-parent-1"
        sub_role_cid = "11111111-1111-1111-1111-111111111111"
        sub_type_cid = "22222222-2222-2222-2222-222222222222"
        sub_list_cid = "33333333-3333-3333-3333-333333333333"
        swarm_worker_cid = "44444444-4444-4444-4444-444444444444"
        narrator_cid = "55555555-5555-5555-5555-555555555555"
        monitor_cid = "66666666-6666-6666-6666-666666666666"
        leaked_read_cid = "99999999-9999-9999-9999-999999999999"
        leaked_cmd_cid = "88888888-8888-8888-8888-888888888888"

        path = _transcript_path(self.brain_dir, parent_cid)
        _write_jsonl(
            path,
            [
                # 1. read_file turn leaking a conversationId in file output -> MUST BE IGNORED
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/other.jsonl"}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-07T01:00:00Z\n"
                        "Showing lines 1-2 of 2\n"
                        f'1: {{"conversationId": "{leaked_read_cid}", "status": "added", "name": "fake"}}\n'
                    ),
                },
                # 2. run_command turn leaking a conversation_id -> MUST BE IGNORED
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "cat foo"}}],
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": f'{{"conversation_id": "{leaked_cmd_cid}", "status": "added"}}',
                },
                # 3. invoke_subagent with dict `args` (Role) + JSON string `arguments` (TypeName)
                #    alongside a read_file call in the same turn
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": "/tmp/leak.json"}},
                        {
                            "name": "invoke_subagent",
                            "args": {"Role": "Code Critic", "TypeName": "code-critic"},
                        },
                        {
                            "name": "invoke_subagent",
                            "arguments": json.dumps({"TypeName": "verify-runner"}),
                        },
                    ],
                },
                {
                    "step_index": 6,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-07T01:01:00Z\n"
                        "Showing lines 1-1 of 1\n"
                        f'1: Created the following subagent: {{"conversationId": "{leaked_read_cid}"}}'
                    ),
                },
                {
                    "step_index": 7,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-07T01:01:01Z\n"
                        f'Created the following subagent:\n{{"conversationId": "{sub_role_cid}"}}'
                    ),
                },
                {
                    "step_index": 8,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-07T01:01:02Z\n"
                        f'Created the following subagent:\n{{"conversation_id": "{sub_type_cid}"}}'
                    ),
                },
                # 4. swarm add (narrator + worker) & swarm status (monitor)
                {
                    "step_index": 9,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "swarm", "args": {"action": "add", "name": "narrator"}},
                        {"name": "swarm", "arguments": json.dumps({"action": "add", "name": "worker-t1"})},
                        {"name": "swarm", "args": {"action": "status"}},
                    ],
                },
                {
                    "step_index": 10,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {"status": "added", "name": "narrator", "conversation_id": narrator_cid}
                    ),
                },
                {
                    "step_index": 11,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {"status": "added", "name": "worker-t1", "conversationId": swarm_worker_cid}
                    ),
                },
                {
                    "step_index": 12,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {
                            "members": [
                                {"name": "narrator", "conversation_id": narrator_cid, "state": "waiting"},
                                {"name": "monitor", "conversation_id": monitor_cid, "state": "waiting"},
                                {"name": "worker-t1", "conversationId": swarm_worker_cid, "state": "working"},
                                {"name": "invalid", "conversation_id": "../bad-cid"},
                            ]
                        }
                    ),
                },
                # 5. manage_subagents Action=list
                {
                    "step_index": 13,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "manage_subagents", "args": {"Action": "list"}}],
                },
                {
                    "step_index": 14,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "You have 1 active subagent(s):\n"
                        + json.dumps(
                            [
                                {
                                    "role": "Breakdown Generator",
                                    "type": "breakdown-generator",
                                    "conversationId": sub_list_cid,
                                }
                            ]
                        )
                    ),
                },
            ],
        )

        children = discover_child_conversations(path, parent_conversation_id=parent_cid)
        by_cid = {c.conversation_id: c for c in children}

        self.assertNotIn(leaked_read_cid, by_cid)
        self.assertNotIn(leaked_cmd_cid, by_cid)
        self.assertEqual(
            set(by_cid.keys()),
            {sub_role_cid, sub_type_cid, narrator_cid, swarm_worker_cid, monitor_cid, sub_list_cid},
        )
        self.assertEqual(by_cid[sub_role_cid].role, models.ConversationTokenRole.SUBAGENT)
        self.assertEqual(by_cid[sub_role_cid].agent_name, "Code Critic")
        self.assertEqual(by_cid[sub_type_cid].role, models.ConversationTokenRole.SUBAGENT)
        self.assertEqual(by_cid[sub_type_cid].agent_name, "verify-runner")
        self.assertEqual(by_cid[sub_list_cid].role, models.ConversationTokenRole.SUBAGENT)
        self.assertEqual(by_cid[sub_list_cid].agent_name, "Breakdown Generator")
        self.assertEqual(by_cid[swarm_worker_cid].role, models.ConversationTokenRole.SWARM_WORKER)
        self.assertEqual(by_cid[swarm_worker_cid].agent_name, "worker-t1")
        self.assertEqual(by_cid[narrator_cid].role, models.ConversationTokenRole.SWARM_WORKER)
        self.assertEqual(by_cid[narrator_cid].agent_name, "narrator")
        self.assertEqual(by_cid[monitor_cid].role, models.ConversationTokenRole.SWARM_WORKER)
        self.assertEqual(by_cid[monitor_cid].agent_name, "monitor")

    def test_cycle_safe_bfs_and_repeated_swarm_status_no_double_count(self) -> None:
        cid_a = "conv-cycle-a"
        cid_b = "conv-cycle-b"
        cid_c = "conv-cycle-c"

        _write_jsonl(
            _transcript_path(self.brain_dir, cid_a),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "tool_calls": [{"name": "swarm", "args": {"action": "add", "name": "worker-b"}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps({"status": "added", "name": "worker-b", "conversation_id": cid_b}),
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:10Z",
                    "input_tokens": 50,
                    "output_tokens": 5,
                    "tool_calls": [{"name": "swarm", "args": {"action": "status"}}],
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {
                            "members": [
                                {"name": "worker-b", "conversation_id": cid_b},
                                {"name": "narrator", "conversation_id": cid_c},
                            ]
                        }
                    ),
                },
                # Repeated status mentioning worker-b and narrator again
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:20Z",
                    "tool_calls": [{"name": "swarm", "args": {"action": "status"}}],
                },
                {
                    "step_index": 6,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": json.dumps(
                        {
                            "members": [
                                {"name": "worker-b", "conversation_id": cid_b},
                                {"name": "narrator", "conversation_id": cid_c},
                            ]
                        }
                    ),
                },
            ],
        )
        # cid_b points back to cid_a (cycle!) and also spawns cid_c
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_b),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:01:00Z",
                    "input_tokens": 200,
                    "cache_read_tokens": 300,
                    "output_tokens": 20,
                    "tool_calls": [
                        {"name": "invoke_subagent", "args": {"Role": "BackEdge"}},
                        {"name": "invoke_subagent", "args": {"Role": "Helper"}},
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": f'Created the following subagent:\n{{"conversationId": "{cid_a}"}}',
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": f'Created the following subagent:\n{{"conversationId": "{cid_c}"}}',
                },
            ],
        )
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_c),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:02:00Z",
                    "input_tokens": 75,
                    "output_tokens": 15,
                }
            ],
        )

        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Cycle test",
                status=models.IssueStatus.PLANNING,
                project_path="/repo/demo",
            )
        )
        self.repo.set_issue_runtime_fields(issue.id, conversation_id=cid_a)

        usage = self.tracker.sync_issue_tokens(issue.id)
        self.assertIsNotNone(usage)
        assert usage is not None
        self.assertEqual(usage.input_tokens, 150 + 200 + 75)
        self.assertEqual(usage.cache_read_tokens, 300)
        self.assertEqual(usage.output_tokens, 15 + 20 + 15)
        self.assertEqual(usage.total_tokens, 425 + 300 + 50)
        self.assertEqual(usage.conversation_count, 3)
        self.assertEqual(usage.subagent_count, 2)
        self.assertEqual(usage.step_count, 4)

        records = {r.conversation_id: r for r in self.repo.get_issue_conversation_tokens(issue.id)}
        self.assertEqual(records[cid_a].role, models.ConversationTokenRole.MAIN)
        self.assertEqual(records[cid_b].role, models.ConversationTokenRole.SWARM_WORKER)
        self.assertEqual(records[cid_c].role, models.ConversationTokenRole.SWARM_WORKER)

    def test_preserves_historical_workflow_runs_and_overwritten_diagram_records(self) -> None:
        cid_run1 = "conv-run-1"
        cid_run2 = "conv-run-2"
        cid_diag1 = "conv-diag-1"
        cid_diag2 = "conv-diag-2"

        _write_jsonl(
            _transcript_path(self.brain_dir, cid_run1),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "input_tokens": 1000,
                    "output_tokens": 100,
                }
            ],
        )
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_diag1),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:05:00Z",
                    "input_tokens": 250,
                    "output_tokens": 25,
                }
            ],
        )

        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Historical preservation",
                status=models.IssueStatus.IMPLEMENTING,
                project_path="/repo/demo",
            )
        )
        run1 = self.repo.create_run(issue, conversation_id=cid_run1)
        self.repo.update_run(run1.id, status=models.WorkflowRunStatus.FAILED)
        self.repo.set_issue_runtime_fields(issue.id, conversation_id=cid_run2)
        self.repo.update_diagram_state(
            issue.id,
            status=models.DiagramStatus.READY,
            conversation_id=cid_diag1,
        )
        self.repo.create_run(issue, conversation_id=cid_run2)
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_run2),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T02:00:00Z",
                    "input_tokens": 500,
                    "output_tokens": 50,
                }
            ],
        )

        first_usage = self.tracker.sync_issue_tokens(issue.id)
        self.assertIsNotNone(first_usage)
        assert first_usage is not None
        self.assertEqual(first_usage.total_tokens, 1100 + 275 + 550)
        self.assertEqual(first_usage.conversation_count, 3)

        # Delete run1 and diag1 transcripts from disk and overwrite issue.diagram_conversation_id
        _transcript_path(self.brain_dir, cid_run1).unlink()
        _transcript_path(self.brain_dir, cid_diag1).unlink()
        _write_jsonl(
            _transcript_path(self.brain_dir, cid_diag2),
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T03:00:00Z",
                    "input_tokens": 400,
                    "output_tokens": 40,
                }
            ],
        )
        self.repo.update_diagram_state(
            issue.id,
            status=models.DiagramStatus.READY,
            conversation_id=cid_diag2,
        )

        second_usage = self.tracker.sync_issue_tokens(issue.id)
        self.assertIsNotNone(second_usage)
        assert second_usage is not None
        self.assertEqual(second_usage.conversation_count, 4)
        self.assertEqual(second_usage.input_tokens, 1000 + 250 + 500 + 400)
        self.assertEqual(second_usage.output_tokens, 100 + 25 + 50 + 40)
        self.assertEqual(second_usage.total_tokens, 2365)

    def test_stat_cache_short_circuit_and_incremental_append(self) -> None:
        main_cid = "conv-cache-main"
        child_cid = "conv-cache-child"
        main_path = _transcript_path(self.brain_dir, main_cid)
        child_path = _transcript_path(self.brain_dir, child_cid)

        _write_jsonl(
            main_path,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:00Z",
                    "input_tokens": 300,
                    "output_tokens": 30,
                    "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "Worker"}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": f'Created the following subagent:\n{{"conversationId": "{child_cid}"}}',
                },
            ],
        )
        _write_jsonl(
            child_path,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T01:00:05Z",
                    "input_tokens": 120,
                    "output_tokens": 12,
                }
            ],
        )

        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Cache short-circuit",
                status=models.IssueStatus.IMPLEMENTING,
                project_path="/repo/demo",
            )
        )
        self.repo.set_issue_runtime_fields(issue.id, conversation_id=main_cid)

        usage1 = self.tracker.sync_issue_tokens(issue.id)
        self.assertIsNotNone(usage1)
        assert usage1 is not None
        self.assertEqual(usage1.total_tokens, 462)

        # Second sync with unchanged stat must NOT re-parse either file
        with (
            mock.patch(
                "todo_issues_core.tokens.parse_transcript_token_usage",
                wraps=parse_transcript_token_usage,
            ) as mock_parse,
            mock.patch(
                "todo_issues_core.tokens.discover_child_conversations",
                wraps=discover_child_conversations,
            ) as mock_discover,
        ):
            usage2 = self.tracker.sync_issue_tokens(issue.id)
            self.assertIsNotNone(usage2)
            assert usage2 is not None
            self.assertEqual(usage2.total_tokens, 462)
            self.assertEqual(mock_parse.call_count, 0)
            self.assertEqual(mock_discover.call_count, 0)

        # Append a new step ONLY to child_path -> only child_path should be re-parsed
        with child_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-07T01:01:00Z",
                        "input_tokens": 80,
                        "output_tokens": 8,
                    }
                )
                + "\n"
            )
        st_child = child_path.stat()
        os.utime(child_path, (st_child.st_atime + 2.0, st_child.st_mtime + 2.0))

        with mock.patch(
            "todo_issues_core.tokens.parse_transcript_token_usage",
            wraps=parse_transcript_token_usage,
        ) as mock_parse:
            usage3 = self.tracker.sync_issue_tokens(issue.id)
            self.assertIsNotNone(usage3)
            assert usage3 is not None
            self.assertEqual(mock_parse.call_count, 1)
            self.assertEqual(mock_parse.call_args.args[0], child_path)
            self.assertEqual(usage3.total_tokens, 462 + 88)
            self.assertEqual(usage3.step_count, 3)

        # force=True re-parses both files even with unchanged stats
        with mock.patch(
            "todo_issues_core.tokens.parse_transcript_token_usage",
            wraps=parse_transcript_token_usage,
        ) as mock_parse:
            usage4 = self.tracker.sync_issue_tokens(issue.id, force=True)
            self.assertIsNotNone(usage4)
            assert usage4 is not None
            self.assertEqual(mock_parse.call_count, 2)

    def test_sync_active_issues_filters_status_and_project(self) -> None:
        cid_active = "conv-act-1"
        cid_diag = "conv-diag-act"
        cid_done = "conv-done-1"
        for cid, tokens in ((cid_active, 100), (cid_diag, 200), (cid_done, 999)):
            _write_jsonl(
                _transcript_path(self.brain_dir, cid),
                [
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-07T01:00:00Z",
                        "input_tokens": tokens,
                    }
                ],
            )

        iss_active = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Active issue",
                status=models.IssueStatus.IMPLEMENTING,
                project_path="/repo/alpha",
            )
        )
        self.repo.set_issue_runtime_fields(
            iss_active.id, status=models.IssueStatus.IMPLEMENTING, conversation_id=cid_active
        )

        iss_diag = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Generating diagram on done issue",
                status=models.IssueStatus.DONE,
                project_path="/repo/alpha",
            )
        )
        self.repo.update_diagram_state(
            iss_diag.id,
            status=models.DiagramStatus.GENERATING,
            conversation_id=cid_diag,
        )

        iss_done = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Idle done issue",
                status=models.IssueStatus.DONE,
                project_path="/repo/alpha",
            )
        )
        self.repo.set_issue_runtime_fields(iss_done.id, conversation_id=cid_done)

        results = self.tracker.sync_active_issues(project_path="/repo/alpha")
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(u.total_tokens for u in results), 300)
        done_issue = self.repo.get_issue(iss_done.id)
        assert done_issue is not None
        self.assertEqual(done_issue.token_usage.total_tokens, 0)

    def test_child_discovery_unquotes_json_encoded_tool_arg_strings(self) -> None:
        parent_cid = "conv-quoted-args"
        swarm_cid = "aaaaaaaa-1111-2222-3333-444444444444"
        sub_cid = "bbbbbbbb-1111-2222-3333-444444444444"
        path = _transcript_path(self.brain_dir, parent_cid)
        _write_jsonl(
            path,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": '"add"',
                                "name": '"planner"',
                            },
                        },
                        {
                            "name": "invoke_subagent",
                            "args": {
                                "Role": '"Codebase Researcher"',
                                "TypeName": '"research"',
                            },
                        },
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-08T02:57:14-06:00\n"
                        f'{{"status":"added","name":"planner","conversation_id":"{swarm_cid}"}}'
                    ),
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": (
                        "Created At: 2026-12-08T02:57:15-06:00\n"
                        f'Created the following subagent: {{"conversationId":"{sub_cid}"}}'
                    ),
                },
            ],
        )

        children = discover_child_conversations(path, parent_conversation_id=parent_cid)
        by_cid = {c.conversation_id: c for c in children}
        self.assertEqual(set(by_cid.keys()), {swarm_cid, sub_cid})
        self.assertEqual(by_cid[swarm_cid].role, models.ConversationTokenRole.SWARM_WORKER)
        self.assertEqual(by_cid[swarm_cid].agent_name, "planner")
        self.assertEqual(by_cid[sub_cid].role, models.ConversationTokenRole.SUBAGENT)
        self.assertEqual(by_cid[sub_cid].agent_name, "Codebase Researcher")


if __name__ == "__main__":
    unittest.main()
