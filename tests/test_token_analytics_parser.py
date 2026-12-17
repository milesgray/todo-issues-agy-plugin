#!/usr/bin/env python3
"""Unit tests for granular transcript analytics parsing and multi-conversation aggregation."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from todo_issues_core import models  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.tokens import IssueTokenTracker, parse_transcript_analytics  # noqa: E402


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def test_parse_transcript_analytics_phases_tools_and_output_drivers(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript_full.jsonl"
    _write_jsonl(
        transcript,
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:00:00Z",
                "content": "/new Add token charts",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:00:05Z",
                "model": "gemini-pro",
                "input_tokens": 1000,
                "cache_read_tokens": 0,
                "output_tokens": 200,
                "thinking": "x" * 200,
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "/tmp/a.py"}},
                    {"name": "run_command", "args": {"CommandLine": "ls"}},
                ],
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "step_index": 2,
                "created_at": "2026-12-10T10:00:06Z",
                "content": "a" * 300,
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "step_index": 3,
                "created_at": "2026-12-10T10:00:07Z",
                "content": "b" * 100,
            },
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 4,
                "created_at": "2026-12-10T10:01:00Z",
                "content": "/full-flow-todo",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 5,
                "created_at": "2026-12-10T10:01:05Z",
                "model": "gemini-pro",
                "input_tokens": 400,
                "cache_read_tokens": 1000,
                "output_tokens": 100,
                "content": "Done implementing.",
            },
        ],
    )

    analytics = parse_transcript_analytics(
        transcript,
        conversation_id="main-cid",
        role=models.ConversationTokenRole.MAIN,
    )

    assert analytics.total_input_tokens == 1400
    assert analytics.total_cache_read_tokens == 1000
    assert analytics.total_output_tokens == 300
    assert analytics.total_tokens == 2700
    assert analytics.peak_context_tokens == 1400
    assert len(analytics.steps) == 2

    # Phase attribution
    assert analytics.steps[0].phase == models.WorkflowPhase.PLANNING
    assert analytics.steps[1].phase == models.WorkflowPhase.IMPLEMENTING
    phase_map = {p.phase: p for p in analytics.phases}
    assert phase_map[models.WorkflowPhase.PLANNING].total_tokens == 1200
    assert phase_map[models.WorkflowPhase.IMPLEMENTING].total_tokens == 1500

    # Tool attribution: 300 chars vs 100 chars -> 75% / 25% of step 5's 400 fresh input
    tool_map = {t.tool_name: t for t in analytics.tools}
    assert tool_map["read_file"].call_count == 1
    assert tool_map["read_file"].result_chars == 300
    assert tool_map["read_file"].marginal_input_tokens == 300
    assert tool_map["run_command"].result_chars == 100
    assert tool_map["run_command"].marginal_input_tokens == 100

    # Output drivers sum exactly to 300
    driver_sum = sum(d.output_tokens for d in analytics.output_drivers)
    assert driver_sum == 300


def test_tracker_get_issue_token_analytics_with_subagent_and_filter(tmp_path: Path) -> None:
    brain_dir = tmp_path / "brain"
    main_cid = "main-111"
    sub_cid = "sub-222"

    _write_jsonl(
        brain_dir / main_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:00:00Z",
                "content": "/new Feature",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:00:02Z",
                "input_tokens": 500,
                "cache_read_tokens": 0,
                "output_tokens": 50,
                "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "Researcher"}}],
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "step_index": 2,
                "created_at": "2026-12-10T10:00:03Z",
                "content": f'Created the following subagent:\n{{"conversationId": "{sub_cid}"}}',
            },
        ],
    )
    _write_jsonl(
        brain_dir / sub_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:00:04Z",
                "input_tokens": 800,
                "cache_read_tokens": 200,
                "output_tokens": 100,
                "thinking": "analyzing",
            }
        ],
    )

    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(models.IssueCreateRequest(title="Multi-agent analytics"))
    repo.set_issue_runtime_fields(issue.id, conversation_id=main_cid)

    tracker = IssueTokenTracker(repo, brain_dirs=[brain_dir])
    res = tracker.get_issue_token_analytics(issue.id)
    assert res is not None
    assert res.token_usage.total_tokens == 1650
    assert len(res.conversations) == 2
    assert len(res.steps) == 2
    assert res.steps[1].cumulative_tokens == 1650
    assert res.bottleneck.top_conversation_id == sub_cid
    assert res.bottleneck.peak_context_tokens == 1000

    # Filtered by main_cid only
    filtered = tracker.get_issue_token_analytics(issue.id, conversation_id=main_cid, sync=False)
    assert filtered is not None
    assert filtered.filter_conversation_id == main_cid
    assert len(filtered.steps) == 1
    assert filtered.steps[0].conversation_id == main_cid


def test_phase_attribution_across_swarm_closeout_and_subagents(tmp_path: Path) -> None:
    brain_dir = tmp_path / "brain"
    stage1_cid = "stage1-aaa"
    stage2_cid = "stage2-bbb"
    worker_cid = "worker-ccc"
    stage3_cid = "stage3-ddd"
    review_sub_cid = "review-eee"

    _write_jsonl(
        brain_dir / stage1_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:00:00Z",
                "content": "/new ISS-1: Feature",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:00:05Z",
                "input_tokens": 500,
                "cache_read_tokens": 0,
                "output_tokens": 100,
            },
        ],
    )

    _write_jsonl(
        brain_dir / stage2_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:01:00Z",
                "content": "/swarm ISS-1: Feature (mode=full)\n\nStage 2 Handoff Context:\n- Issue: ISS-1",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:01:05Z",
                "input_tokens": 600,
                "cache_read_tokens": 200,
                "output_tokens": 100,
                "tool_calls": [{"name": "swarm", "args": {"action": "add", "name": "worker-1", "brief": "Implement task T1"}}],
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "step_index": 2,
                "created_at": "2026-12-10T10:01:06Z",
                "content": json.dumps({"status": "added", "name": "worker-1", "conversationId": worker_cid}),
            },
        ],
    )

    _write_jsonl(
        brain_dir / worker_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:01:10Z",
                "content": "Task T1: edit widget.py",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:01:15Z",
                "input_tokens": 400,
                "cache_read_tokens": 100,
                "output_tokens": 80,
            },
        ],
    )

    _write_jsonl(
        brain_dir / stage3_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-10T10:02:00Z",
                "content": "[Todo Issues Stage 3: Closeout — ISS-1] Feature",
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:02:05Z",
                "input_tokens": 700,
                "cache_read_tokens": 300,
                "output_tokens": 150,
                "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "PR Reviewer"}}],
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "step_index": 2,
                "created_at": "2026-12-10T10:02:06Z",
                "content": f'Created the following subagent:\n{{"conversationId": "{review_sub_cid}"}}',
            },
        ],
    )

    _write_jsonl(
        brain_dir / review_sub_cid / ".system_generated" / "logs" / "transcript_full.jsonl",
        [
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "created_at": "2026-12-10T10:02:10Z",
                "input_tokens": 300,
                "cache_read_tokens": 100,
                "output_tokens": 50,
            }
        ],
    )

    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(models.IssueCreateRequest(title="Full 3-stage analytics"))
    repo.record_event(issue.id, "dispatched_new", "Stage 1", stage=models.RunStage.NEW.value, conversation_id=stage1_cid)
    repo.record_event(issue.id, "dispatched_full_flow", "Stage 2", stage=models.RunStage.FULL_FLOW.value, conversation_id=stage2_cid)
    repo.record_event(issue.id, "dispatched_closeout", "Stage 3", stage=models.RunStage.CLOSEOUT.value, conversation_id=stage3_cid)
    repo.set_issue_runtime_fields(issue.id, conversation_id=stage3_cid)

    tracker = IssueTokenTracker(repo, brain_dirs=[brain_dir])
    res = tracker.get_issue_token_analytics(issue.id)
    assert res is not None

    phases_by_cid = {s.conversation_id: s.phase for s in res.steps}
    assert phases_by_cid[stage1_cid] == models.WorkflowPhase.PLANNING
    assert phases_by_cid[stage2_cid] == models.WorkflowPhase.IMPLEMENTING
    assert phases_by_cid[worker_cid] == models.WorkflowPhase.IMPLEMENTING
    assert phases_by_cid[stage3_cid] == models.WorkflowPhase.CLOSEOUT
    assert phases_by_cid[review_sub_cid] == models.WorkflowPhase.CLOSEOUT
    assert all(s.phase != models.WorkflowPhase.UNKNOWN for s in res.steps)

    phase_totals = {p.phase: p.total_tokens for p in res.phases}
    assert phase_totals[models.WorkflowPhase.PLANNING] == 600
    assert phase_totals[models.WorkflowPhase.IMPLEMENTING] == 1480
    assert phase_totals[models.WorkflowPhase.CLOSEOUT] == 1600
