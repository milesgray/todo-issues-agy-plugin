#!/usr/bin/env python3
"""Tests for per-issue token_budget (models, storage, API, and per-turn prompt injection)."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import List, Optional, Tuple
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
for p in (str(REPO_ROOT), str(PLUGIN_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sidecar import models  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.workflow import CommandResult, WorkflowOrchestrator  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Pydantic Model Validation
# ---------------------------------------------------------------------------


def test_token_budget_model_validation():
    # Presets in millions (raw tokens)
    for millions in models.TOKEN_BUDGET_MILLIONS_PRESETS:
        req = models.IssueCreateRequest(title="Budgeted task", token_budget=millions * 1_000_000)
        assert req.token_budget == millions * 1_000_000

    # Unlimited / null / empty / zero coerces to None
    for val in (None, "", "unlimited", "UNLIMITED", "none", "null", 0):
        req = models.IssueCreateRequest(title="Unlimited task", token_budget=val)
        assert req.token_budget is None

    # String integer coerces to int
    req_str = models.IssueUpdateRequest(token_budget="8000000")
    assert req_str.token_budget == 8_000_000
    assert "token_budget" in req_str.model_fields_set

    # Explicit null tracks in model_fields_set
    req_clear = models.IssueUpdateRequest.model_validate({"token_budget": None})
    assert req_clear.token_budget is None
    assert "token_budget" in req_clear.model_fields_set

    # Omitted field is NOT in model_fields_set
    req_omit = models.IssueUpdateRequest.model_validate({"priority": "high"})
    assert "token_budget" not in req_omit.model_fields_set

    # Negative / invalid values rejected
    with pytest.raises(ValidationError):
        models.IssueCreateRequest(title="Bad budget", token_budget=-100)
    with pytest.raises(ValidationError):
        models.IssueCreateRequest(title="Bad budget str", token_budget="not-a-number")
    with pytest.raises(ValidationError):
        models.IssueCreateRequest(title="Bad budget bool", token_budget=True)


# ---------------------------------------------------------------------------
# 2. SQLite Storage & Migration
# ---------------------------------------------------------------------------


def test_storage_create_update_and_clear_token_budget(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")

    # Create with 4M budget
    created = repo.create_issue(
        models.IssueCreateRequest(title="Add caching layer", token_budget=4_000_000),
        default_project=str(tmp_path),
    )
    assert created.token_budget == 4_000_000

    # Updating unrelated field preserves token_budget
    updated_prio = repo.update_issue(
        created.id,
        models.IssueUpdateRequest.model_validate({"priority": "high"}),
    )
    assert updated_prio is not None
    assert updated_prio.priority == models.IssuePriority.HIGH
    assert updated_prio.token_budget == 4_000_000

    # Updating token_budget to 16M
    updated_budget = repo.update_issue(
        created.id,
        models.IssueUpdateRequest.model_validate({"token_budget": 16_000_000}),
    )
    assert updated_budget is not None
    assert updated_budget.token_budget == 16_000_000

    # Clearing token_budget back to unlimited (None)
    cleared = repo.update_issue(
        created.id,
        models.IssueUpdateRequest.model_validate({"token_budget": None}),
    )
    assert cleared is not None
    assert cleared.token_budget is None


def test_storage_migrates_legacy_db_without_token_budget(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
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
            )
            """
        )

    repo = IssueRepository(db_path)
    issue = repo.create_issue(
        models.IssueCreateRequest(title="Post-migration issue", token_budget=2_000_000),
        default_project=str(tmp_path),
    )
    fetched = repo.get_issue(issue.id)
    assert fetched is not None
    assert fetched.token_budget == 2_000_000


# ---------------------------------------------------------------------------
# 3. Per-Turn Budget + Quota Prompt Injection
# ---------------------------------------------------------------------------


def test_per_turn_injection_includes_remaining_budget_and_updates_across_turns(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(
            title="Optimize query planner",
            status=models.IssueStatus.READY,
            token_budget=4_000_000,
        ),
        default_project=str(tmp_path),
    )

    recorded: List[Tuple[List[str], Optional[str], int]] = []
    cid = "11111111-2222-3333-4444-555555555555"

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append((list(cmd), cwd, timeout))
        return CommandResult(returncode=0, stdout=cid, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )

    # Turn 1: Stage 1 (/new) with 0 tokens used
    res1 = orch.start_issue(issue.id)
    assert res1.dispatched is True
    assert len(recorded) == 1
    prompt1 = recorded[0][0][-1]
    assert "[Issue Token Budget Remaining: 4,000,000 / 4,000,000 tokens (100.0% remaining, 0 used)]" in prompt1

    # Simulate 750,000 tokens consumed so far via conversation token record
    repo.upsert_issue_conversation_tokens(
        [
            models.ConversationTokenRecord(
                issue_id=issue.id,
                conversation_id=cid,
                role=models.ConversationTokenRole.MAIN,
                input_tokens=500_000,
                cache_read_tokens=200_000,
                output_tokens=50_000,
                total_tokens=750_000,
            )
        ]
    )

    # Turn 2: Steering turn sees updated remaining budget
    res2 = orch.steer_issue(issue.id, "Keep memory overhead low")
    assert res2.status == "ok"
    assert len(recorded) == 2
    prompt2 = recorded[1][0][-1]
    assert "Keep memory overhead low" in prompt2
    assert "[Issue Token Budget Remaining: 3,250,000 / 4,000,000 tokens (81.2% remaining, 750,000 used)]" in prompt2

    # Simulate exceeding budget (4,250,000 used vs 4,000,000 budget)
    repo.upsert_issue_conversation_tokens(
        [
            models.ConversationTokenRecord(
                issue_id=issue.id,
                conversation_id=cid,
                role=models.ConversationTokenRole.MAIN,
                input_tokens=3_000_000,
                cache_read_tokens=1_000_000,
                output_tokens=250_000,
                total_tokens=4_250_000,
            )
        ]
    )

    res3 = orch.steer_issue(issue.id, "Wrap up now")
    assert res3.status == "ok"
    prompt3 = recorded[2][0][-1]
    assert "[Issue Token Budget Remaining: 0 / 4,000,000 tokens (EXCEEDED by 250,000 tokens, 4,250,000 used)]" in prompt3


def test_per_turn_injection_combines_account_quota_and_token_budget(tmp_path: Path, monkeypatch):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(
            title="Production quota + budget test",
            status=models.IssueStatus.READY,
            token_budget=8_000_000,
        ),
        default_project=str(tmp_path),
    )

    recorded: List[List[str]] = []
    cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        return CommandResult(returncode=0, stdout=cid, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )

    fake_quota = models.QuotaPauseState(
        account_quota_pct=72.5,
        account_quota_reset_at="2026-12-13T20:00:00Z",
    )

    # Simulate production (PYTEST_CURRENT_TEST unset) with mocked quota
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with patch.object(orch, "_get_live_provider_quota_status", return_value=None), patch.object(
        orch, "get_quota_pause_state", return_value=fake_quota
    ):
        res = orch.start_issue(issue.id)
        assert res.dispatched is True
        prompt = recorded[0][-1]
        assert "[Account Quota Remaining: 72.5% (resets 2026-12-13T20:00:00Z)]" in prompt
        assert "[Issue Token Budget Remaining: 8,000,000 / 8,000,000 tokens (100.0% remaining, 0 used)]" in prompt

        # Record 2,000,000 tokens consumed on the active conversation and verify next turn
        repo.upsert_issue_conversation_tokens(
            [
                models.ConversationTokenRecord(
                    issue_id=issue.id,
                    conversation_id=cid,
                    role=models.ConversationTokenRole.MAIN,
                    input_tokens=1_500_000,
                    cache_read_tokens=400_000,
                    output_tokens=100_000,
                    total_tokens=2_000_000,
                )
            ]
        )
        orch.steer_issue(issue.id, "Check progress")
        prompt2 = recorded[1][-1]
        assert "[Account Quota Remaining: 72.5% (resets 2026-12-13T20:00:00Z)]" in prompt2
        assert "[Issue Token Budget Remaining: 6,000,000 / 8,000,000 tokens (75.0% remaining, 2,000,000 used)]" in prompt2

        # Now clear budget to unlimited and verify production turn reports Unlimited alongside quota
        repo.update_issue(issue.id, models.IssueUpdateRequest.model_validate({"token_budget": None}))
        orch.steer_issue(issue.id, "Continue")
        prompt3 = recorded[2][-1]
        assert "[Account Quota Remaining: 72.5% (resets 2026-12-13T20:00:00Z)]" in prompt3
        assert "[Issue Token Budget Remaining: Unlimited (2,000,000 used)]" in prompt3


# ---------------------------------------------------------------------------
# 4. REST API Round-Trip
# ---------------------------------------------------------------------------


def test_api_issue_token_budget_crud(tmp_path: Path, monkeypatch):
    import api as todo_api

    test_repo = IssueRepository(tmp_path / "api_issues.db")
    monkeypatch.setattr(todo_api, "repo", test_repo)
    monkeypatch.setattr(todo_api, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(todo_api, "STATE_FILE", tmp_path / "state.json")

    app = FastAPI()
    app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
    client = TestClient(app)

    # Create with 8M token budget
    r_create = client.post(
        "/api/plugins/todo-issues/issues",
        json={"title": "API budgeted issue", "token_budget": 8_000_000},
    )
    assert r_create.status_code == 201
    data = r_create.json()
    assert data["token_budget"] == 8_000_000
    issue_id = data["id"]

    # Patch to 32M
    r_patch = client.patch(
        f"/api/plugins/todo-issues/issues/{issue_id}",
        json={"token_budget": 32_000_000},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["token_budget"] == 32_000_000

    # Patch to null (unlimited)
    r_clear = client.patch(
        f"/api/plugins/todo-issues/issues/{issue_id}",
        json={"token_budget": None},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["token_budget"] is None


# ---------------------------------------------------------------------------
# 5. Live Quota Parsing, Budget Enforcement Stops, and --as-user Injection
# ---------------------------------------------------------------------------


def test_quota_service_parses_unified_gemini_models_for_flash_and_pro(tmp_path: Path):
    pytest.importorskip("hub.quota_service")
    from hub.quota_models import AccountQuotaSource
    from hub.quota_service import AccountQuotaService

    svc = AccountQuotaService(config_path=tmp_path / "account_quota.json")
    groups_data = [
        {
            "name": "Gemini Models",
            "description": "Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Hydrogen",
            "buckets": [
                {"window": "weekly", "remaining_fraction": 0.608, "reset_time": "2026-12-20T00:28:54Z"},
                {"window": "5h", "remaining_fraction": 0.332, "reset_time": "2026-12-13T21:20:08Z"},
            ],
        },
        {
            "name": "Claude and GPT models",
            "description": "Claude Opus 5.5, Claude Sonnet 5.5",
            "buckets": [
                {"window": "weekly", "remaining_fraction": 0.173, "reset_time": "2026-12-15T09:13:35Z"},
                {"window": "5h", "remaining_fraction": 1.0},
            ],
        },
    ]
    snap = svc._parse_agy_groups_snapshot("default", groups_data)
    assert snap is not None
    assert snap.source == AccountQuotaSource.PROVIDER_SNAPSHOT
    assert snap.exhausted is False
    # Overall remaining_pct prefers Gemini pool (33.2%), not dragged down by Claude/GPT (17.3%)
    assert snap.remaining_pct == 33.2
    assert snap.reset_at == "2026-12-13T21:20:08Z"

    by_gid = {g.group_id: g for g in snap.model_groups}
    assert set(by_gid.keys()) == {"gemini_flash", "gemini_pro", "claude_gpt"}
    assert by_gid["gemini_flash"].five_hour_remaining_pct == 33.2
    assert by_gid["gemini_flash"].weekly_remaining_pct == 60.8
    assert by_gid["gemini_pro"].five_hour_remaining_pct == 33.2
    assert by_gid["claude_gpt"].five_hour_remaining_pct == 100.0
    assert by_gid["claude_gpt"].weekly_remaining_pct == 17.3


def test_advance_active_runs_sends_soft_notice_without_stopping_issue(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(
            title="Soft budget issue",
            status=models.IssueStatus.READY,
            token_budget=4_000_000,
        ),
        default_project=str(tmp_path),
    )
    recorded: List[List[str]] = []
    cid = "22222222-3333-4444-5555-666666666666"

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        return CommandResult(returncode=0, stdout=cid, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )

    res = orch.start_issue(issue.id)
    assert res.dispatched is True

    # Simulate issue consuming 5,000,000 tokens (exceeding 4M soft budget)
    repo.upsert_issue_conversation_tokens(
        [
            models.ConversationTokenRecord(
                issue_id=issue.id,
                conversation_id=cid,
                role=models.ConversationTokenRole.MAIN,
                input_tokens=3_500_000,
                cache_read_tokens=1_200_000,
                output_tokens=300_000,
                total_tokens=5_000_000,
            )
        ]
    )

    # First poll sends a soft notice WITHOUT stopping or failing the issue
    transitions = orch.advance_active_runs()
    assert any("notified soft token budget exceeded" in t for t in transitions)

    updated = repo.get_issue(issue.id)
    assert updated is not None
    assert updated.status == models.IssueStatus.PLANNING
    assert updated.last_error is None
    assert len(repo.get_active_runs()) == 1

    # Notice was sent to the active conversation with exceeded annotation
    assert len(recorded) == 2
    assert "[Token Budget Notice]" in recorded[1][-1]
    assert "EXCEEDED by 1,000,000 tokens" in recorded[1][-1]

    # Second poll does NOT spam the notice again
    orch.advance_active_runs()
    assert len(recorded) == 2


def test_five_percent_quota_pauses_all_issues_in_ready_and_auto_resumes_on_refill(tmp_path: Path):
    pytest.importorskip("hub.quota_models")
    from hub.quota_models import (
        AccountQuotaSource,
        AccountQuotaStatus,
        ModelGroupQuotaStatus,
        QuotaWindowStatus,
    )

    repo = IssueRepository(tmp_path / "issues.db")
    iss1 = repo.create_issue(
        models.IssueCreateRequest(title="Active issue 1", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )
    iss2 = repo.create_issue(
        models.IssueCreateRequest(title="Active issue 2", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )

    recorded: List[List[str]] = []
    cids = iter([
        "44444444-1111-1111-1111-111111111111",
        "44444444-2222-2222-2222-222222222222",
        "44444444-3333-3333-3333-333333333333",
        "44444444-4444-4444-4444-444444444444",
    ])

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        out = next(cids) if (len(cmd) > 1 and cmd[1] == "new-conversation") else "ok"
        return CommandResult(returncode=0, stdout=out, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
        max_concurrent_per_project=2,
    )

    assert orch.start_issue(iss1.id, max_concurrent_per_project=2).dispatched is True
    assert orch.start_issue(iss2.id, max_concurrent_per_project=2).dispatched is True
    assert len(repo.get_active_runs()) == 2

    def _make_quota(pct: float) -> AccountQuotaStatus:
        win = QuotaWindowStatus(
            window_label="5h",
            window_hours=5.0,
            token_limit=100,
            tokens_used=int(100 - pct),
            tokens_remaining=int(pct),
            remaining_pct=pct,
            used_pct=100.0 - pct,
            reset_at="2026-12-13T21:20:08Z",
        )
        return AccountQuotaStatus(
            account_id="default",
            remaining_pct=pct,
            used_pct=100.0 - pct,
            reset_at="2026-12-13T21:20:08Z",
            source=AccountQuotaSource.PROVIDER_SNAPSHOT,
            model_groups=[
                ModelGroupQuotaStatus(
                    group_id="gemini_flash",
                    label="Gemini Flash",
                    five_hour=win,
                    weekly=win,
                    effective_remaining_pct=pct,
                ),
                ModelGroupQuotaStatus(
                    group_id="gemini_pro",
                    label="Gemini Pro",
                    five_hour=win,
                    weekly=win,
                    effective_remaining_pct=pct,
                ),
            ],
        )

    # Quota hits 5.0% -> advance_active_runs gracefully pauses ALL active issues into READY
    with patch.object(orch, "_get_live_provider_quota_status", return_value=_make_quota(5.0)):
        transitions = orch.advance_active_runs()
        assert len(transitions) == 2
        assert all("paused in ready (quota <= 5%)" in t for t in transitions)
        assert len(repo.get_active_runs()) == 0
        assert orch.get_quota_pause_state().paused is True

        p1 = repo.get_issue(iss1.id)
        p2 = repo.get_issue(iss2.id)
        assert p1 is not None and p1.status == models.IssueStatus.READY
        assert p2 is not None and p2.status == models.IssueStatus.READY
        assert "Waiting for quota refill:" in (p1.last_error or "")
        assert "Waiting for quota refill:" in (p2.last_error or "")

        # While still at 5.0%, auto-resume stays paused and start_issue refuses dispatch
        assert orch.maybe_auto_resume_quota_pause(str(tmp_path)) is False
        blocked = orch.start_issue(iss1.id)
        assert blocked.dispatched is False
        assert blocked.status == "quota_paused"

    # Quota refills to 25.0% -> maybe_auto_resume_quota_pause automatically resumes BOTH paused issues in their existing conversations
    with patch.object(orch, "_get_live_provider_quota_status", return_value=_make_quota(25.0)):
        assert orch.maybe_auto_resume_quota_pause(str(tmp_path), max_concurrent_per_project=2) is True
        assert orch.get_quota_pause_state().paused is False
        r1 = repo.get_issue(iss1.id)
        r2 = repo.get_issue(iss2.id)
        assert r1 is not None and r1.status == models.IssueStatus.PLANNING
        assert r2 is not None and r2.status == models.IssueStatus.PLANNING
        assert r1.last_error is None
        assert r2.last_error is None
        assert len(repo.get_active_runs()) == 2
        # Verify send-message was sent to the existing conversation IDs without --as-user
        resume_cmds = [c for c in recorded if "send-message" in c and any("Resume" in a for a in c)]
        assert len(resume_cmds) == 2
        assert all("--as-user" not in c for c in resume_cmds)
        assert "44444444-1111-1111-1111-111111111111" in resume_cmds[0]
        assert "44444444-2222-2222-2222-222222222222" in resume_cmds[1]


def test_manual_resume_issue_after_cancel_continues_existing_conversation(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(title="Cancelled then resumed", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )
    recorded: List[List[str]] = []
    cid = "55555555-6666-7777-8888-999999999999"

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        out = cid if (len(cmd) > 1 and cmd[1] == "new-conversation") else "ok"
        return CommandResult(returncode=0, stdout=out, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )

    assert orch.start_issue(issue.id).dispatched is True
    assert orch.cancel_issue(issue.id, reason="Stopped by user").dispatched is True
    cancelled = repo.get_issue(issue.id)
    assert cancelled is not None and cancelled.status == models.IssueStatus.CANCELLED
    assert cancelled.conversation_id == cid

    res = orch.resume_issue(issue.id, message="Pick up where you left off")
    assert res.dispatched is True
    assert res.status == "ok"
    resumed = repo.get_issue(issue.id)
    assert resumed is not None and resumed.status == models.IssueStatus.PLANNING
    assert resumed.last_error is None
    assert len(repo.get_active_runs()) == 1

    resume_cmd = recorded[-1]
    assert "send-message" in resume_cmd
    assert "--as-user" not in resume_cmd
    assert cid in resume_cmd
    assert "Pick up where you left off" in resume_cmd[-1]


def test_dispatch_full_flow_falls_back_when_worktree_missing(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    missing_wt = str(tmp_path / ".worktrees" / "deleted-wt")
    issue = repo.create_issue(
        models.IssueCreateRequest(title="Missing worktree Stage 2", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )
    repo.set_issue_runtime_fields(issue.id, worktree_path=missing_wt, conversation_id="66666666-1111-2222-3333-444444444444")
    issue = repo.get_issue(issue.id)
    assert issue is not None
    run = repo.create_run(
        issue,
        conversation_id="66666666-1111-2222-3333-444444444444",
        worktree_path=missing_wt,
        stage=models.RunStage.NEW,
    )

    recorded_cwds: List[Optional[str]] = []

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded_cwds.append(cwd)
        return CommandResult(returncode=0, stdout="77777777-1111-2222-3333-444444444444", stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )

    res = orch._dispatch_full_flow(issue, run, baseline_step=1)
    assert res.dispatched is True
    assert recorded_cwds == [str(tmp_path)]


def test_send_message_as_user_injects_quota_and_budget_via_conversation_id(tmp_path: Path, monkeypatch):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(
            title="As-user injection test",
            status=models.IssueStatus.READY,
            token_budget=2_000_000,
        ),
        default_project=str(tmp_path),
    )
    recorded: List[List[str]] = []
    cid = "33333333-4444-5555-6666-777777777777"

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        return CommandResult(returncode=0, stdout=cid, stderr="")

    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
    )
    orch.start_issue(issue.id)

    fake_quota = models.QuotaPauseState(account_quota_pct=33.2, account_quota_reset_at="2026-12-13T21:20:08Z")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with patch.object(orch, "_get_live_provider_quota_status", return_value=None), patch.object(
        orch, "get_quota_pause_state", return_value=fake_quota
    ):
        # Invoke _runner with --as-user and NO --title=[ISS-xxx] to prove conversation_id fallback works
        orch._runner(
            ["/usr/bin/agentapi", "send-message", "--as-user", cid, "Proceed with next step"],
            str(tmp_path),
            30,
        )
        sent = recorded[-1][-1]
        assert "Proceed with next step" in sent
        assert "[Account Quota Remaining: 33.2% (resets 2026-12-13T21:20:08Z)]" in sent
        assert "[Issue Token Budget Remaining: 2,000,000 / 2,000,000 tokens (100.0% remaining, 0 used)]" in sent

