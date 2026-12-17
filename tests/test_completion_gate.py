#!/usr/bin/env python3
"""
Tests for async-aware stage tracking, Stage 2 PR-merge & worktree-deletion
completion gates, and throttled end-of-run stall reminders in todo-issues.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import api as todo_api
from sidecar.daemon import TodoIssuesDaemon
from todo_issues_core import models, save_sidecar_config
from todo_issues_core.storage import IssueRepository
from todo_issues_core.workflow import (
    CommandResult,
    WorkflowOrchestrator,
    build_completion_reminder_prompt,
    check_pr_merged,
    extract_pending_async_work,
    is_worktree_deleted,
    parse_github_owner_repo,
    setup_issue_worktree,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
        timeout=15,
    )


def _init_git_repo(repo_dir: Path, remote_url: str | None = None) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "-m", "chore: initial commit")
    if remote_url:
        _git(repo_dir, "remote", "add", "origin", remote_url)
    return _git(repo_dir, "rev-parse", "HEAD").stdout.strip()


class TestAsyncTranscriptTracking(unittest.TestCase):
    """Validates extract_pending_async_work and _inspect_stage_state reactive-wakeup handling."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "repo"
        self.project_dir.mkdir(parents=True)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True)
        self.repo = IssueRepository(self.root / "issues.db")
        self.cid = "11111111-2222-3333-4444-555555555555"
        self.sub_cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        self.recorded_commands: list[list[str]] = []

        def fake_runner(cmd, cwd, timeout):
            self.recorded_commands.append(list(cmd))
            if "new-conversation" in cmd:
                return CommandResult(returncode=0, stdout=f"Started {self.cid}")
            return CommandResult(returncode=0, stdout="Sent")

        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=fake_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            idle_grace_seconds=0.0,
            validity_check_enabled=False,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _write_transcript(self, steps: list[dict]) -> Path:
        log_dir = self.brain_dir / self.cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
        return path

    def test_invoke_subagent_and_send_message_and_kill_tracking(self):
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "invoke_subagent", "arguments": {"TypeName": "research"}}],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Waiting for worker subagent.",
                "tool_calls": [],
            },
        ]
        self._write_transcript(steps)
        state, step_idx, _ = self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)
        self.assertEqual(state, "running")
        self.assertEqual(step_idx, 3)

        # Subagent wakeup clears pending subagent; final yield resolves to completed
        steps.extend(
            [
                {
                    "step_index": 4,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f"[Message] sender={self.sub_cid} content=Done",
                },
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Worker finished.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        state2, step_idx2, _ = self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)
        self.assertEqual(state2, "completed")
        self.assertEqual(step_idx2, 5)

        # send_message marks existing subagent active again; manage_subagents kill clears it
        steps.extend(
            [
                {
                    "step_index": 6,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "send_message", "arguments": {"Recipient": f'"{self.sub_cid}"', "Message": '"Continue"'}}
                    ],
                },
                {
                    "step_index": 7,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Waiting again.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "running")

        steps.extend(
            [
                {
                    "step_index": 8,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {
                            "name": "manage_subagents",
                            "arguments": {"Action": '"kill"', "ConversationIds": json.dumps([self.sub_cid])},
                        }
                    ],
                },
                {
                    "step_index": 9,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Cleaned up.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "completed")

        # kill_all also clears all subagents
        steps.extend(
            [
                {
                    "step_index": 10,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [{"name": "send_message", "arguments": {"Recipient": self.sub_cid}}],
                },
                {
                    "step_index": 11,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [{"name": "manage_subagents", "arguments": {"Action": "kill_all"}}],
                },
                {
                    "step_index": 12,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "All done.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "completed")

    def test_schedule_timer_conditions_daemon_and_bg_commands(self):
        # 1. TimerCondition="any" gets cancelled early when subagent sends SYSTEM_MESSAGE
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "invoke_subagent", "arguments": {}}],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "schedule", "arguments": {"DurationSeconds": "120", "TimerCondition": '"any"'}},
                    {"name": "schedule", "arguments": {"CronExpression": '"*/5 * * * *"', "IsDaemon": "true"}},
                ],
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-4",
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-5",
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Waiting for worker or 2m timer.",
                "tool_calls": [],
            },
        ]
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "running")

        # Subagent finishes -> clears BOTH subagent AND TimerCondition="any" timer; daemon task never blocks
        steps.extend(
            [
                {
                    "step_index": 7,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f"[Message] sender={self.sub_cid} content=Result",
                },
                {
                    "step_index": 8,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Finished.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "completed")

        # 2. TimerCondition="never" + backgrounded run_command + run_workflow + manage_task kill
        steps2 = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "schedule", "arguments": {"DurationSeconds": "45", "TimerCondition": '"never"'}},
                    {"name": "run_command", "arguments": {"CommandLine": '"pytest"'}},
                    {"name": "run_workflow", "arguments": {"Description": '"fanout"'}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-2",
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-3",
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-4",
            },
            {
                "step_index": 5,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": f"[Message] sender={self.cid}/task-3 content=pytest done",
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "manage_task", "arguments": {"Action": '"kill"', "TaskId": f'"{self.cid}/task-4"'}}],
            },
            {
                "step_index": 7,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Still waiting on timer task-2.",
                "tool_calls": [],
            },
        ]
        self._write_transcript(steps2)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "running")

        steps2.extend(
            [
                {
                    "step_index": 8,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f"[Message] sender={self.cid}/task-2 content=Timer fired",
                },
                {
                    "step_index": 9,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "All tasks resolved.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps2)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, 0)[0], "completed")

    def test_full_transcript_over_50_steps_still_detects_earlier_subagent(self):
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "invoke_subagent", "arguments": {}}],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
        ]
        for idx in range(3, 82):
            steps.append(
                {
                    "step_index": idx,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": f"Intermediate observation {idx}",
                }
            )
        steps.append(
            {
                "step_index": 82,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Yielding while subagent launched at step 2 finishes.",
                "tool_calls": [],
            }
        )
        self._write_transcript(steps)
        state, step_idx, _ = self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)
        self.assertEqual(state, "running")
        self.assertEqual(step_idx, 82)

        # Also verify extract_pending_async_work directly
        _, _, parsed = self.orchestrator.read_transcript_records(self.cid, limit=0)
        subs, tasks = extract_pending_async_work(parsed, conversation_id=self.cid)
        self.assertEqual(subs, {self.sub_cid})
        self.assertEqual(tasks, {})

    def test_wrapped_step_index_subagent_errors_read_file_and_sync_command_alignment(self):
        # Regression test for real-world transcript anomalies (ISS-319 / ISS-320 / ISS-321):
        # 1. read_file on another subagent's transcript must NOT leak subagent/task IDs.
        # 2. Synchronous run_command + schedule(TimerCondition=<task>) in one PLANNER_RESPONSE
        #    must preserve schedule's TimerCondition.
        # 3. step_index wrapping backwards after interruption must still clear tasks in append order.
        # 4. SYSTEM error for a failed subagent and server-restart notices clear pending work.
        other_cid = "99999999-aaaa-bbbb-cccc-dddddddddddd"
        steps = [
            {
                "step_index": 100,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "read_file", "arguments": {"Path": '"/tmp/sub_transcript.jsonl"'}}],
            },
            {
                "step_index": 101,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    f'Created the following subagent: {{ "conversationId": "{other_cid}" }}\n'
                    f'Tool is running as a background task with task id: {other_cid}/task-58\\nTask Description: noop'
                ),
            },
            {
                "step_index": 102,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": '"echo hi"'}}],
            },
            {
                "step_index": 103,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-103",
            },
            {
                "step_index": 104,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "run_command", "arguments": {"CommandLine": '"git status"'}},
                    {
                        "name": "schedule",
                        "arguments": {"DurationSeconds": "45", "TimerCondition": f'"{self.cid}/task-103"'},
                    },
                ],
            },
            {
                "step_index": 105,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": "Command exited with code 0.",
            },
            {
                "step_index": 106,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": (
                    f"Tool is running as a background task with task id: {self.cid}/task-106\n"
                    "Task Description: Timer: 45s, Prompt: Wait for task-103"
                ),
            },
            # step_index wraps backwards (95 < 106) when task-103 finishes
            {
                "step_index": 95,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": f"[Message] sender={self.cid}/task-103 content=Done",
            },
            {
                "step_index": 96,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "invoke_subagent", "arguments": {"TypeName": "research"}}],
            },
            {
                "step_index": 97,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
            {
                "step_index": 98,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": (
                    f"[Message] sender=system content=The subagent Worker with id \"{self.sub_cid}\" "
                    "encountered an error and has either stopped or failed to start execution: RESOURCE_EXHAUSTED"
                ),
            },
            {
                "step_index": 99,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-07T15:00:10Z",
                "content": "All done.",
                "tool_calls": [],
            },
        ]
        self._write_transcript(steps)
        state, step_idx, _ = self.orchestrator._inspect_stage_state(
            self.cid, baseline_step=106, stage_baseline_ts=1765119600.0
        )
        self.assertEqual(state, "completed")
        self.assertEqual(step_idx, 99)

        # Also verify server restart notice clears both subagents and background tasks
        steps_restart = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "invoke_subagent", "arguments": {}},
                    {"name": "run_command", "arguments": {"CommandLine": '"jest"'}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "content": f"Tool is running as a background task with task id: {self.cid}/task-3",
            },
            {
                "step_index": 4,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": "[Message] sender=system content=[Notice] All your subagents and background tasks have been stopped due to server restart.",
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Resumed and completed.",
                "tool_calls": [],
            },
        ]
        self._write_transcript(steps_restart)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "completed")

    def _extract_from_steps(self, steps: list[dict]) -> tuple[set[str], dict[str, str]]:
        self._write_transcript(steps)
        _, _, parsed = self.orchestrator.read_transcript_records(self.cid, limit=0)
        return extract_pending_async_work(parsed, conversation_id=self.cid)

    def test_swarm_add_ambient_exclusion_and_system_message_resolution(self):
        cid_snake = "22222222-3333-4444-5555-666666666666"
        cid_camel = "33333333-4444-5555-6666-777777777777"
        cid_verifier = "44444444-5555-6666-7777-888888888888"
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "swarm", "arguments": {"action": "add", "name": "narrator"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "narrator-2"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "monitor"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "monitor-2"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "backend-eng"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "api-eng"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "author", "n": 2}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "narrator", "conversation_id": "55555555-6666-7777-8888-999999999999"}),
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "narrator-2"}),
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "monitor"}),
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "monitor-2"}),
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "backend-eng", "conversation_id": cid_snake}),
            },
            {
                "step_index": 7,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "api-eng", "conversationId": cid_camel}),
            },
            {
                "step_index": 8,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps(
                    {
                        "status": "added",
                        "names": ["author-1", "author-2"],
                        "members": [{"name": "verifier", "conversationId": cid_verifier}],
                    }
                ),
            },
            {
                "step_index": 9,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Spawned wave 1.",
                "tool_calls": [],
            },
        ]
        subs, tasks = self._extract_from_steps(steps)
        self.assertEqual(
            subs,
            {
                "swarm:backend-eng",
                "swarm:api-eng",
                "swarm:author-1",
                "swarm:author-2",
                "swarm:verifier",
            },
        )
        self.assertEqual(tasks, {})
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "running")

        # SYSTEM_MESSAGE sender=<cid> and subagent error <cid> resolve mapped swarm workers
        steps.extend(
            [
                {
                    "step_index": 10,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f"[Message] sender={cid_snake} content=Finished backend",
                },
                {
                    "step_index": 11,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f'[Message] sender=system content=The subagent Worker with id "{cid_camel}" encountered an error: RESOURCE_EXHAUSTED',
                },
            ]
        )
        subs_after, _ = self._extract_from_steps(steps)
        self.assertEqual(subs_after, {"swarm:author-1", "swarm:author-2", "swarm:verifier"})

        # Ambient-only swarm allows completion once real workers are killed
        ambient_only_steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "swarm", "arguments": {"action": "add", "name": "narrator"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "monitor"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "narrator-2"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "monitor-2"}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "narrator"}),
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "monitor"}),
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "narrator-2"}),
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "monitor-2"}),
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Coordinator finished.",
                "tool_calls": [],
            },
        ]
        subs_amb, tasks_amb = self._extract_from_steps(ambient_only_steps)
        self.assertEqual(subs_amb, set())
        self.assertEqual(tasks_amb, {})
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "completed")

    def test_swarm_wait_alone_and_paired_with_post_message_and_system_wakeup(self):
        # 1. swarm_wait alone keeps stage running with pending_tasks["swarm_wait"] == "any"
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "swarm_wait", "arguments": {"since": 0}}],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": "Waiting for a message that calls on you by name (since=0).",
            },
        ]
        subs, tasks = self._extract_from_steps(steps)
        self.assertEqual(subs, set())
        self.assertEqual(tasks, {"swarm_wait": "any"})
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "running")

        # 2. SYSTEM_MESSAGE board wakeup clears swarm_wait; following yield resolves to completed
        steps.extend(
            [
                {
                    "step_index": 3,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": "[Message] timestamp=2026-12-08T01:00:40Z sender=system priority=MESSAGE_PRIORITY_HIGH content=[swarm] new board message #5",
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "All set.",
                    "tool_calls": [],
                },
            ]
        )
        subs2, tasks2 = self._extract_from_steps(steps)
        self.assertEqual(subs2, set())
        self.assertEqual(tasks2, {})
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "completed")

        # 3. post_message + swarm_wait paired in same PLANNER_RESPONSE keeps both worker and wait active
        steps.extend(
            [
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "post_message", "arguments": {"text": "@verifier Please verify PR diff"}},
                        {"name": "swarm_wait", "arguments": {"since": 5}},
                    ],
                },
                {
                    "step_index": 6,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": "Waiting for a message that calls on you by name.",
                },
            ]
        )
        subs3, tasks3 = self._extract_from_steps(steps)
        self.assertEqual(subs3, {"swarm:verifier"})
        self.assertEqual(tasks3, {"swarm_wait": "any"})
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "running")

        # 4. Board wakeup clears swarm_wait while @verifier remains pending until resolved
        steps.append(
            {
                "step_index": 7,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": "[Message] sender=system content=[swarm] new board message #6",
            }
        )
        subs4, tasks4 = self._extract_from_steps(steps)
        self.assertEqual(subs4, {"swarm:verifier"})
        self.assertEqual(tasks4, {})

    def test_swarm_read_board_resolution_and_seq_deduplication(self):
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "swarm", "arguments": {"action": "add", "name": "backend-eng"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "api-eng"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "tester"}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "backend-eng"}),
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "api-eng"}),
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps({"status": "added", "name": "tester"}),
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "read_board", "arguments": {"since": 0}}],
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps(
                    {
                        "messages": [
                            {"seq": 1, "agent": "narrator", "text": "Ambient narration"},
                            {"seq": 2, "agent": "backend-eng", "text": "@coordinator [done] Backend module complete"},
                            {"seq": 3, "agent": "api-eng", "text": "@coordinator Ready for next wave"},
                            {"seq": 4, "agent": "tester", "text": "Still running integration suite"},
                        ],
                        "head": 4,
                    }
                ),
            },
        ]
        subs, _ = self._extract_from_steps(steps)
        # backend-eng ([done]) and api-eng (@coordinator) cleared; tester still active; narrator ignored
        self.assertEqual(subs, {"swarm:tester"})

        # Re-activate backend-eng via @mention, then read_board re-reading old seq=2 must NOT clear it
        steps.extend(
            [
                {
                    "step_index": 7,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "post_message", "arguments": {"text": "@backend-eng please fix edge case"}},
                        {"name": "read_board", "arguments": {"limit": 10}},
                    ],
                },
                {
                    "step_index": 8,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": json.dumps(
                        {
                            "messages": [
                                {"seq": 2, "agent": "backend-eng", "text": "@coordinator [done] Backend module complete"},
                                {"seq": 5, "agent": "tester", "text": "[done] All tests green"},
                            ],
                            "head": 5,
                        }
                    ),
                },
            ]
        )
        subs2, _ = self._extract_from_steps(steps)
        self.assertEqual(subs2, {"swarm:backend-eng"})

    def test_swarm_status_reconciliation_and_kill_single_and_group(self):
        cid_a = "66666666-1111-2222-3333-444444444444"
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-a"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-b"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-c"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-d"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-e"}},
                    {"name": "swarm", "arguments": {"action": "status"}},
                ],
            },
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-a", "conversation_id": cid_a})},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-b"})},
            {"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-c"})},
            {"step_index": 5, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-d"})},
            {"step_index": 6, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-e"})},
            {
                "step_index": 7,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps(
                    {
                        "members": [
                            {"name": "coordinator", "state": "working"},
                            {"name": "narrator", "state": "working"},
                            {"name": "monitor-2", "state": "waiting"},
                            {"name": "worker-a", "state": "working", "conversation_id": cid_a},
                            {"name": "worker-b", "state": "waiting"},
                            {"name": "worker-c", "state": "stopped"},
                            {"name": "worker-d", "state": "killed"},
                            {"name": "worker-e", "state": "working", "killed": True},
                        ]
                    }
                ),
            },
        ]
        subs, _ = self._extract_from_steps(steps)
        self.assertEqual(subs, {"swarm:worker-a"})

        # Add author group + solo, then test single kill and group prefix kill
        steps.extend(
            [
                {
                    "step_index": 8,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "swarm", "arguments": {"action": "add", "name": "author", "n": 2}},
                        {"name": "swarm", "arguments": {"action": "add", "name": "solo"}},
                    ],
                },
                {
                    "step_index": 9,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": json.dumps({"status": "added", "names": ["author-1", "author-2"]}),
                },
                {
                    "step_index": 10,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": json.dumps({"status": "added", "name": "solo"}),
                },
            ]
        )
        subs_added, _ = self._extract_from_steps(steps)
        self.assertEqual(subs_added, {"swarm:worker-a", "swarm:author-1", "swarm:author-2", "swarm:solo"})

        # Kill solo (single) and author (group prefix)
        steps.extend(
            [
                {
                    "step_index": 11,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "swarm", "arguments": {"action": "kill", "name": "solo"}},
                        {"name": "swarm", "arguments": {"action": "kill", "name": "author"}},
                    ],
                },
                {
                    "step_index": 12,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": json.dumps({"status": "killed", "name": "solo"}),
                },
                {
                    "step_index": 13,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "content": json.dumps({"status": "killed", "names": ["author-1", "author-2"]}),
                },
            ]
        )
        subs_killed, _ = self._extract_from_steps(steps)
        self.assertEqual(subs_killed, {"swarm:worker-a"})

    def test_swarm_post_message_mentions_all_and_coordinator_done_closeout(self):
        steps = [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "invoke_subagent", "arguments": {"TypeName": "research"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-1"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "worker-2"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "review", "n": 2}},
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f'Created the following subagent: {{ "conversationId": "{self.sub_cid}" }}',
            },
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-1"})},
            {"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "name": "worker-2"})},
            {"step_index": 5, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": json.dumps({"status": "added", "names": ["review-1", "review-2"]})},
            # All swarm workers go waiting
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "swarm", "arguments": {"action": "status"}}],
            },
            {
                "step_index": 7,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": json.dumps(
                    {
                        "members": [
                            {"name": "worker-1", "state": "waiting"},
                            {"name": "worker-2", "state": "waiting"},
                            {"name": "review-1", "state": "waiting"},
                            {"name": "review-2", "state": "waiting"},
                        ]
                    }
                ),
            },
        ]
        subs0, _ = self._extract_from_steps(steps)
        self.assertEqual(subs0, {self.sub_cid})

        # 1. @review group prefix activates review-1 and review-2; @narrator/@monitor/@coordinator ignored
        steps.append(
            {
                "step_index": 8,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {
                        "name": "post_message",
                        "arguments": {"text": "@review Please audit diff; @narrator @monitor @coordinator FYI"},
                    }
                ],
            }
        )
        subs1, _ = self._extract_from_steps(steps)
        self.assertEqual(subs1, {self.sub_cid, "swarm:review-1", "swarm:review-2"})

        # 2. @all activates all known non-ambient swarm workers
        steps.append(
            {
                "step_index": 9,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "post_message", "arguments": {"text": "@all Prepare final summary"}}],
            }
        )
        subs2, _ = self._extract_from_steps(steps)
        self.assertEqual(
            subs2,
            {self.sub_cid, "swarm:worker-1", "swarm:worker-2", "swarm:review-1", "swarm:review-2"},
        )

        # 3. [done] WITH @mention must NOT clear all swarm workers
        steps.append(
            {
                "step_index": 10,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "post_message", "arguments": {"text": "@worker-1 [done] check final output"}}],
            }
        )
        subs3, _ = self._extract_from_steps(steps)
        self.assertEqual(
            subs3,
            {self.sub_cid, "swarm:worker-1", "swarm:worker-2", "swarm:review-1", "swarm:review-2"},
        )

        # 4. Coordinator [done] WITHOUT @mention clears all swarm:* workers while preserving non-swarm UUID
        steps.append(
            {
                "step_index": 11,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "post_message", "arguments": {"text": "[done] Stage 2 PR merged and worktree cleaned."}}],
            }
        )
        subs4, _ = self._extract_from_steps(steps)
        self.assertEqual(subs4, {self.sub_cid})

        # 5. Once non-swarm UUID also finishes, _inspect_stage_state resolves to completed
        steps.extend(
            [
                {
                    "step_index": 12,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "content": f"[Message] sender={self.sub_cid} content=Done",
                },
                {
                    "step_index": 13,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Stage 2 complete.",
                    "tool_calls": [],
                },
            ]
        )
        self._write_transcript(steps)
        self.assertEqual(self.orchestrator._inspect_stage_state(self.cid, baseline_step=0)[0], "completed")


class TestCompletionGateHelpers(unittest.TestCase):
    """Validates remote parsing, real git worktree deletion checks, and PR merge checks."""

    def test_parse_github_owner_repo(self):
        self.assertEqual(
            parse_github_owner_repo("https://github.com/milesgray/antigravity_config.git"),
            ("milesgray", "antigravity_config"),
        )
        self.assertEqual(
            parse_github_owner_repo("http://github.com/octocat/Hello-World"),
            ("octocat", "Hello-World"),
        )
        self.assertEqual(
            parse_github_owner_repo("git@github.com:milesgray/tarot.git"),
            ("milesgray", "tarot"),
        )
        self.assertEqual(
            parse_github_owner_repo("ssh://git@github.com/org-1/repo_2.git"),
            ("org-1", "repo_2"),
        )
        self.assertIsNone(parse_github_owner_repo("https://gitlab.com/org/repo.git"))
        self.assertIsNone(parse_github_owner_repo(""))

    def test_real_git_worktree_deletion_and_local_merge_anti_false_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            base_sha = _init_git_repo(repo_dir)

            issue = models.Issue(
                id="ISS-101",
                title="Test worktree gate",
                project_path=str(repo_dir),
            )
            wt_path_str, branch_name = setup_issue_worktree(str(repo_dir), issue)
            self.assertIsNotNone(wt_path_str)
            self.assertIsNotNone(branch_name)
            wt_path = Path(wt_path_str)
            self.assertTrue(wt_path.exists())

            # 1. Worktree present -> not deleted
            deleted, detail = is_worktree_deleted(str(repo_dir), wt_path_str)
            self.assertFalse(deleted)
            self.assertIn("still exists", detail or "")

            # 2. Brand-new 0-commit branch MUST NOT false-positive as merged
            merged0, state0, _, _, detail0 = check_pr_merged(
                str(repo_dir), branch_name, target_branch="main", base_commit_sha=base_sha
            )
            self.assertFalse(merged0)
            self.assertEqual(state0, "not_found")
            self.assertIn("not advanced", detail0)

            # 3. Commit on feature branch -> still unmerged ('open')
            (wt_path / "feature.txt").write_text("hello\n", encoding="utf-8")
            _git(wt_path, "add", "feature.txt")
            _git(wt_path, "commit", "-m", "feat: add feature")
            merged1, state1, _, _, _ = check_pr_merged(
                str(repo_dir), branch_name, target_branch="main", base_commit_sha=base_sha
            )
            self.assertFalse(merged1)
            self.assertEqual(state1, "open")

            # 4. Deleting directory manually without `git worktree prune` still fails porcelain check
            shutil.rmtree(wt_path)
            deleted_unpruned, detail_unpruned = is_worktree_deleted(str(repo_dir), wt_path_str)
            self.assertFalse(deleted_unpruned)
            self.assertIn("git worktree list", detail_unpruned or "")

            # 5. Merge branch into main and prune worktree -> both gates pass
            _git(repo_dir, "merge", "--no-ff", branch_name, "-m", "Merge feature")
            _git(repo_dir, "worktree", "prune")
            deleted_final, _ = is_worktree_deleted(str(repo_dir), wt_path_str)
            self.assertTrue(deleted_final)

            merged2, state2, _, _, _ = check_pr_merged(
                str(repo_dir), branch_name, target_branch="main", base_commit_sha=base_sha
            )
            self.assertTrue(merged2)
            self.assertEqual(state2, "merged")

    def test_github_pr_check_states_with_mocked_gh_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "gh_repo"
            base_sha = _init_git_repo(repo_dir, remote_url="git@github.com:milesgray/sample.git")

            real_run = subprocess.run

            def _mock_factory(gh_returncode: int, gh_stdout: str = "", gh_stderr: str = ""):
                def _side_effect(cmd, *args, **kwargs):
                    if cmd and cmd[0] == "/usr/bin/gh":
                        return subprocess.CompletedProcess(
                            args=cmd, returncode=gh_returncode, stdout=gh_stdout, stderr=gh_stderr
                        )
                    return real_run(cmd, *args, **kwargs)

                return _side_effect

            with patch("todo_issues_core.workflow.shutil.which", return_value="/usr/bin/gh"):
                with patch(
                    "todo_issues_core.workflow.subprocess.run",
                    side_effect=_mock_factory(
                        0,
                        json.dumps([{"number": 42, "state": "closed", "merged_at": "2026-12-07T00:00:00Z", "html_url": "https://github.com/milesgray/sample/pull/42"}]),
                    ),
                ):
                    merged, state, num, url, _ = check_pr_merged(
                        str(repo_dir), "feature/iss-1", base_commit_sha=base_sha
                    )
                    self.assertTrue(merged)
                    self.assertEqual(state, "merged")
                    self.assertEqual(num, 42)
                    self.assertIn("/pull/42", url or "")

                with patch(
                    "todo_issues_core.workflow.subprocess.run",
                    side_effect=_mock_factory(
                        0,
                        json.dumps([{"number": 43, "state": "open", "merged_at": None, "html_url": "https://github.com/milesgray/sample/pull/43"}]),
                    ),
                ):
                    merged, state, num, _, _ = check_pr_merged(
                        str(repo_dir), "feature/iss-1", base_commit_sha=base_sha
                    )
                    self.assertFalse(merged)
                    self.assertEqual(state, "open")
                    self.assertEqual(num, 43)

                with patch(
                    "todo_issues_core.workflow.subprocess.run",
                    side_effect=_mock_factory(
                        0,
                        json.dumps([{"number": 44, "state": "closed", "merged_at": None, "html_url": "https://github.com/milesgray/sample/pull/44"}]),
                    ),
                ):
                    merged, state, _, _, _ = check_pr_merged(
                        str(repo_dir), "feature/iss-1", base_commit_sha=base_sha
                    )
                    self.assertFalse(merged)
                    self.assertEqual(state, "closed_unmerged")

                with patch("todo_issues_core.workflow.subprocess.run", side_effect=_mock_factory(0, "[]")):
                    merged, state, _, _, _ = check_pr_merged(
                        str(repo_dir), "feature/iss-1", base_commit_sha=base_sha
                    )
                    self.assertFalse(merged)
                    self.assertEqual(state, "not_found")

                with patch(
                    "todo_issues_core.workflow.subprocess.run",
                    side_effect=_mock_factory(1, "", "HTTP 502 Bad Gateway"),
                ):
                    merged, state, _, _, _ = check_pr_merged(
                        str(repo_dir), "feature/iss-1", base_commit_sha=base_sha
                    )
                    self.assertFalse(merged)
                    self.assertEqual(state, "unknown")


class TestStage2GateAndStallReminders(unittest.TestCase):
    """Validates advance_active_runs Stage 2 completion gate, throttled reminders, and API/daemon wiring."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "repo"
        self.base_sha = _init_git_repo(self.project_dir)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True)
        self.repo = IssueRepository(self.root / "issues.db")
        self.cid = "22222222-3333-4444-5555-666666666666"
        self.closeout_cid = "33333333-4444-5555-6666-777777777777"
        self.new_conv_calls = 0
        self.recorded_commands: list[tuple[list[str], str | None]] = []
        self.gate_state = models.CompletionGateResult(
            passed=False,
            pr_merged=False,
            worktree_deleted=False,
            pr_state="open",
            pr_number=88,
            pr_url="https://github.com/milesgray/sample/pull/88",
            branch_name="feature/iss-001-demo",
            worktree_path=str(self.project_dir / ".worktrees" / "iss-001-demo"),
            missing_items=[
                "PR #88 is still open",
                f"Worktree directory still exists at {self.project_dir / '.worktrees' / 'iss-001-demo'}",
            ],
            detail="PR #88 is still open; worktree exists",
        )

        def fake_runner(cmd, cwd, timeout):
            self.recorded_commands.append((list(cmd), cwd))
            if "new-conversation" in cmd:
                self.new_conv_calls += 1
                title_arg = next((a for a in cmd if a.startswith("--title=")), "")
                if "Stage 3 (Closeout)" in title_arg:
                    return CommandResult(returncode=0, stdout=f"Started {self.closeout_cid}")
                return CommandResult(returncode=0, stdout=f"Started {self.cid}")
            return CommandResult(returncode=0, stdout="Delivered")

        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=fake_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            idle_grace_seconds=0.0,
            validity_check_enabled=False,
            completion_gate_checker=lambda iss, run, br: self.gate_state,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _write_transcript(
        self,
        steps: list[dict],
        *,
        mtime_offset_sec: float = 0.0,
        cid: str | None = None,
    ) -> Path:
        target_cid = cid or self.cid
        log_dir = self.brain_dir / target_cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
        if mtime_offset_sec != 0.0:
            ts = time.time() + mtime_offset_sec
            os.utime(path, (ts, ts))
        return path

    def _start_and_reach_stage3(
        self,
        stop_phase: models.FlowStopPhase = models.FlowStopPhase.FULL,
    ) -> models.Issue:
        iss = self._start_and_reach_stage2(stop_phase=stop_phase)
        self._write_transcript(
            [
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Plan", "tool_calls": []},
                {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Phase 2 implementation committed cleanly.", "tool_calls": []},
            ]
        )
        t2 = self.orchestrator.advance_active_runs()
        self.assertEqual(t2, [f"{iss.id}: Transitioned {iss.id} to Stage 3 (Closeout)"])
        updated = self.repo.get_issue(iss.id)
        self.assertEqual(updated.status, models.IssueStatus.IMPLEMENTING)
        self.assertEqual(updated.current_stage, models.RunStage.CLOSEOUT)
        self.assertEqual(updated.conversation_id, self.closeout_cid)
        return updated

    def _start_and_reach_stage2(self, stop_phase: models.FlowStopPhase = models.FlowStopPhase.FULL) -> models.Issue:
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Enforce completion gate",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=stop_phase,
            )
        )
        res = self.orchestrator.start_issue(iss.id)
        self.assertTrue(res.dispatched)
        self._write_transcript(
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Plan ready.",
                    "tool_calls": [],
                }
            ]
        )
        t1 = self.orchestrator.advance_active_runs()
        self.assertEqual(len(t1), 1)
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.IMPLEMENTING)
        return self.repo.get_issue(iss.id)

    def test_stage3_closeout_launches_fresh_conversation_with_full_context(self):
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Add PR link and Stage 3",
                description="Ensure closeout runs in a fresh conversation with full context.",
                acceptance_criteria=["PR is merged", "Worktree is removed"],
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=models.FlowStopPhase.FULL,
                target_files=["README.md"],
            )
        )
        res = self.orchestrator.start_issue(iss.id)
        self.assertTrue(res.dispatched)
        self._write_transcript(
            [{"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Plan ready.", "tool_calls": []}]
        )
        self.orchestrator.advance_active_runs()
        self._write_transcript(
            [
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Plan", "tool_calls": []},
                {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Implemented feature and ran targeted tests.", "tool_calls": []},
            ]
        )
        t3 = self.orchestrator.advance_active_runs()
        self.assertEqual(t3, [f"{iss.id}: Transitioned {iss.id} to Stage 3 (Closeout)"])

        # Verify a brand-new conversation was spawned with rich context
        closeout_cmd, _ = self.recorded_commands[-1]
        self.assertIn("new-conversation", closeout_cmd)
        self.assertTrue(any("Stage 3 (Closeout)" in a for a in closeout_cmd))
        prompt = closeout_cmd[-1]
        self.assertIn(f"[Todo Issues Stage 3: Closeout — {iss.id}]", prompt)
        self.assertIn("Add PR link and Stage 3", prompt)
        self.assertIn("PR is merged", prompt)
        self.assertIn("Worktree is removed", prompt)
        self.assertIn("readme.md", prompt)
        self.assertIn("Implemented feature and ran targeted tests.", prompt)
        self.assertIn("/verify", prompt)
        self.assertIn("/save-todo", prompt)
        self.assertIn("/merge-todo", prompt)

        updated = self.repo.get_issue(iss.id)
        self.assertEqual(updated.current_stage, models.RunStage.CLOSEOUT)
        self.assertEqual(updated.conversation_id, self.closeout_cid)
        events = [e.event_type for e in self.repo.list_events(iss.id)]
        self.assertIn("dispatched_closeout", events)

    def test_stall_grace_cooldown_reminder_then_completion(self):
        iss = self._start_and_reach_stage3()
        cmd_count_after_s3 = len(self.recorded_commands)

        # Agent finishes Stage 3 turn but PR is open and worktree exists
        steps = [
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "PR opened, stopping.", "tool_calls": []},
        ]
        # 1. Within stall grace -> waits silently
        self._write_transcript(steps, mtime_offset_sec=-5.0, cid=self.closeout_cid)
        t_grace = self.orchestrator.advance_active_runs(completion_stall_grace_seconds=30)
        self.assertEqual(t_grace, [])
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.IMPLEMENTING)
        self.assertEqual(len(self.recorded_commands), cmd_count_after_s3)

        # 2. Past stall grace -> sends reminder #1, advances stage_baseline_step, stays IMPLEMENTING
        self._write_transcript(steps, mtime_offset_sec=-45.0, cid=self.closeout_cid)
        t_rem1 = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=30,
            completion_reminder_cooldown_seconds=120,
            max_completion_reminders=3,
        )
        self.assertEqual(t_rem1, [f"{iss.id}: sent completion reminder #1"])
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.IMPLEMENTING)
        self.assertEqual(len(self.recorded_commands), cmd_count_after_s3 + 1)
        rem_prompt = self.recorded_commands[-1][0][-1]
        self.assertIn("PR #88", rem_prompt)
        self.assertIn("git worktree remove --force", rem_prompt)
        self.assertNotIn("[archify explainer: off]", rem_prompt)

        run_after_rem1 = self.repo.get_active_run_for_issue(iss.id)
        self.assertEqual(run_after_rem1.completion_reminder_count, 1)
        self.assertEqual(run_after_rem1.stage_baseline_step, 1)
        events = [e.event_type for e in self.repo.list_events(iss.id)]
        self.assertIn("completion_reminder_sent", events)

        # 3. Even if agent responds again immediately, cooldown suppresses duplicate reminder
        steps.append(
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Merged PR, worktree still there.", "tool_calls": []}
        )
        self._write_transcript(steps, mtime_offset_sec=-45.0, cid=self.closeout_cid)
        self.gate_state = models.CompletionGateResult(
            passed=False,
            pr_merged=True,
            worktree_deleted=False,
            pr_state="merged",
            pr_number=88,
            pr_url="https://github.com/milesgray/sample/pull/88",
            branch_name="feature/iss-001-demo",
            worktree_path=str(self.project_dir / ".worktrees" / "iss-001-demo"),
            missing_items=[f"Worktree directory still exists at {self.project_dir / '.worktrees' / 'iss-001-demo'}"],
            detail="PR #88 merged; worktree still exists",
        )
        t_cool = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=30,
            completion_reminder_cooldown_seconds=120,
            max_completion_reminders=3,
        )
        self.assertEqual(t_cool, [])
        self.assertEqual(len(self.recorded_commands), cmd_count_after_s3 + 1)

        # 4. Once both PR merged & worktree deleted -> marks DONE immediately and persists PR link
        self.gate_state = models.CompletionGateResult(
            passed=True,
            pr_merged=True,
            worktree_deleted=True,
            pr_state="merged",
            pr_number=88,
            pr_url="https://github.com/milesgray/sample/pull/88",
            branch_name="feature/iss-001-demo",
            worktree_path=str(self.project_dir / ".worktrees" / "iss-001-demo"),
            missing_items=[],
            detail="PR #88 merged; worktree deleted",
        )
        t_done = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=30,
            completion_reminder_cooldown_seconds=120,
            max_completion_reminders=3,
        )
        self.assertEqual(t_done, [f"{iss.id}: completed"])
        done_iss = self.repo.get_issue(iss.id)
        self.assertEqual(done_iss.status, models.IssueStatus.DONE)
        self.assertEqual(done_iss.pr_number, 88)
        self.assertEqual(done_iss.pr_url, "https://github.com/milesgray/sample/pull/88")
        completed_events = [e for e in self.repo.list_events(iss.id) if e.event_type == "completed"]
        self.assertIn("PR #88 merged", completed_events[0].message)

    def test_exhausting_max_reminders_fails_and_transient_unknown_skips_reminder(self):
        iss = self._start_and_reach_stage3(stop_phase=models.FlowStopPhase.QUICK)
        cmd_count_after_s3 = len(self.recorded_commands)
        steps = [
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Stopped", "tool_calls": []},
        ]
        self._write_transcript(steps, mtime_offset_sec=-100.0, cid=self.closeout_cid)

        # Transient GitHub API error ('unknown') -> never sends reminder, never marks done
        self.gate_state = models.CompletionGateResult(
            passed=False,
            pr_merged=False,
            worktree_deleted=True,
            pr_state="unknown",
            missing_items=["GitHub API check failed: timeout"],
            detail="GitHub API check failed: timeout",
        )
        t_unknown = self.orchestrator.advance_active_runs(completion_stall_grace_seconds=0)
        self.assertEqual(t_unknown, [])
        self.assertEqual(len(self.recorded_commands), cmd_count_after_s3)
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.IMPLEMENTING)

        # Now definitive 'open' PR and max_completion_reminders=1
        self.gate_state = models.CompletionGateResult(
            passed=False,
            pr_merged=False,
            worktree_deleted=False,
            pr_state="open",
            pr_number=99,
            pr_url="https://github.com/milesgray/sample/pull/99",
            missing_items=["PR #99 is still open"],
            detail="PR #99 is still open",
        )
        t_rem = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=0,
            completion_reminder_cooldown_seconds=0,
            max_completion_reminders=1,
        )
        self.assertEqual(t_rem, [f"{iss.id}: sent completion reminder #1"])

        # Agent yields again without fixing -> reminder count == max -> marks FAILED (not DONE)
        steps.append(
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Still open", "tool_calls": []}
        )
        self._write_transcript(steps, mtime_offset_sec=-100.0, cid=self.closeout_cid)
        t_fail = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=0,
            completion_reminder_cooldown_seconds=0,
            max_completion_reminders=1,
        )
        self.assertEqual(t_fail, [f"{iss.id}: failed (completion gate unmet)"])
        failed_iss = self.repo.get_issue(iss.id)
        self.assertEqual(failed_iss.status, models.IssueStatus.FAILED)
        self.assertIn("completion gate unmet", failed_iss.last_error or "")
        self.assertIn("completion_gate_failed", [e.event_type for e in self.repo.list_events(iss.id)])

    def test_phase_1_and_phase_2_bypass_completion_gate(self):
        iss = self._start_and_reach_stage2(stop_phase=models.FlowStopPhase.PHASE_2)
        steps = [
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Plan", "tool_calls": []},
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Phase 2 done", "tool_calls": []},
        ]
        self._write_transcript(steps, mtime_offset_sec=-100.0)
        t_done = self.orchestrator.advance_active_runs(completion_stall_grace_seconds=0)
        self.assertEqual(t_done, [f"{iss.id}: completed"])
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.DONE)

    def test_config_api_and_daemon_tick_forwarding(self):
        import asyncio

        cfg_path = self.root / "config.json"
        state_path = self.root / "state.json"
        save_sidecar_config(
            models.SidecarConfig(
                enabled=True,
                active_project=str(self.project_dir),
                post_pr_hooks_enabled=False,
                autonomous_mode_enabled=False,
                auto_queue_enabled=False,
            ),
            cfg_path,
        )
        todo_api.CONFIG_FILE = cfg_path
        todo_api.STATE_FILE = state_path
        todo_api.repo = self.repo
        todo_api.orchestrator = self.orchestrator

        app = FastAPI()
        app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
        client = TestClient(app)

        patch_res = client.patch(
            "/api/plugins/todo-issues/config",
            json={
                "completion_stall_grace_seconds": 45,
                "completion_reminder_cooldown_seconds": 180,
                "max_completion_reminders": 5,
                "post_pr_branch": "develop",
            },
        )
        self.assertEqual(patch_res.status_code, 200)
        body = patch_res.json()
        self.assertEqual(body["completion_stall_grace_seconds"], 45)
        self.assertEqual(body["completion_reminder_cooldown_seconds"], 180)
        self.assertEqual(body["max_completion_reminders"], 5)
        self.assertEqual(body["post_pr_branch"], "develop")

        recorded_kwargs = {}

        class SpyOrchestrator(WorkflowOrchestrator):
            def advance_active_runs(self, *args, **kwargs):
                recorded_kwargs.update(kwargs)
                return []

        spy_orch = SpyOrchestrator(self.repo, validity_check_enabled=False)
        daemon = TodoIssuesDaemon(
            repo=self.repo,
            orchestrator=spy_orch,
            config_path=cfg_path,
            state_path=state_path,
        )
        asyncio.run(daemon.tick())
        self.assertEqual(recorded_kwargs.get("completion_stall_grace_seconds"), 45)
        self.assertEqual(recorded_kwargs.get("completion_reminder_cooldown_seconds"), 180)
        self.assertEqual(recorded_kwargs.get("max_completion_reminders"), 5)
        self.assertEqual(recorded_kwargs.get("post_pr_branch"), "develop")

    def test_build_completion_reminder_prompt_use_swarm_true_vs_false_and_forwarding(self):
        iss = self._start_and_reach_stage3(stop_phase=models.FlowStopPhase.FULL)
        run = self.repo.get_active_run_for_issue(iss.id)

        legacy_prompt = build_completion_reminder_prompt(
            iss, run, self.gate_state, target_branch="main", use_swarm=False
        )
        self.assertIn("PR #88", legacy_prompt)
        self.assertIn("git worktree remove --force", legacy_prompt)
        self.assertNotIn("Swarm closeout expectations (`/swarm`)", legacy_prompt)

        swarm_prompt = build_completion_reminder_prompt(
            iss, run, self.gate_state, target_branch="main", use_swarm=True
        )
        self.assertIn("PR #88", swarm_prompt)
        self.assertIn("git worktree remove --force", swarm_prompt)
        self.assertIn("Swarm closeout expectations (`/swarm`)", swarm_prompt)
        self.assertIn('workspace:"inherit"', swarm_prompt)
        self.assertIn('workspace:"share"', swarm_prompt)
        self.assertIn('swarm{action:"kill"}', swarm_prompt)
        self.assertIn("[done] <summary>", swarm_prompt)

        # Verify Stage 3 closeout reminder targets the fresh Stage 3 conversation (non-swarm)
        steps = [
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Stopped early.", "tool_calls": []},
        ]
        self._write_transcript(steps, mtime_offset_sec=-45.0, cid=self.closeout_cid)
        t_rem = self.orchestrator.advance_active_runs(
            completion_stall_grace_seconds=30,
            completion_reminder_cooldown_seconds=120,
            max_completion_reminders=3,
            use_swarm=True,
        )
        self.assertEqual(t_rem, [f"{iss.id}: sent completion reminder #1"])
        dispatched_reminder = self.recorded_commands[-1][0][-1]
        self.assertIn("PR #88", dispatched_reminder)
        self.assertNotIn("Swarm closeout expectations (`/swarm`)", dispatched_reminder)
        self.assertNotIn("[archify explainer: off]", dispatched_reminder)


if __name__ == "__main__":
    unittest.main()
